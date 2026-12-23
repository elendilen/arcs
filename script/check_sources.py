#!/usr/bin/env python3
"""Verify frozen references, approved library reuse and the runtime source snapshot.

Use --write after an authorized source change to refresh source_manifest.json.
It still refuses changes to Jerasure/GF-Complete and any Clay change beyond the
experiment-006 fast-power condition. It never writes into reference/ or into an
experiment. Documentation and build/test output are not runtime source files.
"""
from pathlib import Path
import argparse
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "reference/migration_manifest.json"
MANIFEST = ROOT / "source_manifest.json"
JSON_ORIGIN = Path("/home/gc/projects/tbr/lib/toml/tests/extlib/json/single_include/nlohmann/json.hpp")
JSON_SHA256 = "5b4b37308d67f9820b5926486374246054fdd06baae85309b820a8315f23caca"
SOURCE_SUFFIXES = {".cc", ".hh", ".hpp", ".h", ".cpp", ".c", ".rs", ".py", ".sh", ".toml"}
SOURCE_NAMES = {"CMakeLists.txt", "Cargo.lock", "LICENSE", "LICENSE.MIT", "License.txt", "COPYING", "AUTHORS", "README"}
SOURCE_DIRS = ["common", "core", "ec", "lib", "metrics", "protocol", "scheduler", "task", "script", "test"]
CLAY_FILE = "ec/clay/erasure_code_clay.cc"
OLD_POWER = b"    x /= 2;\n    a *= a;"
NEW_POWER = b"    x /= 2;\n    if (x)\n      a *= a;"

# These files adapt application boundaries; they are deliberately not claimed
# to be byte-identical to their sources. A snapshot still detects later edits.
ADAPTED = {
    "coordinator.cc": ["reference/NCBlob/coordinator.cc"],
    "data_worker.cc": ["reference/NCBlob/data_worker.cc"],
    "core/coord_core.cc": ["reference/NCBlob/core/coord_core.cc"],
    "core/coord_core.hh": ["reference/NCBlob/core/coord_core.hh"],
    "core/worker_core.cc": ["reference/NCBlob/core/worker_core.cc"],
    "core/worker_core.hh": ["reference/NCBlob/core/worker_core.hh"],
    "core/store_core.hpp": ["reference/NCBlob/core/store_core.hpp"],
    "task/BlockTasks.cc": ["reference/NCBlob/task/BlockTasks.cc"],
    "task/Tasks.hh": ["reference/NCBlob/task/Tasks.hh"],
    "protocol/BlockCommand.hh": ["reference/NCBlob/protocol/BlockCommand.hh"],
    "protocol/BlockCommand.cc": ["reference/NCBlob/protocol/BlockCommand.cc"],
    "protocol/comm.hh": ["reference/NCBlob/protocol/comm.hh"],
    "protocol/comm.cc": ["reference/NCBlob/protocol/comm.hh"],
    "common/channel.hpp": ["reference/NCBlob/common/channel.hpp"],
    "ec/ec_intf.cc": ["reference/NCBlob/ec/ec_intf.cc"],
    "ec/include/ec_intf.hh": ["reference/NCBlob/ec/include/ec_intf.hh"],
    "ec/CMakeLists.txt": ["reference/NCBlob/ec/CMakeLists.txt"],
    "lib/ec/CMakeLists.txt": ["reference/NCBlob/lib/ec/CMakeLists.txt"],
    "CMakeLists.txt": ["reference/NCBlob/CMakeLists.txt"],
    "metrics/recorder.cc": ["reference/reexp/tbr/common/stat.hpp"],
    "metrics/recorder.hh": ["reference/reexp/tbr/common/stat.hpp"],
    "scheduler/hyper/team.hh": ["experiments/008_symmetry/scripts/template.hh",
                                "experiments/008_symmetry/scripts/plan.hh"],
    "scheduler/hyper/team_worker.hh": ["experiments/008_symmetry/scripts/data.hh",
                                       "experiments/008_symmetry/scripts/plan.hh"],
    "script/hyper_prepare.cc": ["experiments/008_symmetry/scripts/prepare.cc",
                                 "experiments/008_symmetry/scripts/encode.hh"],
    "script/hyper_team.cc": ["experiments/008_symmetry/scripts/bench.cc"],
    "script/build_hyper_team.py": ["script/build_hyper_agents.py"],
    "script/run_hyper_team.py": ["script/run_hyper_agents.py"],
    "test/hyper_team_test.cc": ["experiments/008_symmetry/scripts/check.cc"],
    "scheduler/hyper/placement.hh": ["experiments/008_symmetry/scripts/plan.hh"],
    "script/build_hyper_agents.py": ["experiments/007_parallel_repair/source/source_manifest.json",
                                     "experiments/007_parallel_repair/scripts/build.py",
                                     "experiments/008_symmetry/source/source_manifest.json",
                                     "experiments/008_symmetry/scripts/build.py",
                                     "experiments/008_symmetry/scripts/base.hh",
                                     "experiments/008_symmetry/scripts/encode.hh",
                                     "experiments/008_symmetry/scripts/prepare.cc",
                                     "experiments/008_symmetry/scripts/bench.cc",
                                     "experiments/008_symmetry/scripts/data.hh"],
    "script/run_hyper_agents.py": ["experiments/008_symmetry/scripts/run.py",
                                   "experiments/008_symmetry/scripts/prepare.cc"],
    "metrics/hyper_repair.py": ["experiments/008_symmetry/scripts/collect.py"],
}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def check_references():
    migration = json.loads(MIGRATION.read_text())
    count = 0
    mappings = []
    for entry in migration["mappings"]:
        name = Path(entry["to"]).name
        require(name in {"NCBlob", "reexp"}, "unexpected reference mapping")
        base = ROOT / "reference" / name
        expected = entry["file_sha256"]
        actual_paths = {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}
        require(actual_paths == set(expected), f"reference file list changed: {name}")
        for relative, expected_hash in expected.items():
            require(digest(base / relative) == expected_hash, f"reference changed: {name}/{relative}")
        count += len(expected)
        mappings.append({"original_path": entry["from"], "current_path": f"reference/{name}",
                         "verified_files": len(expected)})
    return count, mappings


def runtime_files():
    files = set()
    for directory in SOURCE_DIRS:
        for p in (ROOT / directory).rglob("*"):
            relative = p.relative_to(ROOT)
            if not p.is_file() or any(part in {"target", "__pycache__", "build"} for part in relative.parts):
                continue
            if p.suffix in SOURCE_SUFFIXES or p.name in SOURCE_NAMES:
                files.add(relative.as_posix())
    for name in ["CMakeLists.txt", "coordinator.cc", "data_worker.cc"]:
        if (ROOT / name).is_file():
            files.add(name)
    for p in (ROOT / "configs").glob("*.json"):
        files.add(p.relative_to(ROOT).as_posix())
    return sorted(files)


def classify_sources():
    result = []
    original = ROOT / "reference/NCBlob"
    for rel in runtime_files():
        current = ROOT / rel
        source = original / rel
        entry = {"path": rel, "sha256": digest(current)}
        if rel == CLAY_FILE:
            before = source.read_bytes()
            require(before.count(OLD_POWER) == 1, "original Clay fast-power pattern changed")
            require(current.read_bytes() == before.replace(OLD_POWER, NEW_POWER),
                    "Clay differs from the sole approved experiment-006 patch")
            entry.update({"reuse": "approved_patch", "sources": [{"path": "reference/NCBlob/" + rel,
                          "sha256": digest(source)}],
                          "change": "skip unused final square when exponent becomes zero; fast exponentiation retained"})
        elif rel.startswith(("lib/ec/jerasure/", "lib/ec/gf-complete/", "lib/thread_pool/")):
            require(source.is_file(), f"new unreviewed library file: {rel}")
            require(digest(source) == entry["sha256"], f"protected library changed: {rel}")
            entry.update({"reuse": "unchanged", "sources": [{"path": "reference/NCBlob/" + rel,
                          "sha256": entry["sha256"]}]})
        elif rel.startswith("ec/") and source.is_file() and rel not in ADAPTED:
            require(digest(source) == entry["sha256"], f"unapproved encoding-core change: {rel}")
            entry.update({"reuse": "unchanged", "sources": [{"path": "reference/NCBlob/" + rel,
                          "sha256": entry["sha256"]}]})
        elif rel == "lib/json/include/nlohmann/json.hpp":
            require(entry["sha256"] == JSON_SHA256, "vendored nlohmann JSON differs from the pinned 3.11.3 header")
            entry.update({"reuse": "vendored_dependency", "dependency": "nlohmann/json", "version": "3.11.3",
                          "license": "MIT; copyright and SPDX identifier retained in header; see lib/json/LICENSE.MIT",
                          "original_path": str(JSON_ORIGIN),
                          "upstream": "https://github.com/nlohmann/json/releases/tag/v3.11.3"})
        else:
            origins = ADAPTED.get(rel)
            if origins is None and rel.startswith("lib/rust_part/") and source.is_file():
                origins = ["reference/NCBlob/" + rel]
            if origins is None and source.is_file() and digest(source) == entry["sha256"]:
                entry.update({"reuse": "unchanged", "sources": [{"path": "reference/NCBlob/" + rel,
                              "sha256": entry["sha256"]}]})
            elif origins:
                entry.update({"reuse": "adapted", "sources": [{"path": origin, "sha256": digest(ROOT / origin)}
                                                               for origin in origins]})
            else:
                entry["reuse"] = "new"
        result.append(entry)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="refresh manifest after authorized runtime-source changes")
    args = parser.parse_args()
    count, mappings = check_references()
    runtime = classify_sources()
    value = {"schema_version": 1, "date": "2026-12-09", "project": "ARCS",
             "reference_migration_manifest": "reference/migration_manifest.json",
             "reference_migration_sha256": digest(MIGRATION), "reference_mappings": mappings,
             "policy": {"jerasure_gf_complete": "byte-identical to archived NCBlob",
                        "clay": "only experiment-006 fast-power condition",
                        "adapted": "source relation plus current hash, not a claim of identical implementation",
                        "rust_bridge": "file-only Rust implementation with thin C ABI; rebuilt from source",
                        "scope": "runtime sources and config templates; docs, results, build output excluded"},
             "files": runtime}
    if args.write:
        MANIFEST.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        print(f"Recorded {len(runtime)} runtime source files; verified {count} frozen reference files.")
    else:
        require(MANIFEST.is_file(), "source_manifest.json is missing; run --write after review")
        expected = json.loads(MANIFEST.read_text())
        require(expected["reference_migration_sha256"] == value["reference_migration_sha256"],
                "migration manifest changed")
        actual_by_path = {entry["path"]: entry for entry in runtime}
        expected_by_path = {entry["path"]: entry for entry in expected["files"]}
        require(set(actual_by_path) == set(expected_by_path), "runtime source file list changed; review then refresh manifest")
        for path, entry in expected_by_path.items():
            require(actual_by_path[path] == entry, f"runtime source changed: {path}; review then refresh manifest")
        print(f"Verified {len(runtime)} runtime source files and {count} frozen reference files; approved Clay patch only.")


if __name__ == "__main__":
    main()
