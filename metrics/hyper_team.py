"""Validate the outer clock and every worker's per-batch counters."""
import math
from metrics.hyper_repair import require


def validate(case, trace, mode):
    k, size, lost, unit, tile = (case[key] for key in ('k','bytes','lost','unit','tile'))
    n = k+4
    w = 4**(n//4)
    copies = size//(w*unit)
    live = set(range(n+1))-{lost}
    workers = {node['p']:node for node in trace['nodes']}
    require(set(workers)==live and {v['physical'] for v in workers.values()} == set(range(1,n+1)),
            'unexpected placement')
    require(trace['gbps']==case['gbps'], 'bandwidth mismatch')
    sums = {p:[0,0,0,0] for p in live}
    keys = ('tx','rx','read','written')
    order = [(s,b) for s in range(copies) for b in range(1+(w//4+tile-1)//tile)]
    require([(r['copy'],r['batch']) for r in trace['rounds']]==order, 'incomplete timeline')
    total = 0
    parts = ('exec','decision','control','feedback')
    for r in trace['rounds']:
        require(len(r['nodes'])==n and {v['p'] for v in r['nodes']}==live, 'missing observation')
        amount = 4*r['count']
        if r['batch']:
            require(r['first']==(r['batch']-1)*tile and
                    r['count']==min(tile,w//4-r['first']), 'wrong plane range')
        require(sum(v['reductions'] for v in r['nodes'])==amount, 'MDS task mismatch')
        require(0<=r['changed']<=amount and (mode=='A' or not r['changed']), 'unexpected override')
        require(bool(r['down'])==bool(r['up'])==bool(r['batch'] and mode in 'RA'), 'control mismatch')
        require(sum(v['tx']-v['rx'] for v in r['nodes'])==0, 'unbalanced batch')
        for node in r['nodes']:
            p = node['p']
            require(node['read']==(w*unit//4 if not r['batch'] and p<n else 0), 'wrong helper read')
            require(node['written']==(amount*unit if p==n else 0), 'wrong batch output')
            require(node['elapsed_ms']<=r['execution_ms']+.01, 'worker extends outside batch')
            require(mode in 'RA' or not node['early'], 'unexpected scheduling')
            for i,key in enumerate(keys):
                sums[p][i] += node[key]
        total += sum(r[key+'_ms'] for key in ('execution',*parts[1:]))
    for p,v in workers.items():
        require([v[key] for key in keys]==sums[p], 'actual traffic vs schedule mismatch')
        require(v['read']==(size//4 if p<n else 0), 'wrong input length')
        if p==n:
            require(v['rx']==v['written']==size and v['tx']==0, 'wrong sink volume')
        if case['gbps']:
            bound = trace['elapsed_ms']*case['gbps']*1e6/8+160*1024
            require(max(v['tx'], v['rx'])<=bound, 'node exceeded cap')
        else:
            require(not (v['tx_sleep_ns'] or v['rx_sleep_ns']), 'uncapped sleep')
    total += sum(trace[key+'_ms'] for key in ('graph','placement','translate','dispatch','sync'))
    rest = trace['elapsed_ms']-total
    require(math.isfinite(rest) and rest>=-.001, 'overlapping coordinator clock')
    return rest
