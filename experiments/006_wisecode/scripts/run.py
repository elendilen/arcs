"""Run one matched 36-trial series, resuming only independently checked trials."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from prepare import B, COUNT, EXP, ROOT, build, load, write

RESULTS = EXP/'results'
OUT = RESULTS/'analysis'


def summarize(work, code, k, count, lost, rep):
    verification = load(work/'verification.json')
    assert verification['status'] == 'passed' and verification['all_owned_processes_stopped']
    assert len(verification['checks']) == count
    for chk in verification['checks']:
        assert chk['bytes_equal'] and chk['source_missing'] and chk['actual_sha256'] == chk['expected_sha256']
    result = load(work/'result.json')
    assert result['summary']['success'] == count and result['policy'] == 'fifo'
    events = [json.loads(line) for line in (work/f'metrics/n{lost:03}.jsonl').read_text().splitlines()]
    expected = {i: B if code == 'wise' and i%12 == lost%12 else B//4 for i in range(k+4) if i != lost}
    requests = result['requests']
    assert len(requests) == count
    for req in requests:
        assert req['lost_index'] == lost and req['target_node'] == f'n{lost:03}'
        assert req['alpha'] == (64 if code == 'wise' else 4**((k+4)//4))
        assert req['helper_bytes'] == sum(expected.values()) and req['helper_count'] == k+3
        actual = [(e['block_index'],e['logical_bytes']) for e in events
                  if e.get('phase') == 'helper_unpack' and e['request_id'] == req['request_id']]
        assert sorted(actual) == sorted(expected.items())
    times = [req['timings_ms']['end_to_end'] for req in requests]
    last = max(times)
    def phase(name):
        return sum(req['worker_timings'][name] for req in requests)
    return dict(code=code, k=k, blocks=count, lost=lost, rep=rep, run=work.name,
                alpha=requests[0]['alpha'], status='passed', elapsed_ms=last,
                throughput_mib_s=1000*count*B/2**20/last, input_mib=count*sum(expected.values())/2**20,
                decode_ms=phase('decode'), fetch_ms=phase('fetch'),
                # Per-request attribution only. audit.py uses the coordinator event stream
                # to measure each FIFO call once, including empty selections.
                decision_ms=sum(req['timings_ms']['decision'] for req in requests),
                planning_ms=sum(req['timings_ms']['planning'] for req in requests),
                write_sync_ms=phase('write')+phase('sync'), hashes=[req['actual_sha256'] for req in requests])


def run(code, k, count, lost, rep):
    name = f'r{rep}-{code}{k}-b{count}-lost{lost}'
    directory = RESULTS/'runs'
    directory.mkdir(parents=True,exist_ok=True)
    trial = directory/name
    retry = 0
    while trial.exists():
        if (trial/'verified.json').exists():
            return summarize(trial,code,k,count,lost,rep)
        retry += 1
        trial = directory/f'{name}-retry{retry}'
    launcher = ROOT/'script/run_local.py' if code=='clay' else build(code)/'run_local.py'
    print('Starting',trial.name,flush=True)
    with TemporaryDirectory(dir=EXP/'build') as tmp:
        # Both launchers run the original coordinator and worker binaries.
        # Only the offline generate invocation is replaced by verified staging.
        for exe in ['coordinator','data_worker']:
            (Path(tmp)/exe).symlink_to(build(code)/exe)
        (Path(tmp)/'clay_tool').symlink_to(EXP/'scripts/stage.py')
        cmd = [sys.executable, launcher, '--k',str(k),'--block-mib','8','--stripes',str(count),
               '--lost-indices',str(lost),'--max-inflight',str(min(2,count)),
               '--memory-mib','8192','--worker-memory-mib','8192','--timeout','600',
               '--build-dir',tmp,'--work-dir',trial]
        subprocess.run(cmd, check=True, env=dict(os.environ, ARCS_DATASET=code),cwd=ROOT)
    data = summarize(trial,code,k,count,lost,rep)
    write(trial/'verified.json',data)
    print(trial.name,round(data['elapsed_ms'],1),'ms',flush=True)
    return data


def main():
    if not __debug__:
        raise RuntimeError('assertions required')
    parser = argparse.ArgumentParser()
    parser.add_argument('--smoke',action='store_true',help='check first paired condition and exit')
    args = parser.parse_args()
    rows = []
    for k in (20,32):
        a,b = [load(OUT/f'storage_{code}{k}.json') for code in ('wise','clay')]
        assert a['data_digest']==b['data_digest']
    for rep in range(1,4):
        for k in ((20,32) if rep%2 else (32,20)):
            for idx,(count,lost) in enumerate([(1,0),(1,k-4),(COUNT,0)]):
                codes = ('wise','clay') if (idx+rep+(k==32))%2 else ('clay','wise')
                for code in codes:
                    row = run(code,k,count,lost,rep)
                    rows.append(row)
                    if not args.smoke:
                        write(RESULTS/'runs/checkpoints.json',rows)
                assert rows[-1]['hashes']==rows[-2]['hashes']
                if args.smoke:
                    return
    assert len(rows)==36

if __name__ == '__main__':
    main()
