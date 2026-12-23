"""Update marked Markdown tables and export the 009 report from public data."""
import csv
import json
from pathlib import Path
import re
from statistics import median
import sys

EXP = Path(__file__).resolve().parents[1]
OUT = EXP/'results/analysis'
sys.path.insert(0, str(EXP.parent))
import export_reports as er


def table(head, rows):
    columns = head.split()
    lines = [columns, ['---']+['---:']*(len(columns)-1)]
    for row in rows:
        assert len(row) == len(columns), row
        lines.append(list(map(str, row)))
    return '\n'.join('| '+' | '.join(row)+' |' for row in lines)


def read(name):
    with (OUT/(name+'.csv')).open() as f:
        return list(csv.DictReader(f))


def fmt(value, precision=1):
    return f'{float(value):,.{precision}f}'


def tables():
    trials, replays = read('trials'), read('replays')
    history = json.loads((OUT/'search.json').read_text())
    comparisons = read('comparisons')
    summary, phases, traffic, sink, helpers, search, offline, size = ([] for _ in range(8))
    for row in comparisons:
        k = row['k']
        label = k+'+4'
        selected = row['selected']
        trace = {t['arm']: t for t in replays if t['k'] == k}
        h, a, u = (trace[arm] for arm in 'HAU')
        summary.append([label, h['subpacket_kib'], *[fmt(float(t['elapsed_ms'])/1000, 3)
                       for t in (h, a, u)], selected, f"{float(row['A_saving_pct']):+.2f}%"])
        size.append([label, fmt(4**((int(k)+4)//4), 0), h['subpacket_kib'], fmt(h['vertices'], 0),
                     fmt(float(h['commands_bytes'])/2**20, 2), fmt(h['read_mib'], 0)])
        for t in (h, a):
            phases.append([label+' '+t['arm'], *[fmt(t[f+'_ms']) for f in
                           ['graph', 'placement', 'validation', 'translate', 'dispatch', 'execution']],
                           fmt(float(t['decision_other_ms'])+float(t['coordination_ms'])),
                           fmt(t['elapsed_ms'])])
        def exec_med(arm):
            return median(float(r['execution_ms']) for r in trials
                          if r['k'] == k and r['arm'] == arm)
        traffic.append([label, fmt(h['tx_mib']), fmt(a['tx_mib']), fmt(h['helper_peak_mib']),
                        fmt(a['helper_peak_mib']), fmt(row['cap_delta_ms']),
                        fmt(row['cap_execution_delta_ms'])])
        other = sum(float(h[key]) for key in ['before_sink_ms', 'after_sink_ms', 'sink_compute1_ms',
                    'sink_compute2_ms','sink_compute3_ms','sink_exchange0_ms','sink_exchange1_ms'])
        sink.append([label, fmt(h['sink_unpack_ms'], 2), fmt(h['sink_setup_ms'], 2),
                     fmt(h['sink_exchange2_ms']), fmt(h['sink_exchange3_ms']), fmt(h['sink_write_ms']),
                     fmt(h['sink_sync_ms'], 3), fmt(other, 2), fmt(h['execution_ms'])])
        helpers.append([label, fmt(h['max_helper_read_ms']), fmt(h['max_helper_compute_ms']),
                        fmt(h['sink_rx_sleep_ms']), *[fmt(exec_med(arm)) for arm in 'HAU']])
        policies = {c['name']: c for it in history[k]['rounds'] for c in it['candidates']}
        challenger = policies[row['challenger']]
        weights = '/'.join(str(challenger['rule'][x]) for x in ('peak', 'traffic', 'compute'))
        search.append([label, row['challenger'], weights, fmt(policies['00-hyper']['median_ms']),
                       fmt(challenger['median_ms']), selected,
                       fmt(float(trace[selected]['elapsed_ms'])-float(h['elapsed_ms']))])
        offline.append([label, fmt(row['prep_s'], 2), fmt(row['perception_ms'], 3),
                        fmt(row['decision_ms'], 3), fmt(float(row['execution_ms'])/1e3, 3),
                        fmt(row['feedback_ms'], 3), fmt(row['search_s'], 3), fmt(row['case_s'], 2)])
    cal = read('calibration')
    rates = []
    for mode, title in [('one','一对一'),('fan_in','四对一'),('fan_out','一对四'),('duplex','双向每方向')]:
        rates_for = {b:[float(t['gbps_per_direction']) for t in cal
                        if t['direction'] == mode and t['cap_gbps']==b] for b in ('10','0')}
        values = rates_for['10']
        rates.append([title, fmt(min(values), 3), fmt(median(values), 3), fmt(max(values), 3),
                      fmt(median(rates_for['0']), 3)])
    return {
        'summary': table('条带 子包KiB 原分工H 候选A 不限速U 选中 A节时率', summary),
        'phases': table('条带 建图 分工 检查 翻译 下发 执行 其他 总计', phases),
        'traffic': table('条带 H发送 A发送 H峰值 A峰值 总时间差 执行差', traffic),
        'sink': table('条带 解包 准备 交换2 交换3 写回 同步 其余 执行', sink),
        'helpers': table('条带 助手读 助手算 目标限速等待 H执行 A执行 U执行', helpers),
        'search': table('条带 入围候选 权重 H搜索 A搜索 选中 复测变化', search),
        'offline': table('条带 准备s 感知ms 提案ms 试跑s 反馈ms 搜索s 全组s', offline),
        'size': table('条带 子分块数 子包KiB 计算顶点 指令MiB 助手读MiB', size),
        'rates': table('方向 限速最小 限速中位 限速最大 不限速中位', rates),
    }


def render():
    source = EXP/'ANALYSIS.md'
    text = source.read_text()
    for key, content in tables().items():
        marker = f'<!-- table:{key} -->'
        end = '<!-- end -->'
        text, count = re.subn(re.escape(marker)+'.*?'+re.escape(end),
                              marker+'\n\n'+content+'\n\n'+end, text, flags=re.S)
        if count != 1:
            raise ValueError(key)
    source.write_text(text)
    main, extra = text.split('## 复现步骤', 1)
    report = (main.rstrip()+'\n\n## 实验目的与实验设计\n\n'
              '使用同一版 HyperParaRC 执行器，对照原分工、智能体生成的候选和关闭限速的原分工。'
              '考察调整计算位置能否缩短在线时延，以及带宽上限对墙钟的影响。\n\n'
              '统一使用数据块 0 和真实编码的健康输入，每次修复一条条带。输入的编码和校验独立于请求时钟。'
              '\n\n### 复现步骤\n'+extra)
    (EXP/'report.md').write_text(re.sub('<!--.*?-->\\n*', '', report))
    er.CSS = er.CSS.replace('2026-12-11', '2026-12-23') + '''
@page {margin:16mm 15mm 16mm;}
body {font-size:10pt;line-height:1.53;}
h1 {font-size:18pt; margin:0 0 9pt;}
h2 {break-before:page; margin:0 0 8pt; font-size:15pt;}
h3 {margin:10pt 0 4pt;}
p {margin:5pt 0;}
table {table-layout:auto; margin:8pt 0; font-size:9pt;line-height:1.4;}
td,th {padding:4pt 3pt;text-align:right;}
td:first-child,th:first-child {text-align:left;}
tbody tr:nth-child(even) {background:#f5f8fb;}
figure {margin:9pt 0 6pt;}
figure img {width:100%;}
figcaption {font-size:8.8pt;line-height:1.42;}
pre {font-size:8.2pt; line-height:1.38;}
'''
    result = er.export(EXP)
    (EXP/'results/report_export.json').write_text(json.dumps(
        {'date':'2026-12-23', 'report':result}, ensure_ascii=False, indent=2)+'\n')
    print(result['pages'], 'pages,', result['embedded_pdf_images'], 'figures')


if __name__ == '__main__':
    render()
