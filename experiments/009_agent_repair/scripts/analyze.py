"""Reconcile all 009 clocks, placements and complete trials before publishing."""
import argparse
import csv
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
sys.path.insert(0, str(ROOT))
from metrics.hyper_repair import measure, require

MIB = 1 << 20
WIDTHS = (20, 24, 28, 32)
ARMS = ('H', 'A', 'U')


def load(path):
    return json.loads(path.read_text())


def save_csv(path, rows):
    with path.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator='\n')
        w.writeheader()
        w.writerows(rows)


def worker_times(worker, n):
    # Only the target timeline partitions the wall clock here. Maxima from
    # helpers and the NIC pacing counters overlap with this timeline.
    def spans(node):
        return {(s['phase'], s['level']): s['end_ms'] - s['start_ms']
                for s in worker['nodes'][str(node)]}
    start, end = worker['phases'][0][:2]
    sink = worker['nodes'][str(n)]
    times = {'before_sink_ms': sink[0]['start_ms'] - start}
    for (stage, level), duration in spans(n).items():
        name = stage if level == -1 else f'{stage}{level}'
        times[f'sink_{name}_ms'] = duration
    times['after_sink_ms'] = end - sink[-1]['end_ms']
    require(abs(sum(times.values()) - (end-start)) < 0.0001, 'sink clock mismatch')
    times['sink_rx_sleep_ms'] = worker['ports'][str(n)]['rx_sleep_ns']/1e6
    helpers = [spans(p) for p in range(1, n)]
    for phase in ('unpack', 'setup', 'read', 'compute', 'exchange'):
        times[f'max_helper_{phase}_ms'] = max(
            sum(d for (name, _), d in h.items() if name == phase) for h in helpers)
    return times


def node_rows(folder, physical, sample):
    """Per-node intervals for the representative replay, relative to its execution."""
    path = folder/sample['trial']
    worker = load(path/'worker.json')
    audit = load(path/'control.json')['schedule']
    start, end = worker['phases'][0][:2]
    n = len(physical)
    for logical, p in enumerate([*physical, n]):
        if p == 0:
            continue
        node = worker['nodes'][str(p)]
        port = worker['ports'][str(p)]
        times = dict.fromkeys(['unpack', 'setup', 'read', 'exchange0', 'compute1', 'exchange1',
                               'compute2', 'exchange2', 'compute3', 'exchange3', 'write', 'sync'], 0)
        for s in node:
            key = s['phase'] + ('' if s['level'] == -1 else str(s['level']))
            times[key] = s['end_ms'] - s['start_ms']
        lag, tail = node[0]['start_ms']-start, end-node[-1]['end_ms']
        require(abs(sum(times.values())+lag+tail-sample['execution_ms']) < .0001, str(path))
        yield dict(k=sample['k'], arm=sample['arm'], trial=sample['trial'],
                   node='target' if p == n else 'helper', logical=logical, physical=p,
                   operands=audit['operands'][logical], tx_mib=port['tx']/MIB,
                   rx_mib=port['rx']/MIB, start_lag_ms=lag,
                   **{name+'_ms': duration for name, duration in times.items()},
                   end_gap_ms=tail, tx_sleep_ms=port['tx_sleep_ns']/1e6,
                   rx_sleep_ms=port['rx_sleep_ns']/1e6)


def trial(path, case, physical, candidate, arm, rep):
    recorded = load(path / 'trial.json')
    rule = load(path / 'policy.json')
    ctl = load(path / 'control.json')
    worker = load(path / 'worker.json')
    rate = 0 if arm == 'U' else 10
    require(rule == candidate['rule'] and recorded['status'] == 'verified'
            and recorded['data_gbps'] == worker['data_gbps'] == rate, str(path))
    m, phases = measure(case, physical, ctl, worker)
    require(json.loads(json.dumps(asdict(m))) == recorded['measurement']
            and phases == recorded['phases_ms'] and m.assignment == candidate['assignment'],
            f'clock or assignment mismatch in {path}')
    require(ctl['warm_plans'] == 0 and ctl['warm_ms'] == 0, 'unexpected pre-built graph')
    n = case['n']
    return dict(k=case['k'], subpacket_kib=case['block_bytes']//(4**(n//4))//1024,
                trial=path.name, arm=arm, rep=rep, candidate=candidate['name'], **rule,
                gbps=rate, elapsed_ms=m.elapsed_ms, scheduling_ms=m.scheduling_ms,
                **{key + '_ms': t for key, t in phases.items()}, **worker_times(worker, n),
                vertices=ctl['schedule']['vertices'], commands_bytes=ctl['phases'][0][5],
                read_mib=m.read_bytes/MIB, tx_mib=sum(m.sent)/MIB,
                helper_peak_mib=max(*m.sent[:-1], *m.received[:-1])/MIB,
                sink_rx_mib=m.received[-1]/MIB, helper_max_operands=max(m.operands[:-1]),
                assignment=m.assignment, sha256=recorded['sha256'])


def collect(folder, k):
    status = load(folder / 'status.json')
    require(status['status'] == 'complete' and status['verified'] == status['attempted'] == 24,
            f'incomplete case {k}, inspect raw logs')
    case = load(folder / 'request.json')
    physical = load(folder / 'placement.json')
    selected = load(folder / 'selected.json')
    require(case == selected['case'] == dict(n=k+4, k=k, block_bytes=256*MIB, lost=0),
            'unexpected case')
    rounds = [json.loads(line) for line in (folder/'rounds.jsonl').read_text().splitlines()]
    candidates = {c['name']: c for r in rounds for c in r['candidates']}
    require(len(rounds) == 3 and len(candidates) == 5 and
            all(c['accepted'] for c in candidates.values()), 'incomplete search')
    rows = []
    for name, c in candidates.items():
        samples = [trial(folder/f'{name}-{rep:02}', case, physical, c, 'search', rep)
                   for rep in range(3)]
        require(median(t['elapsed_ms'] for t in samples) == c['median_ms'], name)
        rows.extend(samples)
    ranked = sorted(candidates, key=lambda a: candidates[a]['median_ms'])
    best = next(a for a in ranked if a != '00-hyper')
    require((ranked[0], best) == (selected['winner'], selected['challenger'])
            and selected['assignment'] == candidates[ranked[0]]['assignment']
            and selected['policy'] == candidates[ranked[0]]['rule'], 'incorrect frozen rule')
    per_arm = {}
    for arm in ARMS:
        c = candidates[best if arm == 'A' else '00-hyper']
        group = [trial(folder/f'replay-{arm}-{rep:02}', case, physical, c, arm, rep)
                 for rep in range(3)]
        rows.extend(group)
        low, mid, high = sorted(group, key=lambda t: t['elapsed_ms'])
        per_arm[arm] = dict(**mid, min_ms=low['elapsed_ms'], max_ms=high['elapsed_ms'])
    require(len({r['sha256'] for r in rows}) == 1 and len(rows[0]['sha256']) == 64,
            'input truth changed')
    require({p.parent.name for p in folder.glob('*/trial.json')} == {r['trial'] for r in rows},
            'extra trial, inspect before publishing')
    for name in candidates:
        require(len({(t['assignment'], t['tx_mib'], t['helper_peak_mib'], t['read_mib'])
                     for t in rows if t['candidate'] == name}) == 1, 'unstable policy replay')
    h, a, u = [per_arm[arm]['elapsed_ms'] for arm in ARMS]
    comparison = dict(k=k, selected='H' if selected['winner'] == '00-hyper' else 'A',
                      challenger=best, H_ms=h, A_ms=a, U_ms=u, A_saving_pct=100*(1-a/h),
                      cap_delta_ms=h-u, cap_execution_delta_ms=median(
                          t['execution_ms'] for t in rows if t['arm'] == 'H')-median(
                          t['execution_ms'] for t in rows if t['arm'] == 'U'),
                      prep_s=selected['preparation_ns']/1e9, search_s=selected['search_ns']/1e9,
                      case_s=status['elapsed_ns']/1e9, **{
                          f'{phase}_ms': sum(r['offline_ns'][phase] for r in rounds)/1e6
                          for phase in ('perception', 'decision', 'execution', 'feedback')})
    log = dict(physical=physical, selected=selected, rounds=rounds, status=status)
    return rows, per_arm, comparison, log


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=Path, default=EXP/'results/main')
    parser.add_argument('--out', type=Path, default=EXP/'results/analysis')
    args = parser.parse_args()
    manifest = load(args.input/'manifest.json')
    for name, digest in manifest['sha256'].items():
        require(hashlib.sha256((ROOT/name).read_bytes()).hexdigest() == digest, name)
    calibration = list(csv.DictReader((args.input/'calibration.csv').read_text().splitlines()))
    require(len(calibration) == 24 and {(int(r['rep']), int(r['cap_gbps']), r['direction'])
            for r in calibration} == {(i, b, d) for i in range(3) for b in (0, 10)
            for d in ('one', 'fan_in', 'fan_out', 'duplex')}, 'calibration matrix')
    for sample in calibration:
        value = float(sample['gbps_per_direction'])
        require(int(sample['bytes_per_direction']) == 256*MIB
                and abs(value-8*256*MIB/float(sample['ms'])/1e6) < 0.001
                and (sample['cap_gbps'] == '0' or 9.5 <= value <= 10.1), 'calibration')
    records, replays, nodes, summary, history = [], [], [], [], {}
    for k in WIDTHS:
        folder = args.input/f'k{k}'
        rows, mid, comparison, log = collect(folder, k)
        records.extend(rows)
        replays.extend(mid.values())
        for sample in mid.values():
            nodes.extend(node_rows(folder, log['physical'], sample))
        summary.append(comparison)
        history[k] = log
    args.out.mkdir(parents=True, exist_ok=True)
    for name, rows in [('trials', records), ('replays', replays), ('nodes', nodes), ('comparisons', summary),
                       ('calibration', calibration)]:
        save_csv(args.out/f'{name}.csv', rows)
    (args.out/'search.json').write_text(json.dumps(history, indent=2) + '\n')
    if args.out.resolve() == (EXP/'results/analysis').resolve():
        source = EXP/'source/source_manifest.json'
        source.parent.mkdir(exist_ok=True)
        require(not source.exists() or load(source) == manifest, 'existing source snapshot differs')
        source.write_bytes((args.input/'manifest.json').read_bytes())
    else:
        (args.out/'manifest.json').write_bytes((args.input/'manifest.json').read_bytes())
    print(f'Checked {len(records)} repairs, {len(replays)} median traces, '
          f'{len(calibration)} calibration transfers.')


if __name__ == '__main__':
    main()
