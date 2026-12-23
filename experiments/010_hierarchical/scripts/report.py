"""Update numerical tables in ANALYSIS.md and render standalone PDFs."""
from statistics import median
import json
import re
import sys
from verify_results import rows, EXP

sys.path.insert(0,str(EXP.parent))
import export_reports as er


def table(header,data):
    columns=header.split()
    content=[columns,['---']+['---:']*(len(columns)-1)]
    for item in data:
        assert len(item)==len(columns),item
        content.append(list(map(str,item)))
    return '\n'.join('| '+' | '.join(row)+' |' for row in content)


def fmt(value,precision=1):
    return f'{float(value):,.{precision}f}'


def pct(a,b):
    return f'{100*(1-float(b["ms"])/float(a["ms"])):+.1f}%'


def tables():
    data=rows('summary')
    trials=rows('trials')
    batches=rows('batches')
    main,parts,control,load,guard,exposure,speed=[],[],[],[],[],[],[]
    for k in [20,24,28,32]:
        name=f'{k}+4'
        group={(t['study'],t['mode']):t for t in data if int(t['k'])==k}
        f,x,s,r,a=(group['main',m] for m in 'FXSRA')
        base,g=group['guard','R'],group['guard','G']
        def seconds(row):
            return fmt(float(row['ms'])/1e3,3)
        main.append([name,*map(seconds,(f,x,s,r,a)),pct(f,r),pct(s,r)])
        speed.append([name,pct(f,x),pct(x,s),pct(s,r),pct(r,a)])
        for m,t in [('F',f),('R',r)]:
            parts.append([name+' '+m,fmt(t['graph_ms']),fmt(t['placement_ms']),
                         fmt(float(t['translate_ms'])+float(t['dispatch_ms'])),
                         fmt(t['pair_ms']),fmt(t['batch_ms']),
                         fmt(sum(float(t[c+'_ms']) for c in
                                 ('decision','control','feedback','sync','coordination'))),
                         fmt(t['ms'])])
        control.append([name,fmt(float(x['command_bytes'])/2**20,2),fmt(s['command_bytes'],0),
                        fmt(float(r['action_bytes'])/1024,1),fmt(float(r['observation_bytes'])/1024,1),
                        fmt(r['decision_ms'],3),fmt(float(r['control_ms'])+float(r['feedback_ms']))])
        load.append([name,fmt(r['peak_reductions'],0),fmt(a['peak_reductions'],0),
                     fmt(a['moved_pct'])+'%',fmt(r['peak_rx_mib']),fmt(a['peak_rx_mib']),
                     fmt(r['tx_mib']),fmt(a['tx_mib'])])
        def peak(m):
            values=[int(r['peak_reductions']) for r in batches if int(r['k'])==k
                    and r['study']=='guard' and r['mode']==m and int(r['batch'])>0]
            return fmt(median(values),0)
        guard.append([name,seconds(base),seconds(g),pct(base,g),peak('R'),peak('G'),
                      fmt(g['moved_pct'])+'%',fmt(g['decision_ms'],2)])
        def interval(t):
            return '–'.join(fmt(float(t[x+'_ms'])/1000,3) for x in ('lo','hi'))
        exposure.append([name,interval(base),interval(g),fmt(float(g['control_ms'])+float(g['feedback_ms'])),
                         fmt(g['tx_mib'])])
    rates=[]
    for study in ('main','guard'):
        row=['主对照' if study=='main' else '约束复测']
        for mode in ('one','fan_in','fan_out','duplex'):
            values=sorted(float(v['measured_gbps']) for v in rows('calibration')
                       if v['study']==study and v['gbps']=='10' and v['mode']==mode)
            assert len(values)==3
            row.append(fmt(values[1],3))
        rates.append(row)
    assert len(trials)==84
    return {
        'main':table('条带 F X S R A F到R S到R',main),
        'parts':table('条带 建图 分工 翻译及下发 配对阶段 修复批次 其他 总计',parts),
        'speed':table('条带 F到X X到S S到R R到A',speed),
        'control':table('条带 X初始MiB S初始B R下行KiB R上行KiB 决策ms 控制通信ms',control),
        'load':table('条带 R峰值 A峰值 A改派率 R接收 A接收 R总发送 A总发送',load),
        'guard':table('条带 R秒 G秒 R到G R峰值 G峰值 G改派率 G决策ms',guard),
        'exposure':table('条带 R范围（秒） G范围（秒） G控制通信ms G总发送MiB',exposure),
        'rates':table('批次 一对一 四对一 一对四 同时双向',rates)
    }


def render():
    path=EXP/'ANALYSIS.md'
    source=path.read_text()
    for key,content in tables().items():
        start,end=f'<!-- table:{key} -->','<!-- end -->'
        source,n=re.subn(re.escape(start)+'.*?'+re.escape(end),
                         start+'\n\n'+content+'\n\n'+end,source,flags=re.S)
        if n!=1:
            raise ValueError(key)
    path.write_text(source)
    text=re.sub('<!--.*?-->\\n*','',source)
    (EXP/'report.md').write_text(text)
    er.CSS=er.CSS.replace('2026-12-11','2026-12-23')+'''
@page { margin:16mm 15mm 16mm; }
body { font-size:10.2pt; line-height:1.52; }
h1 { font-size:18pt; margin:0 0 8pt; }
h2 { break-before:page; margin:0 0 9pt; font-size:15pt; }
h3 { margin:10pt 0 5pt; font-size:11.5pt; }
p {margin:5.5pt 0;}
table {table-layout:auto; margin:8pt 0; font-size:9pt; line-height:1.38;}
td,th {padding:4pt 3pt; text-align:right;}
td:first-child,th:first-child,table:nth-of-type(2) td,table:nth-of-type(2) th {text-align:left;}
tbody tr:nth-child(even) {background:#f6f9fb;}
figure {margin:8pt 0 5pt;}
figure img {width:100%;}
figcaption {font-size:8.8pt; line-height:1.45;}
pre {font-size:8pt; line-height:1.4;}
'''
    result=er.export(EXP)
    (EXP/'results/report_export.json').write_text(
        json.dumps({'date':'2026-12-23','report':result},ensure_ascii=False,indent=2)+'\n')
    print(result['pages'],'pages,',result['embedded_pdf_images'],'embedded images')


if __name__=='__main__':
    render()
