#!/usr/bin/env python3
"""Build the WiseCode control, worker and encoder in an isolated ARCS build.

Run from arcs/ with python3 experiments/006_wisecode/scripts/build_wise.py.
The generated build/run_local.py selects these binaries by default. It can
perform a standalone end-to-end correctness check using a fresh work directory.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[2]
BUILD = SCRIPTS.parent / "build"
COPIES = ("core/worker_core.cc", "task/BlockTasks.cc", "script/run_local.py")


def prepare_copies():
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        # Apply only to fresh copies. Any upstream context mismatch stops the
        # build before it can overwrite the previous generated sources.
        stage = Path(tmp)
        for relative in COPIES:
            shutil.copyfile(ROOT / relative, stage / Path(relative).name)
        subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i",
                        SCRIPTS / "wise_io.patch"], cwd=stage, check=True)
        for relative in COPIES:
            copy = stage / Path(relative).name
            dest = BUILD / copy.name
            if not dest.is_file() or copy.read_bytes() != dest.read_bytes():
                copy.replace(dest)


def main():
    prepare_copies()
    subprocess.run(["cmake", "-S", SCRIPTS, "-B", BUILD, "-G", "Ninja",
                    "-DCMAKE_BUILD_TYPE=Release"], check=True)
    subprocess.run(["cmake", "--build", BUILD, "-j4", "--target",
                    "clay_tool", "coordinator", "data_worker", "test_wise"], check=True)
    subprocess.run([BUILD / "test_wise"], check=True)


if __name__ == "__main__":
    main()
