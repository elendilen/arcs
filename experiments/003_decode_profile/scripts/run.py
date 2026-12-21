#!/usr/bin/env python3
"""Bounded offline decode diagnosis; never launch Redis or mutate codec sources."""
from pathlib import Path
import hashlib,json,subprocess,sys,time
ROOT=Path(__file__).resolve().parents[3]
EXP=Path(__file__).resolve().parents[1]
RAW=EXP/'results/raw'
BINARY=EXP/'diagnose'
LIBS=['build/ec/libarcs_codec.a','build/lib/ec/libec_jerasure.a','build/libarcs_common.a','/usr/lib/x86_64-linux-gnu/librados.so.2']
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def save(path,value):
 temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(value,indent=2)+'\n');temp.replace(path)
def main():
 RAW.mkdir(parents=True,exist_ok=True)
 state_file=EXP/'results/diagnosis_runs.json'
 if state_file.exists():raise RuntimeError('diagnosis records already exist; do not overwrite or silently rerun')
 command=['c++','-O3','-DNDEBUG','-std=c++20','-D_FILE_OFFSET_BITS=64','-I.','-Iec/include','-Ilib/json/include','-I.deps/clay_limit_ceph/usr/include',str(EXP/'scripts/diagnose.cc'),*LIBS,'-lcrypto','-ldl','-pthread','-Wl,--export-dynamic','-Wl,--wrap=jerasure_matrix_decode','-o',str(BINARY)]
 with (EXP/'results/build.log').open('xb') as f:subprocess.run(command,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,check=True)
 library_hashes={p:sha(ROOT/p if not p.startswith('/') else p) for p in LIBS}
 state={'schema_version':1,'purpose':'offline diagnosis of existing decode implementation; not an end-to-end repair benchmark','status':'running','build_command':command,'source_sha256':sha(EXP/'scripts/diagnose.cc'),'runner_sha256':sha(__file__),'binary_sha256':sha(BINARY),'library_sha256':library_hashes,'runs':[]}
 save(state_file,state)
 trials=[('k36_lost00_plain','k36_lost00_r1','actual',False),('k36_lost00_observed','k36_lost00_r1','actual',True),('k36_lost39_observed','k36_lost39_r1','actual',True),('k32_lost00_observed','k32_lost00_r1','actual',True),('k36_lost00_split','k36_lost00_r1','split',True)]
 for name,source,mode,observe in trials:
  output=RAW/(name+'.json');assert not output.exists()
  args=[str(BINARY),str(ROOT/'experiments/001_baseline/results/block32_mib/runs'/source),str(output),mode,'1' if observe else '0']
  row={'id':name,'command':args,'status':'running'};state['runs'].append(row);save(state_file,state)
  print('Running',name,flush=True);start=time.monotonic()
  with (RAW/(name+'.log')).open('xb') as f:p=subprocess.run(args,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,timeout=600)
  row['returncode']=p.returncode;row['launcher_wall_s']=time.monotonic()-start
  row['status']='passed' if p.returncode==0 else 'failed'
  if p.returncode==0:
   result=json.loads(output.read_text());assert result['verification']['bytes_equal'] and result['verification']['original_read_after_measurement']
   row['measured_wall_s']=result['measurement']['wall_s'];row['sample_count']=result['sample_count'];row['output_sha256']=sha(output)
  save(state_file,state);print(name,row['status'],row.get('measured_wall_s'),flush=True)
  if p.returncode!=0:raise RuntimeError(f'diagnostic failed: {name}; inspect preserved log')
 assert library_hashes=={p:sha(ROOT/p if not p.startswith('/') else p) for p in LIBS},'linked library changed during diagnosis'
 state['status']='passed';save(state_file,state)
 print(json.dumps({'status':'passed','diagnostic_decodes':len(trials),'record':str(state_file)}),flush=True)
if __name__=='__main__':main()
