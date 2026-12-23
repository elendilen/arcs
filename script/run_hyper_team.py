#!/usr/bin/env python3
"""Run an isolated, repeated single-block trial with striped 64-bit storage."""
from pathlib import Path
import argparse
import fcntl
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from script.run_hyper_agents import BIN, MIB, runtime, run_child, save
from metrics.hyper_repair import require, compare_output
from metrics.hyper_team import validate


def shape(k, lost=0, packet_kib=16, block_mib=None, tile=1024, gbps=10):
    require(k in (8,12,16,20,24,28,32) and 0<=lost<k+4, 'unsupported shape')
    require(packet_kib in (1,2,4,8,16,32,64) and 1<=tile<=65536 and gbps in (0,10),
            'invalid packet, tile or rate')
    unit = packet_kib*1024
    stripe = unit*4**((k+4)//4)
    size = block_mib*MIB if block_mib is not None else max(256*MIB,stripe)
    require(stripe<=size<=4*1024*MIB and size%stripe==0,
            f'need multiples of {stripe/MIB:g} MiB, up to 4096 MiB in this runner')
    return dict(k=k, lost=lost, unit=unit, bytes=size, copies=size//stripe, tile=tile, gbps=gbps)


def prepare(case, folder, healthy, truth, timeout):
    k, lost, unit, copies, size = (case[key] for key in ('k','lost','unit','copies','bytes'))
    n = k+4
    span = size//4
    stripe = size//copies
    limit = 4*size*n//4 + (16 << 30)
    budget = max(limit, (n+4)*span + 2*n*min(stripe,256*MIB)*4 + (8 << 30))
    available = next(int(s.split()[1])*1024 for s in Path('/proc/meminfo').read_text().splitlines()
                     if s.startswith('MemAvailable:'))
    require(available>budget, f'need {budget//MIB} MiB free for scratch, inputs and working buffers')
    run_child([BIN/'hyper_prepare', k, lost, unit, copies, healthy, truth, 4, 0],
              folder, (healthy, truth), timeout, budget)
    for fd in (healthy,truth):
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS,
                    fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL)
    require(os.fstat(healthy).st_size==n*span and os.fstat(truth).st_size==size, 'input length')
    for off in range(0,span,MIB):
        length = min(span-off,MIB)
        require(os.pread(healthy,length,lost*span+off)==bytes(length), 'failed contents exposed')
    return limit


def matrix(case, folder, modes='FXSRA', repeats=3, timeout=600):
    folder.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    save(folder/'request.json', dict(**case, modes=modes, repeats=repeats, timeout_s=timeout))
    status = dict(status='incomplete',attempts=0,verified=0)
    save(folder/'status.json', status)
    expected = None
    ledger = None
    try:
        with runtime.mem('helper_positions') as healthy, runtime.mem('truth') as truth:
            limit = prepare(case, folder, healthy, truth, timeout)
            status['prepare_s'] = time.monotonic()-start
            print('prepared',case['k'],round(status['prepare_s'],2),flush=True)
            for rep in range(repeats):
                pivot = (rep*((len(modes)+1)//2))%len(modes)
                for mode in modes[pivot:]+modes[:pivot]:
                    status['attempts'] += 1
                    path = folder/f'{mode}-{rep:02d}'
                    path.mkdir()
                    trial = dict(status='incomplete', mode=mode, rep=rep)
                    save(path/'trial.json',trial)
                    try:
                        with runtime.mem('output') as out:
                            runtime.BIN=path
                            cpus = ','.join(map(str,sorted(os.sched_getaffinity(0))))
                            with runtime.redis(cpus) as port:
                                # Only healthy positions and an empty output are inherited.
                                cmd = [BIN/'hyper_team',case['k'],case['lost'],case['unit'],case['copies'],
                                       case['tile'],port,healthy,out,case['gbps'],mode]
                                run_child(cmd,path,(healthy,out),timeout,limit)
                            trace = json.loads((path/'trace.json').read_text())
                            rest = validate(case,trace,mode)
                            t0 = time.monotonic()
                            digest = compare_output(truth,out,case['bytes'])
                            require(expected in (None,digest), 'truth changed')
                            expected = digest
                            if mode in 'XSR':
                                traffic = [(v['p'],v['tx'],v['rx']) for v in trace['nodes']]
                                require(ledger is None or ledger==traffic, 'static role mismatch')
                                ledger = traffic
                            trial.update(status='verified', sha256=digest, coordination_ms=rest,
                                         elapsed_ms=trace['elapsed_ms'], check_s=time.monotonic()-t0)
                            status['verified']+=1
                    except Exception as exc:
                        trial.update(status='timeout' if isinstance(exc,subprocess.TimeoutExpired)
                                     else 'failed', error=repr(exc))
                    save(path/'trial.json',trial)
                    save(folder/'status.json',status)
                    print(case['k'],path.name,trial['status'],
                          round(trial.get('elapsed_ms',0),2),trial.get('error',''),flush=True)
        status['status'] = 'complete' if status['verified']==repeats*len(modes) else 'partial'
    except BaseException as exc:
        status.update(status='error',error=repr(exc))
        raise
    finally:
        status['duration_s']=time.monotonic()-start
        save(folder/'status.json',status)
    return status['status']=='complete'


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--k',type=int,required=True)
    cli.add_argument('--lost',type=int,default=0)
    cli.add_argument('--packet-kib',type=int,default=16)
    cli.add_argument('--block-mib',type=int)
    cli.add_argument('--tile',type=int,default=1024)
    cli.add_argument('--gbps',type=int,choices=(0,10),default=10)
    cli.add_argument('--repeats',type=int,default=1)
    cli.add_argument('--modes',default='FXSRA')
    cli.add_argument('--work-dir',type=Path,required=True)
    cli.add_argument('--timeout',type=int,default=600)
    args=cli.parse_args()
    if (not args.modes or set(args.modes)-set('FXSRAG') or args.repeats<1 or args.timeout<1):
        cli.error('check modes, repeats and timeout')
    cfg=shape(args.k,args.lost,args.packet_kib,args.block_mib,args.tile,args.gbps)
    sys.exit(0 if matrix(cfg,args.work_dir.resolve(),args.modes,args.repeats,args.timeout) else 1)
