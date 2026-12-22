"""Regenerate tables and figures from the portable verified measurements."""
import csv
import importlib.util
from statistics import median

from prepare import EXP, B, COUNT, load

OUT=EXP/'results/analysis'
CODES=('wise','clay')
LABEL={'wise':'WiseCode 复现','clay':'Clay'}
COLOR={'wise':'#007976','clay':'#C25B28'}
INK='#183348'
SLATE='#486479'
GRID='#D9E3E9'


def dump_csv(name, rows):
    with (OUT/name).open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def aggregate(rows):
    if len(rows)!=36:
        raise ValueError('Incomplete series, need 36 trials')
    results={}
    comparisons=[]
    for k in [20,32]:
        stores=[load(OUT/f'storage_{c}{k}.json') for c in CODES]
        assert stores[0]['data_digest']==stores[1]['data_digest']
        for s in stores:
            assert (s['logical_bytes'],s['parity_bytes'],s['data_bytes'])==((k+4)*B*COUNT,4*B*COUNT,k*B*COUNT)
        for count,lost in [(1,0),(1,k-4),(8,0)]:
            match={}
            for code in CODES:
                group=[x for x in rows if (x['code'],x['k'],x['blocks'],x['lost'])==(code,k,count,lost)]
                assert len(group)==3 and sorted(x['rep'] for x in group)==[1,2,3]
                assert all(x['status']=='passed' and len(x['hashes'])==count for x in group)
                assert len({tuple(x['hashes']) for x in group})==1
                lo,mid,hi=sorted(group,key=lambda x:x['elapsed_ms'])
                rem=mid['elapsed_ms']-mid['fetch_ms']-mid['decode_ms']-mid['write_sync_ms']
                assert rem >= 0
                transfer=(k+3+ (3*((k+4)//12-1) if code=='wise' else 0))*2
                assert all(x['input_mib']==transfer*count for x in group)
                summary=dict(k=k,blocks=count,lost=lost,code=code,alpha=mid['alpha'],
                             median_run=mid['run'],median_ms=mid['elapsed_ms'],min_ms=lo['elapsed_ms'],
                             max_ms=hi['elapsed_ms'],mib_s=mid['throughput_mib_s'],
                             min_mib_s=hi['throughput_mib_s'],max_mib_s=lo['throughput_mib_s'],
                             input_mib=mid['input_mib'],reads_per_block=int(transfer*mid['alpha']/8),
                             fetch_ms=mid['fetch_ms'],decode_ms=mid['decode_ms'],
                             write_sync_ms=mid['write_sync_ms'],other_ms=rem,
                             decode_min_ms=min(x['decode_ms'] for x in group),
                             decode_max_ms=max(x['decode_ms'] for x in group),
                             decode_median_ms=median(x['decode_ms'] for x in group),
                             planning_median_ms=median(x['planning_ms'] for x in group),
                             decision_median_ms=median(x['decision_ms'] for x in group))
                results[k,count,lost,code]=summary
                match[code]=mid['hashes']
            assert match['wise']==match['clay']
            w,c=[results[k,count,lost,code] for code in CODES]
            comparisons.append(dict(k=k,blocks=count,lost=lost,
                clay_over_wise=c['median_ms']/w['median_ms'],
                clay_ms_to_save=c['median_ms']-w['median_ms'],
                clay_percent_to_save=100*(1-w['median_ms']/c['median_ms']),
                input_saved_percent=100*(1-c['input_mib']/w['input_mib']),
                min_clay_decode_ms=c['decode_min_ms'],max_wise_ms=w['max_ms'],
                min_decode_over_max_total=c['decode_min_ms']/w['max_ms']))
    return results,comparisons


def plotting():
    spec=importlib.util.spec_from_file_location('style', EXP.parent/'001_baseline/scripts/analyze.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    plt,chinese=module.configure_plotting()
    if not chinese:
        raise RuntimeError('missing Chinese font')
    plt.rcParams.update({'text.color':INK,'axes.labelcolor':SLATE,'xtick.color':SLATE,
                         'ytick.color':SLATE,'axes.edgecolor':GRID,'axes.spines.left':False})
    return plt


def performance(plt, results, out):
    from matplotlib.patches import Patch
    fig,axes=plt.subplots(1,3,figsize=(12,4.65))
    fig.subplots_adjust(left=.063,right=.987,top=.75,bottom=.16,wspace=.28)
    fig.text(.031,.917,'单块比较修复时间，整节点比较恢复吞吐量',fontsize=17.5)
    fig.legend(handles=[Patch(color=COLOR[c],label=LABEL[c]) for c in CODES],
               ncol=2,loc='upper right',bbox_to_anchor=(.987,.988),frameon=False,fontsize=11)
    fig.text(.032,.843,'每块 8 MiB   /   直接修复   /   本机 TCP 回环   /   柱高为三轮中位数，竖线为最小至最大值',color=SLATE,fontsize=11.5)
    for ix,ax in enumerate(axes):
        k=(20,32,0)[ix]
        if k:
            groups=[(k,1,0),(k,1,k-4)]
            names=['块 0',f'块 {k-4}']
            title=f'{k}+4   单块用时（秒）'
            fields=['median_ms','min_ms','max_ms']
            unit=1000
        else:
            groups=[(20,8,0),(32,8,0)]
            names=['20+4','32+4']
            title='整节点吞吐（MiB/s）'
            fields=['mib_s','min_mib_s','max_mib_s']
            unit=1
        ax.set_title(title,fontsize=12.7,loc='left',pad=10)
        ax.set_axisbelow(True)
        ax.grid(axis='y',color=GRID,linewidth=.75)
        top=max(results[(*g,c)][fields[2]]/unit for g in groups for c in CODES)
        ax.set_ylim(0,top*1.25)
        for i,g in enumerate(groups):
            for c,offset in zip(CODES,[-.19,.19]):
                data=results[(*g,c)]
                v,low,high=[data[f]/unit for f in fields]
                x=i+offset
                ax.bar(x,v,.34,color=COLOR[c])
                ax.errorbar(x,v,yerr=[[v-low],[high-v]],fmt='none',ecolor=INK,capsize=4,lw=1)
                ax.text(x,high+top*.042,f'{v:.2f}',ha='center',va='bottom',fontsize=11.3)
        ax.set_xticks([0,1],names,fontsize=11)
        ax.tick_params(length=0,pad=6)
        ax.set_xlim(-.56,1.56)
    fig.text(.03,.019,'前两图越低越好，纵轴刻度不同。右图越高越好，每次恢复同一节点的 8 个块，共 64 MiB。',fontsize=10.2,color=SLATE)
    fig.savefig(out/'repair.png',dpi=180,bbox_inches='tight',pad_inches=.14)
    plt.close(fig)


def stages(plt, results, out):
    from matplotlib.patches import Patch
    fig=plt.figure(figsize=(12,5.15))
    fig.text(.032,.923,'解码占用了多少修复时间？',fontsize=17.5)
    fig.text(.032,.853,'选取总时间居中的一轮，单块取位置 0。条形为目标节点各阶段占比，右侧列出实际秒数。',fontsize=11.3,color=SLATE)
    pal=['#357394','#D97B3F','#69B4A4','#D5DFE5']
    names=['收齐输入','解码','写入与同步','其余']
    fig.legend(handles=[Patch(color=c,label=s) for c,s in zip(pal,names)],ncol=4,
               loc='center left',bbox_to_anchor=(.025,.773),frameon=False,fontsize=11.5)
    ax=fig.add_axes([.235,.08,.528,.62])
    ax.set_axis_off()
    ax.set_xlim(0,100)
    ax.set_ylim(9.7,-.85)
    for x,title in [(108,'解码时间'),(126,'总时间')]:
        ax.text(x,-.78,title,fontsize=11,color=SLATE,ha='center')
    for i,(k,n) in enumerate([(20,1),(32,1),(20,8),(32,8)]):
        y=2.58*i
        ax.text(-40,y+.5,f'{k}+4  '+('单块' if n==1 else '整节点'),ha='left',va='center',fontsize=11.3)
        for ix,c in enumerate(CODES):
            data=results[k,n,0,c]
            ypos=y+ix
            ax.text(-1.5,ypos,'WiseCode' if c=='wise' else 'Clay',va='center',ha='right',color=SLATE,fontsize=11.1)
            offset=0
            for j,field in enumerate(['fetch_ms','decode_ms','write_sync_ms','other_ms']):
                pct=100*data[field]/data['median_ms']
                ax.barh(ypos,pct,.78,left=offset,color=pal[j])
                if pct>10:
                    ax.text(offset+pct/2,ypos,f'{pct:.1f}%',ha='center',va='center',color='white' if j==0 else '#15263A',fontsize=10.7)
                offset+=pct
            for xp,key in [(108,'decode_ms'),(126,'median_ms')]:
                ax.text(xp,ypos,f"{data[key]/1000:.3f}",ha='center',va='center',fontsize=11.1)
        if i<3: ax.plot([-40,133],[y+1.79]*2,color=GRID,lw=.7,clip_on=False)
    fig.savefig(out/'stages.png',dpi=180,bbox_inches='tight',pad_inches=.14)
    plt.close(fig)


def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    rows=load(OUT/'trials.json')
    results,comparisons=aggregate(rows)
    dump_csv('groups.csv',list(results.values()))
    dump_csv('comparisons.csv',comparisons)
    out=OUT/'figures'
    out.mkdir(exist_ok=True)
    plt=plotting()
    performance(plt,results,out)
    stages(plt,results,out)

if __name__=='__main__':
    main()
