#!/usr/bin/env python3
"""Resolve inlined Clay PCs against a debug object with identical text bytes.

No runtime object is replaced. This attributes self instruction samples only,
not inclusive call-chain time; unidentified instructions are left unidentified.
"""
from pathlib import Path
from collections import Counter
import csv,json,re,subprocess
EXP=Path(__file__).resolve().parents[1]
OBJ=EXP/'build/clay_debug.o'
proof=json.loads((EXP/'results/debug_line_mapping.json').read_text())
assert proof['line_mapping_usable']
symbols={}
for line in subprocess.check_output(['nm','-C','-S','--defined-only',str(OBJ)],text=True).splitlines():
 m=re.match(r'([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+T\s+(.*)',line)
 if m:symbols[m[3]]=(int(m[1],16),int(m[2],16))
reports=[]
for path in sorted((EXP/'results/raw').glob('*.json')):
 data=json.loads(path.read_text());selected=[]
 for row in data['samples']:
  symbol=row['symbol']
  if symbol not in symbols:continue
  start,size=symbols[symbol]
  assert 0<=row['symbol_offset']<size
  selected.append((start+row['symbol_offset'],row))
 if not selected:continue
 addresses=sorted({addr for addr,_ in selected})
 output=subprocess.check_output(['addr2line','-e',str(OBJ),'-a','-f','-C','-i'],input=''.join(hex(addr)+'\n' for addr in addresses),text=True)
 frames={};address=None;lines=[]
 def finish():
  if address is not None:
   assert len(lines)%2==0
   frames[address]=[{'function':lines[i],'location':lines[i+1]} for i in range(0,len(lines),2)]
 for line in output.splitlines():
  if re.fullmatch(r'0x[0-9a-fA-F]+',line):
   finish();address=int(line,16);lines=[]
  else:lines.append(line)
 finish()
 counts=Counter();locations=Counter();resolved=[]
 for address,row in selected:
  trace=frames[address];functions='\n'.join(f['function'] for f in trace)
  if 'std::pair<int const, int>' in functions or 'std::map<int, int,' in functions:
   category='plane_index_tree'
  elif any(s in functions for s in ['std::_Rb_tree','std::map<','std::set<']):category='other_tree_container'
  elif any(s in functions for s in ['std::vector<','std::__new_allocator','std::allocator_traits']):category='other_vector_allocator'
  else:category='other_clay_instructions'
  count=row['samples'];counts[category]+=count
  source=[f['location'] for f in trace if 'erasure_code_clay.cc:' in f['location']]
  outer_source=source[-1] if source else '[unknown source]'
  locations[(category,outer_source)]+=count
  resolved.append({**row,'object_address':address,'category':category,'inline_frames':trace})
 report={'trial':path.stem,'total_cpu_samples':data['sample_count'],'clay_object_samples_mapped':sum(counts.values()),
         'categories':[{'category':k,'samples':v,'pct_of_all_cpu_samples':100*v/data['sample_count']} for k,v in counts.most_common()],
         'outer_source_locations':[{'category':k[0],'location':k[1],'samples':v,'pct_of_all_cpu_samples':100*v/data['sample_count']} for k,v in locations.most_common()],
         'pc_rows':resolved}
 reports.append(report)
 print(path.stem,{k:round(v*100/data['sample_count'],2) for k,v in counts.items()})
(EXP/'results/clay_source_samples.json').write_text(json.dumps({'method':'self PCs mapped through identical .text and .text.unlikely debug object; inline frames identify the map<int,int> plane index without guessing libc symbols','reports':reports},indent=2)+'\n')
with (EXP/'results/clay_source_categories.csv').open('w',newline='') as f:
 fields=['trial','category','samples','pct_of_all_cpu_samples'];w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
 for r in reports:
  for row in r['categories']:w.writerow({'trial':r['trial'],**row})
