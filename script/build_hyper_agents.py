#!/usr/bin/env python3
"""Build the single-block driver privately. Experiment sources stay read-only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / 'experiments/008_symmetry'
OUT = ROOT / 'build/hyper_agents'
SRC = OUT / 'src'
SPEC = importlib.util.spec_from_file_location('hyper008', EXP / 'scripts/build.py')
hyper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hyper)


def write_changed(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)


def stage():
    """Reproduce exactly the 008 dependencies, even without its ignored build tree."""
    manifest = json.loads((EXP / 'source/source_manifest.json').read_text())
    if not (hyper.BASE / 'ec/Clay.cc').exists():
        raise SystemExit(f"Set ARCS_HYPER_SRC to the src directory of "
                         f"{manifest['repository']} at {manifest['commit']}")
    for name, hashes in manifest['files'].items():
        raw = (hyper.BASE / name).read_bytes()
        if hyper.sha(raw) != hashes['original']:
            raise ValueError(f'HyperParaRC input changed: {name}')
        staged = hyper.adapt(name, raw.decode('latin1')).encode('latin1')
        if hyper.sha(staged) != hashes['experiment']:
            raise ValueError(f'008 dependency differs from the frozen manifest: {name}')
        write_changed(SRC / name, staged)


def worker_trace():
    """Observe the same worker stages for all policies, with no changes to 008."""
    raw = (EXP / 'scripts/data.hh').read_bytes()
    if hashlib.sha256(raw).hexdigest() != '6a3fda401c1f870da57504cbdcd9f869b7f67a58f08fda91b4571512e2ea41f7':
        raise ValueError('Review the timing hooks against the changed 008 worker')
    s = hyper.once(raw.decode(), 'struct Net {', '''#include "metrics/hyper_trace.hh"
struct Net {
    array<arcs::hyper::Timeline, maxN+2> timelines;''')
    s = hyper.once(s, 'checked(fdatasync(out));', '''auto& trace=net.timelines[phys(c.n)];
        trace.mark("write");
        checked(fdatasync(out));
        trace.mark("sync");''')
    s = hyper.once(s, 'if(p!=n) j.read(p,buf+unit,false);', '''auto& trace=j.net.timelines[j.phys(p)];
        trace.mark("setup");
        if(p!=n) {
            j.read(p,buf+unit,false);
            trace.mark("read");
        }''')
    s = hyper.once(s, 'bool hasSend=false,hasRecv=false;', '''if(dep) trace.mark("compute",dep);
            bool hasSend=false,hasRecv=false;''')
    s = hyper.once(s, 'if(sender.joinable())sender.join();', '''if(sender.joinable())sender.join();
            trace.mark("exchange",dep);''')
    write_changed(OUT / 'data.hh', s.encode())
    # The quoted include in wise.hh must resolve the instrumented local data.hh.
    write_changed(OUT / 'wise.hh', (EXP / 'scripts/wise.hh').read_bytes())


def driver():
    # Inject at the existing coloring call only. Keep the graph, emit, Redis,
    # worker, TCP, writeback and request clock from the same 008 executable.
    raw = (EXP / 'scripts/bench.cc').read_bytes()
    if hashlib.sha256(raw).hexdigest() != '2f488479fea69a77f5b983196231065ac06a4ea5d6937911c3daf73861183dca':
        raise ValueError('Review the single-block hooks against the changed 008 driver')
    s = hyper.once(raw.decode(), '#include "wise.hh"',
                   '#include "wise.hh"\n#include "scheduler/hyper/placement.hh"')
    s = hyper.once(s, 'struct Coordinator {', '''struct Coordinator {
    arcs::hyper::Rule rule = arcs::hyper::load_rule("policy.json");
    arcs::hyper::Audit audit;''')
    s = hyper.once(s, 'f->assign();', 'audit = arcs::hyper::schedule(*f, rule);')
    s = hyper.once(s, 'ofstream("control.json")', '''report["schedule"] = audit.json();
        ofstream("control.json")''')
    s = hyper.once(s, '}else a.unpack(w);', '''}else {
                        auto& trace=j.net.timelines[j.phys(p)];
                        trace.last=ms();
                        a.unpack(w);
                        trace.mark("unpack");
                    }''')
    s = hyper.once(s, 'ofstream("worker.json")', '''for(int i=1;i<=cfg.n;i++)
            report["nodes"][to_string(i)] = net[0]->timelines[i].json();
        ofstream("worker.json")''')
    s = hyper.once(s, 'assert(cfg.num==1 || cfg.num%2==0);',
                   'assert(cfg.num==1 && cfg.mode==Fast && !cfg.warm && !cfg.overlap);')
    path = OUT / 'hyper_single.cc'
    write_changed(path, s.encode())
    return path


def compile_one(path):
    obj = OUT / (path.stem + '.o')
    dep = obj.with_suffix('.d')
    if dep.exists() and obj.exists():
        files = dep.read_text().replace('\\\n', ' ').split(':', 1)[1].split()
        if all(Path(f).exists() and Path(f).stat().st_mtime_ns < obj.stat().st_mtime_ns
               for f in files + [__file__]):
            return obj
    includes = [SRC, EXP / 'scripts', hyper.WISE, ROOT / 'lib/json/include', ROOT]
    subprocess.run(['g++', '-std=c++17', '-O3', '-march=native', '-ffunction-sections',
                    '-fdata-sections', '-include', 'climits', *['-I' + str(p) for p in includes],
                    '-MMD', '-c', path, '-o', obj], check=True)
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-j', type=int, default=4)
    args = parser.parse_args()
    stage()
    worker_trace()
    sources = [SRC / (p + '.cc') for p in hyper.prev.FILES] + [SRC / 'util/tinyxml2.cpp']
    targets = [EXP / 'scripts/prepare.cc', driver(), ROOT / 'test/hyper_placement_test.cc']
    with ThreadPoolExecutor(args.j) as pool:
        objs = list(pool.map(compile_one, sources))
        for path, obj in zip(targets, pool.map(compile_one, targets)):
            subprocess.run(['g++', '-Wl,--gc-sections', obj, *objs, '-lJerasure', '-lgf_complete',
                            '-lisal', '-lhiredis', '-lpthread', '-lcrypto', '-o', OUT / path.stem],
                           check=True)
            print('Built', (OUT / path.stem).relative_to(ROOT))


if __name__ == '__main__':
    main()
