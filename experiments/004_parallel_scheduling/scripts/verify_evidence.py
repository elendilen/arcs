"""Additional release checks on disk. Run after completing all measurements."""
import csv,hashlib,json,struct
from pathlib import Path
from statistics import median
from collections import defaultdict
from provenance import capture,sha,E,snapshot
R=E/'results'
A=R/'analysis'
def read(path):return json.loads(path.read_text())
def check_schedule(path,report):
    # Independent byte-level audit. Intervals must cover exactly [0, planes)
    # after sorting, irrespective of which process received each interval.
    raw=path.read_bytes()
    p,n=struct.unpack_from('=ii',raw)
    assert p==len(report['workers']) and n==report['planes']
    start=8
    ranges=[]
    for worker in report['workers']:
        count,=struct.unpack_from('=i',raw,start)
        assert worker['batches']==count
        start+=4
        total=0
        for a,length in struct.iter_unpack('=ii',raw[start:start+count*8]):
            assert length>0
            total+=length
            ranges.append((a,length))
        start+=count*8
        assert total==worker['planes']
    assert len(raw)==start
    end=0
    for a,length in sorted(ranges):
        assert a==end
        end+=length
    assert end==n
def main():
    capture()
    report=read(A/'report.json')
    assert report['status']=='complete'
    assert report['calibration']['status']=='complete'
    originals={}
    hashes={}
    healthy=0
    for k,lost in [(24,0),(28,0),(32,0),(36,0),(36,39)]:
        base=E.parent/'001_baseline/results/block32_mib/runs'/f'k{k}_lost{lost:02}_r1'
        stripe,=read(base/'manifest.json')['stripes']
        for b in stripe['blocks']:
            f=base/'data'/b['node_id']/b['key']
            if b['index']==lost:
                assert not f.exists()
                f=base/'validation/repair_000.original'
                originals[k,lost]=f.read_bytes()
                hashes[k,lost]=b['sha256']
            else:healthy+=1
            assert sha(f)==b['sha256']
    summary={'healthy_inputs_verified':healthy,'source_stripes':len(hashes),'network_outputs_checked_again':0,
             'schedules_independently_checked':0,'binary_replays_identical':0,'unsuccessful':[]}
    accounting=defaultdict(list)
    for root in [R,R/'calibration']:
        for r in map(json.loads,(root/'trials.jsonl').open()):
            if r['status']!='passed':
                summary['unsuccessful'].append(r['id'])
                continue
            raw=root/'raw'/r['id']
            assert hashes[r['k'],r['lost']]==r['actual_sha256']
            if r['stage']=='network':
                out=raw/r['output']
                assert out.read_bytes()==originals[r['k'],r['lost']]
                assert sha(out)==r['actual_sha256']
                summary['network_outputs_checked_again']+=1
            if r['policy']=='serial':continue
            m=read(raw/'decode.json')
            if not m['quiet']:
                check_schedule(raw/'schedule.bin',m)
                summary['schedules_independently_checked']+=1
                if r['replay']:
                    assert (raw/'schedule.bin').read_bytes()==(root/'raw'/r['online_id']/'schedule.bin').read_bytes()
                    summary['binary_replays_identical']+=1
            worker=m['workers']
            assert all(w['planes']>0 for w in worker) or m['actual_policy']!='static'
            if r['stage']=='screen' and r['k']==36 and r['p']==8 and r['load']=='busy':
                assert r['cpus'][-2:]==[r['cpus'][0]+6,r['cpus'][0]+7]
            if r['stage'] not in ('screen','network','confirm'):continue
            group=(r['stage'],r['k'],r['lost'],r['p'],r['load'],r['policy'],r['replay'])
            z={a:m[a] for a in ('loop_s','claim_max_s','tail_s','fork_and_setup_s','merge_s','reap_s',
                                'record_and_check_s','parent_peak_kib','child_cpu_s')}
            z.update(worker_decode_s=r['decode_s'],inner_decode_s=m['decode_s'],
                     bridge_inclusive_s=r['decode_s']-m['decode_s'],
                     outside_loop_s=m['decode_s']-m['loop_s'],
                     min_assigned=min(w['planes'] for w in worker),max_assigned=max(w['planes'] for w in worker),
                     worker_peak_max_kib=max(w['peak_kib'] for w in worker),
                     worker_cpu_min_s=min(w['cpu_s'] for w in worker),worker_cpu_max_s=max(w['cpu_s'] for w in worker))
            accounting[group].append(z)
    with (A/'worker_costs.csv').open('w') as f:
        w=csv.writer(f);w.writerow(['stage','k','lost','p','load','policy','replay','rounds',*z])
        for g,rows in sorted(accounting.items()):
            w.writerow([*g,len(rows),*[median(r[key] for r in rows) for key in z]])
    summary['files_verified']={str(a.relative_to(E)):sha(a) for a in [R/'trials.jsonl',R/'selection.json',R/'calibration/summary.json',A/'report.json',A/'worker_costs.csv']}
    for s in sorted((E/'scripts').glob('*.py')):
        summary['files_verified']['scripts/'+s.name]=snapshot(s,Path('scripts')/s.name)
    (A/'evidence.json').write_text(json.dumps(summary,indent=2)+'\n')
    print({k:v for k,v in summary.items() if k!='files_verified'})
if __name__=='__main__':main()
