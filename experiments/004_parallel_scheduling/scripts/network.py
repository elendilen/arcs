"""One 36+4 end-to-end trial, using the real coordinator, Workers and Redis.

The caller chooses the repair Worker, environment, trial order and interference.
Only this run's directories are writable. Helpers read staged, immutable copies
of experiment 001 inputs. Data generation, setup and verification are untimed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import tempfile
import time
from types import SimpleNamespace
import uuid

EXP = Path(__file__).resolve().parents[1]
ROOT = EXP.parents[1]
INPUTS = EXP.parent / "001_baseline/results/block32_mib/runs"
LOCAL = SimpleNamespace(**runpy.run_path(str(ROOT / "script/run_local.py")))
BLOCK_BYTES = 32 * 2**20
REPAIR_CPU = "8"
SERVICE_CPUS = "36-71"
_copies: dict[Path, tempfile.TemporaryDirectory] = {}


def _require(condition, message):
    if not condition:
        raise RuntimeError(message)


def close_network_cache():
    """Release staged inputs early. TemporaryDirectory also cleans up on exit."""
    while _copies:
        _copies.popitem()[1].cleanup()


def _copy(source: Path, sha: str, cached: Path, size: int):
    # Do not hard-link the actual baseline. Its permissions and inode metadata
    # must stay untouched when we create and release trial-specific links.
    _require(source.is_file() and not source.is_symlink() and source.stat().st_size == size,
             f"bad helper source: {source}")
    dst = cached.open("xb")
    try:
        with dst, source.open("rb") as src:
            shutil.copyfileobj(src, dst, 2**20)
            dst.flush()
            os.fsync(dst.fileno())
        cached.chmod(0o444)
        _require(LOCAL.file_hash(cached) == sha, f"helper checksum differs: {source}")
    except BaseException:
        cached.unlink(missing_ok=True)
        raise


def _stage(run: Path, data_dir: Path, lost: int, run_id: str, timeout: int):
    manifest = json.loads((run / "manifest.json").read_text())
    stripe, = manifest["stripes"]
    request, = json.loads((run / "requests.json").read_text())
    _require((stripe["k"], stripe["m"], stripe["block_bytes"]) == (36, 4, BLOCK_BYTES)
             and stripe["id"] == "s000" and request["id"] == "repair_000"
             and request["lost_index"] == lost and request["stripe_id"] == stripe["id"]
             and len(stripe["blocks"]) == 40
             and {block["index"] for block in stripe["blocks"]} == set(range(40)),
             "wrong input stripe or failure index")
    target = f"n{lost:03}"
    _require(request["target_node"] == target, "target node differs from the missing node")
    manifest["run_id"] = run_id
    request.update(output_key=f"{run_id}__repair_000__recovered", timeout_ms=timeout * 1000)
    if run not in _copies:
        _copies[run] = tempfile.TemporaryDirectory(prefix=".network_inputs_", dir=EXP)
    cached = Path(_copies[run].name)
    for block in stripe["blocks"]:
        i, node, key = block["index"], block["node_id"], block["key"]
        _require(node == f"n{i:03}" and Path(key).name == key and key not in ("", ".", ".."),
                 "invalid input layout")
        source = run / "data" / node / key
        block["key"] = f"{run_id}__{stripe['id']}__chunk_{i}"
        destination = data_dir / node / block["key"]
        destination.parent.mkdir()
        if i == lost:
            _require(not os.path.lexists(source), "baseline no longer has the requested fault")
            continue
        copy = cached / node
        if not copy.exists():
            _copy(source, block["sha256"], copy, BLOCK_BYTES)
        _require(copy.stat().st_size == BLOCK_BYTES and not copy.stat().st_mode & 0o222,
                 "helper cache no longer read-only or changed size")
        os.link(copy, destination)
    return manifest, request


def _stop(processes):
    """Stop only new sessions we own, including any decoder subprocesses."""
    processes = [p for p in processes if p.poll() is None]
    for sig, grace in [(signal.SIGTERM, 5), (signal.SIGKILL, 5)]:
        for process in processes:
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + grace
        for process in processes:
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        processes = [p for p in processes if p.poll() is None]
        if not processes:
            break


def _verify(work: Path, run: Path, data_dir: Path, manifest, request):
    result = json.loads((work / "result.json").read_text())
    row, = result["requests"]
    lost, target = request["lost_index"], request["target_node"]
    missing = next(b for b in manifest["stripes"][0]["blocks"] if b["index"] == lost)
    expected = missing["sha256"]
    repaired = data_dir / target / request["output_key"]
    original = run / "validation/repair_000.original"
    _require(not os.path.lexists(data_dir / target / missing["key"])
             and original.stat().st_size == repaired.stat().st_size == BLOCK_BYTES
             and LOCAL.same_bytes(original, repaired) and LOCAL.file_hash(repaired) == expected,
             "independent byte or SHA-256 check failed")
    _require(result["run_id"] == manifest["run_id"] and result["policy"] == "fifo"
             and result["summary"]["status"] == row["status"] == "success"
             and row["request_id"] == request["id"] and row["lost_index"] == lost
             and row["output_key"] == request["output_key"] and row["target_node"] == target
             and row["actual_sha256"] == row["expected_sha256"] == expected
             and row["alpha"] == 2**20 and row["block_bytes"] == BLOCK_BYTES
             and row["helper_count"] == 39 and row["helper_bytes"] == 39 * BLOCK_BYTES // 4,
             "coordinator result metadata failed validation")

    # Check the actual read and fetch events, not just the planned volume.
    reads, fetched = {}, {}
    for i in range(40):
        log = work / "metrics" / f"n{i:03}.jsonl"
        for line in log.read_text().splitlines():
            event = json.loads(line)
            if event.get("phase") not in ("read", "helper_fetch"):
                continue
            block = event["block_index"]
            _require(event["request_id"] == request["id"] and event["run_id"] == manifest["run_id"]
                     and event["logical_bytes"] == BLOCK_BYTES // 4,
                     "stale trace or unexpected transfer size")
            if event["phase"] == "read":
                _require(block == i and block not in reads and event["read_operations"] == 2**18,
                         "duplicate or incorrect read")
                reads[block] = event.get("storage_read_bytes")
            else:
                _require(i == lost and block not in fetched and event["helper_node"] == f"n{block:03}",
                         "duplicate or incorrect fetch")
                fetched[block] = event["logical_bytes"]
    _require(set(reads) == set(fetched) == set(range(40)) - {lost},
             "helpers did not read and transmit exactly one quarter-block each")
    wall = row["timings_ms"]["end_to_end"] / 1000
    phases = {k + "_s": row["worker_timings"][k] / 1000
              for k in ["fetch", "decode", "hash", "write", "sync"]}
    _require(wall >= sum(phases.values()) and min(phases.values()) > 0, "inconsistent timings")
    return {
        "total_s": wall, **phases, "actual_sha256": expected, "expected_sha256": expected,
        "bytes_equal": True, "source_missing": True, "helper_count": len(fetched),
        "helper_bytes": sum(fetched.values()), "read_operations": len(reads) * 2**18,
        "storage_read_bytes": None if None in reads.values() else sum(reads.values()),
        "output": str(repaired.relative_to(work)),
    }


def run_network(work: Path, lost: int, worker: Path, env: dict, *, timeout=1800) -> dict:
    """Run one timed request. On failure leave its records intact and raise."""
    if lost not in (0, 39) or not isinstance(timeout, int) or not 0 < timeout <= 2**20:
        raise ValueError("expected lost=0 or 39 and positive integer timeout in seconds")
    work, worker = Path(work).resolve(), Path(worker).resolve()
    work.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    run_id = "net04_" + uuid.uuid4().hex[:16]
    run = INPUTS / f"k36_lost{lost:02}_r1"
    logs, metrics = work / "logs", work / "metrics"
    logs.mkdir()
    metrics.mkdir()
    coordinator, helper = ROOT / "build/coordinator", ROOT / "build/data_worker"
    redis = ROOT / ".deps/redis/usr/bin/redis-server"
    redis_env = os.environ.copy()
    library = ROOT / ".deps/redis/usr/lib/x86_64-linux-gnu"
    redis_env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [str(library), redis_env.get("LD_LIBRARY_PATH")]))
    redis_procs, workers, control = [], [], []
    report = {
        "schema_version": 1, "status": "running", "run_id": run_id, "source": str(run),
        "lost_index": lost, "repair_worker": str(worker), "repair_worker_cpu": REPAIR_CPU,
        "helper_redis_coordinator_cpus": SERVICE_CPUS, "physical_hosts": 1, "logical_nodes": 40,
        "time_definition": "coordinator request end_to_end, excluding setup and verification",
        "input_preparation": "isolated read-only copies of experiment 001 healthy blocks",
    }

    def spawn(group, cpu, command, name, environment=None):
        with (logs / name).open("xb") as stream:
            child = subprocess.Popen(["taskset", "-c", cpu, *map(str, command)],
                                     stdout=stream, stderr=subprocess.STDOUT, env=environment,
                                     cwd=work, start_new_session=True)
        group.append(child)
        return child

    try:
        LOCAL.write_json(work / "verification.json", report)
        report["binary_sha256"] = {str(path): LOCAL.file_hash(path)
                                   for path in {coordinator, helper, worker, redis}}
        ports = LOCAL.free_ports(40)
        # Keep recovered output for independent checks. Helper links and empty
        # Redis working directories are disposable once every child has exited.
        with tempfile.TemporaryDirectory(prefix="scratch_", dir=work) as scratch:
            scratch = Path(scratch)
            data = scratch / "data"
            data.mkdir()
            try:
                manifest, request = _stage(run, data, lost, run_id, timeout)
                target = request["target_node"]
                (data / target).rename(work / target)
                config = json.loads((run / "config.json").read_text())
                _require(len(config["nodes"]) == 40 and config["max_inflight"] == 1
                         and config["worker_threads"] == 2, "unexpected baseline configuration")
                config.update(run_id=run_id, metrics_dir=str(metrics), data_ttl_seconds=max(600, 2 * timeout))
                for i, node in enumerate(config["nodes"]):
                    name = node["id"]
                    _require(name == f"n{i:03}", "unexpected baseline node order")
                    node["redis"] = {"host": "127.0.0.1", "port": ports[i], "password": ""}
                    node["data_dir"] = str((work if name == target else data) / name)
                    folder = scratch / name
                    folder.mkdir()
                    spawn(redis_procs, SERVICE_CPUS, [
                        redis, "--bind", "127.0.0.1", "--port", ports[i], "--dir", folder,
                        "--save", "", "--appendonly", "no", "--daemonize", "no", "--protected-mode", "yes",
                    ], f"redis_{name}.log", redis_env)
                config["control"] = config["nodes"][0]["redis"]
                LOCAL.write_json(work / "config.json", config)
                LOCAL.write_json(work / "manifest.json", manifest)
                LOCAL.write_json(work / "requests.json", [request])
                LOCAL.wait_until(lambda: all(LOCAL.redis_ping(port) for port in ports),
                                 redis_procs, 20, "Redis")
                _require(all(p.poll() is None for p in redis_procs), "an owned Redis failed to bind")
                for node in config["nodes"]:
                    name = node["id"]
                    is_target = name == target
                    spawn(workers, REPAIR_CPU if is_target else SERVICE_CPUS,
                          [worker if is_target else helper, "config.json", name],
                          f"worker_{name}.log", {**os.environ, **env} if is_target else None)
                LOCAL.wait_until(lambda: all(LOCAL.worker_ready(metrics / f"{n['id']}.jsonl")
                                             for n in config["nodes"]), workers, 30, "Workers")
                trial = spawn(control, SERVICE_CPUS, [
                    coordinator, "config.json", "manifest.json", "requests.json", "result.json",
                ], "coordinator.log")
                report["coordinator_returncode"] = trial.wait(timeout=timeout + 30)
                _require(trial.returncode == 0, "coordinator failed, see result.json and logs")
            finally:
                _stop(control)
                _stop(workers)
                _stop(redis_procs)
            report.update(_verify(work, run, work, manifest, request))
            _require(all(p.poll() is not None for p in redis_procs + workers + control),
                     "trial processes have not all stopped")
        report["status"] = "passed"
        return report
    except BaseException as error:
        report["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        report["error"] = repr(error)
        raise
    finally:
        processes = redis_procs + workers + control
        report["all_owned_processes_stopped"] = all(p.poll() is not None for p in processes)
        report["owned_process_exit_codes"] = [
            {"pid": p.pid, "program": Path(p.args[3]).name, "affinity": p.args[2], "returncode": p.poll()}
            for p in processes]
        report["elapsed_seconds_including_setup"] = time.monotonic() - started
        LOCAL.write_json(work / "verification.json", report)
