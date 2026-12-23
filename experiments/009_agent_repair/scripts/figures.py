"""Render both report figures using only the public replays table."""
import csv
from pathlib import Path
import os
import sys

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
OUT = EXP/'results/analysis'
FIG = OUT/'figures'
sys.path.insert(0, str(ROOT/'.deps/plotting'))
os.environ.setdefault('MPLCONFIGDIR', str(ROOT/'.deps/matplotlib-cache'))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator, PercentFormatter
from matplotlib.patches import Patch

INK, GREY, GRID = '#17304b', '#445e74', '#dae5ec'
ARMS = [('H', '原分工 · 10 Gbps', '#275988'), ('A', '候选 · 10 Gbps', '#008576'),
        ('U', '原分工 · 不限速', '#ae6020')]
plt.rcParams.update({'font.family': ['Droid Sans Fallback', 'DejaVu Sans'],
                     'axes.unicode_minus': False, 'font.size': 12, 'text.color': INK,
                     'xtick.color': GREY, 'ytick.color': INK, 'axes.titlecolor': INK,
                     'ytick.major.size': 0, 'xtick.major.size': 0, 'axes.axisbelow': True,
                     'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.spines.left': False, 'axes.spines.bottom': False,
                     'grid.linewidth': 0.9, 'grid.color': GRID, 'legend.frameon': False})


def save(fig, name):
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG/(name+'.png'), dpi=190, facecolor='white', bbox_inches='tight', pad_inches=0.13)
    plt.close(fig)


def latency(data, widths):
    fig, panels = plt.subplots(2, 2, figsize=(11, 5.5))
    fig.subplots_adjust(left=.14, right=.93, bottom=.11, top=.88, wspace=.67, hspace=.70)
    for ax, k in zip(panels.flat, widths):
        group = data[k]
        packet = int(group['H']['subpacket_kib'])
        ax.set_title(f'{k}+4    /    {packet} KiB', loc='left', fontsize=14, pad=10)
        low, high = min(t['min_ms'] for t in group.values()), max(t['max_ms'] for t in group.values())
        margin = (high-low)*.09
        ax.set_xlim((low-margin)/1000, (high+margin)/1000)
        for i, (arm, _, color) in enumerate(ARMS):
            row = group[arm]
            lo, mid, hi = [row[key]/1000 for key in ('min_ms', 'elapsed_ms', 'max_ms')]
            ax.plot([lo, hi], [i, i], color=color, marker='|', markersize=8, lw=2)
            ax.plot(mid, i, marker='o', markersize=10, markeredgecolor='white', color=color)
            ax.text(1.025, i, f'{mid:.3f}', color=color, va='center', fontsize=12,
                    transform=ax.get_yaxis_transform())
        ax.set_yticks(range(3), [a[1] for a in ARMS], fontsize=11)
        ax.set_ylim(2.48, -.48)
        ax.grid(axis='x')
        ax.xaxis.set_major_locator(MaxNLocator(nbins=4, min_n_ticks=3))
        ax.tick_params(axis='x', labelsize=10, pad=6)
    fig.text(.525, .005, '单块修复时间（秒）    ·    各图横轴范围不同    ·    圆点为中位数，横线为三次复测范围',
             ha='center', color=GREY, fontsize=11)
    save(fig, 'latency')


def breakdown(data, widths):
    fig, ax = plt.subplots(figsize=(11, 4.45))
    colors = ['#285586', '#7c69b3', '#d88e36', '#0c8578']
    labels = ['建图', '分工与检查', '翻译、下发与协调', '节点执行']
    ticks = []
    for i, k in enumerate(widths):
        for j, arm in enumerate(('H', 'A')):
            pos = 2.6*i+j
            row = data[k][arm]
            ticks.append((pos, f'{k}+4   '+('原分工' if j == 0 else '候选')))
            portions = [
                row['graph_ms'], row['placement_ms']+row['validation_ms']+row['decision_other_ms'],
                row['translate_ms']+row['dispatch_ms']+row['coordination_ms'], row['execution_ms']]
            start = 0
            for duration, color in zip(portions, colors):
                frac = duration/row['elapsed_ms']
                ax.barh(pos, frac, left=start, color=color, height=.77)
                if frac >= .085:
                    ax.text(start+frac/2, pos, f'{frac:.1%}', color='white' if color != colors[2] else INK,
                            ha='center', va='center', fontsize=11)
                start += frac
            ax.text(1.018, pos, f"{row['elapsed_ms']/1000:.3f} s", va='center')
    ax.set_yticks([t[0] for t in ticks], [t[1] for t in ticks])
    ax.tick_params(axis='y', pad=11)
    ax.set_ylim(ticks[-1][0]+.65, -.65)
    ax.set_xlim(0, 1)
    ax.set_xticks([i/5 for i in range(6)])
    ax.xaxis.set_major_formatter(PercentFormatter(xmax=1))
    ax.grid(axis='x')
    ax.legend(handles=[Patch(color=c, label=t) for c,t in zip(colors, labels)], loc='lower center',
              bbox_to_anchor=(.5, 1.015), ncol=4, borderaxespad=0, handlelength=1.3, fontsize=12)
    save(fig, 'breakdown')


def main():
    data = {}
    with (OUT/'replays.csv').open() as f:
        for row in csv.DictReader(f):
            data.setdefault(int(row['k']), {})[row['arm']] = {
                k: float(v) for k, v in row.items() if k.endswith('_ms') or k=='subpacket_kib'}
    widths = sorted(data)
    assert widths == [20, 24, 28, 32]
    latency(data, widths)
    breakdown(data, widths)


if __name__ == '__main__':
    main()
