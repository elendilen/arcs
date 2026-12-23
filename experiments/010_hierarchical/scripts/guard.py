"""Fresh paired RG repetitions with independent calibration and a separate build."""
import argparse
from pathlib import Path
import json
import time
import sys

import run
from script import run_hyper_team as driver


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--bin',type=Path,default=run.ROOT/'build/hyper_guard')
    parser.add_argument('--k',choices=run.WIDTHS,nargs='+',default=run.WIDTHS,type=int)
    args=parser.parse_args()
    run.BIN=driver.BIN=args.bin.resolve()
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    run.FILES.extend(['scheduler/hyper/load_guard.hh','experiments/010_hierarchical/GUARD.md',
                      'experiments/010_hierarchical/scripts/guard.py'])
    run.manifest(out,args.k)
    path=out/'manifest.json'
    snapshot=json.loads(path.read_text())
    snapshot.update(modes='RG')
    run.save(path,snapshot)
    run.calibrate(out)
    ok=True
    for k in args.k:
        start=time.monotonic()
        try:
            ok &= driver.matrix(driver.shape(k),out/f'k{k}',modes='RG')
        except Exception as exc:
            print(k,repr(exc),file=sys.stderr,flush=True)
            ok=False
        print('finished',k,round(time.monotonic()-start,2),flush=True)
    if not ok:
        raise SystemExit('incomplete paired run')


if __name__=='__main__':
    main()
