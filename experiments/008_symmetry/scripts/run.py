"""Run one isolated, measured trial per child process, and validate after timing."""
from pathlib import Path
import contextlib,os,sys,json,socket,subprocess,signal,time,hashlib,mmap,fcntl
import itertools,concurrent.futures,resource,threading,argparse

EXP=Path(__file__).resolve().parents[1]
ROOT=EXP.parents[1]
BIN=EXP/'build'
OUT=EXP/'results/runs'
ANA=EXP/'results/analysis'
M=1<<20
NAMES=['hyper_orig','hyper_fast','sym_single','sym_double','sym_double_full','wisecode']
MAIN=[0,2,3,5]
SINGLE=[(10,0),(14,0),(14,8),(16,0),(20,0),(24,0),(28,0),(32,0)]
def info(*args):
    print(time.strftime('%H:%M:%S'),*args,flush=True)

@contextlib.contextmanager
def redis(cpus):
    path=ROOT/'.deps/redis'
    env=dict(os.environ,LD_LIBRARY_PATH=':'.join(str(path/i/'x86_64-linux-gnu') for i in ['usr/lib','lib']))
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        port=s.getsockname()[1]
    cmd=['taskset','-c',cpus,str(path/'usr/bin/redis-server'),'--port',str(port),'--bind','127.0.0.1',
         '--protected-mode','yes','--save','','--appendonly','no','--daemonize','no','--loglevel','warning']
    with open(BIN/f'redis-{port}.log','w') as log:
        p=subprocess.Popen(cmd,env=env,cwd=BIN,stdout=log,stderr=log)
        try:
            for _ in range(500):
                assert p.poll() is None
                try:
                    with socket.create_connection(('127.0.0.1',port),.2) as s:
                        s.sendall(b'PING\r\n')
                        assert s.recv(100).startswith(b'+PONG')
                        break
                except OSError:time.sleep(.01)
            else:raise TimeoutError('Redis start')
            yield port
        finally:
            p.terminate()
            p.wait(10)

@contextlib.contextmanager
def mem(name):
    fd=os.memfd_create(name,os.MFD_ALLOW_SEALING|os.MFD_CLOEXEC)
    try:yield fd
    finally:os.close(fd)

def group(n,k,mb,forced):
    return f'n{n}-k{k}-b{mb}-f{forced}'

class Dataset:
    def __init__(self,n,mb,num,forced,fd,truth):
        self.n,self.mb,self.num,self.f=n,mb,num,forced
        self.k=n-(2 if n<=10 else 4)
        self.B=mb*M
        self.fd=fd
        self.truth=truth
        self.key=group(n,self.k,mb,forced)
        self.hashes={}
    def prepare(self):
        available=int(next(r for r in Path('/proc/meminfo').read_text().splitlines() if r.startswith('MemAvailable:')).split()[1])*1024
        assert available>self.B*self.num*(2*self.n-self.k+2)+12*1024*M
        cmd=[BIN/'prepare',self.n,self.k,self.B,self.num,self.f,self.fd,self.truth,24]
        info('prepare',self.key,self.num)
        subprocess.run(list(map(str,cmd)),pass_fds=(self.fd,self.truth),check=True,timeout=3600)
        for fd in [self.fd,self.truth]:
            fcntl.fcntl(fd,fcntl.F_ADD_SEALS,fcntl.F_SEAL_WRITE|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SEAL)
        plan=subprocess.check_output([BIN/'bench',str(self.n),str(self.num),str(self.f),'placements'],text=True)
        self.lost=[int(row.split(',')[2]) for row in plan.splitlines()]
        placement=ANA/f'placement_{self.n}_{self.f}.csv'
        if self.f==-1:
            placement.write_text('n,stripe,lost,'+','.join('col'+str(i) for i in range(self.n))+'\n'+plan)
        for s,i in enumerate(self.lost):
            for col in ([i,i+self.n-self.k] if i>=self.k else [i]):
                base=(s*(2*self.n-self.k)+col)*self.B
                assert os.pread(self.fd,1024,base)==bytes(1024)
        def digest(pair):
            s,kind=pair
            with mmap.mmap(self.truth,self.B,flags=mmap.MAP_PRIVATE,prot=mmap.PROT_READ,offset=(2*s+kind)*self.B) as orig:
                return hashlib.sha256(orig).digest()
        keys=list(itertools.product(range(self.num),range(2)))
        with concurrent.futures.ThreadPoolExecutor(10) as ex:
            self.hashes=dict(zip(keys,ex.map(digest,keys)))
        assert len({self.hashes[s,0] for s in range(self.num)})==self.num
        info('prepared',self.key)
    def validate(self,out,count,kind):
        B=self.B
        with mmap.mmap(out,count*B,flags=mmap.MAP_PRIVATE,prot=mmap.PROT_READ) as data,mmap.mmap(self.truth,2*count*B,flags=mmap.MAP_PRIVATE,prot=mmap.PROT_READ) as truth:
            # memcmp is provided by the byte-string equality path. Split large
            # blocks into bounded pieces so this never duplicates the dataset.
            def check(s):
                d=hashlib.sha256(memoryview(data)[s*B:(s+1)*B]).digest()
                if d!=self.hashes[s,kind]:raise ValueError(f'SHA mismatch at stripe {s}, column {self.lost[s]}')
                pos=(2*s+kind)*B
                for off in range(0,B,M):
                    i=s*B+off;j=pos+off
                    if data[i:i+M]!=truth[j:j+M]:raise ValueError('memcmp failed')
                return d
            with concurrent.futures.ThreadPoolExecutor(min(4,count)) as ex:
                return hashlib.sha256(b''.join(ex.map(check,range(count)))).hexdigest()
    def run(self,tag,mode,num,rep,warm,overlap,worker,limit=None):
        cpus,port=worker
        key=f'{self.key}-s{num}-{NAMES[mode]}-w{int(warm)}-o{int(overlap)}-r{rep}'
        folder=OUT/tag/key
        folder.mkdir(exist_ok=True,parents=True)
        done=folder/'trial.json'
        if done.is_file() and json.loads(done.read_text())['status']=='ok':return
        if not done.is_file() and any(folder.iterdir()):
            # A stopped driver may have timestamps but no access to the original
            # memfd anymore. Keep this attempt and re-run from the same seed.
            done.write_text(json.dumps(dict(tag=tag,status='interrupted',
                error='driver interrupted before verification',method=NAMES[mode],n=self.n,
                count=num,rep=rep,warm=int(warm),overlap=int(overlap))))
        if done.exists():
            dest=folder.parent/(key+'-attempt-'+str(time.time_ns()))
            folder.rename(dest);folder.mkdir()
        record=dict(tag=tag,n=self.n,k=self.k,mib=self.mb,forced=self.f,method=NAMES[mode],count=num,
                    rep=rep,warm=int(warm),overlap=int(overlap),cpus=cpus,started=time.time())
        with mem('restored') as out,open(folder/'log.txt','w') as log:
            os.ftruncate(out,self.B*num)
            cmd=['taskset','-c',cpus,BIN/'bench',self.n,self.k,self.B,num,self.f,port,self.fd,out,mode,int(warm),int(overlap)]
            p=subprocess.Popen(list(map(str,cmd)),pass_fds=(self.fd,out),cwd=folder,stdout=log,stderr=log,start_new_session=True)
            try:
                p.wait(timeout=limit or (3600 if num==1 else 7200))
                if p.returncode:raise RuntimeError(f'exit {p.returncode} '+(folder/'log.txt').read_text()[-500:])
                ctl=json.loads((folder/'control.json').read_text())
                wrk=json.loads((folder/'worker.json').read_text())
                assert len(ctl['phases'])==len(wrk['phases'])==max(num//2,1)
                q=self.n-self.k
                for b,(c,w) in enumerate(zip(ctl['phases'],wrk['phases'])):
                    assert c[5]==w[3] and c[4]<=w[0]<w[1] and sum(w[8])==sum(w[9])
                    expected=0
                    for f in self.lost[2*b:2*b+2 if num>1 else 1]:
                        sib=sum(i!=f and i%(q*3)==f%(q*3) for i in range(self.n))
                        expected+=(self.n-1+(q-1)*sib*(mode==5))*self.B//q
                    assert w[4]==expected,(expected,w[4])
                    if mode!=5:assert sum(w[9][self.n:])==w[5]
                    else:assert sum(w[8])==expected
                record.update(digest=self.validate(out,num,int(mode==5)),status='ok',ms=ctl['end']-ctl['start'])
                info(tag,key,round(record['ms'],2),'ms')
            except BaseException as exc:
                if p.poll() is None:os.killpg(p.pid,signal.SIGKILL);p.wait()
                record.update(status='timeout' if isinstance(exc,subprocess.TimeoutExpired) else 'error',error=str(exc))
                info('FAIL',key,exc)
                raise
            finally:
                record['finished']=time.time()
                (folder/'tmp.json').write_text(json.dumps(record))
                (folder/'tmp.json').replace(done)

@contextlib.contextmanager
def dataset(n,mb,count,f):
    with mem('healthy') as fd,mem('truth') as truth:
        x=Dataset(n,mb,count,f,fd,truth)
        x.prepare()
        yield x

def validate(widths):
    cpus='0-17,72-89'
    with redis(cpus) as port:
        for n in widths:
            with dataset(n,8,n,-2) as x:
                for m in [5,3,2,0]:
                    if n>=28 and m==0:continue
                    x.run('verify',m,n,0,False,True,(cpus,port),300)
                for m in [5,3,4,0]:
                    if n>=28 and m==0:continue
                    x.run('verify',m,1,0,False,False,(cpus,port),150)

def single(which):
    cpus='0-17,72-89'
    with redis(cpus) as port:
        for tag,n,mb,f in ([('E1',n,8,f) for n,f in SINGLE]+[('E2',n,b,0) for b in (16,64,128,256) for n in (16,24)]):
            if which not in ('single','all',tag):continue
            with dataset(n,mb,1,f) as x:
                for rep in range(1,4):
                    modes=MAIN+[4] if tag=='E1' else MAIN
                    if rep==2:modes=modes[::-1]
                    if rep==3:modes=modes[2:]+modes[:2]
                    for w in ([0,1] if rep%2 else [1,0]) if tag=='E1' else [0]:
                        extra=[1] if tag=='E1' and not w and n>=16 else []
                        for mode in modes+extra:
                            x.run(tag,mode,1,rep,w,False,(cpus,port))

def multi(widths):
    # Disjoint physical cores + their SMT siblings. Rotate trial assignment so
    # each method sees both sockets. Simultaneous runs use separate queues.
    with contextlib.ExitStack() as stack,concurrent.futures.ThreadPoolExecutor(4) as pool:
        lanes=[]
        for start in (0,36,18,54):
            mask=f'{start}-{start+17},{start+72}-{start+89}'
            lanes.append((mask,stack.enter_context(redis(mask))))
        for n in widths:
            tag='E3' if n in (16,24) else 'E4'
            counts=[10,50,100,500,1000] if tag=='E3' else [100]
            with dataset(n,8,max(counts),-1) as x:
                for step,num in enumerate(counts):
                    for rep in [1,2,3]:
                        for o in ([0,1] if rep%2 else [1,0]) if tag=='E3' else [1]:
                            shift=(step+rep+2*o)%4
                            tasks=[pool.submit(x.run,tag,m,num,rep,False,o,lanes[(i+shift)%4])
                                   for i,m in enumerate(MAIN)]
                            for t in tasks:t.result()

if __name__=='__main__':
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    # If the driver is asked to stop, unwind Redis and the active trial first.
    def stop(signum,frame):
        raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,stop)
    OUT.mkdir(parents=True,exist_ok=True)
    ANA.mkdir(parents=True,exist_ok=True)
    if sys.argv[1]=='verify':validate(list(map(int,sys.argv[2:])) or [6,10,14,16,24,20,28,32])
    if sys.argv[1] in ('E1','E2','single','all'):single(sys.argv[1])
    if sys.argv[1] in ('multi','all'):multi(list(map(int,sys.argv[2:])) or [16,24,14,20])
