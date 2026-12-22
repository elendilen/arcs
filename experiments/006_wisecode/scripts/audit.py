"""Reconcile source reads, received data, target timing and stored trial summaries."""
import argparse
from collections import Counter
import json
import hashlib
import platform
import subprocess

from run import RESULTS, OUT, summarize
from prepare import EXP, ROOT, B, COUNT, build, load, write

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def check_trial(row):
    path = RESULTS/'runs'/row['run']
    code,k,count,lost,rep = (row[x] for x in ('code','k','blocks','lost','rep'))
    assert row == summarize(path,code,k,count,lost,rep)
    assert row == load(path/'verified.json')
    manifest = load(path/'manifest.json')
    assert len(manifest['stripes']) == count
    cfg = load(path/'config.json')
    assert cfg['max_inflight']==min(2,count) and len(cfg['nodes'])==k+4
    assert {n['redis']['host'] for n in cfg['nodes']}=={'127.0.0.1'}
    assert len({n['redis']['port'] for n in cfg['nodes']})==k+4
    expected = Counter()
    ids = set()
    for j,s in enumerate(manifest['stripes']):
        rid=f'repair_{j:03}'
        ids.add(rid)
        for b in s['blocks']:
            i = b['index']
            assert b['node_id'] == f'n{i:03}'
            if i == lost:
                assert not (path/'data'/b['node_id']/b['key']).exists()
                continue
            n = B if code=='wise' and i%12==lost%12 else B//4
            expected[rid,i,n,n//(B//row['alpha'])] += 1
    reads=Counter()
    compute=[]
    decisions=[]
    start=[]
    end=[]
    target = f'n{lost:03}'
    for f in (path/'metrics').glob('*.jsonl'):
        for line in f.read_text().splitlines():
            event = json.loads(line)
            phase = event.get('phase')
            if phase == 'read':
                assert event['node_id'] == 'n%03d' % event['block_index']
                reads[event['request_id'],event['block_index'],event['logical_bytes'],event['read_operations']] += 1
            if phase=='decision':
                decisions.append(event['duration_ms'])
            if event['event']=='request_start':
                start.append(event['start_ns'])
            if event['event']=='request_complete':
                end.append(event['end_ns'])
            if event['node_id']==target and phase in ('fetch','decode','write','sync','hash'):
                compute.append((event['start_ns'],event['end_ns'],phase,event['request_id']))
    assert reads==expected and sum(reads.values())==(k+3)*count
    assert len(start)==len(end)==count and len(set(start))==1
    assert abs((max(end)-start[0])/1e6 - row['elapsed_ms']) < 1e-6
    compute.sort()
    assert len(compute)==5*count and all(x[1]<=y[0] for x,y in zip(compute,compute[1:]))
    assert all([x[2] for x in compute if x[3]==rid]==['fetch','decode','hash','write','sync'] for rid in ids)
    assert compute[-1][1] <= max(end)
    assert decisions
    row.update(decision_ms=sum(decisions), decision_calls=len(decisions))
    return sum(reads.values()), sum(key[3]*n for key,n in reads.items())

def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    parser=argparse.ArgumentParser()
    parser.add_argument('--partial',action='store_true')
    args=parser.parse_args()
    rows=load(RESULTS/'runs/checkpoints.json')
    checks=[check_trial(row) for row in rows]
    print('Audited', len(checks),'trials')
    if args.partial:
        return
    assert len(rows)==36
    assert {p.name for p in (RESULTS/'runs').iterdir() if p.is_dir()} == {r['run'] for r in rows}, 'review all failed attempts'
    git_files=['script/run_local.py','script/clay_tool.cc','core/worker_core.cc',
               'core/coord_core.cc','task/BlockTasks.cc','ec/ec_intf.cc','ec/clay/erasure_code_clay.cc']
    revision=subprocess.check_output(['git','log','-1','--format=%H','--',*git_files],cwd=ROOT,text=True).strip()
    receipt = dict(source_code_last_change=revision,
                   sources={p:sha(ROOT/p) for p in git_files},
                   executables={code:{exe:sha(build(code)/exe) for exe in ('coordinator','data_worker','clay_tool')}
                                for code in ('wise','clay')},
                   system=platform.system(), machine=platform.machine(),
                   processor=next(line.split(':')[1].strip() for line in open('/proc/cpuinfo') if line.startswith('model name')),
                   compiler=subprocess.check_output(['c++','-dumpfullversion'],text=True).strip(),
                   flags='Release -O3 -DNDEBUG',hosts=1,network='TCP loopback, one Redis and Worker per logical node',
                   trials=len(rows),blocks_repaired=sum(r['blocks'] for r in rows),
                   helper_read_commands=sum(n for n,_ in checks),subchunk_read_calls=sum(n for _,n in checks),
                   verified=['input file removal','per-source read and received sizes','helper identities',
                             'byte equality and SHA-256','common start and final completion',
                             'target stage serialization and sync before completion'])
    write(OUT/'audit.json',receipt)
    write(OUT/'trials.json',rows)
    print(receipt['blocks_repaired'], 'repaired blocks')

if __name__=='__main__':
    main()
