#!/usr/bin/env python3
"""Offline policy search or frozen replay on one real HyperParaRC repair at a time."""
import argparse
from dataclasses import asdict
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / 'build/hyper_agents'
sys.path.insert(0, str(ROOT))
from metrics.hyper_repair import compare_output, measure, require
from scheduler.hyper.agents import Rule, iterate

# Only reuse 008's short-lived Redis and memfd helpers. Never run its experiment
# matrix or write to its source, results, or build directories.
spec = importlib.util.spec_from_file_location('runner008', ROOT / 'experiments/008_symmetry/scripts/run.py')
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)
DRIVER = BIN / 'hyper_single'
MIB = 1 << 20
REPAIR_LIMIT = 32 << 30


def save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    tmp.replace(path)


def run_child(cmd, folder, fds, timeout, memory_limit=REPAIR_LIMIT):
    # The 008 controller and its worker process each get the same address-space
    # limit. Terminate the entire group on timeout, including a blocked worker.
    with (folder / 'process.log').open('wb') as log:
        proc = subprocess.Popen(['prlimit', f'--as={memory_limit}', '--core=0', '--', *map(str, cmd)],
                                cwd=folder, pass_fds=fds, stdout=log, stderr=log, start_new_session=True)
        try:
            if proc.wait(timeout=timeout):
                raise RuntimeError(f'child exit {proc.returncode}, see {folder / "process.log"}')
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise


class ExecutionAgent:
    """Each call starts a fresh controller and isolated transport on sealed input."""
    def __init__(self, case, folder, timeout, healthy, truth, expected=None, gbps=0):
        self.case, self.folder, self.timeout = case, folder, timeout
        self.healthy, self.truth = healthy, truth
        self.expected = expected
        self.gbps = gbps
        n, k, size, lost = (case[key] for key in ('n', 'k', 'block_bytes', 'lost'))
        # Input preparation needs scratch for twice the padded stripe, outside
        # the timed controller and worker processes.
        padded = ((n + 3) // 4) * 4
        run_child([BIN / 'prepare', n, k, size, 1, lost, healthy, truth, 1],
                  folder, (healthy, truth), timeout, max(REPAIR_LIMIT, 2*padded*size + (2 << 30)))
        for fd in (healthy, truth):
            fcntl.fcntl(fd, fcntl.F_ADD_SEALS,
                        fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL)
        for offset in range(0, size, MIB):
            require(os.pread(healthy, MIB, lost*size+offset) == bytes(MIB), 'lost block exposed')
        row = subprocess.check_output([DRIVER, str(n), '1', str(lost), 'placements'],
                                      cwd=folder, text=True, timeout=timeout)
        self.physical = list(map(int, row.strip().split(',')[3:]))
        save(folder / 'placement.json', self.physical)
        self.cpus = ','.join(map(str, sorted(os.sched_getaffinity(0))))

    def __call__(self, name, rule, repeat):
        n, k, size, lost = (self.case[key] for key in ('n', 'k', 'block_bytes', 'lost'))
        folder = self.folder / f'{name}-{repeat:02d}'
        folder.mkdir()
        save(folder / 'policy.json', asdict(rule))
        path = folder / 'trial.json'
        save(path, {'status': 'incomplete', 'data_gbps': self.gbps})
        runtime.BIN = folder
        try:
            with runtime.mem('restored') as out, runtime.redis(self.cpus) as port:
                os.ftruncate(out, size)
                # Fast = 1, one cold stripe. Do not pass the truth descriptor.
                run_child([DRIVER, n, k, size, 1, lost, port, self.healthy, out, 1, 0, 0, self.gbps],
                          folder, (self.healthy, out), self.timeout)
                digest = compare_output(self.truth, out, size)
                ctl = json.loads((folder / 'control.json').read_text())
                wrk = json.loads((folder / 'worker.json').read_text())
                require(wrk['data_gbps'] == self.gbps, 'unexpected network setting')
                sample, phases = measure(self.case, self.physical, ctl, wrk)
                if self.expected is not None:
                    require(sample.assignment == self.expected, 'frozen assignment changed on replay')
            save(path, dict(status='verified', data_gbps=self.gbps, sha256=digest,
                            measurement=asdict(sample), phases_ms=phases))
            return sample
        except Exception as exc:
            status = 'timeout' if isinstance(exc, subprocess.TimeoutExpired) else 'failed'
            save(path, dict(status=status, data_gbps=self.gbps, error=f'{type(exc).__name__}: {exc}'))
            print(f'{name}/{repeat}: {status}: {exc}', file=sys.stderr)
            return None


def run(args, case, initial, expected):
    folder = args.work_dir.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    start = perf_counter_ns()
    save(folder / 'request.json', dict(case=case, mode=args.mode, rounds=args.rounds,
         repeats=args.repeats, timeout_s=args.timeout, repair_limit_bytes=REPAIR_LIMIT, data_gbps=args.gbps,
         cpu_affinity=sorted(os.sched_getaffinity(0)), graph='008-hyper-fast',
         sha256={path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in (DRIVER, BIN / 'prepare', ROOT / 'scheduler/hyper/agents.py',
                              ROOT / 'metrics/hyper_repair.py', Path(__file__))}))

    def record(event):
        with (folder / 'rounds.jsonl').open('a') as log:
            log.write(json.dumps(event, allow_nan=False) + '\n')
        if args.mode == 'verify':
            candidates = event.get('candidates', [])
            require(len(candidates) == (2 if event['round'] else 1)
                    and all(c['accepted'] for c in candidates), 'agent loop verification failed')

    try:
        with runtime.mem('healthy') as healthy, runtime.mem('truth') as truth:
            executor = ExecutionAgent(case, folder, args.timeout, healthy, truth, expected, args.gbps)
            winner = iterate(executor, record, args.rounds, args.repeats, initial)
            if args.mode != 'verify':
                save(folder / 'selected.json', dict(case=case, policy=asdict(winner.rule),
                     name=winner.name, median_ms=winner.median_ms, assignment=winner.sample.assignment))
        save(folder / 'status.json', dict(status='complete', wall_ns=perf_counter_ns()-start))
        print(f'{args.mode} complete: {folder}')
    except BaseException as exc:
        save(folder / 'status.json', dict(status='failed', error=str(exc), wall_ns=perf_counter_ns()-start))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('verify', 'search', 'replay'))
    parser.add_argument('--work-dir', type=Path, required=True)
    parser.add_argument('--k', type=int, choices=[8, 10, 12, 16, 20, 24, 28, 32], default=12)
    parser.add_argument('--gbps', type=int, choices=[0, 10], default=0,
                        help='aggregate per-node payload cap in each direction, 0 for uncapped')
    parser.add_argument('--lost', type=int, default=0)
    parser.add_argument('--block-mib', type=int, default=8)
    parser.add_argument('--rounds', type=int)
    parser.add_argument('--repeats', type=int)
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--policy', type=Path, help='selected.json from search, for replay')
    args = parser.parse_args()
    if not __debug__:
        parser.error('use Python with assertions enabled for the 008 Redis helper')
    if (args.mode == 'replay') != bool(args.policy):
        parser.error('only replay requires --policy')
    if args.mode != 'search' and args.rounds is not None:
        parser.error('--rounds applies to search only')
    if args.mode == 'verify' and args.repeats is not None:
        parser.error('verify runs each rule once')
    if args.mode == 'search':
        args.rounds = 2 if args.rounds is None else args.rounds
        if args.rounds < 1:
            parser.error('search requires at least one round')
    else:
        # A smoke test exercises the real loop once without publishing a winner.
        args.rounds = 1 if args.mode == 'verify' else 0
    if args.repeats is None:
        args.repeats = 3 if args.mode == 'search' else 1
    n = args.k + 4
    size = args.block_mib * MIB
    alpha = 4 ** ((n + 3) // 4)
    if not (0 <= args.lost < n and 32*alpha <= size <= 256*MIB and args.timeout > 0 and args.repeats > 0):
        parser.error('check lost column, block size (32 B/subchunk to 256 MiB/block), timeout and repeats')
    case = dict(n=n, k=args.k, block_bytes=size, lost=args.lost)
    initial = Rule()
    expected = None
    if args.policy:
        saved = json.loads(args.policy.read_text())
        if saved['case'] != case or set(saved['policy']) != {'peak', 'traffic', 'compute'}:
            parser.error('the frozen policy must match the repair case and weight schema')
        initial = Rule(**saved['policy'])
        expected = saved['assignment']
        if not isinstance(expected, str) or len(expected) != 64:
            parser.error('missing assignment digest in the frozen policy')
    if not all(p.is_file() for p in (DRIVER, BIN / 'prepare')):
        parser.error('run python3 script/build_hyper_agents.py first')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    run(args, case, initial, expected)


if __name__ == '__main__':
    main()
