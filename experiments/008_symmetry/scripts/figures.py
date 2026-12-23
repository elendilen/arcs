"""Render the six E1-E4 figures from the published summary and individual trials."""
import csv,sys,importlib.util,math,json,statistics
from pathlib import Path

EXP=Path(__file__).resolve().parents[1]
OUT=EXP/'results/analysis'
FIG=OUT/'figures'
spec=importlib.util.spec_from_file_location('plotutils',EXP.parent/'001_baseline/scripts/analyze.py')
style=importlib.util.module_from_spec(spec)
spec.loader.exec_module(style)
plt,zh=style.configure_plotting()
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter,NullLocator,MaxNLocator
import numpy as np

INK='#132D46'
GREY='#597184'
plt.rcParams.update({'font.size':12,'axes.labelcolor':INK,'text.color':INK,'xtick.color':INK,
    'ytick.color':INK,'axes.edgecolor':'#CAD7E1','axes.titlepad':11,'legend.frameon':False,
    'axes.spines.left':False,'xtick.major.size':0,'ytick.major.size':0,'lines.linewidth':2.1,
    'axes.axisbelow':True,'grid.linewidth':.8,'grid.color':'#DFE8EF','axes.labelpad':6,
    'axes.titlesize':14,'axes.titlelocation':'left','axes.grid':True,'axes.grid.axis':'y'})
H,F,S,D,A,W='hyper_orig hyper_fast sym_single sym_double sym_double_full wisecode'.split()
names={H:'全图',F:'紧凑全图',S:'单对称',D:'双对称',A:'双对称全量',W:'WiseCode'}
colors={H:'#385C8D',F:'#8193A6',S:'#E48927',D:'#008579',A:'#8D60BB',W:'#BF4763'}
markers={H:'o',F:'x',S:'s',D:'D',A:'^',W:'v'}
main=[H,S,D,W];ablation=[H,A,S,D,W]
cases=[(10,0),(14,0),(14,8),(16,0),(20,0),(24,0),(28,0),(32,0)]
ticks=['10','14a','14b','16','20','24','28','32']
xs=np.arange(8)
sizes=[8,16,64,128,256]
num=[10,50,100,500,1000]
def load(name):
    for row in csv.DictReader((OUT/name).open()):
        yield {k:(v if k in ('method','tag','digest','cpus') else float(v)) for k,v in row.items()}
def key(r):
    return tuple(r[k] for k in ('n','method','forced','mib','warm','count','overlap'))
data={key(row):row for row in load('summary.csv')}
trial={}
for row in load('trials.csv'):trial.setdefault(key(row),[]).append(row)
def get(n,m,f=0,b=8,w=0,count=1,o=0):
    return data[n,m,f,b,w,count,o]
def row(n,m,f=0):
    return sorted(trial[n,m,f,8,0,1,0],key=lambda r:r['total_ms'])[1]
def single(m,k,w=0):
    return np.array([get(n,m,f,w=w)[k] for n,f in cases])
def fmt(x,p=None):
    if x>=1000:return f'{x:,.0f}'
    if x==0:return '0'
    return f'{x:.6g}'
def logy(ax):
    ax.set_yscale('log')
    ax.yaxis.set_minor_locator(NullLocator())
    ax.yaxis.set_major_formatter(FuncFormatter(fmt))
def place(ax,x,t):
    ax.set_xticks(x,t)
    ax.xaxis.set_minor_locator(NullLocator())
    ax.tick_params(length=0,pad=6)
def legend(fig,handles,y=.08,size=11,ncol=None):
    fig.legend(handles=handles,loc='center',bbox_to_anchor=(.5,y),ncol=ncol or len(handles),
               handlelength=1.9,columnspacing=1.6,fontsize=size,handletextpad=.55)
def save(fig,filename):
    fig.savefig(FIG/filename,dpi=185,facecolor='white',bbox_inches='tight',pad_inches=.16)
    plt.close(fig)
def barhandles(methods):
    return [Patch(fc=colors[m],label=names[m]) for m in methods]
def handle(m,ls='-',label=None):
    return Line2D([],[],marker=markers[m],ls=ls,ms=7,color=colors[m],label=label or names[m])
def line(ax,x,y,m,ls='-',bands=None):
    if bands is not None:
        lo,hi=bands
        ax.fill_between(x,lo,hi,color=colors[m],alpha=.105,linewidth=0)
    ax.plot(x,y,marker=markers[m],ms=6.6,color=colors[m],linestyle=ls,
            markeredgewidth=1.3,markerfacecolor='white' if m in (A,S,F) else colors[m])

def fig1():
    phases=['graph_ms','color_ms','translate_ms','dispatch_ms','execute_ms']
    labels=['建图 / 建模','着色 / 传输决策','翻译','下发','执行']
    palette=['#395E93','#28A08D','#EBA94A','#9D68A7','#C3D4E1']
    fig,axes=plt.subplots(2,5,figsize=(17.3,6.1),gridspec_kw={'height_ratios':[2.2,1]})
    fig.subplots_adjust(left=.046,right=.994,top=.9,bottom=.19,hspace=.28,wspace=.35)
    for i,m in enumerate(ablation):
        ax,bx=axes[:,i]
        rows=[row(n,m,f) for n,f in cases]
        y=np.zeros(8)
        for phase,col in zip(phases,palette):
            z=np.array([r[phase] for r in rows])
            ax.bar(xs,z,width=.74,bottom=y,color=col)
            y+=z
        ax.set_ylim(0,max(y)*1.21)
        ax.yaxis.set_major_locator(MaxNLocator(4))
        ax.yaxis.set_major_formatter(FuncFormatter(fmt))
        ax.set_title(names[m],color=colors[m],fontsize=16)
        if i==0:ax.set_ylabel('修复时间（毫秒）')
        for j,r in enumerate(rows):
            val=r['total_ms']
            ax.annotate(f'{val:.0f}',(xs[j],y[j]),xytext=(0,4),textcoords='offset points',
                        ha='center',fontsize=9.8,rotation=90 if val>=1000 else 0)
        share=single(m,'control_pct')
        bx.plot(xs,share,color=colors[m],marker='o',ms=5)
        bx.fill_between(xs,0,share,color=colors[m],alpha=.09)
        for j in [0,4,7]:
            bx.annotate(f'{share[j]:.1f}%',(xs[j],share[j]),ha='center',xytext=(0,6),
                        textcoords='offset points',fontsize=10,color=colors[m])
        bx.set_ylim(0,124)
        bx.set_yticks([0,50,100])
        if i==0:bx.set_ylabel('调度占比（%）')
        ax.set_xticks([])
        for a in [ax,bx]:
            a.set_xlim(-.68,7.68)
            a.tick_params(labelsize=10)
        place(bx,xs,ticks)
    legend(fig,[Patch(fc=c,label=l) for c,l in zip(palette,labels)],.046,13)
    save(fig,'01_time.png')

def growth():
    ns=[16,20,24,28,32]
    alpha=[get(n,D)['alpha'] for n in ns]
    labels=[f'{a:,.0f}\n({n},{n-4})' for a,n in zip(alpha,ns)]
    fig,axes=plt.subplots(1,2,figsize=(13.3,5))
    fig.subplots_adjust(wspace=.19,bottom=.27,top=.88)
    rows=[]
    for ax,metric,title in zip(axes,['color_ms','control_ms'],['着色耗时（毫秒）','控制面合计（毫秒）']):
        ax.set_xscale('log',base=2);logy(ax)
        ax.set_title(title);place(ax,alpha,labels)
        for m in [H,F,A,S,D,W]:
            if metric=='color_ms' and m==W:continue
            vals=lambda k:[get(n,m)[k] for n in ns]
            y=vals(metric)
            line(ax,alpha,y,m,'--' if m in [F,A] else '-',(vals(metric+'_lo'),vals(metric+'_hi')))
            def beta(end):
                return float(np.polyfit(np.log(alpha[:end]),np.log(y[:end]),1)[0])
            rows.append(dict(method=m,metric=metric,ratio_28_16=y[3]/y[0],slope_16_to_28=beta(4),
                             ratio_32_16=y[4]/y[0],slope_16_to_32=beta(5)))
        ax.margins(x=.09,y=.09)
        ax.tick_params(labelsize=10.5)
        ax.axvspan(32768,86000,alpha=.14,color='#BCD1E1',zorder=-2)
    legend(fig,[handle(m,'--' if m in [F,A] else '-') for m in [H,F,A,S,D,W]],.061)
    save(fig,'02_growth.png')
    with (OUT/'growth.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader();writer.writerows(rows)

def fig3():
    fig,(a,b)=plt.subplots(1,2,figsize=(13.6,4.6))
    fig.subplots_adjust(wspace=.16,bottom=.23,top=.88,left=.05,right=.995)
    width=.195
    for i,m in enumerate(main):
        x=xs+(i-1.5)*width
        a.bar(x,single(m,'execution_mibs'),width*.93,color=colors[m])
        a.plot(x,single(m,'execution_mibs',1),'o',ms=5.4,mec=INK,mew=1.1,mfc='white')
        b.bar(x,single(m,'tx_mib'),width*.93,color=colors[m])
    b.plot(xs,single(H,'min_download_mib'),'--',color=INK)
    a.set_title('执行吞吐（MiB/s）');b.set_title('全网发送量（MiB）')
    for ax in [a,b]:
        place(ax,xs,ticks)
        ax.set_xlim(-.6,7.6)
        ax.margins(y=.13)
    legend(fig,barhandles(main)+[Patch(fc=GREY,label='冷启动柱高'),
        Line2D([],[],marker='o',mfc='white',mec=INK,ls='',label='热启动'),
        Line2D([],[],color=INK,ls='--',label='MSR 最小下载量')],.058)
    save(fig,'03_payload.png')

def fig4():
    fig,axes=plt.subplots(1,2,figsize=(13.3,4.6))
    fig.subplots_adjust(wspace=.19,bottom=.22,top=.88)
    for ax,title,k,scale in zip(axes,['每次实际下发的指令（KiB）','协调器峰值内存（MiB）'],
                               ['instr_bytes','ctrl_peak_mib'],[1024,1]):
        logy(ax);ax.set_title(title)
        for m in ablation:line(ax,xs,single(m,k)/scale,m,'--' if m in [A,S] else '-')
        place(ax,xs,ticks)
        ax.margins(x=.065,y=.11)
        if scale==1:
            ticks_y=[4,8,16,32,64,128,256,512]
            ax.set_yticks(ticks_y,[str(x) for x in ticks_y])
    legend(fig,[handle(m,'--' if m in [A,S] else '-') for m in ablation],.053)
    save(fig,'04_resources.png')

def fig5():
    fig,axes=plt.subplots(1,2,figsize=(13.4,5.1),sharey=True)
    fig.subplots_adjust(wspace=.11,bottom=.2,top=.88)
    for ax,n in zip(axes,[16,24]):
        ax.set_title(f'({n},{n-4})   每块 8 MiB')
        ax.set_xscale('log');logy(ax);place(ax,num,[fmt(x) for x in num])
        for m in main:
            for o,col,ls in [(1,'total_ms','-'),(0,'control_ms','--')]:
                vals=lambda k:[get(n,m,-1,count=c,o=o)[k]/1000 for c in num]
                line(ax,num,vals(col),m,ls,(vals(col+'_lo'),vals(col+'_hi')))
        ax.margins(x=.08,y=.09)
    axes[0].set_ylabel('耗时（秒，对数坐标）')
    legend(fig,[handle(m) for m in main]+[Line2D([],[],color=INK,label='重叠总时间'),
           Line2D([],[],ls='--',color=INK,label='串行调度')],.04)
    save(fig,'05_node.png')

def fig6():
    fig,axes=plt.subplots(2,2,figsize=(12.8,6.4),sharex=True,sharey='row')
    fig.subplots_adjust(wspace=.1,hspace=.15,bottom=.19,top=.9)
    for i,n in enumerate([16,24]):
        axes[0,i].set_title(f'({n},{n-4})   冷启动')
        for j,k in enumerate(['total_ms','control_pct']):
            ax=axes[j,i]
            ax.set_xscale('log',base=2);logy(ax)
            place(ax,sizes,[str(t) for t in sizes])
            for m in main:
                vals=lambda field:[get(n,m,b=b)[field] for b in sizes]
                line(ax,sizes,vals(k),m,'-',(vals(k+'_lo'),vals(k+'_hi')))
            ax.margins(x=.07,y=.12)
        axes[1,i].set_xlabel('块大小（MiB）')
    axes[0,0].set_ylabel('修复时间（毫秒）')
    axes[1,0].set_ylabel('调度占比（%）')
    legend(fig,[handle(m) for m in main],.024)
    save(fig,'06_size.png')

if __name__=='__main__':
    assert zh,'Install a supported Chinese font'
    FIG.mkdir(parents=True,exist_ok=True)
    fig1();growth();fig3();fig4();fig6()
    if '--partial' not in sys.argv:fig5()
