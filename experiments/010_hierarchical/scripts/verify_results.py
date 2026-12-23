"""Verify the published tables offline using only the Python standard library."""
from pathlib import Path
from statistics import median
from hashlib import sha256
import json
import csv
import math
import re

EXP=Path(__file__).resolve().parents[1]
OUT=EXP/'results/analysis'
ROOT=EXP.parents[1]


def rows(name):
    with (OUT/(name+'.csv')).open() as f:
        return list(csv.DictReader(f))


def close(a,b):
    assert math.isclose(float(a),float(b),rel_tol=1e-9,abs_tol=.001),(a,b)


def key(row):
    return row['study'],int(row['k']),row['mode'],int(row['rep'])


def verify():
    trials=rows('trials')
    summary=rows('summary')
    nodes=rows('nodes')
    batches=rows('batches')
    calibration=rows('calibration')
    checks=rows('checks')
    studies={'main':'FXSRA','guard':'RG'}
    widths={20:256,24:256,28:1024,32:4096}
    groups={(s,k,m) for s in studies for k in widths for m in studies[s]}
    assert len(trials)==84 and len(summary)==28 and len(nodes)==840
    assert {key(t) for t in trials}=={(*g,i) for g in groups for i in range(3)}
    assert {key(t)[:3] for t in summary}==groups
    assert len(checks)==20 and sum(t['status']=='verified' for t in checks)==17
    assert len(calibration)==48
    for item in calibration:
        rate=float(item['measured_gbps'])
        close(rate,8*int(item['bytes'])/float(item['ms'])/1e6)
        if item['gbps']=='10': assert 9.5<=rate<=10.1
    for k in widths:
        digests={t['sha256'] for t in trials if int(t['k'])==k}
        assert len(digests)==1 and re.fullmatch('[0-9a-f]{64}',digests.pop())
        assert len({t['tx_mib'] for t in trials if int(t['k'])==k and t['mode'] in 'XSR'})==1
    index={}
    for b in batches:
        index.setdefault(key(b),[]).append(b)
    for t in trials:
        s,k,m,i=key(t)
        assert int(t['block_mib'])==widths[k] and int(t['packet_kib'])==16
        assert int(t['mds_outputs'])==widths[k]*64
        w=4**((k+4)//4)
        copies=int(t['copies'])
        assert copies*w==int(t['mds_outputs'])
        b=index[s,k,m,i]
        assert [(int(v['copy']),int(v['batch'])) for v in b]==[
               (a,j) for a in range(copies) for j in range(1+w//4096)]
        assert sum(int(v['planes']) for v in b)*4==int(t['mds_outputs'])
        assert sum(int(v['changed']) for v in b)==int(t['moved'])
        close(max(float(v['peak_rx_mib']) for v in b if int(v['batch'])),t['peak_rx_mib'])
        if m in 'XSR': assert all(v['peak_reductions']==v['static_peak'] for v in b)
        if m=='G': assert all(int(v['peak_reductions'])<=int(v['static_peak']) for v in b)
        if m not in 'AG': assert int(t['moved'])==0
        if m not in 'RAG': assert int(t['early'])==0
        close(sum(float(v['execution_ms']) for v in b),float(t['pair_ms'])+float(t['batch_ms']))
        for col in ('decision_ms','feedback_ms','control_ms'):
            close(sum(float(v[col]) for v in b),t[col])
        close(t['ms'],sum(float(t[p+'_ms']) for p in
              'graph placement translate dispatch pair batch decision control feedback sync coordination'.split()))
    for t in summary:
        s,k,m,i=key(t)
        samples=[row for row in trials if key(row)[:3]==(s,k,m)]
        v=[float(r['ms']) for r in samples]
        close(t['lo_ms'],min(v))
        close(t['ms'],median(v))
        close(t['hi_ms'],max(v))
        mid,=[r for r in samples if key(r)==key(t)]
        assert all(t[col]==val for col,val in mid.items())
        records=[r for r in nodes if key(r)==key(t)]
        assert len(records)==k+4
        assert {int(r['physical']) for r in records}==set(range(1,k+5))
        assert {int(r['logical']) for r in records}==set(range(1,k+5))
        size=widths[k]<<20
        for r in records:
            target=int(r['logical'])==k+4
            assert int(r['read'])==(0 if target else size//4)
            assert int(r['written'])==(size if target else 0)
            if target: assert int(r['tx'])==0 and int(r['rx'])==size
        for col in ('tx','rx'):
            close(sum(int(r[col]) for r in records)/2**20,t['tx_mib'])
    manifest=json.loads((EXP/'source/source_manifest.json').read_text())
    guard=json.loads((OUT/'guard_manifest.json').read_text())
    for field in ('affinity','packet_kib','gbps','tile','lost','widths'):
        assert manifest[field]==guard[field]
    assert manifest['modes']=='FXSRA' and guard['modes']=='RG'
    receipt=json.loads((EXP/'results/report_export.json').read_text())['report']
    for fmt in ('pdf','markdown'):
        assert sha256((ROOT/receipt[fmt]).read_bytes()).hexdigest()==receipt[fmt+'_sha256']
    assert receipt['embedded_pdf_images']==receipt['source_images']==2
    for item in receipt['assets']:
        assert sha256((ROOT/item['path']).read_bytes()).hexdigest()==item['sha256']
    for doc in ('ANALYSIS.md','report.md'):
        for link in re.findall(r'\]\(([^)]+)\)',(EXP/doc).read_text()):
            if not link.startswith('https://'): assert (EXP/link).is_file(),link
    print('Verified 84 trials,',len(batches),'batches, 840 node rows, 48 calibration transfers, 2 charts and report.')


if __name__=='__main__':
    verify()
