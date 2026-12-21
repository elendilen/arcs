#!/usr/bin/env python3
"""Stack the measured wall times. Timeout rows never enter a denominator."""
from pathlib import Path
import importlib.util
import json

EXP = Path(__file__).resolve().parents[1]
OUT = EXP / 'results' / 'analysis'
PAL = ['#A13B25', '#F0A34A', '#AFC5D3', '#126B71']
NAME = ['首次分工', '调整时重新分工', '建图及其他准备', '派发与执行']
INK = '#162F40'
MUTED = '#496174'
GRID = '#D9E2E9'


def configure():
    src = EXP.parent / '001_baseline/scripts/analyze.py'
    spec = importlib.util.spec_from_file_location('settings',src)
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    plt, chinese = settings.configure_plotting()
    if not chinese:
        raise RuntimeError('missing Chinese font')
    plt.rcParams.update({'text.color':INK, 'xtick.color':MUTED, 'ytick.color':MUTED,
                         'axes.labelcolor':INK, 'axes.edgecolor':GRID, 'axes.spines.left':False})
    return plt


def parts(g):
    return [g['init_s'], g['adjust_s'], g['graph_s']+g['book_s']+g['pack_s'], g['run_s']]


def seconds(t):
    return f'{t:.3f}' if t < 10 else f'{t:.2f}'


def frame(plt, title, subtitle, height):
    from matplotlib.patches import Patch
    fig = plt.figure(figsize=(12.1,height))
    fig.text(.038,.934,title,fontsize=19)
    fig.text(.039,.881,subtitle,color=MUTED,fontsize=11.4)
    fig.legend(handles=[Patch(color=c,label=s) for c,s in zip(PAL,NAME)], ncol=4, frameon=False,
               loc='center left',bbox_to_anchor=(.038,.813),borderaxespad=0,handlelength=1.45,
               handleheight=.96, columnspacing=2.2,fontsize=11.4)
    return fig


def shares(plt, groups, note):
    fig = frame(plt,'HyperParaRC  |  在线调度占一次并行修复的比例',
                '红色和橙色合计为调度时间。每条对应一个故障位置，右侧列出调度占比与平均修复时间。',7.4)
    ax = fig.add_axes([.207,.142,.546,.565])
    ax.set_xlim(0,100)
    ys = [i + (i//2)*.46 for i in range(len(groups))]
    ax.set_ylim(ys[-1]+.67,-.67)
    ax.set_xticks(range(0,101,25),[f'{i}%' for i in range(0,101,25)])
    ax.tick_params(length=0,pad=7,labelsize=10.5)
    ax.set_yticks([])
    ax.set_axisbelow(True)
    ax.grid(axis='x',color=GRID,linewidth=.8)
    for x, label in [(0.08,'条带 / α'),(.159,'故障块'),(.827,'调度占比'),(.941,'总时间 (秒)')]:
        fig.text(x,.735,label,ha='center',fontsize=11,color=MUTED)
    for i,(y,g) in enumerate(zip(ys,groups)):
        start=0.
        for j,(seg,c) in enumerate(zip(parts(g),PAL)):
            value=100*seg/g['total_s']
            ax.barh(y,value,.77,left=start,color=c)
            if value>13:
                ax.text(start+value/2,y,f'{value:.1f}%',ha='center',va='center',fontsize=11.5,
                        color='white' if j in (0,3) else INK)
            start+=value
        def mark(x, y_value, txt, **attrs):
            ax.text((x-.207)/.546, y_value, txt, ha='center',va='center',clip_on=False,
                    transform=ax.get_yaxis_transform(), **attrs)
        mark(.159,y,str(g['failed']),fontsize=12)
        mark(.827,y,f"{g['schedule_pct']:.2f}%",fontsize=12.5,color=PAL[0],fontweight='bold')
        mark(.941,y,seconds(g['total_s']),fontsize=11.8)
        if not i%2:
            mark(.08,y+.22,f"{g['k']}+4",fontsize=13,fontweight='bold')
            mark(.08,y+.79,f"α = {g['alpha']:,}",fontsize=10.6,color=MUTED)
        elif i<len(groups)-1:
            ax.plot([-.31,1.44],[y+.73]*2,transform=ax.get_yaxis_transform(),clip_on=False,color=GRID,lw=.8)
    fig.text(.038,.034,note,fontsize=10.3,color=MUTED)
    return fig


def wall(plt, groups, note):
    fig = frame(plt,'HyperParaRC  |  一次在线修复的各阶段用时',
                '每根柱的高度为平均修复总时间，柱顶标出秒数。各面板纵轴不同，黑线表示实测最小值到最大值。',6.75)
    widths = sorted({g['k'] for g in groups})
    axes=fig.subplots(1,len(widths),squeeze=False)[0]
    fig.subplots_adjust(left=.063,right=.987,bottom=.171,top=.668,wspace=.32)
    for ax,k in zip(axes,widths):
        pair = [g for g in groups if g['k']==k]
        ax.set_title(f"{k}+4   ·   α = {pair[0]['alpha']:,}",fontsize=12.8,pad=15,color=INK)
        ax.set_axisbelow(True)
        ax.grid(axis='y',color=GRID,lw=.75)
        ax.tick_params(length=0,labelsize=10.5,pad=6)
        limit = max(g['total_s_max'] for g in pair)
        ax.set_ylim(0,limit*1.24)
        ax.set_xlim(-.5,1.5)
        ax.set_xticks([0,1],[f"块 {g['failed']}" for g in pair])
        for i,g in enumerate(pair):
            start=0
            for j,(duration,c) in enumerate(zip(parts(g),PAL)):
                ax.bar(i,duration,.64,bottom=start,color=c)
                if duration > limit*.19 and j<2:
                    ax.text(i,start+duration/2,seconds(duration),ha='center',va='center',
                            color='white' if j==0 else INK,fontsize=10.5)
                start+=duration
            ax.errorbar(i,start,yerr=[[start-g['total_s_min']],[g['total_s_max']-start]],
                        fmt='none',ecolor=INK,elinewidth=1.15,capsize=3)
            ax.text(i,g['total_s_max']+limit*.043,seconds(start),va='bottom',ha='center',
                    fontsize=11.1,fontweight='bold')
    axes[0].set_ylabel('时间（秒）',fontsize=11.5)
    fig.text(.038,.036,note,fontsize=10.3,color=MUTED)
    return fig


def main():
    data = json.loads((OUT/'summary.json').read_text())
    groups = [g for g in data['groups'] if g['completed'] > 0]
    if len(groups)%2 or any(a['k']!=b['k'] or (a['position'],b['position'])!=('low','high')
                            for a,b in zip(groups[::2],groups[1::2])):
        raise ValueError('expected a complete pair of positions for each plotted width')
    if any(g['completed']!=3 for g in groups):
        raise ValueError('check partial groups before drawing')
    note = 'Clay  ·  每块 2 MiB  ·  本机多进程 TCP  ·  每位置 3 次  ·  总时间含写回同步'
    missing = [g for g in data['groups'] if not g['completed']]
    if missing:
        if len(missing) != 2 or any(g['k'] != 24 for g in missing):
            raise ValueError('check unmeasured groups')
        note+='  ·  24+4 两次均未完成，单独报告'
    plt = configure()
    directory=OUT/'figures'
    directory.mkdir(exist_ok=True)
    for func,name in [(shares,'scheduling_share'),(wall,'repair_seconds')]:
        fig=func(plt,groups,note)
        for ext in ['png','pdf']:
            fig.savefig(directory/f'{name}.{ext}',dpi=205,facecolor='white')
        plt.close(fig)


if __name__=='__main__':
    main()
