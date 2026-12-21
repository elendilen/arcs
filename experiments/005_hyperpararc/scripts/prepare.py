#!/usr/bin/env python3
"""Prepare fresh, deterministic data from HyperParaRC's own Clay encoder."""

import hashlib
import json
import os
import resource
import subprocess
import time
from pathlib import Path

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
REFERENCE = EXP / 'source' / 'HyperParaRC'
BUILD_PROBE = EXP / 'results' / 'build' / 'probe'
NATIVE_PROBE = BUILD_PROBE / 'NativeProbe'
RUN = EXP / 'results' / 'run'
BUDGET = 4 * 1024**3
CPUS = sorted(os.sched_getaffinity(0))[:8]
SEED = 20261216
MAIN_BYTES = 2 * 1024**2
MATRIX = [(k, 4, MAIN_BYTES, 'main') for k in (20, 16, 8, 12, 24)]
COMMIT = 'ab52bcbfba2448f7cefa9f184ebc83e8ee1c6d1c'
REPEATS = 3


def online_limits(k):
    return dict(repeats=1 if k == 24 else REPEATS, online_probe=(k == 24),
                timeout_seconds=3600 if k == 20 else 1200)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(path.suffix + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
    tmp.replace(path)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def limit():
    os.sched_setaffinity(0, CPUS)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (16 * 1024**3, 16 * 1024**3))


def build_probe():
    BUILD_PROBE.mkdir(parents=True, exist_ok=True)
    src = EXP / 'scripts' / 'NativeProbe.cc'
    commands = [
        ['cmake', '-S', str(REFERENCE), '-B', str(BUILD_PROBE), '-DCMAKE_BUILD_TYPE=Release',
         '-DCMAKE_CXX_FLAGS_RELEASE=-O3'],
        ['cmake', '--build', str(BUILD_PROBE), '-j', '6', '--target', 'ec'],
        ['g++', '-std=c++11', '-O3', '-I', str(REFERENCE / 'src'), str(src), '-Wl,--start-group',
         *(str(BUILD_PROBE / 'src' / name / f'lib{name}.a') for name in ['ec', 'protocol', 'util']),
         '-Wl,--end-group', '-lisal', '-lgf_complete', '-lhiredis', '-lpthread', '-o', str(NATIVE_PROBE)]
    ]
    for logfile, cmd in zip(['config.log','build.log','link.log'], commands):
        with (BUILD_PROBE / logfile).open('w') as f:
            subprocess.run(cmd, check=True, stdout=f, stderr=subprocess.STDOUT)
    write_json(BUILD_PROBE / 'manifest.json', {'commands': commands, 'reference_commit': COMMIT,
               'probe_source_sha256': digest(src), 'probe_sha256': digest(NATIVE_PROBE)})


def native_probe(command, log_dir, timeout):
    log_dir.mkdir(parents=True, exist_ok=True)
    result_path = log_dir / 'result.json'
    command = list(map(str, command))
    if result_path.exists():
        prev = json.loads(result_path.read_text())
        if prev['command'][1:] != command[1:] or prev['probe_sha256'] != digest(NATIVE_PROBE):
            raise RuntimeError(f'probe parameters changed at {log_dir}')
        return prev
    result = {'command': command, 'timeout_seconds': timeout,
              'probe_sha256': digest(NATIVE_PROBE)}
    started = time.monotonic()
    with (log_dir / 'stdout.log').open('w') as log:
        try:
            proc = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                                  preexec_fn=limit, timeout=timeout)
            result.update(status='completed' if proc.returncode == 0 else 'failed',
                          returncode=proc.returncode)
        except subprocess.TimeoutExpired:
            result['status'] = 'timeout'
    result['elapsed_seconds'] = time.monotonic() - started
    for line in (log_dir / 'stdout.log').read_text(errors='replace').splitlines():
        if line.startswith('PROBE_JSON '):
            result['probe'] = json.loads(line.removeprefix('PROBE_JSON '))
    write_json(result_path, result)
    return result


def prepare_case(k, m, block_bytes, suite):
    tag = f'{k}+{m}-{block_bytes // 1024}KiB'
    data = EXP / 'data' / tag
    data.mkdir(parents=True, exist_ok=True)
    n = k + m
    alpha = m**(n // m)
    if n % m or m != 4 or block_bytes % (32 * alpha):
        raise ValueError('this experiment uses unshortened Clay with four parity blocks')
    positions = [('low', 0), ('high', k - m)]
    log = RUN / 'prepare' / tag
    timeout = 120 if alpha <= 1024 else 1200
    hyper_data = data / 'hyper'
    rows = []
    for label, lost in positions:
        result = native_probe([NATIVE_PROBE, 'graph', n, k, alpha, lost, block_bytes, 'unused',
                               SEED + k], log / f'graph-{label}', timeout)
        graph = result.get('probe', {})
        support = 'ready'
        if result['status'] != 'completed' or not graph:
            support = 'graph_' + result['status']
        elif graph['requestor_collision']:
            support = 'requestor_id_collision'
        elif graph['real_leaves'] != (n - 1) * alpha // m:
            support = 'invalid_leaves'
        rows.append(dict(case=f'{tag}-{label}', suite=suite, k=k, m=m, n=n, alpha=alpha,
                         chunk_bytes=block_bytes, subchunk_bytes=block_bytes // alpha,
                         position=label, failed=lost, **online_limits(k),
                         system='hyper', support=support, dataset=str(hyper_data.relative_to(ROOT)),
                         graph=graph, read_extents=graph.get('extents'), real_leaves=graph.get('real_leaves'),
                         expected_read_bytes=(n - 1) * (block_bytes // m)))
    supported = [r for r in rows if r['support'] == 'ready']
    if supported:
        encoded = native_probe([NATIVE_PROBE, 'prepare', n, k, alpha, supported[0]['failed'],
                                block_bytes, hyper_data, SEED + k], log / 'encode', timeout)
        if encoded['status'] == 'completed' and encoded.get('probe', {}).get('prepared'):
            hashes = {}
            for i in range(n):
                p = hyper_data / f'stripe-0-{i}'
                b = p.read_bytes()
                if len(b) != block_bytes or len(set(b)) != 256:
                    raise ValueError(f'{p} has wrong size or fails the byte coverage check')
                hashes[p.name] = hashlib.sha256(b).hexdigest()
            if len(set(hashes.values())) != n:
                raise ValueError(f'identical inputs in {tag}')
            sha = log / 'hyper-sha256.json'
            if sha.exists() and hashes != json.loads(sha.read_text()):
                raise ValueError(f'data changed since initial encoding in {tag}')
            if not sha.exists():
                write_json(sha, hashes)
        else:
            for row in supported:
                row['support'] = 'encode_' + encoded['status']
    write_json(log / 'case.json', rows)
    print(tag, [(r['position'], r['support'], r['read_extents']) for r in rows], flush=True)
    return rows


if __name__ == '__main__':
    RUN.mkdir(parents=True, exist_ok=True)
    build_probe()
    rows = []
    for case in MATRIX:
        rows.extend(prepare_case(*case))
    write_json(RUN / 'protocol.json', {'cases': rows, 'cpus': CPUS, 'memory_budget_bytes': BUDGET,
                                     'repeats': REPEATS, 'seed': SEED, 'reference_commit': COMMIT,
                                     'native_probe_sha256': digest(NATIVE_PROBE)})
