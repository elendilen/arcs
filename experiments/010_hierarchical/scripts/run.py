"""Calibrate and run a fresh 010 five-way comparison, one case at a time."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
sys.path.insert(0, str(ROOT))
from script.run_hyper_team import BIN, matrix, shape, save

WIDTHS = (20,24,28,32)
FILES = ['script/build_hyper_team.py','script/build_hyper_agents.py','script/hyper_prepare.cc',
         'script/hyper_team.cc','script/run_hyper_team.py','script/run_hyper_agents.py',
         'metrics/hyper_team.py','metrics/hyper_repair.py','protocol/hyper_pacing.hh',
         'scheduler/hyper/team.hh','scheduler/hyper/team_worker.hh','test/hyper_team_test.cc',
         'test/hyper_pacing_test.cc','experiments/007_parallel_repair/source/source_manifest.json',
         'experiments/008_symmetry/source/source_manifest.json','experiments/008_symmetry/scripts/run.py',
         'experiments/010_hierarchical/PLAN.md','experiments/010_hierarchical/scripts/run.py']


def manifest(out, widths):
    files = [ROOT/p for p in FILES] + [BIN/name for name in
             ('hyper_team','hyper_prepare','hyper_pacing_test','hyper_team_test','base.hh','plan.hh',
              'template.hh','data.hh','encode.hh')]
    save(out/'manifest.json', dict(widths=widths,packet_kib=16,gbps=10,tile=1024,lost=0,
        modes='FXSRA',repeats=3,timeout_s=600,kernel=platform.release(),
        cpu=next(line.split(':')[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines()
                 if line.startswith('model name')), affinity=sorted(os.sched_getaffinity(0)),
        compiler=subprocess.check_output(['g++','-dumpfullversion'],text=True).strip(),
        sha256={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}))


def calibrate(out):
    with (out/'calibration.csv').open('x') as f:
        f.write('rep,gbps,mode,bytes,ms,measured_gbps\n')
        for rep in range(3):
            rows=subprocess.check_output([BIN/'hyper_pacing_test'],text=True,timeout=60).splitlines()
            for row in rows:
                f.write(f'{rep},{row}\n')
            rates=[float(row.split(',')[-1]) for row in rows[4:]]
            print('calibration',rep,rates,flush=True)
            if len(rows)!=8 or not all(9.5<=r<=10.1 for r in rates):
                raise RuntimeError('unexpected rate, review calibration before starting')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--k',choices=WIDTHS,nargs='+',default=WIDTHS,type=int)
    args=parser.parse_args()
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    manifest(out,args.k)
    calibrate(out)
    ok=True
    for k in args.k:
        start=time.monotonic()
        try:
            ok &= matrix(shape(k),out/f'k{k}')
        except Exception as exc:
            print(k,repr(exc),file=sys.stderr,flush=True)
            ok=False
        print('finished',k,round(time.monotonic()-start,2),flush=True)
    if not ok:
        raise SystemExit('partial experiment, inspect retained attempts')


if __name__=='__main__':
    main()
