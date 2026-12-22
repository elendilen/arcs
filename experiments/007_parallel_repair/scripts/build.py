"""Stage only the experiment's private HyperParaRC copy and build the test driver."""
import concurrent.futures as futures
import hashlib
import json
from pathlib import Path
import subprocess
import sys

EXP = Path(__file__).resolve().parents[1]
ARCS = EXP.parents[1]
SRC = EXP / 'source/HyperParaRC/src'
BASE = EXP.parent / '005_hyperpararc/source/HyperParaRC/src'
BIN = EXP / 'build'
WISE = EXP.parent / '006_wisecode'
REV = 'ab52bcbfba2448f7cefa9f184ebc83e8ee1c6d1c'
FILES = ['ec/Clay', 'ec/ECBase', 'ec/ECDAG', 'ec/ECNode', 'ec/Computation',
         'sol/BalanceSolution', 'sol/SolutionBase', 'sol/RepairBatch', 'common/Stripe',
         'common/Globaldata', 'common/TradeoffPoints', 'util/DistUtil']


def sha(data):
    return hashlib.sha256(data).hexdigest()


def once(s, old, new):
    if s.count(old) != 1:
        raise ValueError(old)
    return s.replace(old, new)


def adapt(name, s):
    if name == 'ec/Clay.hh':
        return once(s, 'CLAYMDS_N_MAX (32)', 'CLAYMDS_N_MAX (36)')
    if name == 'ec/Clay.cc':
        s = once(s, '        a *= a;', '        if (x) a *= a;')
        # No shortening when n is divisible by four. These two maps are identities.
        a, b = s.index('// prepare shortenidx'), s.index('// get pair-wise information')
        s = s[:a] + 'if (_nu || _q != 4 || _n > 36) throw logic_error("unsupported");\n    ' + s[b:]
        for method in ['get_real_from_short', 'get_short_from_real']:
            a = s.index('{', s.index('int Clay::' + method + '('))
            b = s.index('\n}', a)
            s = s[:a] + '{\n    return idx;' + s[b:]
        assert s.count('coef.push_back(_coef_vector[i]);') == 3
        return s.replace('coef.push_back(_coef_vector[i]);', 'coef.push_back(_coef_vector[i]);\n        free(_coef_vector);')
    if name == 'ec/ECDAG.hh':
        s = once(s, '#define REQUESTOR 32767', '''inline int REQUESTOR = 32767;
inline void (*record_join)(int,const vector<int>&,const vector<int>&) = nullptr;''')
        return once(s, 'ECNode*> getECNodeMap()', 'ECNode*>& getECNodeMap()')
    if name == 'ec/ECDAG.cc':
        s = once(s, 'ECNode*> ECDAG::getECNodeMap()', 'ECNode*>& ECDAG::getECNodeMap()')
        s = once(s, 'void ECDAG::Join(int pidx, vector<int> cidx, vector<int> coefs) {',
                 '''void ECDAG::Join(int pidx, vector<int> cidx, vector<int> coefs) {
  if (record_join) return record_join(pidx,cidx,coefs);''')
        # Faster membership tests for the reference-only topology walk.
        s = s.replace('find(_ecLeaves.begin(), _ecLeaves.end(), idx) == _ecLeaves.end()',
                      '!_ecNodeMap.at(idx)->getChildNodes().empty()')
        return s.replace('find(_ecLeaves.begin(), _ecLeaves.end(), sidx) != _ecLeaves.end()',
                         '_ecNodeMap.at(sidx)->getChildNodes().empty()')
    if name == 'common/Stripe.hh':
        s = once(s, 'ECDAG* _ecdag;', 'ECDAG* _ecdag = nullptr;')
        return once(s, 'class Stripe {', '''class Stripe {
    public:
        vector<unsigned char> assignment;
        struct Snapshot {
            vector<unsigned char> assignment;
            unordered_map<int,int> original, in, out;
            int load, bw;
        };
        Snapshot save(){ return {assignment,_coloring,_in,_out,_load,_bdwt}; }
        void restore(const Snapshot& v){
            assignment=v.assignment; _coloring=v.original;
            _in=v.in; _out=v.out; _load=v.load; _bdwt=v.bw;
        }
        void set_counts(const vector<vector<int>>& counts) {
            _in.clear(); _out.clear(); _load=0; _bdwt=0;
            for (int i=0;i<(int)counts.size();i++) {
                if(counts[i][0]) _out[i]=counts[i][0];
                if(counts[i][1]) _in[i]=counts[i][1];
                _load=max(_load,max(counts[i][0],counts[i][1]));
                _bdwt+=counts[i][1];
            }
        }''')
    if name == 'common/Stripe.cc':
        return once(s, '_ecdag->dumpTOPO();', '')
    if name == 'sol/BalanceSolution.hh':
        return once(s, '    private:', '    public:') + '''
inline void (*compact_color)(BalanceSolution*,Stripe*,string,vector<vector<int>>&) = nullptr;
'''
    if name == 'sol/BalanceSolution.cc':
        # Keep upstream batch formation, tuning, replacement, comparison and rollback rules.
        a = s.index('assert(loadTable.size()', s.index('void BalanceSolution::genBalanceColoringForSingleFailure'))
        s = s[:a] + 'if(compact_color) return compact_color(this,stripe,scenario,loadTable);\n    ' + s[a:]
        a = s.index('void BalanceSolution::genRepairBatchesForSingleFailure_new')
        body = s[a:]
        body = once(body, 'ECDAG* curecdag = curstripe->genRepairECDAG(_ec, fail_node_id);',
                    'if (!compact_color) curstripe->genRepairECDAG(_ec, fail_node_id);')
        body = once(body, 'vector<unordered_map<int,int>> history_coloring;', 'vector<Stripe::Snapshot> history_coloring;')
        body = once(body, 'history_coloring.push_back(stripe->getColoring());', 'history_coloring.push_back(stripe->save());')
        body = once(body, 'stripe->setColoring(history_coloring[i]);\n                    stripe->evaluateColoring();',
                    'stripe->restore(history_coloring[i]);')
        return s[:a] + body.replace('curstripe->dumpTrans();', '').replace('stripe->dumpTrans();', '').replace('curbatch->dump();', '')
    return s


def stage():
    if not (BASE/'ec/Clay.cc').exists():
        raise SystemExit(f'Place hyperpararc {REV} under {BASE.parent} first')
    items = {}
    for src in sorted(BASE.rglob('*')):
        if not src.is_file() or (src.name != 'tinyxml2.cpp' and src.suffix != '.hh' and src.suffix != '.h' and
                                src.relative_to(BASE).as_posix()[:-3] not in FILES):
            continue
        name = src.relative_to(BASE).as_posix()
        raw = src.read_bytes()
        out = adapt(name, raw.decode('latin1')).encode('latin1')
        dst = SRC/name
        dst.parent.mkdir(exist_ok=True, parents=True)
        if not dst.exists() or dst.read_bytes() != out:
            dst.write_bytes(out)
        items[name] = dict(original=sha(raw), experiment=sha(out))
    manifest = dict(repository='https://github.com/ukulililixl/hyperpararc', commit=REV,
                    source=str(BASE.relative_to(ARCS)), changes='scripts/build.py:adapt',
                    files=items, wise_coefficients=sha((WISE/'scripts/coefficients.hh').read_bytes()))
    path = EXP/'source/source_manifest.json'
    if path.exists() and json.loads(path.read_text()) != manifest and '--review-stage' not in sys.argv:
        raise ValueError('Unexpected source drift. Review the original and staged hashes.')
    path.write_text(json.dumps(manifest, indent=2)+'\n')


def build(target):
    BIN.mkdir(exist_ok=True)
    srcs = [SRC/(p+'.cc') for p in FILES] + [SRC/'util/tinyxml2.cpp']
    srcs += [EXP/'scripts'/p for p in (['prepare.cc'] if target == 'prepare' else ['bench.cc'])]
    def compile_cc(src):
        obj = BIN/(src.stem+'.o')
        flags = ['g++','-O3','-std=c++17','-ffunction-sections','-fdata-sections','-include','climits',
                 '-I'+str(SRC),'-I'+str(ARCS/'lib/json/include'),'-I'+str(WISE/'scripts'),'-MMD',
                 '-c', str(src), '-o', str(obj)]
        dep = obj.with_suffix('.d')
        if dep.exists() and obj.exists():
            files = dep.read_text().replace('\\\n',' ').split(':',1)[1].split()+[__file__]
            if all(Path(f).stat().st_mtime < obj.stat().st_mtime for f in files):
                return obj
        subprocess.run(flags, check=True)
        return obj
    with futures.ThreadPoolExecutor(10) as pool:
        objs = list(pool.map(compile_cc,srcs))
    subprocess.run(['g++','-Wl,--gc-sections',*objs,'-lJerasure','-lgf_complete','-lisal','-lhiredis','-lpthread',
                    '-o',BIN/target], check=True)


if __name__ == '__main__':
    stage()
    for target in [s for s in sys.argv[1:] if not s.startswith('--')] or ['prepare','bench']:
        build(target)
