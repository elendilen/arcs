#!/usr/bin/env python3
"""Build only the hierarchical driver, its data preparer and structural tests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from script import build_hyper_agents as base


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-j', type=int, default=4)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--output', type=Path, default=base.OUT)
    args = parser.parse_args()
    base.OUT = args.output.resolve()
    base.SRC = base.OUT/'src'
    base.stage()
    base.worker_trace()
    sources = [base.SRC / (p + '.cc') for p in base.hyper.prev.FILES] + [base.SRC / 'util/tinyxml2.cpp']
    targets = ['script/hyper_prepare.cc', 'test/hyper_pacing_test.cc']
    if not args.prepare_only:
        targets.extend(['script/hyper_team.cc', 'test/hyper_team_test.cc'])
    with ThreadPoolExecutor(args.j) as pool:
        objs = list(pool.map(base.compile_one, sources))
        for name, obj in zip(targets, pool.map(base.compile_one, [base.ROOT / p for p in targets])):
            binary = base.OUT / Path(name).stem
            subprocess.run(['g++', '-Wl,--gc-sections', obj, *objs, '-lJerasure', '-lgf_complete',
                            '-lisal', '-lhiredis', '-lpthread', '-lcrypto', '-o', binary], check=True)
            print('Built', binary.relative_to(base.ROOT))


if __name__ == '__main__':
    main()
