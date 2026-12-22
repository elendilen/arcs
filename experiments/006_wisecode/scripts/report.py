"""Export the reviewed results with their matching tables to a standalone PDF."""
import csv
import sys

from prepare import EXP, write

sys.path.insert(0, str(EXP.parent))
import export_reports as exporter

OUT = EXP/'results/analysis'


def read_csv(name):
    with (OUT/name).open() as src:
        return list(csv.DictReader(src))


def seconds(row):
    t,lo,hi=[float(row[key])/1000 for key in ('median_ms','min_ms','max_ms')]
    return f'{t:.3f}（{lo:.3f}–{hi:.3f}）'


def table_text():
    groups={(r['k'],r['blocks'],r['lost'],r['code']):r for r in read_csv('groups.csv')}
    timings=['| 条带 | 丢失位置 | WiseCode 复现（秒） | Clay（秒） | 需缩短 |',
             '|---|---|---:|---:|---:|']
    node=['| 条带 | WiseCode 复现 | Clay | 输入量（WiseCode / Clay） |',
          '|---|---:|---:|---:|']
    for r in read_csv('comparisons.csv'):
        k,n,lost=r['k'],r['blocks'],r['lost']
        w,c=[groups[k,n,lost,code] for code in ('wise','clay')]
        label = '节点 0' if n=='8' else '块 '+lost
        timings.append(f"| {k}+4 | {label} | {seconds(w)} | {seconds(c)} | {float(r['clay_percent_to_save']):.1f}% |")
        if n=='8':
            node.append(f"| {k}+4 | {float(w['mib_s']):.2f} MiB/s | {float(c['mib_s']):.2f} MiB/s | {float(w['input_mib']):.0f} / {float(c['input_mib']):.0f} MiB |")
    return '\n'.join(timings), '\n'.join(node)


def main():
    if '--tables' in sys.argv:
        print(*table_text(),sep='\n\n')
        return
    analysis=(EXP/'ANALYSIS.md').read_text()
    if any(table not in analysis for table in table_text()):
        raise ValueError('Report and measured tables differ. Review ANALYSIS.md before publication.')
    title, body=analysis.split('\n',1)
    design="""
## 实验目的与设计

在相同的直接修复流程下，比较 WiseCode 和 Clay 存储同一批数据要占多少空间、恢复一个块或一个节点要多久，再判断智能体能优化哪些时间。

每块 8 MiB。WiseCode 按论文独立复现，α 为 64。Clay 使用 ARCS 原库，20+4 和 32+4 的 α 分别为 4,096 和 262,144。两边在一台服务器运行独立的逻辑节点，经 TCP 和 Redis 通信。每次先校验并预读文件，移走故障原块，再开始计时。

单块分别丢第 0 块和第 k−4 块。整节点一次移走节点 0 上全部 8 个不同条带的块，最多两个请求在途，目标依次解码。计时从协调器开始处理到最后一个目标写回并确认同步完成。预编码、进程启动和事后校验不计入。

## 实验结果
"""
    (EXP/'report.md').write_text(title+'\n'+design+body)
    exporter.CSS=exporter.CSS.replace('2026-12-11','2026-12-22')+"""
      h1 { font-size:18pt; margin-bottom:9pt; }
      h2 { font-size:13.5pt; margin:11pt 0 5pt; }
      h3 { margin:8pt 0 4pt; font-size:11pt; }
      body { line-height:1.48; font-size:9.7pt; }
      p {margin:5pt 0;}
      figure {margin:8pt 0;}
      figure img {width:100%;}
      th,td {padding:3pt 3pt;}
      table {font-size:8.7pt; margin:7pt 0;}
      table:first-of-type th:nth-child(1),table:first-of-type th:nth-child(2) {width:10%;}
      table:first-of-type th:nth-child(5) {width:12%;}
      table:nth-of-type(2) th:first-child {width:22%;}
      table:nth-of-type(3) th:first-child {width:12%;}
      table:nth-of-type(3) th:last-child {width:36%;}
      h2:nth-of-type(3),h2:nth-of-type(4) {break-before:page; margin-top:0;}
    """
    info=exporter.export(EXP)
    if info['source_images']!=2 or info['image_draw_operations']!=2:
        raise ValueError('missing plots')
    write(EXP/'results/report_export.json',dict(date='2026-12-22',report=info))
    print('PDF pages:',info['pages'])

if __name__=='__main__':
    main()
