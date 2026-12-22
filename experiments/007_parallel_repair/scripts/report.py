"""Cross-check report tables against the median trials and embed the two figures."""
import json
import sys
from analyze import EXP, OUT, read

sys.path.insert(0,str(EXP.parent))
import export_reports as exporter


def tables(groups):
    single=['| 条带 | 故障块 | WiseCode 部分并行 | WiseCode 流水线 | Clay + HyperParaRC |',
            '|---|---:|---:|---:|---:|']
    node=['| 条带 | WiseCode 用时 | Clay 用时 | WiseCode 吞吐 | Clay 吞吐 |',
          '|---|---:|---:|---:|---:|']
    stages=['| 条带与故障 | 建图 | 决定分工 | 组装及其他 | 执行 | 重叠时间 |',
            '|---|---:|---:|---:|---:|---:|']
    traffic=['| 每恢复一个块 | 助手读取 | 全网发送 | 目标接收 | 单个助手最大发送量 |',
             '|---|---:|---:|---:|---:|']
    def describe(key,f):
        lo,mid,hi=[format(row['total_ms']/f,'.0f' if f==1 else '.3f') for row in groups[key]]
        return f'{mid}（{lo}–{hi}）'
    for k in [20,32]:
        for lost in (0,k-4):
            cells=[describe((k,lost,1,m),1) for m in ('ppr','rp','hyper')]
            single.append(f'| {k}+4 | {lost} | ' + ' | '.join(cells)+' |')
        w,c=(groups[k,0,8,m][1] for m in ('rb','hyper'))
        node.append(f"| {k}+4 | {describe((k,0,8,'rb'),1000)} | {describe((k,0,8,'hyper'),1000)} | {w['mib_s']:.2f} | {c['mib_s']:.2f} |")
        for lost,count in [(0,1),(k-4,1),(0,8)]:
            r=groups[k,lost,count,'hyper'][1]
            case='整节点' if count==8 else f'块 {lost}'
            cells=[r['graph_ms'],r['visible_decision_ms'],r['visible_assembly_ms']+r['other_ms'],r['execution_ms'],r['overlap_ms']]
            stages.append(f'| {k}+4 {case} | '+' | '.join(f'{x:.1f}' for x in cells)+' |')
        for m,label in [('ppr','WiseCode 部分并行'),('rp','WiseCode 流水线'),('hyper','Clay 并行'),('rb','WiseCode 整节点'),('node','Clay 整节点')]:
            count=8 if m in ('node','rb') else 1
            r=groups[k,0,count,'hyper' if m=='node' else m][1]
            cells=[r[key]/count for key in ('read_mib','sent_mib','target_mib')]
            traffic.append(f'| {k}+4 {label} | {cells[0]:.0f} | {cells[1]:.2f} | {cells[2]:.0f} | {r["max_helper_sent_mib"]:.2f} |')
    return ['\n'.join(table) for table in (single,node,stages,traffic)]


def main():
    values=tables(read())
    if '--tables' in sys.argv:
        print(*values,sep='\n\n')
        return
    analysis=(EXP/'ANALYSIS.md').read_text()
    assert all(table in analysis for table in values), 'Review the published tables against trials.csv'
    title,opening,body=analysis.split('\n\n',2)
    design="""## 实验目的与实验设计

比较修复时间与吞吐，定位 Clay 的瓶颈。每块 8 MiB，两边使用相同数据。额外存储分别为 20% 和 12.5%。

**单块** 分别丢失块 0 和块 k−4。WiseCode 的部分并行（PPR）在中转节点算完整块后合并，流水线（RP）每算出 32 KiB 就转发。Clay 由 HyperParaRC 在线建图并分工，助手交换中间结果。

**整节点** 节点 0 丢失 8 个不同条带的块，两个备用节点每批各修一个。WiseCode 用带权 RepairBoost 调度跨条带传输，条带内直接修复。Clay 共享本次请求的依赖图，逐批分工和调整。

每组交替运行三次。从收到请求计至最后一个目标同步写回。预热、预建连接和事后核验在计时外。"""
    (EXP/'report.md').write_text('\n\n'.join([title,opening,design,body]))
    exporter.CSS=exporter.CSS.replace('2026-12-11','2026-12-22')+"""
        h1 {font-size:17pt;margin-bottom:8pt;}
        h2 {font-size:13pt;margin:10pt 0 5pt;}
        h3 {font-size:11pt;margin:8pt 0 4pt;}
        body {font-size:9.45pt;line-height:1.48;}
        p {margin:4.8pt 0;}
        table {font-size:8.5pt;margin:6.5pt 0;}
        td,th {padding:3.3pt 3pt;}
        figure {margin:8pt 0;}
        figure img {width:100%;}
        table:first-of-type th:nth-child(1),table:first-of-type th:nth-child(2) {width:9%;}
        table:first-of-type th:last-child {width:30%;}
        table:nth-of-type(2) th:first-child {width:9%;}
        table:nth-of-type(2) th:nth-child(2),table:nth-of-type(2) th:nth-child(3) {width:28%;}
        table:nth-of-type(3) th:first-child {width:20%;}
        table:nth-of-type(4) th:first-child {width:31%;}
        table:nth-of-type(4) th:last-child {width:23%;}
        h2:nth-of-type(3),h2:nth-of-type(4) {break-before:page;margin-top:0;}
    """
    info=exporter.export(EXP)
    assert info['source_images']==info['image_draw_operations']==2
    (EXP/'results/report_export.json').write_text(json.dumps(dict(date='2026-12-22',report=info),indent=2,ensure_ascii=False)+'\n')
    print('PDF pages',info['pages'])

if __name__=='__main__':
    main()
