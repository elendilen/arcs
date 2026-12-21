"""One legally packed decode or a complete single-block repair; keep all raw evidence."""
from pathlib import Path
import contextlib,hashlib,json,os,subprocess,sys,time
E=Path(__file__).resolve().parents[1]
ROOT=E.parents[1]
B=E/'build'
def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

@contextlib.contextmanager
def pressure(cpus,load):
    children=[]
    try:
        if load=='busy':
            # Attach two same-priority competitors to cores 7 and 8 of this lane.
            for core in [cpus[0]+6,cpus[0]+7]:
                job='import ctypes,os,sys;ctypes.CDLL(None).prctl(1,9,0,0,0);assert os.getppid()==int(sys.argv[1])\nwhile True: pass'
                children.append(subprocess.Popen(['taskset','-c',str(core),sys.executable,'-c',job,str(os.getpid())]))
            time.sleep(.15)
            assert all(c.poll() is None for c in children)
        yield
        assert all(c.poll() is None for c in children)
    finally:
        for child in children:
            if child.poll() is None:child.terminate()
            child.wait(timeout=10)
def execute(work:Path,spec:dict,cpus:list[int],trace:Path|None)->dict:
    k,lost,pol=spec['k'],spec['lost'],spec['policy']
    serial=pol=='serial'
    network=spec['stage']=='network'
    env={'A4_CORES':','.join(map(str,cpus)),'A4_POLICY':pol,'A4_DIR':str(work),'A4_ENGINE':str(B/'decode')}
    if spec['stage']=='check':env['A4_CHECK']='1'
    if trace:env['A4_TRACE']=str(trace)
    if spec.get('quiet'):env['A4_QUIET']='1'
    stats={}
    with pressure(cpus,spec['load']):
        if network:
            from network import run_network
            target=ROOT/'build/data_worker' if serial else B/'worker'
            report=run_network(work,lost,target,env)
            stats={key:v for key,v in report.items() if not isinstance(v,(dict,list))}
        else:
            source=ROOT/'experiments/001_baseline/results/block32_mib/runs'/f'k{k:02}_lost{lost:02}_r1'
            work.mkdir(parents=True)
            with (work/'decode.log').open('xb') as out:
                subprocess.run(['taskset','-c',str(cpus[0]),str(B/('original' if serial else 'decode')),str(source)],
                               cwd=work,env={**os.environ,**env},stdout=out,stderr=subprocess.STDOUT,check=True,timeout=1800)
    if not(network and serial):
        d=json.loads((work/'decode.json').read_text())
        if network:
            d['engine_s']=d.pop('decode_s')
            assert 0<d['engine_s']<=stats['decode_s']
        else: assert d['bytes_equal'] and d['source_missing']
        assert d['helper_count']==k+3 and d['helper_bytes']==(k+3)*8388608
        assert d['k']==k and d['lost']==lost
        stats.update({key:v for key,v in d.items() if key!='workers'})
        if not serial:
            assert d['planes']==4**(k//4) and d['replay']==bool(trace)
            assert [w['core'] for w in d['workers']]==cpus
            assert sum(w['planes'] for w in d['workers'])==d['planes']
            if spec['stage']=='check':assert d['checked_unique_outputs']==d['planes']*4
            if not spec.get('quiet'):
                stats['schedule_sha256']=sha(work/'schedule.bin')
                if trace:assert stats['schedule_sha256']==sha(trace)
            if pol.startswith('b'):assert d['batches']==d['planes']//int(pol[1:])
            if pol=='static':assert d['batches']==len(cpus)
    if serial:stats['actual_policy']='serial'
    return stats
