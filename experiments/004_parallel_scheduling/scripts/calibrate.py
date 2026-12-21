"""Pair full and quiet observation for the finest-grained 8-process policy."""
from pathlib import Path
import fcntl,json,statistics,time
from execute import execute,E
from run import Runner,save
def main():
    root=E/'results'
    with (root/'.runner.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not (root/'selection.json').exists():raise RuntimeError('screen must finish before calibration')
        directory=root/'calibration'
        directory.mkdir(exist_ok=True)
        r=Runner(directory,execute)
        pairs=[]
        for repeat in range(1,5):
            jobs=[dict(stage='calibration',k=36,lost=0,p=8,load='idle',policy='b1',replay=False,round=repeat,
                       quiet=quiet,key=f'calibration_r{repeat}_quiet{int(quiet)}') for quiet in [False,True]]
            r.run_lane(0,jobs if repeat%2 else jobs[::-1])
            on,off=[r.passed[trial['key']] for trial in jobs]
            pairs.append(dict(round=repeat,observed=on['id'],quiet=off['id'],observed_s=on['decode_s'],quiet_s=off['decode_s'],
                              overhead_pct=100*(on['decode_s']/off['decode_s']-1)))
        summary={'condition':'k36 lost0 B32 MiB 8 processes b1 no added competition',
                 'comparison':'quiet removes per-claim clocks, schedule recording and schedule coverage verification. Byte and SHA check retained.',
                 'pairs':pairs,'median_overhead_pct':statistics.median(p['overhead_pct'] for p in pairs)}
        save(directory/'summary.json',summary)
        print(summary)
if __name__=='__main__':main()
