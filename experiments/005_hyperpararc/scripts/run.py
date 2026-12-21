#!/usr/bin/env python3
"""Online repair only. Each lane owns one port and eight distinct physical cores."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import signal
from prepare import RUN
from runner import STOP, trial


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('--suite', choices=['smoke', 'matrix'], required=True)
    cli.add_argument('--port', type=int, default=26840)
    args = cli.parse_args()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: STOP.set())
    cases = json.loads((RUN / 'protocol.json').read_text())['cases']
    def lane(index):
        cores = (index % 4) * 8 + ((index // 4 + index % 4) % 2) * 36
        cpus = list(range(cores, cores + 8))
        if not set(cpus) <= os.sched_getaffinity(0):
            raise RuntimeError('select available CPU sets on this machine before running')
        position = ('low', 'high')[index // 4]
        repeat = index % 4
        for k in ([8] if args.suite == 'smoke' else [24] if repeat == 3 else [20,16,12,8]):
            if STOP.is_set():
                break
            row = next(r for r in cases if r['position'] == position and r['k'] == k)
            rep = 1 if k == 24 else repeat + 1
            dest = RUN / args.suite / f'rep-{rep}' / f'{k}+4-{position}'
            print(f'Start {dest.relative_to(RUN)} on {cpus}', flush=True)
            result = trial(dict(row, repeat=rep, suite=args.suite, mode='PARALLEL_TUNING'),
                           dest, cpus, args.port + index, detailed=True)
            if result['status'] not in ('completed', 'timeout'):
                print('Check logs for', dest, result.get('error'), flush=True)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lane, [4] if args.suite == 'smoke' else range(8)))


if __name__ == '__main__':
    main()
