"""Self-contained public-result checks. No network, large raw data or compiled code."""
from collections import Counter,defaultdict
from pathlib import Path
from statistics import median
from hashlib import sha256
import json,math,csv,re
from collect import expected

EXP=Path(__file__).resolve().parents[1]
OUT=EXP/'results/analysis'
ROOT=EXP.parents[1]

def rows(name):
    with (OUT/name).open() as file:return list(csv.DictReader(file))

def digest(path):return sha256(path.read_bytes()).hexdigest()
def validate():
    checks=rows('validation.csv')
    samples=rows('trials.csv')
    summary=rows('summary.csv')
    shape=rows('structure.csv')
    refs=rows('reference.csv')
    calibration=rows('access_ab.csv')
    failures=json.loads((OUT/'failures.json').read_text())
    isolated=rows('isolation.csv')
    assert len(checks)==60 and len(isolated)==48 and len(calibration)==30
    assert all(v['digest'] and len(v['digest'])==64 for v in samples+checks+isolated)
    assert len(refs)==92 and sum(int(x['vertices']) for x in refs)==2542540
    for v in calibration:
        group=[r for r in calibration if (v['n'],v['lost'])==(r['n'],r['lost'])]
        assert len(group)==6 and len({r['assignment_sha256'] for r in group})==1
    keys=['tag','n','forced','mib','count','warm','overlap','method']
    index=lambda r:tuple(r[k] if k in ('tag','method') else int(r[k]) for k in keys)
    buckets=defaultdict(list)
    assert len(samples)==615 and len(summary)==205
    assert set(index(r)+(int(r['rep']),) for r in samples)==set(expected())
    assert len(shape)==192
    for r in shape:
        n,k=map(int,(r['n'],r['k']))
        q=n-k
        t=math.ceil(n/q)
        assert int(r['alpha'])==q**t and int(r['pairs'])==q**(t-1)*(t-1)*(q-1)//2
    layout={}
    for n in (14,16,20,24):
        placements=rows(f'placement_{n}_-1.csv')
        assert len(placements)==(1000 if n in [16,24] else 100)
        layout[n]=[]
        for i,r in enumerate(placements):
            assert int(r['stripe'])==i
            ordered=[int(r[f'col{j}']) for j in range(n)]
            assert sorted(ordered)==list(range(n)) and ordered[int(r['lost'])]==0
            layout[n].append(int(r['lost']))
    for r in samples+isolated:
        tag,n,f,mb,num,w,o,m=index(r)
        q=n-int(r['k'])
        get=lambda k:float(r[k])
        assert get('alpha')==q**(3 if m=='wisecode' else math.ceil(n/q))
        assert abs(get('total_ms')-get('execute_ms')-get('exposed_ms')-get('other_ms'))<.00001
        assert abs(get('control_ms')-get('exposed_ms')-get('hidden_ms'))<.00001
        assert abs(get('control_ms')-sum(get(k+'_ms') for k in ['graph','color','translate','dispatch']))<.00001
        assert abs(get('rate_mibs')-1000*num*mb/get('total_ms'))<.00001
        assert get('hidden_ms')==0 or o==1
        lost=[f] if f>=0 else layout[n][:num]
        assert get('plans')+get('warm_plans')==(len({i in (8,9) for i in lost}) if n==14 and m.startswith('sym_')
                else 1 if m.startswith('sym_') else len(set(lost)))
        if m=='wisecode':
            siblings=sum(i!=j and (i-j)%(3*q)==0 for i in lost for j in range(n))
            assert get('tx_mib')==get('read_mib')==(num*(n-1)+(q-1)*siblings)*mb/q
        else:
            assert get('read_mib')==(n-1)*num*mb/q and get('target_mib')==num*mb
        if tag=='isolated':
            key=('E3',)+index(r)[1:]
            assert len(buckets[key])==3
            assert all(r['digest']==x['digest'] and r['instr_bytes']==x['instr_bytes']
                       and r['tx_mib']==x['tx_mib'] for x in buckets[key])
        else:buckets[index(r)].append(r)
    for row in summary:
        group=buckets[index(row)]
        assert len(group)==3
        for metric,s in row.items():
            if metric in keys or metric=='k':continue
            f=min if metric.endswith('_lo') else max if metric.endswith('_hi') else median
            col=metric if f==median else metric[:-3]
            assert f(float(r[col]) for r in group)==float(s),(row['tag'],metric)
    for key,group in buckets.items():
        tag,n,f,mb,num,w,o,m=key
        if m in ('hyper_fast','sym_double_full'):
            base='hyper_orig' if m=='hyper_fast' else 'sym_double'
            peers=buckets[key[:-1]+(base,)]
            for k in ['ops','tx_mib','max_helper_rx_mib','max_helper_tx_mib','digest']:
                assert len({r[k] for r in group+peers})==1
        if m=='sym_double' and tag=='E1':
            assert all(int(r['instr_bytes'])==424*n for r in group)
    report=json.loads((EXP/'results/report_export.json').read_text())['report']
    assert report['source_images']==report['embedded_pdf_images']==6
    for kind in ('markdown','pdf'):
        assert digest(ROOT/report[kind])==report[kind+'_sha256']
    for asset in report['assets']:assert asset['sha256']==digest(ROOT/asset['path'])
    for name in ('ANALYSIS.md','PLAN.md','report.md'):
        for link in re.findall(r'\]\(([^)]+)\)',(EXP/name).read_text()):
            if link.startswith('https://') or link=='results/analysis/checks.json':continue
            assert (EXP/link.split('#')[0]).is_file(),(name,link)
    return dict(verified_trials=len(samples),conditions=len(summary),per_suite=dict(Counter(r['tag'] for r in samples)),
        verified_blocks=sum(int(r['count']) for r in samples),additional_isolation_trials=len(isolated),
        isolation_blocks=sum(int(r['count']) for r in isolated),validation_trials=len(checks),
        archived_attempts=dict(Counter(r['status'] for r in failures)),structure_checks=len(shape),
        native_decision_cases=len(refs),compared_vertices=sum(int(r['vertices']) for r in refs),
        figures=report['embedded_pdf_images'],pages=report['pages'])
if __name__=='__main__':
    result=validate()
    (OUT/'checks.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
    print(result)
