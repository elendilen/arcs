#!/usr/bin/env python3
"""Run experiment 001 without replacing prior runs or dropping failed samples.

All repair processes are launched by the existing script/run_local.py. Pilot
and smoke runs have separate result trees and never enter the 48-run baseline.
The 32 MiB series has its own root; the earlier 8 MiB records stay untouched.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import signal
import subprocess
import sys
import time

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
SEED = 20261211
WIDTHS = tuple(range(8, 37, 4))
BLOCK_BYTES = 32 * 2**20
WORKER_MEMORY_MIB = 8192
MEMORY_MIB = 8192
DEFAULT_TIMEOUT = 1800
DEFAULT_RESULTS_DIR = EXP / "results/block32_mib"
RUNTIME_DIRS = ["common", "core", "ec", "metrics", "protocol", "scheduler", "task", "lib/ec", "lib/rust_part"]
RUNTIME_SUFFIXES = {".cc", ".hh", ".hpp", ".cpp", ".c", ".h", ".rs", ".toml"}


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def digest(path: Path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def read_text(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def output(command, env=None):
    try:
        p = subprocess.run(command, cwd=ROOT, env=env, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=10, check=False)
        return {"returncode": p.returncode, "output": p.stdout.strip()}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"returncode": None, "error": str(error)}


def source_hashes():
    files = {ROOT / "CMakeLists.txt", ROOT / "coordinator.cc", ROOT / "data_worker.cc"}
    for directory in RUNTIME_DIRS:
        for path in (ROOT / directory).rglob("*"):
            if not path.is_file() or any(part in {"target", "build", "__pycache__"} for part in path.parts):
                continue
            if path.suffix in RUNTIME_SUFFIXES or path.name in {"CMakeLists.txt", "Cargo.lock"}:
                files.add(path)
    return {str(path.relative_to(ROOT)): digest(path) for path in sorted(files)}


def collect_environment(build_dir: Path):
    binary_hashes = {name: digest(build_dir / name) for name in ["coordinator", "data_worker", "clay_tool"]}
    redis = ROOT / ".deps/redis/usr/bin/redis-server"
    redis_env = os.environ.copy()
    library = ROOT / ".deps/redis/usr/lib/x86_64-linux-gnu"
    if redis.is_file():
        redis_env["LD_LIBRARY_PATH"] = str(library) + (":" + redis_env["LD_LIBRARY_PATH"] if redis_env.get("LD_LIBRARY_PATH") else "")
    return {
        "schema_version": 1, "captured_at_utc": now_utc(),
        "host": platform.node(), "platform": platform.platform(),
        "physical_hosts": 1, "deployment": "separate Redis TCP endpoint and Worker per logical node; shared physical CPU/NIC/storage",
        "cpu_affinity": sorted(os.sched_getaffinity(0)), "logical_cpu_count": os.cpu_count(),
        "cpu_quota": read_text("/sys/fs/cgroup/cpu.max"),
        "os_release": read_text("/etc/os-release"), "meminfo": read_text("/proc/meminfo"),
        "storage": output(["findmnt", "-J", "-T", str(EXP), "-o", "TARGET,SOURCE,FSTYPE"]),
        "versions": {"python": sys.version, "cmake": output(["cmake", "--version"]),
                     "compiler": output(["c++", "--version"]), "rustc": output(["rustc", "--version"]),
                     "cargo": output(["cargo", "--version"]),
                     "redis": output([str(redis) if redis.is_file() else "redis-server", "--version"], redis_env)},
        "build_dir": str(build_dir), "binary_sha256": binary_hashes,
        "source_manifest_sha256": digest(ROOT / "source_manifest.json") if (ROOT / "source_manifest.json").is_file() else None,
        "runtime_source_sha256": source_hashes(),
        "runner_sha256": digest(Path(__file__)),
        "experiment_settings": {
            "widths": list(WIDTHS), "formal_block_bytes": BLOCK_BYTES,
            "worker_threads": 2, "max_inflight": 1, "policy": "fifo",
            "worker_memory_mib": WORKER_MEMORY_MIB, "memory_mib": MEMORY_MIB,
        },
        "data_preparation": "generate deterministic stripe, sync files, then repair; no separate cache treatment",
        "clock_domain": "single Linux host CLOCK_MONOTONIC / std::chrono::steady_clock",
    }


def make_trials(mode: str, seed=SEED):
    if mode == "pilot":
        return [{"id": f"pilot_k{k:02}_lost00", "k": k, "m": 4, "lost_index": 0,
                 "repeat": 0, "block_bytes": BLOCK_BYTES} for k in [8, 36]]
    if mode == "smoke":
        return [{"id": "smoke_k08_lost00", "k": 8, "m": 4, "lost_index": 0,
                 "repeat": 0, "block_bytes": 2**17}]
    rng = random.Random(seed)
    result = []
    # Each round covers all sixteen conditions before the next repetition.
    for repeat in [1, 2, 3]:
        round_trials = [{"id": f"k{k:02}_lost{lost:02}_r{repeat}", "k": k, "m": 4,
                         "lost_index": lost, "repeat": repeat, "block_bytes": BLOCK_BYTES}
                        for k in WIDTHS for lost in [0, k + 3]]
        rng.shuffle(round_trials)
        result.extend(round_trials)
    return result


def next_attempt(runs: Path, trial_id: str, attempts):
    number = max((a["number"] for a in attempts), default=0) + 1
    while True:
        name = trial_id if number == 1 else f"{trial_id}__attempt{number:02}"
        path = runs / name
        if not path.exists():
            return number, path
        number += 1


def resolve_recorded_directory(recorded):
    """Resolve archived data paths without rewriting the original configuration."""
    directory = Path(recorded)
    migration = ROOT / "experiments/migration_001_split.json"
    if not migration.is_file():
        return directory
    mapping = json.loads(migration.read_text())
    try:
        relative = directory.relative_to(ROOT / mapping["old_prefix"])
    except ValueError:
        return directory
    return ROOT / mapping["baseline_prefix"] / relative


def verify_completed(path: Path, trial):
    """Check preserved output bytes again before a resume skips a prior run."""
    try:
        v = json.loads((path / "verification.json").read_text())
        result = json.loads((path / "result.json").read_text())
        config = json.loads((path / "config.json").read_text())
        manifest = json.loads((path / "manifest.json").read_text())
        requests = json.loads((path / "requests.json").read_text())
        if not (v["status"] == "passed" and v["all_owned_processes_stopped"] and
                v["failure_injection"] == "none" and v["k"] == trial["k"] and
                v["block_bytes"] == trial["block_bytes"] and len(v["checks"]) == 1 and
                len(requests) == 1 and len(result["requests"]) == 1):
            return False, "verification metadata does not match the planned condition"
        request, row, check = requests[0], result["requests"][0], v["checks"][0]
        if not (request["lost_index"] == trial["lost_index"] and check["source_missing"] and
                check["bytes_equal"] and row["status"] == "success" and
                check["expected_sha256"] == check["actual_sha256"] == row["actual_sha256"] and
                row["helper_count"] == trial["k"] + 3 and
                row["helper_bytes"] == (trial["k"] + 3) * trial["block_bytes"] // 4):
            return False, "saved byte or helper-input verification failed"
        node = next(n for n in config["nodes"] if n["id"] == request["target_node"])
        recovered = resolve_recorded_directory(node["data_dir"]) / request["output_key"]
        original = path / "validation/repair_000.original"
        source_block = next(b for b in manifest["stripes"][0]["blocks"] if b["index"] == trial["lost_index"])
        source_node = next(n for n in config["nodes"] if n["id"] == source_block["node_id"])
        if (resolve_recorded_directory(source_node["data_dir"]) / source_block["key"]).exists():
            return False, "failed source block reappeared in the Worker directory"
        if recovered.stat().st_size != trial["block_bytes"] or original.stat().st_size != trial["block_bytes"]:
            return False, "saved file size changed"
        if digest(recovered) != check["expected_sha256"] or digest(original) != check["expected_sha256"]:
            return False, "preserved recovery or independent original hash changed"
        with original.open("rb") as a, recovered.open("rb") as b:
            for first in iter(lambda: a.read(1024 * 1024), b""):
                if first != b.read(len(first)):
                    return False, "preserved recovery bytes changed"
        return True, "passed independent output checks"
    except (OSError, ValueError, KeyError, StopIteration, TypeError) as error:
        return False, str(error)


def stop_owned_launcher(process: subprocess.Popen, grace=30):
    """Let run_local's finally block stop its own children before forcing exit."""
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    # Each launcher owns a new process group, so this cannot signal a service
    # started outside this trial. Forced exits remain failed/interrupted data.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


def previous_launcher_active(attempt, output_dir):
    pid = attempt.get("launcher_pid")
    if not pid:
        return False
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return False
    except PermissionError as error:
        raise RuntimeError(f"cannot inspect previous launcher {pid}; verify it has stopped before resuming") from error
    return str(ROOT / "script/run_local.py").encode() in raw and str(output_dir / attempt["run_dir"]).encode() in raw


def summarize(summary):
    statuses = [entry["status"] for entry in summary["trials"]]
    summary["completed"] = statuses.count("passed")
    summary["failed"] = statuses.count("failed")
    summary["interrupted"] = statuses.count("interrupted")
    summary["pending"] = sum(s in {"pending", "running"} for s in statuses)
    if summary["completed"] == len(statuses):
        summary["status"] = "passed"
    elif summary["interrupted"]:
        summary["status"] = "interrupted"
    elif summary["pending"]:
        summary["status"] = "running"
    else:
        summary["status"] = "failed"
    summary["updated_at_utc"] = now_utc()


def run(args):
    mode = "main" if args.run_main else "pilot" if args.pilot else "smoke"
    base = args.results_dir.resolve()
    output_dir = base if mode == "main" else base / mode
    output_dir.mkdir(parents=True, exist_ok=True)
    runs = output_dir / "runs"
    logs = output_dir / "launcher_logs"
    runs.mkdir(exist_ok=True)
    logs.mkdir(exist_ok=True)
    summary_path = output_dir / "summary.json"
    order_path = output_dir / "order.json"
    env_path = output_dir / "environment.json"
    order = make_trials(mode, args.seed)
    environment = collect_environment(args.build_dir.resolve())
    if args.resume:
        if not summary_path.is_file() or not order_path.is_file() or not env_path.is_file():
            raise RuntimeError("no complete checkpoint metadata to resume")
        summary = json.loads(summary_path.read_text())
        previous_environment = json.loads(env_path.read_text())
        if summary["mode"] != mode or json.loads(order_path.read_text())["trials"] != order:
            raise RuntimeError("mode, seed or trial order changed; use a separate results directory")
        for key in ["host", "cpu_affinity", "cpu_quota", "binary_sha256", "runtime_source_sha256",
                    "experiment_settings"]:
            if previous_environment[key] != environment[key]:
                raise RuntimeError(f"environment changed at {key}; do not mix versions in one baseline")
    else:
        if any(p.exists() for p in [summary_path, order_path, env_path]) or any(runs.iterdir()):
            raise RuntimeError("results already exist; use --resume or a fresh results directory")
        atomic_json(env_path, environment)
        atomic_json(order_path, {"schema_version": 1, "mode": mode, "seed": args.seed, "trials": order})
        summary = {"schema_version": 1, "experiment": "001_baseline", "mode": mode,
                   "started_at_utc": now_utc(), "status": "running", "seed": args.seed,
                   "environment_file": "environment.json", "order_file": "order.json",
                   "series": "block32_mib",
                   "note": "32 MiB series; earlier 8 MiB records are separate; raw configuration, metrics, recovery and failed attempts are preserved",
                   "trials": [{**trial, "status": "pending", "selected_run": None, "attempts": []} for trial in order]}
    summarize(summary)
    atomic_json(summary_path, summary)
    interrupted = False
    for entry in summary["trials"]:
        for previous in entry["attempts"]:
            if previous.get("status") == "running" and previous_launcher_active(previous, output_dir):
                raise RuntimeError(f"previous launcher for {entry['id']} is still running; do not start another attempt")
        if entry["status"] == "passed" and entry["selected_run"]:
            ok, reason = verify_completed(output_dir / entry["selected_run"], entry)
            if ok:
                print(f"Skip verified {entry['id']}", flush=True)
                continue
            entry["resume_validation_error"] = reason
            entry["selected_run"] = None
        # A process can finish while the parent is interrupted before its final
        # checkpoint. Adopt independently verified complete output in that case
        # instead of needlessly repairing the same condition again.
        recovered_checkpoint = False
        if args.resume:
            for previous in reversed(entry["attempts"]):
                if previous.get("status") not in {"running", "interrupted"}:
                    continue
                valid, _ = verify_completed(output_dir / previous["run_dir"], entry)
                if valid:
                    previous["status"] = entry["status"] = "passed"
                    previous["resumed_from_verified_output"] = True
                    entry["selected_run"] = previous["run_dir"]
                    summarize(summary)
                    atomic_json(summary_path, summary)
                    recovered_checkpoint = True
                    print(f"Adopt verified {entry['id']}", flush=True)
                    break
        if recovered_checkpoint:
            continue
        number, work = next_attempt(runs, entry["id"], entry["attempts"])
        logfile = logs / f"{entry['id']}__attempt{number:02}.log"
        command = [sys.executable, str(ROOT / "script/run_local.py"), "--k", str(entry["k"]),
                   "--stripes", "1", "--lost-indices", str(entry["lost_index"]),
                   "--block-mib", str(entry["block_bytes"] / 2**20), "--worker-threads", "2",
                   "--worker-memory-mib", str(WORKER_MEMORY_MIB), "--memory-mib", str(MEMORY_MIB),
                   "--max-inflight", "1", "--timeout", str(args.timeout),
                   "--build-dir", str(args.build_dir.resolve()), "--work-dir", str(work)]
        attempt = {"number": number, "run_dir": str(work.relative_to(output_dir)),
                   "launcher_log": str(logfile.relative_to(output_dir)), "status": "running",
                   "started_at_utc": now_utc(), "command": command,
                   "cpu_affinity": sorted(os.sched_getaffinity(0)),
                   "loadavg_before": read_text("/proc/loadavg"),
                   "io_pressure_before": read_text("/proc/pressure/io")}
        entry["attempts"].append(attempt)
        entry["status"] = "running"
        summarize(summary)
        atomic_json(summary_path, summary)
        print(f"{mode}: {entry['id']} attempt {number} ({summary['completed']}/{len(order)} passed)", flush=True)
        process = None
        trial_start = time.monotonic()
        try:
            with logfile.open("xb") as stream:
                process = subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
                                           start_new_session=True)
                attempt["launcher_pid"] = process.pid
                atomic_json(summary_path, summary)
                returncode = process.wait()  # Repair and generation have their own generous deadlines.
            attempt["returncode"] = returncode
            valid, reason = verify_completed(work, entry)
            entry["status"] = attempt["status"] = "passed" if returncode == 0 and valid else "failed"
            attempt["verification"] = reason
            if entry["status"] == "passed":
                entry["selected_run"] = str(work.relative_to(output_dir))
            else:
                entry["selected_run"] = None
        except KeyboardInterrupt:
            interrupted = True
            if process is not None:
                stop_owned_launcher(process)
                attempt["returncode"] = process.returncode
            entry["status"] = attempt["status"] = "interrupted"
            entry["selected_run"] = None
        except Exception as error:
            if process is not None:
                stop_owned_launcher(process)
                attempt["returncode"] = process.returncode
            entry["status"] = attempt["status"] = "failed"
            entry["selected_run"] = None
            attempt["runner_error"] = str(error)
        finally:
            attempt["finished_at_utc"] = now_utc()
            attempt["launcher_elapsed_seconds"] = time.monotonic() - trial_start
            attempt["loadavg_after"] = read_text("/proc/loadavg")
            attempt["io_pressure_after"] = read_text("/proc/pressure/io")
            verification_file = work / "verification.json"
            if verification_file.is_file():
                try:
                    verification = json.loads(verification_file.read_text())
                    attempt["verification_status"] = verification.get("status")
                    attempt["all_owned_processes_stopped"] = verification.get("all_owned_processes_stopped", False)
                except (OSError, ValueError, AttributeError) as error:
                    attempt["verification_read_error"] = str(error)
            summarize(summary)
            atomic_json(summary_path, summary)
            print(f"{entry['id']}: {entry['status']}", flush=True)
        if interrupted:
            break
    summarize(summary)
    atomic_json(summary_path, summary)
    print(json.dumps({"mode": mode, "status": summary["status"], "completed": summary["completed"],
                      "failed": summary["failed"], "interrupted": summary["interrupted"],
                      "summary": str(summary_path)}), flush=True)
    return 130 if interrupted else 0 if summary["status"] == "passed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pilot", action="store_true")
    mode.add_argument("--smoke", action="store_true")
    mode.add_argument("--run-main", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help="per-repair/preparation deadline in seconds (default: 1800)")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR,
                        help="new 32 MiB series root; never reuse the archived 8 MiB root")
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("timeout must be positive")
    # SIGTERM gets the same cleanup path as a keyboard interruption.
    def interrupted(_signal, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        args.results_dir.mkdir(parents=True, exist_ok=True)
        # One writer per experiment, including auxiliary modes. The lock is
        # automatically released if this runner exits; raw trial files persist.
        with (args.results_dir / ".runner.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("another experiment runner is active") from error
            lock.seek(0)
            lock.truncate()
            lock.write(str(os.getpid()) + "\n")
            lock.flush()
            return run(args)
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(f"experiment runner: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
