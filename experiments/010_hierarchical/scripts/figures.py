"""Draw 010 charts from public trial and per-batch tables alone."""
import csv
import os
from pathlib import Path
import sys
from statistics import median

EXP=Path(__file__).resolve().parents[1]
ROOT=EXP.parents[1]
OUT=EXP/'results/analysis'
FIG=OUT/'figures'
sys.path.insert(0,str(ROOT/'.deps/plotting'))
os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'.deps/matplotlib-cache'))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

INK='#17304b'
GREY='#53697c'
GRID='#e2e9ef'
PALETTE=dict(F='#6b7e92',X='#466bb2',S='#8868a5',R='#007f78',A='#c46830',G='#305caa')
LABEL=dict(F='完整图',X='全量指令',S='静态模板',R='就绪执行',A='动态改派',G='约束改派')
WIDTHS=[20,24,28,32]
SIZES=['256 MiB','256 MiB','1 GiB','4 GiB']
plt.rcParams.update({'font.family':['Droid Sans Fallback','DejaVu Sans'],
    'axes.unicode_minus':False,'axes.spines.top':False,'axes.spines.right':False,
    'axes.spines.bottom':False,'axes.spines.left':False,'axes.axisbelow':True,
    'axes.titlecolor':INK,'axes.titlelocation':'left','axes.titlepad':8,
    'font.size':12,'axes.titlesize':14,'text.color':INK,'ytick.color':INK,'xtick.color':GREY,
    'ytick.major.size':0,'xtick.major.size':0,'grid.color':GRID,'grid.linewidth':.85,
    'legend.frameon':False})


def rows(name):
    with (OUT/(name+'.csv')).open() as f:
        return list(csv.DictReader(f))


def write(fig,name):
    FIG.mkdir(parents=True,exist_ok=True)
    fig.savefig(FIG/(name+'.png'),dpi=180,facecolor='white',bbox_inches='tight',pad_inches=.15)
    plt.close(fig)


def latency(trials):
    fig,axes=plt.subplots(2,2,figsize=(11.5,6))
    fig.subplots_adjust(left=.11,right=.965,top=.922,bottom=.11,hspace=.58,wspace=.42)
    for ax,k,size in zip(axes.flat,WIDTHS,SIZES):
        group=[r for r in trials if r['study']=='main' and int(r['k'])==k]
        limit=max(float(v['ms']) for v in group)/1000
        ax.set_title(f'{k}+4     /     {size}')
        for i,m in enumerate('FXSRA'):
            low,mid,high=sorted(float(v['ms'])/1000 for v in group if v['mode']==m)
            ax.barh(i,mid,height=.64,color=PALETTE[m])
            ax.plot([low,high],[i,i],lw=1.6,marker='|',markersize=7,color=INK)
            ax.text(high+.027*limit,i,f'{mid:.3f}',va='center',fontsize=11)
        ax.set_yticks(range(5), [m+'  '+LABEL[m] for m in 'FXSRA'],fontsize=11)
        ax.set_xlim(0,1.23*limit)
        ax.set_ylim(4.55,-.55)
        ax.tick_params(axis='x',labelsize=10)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.grid(axis='x')
    fig.text(.535,.01,'单块修复时间（秒）    ·    柱长为中位数，短线表示三次复测的范围',ha='center',color=GREY)
    write(fig,'latency')


def pressure(batches):
    fig,axes=plt.subplots(2,2,figsize=(11.5,5.6))
    fig.subplots_adjust(left=.089,right=.98,bottom=.105,top=.81,wspace=.24,hspace=.56)
    for ax,k in zip(axes.flat,WIDTHS):
        data=[r for r in batches if int(r['k'])==k and int(r['batch'])]
        ax.set_title(f'{k}+4')
        for study,m,line in [('main','A','-'),('guard','R','--'),('guard','G','-')]:
            by_rep=[[int(v['peak_reductions']) for v in data if v['study']==study
                     and v['mode']==m and int(v['rep'])==rep] for rep in range(3)]
            assert all(len(row)==len(by_rep[0])>0 for row in by_rep)
            y=[median(vals) for vals in zip(*by_rep)]
            ax.plot(range(1,len(y)+1),y,color=PALETTE[m],lw=2.1,linestyle=line,
                    marker='o' if len(y)<20 else None,markersize=5,label=m+'  '+LABEL[m])
        ax.grid(axis='y')
        ax.set_ylim(bottom=0)
        ax.set_xticks({4:[1,2,3,4],16:[1,4,8,12,16],64:[1,16,32,48,64]}[len(y)])
        ax.tick_params(axis='both',labelsize=10)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4,integer=True))
    fig.legend(*axes.flat[0].get_legend_handles_labels(),ncol=3,loc='upper center',
               bbox_to_anchor=(.53,.994))
    fig.text(.53,.005,'批次序号',ha='center',color=GREY)
    fig.text(.002,.415,'最忙节点的汇聚任务数',rotation=90,va='center',color=GREY)
    write(fig,'pressure')


if __name__=='__main__':
    latency(rows('trials'))
    pressure(rows('batches'))
