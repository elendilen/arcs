#!/usr/bin/env python3
"""Run the real Redis/Worker repair path on local virtual nodes.

This is a correctness launcher, not a multi-machine performance experiment.
Every node gets its own Redis TCP endpoint, worker process and data directory.
Only processes started by this invocation are stopped; existing services and
old run directories are never reset or removed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def write_json(path: Path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def file_hash(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def same_bytes(left: Path, right: Path):
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as a, right.open("rb") as b:
        while True:
            first, second = a.read(1024 * 1024), b.read(1024 * 1024)
            if first != second:
                return False
            if not first:
                return True


def redis_ping(port: int):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25) as stream:
            stream.sendall(b"*1\r\n$4\r\nPING\r\n")
            return stream.recv(64) == b"+PONG\r\n"
    except OSError:
        return False


def free_ports(count: int):
    # Hold all reservations together to avoid accidentally selecting the same
    # ephemeral port twice. Redis is started immediately after reservations end.
    sockets = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sockets.append(sock)
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def stop_process(process: subprocess.Popen, grace: float = 5):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def wait_until(predicate, processes, timeout: float, description: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        for process in processes:
            if process.poll() is not None:
                raise RuntimeError(f"process exited while waiting for {description}; inspect logs")
        time.sleep(0.05)
    raise TimeoutError(f"timed out waiting for {description}")


def worker_ready(path: Path):
    if not path.exists():
        return False
    for line in path.read_text().splitlines():
        try:
            if json.loads(line).get("event") == "worker_ready":
                return True
        except json.JSONDecodeError:
            continue  # A running recorder may still be writing the last line.
    return False


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k", type=int, choices=range(8, 37, 4), default=8)
    parser.add_argument("--block-mib", type=float,
                        help="default 8 MiB; 36+4 requires at least 32 MiB and defaults to 32")
    parser.add_argument("--stripes", type=int, default=1)
    parser.add_argument("--lost-indices", default="0",
                        help="one block index per stripe; one value repeats for all stripes")
    parser.add_argument("--nodes", type=int, help="logical node count; default k+4")
    parser.add_argument("--max-inflight", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=180,
                        help="repair timeout per request in seconds")
    parser.add_argument("--worker-threads", type=int, default=2)
    parser.add_argument("--worker-memory-mib", type=int,
                        help="admission budget: default 1024 MiB, or 4096 MiB for 36+4")
    parser.add_argument("--memory-mib", type=int,
                        help="preparation/coordinator budget: default 2048 MiB, or 8192 MiB for 36+4")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build")
    parser.add_argument("--failure", choices=["none", "missing-helper", "timeout", "memory"],
                        default="none", help="explicit negative-path correctness check")
    args = parser.parse_args()
    # Larger Clay alpha requires a larger aligned block and admission budget.
    # Keep all prior k<=32 defaults while making the newly supported k=36 usable.
    if args.block_mib is None:
        args.block_mib = 32 if args.k == 36 else 8
    if args.worker_memory_mib is None:
        args.worker_memory_mib = 4096 if args.k == 36 else 1024
    if args.memory_mib is None:
        args.memory_mib = 8192 if args.k == 36 else 2048
    args.nodes = args.k + 4 if args.nodes is None else args.nodes
    if not math.isfinite(args.block_mib) or not math.isfinite(args.timeout):
        parser.error("block size and timeout must be finite")
    args.block_bytes = int(args.block_mib * 2**20)
    if (not 1 <= args.stripes <= 64 or args.nodes < 1 or args.nodes > 128 or
            args.block_bytes <= 0 or args.max_inflight < 1 or args.timeout <= 0 or
            args.worker_threads < 2 or args.worker_memory_mib < 1 or args.memory_mib < 1):
        parser.error("invalid positive size/count/timeout, or worker threads below two")
    try:
        args.lost = [int(value) for value in args.lost_indices.split(",")]
    except ValueError:
        parser.error("lost-indices must contain comma-separated integers")
    if len(args.lost) == 1:
        args.lost *= args.stripes
    if len(args.lost) != args.stripes or any(not 0 <= v < args.k + 4 for v in args.lost):
        parser.error("provide one legal missing-block index per stripe")
    if args.failure == "timeout" and args.nodes < 2:
        parser.error("timeout injection needs at least two logical nodes")
    args.work_dir = args.work_dir.resolve()
    args.build_dir = args.build_dir.resolve()
    return args


def run(args):
    args.work_dir.mkdir(parents=True, exist_ok=False)
    work = args.work_dir
    logs = work / "logs"
    metrics = work / "metrics"
    validation = work / "validation"
    for folder in [logs, metrics, validation]:
        folder.mkdir()
    started = time.monotonic()
    report = {"schema_version": 1, "status": "running", "checks": [],
              "environment": "single-host virtual nodes; shared CPU, NIC and disks",
              "failure_injection": args.failure}
    processes, handles, workers = [], [], []
    config_path, manifest_path = work / "config.json", work / "manifest.json"
    requests_path, result_path = work / "requests.json", work / "result.json"

    def spawn(command, logfile, *, env=None):
        handle = logfile.open("wb")
        handles.append(handle)
        process = subprocess.Popen([str(value) for value in command], stdout=handle,
                                   stderr=subprocess.STDOUT, env=env, cwd=ROOT)
        processes.append(process)
        return process

    def command(command, logfile, *, timeout):
        process = spawn(command, logfile)
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_process(process)
            raise TimeoutError(f"command exceeded {timeout:g}s; inspect {logfile.name}")

    try:
        for name in ["coordinator", "data_worker", "clay_tool"]:
            if not (args.build_dir / name).is_file():
                raise RuntimeError(f"missing binary {name}; build ARCS first")
        local_redis = ROOT / ".deps/redis/usr/bin/redis-server"
        redis_server = str(local_redis) if local_redis.is_file() else shutil.which("redis-server")
        if not redis_server:
            raise RuntimeError("Redis unavailable; run script/bootstrap_redis.py first")
        env = os.environ.copy()
        if local_redis.is_file():
            library = ROOT / ".deps/redis/usr/lib/x86_64-linux-gnu"
            env["LD_LIBRARY_PATH"] = str(library) + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        ports = free_ports(args.nodes)
        run_id = "local_" + uuid.uuid4().hex[:16]
        nodes = []
        for index, port in enumerate(ports):
            node_id = f"n{index:03}"
            data_dir, redis_dir = work / "data" / node_id, work / "redis" / node_id
            data_dir.mkdir(parents=True)
            redis_dir.mkdir(parents=True)
            nodes.append({"id": node_id, "redis": {"host": "127.0.0.1", "port": port, "password": ""},
                          "data_dir": str(data_dir)})
            spawn([redis_server, "--bind", "127.0.0.1", "--port", port,
                   "--dir", redis_dir, "--save", "", "--appendonly", "no",
                   "--daemonize", "no", "--protected-mode", "yes"], logs / f"redis_{node_id}.log", env=env)
        redis_processes = list(processes)
        wait_until(lambda: all(redis_ping(port) for port in ports), redis_processes, 15, "Redis endpoints")
        config = {"schema_version": 1, "run_id": run_id, "name_space": "arcs",
                  "control": nodes[0]["redis"], "nodes": nodes,
                  "worker_threads": args.worker_threads, "worker_queue_limit": 128,
                  "worker_memory_bytes": args.worker_memory_mib * 2**20,
                  "max_inflight": args.max_inflight,
                  "memory_budget_bytes": args.memory_mib * 2**20,
                  "io_timeout_ms": 3000, "data_ttl_seconds": max(600, int(args.timeout * 2)),
                  "metrics_dir": str(metrics)}
        write_json(config_path, config)
        report.update({"run_id": run_id, "k": args.k, "m": 4,
                       "block_bytes": args.block_bytes, "logical_nodes": args.nodes,
                       "physical_hosts": 1, "stripes": args.stripes,
                       "max_inflight": args.max_inflight})
        write_json(work / "verification.json", report)
        if command([args.build_dir / "clay_tool", "generate", config_path, manifest_path,
                    args.k, args.stripes, args.block_bytes], logs / "generate.log",
                   timeout=max(180, args.timeout)) != 0:
            raise RuntimeError("data generation failed; inspect logs/generate.log")
        manifest = json.loads(manifest_path.read_text())
        node_by_id = {node["id"]: node for node in nodes}
        requests, backups = [], []
        for index, (stripe, missing) in enumerate(zip(manifest["stripes"], args.lost)):
            block = next(block for block in stripe["blocks"] if block["index"] == missing)
            node = node_by_id[block["node_id"]]
            source = Path(node["data_dir"]) / block["key"]
            backup = validation / f"repair_{index:03}.original"
            source.rename(backup)
            if source.exists() or file_hash(backup) != block["sha256"]:
                raise RuntimeError("missing-block injection or original SHA256 verification failed")
            request = {"id": f"repair_{index:03}", "stripe_id": stripe["id"],
                       "lost_index": missing, "target_node": node["id"],
                       "output_key": f"{run_id}__repair_{index:03}__recovered",
                       "timeout_ms": max(1, int(args.timeout * 1000))}
            requests.append(request)
            backups.append((request, block, source, backup))
        if args.failure == "missing-helper":
            stripe = manifest["stripes"][0]
            helper = next(block for block in stripe["blocks"] if block["index"] != args.lost[0])
            path = Path(node_by_id[helper["node_id"]]["data_dir"]) / helper["key"]
            path.rename(validation / "unavailable_helper.original")
            report["unavailable_helper"] = {"node": helper["node_id"], "index": helper["index"]}
        if args.failure == "memory":
            config["memory_budget_bytes"] = 1
            write_json(config_path, config)
        if args.failure == "timeout":
            requests[0]["timeout_ms"] = 1000
        write_json(requests_path, requests)
        for node in nodes:
            worker = spawn([args.build_dir / "data_worker", config_path, node["id"]],
                           logs / f"worker_{node['id']}.log")
            workers.append(worker)
        wait_until(lambda: all(worker_ready(metrics / f"{node['id']}.jsonl") for node in nodes),
                   workers, 20, "Worker readiness")
        if args.failure == "timeout":
            helper = next(block for block in manifest["stripes"][0]["blocks"]
                          if block["index"] != args.lost[0] and block["node_id"] != requests[0]["target_node"])
            node_index = next(i for i, node in enumerate(nodes) if node["id"] == helper["node_id"])
            stop_process(workers[node_index])
            report["stopped_helper_node"] = helper["node_id"]
        repair_start = time.monotonic()
        returncode = command([args.build_dir / "coordinator", config_path, manifest_path,
                              requests_path, result_path], logs / "coordinator.log",
                             timeout=args.timeout * args.stripes + 30)
        report["coordinator_returncode"] = returncode
        report["coordinator_wall_seconds"] = time.monotonic() - repair_start
        if not result_path.exists():
            raise RuntimeError("coordinator did not preserve a result document")
        result = json.loads(result_path.read_text())
        by_id = {row["request_id"]: row for row in result["requests"]}
        if args.failure != "none":
            expected = by_id[requests[0]["id"]]
            if returncode == 0 or expected["status"] != "failed" or not expected.get("error"):
                raise RuntimeError("negative-path check did not produce a structured failure")
            report["checks"].append({"request_id": requests[0]["id"], "expected_failure": True,
                                     "structured_failure": True, "error": expected["error"]})
        else:
            if returncode != 0:
                raise RuntimeError("coordinator reported failure; inspect result.json and logs")
            for request, block, source, backup in backups:
                row = by_id[request["id"]]
                target = Path(node_by_id[request["target_node"]]["data_dir"]) / request["output_key"]
                actual = file_hash(target)
                check = {"request_id": request["id"], "lost_index": request["lost_index"],
                         "source_missing": not source.exists(), "bytes_equal": same_bytes(backup, target),
                         "expected_sha256": block["sha256"], "actual_sha256": actual,
                         "helper_count": row["helper_count"], "helper_bytes": row["helper_bytes"],
                         "reported_status": row["status"]}
                report["checks"].append(check)
                if not (check["source_missing"] and check["bytes_equal"] and actual == block["sha256"] and
                        row["actual_sha256"] == actual and row["status"] == "success" and
                        row["helper_count"] == args.k + 3 and
                        row["helper_bytes"] == (args.k + 3) * args.block_bytes // 4):
                    raise RuntimeError(f"independent verification failed: {request['id']}")
        report["status"] = "passed"
        return 0
    except Exception as error:
        report["status"] = "failed"
        report["error"] = str(error)
        return 1
    finally:
        # Workers stop before Redis. No global kill or database reset is used.
        for process in reversed(processes):
            stop_process(process)
        for handle in handles:
            handle.close()
        report["elapsed_seconds"] = time.monotonic() - started
        report["all_owned_processes_stopped"] = all(p.poll() is not None for p in processes)
        report["owned_process_exit_codes"] = [
            {"pid": process.pid, "program": Path(process.args[0]).name,
             "returncode": process.poll()} for process in processes]
        write_json(work / "verification.json", report)
        print(json.dumps({"status": report["status"], "work_dir": str(work),
                          "checks": len(report["checks"]), "error": report.get("error", "")}, ensure_ascii=False), flush=True)


def main():
    args = parse_args()
    try:
        return run(args)
    except FileExistsError:
        print("work-dir already exists; choose a fresh directory", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
