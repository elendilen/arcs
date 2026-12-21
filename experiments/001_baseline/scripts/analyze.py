#!/usr/bin/env python3
"""Summarize repair wall time from the verified baseline; never launch repairs.

Only the coordinator's end_to_end timing enters the total-time figure. Phase
attribution belongs to experiment 002 and is intentionally not imported here.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys


EXPERIMENT = Path(__file__).resolve().parents[1]
PROJECT = EXPERIMENT.parents[1]
SUPPORTED_WIDTHS = tuple(range(8, 37, 4))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_trials(results_dir, max_k=36, block_bytes=32 * 2**20):
    require(max_k in SUPPORTED_WIDTHS, "max_k must be one of 8,12,...,36")
    require(block_bytes > 0, "expected block size must be positive")
    widths = tuple(range(8, max_k + 1, 4))
    expected_count = len(widths) * 2 * 3
    selection_path = results_dir / "summary.json"
    selection = json.loads(selection_path.read_text())
    require(selection["status"] == "passed", "baseline selection is incomplete")
    require(selection["mode"] == "main", "pilot/smoke data cannot enter the baseline")
    require(len(selection["trials"]) == expected_count,
            f"expected exactly {expected_count} selected repairs")
    rows, seen = [], set()
    for entry in selection["trials"]:
        k, m = int(entry["k"]), int(entry["m"])
        lost, repeat = int(entry["lost_index"]), int(entry["repeat"])
        require(k in widths and m == 4 and lost in (0, k + 3), "unexpected coding/failure condition")
        require(repeat in (1, 2, 3), "unexpected replicate")
        key = (k, lost, repeat)
        require(key not in seen, f"duplicate selected repair: {key}")
        seen.add(key)
        require(entry["status"] == "passed" and entry.get("selected_run"), f"unverified selection: {entry['id']}")
        directory = (results_dir / entry["selected_run"]).resolve()
        relative = directory.relative_to(results_dir)
        require(relative.parts[0] == "runs", "selected repair must belong to results/runs")
        require(any(a["run_dir"] == entry["selected_run"] and a["status"] == "passed"
                    for a in entry["attempts"]), "selected attempt is not recorded as passed")
        result = json.loads((directory / "result.json").read_text())
        verification = json.loads((directory / "verification.json").read_text())
        require(verification["status"] == "passed", f"independent verification failed: {entry['id']}")
        require(len(result["requests"]) == 1 and len(verification["checks"]) == 1,
                "each selected run must contain one repair")
        request, check = result["requests"][0], verification["checks"][0]
        require(request["status"] == "success" and check["reported_status"] == "success",
                f"repair did not succeed: {entry['id']}")
        require(check["source_missing"] is True and check["bytes_equal"] is True,
                f"missing-input/output-byte checks failed: {entry['id']}")
        require(request["request_id"] == check["request_id"] and request["lost_index"] == check["lost_index"] == lost,
                "result and verification identify different requests")
        require(request["actual_sha256"] == request["expected_sha256"] == check["actual_sha256"] == check["expected_sha256"],
                "result and independent SHA-256 verification disagree")
        require(verification["k"] == k and verification["m"] == m and
                request["block_bytes"] == verification["block_bytes"] == entry["block_bytes"] == block_bytes,
                "coding parameters/block size differ from the approved baseline")
        require(request["alpha"] == 4**((k + m)//m), "alpha differs from the selected Clay shape")
        require(request["helper_count"] == check["helper_count"] == k + m - 1 and
                request["helper_bytes"] == check["helper_bytes"] == (k + m - 1) * block_bytes // m,
                "helper input is not exactly one quarter of each healthy block")
        total_s = float(request["timings_ms"]["end_to_end"]) / 1000
        require(math.isfinite(total_s) and total_s > 0, "invalid repair duration")
        rows.append({"trial_id": entry["id"], "k": k, "m": m, "n": k + m,
                     "alpha": request["alpha"], "lost_index": lost,
                     "position": "first_data" if lost == 0 else "last_parity",
                     "repeat": repeat, "block_bytes": request["block_bytes"],
                     "total_s": total_s, "run_dir": relative.as_posix(),
                     "result_sha256": sha256(directory / "result.json"),
                     "verification_sha256": sha256(directory / "verification.json")})
    expected = {(k, lost, repeat) for k in widths for lost in (0, k + 3) for repeat in (1, 2, 3)}
    require(seen == expected, "condition/replicate coverage differs from the approved baseline")
    return sorted(rows, key=lambda r: (r["k"], r["lost_index"], r["repeat"])), selection


def summarize(rows):
    groups = []
    for k in sorted({row["k"] for row in rows}):
        for lost in (0, k + 3):
            chosen = [r for r in rows if (r["k"], r["lost_index"]) == (k, lost)]
            durations = [r["total_s"] for r in chosen]
            first = chosen[0]
            groups.append({**{name: first[name] for name in ("k", "m", "n", "alpha", "lost_index", "position", "block_bytes")},
                           "repeats": len(chosen), "total_s": statistics.mean(durations),
                           "total_min_s": min(durations), "total_max_s": max(durations),
                           "total_stdev_s": statistics.stdev(durations)})
    return groups


def write_csv(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def configure_plotting():
    local = PROJECT / ".deps/plotting"
    if local.is_dir():
        sys.path.insert(0, str(local))
    cache = PROJECT / ".deps/matplotlib-cache"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache))
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager
    import matplotlib.pyplot as plt
    installed = {font.name for font in font_manager.fontManager.ttflist}
    font = next((font for font in ("Noto Sans CJK SC", "WenQuanYi Micro Hei", "Droid Sans Fallback") if font in installed), None)
    if font:
        plt.rcParams["font.family"] = [font, "DejaVu Sans"]
    plt.rcParams.update({"axes.unicode_minus": False, "pdf.fonttype": 42,
                         "ps.fonttype": 42, "font.size": 11,
                         "axes.spines.top": False, "axes.spines.right": False})
    return plt, bool(font)


def make_figure(groups, directory):
    plt, chinese = configure_plotting()
    directory.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(10.2, 5.5))
    widths = sorted({group["k"] for group in groups})
    block_sizes = {group["block_bytes"] for group in groups}
    require(len(block_sizes) == 1, "a figure cannot mix different block sizes")
    block_mib = next(iter(block_sizes)) / 2**20
    maximum = max(group["total_max_s"] for group in groups)
    for position, offset, color, label in (
        ("first_data", -.18, "#2979B8", "首个数据块 0" if chinese else "First data block 0"),
        ("last_parity", .18, "#E69F00", "最后一个校验块" if chinese else "Last parity block"),
    ):
        chosen = [group for group in groups if group["position"] == position]
        xs = [index + offset for index in range(len(widths))]
        means = [group["total_s"] for group in chosen]
        errors = [[group["total_s"] - group["total_min_s"] for group in chosen],
                  [group["total_max_s"] - group["total_s"] for group in chosen]]
        ax.bar(xs, means, width=.32, color=color, label=label,
               yerr=errors, capsize=3, error_kw={"linewidth": 1, "ecolor": "#37474F"})
        for x, group in zip(xs, chosen):
            ax.text(x, group["total_max_s"] + .018 * maximum,
                    f"{group['total_s']:.2f}", ha="center", va="bottom", fontsize=8.5)
    ax.set_xticks(range(len(widths)), [f"{k}+4" for k in widths])
    ax.set_xlabel("编码参数（数据块 + 校验块）" if chinese else "Coding parameters (data + parity)")
    ax.set_ylabel("修复总时间（秒）" if chinese else "Total repair time (s)")
    ax.set_ylim(0, maximum * 1.17)
    ax.set_title("ARCS baseline：单块修复总时间" if chinese else "ARCS baseline: total single-block repair time", pad=15)
    ax.legend(frameon=False, loc="upper left")
    ax.grid(axis="y", alpha=.18)
    ax.set_axisbelow(True)
    fig.text(.5, .025, f"每块 {block_mib:g} MiB；FIFO；单请求；每条件 3 次；误差线为最小至最大值；本机 TCP/Redis。" if chinese else
             f"{block_mib:g} MiB/block; FIFO; one request; 3 repeats; min–max error bars; same-host TCP/Redis.", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .07, 1, 1))
    paths = []
    for suffix in ("png", "pdf"):
        path = directory / f"repair_time.{suffix}"
        fig.savefig(path, dpi=180)
        paths.append(path.name)
    plt.close(fig)
    return {"files": paths, "chinese_font": chinese}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=EXPERIMENT / "results/block32_mib")
    parser.add_argument("--output-dir", type=Path,
                        help="default: selected results directory / analysis")
    parser.add_argument("--max-k", type=int, choices=SUPPORTED_WIDTHS, default=36)
    parser.add_argument("--block-mib", type=int, default=32)
    parser.add_argument("--no-plots", action="store_true")
    args = parser.parse_args()
    if args.block_mib <= 0:
        parser.error("block size must be positive")
    results_dir = args.results_dir.resolve()
    output_dir = args.output_dir.resolve() if args.output_dir else results_dir / "analysis"
    rows, selection = load_trials(results_dir, args.max_k, args.block_mib * 2**20)
    groups = summarize(rows)
    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / "trials.csv", rows)
    write_csv(output_dir / "summary.csv", groups)
    figure = make_figure(groups, output_dir / "figures") if not args.no_plots else None
    report = {"schema_version": 1, "experiment": "001_baseline", "status": "complete",
              "time_definition": "coordinator request.timings_ms.end_to_end / 1000; excludes data generation, process startup and post-repair verification",
              "valid_trials": len(rows), "conditions": len(groups), "repeats_per_condition": 3,
              "expected_max_k": args.max_k, "expected_block_bytes": args.block_mib * 2**20,
              "selection_file": os.path.relpath(results_dir / "summary.json", output_dir),
              "selection_sha256": sha256(results_dir / "summary.json"),
              "historical_selection_experiment": selection["experiment"],
              "attempts": sum(len(entry["attempts"]) for entry in selection["trials"]),
              "selected_outputs_have_recorded_byte_and_sha256_verification": True,
              "note": "Analysis of existing verified repairs only; no new repair runs or phase attribution.",
              "analyzer_sha256": sha256(Path(__file__)), "figure": figure}
    (output_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "valid_trials": len(rows),
                      "conditions": len(groups), "output_dir": str(output_dir)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
