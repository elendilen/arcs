"""Prepare eight deterministic stripes once for each code, outside repair timing."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
B = 8 * 2**20
COUNT = 8

def load(path):
    return json.loads(path.read_text())

def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.new')
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + '\n')
    tmp.replace(path)

def build(code):
    return (ROOT if code == 'clay' else EXP) / 'build'

def dataset(code, k):
    return EXP / 'data' / f'{code}{k}'

def prepare(code, k):
    out = dataset(code, k)
    manifest = out / 'manifest.json'
    if not manifest.exists():
        out.mkdir(parents=True, exist_ok=False)
        nodes = []
        for i in range(k + 4):
            name = f'n{i:03}'
            (out / name).mkdir()
            nodes.append(dict(id=name, redis=dict(host='127.0.0.1', port=18000+i, password=''), data_dir=name))
        config = dict(schema_version=1, run_id=f'{code}{k}', name_space='arcs',
                      control=nodes[0]['redis'], nodes=nodes, worker_threads=2,
                      worker_queue_limit=128, worker_memory_bytes=8<<30, max_inflight=2,
                      memory_budget_bytes=8<<30, io_timeout_ms=3000,
                      data_ttl_seconds=1800, metrics_dir='metrics')
        write(out/'config.json', config)
        with (out/'generate.log').open('w') as log:
            subprocess.run([build(code)/'clay_tool', 'generate', out/'config.json', manifest,
                            str(k), str(COUNT), str(B)], check=True, stdout=log, stderr=subprocess.STDOUT)
    stripes = load(manifest)['stripes']
    assert len(stripes) == COUNT
    total = parity = allocated = 0
    hashes = []
    for s in stripes:
        assert (s['k'], s['m'], s['block_bytes']) == (k, 4, B)
        assert sorted(b['index'] for b in s['blocks']) == list(range(k+4))
        for b in s['blocks']:
            f = out / b['node_id'] / b['key']
            st = f.stat()
            assert st.st_size == B and hashlib.sha256(f.read_bytes()).hexdigest() == b['sha256']
            total += st.st_size
            allocated += st.st_blocks * 512
            if b['index'] >= k:
                parity += st.st_size
            else:
                hashes.append(b['sha256'])
    info = dict(code=code, k=k, stripes=COUNT, block_bytes=B, data_bytes=total-parity,
                parity_bytes=parity, logical_bytes=total, allocated_bytes=allocated,
                data_digest=hashlib.sha256(''.join(hashes).encode()).hexdigest())
    write(EXP / f'results/analysis/storage_{code}{k}.json', info)
    print(info, flush=True)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('code', choices=['clay','wise'])
    parser.add_argument('k', type=int, choices=[20,32])
    args = parser.parse_args()
    prepare(args.code, args.k)
