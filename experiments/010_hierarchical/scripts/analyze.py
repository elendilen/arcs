"""Check archived raw trials, then reduce 010 to public, reproducible tables."""
from collections import defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import subprocess
import sys

EXP=Path(__file__).resolve().parents[1]
ROOT=EXP.parents[1]
OUT=EXP/'results/analysis'
sys.path.insert(0,str(ROOT))
from script.run_hyper_team import shape
from metrics.hyper_repair import require
from metrics.hyper_team import validate

VERSIONS={'main':'fd68e37e978cc2de782196331b85d997be87bb23',
          'guard':'22ce499483c758273d217a16f8f05de4083690bc'}
MIB=1<<20
WIDTHS=(20,24,28,32)
STUDIES={'main':'FXSRA','guard':'RG'}


def load(path):
    return json.loads(path.read_text())


def save(path,rows):
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def verify_inputs(name,src):
    manifest=load(src/'manifest.json')
    require(tuple(manifest['widths'])==WIDTHS and manifest['modes']==STUDIES[name], name)
    if name=='main':
        require(manifest==load(EXP/'source/source_manifest.json'),'original manifest changed')
    for key,h in manifest['sha256'].items():
        path=ROOT/key
        if key.startswith('build/'):
            # Each local build snapshot is separate from the editable default build.
            saved=EXP/'build'/name/path.name
            if saved.is_file():
                require(hashlib.sha256(saved.read_bytes()).hexdigest()==h,'archived binary changed')
            continue
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=h:
            data=subprocess.check_output(['git','show',f'{VERSIONS[name]}:{key}'],cwd=ROOT)
        require(hashlib.sha256(data).hexdigest()==h, key)
    with (src/'calibration.csv').open() as f:
        cal=list(csv.DictReader(f))
    require(len(cal)==24 and {(int(v['rep']),int(v['gbps']),v['mode']) for v in cal}==
            {(r,c,m) for r in range(3) for c in (0,10) for m in ('one','fan_in','fan_out','duplex')},
            'incomplete calibration')
    for row in cal:
        b=int(row['bytes'])
        rate=float(row['measured_gbps'])
        require(b==256*MIB and abs(b*8/float(row['ms'])/1e6-rate)<.001 and
                (row['gbps']=='0' or 9.5<=rate<=10.1), 'calibration rate')
        row['study']=name
    return cal,manifest


def reduce_trial(study,case,path,ref):
    trial, trace = load(path/'trial.json'),load(path/'trace.json')
    mode,rep=trial['mode'],trial['rep']
    require(trial['status']=='verified' and len(trial['sha256'])==64 and
            trial['elapsed_ms']==trace['elapsed_ms'] and path.name==f'{mode}-{rep:02}',str(path))
    rest=validate(case,trace,mode)
    require(abs(rest-trial['coordination_ms'])<.0001,'coordination time changed')
    k=case['k']
    index=dict(study=study,k=k,mode=mode,rep=rep)
    nodes={v['p']:dict(**index,logical=v['p'],physical=v['physical'],tx=v['tx'],rx=v['rx'],
             read=v['read'],written=v['written'],tx_sleep_ms=v['tx_sleep_ns']/1e6,
             rx_sleep_ms=v['rx_sleep_ns']/1e6,expand_ms=0.,read_ms=0.,setup_ms=0.,
             compute_ms=0.,rx_ms=0.,exchange_ms=0.,write_ms=0.,early=0,reductions=0)
           for v in trace['nodes']}
    batch=[]
    prime=work=decision=control=feedback=0.
    down=up=0
    control_bytes=trace['command_bytes']
    for r in trace['rounds']:
        for v in r['nodes']:
            node=nodes[v['p']]
            for key in ('expand_ms','read_ms','setup_ms','compute_ms','rx_ms','write_ms','early','reductions'):
                node[key]+=v[key]
            node['exchange_ms']+=sum(v['exchange_ms'])
        if not r['batch']:
            prime+=r['execution_ms']
        else:
            work+=r['execution_ms']
        decision+=r['decision_ms']
        control+=r['control_ms']
        feedback+=r['feedback_ms']
        down+=r['down']
        up+=r['up']
        helpers=[v for v in r['nodes'] if v['p']<k+4]
        hi=max(v['reductions'] for v in helpers)
        ref_peak=ref.get((r['copy'],r['batch']),hi)
        if mode in 'XSRG':
            require(hi<=ref_peak and (mode=='G' or hi==ref_peak),'unbounded placement')
        group_change=any(i!=v for i,v in enumerate(r['group']))
        batch.append(dict(**index,copy=r['copy'],batch=r['batch'],planes=r['count'],
                execution_ms=r['execution_ms'],decision_ms=r['decision_ms'],
                control_ms=r['control_ms'],feedback_ms=r['feedback_ms'],
                max_expand_ms=max(v['expand_ms'] for v in r['nodes']),
                max_compute_ms=max(v['compute_ms'] for v in helpers),
                peak_reductions=hi,static_peak=ref_peak,changed=r['changed'],
                group_action=int(group_change),
                split=int(any(-2 in choices for choices in r['slot'])),
                early=sum(v['early'] for v in helpers),
                peak_rx_mib=max(v['rx'] for v in helpers)/MIB,
                peak_tx_mib=max(v['tx'] for v in helpers)/MIB))
    phases=dict(graph_ms=trace['graph_ms'],placement_ms=trace['placement_ms'],
                translate_ms=trace['translate_ms'],dispatch_ms=trace['dispatch_ms'],
                pair_ms=prime,batch_ms=work,decision_ms=decision,control_ms=control,
                feedback_ms=feedback,sync_ms=trace['sync_ms'],coordination_ms=rest)
    require(abs(sum(phases.values())-trace['elapsed_ms'])<.001 and
            all(math.isfinite(v) and v>=-.001 for v in phases.values()), 'clock mismatch')
    tx=sum(v['tx'] for v in nodes.values())
    require(tx==sum(v['rx'] for v in nodes.values()),'TCP volume')
    moved=sum(v['changed'] for v in batch)
    total=sum(v['reductions'] for v in nodes.values())
    require(total*case['unit']==case['bytes'],'missing MDS outputs')
    item=dict(**index,block_mib=case['bytes']//MIB,packet_kib=case['unit']//1024,
              copies=case['copies'],batches=len(batch)-case['copies'],ms=trace['elapsed_ms'],
              **phases,command_bytes=control_bytes,action_bytes=down,observation_bytes=up,
              tx_mib=tx/MIB,peak_rx_mib=max(v['peak_rx_mib'] for v in batch if v['batch']),
              peak_reductions=max(v['peak_reductions'] for v in batch),
              early=sum(v['early'] for v in nodes.values()),moved=moved,mds_outputs=total,
              moved_pct=100*moved/total,peak_kib=trace['peak_kib'],check_s=trial['check_s'],
              sha256=trial['sha256'])
    return item,batch,list(nodes.values())


def collect(name,folder,k):
    modes=STUDIES[name]
    case=load(folder/'request.json')
    status=load(folder/'status.json')
    require(case==dict(**shape(k),modes=modes,repeats=3,timeout_s=600),'case mismatch')
    require(status['status']=='complete' and status['attempts']==status['verified']==3*len(modes),
            f'{name}/{k} incomplete, retain diagnostics')
    want={f'{m}-{r:02}' for m in modes for r in range(3)}
    require({p.parent.name for p in folder.glob('*/trial.json')}==want,'attempt list')
    trials=[]; batches=[]; summaries=[]; nodes=[]; ref={}
    traffic=None
    for m in 'R'+modes.replace('R',''):
        samples=[]
        for r in range(3):
            t,b,n=reduce_trial(name,case,folder/f'{m}-{r:02}',ref)
            if m=='R':
                ref={(v['copy'],v['batch']):v['peak_reductions'] for v in b}
            if m in 'XSR':
                actual=[(v['logical'],v['physical'],v['tx'],v['rx']) for v in n]
                require(traffic is None or actual==traffic,'different static transfer')
                traffic=actual
            trials.append(t)
            samples.append((t,n))
            batches.extend(b)
        (lo,_),(mid,n),(hi,_)=sorted(samples,key=lambda v:v[0]['ms'])
        nodes.extend(n)
        summaries.append(dict(**mid,lo_ms=lo['ms'],hi_ms=hi['ms']))
    require(len({t['sha256'] for t in trials})==1,'different truth')
    return trials,batches,nodes,sorted(summaries,key=lambda t:modes.index(t['mode']))


def checks():
    rows=[]
    for name in ('verify-small','verify-init','verify-64','verify-wide'):
        folder=EXP/'results'/name
        case=load(folder/'request.json')
        for f in sorted(folder.glob('*/trial.json')):
            trial=load(f)
            if trial['status']=='verified':
                validate(case,load(f.parent/'trace.json'),trial['mode'])
            rows.append(dict(run=name,k=case['k'],lost=case['lost'],block_mib=case['bytes']//MIB,
                  packet_kib=case['unit']//1024,mode=trial['mode'],status=trial['status'],
                  failure=trial.get('error','').split(', see')[0],sha256=trial.get('sha256','')))
    require(len(rows)==20 and sum(v['status']=='verified' for v in rows)==17,'preflight counts')
    return rows


def main():
    outputs=defaultdict(list)
    manifests={}
    for name in STUDIES:
        src=EXP/'results'/name
        cal,manifests[name]=verify_inputs(name,src)
        outputs['calibration']+=cal
        for k in WIDTHS:
            items=collect(name,src/f'k{k}',k)
            for key,values in zip(('trials','batches','nodes','summary'),items):
                outputs[key].extend(values)
    for k in WIDTHS:
        require(len({t['sha256'] for t in outputs['trials'] if t['k']==k})==1,'inputs changed')
    require(manifests['main']['affinity']==manifests['guard']['affinity'],'CPU mismatch')
    outputs['checks']=checks()
    OUT.mkdir(parents=True,exist_ok=True)
    for name,rows in outputs.items():
        save(OUT/(name+'.csv'),rows)
        print(name,len(rows))
    (OUT/'guard_manifest.json').write_text(json.dumps(manifests['guard'],indent=2)+'\n')


if __name__=='__main__':
    main()
