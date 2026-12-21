"""Freeze the exact experimental inputs, sources and binaries without copying the raw stripes."""
import json, subprocess,sys,hashlib,platform,shutil,os
from pathlib import Path
E=Path(__file__).resolve().parents[1]
ROOT=E.parents[1]
out=E/'source'
def sha(p):
    return hashlib.file_digest(p.open('rb'),'sha256').hexdigest() if sys.version_info>=(3,11) else hashlib.sha256(p.read_bytes()).hexdigest()
def snapshot(p,dest):
    path=out/dest
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        assert sha(path)==sha(p),f'snapshot changed: {p}'
    else:shutil.copy2(p,path)
    return sha(p)
def capture():
    build=json.loads((out/'build.json').read_text())
    pinned={str(Path(p)):sha(Path(p)) for p in build['sha256']}
    assert pinned==build['sha256'],'binary/source dependency changed'
    baseline=E.parent/'001_baseline'
    current=ROOT/'source_manifest.json'
    baseline_manifest=baseline/'source/block32_mib/source_manifest.json'
    assert sha(current)==sha(baseline_manifest),'baseline source manifest differs'
    for program in ['coordinator','data_worker']:
        assert sha(ROOT/'build'/program)==sha(baseline/'source/block32_mib/binaries'/program)
    artifacts={}
    for path in [E/'build'/name for name in ('decode','original','worker','clay.cc','worker.cc')]:
        artifacts[path.name]=snapshot(path,Path('bin')/path.name)
    for name in ('dispatch.cc','dispatch.hh','decode.cc','bridge.hh','execute.py','network.py','run.py','generate.py','calibrate.py'):
        artifacts[name]=snapshot(E/'scripts'/name,Path('scripts')/name)
    for path in [ROOT/'build/ec/libarcs_codec.a',ROOT/'build/lib/ec/libec_jerasure.a',ROOT/'build/libarcs_common.a']:
        artifacts[path.name]=snapshot(path,Path('lib')/path.name)
    for p in [ROOT/'script/run_local.py',ROOT/'.deps/redis/usr/bin/redis-server',current]:
        artifacts[str(p.relative_to(ROOT))]=sha(p)
    sources={}
    for k,lost in [(24,0),(28,0),(32,0),(36,0),(36,39)]:
        trial=baseline/'results/block32_mib/runs'/f'k{k}_lost{lost:02}_r1'
        sources[trial.name]={p.name:sha(p) for p in [trial/'config.json',trial/'manifest.json',trial/'requests.json']}
    info={'artifacts':artifacts,'source_runs':sources,'original_runtime_snapshot':'../../001_baseline/source/block32_mib',
          'cpu_model':subprocess.check_output(['lscpu','-J'],text=True),'logical_topology':subprocess.check_output(['lscpu','-p=CPU,CORE,SOCKET,NODE'],text=True),
          'host':platform.node(),'kernel':platform.release(),'python':sys.version,'compiler':subprocess.check_output(['c++','--version'],text=True),
          'cpu_affinity':sorted(os.sched_getaffinity(0)),'physical_hosts':1,'offline_start_cpu':[8,44],'network_repair_start_cpu':8,'services':'36-71',
          'release_libs':subprocess.check_output(['ldd',E/'build/decode'],text=True)}
    dest=out/'environment.json'
    if dest.exists():
        orig=json.loads(dest.read_text())
        assert info['artifacts']==orig['artifacts'] and info['source_runs']==orig['source_runs']
    else:dest.write_text(json.dumps(info,indent=2)+'\n')
    print('Verified',len(pinned),'build dependencies,',len(artifacts),'runtime artifacts,',len(sources),'baseline configurations.')
if __name__=='__main__':capture()
