#!/usr/bin/env python3
"""Resolve sampled instruction PCs; report self samples, never inclusive stacks."""
from pathlib import Path
from collections import Counter
import bisect,csv,json,subprocess
EXP=Path(__file__).resolve().parents[1]
RAW=EXP/'results/raw'
cache={}
def symbols(module):
 if module in cache:return cache[module]
 if not Path(module).exists():cache[module]=([],[]);return cache[module]
 rows=[]
 for options in [['-S','-n','--defined-only'],['-D','-S','-n','--defined-only']]:
  p=subprocess.run(['nm',*options,module],capture_output=True,text=True)
  for line in p.stdout.splitlines():
   fields=line.split(None,3)
   if len(fields)!=4 or fields[2] not in ('T','t','W','w','i','I'):continue
   try:start,size=int(fields[0],16),int(fields[1],16)
   except ValueError:continue
   if size:rows.append((start,size,fields[3]))
  if rows:break
 rows.sort();cache[module]=([r[0] for r in rows],rows);return cache[module]
def resolve(row):
 module=row['module'];offset=row['module_offset'];starts,entries=symbols(module)
 i=bisect.bisect_right(starts,offset)-1
 while i>=0 and offset-entries[i][0]<4096*1024:
  start,size,name=entries[i]
  if start<=offset<start+size:return name,'nm symbol range'
  # Weak/alias overlaps are bounded by symbol sizes rather than nearest symbol guesses.
  if i<len(entries)-8:break
  i-=1
 return row['symbol'] or '[unresolved instruction]', 'dladdr' if row['symbol'] else 'unresolved'
def main():
 reports=[];csvrows=[]
 for file in sorted(RAW.glob('*.json')):
  raw=json.loads(file.read_text());rows=[];counts=Counter();modules=Counter()
  for r in raw['samples']:
   name,kind=resolve(r);rows.append({**r,'resolved_symbol_mangled':name,'symbol_resolution':kind});counts[(r['module'],name)]+=r['samples'];modules[r['module']]+=r['samples']
  names=[name for _,name in counts]
  pretty=subprocess.run(['c++filt'],input='\n'.join(names)+'\n',text=True,capture_output=True,check=True).stdout.splitlines() if names else []
  demangle=dict(zip(names,pretty))
  top=[{'module':module,'symbol':demangle.get(name,name),'samples':n,'self_sample_pct':100*n/raw['sample_count']} for (module,name),n in counts.most_common()]
  summary={'trial':file.stem,'measured_wall_s':raw['measurement']['wall_s'],'measured_thread_cpu_s':raw['measurement']['thread_cpu_s'],'sample_count':raw['sample_count'],'sampler_error':raw['sampler_error'],'dropped_samples':raw['dropped_samples'],'symbols':top,'pc_rows':rows,'jerasure_counts':raw['jerasure_counts'],'phases':raw['measurement']['phases'],'verification':raw['verification']}
  reports.append(summary)
  for r in top:csvrows.append({'trial':file.stem,**r})
 out=EXP/'results/function_samples.json';out.write_text(json.dumps({'method':'interrupted instruction PC, thread CPU clock, 250Hz; self/flat samples only; unresolved symbols remain unresolved','reports':reports},indent=2)+'\n')
 if csvrows:
  with (EXP/'results/function_samples.csv').open('w',newline='') as f:
   w=csv.DictWriter(f,fieldnames=list(csvrows[0]));w.writeheader();w.writerows(csvrows)
 for r in reports:
  print(r['trial'],r['measured_wall_s'],r['sample_count'])
  for row in r['symbols'][:12]:print(f" {row['self_sample_pct']:6.2f}% {row['symbol']}")
if __name__=='__main__':main()
