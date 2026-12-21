#!/usr/bin/env python3
"""Reproducible system acceptance checks, not a scheduling performance study."""
from pathlib import Path
import argparse
import json
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build")
    parser.add_argument("--quick", action="store_true", help="skip the eight full-size parameter cases")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    cases = []
    if not args.quick:
        for k in range(8, 37, 4):
            cases.append((f"clay_{k}_4", ["--k", str(k), "--stripes", "3",
                         "--lost-indices", f"0,{k-1},{k+3}", "--timeout", "600"]))
    cases.append(("colocated_concurrent", ["--k", "8", "--block-mib", "0.125",
                  "--nodes", "4", "--stripes", "3", "--lost-indices", "0,7,11", "--max-inflight", "2"]))
    for failure in ["missing-helper", "timeout", "memory"]:
        cases.append((failure, ["--k", "8", "--block-mib", "0.125", "--failure", failure]))
    summary = {"schema_version": 1, "purpose": "system acceptance correctness",
               "environment": "single physical host; real TCP and Redis virtual nodes",
               "cases": [], "status": "running"}
    start = time.monotonic()
    for name, extra in cases:
        print(f"Checking {name}", flush=True)
        command = [sys.executable, str(ROOT / "script/run_local.py"), "--build-dir", str(args.build_dir.resolve()),
                   "--work-dir", str(work / name), *extra]
        with (work / f"{name}.launcher.log").open("w") as output:
            process = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, cwd=ROOT)
        verification_path = work / name / "verification.json"
        verification = json.loads(verification_path.read_text()) if verification_path.exists() else {}
        passed = process.returncode == 0 and verification.get("status") == "passed"
        summary["cases"].append({"name": name, "passed": passed, "returncode": process.returncode,
            "verification": str(verification_path.relative_to(work)),
            "verified_repairs": sum(bool(c.get("bytes_equal")) for c in verification.get("checks", [])),
            "structured_failure_checks": sum(bool(c.get("structured_failure")) for c in verification.get("checks", [])),
            "all_owned_processes_stopped": verification.get("all_owned_processes_stopped", False),
            "command": command})
        (work / "acceptance.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(f"{name}: {'passed' if passed else 'FAILED'}", flush=True)
    summary["status"] = "passed" if all(c["passed"] for c in summary["cases"]) else "failed"
    summary["elapsed_seconds"] = time.monotonic() - start
    summary["verified_repairs"] = sum(c["verified_repairs"] for c in summary["cases"])
    summary["structured_failure_checks"] = sum(c["structured_failure_checks"] for c in summary["cases"])
    (work / "acceptance.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"status": summary["status"], "cases": len(cases),
                      "verified_repairs": summary["verified_repairs"],
                      "structured_failure_checks": summary["structured_failure_checks"]}), flush=True)
    return 0 if summary["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
