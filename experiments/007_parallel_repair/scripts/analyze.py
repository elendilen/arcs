"""Regenerate the figures and medians from the checked, portable trial table."""
from collections import defaultdict
import csv
import importlib.util
from pathlib import Path

EXP=Path(__file__).resolve().parents[1]
OUT=EXP/'results/analysis'
FIG=OUT/'figures'
INK='#142E46'
SLATE='#466075'
GRID='#DCE5EB'
COLORS=dict(ppr='#258882',rp='#75BCB3',rb='#258882',hyper='#355995')


def read(prefix=''):
    groups=defaultdict(list)
    with (OUT/(prefix+'trials.csv')).open() as f:
        for data in csv.DictReader(f):
            r={k:(v if k=='method' else float(v) if v else None) for k,v in data.items()}
            groups[int(r['k']),int(r['lost']),int(r['blocks']),r['method']].append(r)
    assert len(groups)==16
    for key,vals in groups.items():
        assert sorted(v['repeat'] for v in vals)==[1,2,3]
        vals.sort(key=lambda r:r['total_ms'])
    return groups


def summarize(groups):
    rows=[]
    for (k,lost,count,mode),values in sorted(groups.items()):
        low,mid,high=values
        row=dict(k=k,lost=lost,blocks=count,method=mode,median_ms=mid['total_ms'],
                 min_ms=low['total_ms'],max_ms=high['total_ms'],mib_s=mid['mib_s'],
                 median_trial=int(mid['repeat']))
        for col in ['graph_ms','metadata_ms','joins_ms','topology_ms','decision_ms','assembly_ms',
                    'execution_ms','overlap_ms','other_ms','visible_decision_ms','visible_assembly_ms',
                    'visible_prep_ms','prep_percent','read_mib','sent_mib','target_mib','peak_batch_mib','max_helper_sent_mib']:
            row[col]=mid[col]
        rows.append(row)
    with (OUT/'groups.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=rows[0],lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def plotting():
    spec=importlib.util.spec_from_file_location('style',EXP.parent/'001_baseline/scripts/analyze.py')
    style=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(style)
    plt,chinese=style.configure_plotting()
    if not chinese:
        raise RuntimeError('A CJK font is required')
    plt.rcParams.update({'text.color':INK,'axes.labelcolor':SLATE,'xtick.color':SLATE,
                         'ytick.color':SLATE,'axes.edgecolor':GRID,'axes.spines.left':False})
    return plt


def save(plt,fig,name):
    FIG.mkdir(exist_ok=True,parents=True)
    fig.savefig(FIG/(name+'.png'),dpi=190,facecolor='white')
    plt.close(fig)


def compare(plt,groups):
    from matplotlib.patches import Patch
    fig,axes=plt.subplots(1,3,figsize=(12.4,4.65))
    fig.subplots_adjust(left=.06,right=.986,bottom=.143,top=.72,wspace=.29)
    fig.text(.025,.9,'单块看等待时间，整节点看每秒恢复的数据量',fontsize=17)
    fig.text(.026,.805,'单块      ',fontsize=11,color=SLATE)
    fig.text(.678,.805,'整节点',fontsize=11,color=SLATE)
    for left,items in [(.071,[('ppr','WiseCode 部分并行'),('rp','WiseCode 流水线'),('hyper','Clay + HyperParaRC')]),
                       (.73,[('rb','WiseCode + RepairBoost'),('hyper','Clay')])]:
        fig.legend(handles=[Patch(color=COLORS[m],label=s) for m,s in items],
                   loc='center left',bbox_to_anchor=(left,.817),frameon=False,
                   fontsize=10.5,ncol=len(items),columnspacing=1.3,handlelength=1.15,handletextpad=.45)
    for ax,k in zip(axes,[20,32,None]):
        ax.set_axisbelow(True)
        ax.grid(axis='y',color=GRID)
        ax.tick_params(length=0,pad=6)
        items=['ppr','rp','hyper'] if k else ['rb','hyper']
        width=.235 if k else .29
        top=0
        entries=[]
        for idx in [0,1]:
            for j,m in enumerate(items):
                key=(k,idx*(k-4),1,m) if k else ([20,32][idx],0,8,m)
                vals=groups[key]
                ns=sorted([d['total_ms'] if k==20 else d['total_ms']/1000 if k else d['mib_s'] for d in vals])
                top=max(top,max(ns))
                entries.append((idx+(j-(len(items)-1)/2)*width,m,*ns))
        for x,m,low,value,high in entries:
            ax.bar(x,value,width=width*.89,color=COLORS[m],zorder=3)
            ax.errorbar(x,value,yerr=[[value-low],[high-value]],color=INK,capsize=3,lw=.85,zorder=4)
            label=f'{value:.2f}' if k==32 else f'{value:.0f}' if k else f'{value:.1f}'
            ax.text(x,high+top*.027,label,ha='center',va='bottom',fontsize=10.2)
        ax.set_xlim(-.52,1.52)
        ax.set_ylim(0,top*1.23)
        ax.set_xticks([0,1],['块 0',f'块 {k-4}'] if k else ['20+4','32+4'])
        title=(f'{k}+4  单块 · '+('毫秒' if k==20 else '秒')+'  ↓') if k else '整节点 · MiB/s  ↑'
        ax.set_title(title,loc='left',fontsize=12,pad=5,color=INK)
    save(plt,fig,'comparison')


def breakdown(plt,groups):
    from matplotlib.patches import Patch
    fig,ax=plt.subplots(figsize=(12.4,4.4))
    fig.subplots_adjust(left=.155,right=.89,bottom=.112,top=.744)
    fig.text(.023,.896,'Clay 在线修复的时间花在哪里？',fontsize=17)
    fig.text(.896,.765,'总用时',fontsize=10.5,color=SLATE)
    colors=['#365993','#DF8439','#A8B9CA','#208376']
    parts=['建依赖图','决定计算位置','组装任务与其他','实际执行']
    fig.legend(handles=[Patch(color=c,label=v) for c,v in zip(colors,parts)],loc='center left',
               bbox_to_anchor=(.143,.805),fontsize=11,frameon=False,ncol=4,columnspacing=2.0,handlelength=1.2)
    labels=[]
    pos=[5.4,4.4,3.4,2,1,0]
    rows=[(k,l,c) for k in (20,32) for l,c in [(0,1),(k-4,1),(0,8)]]
    for y,(k,l,c) in zip(pos,rows):
        labels.append(f'{k}+4    '+('整节点' if c==8 else f'块 {l}'))
        r=groups[k,l,c,'hyper'][1]
        total=r['total_ms']
        series=[r['graph_ms'],r['visible_decision_ms'],r['visible_assembly_ms']+r['other_ms'],r['execution_ms']]
        assert abs(sum(series)-total)<1e-4
        left=0
        for j,(v,color) in enumerate(zip(series,colors)):
            width=v/total*100
            ax.barh(y,width,height=.69,left=left,color=color)
            if width>=4.8:
                ax.text(left+width/2,y,f'{width:.1f}%',color=INK if j==2 else 'white',
                        ha='center',va='center',fontsize=10.3)
            left+=width
        ax.text(101.2,y,f'{total:.0f} ms' if total<1000 else f'{total/1000:.2f} s',
                va='center',fontsize=11)
    ax.set_yticks(pos,labels)
    ax.set_xticks([0,25,50,75,100],[f'{p}%' for p in range(0,101,25)])
    ax.set_xlim(0,100)
    ax.set_ylim(-.56,5.96)
    ax.tick_params(length=0,pad=7)
    ax.axhline(2.7,color=GRID,lw=.8)
    save(plt,fig,'hyper_time')


def main():
    data=read()
    summarize(data)
    plt=plotting()
    compare(plt,data)
    breakdown(plt,data)


if __name__=='__main__':
    main()
