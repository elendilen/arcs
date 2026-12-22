"""Run from the ARCS root. Each trial uses a fresh process and healthy-only inputs."""
import argparse
import datetime
import itertools
import json
import os
import resource
import subprocess
import time
from build import BIN, EXP, sha

RUNS = EXP/'results/runs'
ANALYSIS = EXP/'results/analysis'


def save(path,record):
    path.write_text(json.dumps(record,indent=2,ensure_ascii=False)+'\n')


def trial(group,k,lost,count,mode,rep):
    label = f'{k}-{lost}-{count}-{mode}-r{rep}'
    folder = group/label
    helpers=folder/'helpers'
    helpers.mkdir(parents=True)
    root=EXP/'data'/str(k)
    family='hyper' if mode=='hyper' else 'wise'
    digests=json.loads((root/'sha256.json').read_text())
    record=dict(k=k,lost=lost,count=count,mode=mode,rep=rep,status='started')
    log=folder/'status.json'
    save(log,record)
    try:
        for s,i in itertools.product(range(count),range(k+4)):
            if i==lost:
                continue
            name=f'{s}-{i}'
            path=root/family/name
            (helpers/name).symlink_to(path)
            assert sha((helpers/name).read_bytes())==digests[f'{family}/{name}']
        assert len(list(helpers.iterdir()))==count*(k+3)
        t=time.monotonic()
        with (folder/'application.log').open('w') as out:
            subprocess.run([BIN/'bench',mode,str(k),str(lost),str(count),helpers,folder],
                           cwd=folder,stdout=out,stderr=subprocess.STDOUT,timeout=1800,check=True)
        trace=json.loads((folder/'trace.json').read_text())
        assert all(trace[key]==record[key] for key in ['k','lost','count','mode'])
        actual=[]
        for s in range(count):
            data=(folder/f'{s}.bin').read_bytes()
            name=f'{s}-{lost}'
            assert data==(root/family/name).read_bytes()
            assert len(data)==8<<20 and sha(data)==digests[f'{family}/{name}']
            assert sha(data)==digests[f'wise/{name}']
            actual.append(sha(data))
        record.update(status='passed',sha256=actual,ms=trace['total_ms'],process_seconds=time.monotonic()-t)
    except Exception as error:
        record.update(status='failed',error=str(error))
    save(log,record)
    print(label,record['status'],round(record.get('ms',0),2),'ms',flush=True)
    return record


def matrix():
    # Rotate single-block methods; reverse width and paired-method order on round two.
    for rep in range(1,4):
        for k in ([20,32] if rep!=2 else [32,20]):
            for lost in [0,k-4]:
                methods=['ppr','rp','hyper']
                for mode in methods[rep-1:]+methods[:rep-1]:
                    yield k,lost,1,mode,rep
            for mode in (['rb','hyper'] if rep!=2 else ['hyper','rb']):
                yield k,0,8,mode,rep


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--pilot', choices=['hyper','wise','all'])
    args=parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    group=RUNS/(('pilot-' if args.pilot else 'main-')+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    group.mkdir(parents=True)
    cases=list(matrix())
    if args.pilot:
        cases=[c for c in cases if c[-1]==1 and
               (args.pilot=='all' or (c[3]=='hyper')==(args.pilot=='hyper'))]
    manifest=dict(binary=sha((BIN/'bench').read_bytes()),cases=cases,cpus=sorted(os.sched_getaffinity(0)),
                  kernel=os.uname().release, trials=[])
    print(group.name,flush=True)
    for case in cases:
        record=trial(group,*case)
        manifest['trials'].append(record)
        save(group/'index.json',manifest)
        if args.pilot and record['status']!='passed':
            break
    if len(manifest['trials'])!=len(cases) or any(r['status']!='passed' for r in manifest['trials']):
        raise SystemExit('Failed attempts retained in '+group.name)

if __name__=='__main__':
    main()
