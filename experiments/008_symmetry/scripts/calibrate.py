"""Compare original and optimized graph access without changing upstream affinity."""
import concurrent.futures,csv,hashlib,json,subprocess
from pathlib import Path
import build

OUT=build.EXP/'results/analysis'
BASE=build.BIN/'calibration'

def compile_ab(kind):
    dst=BASE/kind
    dst.mkdir(parents=True,exist_ok=True)
    src=dst/'src'
    metadata=json.loads((build.EXP/'source/source_manifest.json').read_text())
    for name,item in metadata['files'].items():
        restored=kind=='before' and name in ('ec/ECDAG.cc','ec/ECDAG.hh')
        original=(build.BASE if restored else build.SRC)/name
        raw=original.read_bytes()
        assert build.sha(raw)==item['original' if restored else 'experiment']
        if restored and name=='ec/ECDAG.hh':
            raw=raw.replace(b'#define REQUESTOR 32767',b'inline int REQUESTOR = 32767;')
        p=src/name
        p.parent.mkdir(parents=True,exist_ok=True)
        if not p.exists() or raw!=p.read_bytes():p.write_bytes(raw)
    units=[src/(f+'.cc') for f in build.prev.FILES]+[src/'util/tinyxml2.cpp',build.EXP/'scripts/calibrate.cc']
    def compile_one(path):
        obj=dst/(path.stem+'.o')
        if not obj.exists() or obj.stat().st_mtime<max(path.stat().st_mtime,Path(__file__).stat().st_mtime,
                   *(x.stat().st_mtime for x in src.rglob('*.hh'))):
            subprocess.run(['g++','-std=c++17','-O3','-march=native','-ffunction-sections','-fdata-sections','-include',
                 'climits','-I'+str(src),'-I'+str(build.WISE),'-I'+str(build.ROOT/'lib/json/include'),
                 '-c',path,'-o',obj],check=True)
        return obj
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        objs=list(pool.map(compile_one,units))
    subprocess.run(['g++','-Wl,--gc-sections',*objs,'-lJerasure','-lgf_complete','-lisal','-lhiredis',
                    '-lpthread','-lcrypto','-o',dst/'probe'],check=True)

if __name__=='__main__':
    for kind in ('before','after'):compile_ab(kind)
    with (OUT/'access_ab.csv').open('w',newline='') as handle:
        out=csv.writer(handle,lineterminator='\n')
        out.writerow('kind rep n k lost vertices graph_ms color_ms both_ms assignment_sha256'.split())
        for n,k,f in ((10,8,0),(14,10,0),(14,10,8),(16,12,0),(20,16,0)):
            reference=None
            for r in (1,2,3):
                for kind in (('before','after') if r!=2 else ('after','before')):
                    p=BASE/kind/f'{n}-{f}-{r}.txt'
                    line=subprocess.run([BASE/kind/'probe',str(n),str(k),str(f),p],stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE,text=True,check=True).stderr.strip()
                    digest=hashlib.sha256(p.read_bytes()).hexdigest()
                    if reference is None:reference=digest
                    assert reference==digest
                    print(kind,r,line,flush=True)
                    out.writerow([kind,r,*line.split(','),digest]);handle.flush()
