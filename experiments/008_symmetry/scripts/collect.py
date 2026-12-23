"""Audit measured timestamps and reduce per-batch raw logs to public trial data."""
import csv,json,math,statistics,itertools,sys,collections
from pathlib import Path
from run import OUT,ANA,M,MAIN,NAMES,SINGLE

def save(name,rows):
    with (ANA/name).open('w',newline='') as fh:
        writer=csv.DictWriter(fh,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)

def load(p):
    return json.loads(p.read_text())

def summarize(v,path):
    ctl=load(path/'control.json')
    wrk=load(path/'worker.json')
    C=ctl['phases']; W=wrk['phases']
    n,k,num,mode=v['n'],v['k'],v['count'],v['method']
    assert len(C)==len(W)==max(1,num//2)
    q=n-k
    alpha=q**(3 if mode=='wisecode' else math.ceil(n/q))
    duration=ctl['end']-ctl['start']
    ctrl=graph=color=translate=execute=hidden=0.
    assert abs(duration-v['ms'])<1e-5
    for i,(c,w) in enumerate(zip(C,W)):
        assert c[5]==w[3] and sum(w[8])==sum(w[9])
        assert ctl['start']<=c[0]<c[4]<=w[0]<w[1]<=ctl['end']
        if i:
            prev=W[i-1]
            assert prev[0]<=c[0] and prev[1]<=w[0]
            if not v['overlap']:assert prev[1]<=c[0]
            hidden+=max(0,min(prev[1],c[4])-c[0])
        ctrl+=c[4]-c[0];graph+=c[1];color+=c[2];translate+=c[3]
        execute+=w[1]-w[0]
    other=duration-ctrl-execute+hidden
    assert -1e-4<other and hidden<=min(ctrl,execute)
    sent=[sum(col)/M for col in zip(*(x[8] for x in W))]
    recv=[sum(col)/M for col in zip(*(x[9] for x in W))]
    assert sent[0]==recv[0]==0 and sum(sent)==sum(recv)
    io=[a+b for a,b in zip(sent,recv)]
    read=sum(w[4] for w in W)/M
    target=sum(recv[n:])
    if mode!='wisecode':
        assert read==(n-1)*v['mib']*num/q and target==v['mib']*num
    else:assert read==sum(sent)
    assert sum(w[5] for w in W)==v['mib']*M*num
    r={key:v[key] for key in 'tag n k forced mib count warm overlap method rep cpus'.split()}
    r.update(alpha=alpha,plans=sum(c[6] for c in C),choices=sum(c[7] for c in C),
        ops=sum(w[7] for w in W),total_ms=duration,graph_ms=graph,color_ms=color,translate_ms=translate,
        dispatch_ms=ctrl-graph-color-translate,control_ms=ctrl,execute_ms=execute,
        hidden_ms=hidden,exposed_ms=ctrl-hidden,other_ms=other,
        control_pct=100*ctrl/duration,hidden_pct=100*hidden/ctrl,exposed_pct=100*(ctrl-hidden)/duration,
        expand_max_ms=max(w[2] for w in W),expand_mean_ms=statistics.mean(w[2] for w in W),
        expand_sum_ms=sum(w[2] for w in W),warm_ms=ctl['warm_ms'],warm_plans=ctl['warm_plans'],
        before_rss_mib=ctl['before_rss']/1024,pre_peak_mib=ctl['before_peak']/1024,
        ctrl_peak_mib=ctl['peak']/1024,worker_peak_mib=wrk['peak']/1024,
        cross_mib=max(w[10] for w in W)/M,slots_mib=max(w[6] for w in W)/M,
        instr_bytes=sum(c[5] for c in C),read_mib=read,target_mib=target,tx_mib=sum(sent),
        max_helper_tx_mib=max(sent[:n]),max_helper_rx_mib=max(recv[:n]),max_helper_io_mib=max(io[:n]),
        max_tx_mib=max(sent),max_rx_mib=max(recv),max_io_mib=max(io),min_download_mib=(n-1)*v['mib']*num/q,
        rate_mibs=1000*v['mib']*num/duration,execution_mibs=1000*v['mib']*num/execute,digest=v['digest'])
    return {k:round(x,6) if isinstance(x,float) else x for k,x in r.items()}

def expected():
    for rep in (1,2,3):
        for n,f in SINGLE:
            for warm in (0,1):
                for mode in MAIN+[4]+([1] if n>=16 and not warm else []):
                    yield 'E1',n,f,8,1,warm,0,NAMES[mode],rep
        for n in (16,24):
            for mb,mode in itertools.product((16,64,128,256),MAIN):
                yield 'E2',n,0,mb,1,0,0,NAMES[mode],rep
            for s,overlap,mode in itertools.product((10,50,100,500,1000),(0,1),MAIN):
                yield 'E3',n,-1,8,s,0,overlap,NAMES[mode],rep
        for n,mode in itertools.product((14,20),MAIN):
            yield 'E4',n,-1,8,100,0,1,NAMES[mode],rep

def collect(partial=False):
    trials=[];failed=[];checks=[]
    for p in sorted(OUT.glob('*/*/trial.json')):
        v=load(p)
        if v['status']!='ok':
            failed.append(dict(trial=p.parent.name,stage=v['tag'],status=v['status'],
              reason='initial worker exit; passed on retry after explicit GF(2^8) initialization' if v['tag']=='verify'
                     else v['error'].splitlines()[0].split('bench:')[0]))
        elif v['tag']=='verify':
            checks.append({key:v[key] for key in ['n','k','count','method','digest']})
        else:trials.append(summarize(v,p.parent))
    (ANA/'failures.json').write_text(json.dumps(failed,indent=2)+'\n')
    if checks:save('validation.csv',checks)
    keys='tag n forced mib count warm overlap method rep'.split()
    index={tuple(r[k] for k in keys):r for r in trials}
    want=set(expected())
    assert len(trials)==len(index) and not set(index)-want
    print('completed',len(trials),'of',len(want),'trials,',sum(r['count'] for r in trials),'restored blocks')
    if not partial:
        assert not want-set(index),sorted(want-set(index))[:5]
        assert len(checks)==60
    # Compare every tested port, graph path and cache state on the same input.
    signatures={}
    for t,r in index.items():
        name=r['method']
        shape=t[1:5]
        k=shape+(name=='wisecode' and r['count']>1,)
        assert signatures.setdefault(k,r['digest'])==r['digest']
        if name in ('sym_double_full','hyper_fast','sym_double','hyper_orig'):
            k=shape+(name.startswith('sym'), 'equivalent')
            payload=tuple(r[key] for key in ('ops','tx_mib','target_mib','max_tx_mib','max_rx_mib','max_io_mib'))
            assert signatures.setdefault(k,payload)==payload
    trials=[index[t] for t in sorted(index)]
    save('trials.csv',trials)
    groups=collections.defaultdict(list)
    for row in trials:groups[tuple(row[k] for k in keys[:-1])].append(row)
    summaries=[]
    for group,records in groups.items():
        if len(records)!=3:continue
        stats=dict(zip(keys,group))
        for col in records[0]:
            if col in keys or col in ['cpus','digest']:continue
            z=[r[col] for r in records]
            stats[col]=statistics.median(z)
            if col in ['total_ms','control_ms','control_pct','execute_ms','exposed_ms','color_ms','expand_max_ms','ctrl_peak_mib','rate_mibs']:
                stats[col+'_lo']=min(z);stats[col+'_hi']=max(z)
        summaries.append(stats)
    save('summary.csv',summaries)
    print(len(summaries),'complete conditions,',len(failed),'error records including preflight')
if __name__=='__main__':collect('--partial' in sys.argv)
