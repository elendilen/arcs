"""Sample aggregate logical-CPU time with no process attribution or names.

This optional monitor does not participate in scheduling or a timed request.
Do not infer per-request CPU or identify outside tasks from these counters.
"""
from pathlib import Path
import os,json,time
root=Path(__file__).resolve().parents[1]/'results'
def sample():
    counters={}
    for line in Path('/proc/stat').read_text().splitlines():
        key,*values=line.split()
        if not key.startswith('cpu') or not key[3:].isdecimal():continue
        idx=int(key[3:])
        active=sum(int(values[i]) for i in (0,1,2,5,6,7))
        counters[idx]=(active,active+int(values[3])+int(values[4]))
    return counters
def main():
    os.sched_setaffinity(0,[32])
    t0=time.time()
    stop=t0+5400
    before=sample()
    with (root/'cpu_samples.jsonl').open('a') as f:
        while time.time()<stop and not (root/'observations_complete').exists():
            time.sleep(2)
            after=sample()
            t=time.time()
            busy=[round((after[i][0]-before[i][0])/max(1,after[i][1]-before[i][1]),2) for i in range(144)]
            print(json.dumps(dict(start=t0,end=t,busy=busy),separators=(',',':')),file=f,flush=True)
            t0=t
            before=after
if __name__=='__main__':main()
