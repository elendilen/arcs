#!/usr/bin/env python3
"""Plot measured wrapper phases and disjoint self-sample hotspot subsets."""
from pathlib import Path
import importlib.util,json,sys
ROOT=Path(__file__).resolve().parents[3];EXP=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('baseline_plot_config',ROOT/'experiments/001_baseline/scripts/analyze.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
plt,chinese=module.configure_plotting();assert chinese,'CJK font required for diagnostic figures'
res=EXP/'results';figdir=res/'figures';figdir.mkdir(exist_ok=True)
split=json.loads((res/'raw/k36_lost00_split.json').read_text());total=split['measurement']['wall_s'];phases=split['measurement']['phases']
labels={'parameter_query':'参数查询','fresh_codec_factory':'新建编码器','input_aligned_copy':'输入对齐复制','clay_decode_call':'Clay 库内修复','output_copy':'输出复制','codec_input_output_cleanup':'对象清理'}
fig,ax=plt.subplots(figsize=(9,4.6));vals=[r['wall_s'] for r in phases];positions=list(range(len(vals)))
ax.barh(positions,vals,color=['#A0A5AB','#A0A5AB','#2979B8','#8D65B1','#56B4E9','#E69F00'])
ax.set_yticks(positions,[labels[p['phase']] for p in phases]);ax.invert_yaxis();ax.set_xlim(0,max(vals)*1.25)
for y,v in zip(positions,vals):
 percent=f'{100*v/total:.2f}%' if 100*v/total>=.01 else '<0.01%'
 ax.text(v+.16,y,f'{v:.4f}s ({percent})',va='center',fontsize=9)
ax.set_xlabel('墙钟时间（秒）');ax.set_title('36+4 数据块 0：整体解码的外层分解（32 MiB）');ax.grid(axis='x',alpha=.17);ax.set_axisbelow(True)
fig.text(.5,.025,'独立离线诊断一次；库内调用未修改；不替代正式修复时间。',ha='center',fontsize=9);fig.tight_layout(rect=(0,.07,1,1))
for suffix in ['png','pdf']:fig.savefig(figdir/f'outer_breakdown.{suffix}',dpi=180)
plt.close(fig)
functions=json.loads((res/'function_samples.json').read_text())['reports'];source=json.loads((res/'clay_source_samples.json').read_text())['reports']
trials=['k36_lost00_observed','k36_lost39_observed'];categories=['plane_index_tree','other_clay_trees','malloc_free','ceph_buffer','inverse_function','gf_functions','unresolved']
cn=['平面索引树查找','Clay 内其他树容器','内存申请／释放函数自身','Ceph 缓冲区函数自身','矩阵求逆函数自身','有限域函数自身','未定位指令']
rows=[]
for trial in trials:
 f=next(r for r in functions if r['trial']==trial);s=next(r for r in source if r['trial']==trial);counts={c:0 for c in categories}
 for row in s['categories']:
  if row['category']=='plane_index_tree':counts['plane_index_tree']+=row['samples']
  elif row['category']=='other_tree_container':counts['other_clay_trees']+=row['samples']
 for row in f['symbols']:
  sym=row['symbol'];n=row['samples']
  if sym=='[unresolved instruction]':counts['unresolved']+=n
  elif sym.startswith(('malloc','free','__libc_malloc','__libc_free')):counts['malloc_free']+=n
  elif sym.startswith('ceph::buffer::'):counts['ceph_buffer']+=n
  elif sym.startswith('jerasure_invert_matrix'):counts['inverse_function']+=n
  elif sym.startswith(('gf_','galois_')):counts['gf_functions']+=n
 assert sum(counts.values())<=f['sample_count']
 percentages={k:100*v/f['sample_count'] for k,v in counts.items()}
 rows.append({'trial':trial,'total_samples':f['sample_count'],'counts':counts,'pct':percentages,'not_shown_samples':f['sample_count']-sum(counts.values())})
fig,ax=plt.subplots(figsize=(10,5.8));ys=list(range(len(categories)))
for r,offset,color,label in zip(rows,[-.18,.18],['#2979B8','#E69F00'],['数据块 0','校验块 39']):
 values=[r['pct'][c] for c in categories];positions=[y+offset for y in ys]
 ax.barh(positions,values,height=.32,color=color,label=label)
 for y,v in zip(positions,values):
  label=f'{v:.2f}%' if v<.1 else f'{v:.1f}%'
  ax.text(v+.15,y,label,va='center',fontsize=8.5)
ax.set_yticks(ys,cn);ax.invert_yaxis();ax.set_xlim(0,max(r['pct'][c] for r in rows for c in categories)*1.27);ax.set_xlabel('占全部 CPU 指令采样（%）');ax.set_title('36+4 解码热点：树查找、缓冲管理与运算均有成本');ax.grid(axis='x',alpha=.17);ax.set_axisbelow(True);ax.legend(frameon=False,loc='lower right')
fig.text(.5,.025,'250 Hz 自身指令采样，无调用栈；只展示指定热点，不构成全部时间分解。',ha='center',fontsize=9);fig.tight_layout(rect=(0,.07,1,1))
for suffix in ['png','pdf']:fig.savefig(figdir/f'cpu_hotspots.{suffix}',dpi=180)
plt.close(fig)
report={'method':'disjoint self-instruction sample subsets; map categories use inline frames from byte-identical Clay text; allocator/GF/buffer groups use resolved function names; no call-chain attribution','categories':dict(zip(categories,cn)),'reports':rows}
(res/'hotspot_categories.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
for r in rows:print(r['trial'],{k:round(v,2) for k,v in r['pct'].items()})
