"""Run one isolated, calibrated 009 matrix, retaining all attempted repairs."""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import time

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
sys.path.insert(0, str(ROOT))
from script.run_hyper_agents import BIN, ExecutionAgent, REPAIR_LIMIT, runtime, save
from scheduler.hyper.agents import Rule, iterate

TIMEOUT = 240
B = 256 << 20
WIDTHS = [20, 24, 28, 32]


def snapshot(folder):
    sources = ['scheduler/hyper/agents.py', 'scheduler/hyper/placement.hh',
               'metrics/hyper_repair.py', 'metrics/hyper_trace.hh', 'protocol/hyper_pacing.hh',
               'script/build_hyper_agents.py', 'script/run_hyper_agents.py',
               'experiments/009_agent_repair/scripts/run.py', 'experiments/009_agent_repair/PLAN.md',
               'experiments/007_parallel_repair/source/source_manifest.json',
               'experiments/008_symmetry/source/source_manifest.json']
    files = [ROOT / name for name in sources]
    files.extend(BIN / name for name in ('hyper_single', 'prepare', 'hyper_pacing_test'))
    save(folder / 'manifest.json', dict(
        version=1, k=WIDTHS, block_bytes=B, lost=0, gbps=10, repeats=3, rounds=2,
        timeout_s=TIMEOUT, limit_bytes=REPAIR_LIMIT, cpu_affinity=sorted(os.sched_getaffinity(0)),
        cpu=next(x.split(':')[1].strip() for x in Path('/proc/cpuinfo').read_text().splitlines()
                 if x.startswith('model name')), kernel=platform.release(),
        compiler=subprocess.check_output(['g++', '-dumpfullversion'], text=True).strip(),
        sha256={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}))


def calibrate(folder):
    with (folder / 'calibration.csv').open('x') as out:
        out.write('rep,cap_gbps,direction,bytes_per_direction,ms,gbps_per_direction\n')
        for rep in range(3):
            lines = subprocess.check_output([BIN / 'hyper_pacing_test'], text=True,
                                            timeout=60, cwd=folder).splitlines()
            for row in lines:
                out.write(f'{rep},{row}\n')
                out.flush()
            if len(lines) != 8 or any(float(s.split(',')[-1]) < 9.5 for s in lines[4:]):
                raise RuntimeError('check the calibration before running repairs')
            print('calibration', rep, [s.split(',')[-1] for s in lines[4:]], flush=True)


def run_case(k, folder, healthy, truth):
    case = dict(n=k+4, k=k, block_bytes=B, lost=0)
    start = time.perf_counter_ns()
    save(folder / 'request.json', case)
    executor = ExecutionAgent(case, folder, TIMEOUT, healthy, truth, gbps=10)
    ledger = []
    history = {}
    prepared = time.perf_counter_ns()
    print('prepared', k, flush=True)

    def execute(name, rule, rep):
        result = executor(name, rule, rep)
        ledger.append(result is not None)
        print(k, name, rep, round(result.elapsed_ms, 3) if result else 'FAILED', flush=True)
        return result

    def record(event):
        with (folder / 'rounds.jsonl').open('a') as log:
            log.write(json.dumps(event, allow_nan=False) + '\n')
        for c in event.get('candidates', []):
            if c['accepted']:
                history[c['name']] = c

    winner = iterate(execute, record, 2, 3)
    searched = time.perf_counter_ns()
    base = history['00-hyper']
    other = [c for name, c in history.items() if name != '00-hyper']
    if not other:
        raise RuntimeError('no verified agent challenger')
    agent = min(other, key=lambda c: c['median_ms'])
    selection = dict(winner=winner.name, policy=asdict(winner.rule), case=case,
                     assignment=winner.sample.assignment, median_ms=winner.median_ms,
                     challenger=agent['name'], preparation_ns=prepared-start,
                     search_ns=searched-prepared)
    save(folder / 'selected.json', selection)
    for rep, order in enumerate(('HAU', 'AUH', 'UHA')):
        for arm in order:
            chosen = agent if arm == 'A' else base
            executor.expected = chosen['assignment']
            executor.gbps = 0 if arm == 'U' else 10
            execute('replay-' + arm, Rule(**chosen['rule']), rep)
    return dict(status='complete' if all(ledger) else 'partial', attempted=len(ledger),
                verified=sum(ledger), elapsed_ns=time.perf_counter_ns()-start)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--k', type=int, nargs='+', choices=WIDTHS, default=WIDTHS)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(exist_ok=False, parents=True)
    snapshot(out)
    calibrate(out)
    success = True
    for k in args.k:
        folder = out / f'k{k}'
        folder.mkdir()
        save(folder / 'status.json', dict(status='incomplete'))
        try:
            with runtime.mem('healthy') as healthy, runtime.mem('truth') as truth:
                result = run_case(k, folder, healthy, truth)
            success &= result['status'] == 'complete'
            save(folder / 'status.json', result)
        except BaseException as exc:
            save(folder / 'status.json', dict(status='error', error=repr(exc)))
            if not isinstance(exc, Exception):
                raise
            print(k, repr(exc), file=sys.stderr, flush=True)
            success = False
    if not success:
        raise SystemExit('one or more samples failed, inspect raw logs')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main()
