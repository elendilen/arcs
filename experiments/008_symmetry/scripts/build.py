"""Build the isolated 008 binary. Never patch 005, 007, or a system library."""
from pathlib import Path
import sys
import os
import importlib.util
import hashlib
import json
import subprocess
import concurrent.futures

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
PREV = EXP.parent/'007_parallel_repair/scripts'
BASE = Path(os.getenv('ARCS_HYPER_SRC', EXP.parent/'005_hyperpararc/source/HyperParaRC/src'))
SRC = EXP/'source/HyperParaRC/src'
BIN = EXP/'build'
WISE = EXP.parent/'006_wisecode/scripts'
spec = importlib.util.spec_from_file_location('source007', PREV/'build.py')
prev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prev)
once = prev.once
sha = prev.sha


def adapt(name, s):
    if name == 'ec/Clay.hh':
        # n <= 32. Do not enlarge or change the matrix.
        return s
    if name == 'ec/Clay.cc':
        s = once(s, '        a *= a;', '        if (x) a *= a;')
        # Only unshortened codes may bypass the two identity maps.
        s = once(s, '// prepare shortenidx to realidx', 'if (_nu) { // native shortening')
        s = once(s, '// get pair-wise information', '} // end shortening')
        for method in ['get_real_from_short', 'get_short_from_real']:
            a = s.index('{', s.index('int Clay::' + method + '('))+1
            s = s[:a]+'\n    if (!_nu) return idx;'+s[a:]
        assert s.count('coef.push_back(_coef_vector[i]);') == 3
        s = s.replace('coef.push_back(_coef_vector[i]);', 'coef.push_back(_coef_vector[i]);\n        free(_coef_vector);')
        return s
    if name == 'ec/ECDAG.cc':
        s = prev.adapt(name,s)
        # Keep insertion order for headers. Lazy filtering avoids a linear search
        # and erase at every Join. No changes to vertex or parent insertion.
        a = s.index('vector<int>::iterator findpos')
        b = s.index('    // 0.1 add curNode',a)
        s = s[:a]+'''if(curNode->getNumChilds()) curNode->setType("intermediate");
    }
'''+s[b:]
        s = once(s, '  return _ecHeaders;', '''  vector<int> roots;
  for (int id:_ecHeaders) if(_ecNodeMap.at(id)->getParentNodes().empty()) roots.push_back(id);
  return roots;''')
        s = once(s, 'find(_ecHeaders.begin(), _ecHeaders.end(), sidx) != _ecHeaders.end()',
                 '_ecNodeMap.at(sidx)->getParentNodes().empty()')
        return s
    if name == 'ec/ECDAG.hh':
        return prev.adapt(name,s)
    if name == 'common/Stripe.hh':
        s = once(s, 'ECDAG* _ecdag;', 'ECDAG* _ecdag = nullptr;')
        return once(s, 'class Stripe {', '''class Stripe {
    public:
        void attach(ECDAG* dag) { _ecdag=dag; }''')
    if name == 'common/Stripe.cc':
        return once(s,'_ecdag->dumpTOPO();','')
    return s


def stage():
    SRC.mkdir(parents=True,exist_ok=True)
    BIN.mkdir(parents=True,exist_ok=True)
    frozen=json.loads((PREV.parent/'source/source_manifest.json').read_text())
    files={}
    for name,record in frozen['files'].items():
        src=BASE/name
        orig=src.read_bytes()
        assert sha(orig)==record['original'],name
        out=adapt(name,orig.decode('latin1')).encode('latin1')
        path=SRC/name
        path.parent.mkdir(parents=True,exist_ok=True)
        if not path.exists() or path.read_bytes()!=out:
            path.write_bytes(out)
        files[name]={'original':sha(orig),'experiment':sha(out)}
    reuse=[PREV/f for f in ['graph.hh','wise.hh','build.py','tcp.hh']]+[WISE/'coefficients.hh',WISE/'coefficients.py']
    manifest=dict(repository=frozen['repository'],commit=frozen['commit'],source=frozen['source'],
                  files=files,adaptations='scripts/build.py:adapt',derived_from={
                      str(p.relative_to(ROOT)):sha(p.read_bytes()) for p in reuse})
    (EXP/'source/source_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')


def compile_one(path):
    obj=BIN/(path.stem+'.o')
    dep=obj.with_suffix('.d')
    if dep.exists() and obj.exists():
        files=dep.read_text().replace('\\\n',' ').split(':',1)[1].split()+[__file__]
        if all(Path(f).stat().st_mtime<obj.stat().st_mtime for f in files):
            return obj
    subprocess.run(['g++','-std=c++17','-O3','-march=native','-ffunction-sections','-fdata-sections',
                    '-include','climits','-I'+str(SRC),'-I'+str(WISE),'-I'+str(ROOT/'lib/json/include'),
                    '-MMD','-c',path,'-o',obj],check=True)
    return obj


if __name__=='__main__':
    stage()
    targets=sys.argv[1:] or ['check','bench','prepare','reference']
    paths=[SRC/(f+'.cc') for f in prev.FILES]+[SRC/'util/tinyxml2.cpp']
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        objs=list(pool.map(compile_one,paths))
        for target in targets:
            if target=='libs':
                continue
            o=compile_one(EXP/'scripts'/(target+'.cc'))
            subprocess.run(['g++','-Wl,--gc-sections',o,*objs,'-lJerasure','-lgf_complete','-lisal',
                            '-lhiredis','-lpthread','-lcrypto','-o',BIN/target],check=True)
