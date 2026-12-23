"""Populate the numerical tables in ANALYSIS.md, then export two standalone PDFs."""
import csv,sys,re,json,statistics
from pathlib import Path

EXP=Path(__file__).resolve().parents[1]
OUT=EXP/'results/analysis'
sys.path.insert(0,str(EXP.parent))
import export_reports as er
er.CSS=er.CSS.replace('2026-12-11','2026-12-23')+'''
@page { margin: 16mm 15.5mm 16mm; }
html { font-size: 10.2pt; line-height: 1.53; }
h1 { font-size: 18pt; margin-bottom: 10pt; }
h2 { margin: 2pt 0 9pt; font-size: 15pt; }
h3 { margin-top: 12pt; }
table { table-layout:auto; font-size:9.1pt; line-height:1.36; margin:9pt 0; }
td,th {padding:4.3pt 4pt; text-align:right;}
td:first-child,th:first-child {text-align:left;}
tbody tr:nth-child(even) {background:#f5f8fb;}
figure {margin:10pt 0 7pt;}
figure img {width: 100%;}
figcaption {line-height:1.4; font-size:8.8pt;}
blockquote {font-size:10pt;}
'''
H,F,S,D,A,W='hyper_orig hyper_fast sym_single sym_double sym_double_full wisecode'.split()
names={H:'全图',F:'紧凑全图',S:'单对称',D:'双对称',A:'双对称全量',W:'WiseCode'}
cases=[(10,0),(14,0),(14,8),(16,0),(20,0),(24,0),(28,0),(32,0)]
def label(n,f=0):
    return f'({n},{n-(2 if n==10 else 4)})'+((' b' if f else ' a') if n==14 else '')
def records(name):
    with (OUT/name).open() as fh:return list(csv.DictReader(fh))
def cell(r,k,d=1):
    return f'{float(r[k]):,.{d}f}'
def wait_pct(row):
    return '<0.01%' if float(row['exposed_pct'])<.01 else cell(row,'exposed_pct',2)+'%'
def table(head,rows):
    cols=head.split()
    lines=[cols,['---']+['---:']*(len(cols)-1)]
    for row in rows:
        assert len(row)==len(cols),row
        lines.append(list(map(str,row)))
    return '\n'.join('| '+' | '.join(row)+' |' for row in lines)

def make_tables(partial):
    data=records('summary.csv')
    d={(int(v['n']),v['method'],int(v['forced']),int(v['mib']),int(v['warm']),int(v['count']),int(v['overlap'])):v for v in data}
    def get(n,m,f=0,b=8,w=0):return d[n,m,f,b,w,1,0]
    def batch(n,m,c=100,o=1):return d[n,m,-1,8,0,c,o]
    t={}
    t['single']=table('条带 Clay的α 全图 双对称全量 单对称 双对称 WiseCode',
        [[label(n,f),cell(get(n,H,f),'alpha',0)]+[cell(get(n,m,f),'total_ms') for m in (H,A,S,D,W)] for n,f in cases])
    rows=[]
    for m in [H,F,A,S,D,W]:
        a=get(24,m)
        rows.append([names[m]]+[cell(a,k,3 if k=='color_ms' else 2) for k in
                     ['graph_ms','color_ms','translate_ms','dispatch_ms','control_ms','execute_ms']])
    t['stages']=table('方案 建图 决策 翻译 下发 调度合计 执行',rows)
    rows=[]
    for n in (24,32):
        for m in (H,S,D,W):
            r=get(n,m)
            rows.append([f'{n} · '+names[m]]+[cell(r,k,2) for k in
                        ['read_mib','tx_mib','target_mib','max_helper_rx_mib','max_helper_io_mib']]+
                        [cell(r,'expand_max_ms',2) if m in (D,S) else '—'])
    t['payload']=table('总块数与方案 助手读 全网发 目标收 助手峰值收 助手峰值收发 展开ms',rows)
    rows=[]
    for n in (24,32):
        for m in (H,A,D,W):
            r=get(n,m);v=get(n,m,w=1)
            rows.append([f'{n} · '+names[m],f"{float(r['instr_bytes'])/1024:,.1f}",
                    cell(r,'ctrl_peak_mib'),cell(r,'worker_peak_mib'),cell(v,'warm_ms',2),
                    cell(v,'before_rss_mib'),cell(v,'total_ms')])
    t['memory']=table('总块数与方案 指令KiB 协调峰值 执行峰值 预计算ms 热常驻 热总时间ms',rows)
    rows=[]
    for n in (16,24):
        for b in (8,16,64,128,256):
            h=get(n,H,b=b);a=get(n,D,b=b)
            rows.append([f'{n} · {b}']+[cell(get(n,m,b=b),'total_ms') for m in [H,S,D,W]]+
                        [cell(h,'control_pct')+'%',cell(a,'control_pct',2)+'%'])
    t['size']=table('总块数·MiB 全图 单对称 双对称 WiseCode 全图调度 双对称调度',rows)
    access=records('access_ab.csv')
    rows=[]
    for n,f in cases[:5]:
        vals=[v for v in access if int(v['n'])==n and int(v['lost'])==f]
        assert len(vals)==6 and len(set(r['assignment_sha256'] for r in vals))==1
        before,after=[statistics.median(float(v['both_ms']) for v in vals if v['kind']==kind) for kind in ['before','after']]
        rows.append([label(n,f),vals[0]['vertices'],f'{before:,.2f}',f'{after:,.2f}',f'{before/after:.1f}×'])
    t['calibration']=table('条带 顶点数 改前ms 改后ms 加速比',rows)
    if partial:return t
    assert len(d)==205 and len(records('trials.csv'))==615
    rows=[]
    for n in [16,24]:
        for count in [10,50,100,500,1000]:
            r=batch(n,H,count)
            rows.append([f'{n} · {count}']+[f"{float(batch(n,m,count)['total_ms'])/1000:.2f}" for m in [H,S,D,W]]+
                     [wait_pct(r),wait_pct(batch(n,D,count))])
    t['node']=table('总块数·条带数 全图 单对称 双对称 WiseCode 全图等待 双对称等待',rows)
    rows=[]
    for n in [14,16,20,24]:
        rows.append([label(n).replace(' a','')]+[cell(batch(n,m),'rate_mibs') for m in (H,S,D,W)]+
                    [cell(batch(n,m),'control_ms',1) for m in (H,D)])
    t['width']=table('条带 全图 单对称 双对称 WiseCode 全图调度ms 双对称调度ms',rows)
    rows=[]
    for n in [16,24]:
        for m in (H,S,D,W):
            a=batch(n,m,1000,1);b=batch(n,m,1000,0)
            sec=lambda r,k:f"{float(r[k])/1000:.2f}"
            rows.append([str(n)+' · '+names[m],a['plans'],sec(b,'total_ms'),sec(a,'total_ms'),
                         sec(a,'control_ms'),sec(a,'hidden_ms'),cell(a,'exposed_ms')])
    t['time']=table('总块数与方案 计划数 串行s 重叠s 调度s 已重叠s 未掩盖ms',rows)
    rows=[]
    isolated=records('isolation.csv')
    assert len(isolated)==48
    for count in [100,1000]:
        for n in (16,24):
            for m in (H,S,D,W):
                a=batch(n,m,count)
                z=sorted(float(v['total_ms'])/1000 for v in isolated if v['n']==str(n) and
                         v['method']==m and int(v['count'])==count)
                assert len(z)==3
                sec=lambda k:float(a[k])/1000
                rows.append([f'{n} · {count} · '+names[m],f"{sec('total_ms'):.2f}",
                             f"{sec('total_ms_lo'):.2f}–{sec('total_ms_hi'):.2f}",
                             f'{z[1]:.2f}',f'{z[0]:.2f}–{z[2]:.2f}'])
    t['isolation']=table('总块数·条带数·方案 并发s 三轮范围s 单独s 三轮范围s',rows)
    return t

def render_plan():
    source=(EXP/'PLAN.md').read_text()
    old=er.CSS
    er.CSS+='''
    html {font-size:9.8pt;}
    h2 {margin-top:13pt;}
    h2:nth-of-type(2), h2:nth-of-type(3), h2:nth-of-type(4), h2:nth-of-type(5), h2:nth-of-type(6) {break-before:page;margin-top:0;}
    h3 {break-before:page;}
    td,th {text-align:left;}
    pre {font-size:8pt; overflow-wrap:anywhere;}
    '''
    doc,_,_=er.prepare_html(source,EXP)
    er.HTML(string=doc,base_url=str(EXP),url_fetcher=er.local_resources).write_pdf(EXP/'PLAN.pdf',font_config=er.FontConfiguration())
    er.CSS=old

def render(partial=False):
    render_plan()
    md=(EXP/'ANALYSIS.md').read_text()
    for key,tab in make_tables(partial).items():
        marker=f'<!-- {key} -->'
        assert md.count(marker)==1,key
        md=re.sub(re.escape(marker)+r'(?:\n\n\|[^\n]+(?:\n\|[^\n]+)*)?',lambda _:marker+'\n\n'+tab,md)
    (EXP/'ANALYSIS.md').write_text(md)
    if partial:return
    design=INTRO
    body=md.split('\n',1)[1].strip()
    lead,detail=body.split('## 实验结果一',1)
    title,design=design.strip().split('\n',1)
    (EXP/'report.md').write_text(title+'\n\n'+lead.strip()+'\n\n'+design.strip()+'\n\n## 实验结果一'+detail+'\n')
    er.CSS+='h2 {break-before:page;} h2:first-of-type {break-before:auto; font-size:13pt; margin:12pt 0 5pt;} h3 {margin:8pt 0 4pt;} pre {margin:6pt 0; line-height:1.35;} h2:first-of-type + p + pre + p + table td {padding:3pt;}'
    meta=er.export(EXP)
    (EXP/'results/report_export.json').write_text(json.dumps({'date':'2026-12-23','report':meta},indent=2,ensure_ascii=False)+'\n')
    print(meta['pages'],'pages,',meta['embedded_pdf_images'],'images')

INTRO="""# 实验 008　利用 Clay 对称性压缩 HyperParaRC 在线调度

## 实验目的与设计

只为一个面分工，能否减少调度和实际修复时间？(n,k) 是总块数和数据块数。每条带丢一块，Clay 处理 α/(n−k) 个修复面，例如 (24,20) 有 1,024 个面。

```text
全图       → 全部修复面建图和着色 → 下发全部指令
单对称     → 代表面着色 → 下发模板 → 节点在每个组内换人
双对称     → 同一分工   → 下发模板 → 节点换人，存活满组也轮换职责
双对称全量 → 同一分工   → 协调器展开全部指令后下发
Clay 节点 → 跨面解耦 → 面内解码 → 还原配对子块 → 备用节点写回
WiseCode → 单块由兄弟块中转，整节点按带权匹配分时传输 → 写回
```

着色指选择计算节点。对称方案只为代表面的 n−k 个输出着色。每对跨面子块由唯一节点解耦。轮转时输入和计算位置一起移动，系数按真实列恢复。

| 组别 | 改变的条件 | 主要观察 |
|---|---|---|
| E1 | 8 MiB 单块，8 个宽度与位置组合，区分计划冷、热 | 着色和模板下发分别省多少 |
| E2 | (16,12)、(24,20)，8 至 256 MiB | 块变大后收益是否还在 |
| E3 | 同一故障节点，10 至 1,000 条带，每批 2 条 | 执行能掩盖多少调度 |
| E4 | 固定 100 条带，4 个宽度 | 谁的整节点吞吐更高 |

本机同构节点通过 Redis 与 TCP 回环通信，使用内存文件。冷热只区分协调器是否已有逻辑计划。均须实际下发、修复并同步写回。结果不代表多机集群性能。"""

if __name__=='__main__':render('--partial' in sys.argv)
