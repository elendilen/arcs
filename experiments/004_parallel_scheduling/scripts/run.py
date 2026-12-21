#!/usr/bin/env python3
"""Experiment 004. Run check/screen/confirm/network in order, resuming completed trials."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import argparse
import fcntl
import json
import math
import os
import random
import signal
import statistics
import threading
import time
import traceback

EXP = Path(__file__).resolve().parents[1]
RESULTS = EXP / 'results'
STAGES = ('check', 'screen', 'confirm', 'network')
SEED = 20261214
DYNAMIC = ('b1', 'b16', 'b256', 'guided')
STANDARD = ('static', *DYNAMIC)
POLICIES = (*STANDARD, 'adaptive')
SCENES = [(lost, load) for lost in [0, 39] for load in ['idle', 'busy']]
BASE_CPUS = (8, 44)
REPS = {'check': 1, 'screen': 3, 'confirm': 5, 'network': 5}


def scene(lost, load):
    return f'{lost}_{load}'


def trial(stage, k, lost, p, load, policy, repeat, replay=False):
    key = f'{stage}_k{k}_l{lost:02}_p{p:02}_{load}_{policy}_r{repeat}'
    if replay:
        key += '_replay'
    return dict(stage=stage, k=k, lost=lost, p=p, load=load, policy=policy,
                round=repeat, replay=replay, key=key)


def matrix(stage, repeat, selection=None):
    """Randomize independent units only, retaining adjacent online → replay pairs."""
    pairs = []
    def add(k, lost, p, load, policy, replay=False):
        unit = [trial(stage, k, lost, p, load, policy, repeat)]
        if replay:
            unit.append(trial(stage, k, lost, p, load, policy, repeat, True))
        pairs.append(unit)

    if stage == 'check':
        for lost in (0, 39):
            add(36, lost, 1, 'idle', 'serial')
            add(36, lost, 1, 'idle', 'static')
            add(36, lost, 8, 'idle', 'b1', True)
        for k in (24, 28, 32):
            add(k, 0, 8, 'idle', 'static')
        return pairs
    if stage == 'screen':
        # p=8, first data, idle overlaps the scaling and scenario subsets.
        for p in (1, 4, 16):
            for policy in STANDARD:
                add(36, 0, p, 'idle', policy,
                    policy == 'b1' or (p > 1 and policy in DYNAMIC))
        for k in (24, 28, 32):
            for policy in ('static', 'b1', f'b{4**((k-20)//4)}'):
                add(k, 0, 8, 'idle', policy)
        for lost, load in SCENES:
            for policy in POLICIES:
                add(36, lost, 8, load, policy, policy in DYNAMIC)
    else:
        for lost, load in SCENES:
            name = scene(lost, load)
            policies = {selection['common'], selection['selected'][name]}
            replay = set()
            if stage == 'network':
                add(36, lost, 1, load, 'serial')
                replay = set(selection['replay'][name])
                policies.update({'b1', *replay})
            for policy in sorted(policies):
                add(36, lost, 8, load, policy, policy in replay)
    random.Random(f'{SEED}/{stage}/{repeat}').shuffle(pairs)
    return pairs


def lanes(stage, repeat, selection=None):
    """Every scene/round uses one socket for all methods. Swap physical lanes by round."""
    jobs = [[] for _ in range(1 if stage == 'network' else 2)]
    for unit in matrix(stage, repeat, selection):
        row = unit[0]
        k, lost, load, p = (row[key] for key in ('k', 'lost', 'load', 'p'))
        if stage == 'check':
            lane = int(lost == 39 or k == 32)
        elif stage == 'network':
            lane = 0
        else:
            idx = SCENES.index((lost, load))
            # The serial-sized p=1 screen is the longest group. Share its
            # lane with smaller widths and one of the four p=8 scenarios.
            if stage == 'screen':
                if k < 36 or p == 1:
                    group = 0
                elif p == 8:
                    group = int(idx != (repeat - 1) % 4)
                else:
                    group = 1
            else:
                group = idx % 2
            lane = (group + repeat - 1) % 2
        jobs[lane].extend(unit)
    return jobs


def freeze(rows):
    by_key = {r['key']: r['decode_s'] for r in rows
              if r['stage'] == 'screen' and r['status'] == 'passed'}
    selected, replay, ratios, timings, gains = {}, {}, {}, {}, {}
    for lost, load in SCENES:
        name = scene(lost, load)
        timings[name], gains[name], replay[name] = {}, {}, []
        for pol in POLICIES:
            def times(is_replay):
                return [by_key[trial('screen', 36, lost, 8, load, pol, rnd, is_replay)['key']]
                        for rnd in range(1, 4)]
            online = times(False)
            timings[name][pol] = statistics.median(online)
            if pol in DYNAMIC:
                delta = [1 - b/a for a, b in zip(online, times(True))]
                gains[name][pol] = delta
                if (statistics.median(delta) >= .1 - 1e-12 and sum(d > 0 for d in delta) >= 2):
                    replay[name].append(pol)
        best = min(POLICIES, key=lambda pol: (timings[name][pol], pol))
        selected[name] = best
        ratios[name] = {pol: t / timings[name][best] for pol, t in timings[name].items()}
    scores = {pol: statistics.mean(s[pol] for s in ratios.values()) for pol in POLICIES}
    common = min(POLICIES, key=lambda pol: (scores[pol], pol))
    return dict(common=common, selected=selected, replay=replay, scores=scores,
                median_decode_s=timings, replay_gains=gains)


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, record):
    temp = path.with_suffix('.tmp')
    with temp.open('w') as file:
        json.dump(record, file, indent=2, allow_nan=False)
        file.write('\n')
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)


class Runner:
    """The caller holds the directory lock. Never reuse an attempt directory."""
    def __init__(self, root, execute):
        self.root, self.execute = root, execute
        self.raw = root / 'raw'
        self.raw.mkdir(parents=True, exist_ok=True)
        self.log = root / 'trials.jsonl'
        self.mutex = threading.Lock()
        self.stop = threading.Event()
        self.passed, self.ids = {}, set()
        if self.log.exists():
            for line in self.log.read_text().splitlines():
                self.index(json.loads(line))
        for path in sorted(root.glob('active_*.json')):
            row = json.loads(path.read_text())
            if row['id'] not in self.ids:
                self.commit(row, 'interrupted', error='runner stopped before trial completion')
            path.unlink()

    def index(self, row):
        if row['id'] in self.ids:
            raise ValueError('duplicate attempt ' + row['id'])
        self.ids.add(row['id'])
        if row['status'] == 'passed':
            if row['key'] in self.passed:
                raise ValueError('duplicate success ' + row['key'])
            self.passed[row['key']] = row

    def commit(self, record, status, **details):
        row = dict(record, **details, status=status, ended_utc=now())
        with self.mutex:
            with self.log.open('a') as file:
                file.write(json.dumps(row, allow_nan=False) + '\n')
                file.flush()
                os.fsync(file.fileno())
            self.index(row)
            print(row['ended_utc'], row['id'], status, row.get('decode_s'), row.get('total_s'),
                  row.get('error', ''), flush=True)

    def run_lane(self, lane, specs):
        active = self.root / f'active_{lane}.json'
        for spec in specs:
            if self.stop.is_set():
                return
            key = spec['key']
            if key in self.passed:
                continue
            attempt = 1
            while True:
                ident = f'{key}__a{attempt:02}'
                work = self.raw / ident
                if not work.exists() and ident not in self.ids:
                    break
                attempt += 1
            cpus = list(range(BASE_CPUS[lane], BASE_CPUS[lane]+spec['p']))
            row = dict(spec, id=ident, cpus=cpus, started_utc=now())
            trace = None
            if spec['replay']:
                row['online_id'] = self.passed[key.removesuffix('_replay')]['id']
                trace = self.raw / row['online_id'] / 'schedule.bin'
            save(active, row)
            before = time.monotonic()
            try:
                if trace is not None and not trace.is_file():
                    raise FileNotFoundError(trace)
                metrics = self.execute(work, dict(row), cpus, trace)
                if metrics.get('status', 'passed') not in ('success', 'passed'):
                    raise ValueError(f"executor reported {metrics['status']}")
                if any(metrics.get(k) is False for k in ('bytes_equal', 'source_missing',
                                                         'all_owned_processes_stopped')):
                    raise ValueError('executor reported a failed verification')
                for key in (['decode_s', 'total_s'] if spec['stage'] == 'network' else ['decode_s']):
                    if not math.isfinite(metrics[key]) or metrics[key] <= 0:
                        raise ValueError(f'invalid {key}')
                outcome = {**metrics, **row, 'launcher_s': time.monotonic()-before}
                outcome.pop('status', None)
                json.dumps(outcome, allow_nan=False)
            except BaseException as exc:
                self.stop.set()
                status = 'interrupted' if isinstance(exc, (KeyboardInterrupt, SystemExit)) else 'failed'
                self.commit(row, status, error=str(exc), traceback=traceback.format_exc(),
                            launcher_s=time.monotonic()-before)
                active.unlink()
                raise
            self.commit(outcome, 'passed')
            active.unlink()

    def stage(self, stage):
        selection = None
        if stage in ('confirm', 'network'):
            selection = self.selection()
        previous = {'screen': 'check', 'confirm': 'screen', 'network': 'confirm'}.get(stage)
        if previous:
            self.require_stage(previous, selection)
        for repeat in range(1, REPS[stage]+1):
            jobs = lanes(stage, repeat, selection)
            print(now(), stage, 'round', repeat, 'pending',
                  sum(s['key'] not in self.passed for seq in jobs for s in seq), flush=True)
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                futures = [pool.submit(self.run_lane, i, seq) for i, seq in enumerate(jobs)]
                for future in futures:
                    future.result()
            if self.stop.is_set():
                raise KeyboardInterrupt('stop requested; finished current trials')
        self.require_stage(stage, selection)
        if stage == 'screen':
            selection = self.selection()
            print('Frozen decisions:', selection['common'], selection['selected'], selection['replay'], flush=True)
        print(now(), stage, 'complete', flush=True)

    def require_stage(self, stage, selection=None):
        needed = {s['key'] for rep in range(1, REPS[stage]+1)
                  for pair in matrix(stage, rep, selection) for s in pair}
        if needed - self.passed.keys():
            raise RuntimeError(f'Incomplete {stage}, missing {len(needed - self.passed.keys())} trials')

    def selection(self):
        self.require_stage('screen')
        path = self.root / 'selection.json'
        selection = freeze(self.passed.values())
        if path.exists():
            if json.loads(path.read_text()) != selection:
                raise RuntimeError('Stored selection differs from recorded screen results')
        else:
            save(path, selection)
        return selection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stages', nargs='+', choices=STAGES)
    args = parser.parse_args()
    from execute import execute
    RESULTS.mkdir(parents=True, exist_ok=True)
    with (RESULTS / '.runner.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runner = Runner(RESULTS, execute)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: runner.stop.set())
        for stage in args.stages:
            runner.stage(stage)


if __name__ == '__main__':
    main()
