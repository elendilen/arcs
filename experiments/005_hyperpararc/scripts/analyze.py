"""Check the raw online repair trace and divide one wall clock into disjoint parts."""
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean, median
import csv
import json
import re
import socket
import struct

from prepare import EXP, ROOT, RUN, digest, write_json
from runner import TRACE_RECORD, records

OUT = EXP / 'results' / 'analysis'
TIMES = ['init_s', 'adjust_s', 'graph_s', 'book_s', 'pack_s', 'run_s']
EXTRA = ['schedule_s', 'placement_s', 'total_s', 'dispatch_span_s', 'sync_s', 'prepare_s']


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def read_trace(path):
    check(path.stat().st_size % TRACE_RECORD.size == 0, f'truncated record in {path}')
    return records(path)


def stages(trace, finish):
    """21/22 and 23/24 are pairs, and the tuning loop may call the function more than once."""
    def one(code):
        values = [r[0] for r in trace if r[5] == code]
        check(len(values) == 1, f'marker {code} occurs {len(values)} times')
        return values[0]

    start, graph, assigned, ready, sent = map(one, (1, 2, 3, 4, 5))
    written, end = finish
    check(start <= graph <= assigned <= ready <= written <= end and ready <= sent,
          'out of order wall clock')
    init, adjust = [], []
    active = None
    last = graph
    for t, _, _, _, _, code in trace:
        if code not in (21, 22, 23, 24):
            continue
        check(last <= t <= assigned, 'placement marker outside phase')
        last = t
        if code in (21, 23):
            check(active is None and (code == 21) == (not init), 'nested or misordered placement')
            active = (code, t)
        else:
            check(active and active[0] + 1 == code, 'no matching start')
            (init if code == 22 else adjust).append(t - active[1])
            active = None
    check(len(init) == 1 and active is None, 'incomplete first placement or tuning step')
    schedule = sum(init) + sum(adjust)
    phase = dict(init_s=sum(init), adjust_s=sum(adjust), graph_s=graph-start,
                 book_s=assigned-graph-schedule, pack_s=ready-assigned, run_s=end-ready)
    check(min(phase.values()) >= 0 and sum(phase.values()) == end-start, 'time lost or counted twice')
    phase.update(schedule_s=schedule, placement_s=assigned-graph, total_s=end-start,
                 dispatch_span_s=sent-ready, sync_s=end-written, prepare_s=ready-start)
    info = {name: ns / 1e9 for name, ns in phase.items()}
    info.update(schedule_pct=100*schedule/(end-start), adjust_calls=len(adjust),
                prepare_pct=100*(ready-start)/(end-start))
    return info


def workers(folder, r, ready):
    n, failed, size, unit = (r[x] for x in ('n', 'failed', 'chunk_bytes', 'subchunk_bytes'))
    expected_offset = 4 ** (n // 4 - failed // 4 - 1)
    expected = [(i*unit, unit) for i in range(r['alpha']) if (i//expected_offset)%4 == failed%4]
    counts, sent, received = Counter(), Counter(), Counter()
    reads = writes = transfers = 0
    targets = Counter()
    senders = Counter()
    for node in range(n + 1):
        here = folder / f'node-{node}'
        if node == failed:
            check(not here.exists(), 'failed node accessible')
            continue
        ip = f'127.42.0.{10 + node}' if node < n else '127.42.0.100'
        offsets = []
        for begin, end, key, amount, tid, kind in read_trace(here / 'trace.bin'):
            check(ready <= begin <= end, 'worker ran before commands were prepared')
            if kind == 10:
                offsets.append((key, amount))
                reads += amount
            elif kind == 11:
                check(node == n, 'unexpected output node')
                writes += amount
            elif kind == 12:
                counts[node] += 1
            elif kind in (16, 17):
                destination = socket.inet_ntoa(struct.pack('<I', key >> 32))
                check((destination == ip) == (kind == 17), 'packet destination mismatch or local transfer')
                check(amount == unit, 'bad packet size')
                if kind == 16:
                    sent[key, amount] += 1
                    senders[node] += 1
                    transfers += amount
                else:
                    received[key, amount] += 1
                    targets[node] += 1
        check(sorted(offsets) == (expected if node < n else []), f'wrong input offsets on {node}')
    check(reads == r['expected_read_bytes'] and writes == size, 'read/write data size mismatch')
    check(sent and sent == received, 'packet mismatch')
    check(len(counts) >= 2, 'no cross-worker computation')
    check(sum(counts.values()) == r['graph']['nodes'] - r['graph']['leaves'],
          'compute count differs from Clay graph')
    return dict(compute_nodes=len(counts), compute_ops=sum(counts.values()), read_bytes=reads,
                writes_bytes=writes, packets=sum(sent.values()), net_payload_bytes=transfers,
                sink_packets=targets[n], sink_compute=counts[n], max_node_packets=max(
                    max(targets.values()), max(senders.values())))


def inspect(folder):
    r = json.loads((folder/'result.json').read_text())
    out = {k: r[k] for k in ['case','k','alpha','position','failed','repeat','mode','status',
                              'read_extents','phase','timeout_seconds','peak_sum_rss_bytes']}
    out.update(source=str(folder.relative_to(EXP)), graph_nodes=r['graph']['nodes']+1,
               compute_vertices=r['graph']['nodes']-r['graph']['leaves'])
    if r['status'] not in ('completed', 'timeout', 'interrupted'):
        out['problem'] = r.get('error', r.get('reason', r['status']))
        return out
    controller = folder/'controller'
    trace = read_trace(controller/'stages.bin')
    check(r['mode'] == 'PARALLEL_TUNING' and [i[2] for i in trace if i[5] == 25] == [3]
          and all(i[5] != 20 for i in trace), 'wrong repair mode')
    xml, = (folder/'offline').glob('*.xml')
    check('<name>point</name>' not in xml.read_text(), 'unexpected assignment input')
    if r['status'] in ('timeout', 'interrupted'):
        marks = {i[5]: i[0] for i in trace}
        out['attempt_incl_setup_s'] = r['attempt_seconds_including_setup']
        out['commands'] = r['wire_commands']
        if 21 in marks and 22 not in marks:
            if r['status'] == 'timeout':
                out['initial_lower_s'] = r['timeout_seconds'] - (marks[21] - marks[1])/1e9
            out['graph_s'] = (marks[2] - marks[1])/1e9
        return out
    expected = ROOT / r['dataset'] / f"stripe-0-{r['failed']}"
    repaired = EXP / r['output_file']
    check(r['verified'] and digest(expected) == digest(repaired) == r['expected_sha256']
          and expected.read_bytes() == repaired.read_bytes(), 'repair mismatch')
    check(not any(p.name == expected.name for p in folder.glob('node-*/blocks/*')), 'oracle in workers')
    sink = read_trace(folder / f"node-{r['n']}" / 'stages.bin')
    finish = [i[0] for i in sink if i[5] in (6,7)]
    check([i[5] for i in sink if i[5] in (6,7)] == [6,7], 'no output sync')
    out.update(stages(trace, finish))
    check(r['total_seconds'] == out['total_s'], 'different timer endpoints')
    out.update(workers(folder, r, r['stages_ns']['plan_ready']))
    out.update(tasks=r['tasks'], commands=r['wire_commands'])
    log = (controller/'stdout.log').read_text(errors='replace')
    loads = [(int(a),int(b)) for a,b in re.findall(r'Before tuning: (\d+) after tuning: (\d+)',log)]
    check(loads and len(loads) <= out['adjust_calls'] and 'Tuning Finished' in log,
          'incomplete native tuning log')
    # The optimizer withdraws a stripe, then chooses all its assignments again.
    # Keep the inputs to this step as evidence, separately from its elapsed time.
    tables = re.findall(r'Init: after withdraw[^\n]*\nIN: *([\d ]+)\nOUT: *([\d ]+)', log)
    check(len(tables) == len(loads) and
          all(len(line.split()) == r['n'] + 1 for table in tables for line in table),
          'incomplete load table in native log')
    out.update(load_before=loads[0][0], load_after=loads[-1][1],
               empty_on_adjust=all(int(num) == 0 for table in tables for line in table
                                   for num in line.split()),
               no_better=all(b >= a for a,b in loads), tuning_rounds=len(loads))
    check(min(min(a,b) for a,b in loads) == out['max_node_packets'],
          'measured peak packet count differs from selected assignment')
    return out


def aggregate(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row['k'],row['position']].append(row)
    result = []
    for key in sorted(grouped, key=lambda p: (p[0], p[1]=='high')):
        batch = grouped[key]
        out = {field: batch[0][field] for field in ('k','alpha','position','failed','read_extents',
                                                   'graph_nodes','compute_vertices')}
        valid = [r for r in batch if r['status'] == 'completed']
        out.update(attempts=len(batch), completed=len(valid), timeouts=sum(r['status']=='timeout' for r in batch),
                   interrupted=sum(r['status']=='interrupted' for r in batch))
        if valid:
            for name in TIMES + EXTRA:
                out[name] = fmean(r[name] for r in valid)
            for name in ('schedule','prepare','adjust','init'):
                out[name+'_pct'] = 100 * out[name+'_s'] / out['total_s']
            for name in ('schedule_pct','total_s','compute_nodes','adjust_calls','load_before',
                         'load_after','packets','sink_packets','tasks'):
                vals = [r[name] for r in valid]
                out[name+'_min'] = min(vals)
                out[name+'_max'] = max(vals)
                out[name+'_median'] = median(vals)
            out['no_better_count'] = sum(r['no_better'] for r in valid)
            out['empty_on_adjust_count'] = sum(r['empty_on_adjust'] for r in valid)
        result.append(out)
    return result


def save_table(name, rows):
    with (OUT / name).open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        writer.writeheader()
        writer.writerows(rows)


def main():
    protocol = json.loads((RUN / 'protocol.json').read_text())
    for config in ['probe', 'hyper']:
        if config == 'probe':
            check(digest(EXP/'results/build/probe/NativeProbe') == protocol['native_probe_sha256'], 'probe changed')
        else:
            manifest = json.loads((EXP/'results/build/hyper/manifest.json').read_text())
            for file, sha in manifest['hashes'].items():
                check(digest(EXP/file) == sha, f'build file changed: {file}')
    rows = []
    for r in protocol['cases']:
        hashes = json.loads((RUN/'prepare'/Path(r['dataset']).parent.name/'hyper-sha256.json').read_text())
        for name, sha in hashes.items():
            check(digest(ROOT/r['dataset']/name) == sha, 'encoded inputs changed')
        for rep in range(1,r['repeats']+1):
            case = RUN/'matrix'/f'rep-{rep}'/f"{r['k']}+4-{r['position']}"
            row = inspect(case)
            check(row['case'] == r['case'] and row['repeat'] == rep, 'case identifier mismatch')
            rows.append(row)
    check(len(list((RUN/'matrix').glob('rep-*/*/result.json'))) == len(rows), 'unexpected record')
    rows.sort(key=lambda r: (r['k'], r['position']=='high', r['repeat']))
    summary = aggregate(rows)
    OUT.mkdir(exist_ok=True,parents=True)
    save_table('trials.csv',rows)
    save_table('groups.csv',summary)
    write_json(OUT/'summary.json',{'counts':dict(Counter(r['status'] for r in rows)),
                                  'groups':summary,'trials':rows})
    print(Counter(r['status'] for r in rows))
    for g in summary:
        print(g['k'], g['position'], g['completed'], g.get('total_s'), g.get('schedule_pct'))


if __name__ == '__main__':
    main()
