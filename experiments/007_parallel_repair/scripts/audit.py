"""Independently check endpoint counts, original data, placement and timestamps."""
from collections import Counter
import argparse
import csv
import json
import subprocess
from run import ANALYSIS, RUNS, save, matrix
from build import EXP, sha

MIB=1<<20


def load(path):
    return json.loads(path.read_text())


def validate_stripe(r,k,lost,mode):
    n=k+4
    endpoints=r['endpoints']
    spare=n+r['stripe']%2
    assert len(endpoints)==n+2 and r['target']==spare
    is_wise=mode!='hyper'
    sib=[i for i in range(n) if i!=lost and i%12==lost%12]
    for i,(rd,tx,rx,wr,ops) in enumerate(endpoints):
        healthy=i<n and i!=lost
        full=i in sib and is_wise
        assert rd==(8 if full else 2)*MIB*healthy
        ranges=1 if full else 4**(2-(lost%12)//4 if is_wise else lost//4)
        assert ops==ranges*healthy
        assert wr==8*MIB*(i==spare)
        if not healthy and i!=spare:
            assert tx==rx==0
        if i==spare:
            assert not tx
        if is_wise and healthy:
            assert tx==rd
            if mode=='rb' or not full:
                assert rx==0
    assert sum(e[0] for e in endpoints)==r['read_bytes']
    assert sum(e[1] for e in endpoints)==sum(e[2] for e in endpoints)==r['network_bytes']
    assert max(max(e[1:3]) for e in endpoints)==r['peak_bytes']
    assert sum(e[4] for e in endpoints)==r['ranges']
    assert endpoints[spare][2]==r['target_bytes']
    if is_wise:
        assert r['network_bytes']==r['read_bytes']
        if mode=='rb':
            assert r['target_bytes']==r['network_bytes']
            matches=r['matching']
            assert len(matches)==r['target_bytes']//(2*MIB)
            assert all(a!=b and min(a,b)>=0 for a,b in matches)
            for column in zip(*matches):
                assert Counter(column)=={i:4 if i in sib else 1 for i in range(n) if i!=lost}
        else:
            assert r['relays']==sib
            assert r['target_bytes']==MIB*(22+8*(len(sib) if mode=='ppr' else 1))
            assert r['frames_per_relay']==(256 if mode=='rp' else 1)
            if mode=='ppr' and len(sib)==2:
                assert r['send_intervals_ms'][1][1]>=r['first_partial_received_ms']
    else:
        assert r['target_bytes']==8*MIB


def row(folder,status,first_run=False):
    trace=load(folder/'trace.json')
    k,lost,count,mode,rep=(status[j] for j in ['k','lost','count','mode','rep'])
    assert all(status[j]==trace[j] for j in ['k','lost','count','mode'])
    execs=trace['execution']
    steps=trace['steps']
    assert len(execs)==len(steps)==max(1,count//2)
    records=[r for b in execs for r in b['stripes']]
    assert [r['stripe'] for r in records]==list(range(count))
    helpers=folder/'helpers'
    assert {f.name for f in helpers.iterdir()}=={f'{s}-{p}' for s in range(count) for p in range(k+4) if p!=lost}
    hashes=load(EXP/'data'/str(k)/'sha256.json')
    for s,r in enumerate(records):
        validate_stripe(r,k,lost,mode)
        recovered=(folder/f'{s}.bin').read_bytes()
        original=(EXP/'data'/str(k)/'wise'/f'{s}-{lost}').read_bytes()
        assert recovered==original
        assert sha(recovered)==status['sha256'][s]==hashes[f'wise/{s}-{lost}']
    assert trace['total_ms']==execs[-1]['end_ms']==status['ms']
    assert trace['graph_ms']<=steps[0]['start_ms']
    if mode=='hyper':
        assert abs(sum(trace[key] for key in ('metadata_ms','join_ms','topo_ms'))-trace['graph_ms'])<1e-4
        assert trace['vertices']==trace['operations']+(k+3)*4**((k+4)//4-1)+1
    intervals=[]
    for i,(p,e) in enumerate(zip(steps,execs)):
        a,b,c=p['start_ms'],p['decision_end_ms'],p['end_ms']
        assert a<=b<=c<=e['start_ms']<e['end_ms']
        if i:
            assert steps[i-1]['end_ms']<=a and execs[i-1]['end_ms']<=e['start_ms']
        if mode=='rb':
            assert e['stripes'][0]['matching']==e['stripes'][1]['matching']
        intervals.append((a,b,c))
    elapsed=trace['total_ms']
    data=sum(e['end_ms']-e['start_ms'] for e in execs)
    def overlap(a,b):
        return sum(max(0,min(b,e['end_ms'])-max(a,e['start_ms'])) for e in execs)
    decision=sum(b-a for a,b,c in intervals)
    packing=sum(c-b for a,b,c in intervals)
    covered1=sum(overlap(a,b) for a,b,c in intervals)
    covered2=sum(overlap(b,c) for a,b,c in intervals)
    exposed=trace['graph_ms']+decision+packing-covered1-covered2
    gap=elapsed-data-exposed
    assert gap>=-1e-4
    def mib(key):
        return sum(r[key] for r in records)/MIB
    batch_peak=max(max(sum(r['endpoints'][p][j] for r in batch['stripes'])
                       for j in (1,2) for p in range(k+6)) for batch in execs)/MIB
    sender_peak=max(max(sum(r['endpoints'][p][1] for r in batch['stripes'])
                        for p in range(k+4)) for batch in execs)/MIB
    evidence=None
    if mode in ('ppr','rp'):
        r=records[0]
        stamp=r['first_partial_received_ms']
        if first_run and mode=='rp' and k==32:
            assert stamp<0  # the first instrumentation read the wrong hop
        else:
            assert execs[0]['start_ms']<=stamp<=execs[0]['end_ms']
            if mode=='rp':
                evidence=r['send_intervals_ms'][0][2]-stamp
    return dict(k=k,lost=lost,blocks=count,method=mode,repeat=rep,total_ms=elapsed,
                mib_s=count*8000/elapsed,graph_ms=trace['graph_ms'],metadata_ms=trace['metadata_ms'],
                joins_ms=trace['join_ms'],topology_ms=trace['topo_ms'],decision_ms=decision,
                assembly_ms=packing,execution_ms=data,overlap_ms=covered1+covered2,
                visible_decision_ms=decision-covered1,visible_assembly_ms=packing-covered2,
                visible_prep_ms=exposed,other_ms=gap,prep_percent=100*exposed/elapsed,
                vertices=trace['vertices'],operations=trace['operations'],
                coloring_passes=sum(s['passes'] for s in steps),read_mib=mib('read_bytes'),
                sent_mib=mib('network_bytes'),target_mib=mib('target_bytes'),peak_batch_mib=batch_peak,
                max_helper_sent_mib=sender_peak,
                ranges=sum(r['ranges'] for r in records),rp_remaining_ms=evidence)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('group',nargs='?')
    parser.add_argument('--initial',action='store_true')
    args=parser.parse_args()
    folder=RUNS/args.group if args.group else max(RUNS.glob('main-*'))
    manifest=load(folder/'index.json')
    matrix_cases=list(matrix())
    assert manifest['cases']==[list(e) for e in matrix_cases]
    prefix='initial_' if args.initial else ''
    checks=load(ANALYSIS/(prefix+'placement_checks.json'))
    assert checks['binary']==manifest['binary'] and all(x['mismatches']==0 for x in checks['cases'])
    assert len(manifest['trials'])==len(matrix_cases)
    assert all(s['status']=='passed' for s in manifest['trials']), 'Review failed attempts before aggregating.'
    rows=[]
    for case,trial in zip(matrix_cases,manifest['trials']):
        k,lost,count,mode,rep=case
        base=folder/f'{k}-{lost}-{count}-{mode}-r{rep}'
        assert load(base/'status.json')==trial
        rows.append(row(base,trial,args.initial))
    with (ANALYSIS/(prefix+'trials.csv')).open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    summary=dict(run=folder.name,unix_kernel=manifest['kernel'],cpu_count=len(manifest['cpus']),
                 compiler=subprocess.check_output(['g++','-dumpfullversion'],text=True).strip(),
                 binary=manifest['binary'],trials=len(rows),failures=0,
                 verified_mib=sum(r['blocks'] for r in rows)*8,verified_blocks=sum(r['blocks'] for r in rows),
                 comparisons=sum(c['vertices_checked'] for c in checks['cases']),
                 early_rp_frames=sum(r['rp_remaining_ms']>0 for r in rows if r['rp_remaining_ms'] is not None),
                 input_manifest_sha256={k:sha((EXP/'data'/str(k)/'sha256.json').read_bytes()) for k in [20,32]},
                 source_manifest_sha256=sha((EXP/'source/source_manifest.json').read_bytes()))
    if args.initial:
        summary['invalid_timestamps']='Six 32+4 RP first-arrival stamps unavailable. Repeated the entire matrix.'
    save(ANALYSIS/(prefix+'audit.json'),summary)
    print(summary)

if __name__=='__main__':
    main()
