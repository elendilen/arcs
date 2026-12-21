#!/usr/bin/env python3
"""Audit experiment 004 and summarize paired trials without starting any workload.

Reads trials.jsonl, including unsuccessful attempts. By default an unfinished
matrix produces an explicitly partial report. Use --require-complete for release.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median
from typing import NamedTuple

EXP = Path(__file__).resolve().parents[1]
SCENARIOS = ((0, "idle"), (0, "busy"), (39, "idle"), (39, "busy"))
WIDTHS = (24, 28, 32, 36)
PROCESSES = (1, 4, 8, 16)
DYNAMIC = ("b1", "b16", "b256", "guided")
RULES = ("static", *DYNAMIC, "adaptive")
REPEATS = {"check": 1, "screen": 3, "confirm": 5, "network": 5}
METRICS = ("decode_s", "total_s", "engine_s", "loop_s", "claim_max_s", "tail_s", "batches",
           "decision_s", "fork_and_setup_s", "reap_s", "merge_s", "record_and_check_s",
           "child_cpu_s", "parent_peak_kib", "fetch_s", "write_s", "sync_s")


class Group(NamedTuple):
    stage: str
    k: int
    lost: int
    p: int
    load: str
    policy: str
    replay: bool = False

    @property
    def time_key(self):
        return "total_s" if self.stage == "network" else "decode_s"

    def replace_policy(self, policy, replay=False):
        return self._replace(policy=policy, replay=replay)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def expected_groups(selection):
    """Reconstruct the approved set independently, including overlapping cells once."""
    groups = set()
    for k in WIDTHS[:-1]:
        groups.add(Group("check", k, 0, 8, "idle", "static"))
        for rule in ("static", "b1", f"b{4 ** (k // 4) // 1024}"):
            groups.add(Group("screen", k, 0, 8, "idle", rule))
    for lost in (0, 39):
        for p, rule, replay in ((1, "serial", False), (1, "static", False),
                                (8, "b1", False), (8, "b1", True)):
            groups.add(Group("check", 36, lost, p, "idle", rule, replay))
    for p in PROCESSES:
        for rule in ("static", *DYNAMIC):
            cell = Group("screen", 36, 0, p, "idle", rule)
            groups.add(cell)
            if rule == "b1" or (p > 1 and rule in DYNAMIC):
                groups.add(cell._replace(replay=True))
    for lost, load in SCENARIOS:
        for rule in RULES:
            cell = Group("screen", 36, lost, 8, load, rule)
            groups.add(cell)
            if rule in DYNAMIC:
                groups.add(cell._replace(replay=True))
        if selection is None:
            continue
        key = f"{lost}_{load}"
        chosen = {selection["common"], selection["selected"][key]}
        replayed = set(selection["replay"][key])
        check(chosen <= set(RULES) and replayed <= set(DYNAMIC), "unknown frozen policy")
        for rule in chosen:
            groups.add(Group("confirm", 36, lost, 8, load, rule))
        groups.add(Group("network", 36, lost, 1, load, "serial"))
        for rule in chosen | replayed | {"b1"}:
            cell = Group("network", 36, lost, 8, load, rule)
            groups.add(cell)
            if rule in replayed:
                groups.add(cell._replace(replay=True))
    return groups


def load_records(path):
    data = path.read_bytes() if path.is_file() else b""
    lines = data.splitlines(keepends=True)
    # A writer may be between writes. Never silently skip a complete bad line.
    pending = bool(lines and not lines[-1].endswith(b"\n"))
    if pending:
        lines.pop()
    rows = [json.loads(line) for line in lines]
    return rows, pending, hashlib.sha256(data).hexdigest()


def index_trials(rows):
    index = defaultdict(dict)
    ids = set()
    keys = {}
    for row in rows:
        ident = row["id"]
        check(ident not in ids, f"duplicate attempt id: {ident}")
        ids.add(ident)
        check(row["status"] in ("passed", "failed", "interrupted"), f"bad status: {ident}")
        if row["status"] != "passed":
            continue
        g = Group(*(row[name] for name in Group._fields))
        r = row["round"]
        check(g.stage in REPEATS and type(r) is int and 1 <= r <= REPEATS[g.stage],
              f"invalid stage or round: {ident}")
        check(type(g.replay) is bool, f"invalid replay flag: {ident}")
        check(r not in index[g] and row["key"] not in keys, f"duplicate passing trial: {ident}")
        keys[row["key"]] = ident
        for field in METRICS:
            value = row.get(field)
            if field == g.time_key or field == "decode_s":
                check(value is not None and value > 0, f"missing or zero {field}: {ident}")
            if value is not None:
                check(math.isfinite(value) and value >= 0, f"invalid {field}: {ident}")
        if g.stage == "network":
            check(row["decode_s"] <= row["total_s"], f"decode exceeds request time: {ident}")
        if g.policy.startswith("b") and g.policy[1:].isdigit() and row.get("batches") is not None:
            expected = math.ceil(4 ** (g.k // 4) / int(g.policy[1:]))
            check(row["batches"] == expected, f"incorrect batch count: {ident}")
        index[g][r] = row
    assignments = {}
    for g, rounds in index.items():
        for r, row in rounds.items():
            cpus = row["cpus"]
            cell = g.stage, g.k, g.lost, g.p, g.load, r
            check(len(set(cpus)) == len(cpus) == g.p and assignments.setdefault(cell, cpus) == cpus,
                  f"mismatched core set: {row['id']}")
            if g.replay:
                online = index.get(g._replace(replay=False), {}).get(r)
                check(online and row["online_id"] == online["id"]
                      and row.get("schedule_sha256") == online.get("schedule_sha256"),
                      f"wrong replay source: {row['id']}")
    return dict(index)


def audit_raw(results, index):
    """Check source evidence, including each replay schedule and coordinator wall time."""
    counts = Counter()
    references = {}
    for g, rounds in index.items():
        for row in rounds.values():
            ident = row["id"]
            check(Path(ident).name == ident, "attempt id is not a basename")
            raw = results / "raw" / ident
            digest = row["expected_sha256"]
            check(row["bytes_equal"] and row["source_missing"] and len(digest) == 64
                  and row["actual_sha256"] == digest == references.setdefault((g.k, g.lost), digest)
                  and row["helper_count"] == g.k+3 and row["helper_bytes"] == (g.k+3)*2**23,
                  f"inconsistent legal input or output evidence: {ident}")
            if g.stage == "network":
                v = json.loads((raw / "verification.json").read_text())
                result = json.loads((raw / "result.json").read_text())
                request, = result["requests"]
                check(v["status"] == "passed" and v["all_owned_processes_stopped"]
                      and v["run_id"] == result["run_id"] and v["lost_index"] == g.lost
                      and v["source_missing"] and v["bytes_equal"]
                      and v["actual_sha256"] == request["actual_sha256"] == digest
                      and request["timings_ms"]["end_to_end"]/1000 == row["total_s"]
                      and request["worker_timings"]["decode"]/1000 == row["decode_s"]
                      and v["read_operations"] == 39*2**18 and request["status"] == "success",
                      f"network verification mismatch: {ident}")
                counts["network"] += 1
                if v.get("storage_read_bytes") is not None:
                    counts["storage_observations"] += 1
                    counts["storage_read_bytes"] += v["storage_read_bytes"]
                if g.policy == "serial":
                    continue
            d = json.loads((raw / "decode.json").read_text())
            check(d["k"] == g.k and d["lost"] == g.lost and d["helper_bytes"] == row["helper_bytes"]
                  and d["decode_s"] == row.get("engine_s", row["decode_s"]),
                  f"decoder metadata mismatch: {ident}")
            if g.stage != "network":
                check(d["bytes_equal"] and d["source_missing"] and d["actual_sha256"] == digest,
                      f"offline verification mismatch: {ident}")
                counts["offline"] += 1
            if g.policy == "serial":
                continue
            workers = d["workers"]
            planes = 4 ** (g.k // 4)
            check(d["replay"] == g.replay and d["actual_policy"] == row["actual_policy"]
                  and [w["core"] for w in workers] == row["cpus"]
                  and sum(w["planes"] for w in workers) == planes == d["planes"]
                  and sum(w["batches"] for w in workers) == row["batches"]
                  and max(w["claim_s"] for w in workers) == row["claim_max_s"]
                  and max(w["end_s"] for w in workers) == row["loop_s"]
                  and hashlib.sha256((raw / "schedule.bin").read_bytes()).hexdigest()
                  == row["schedule_sha256"], f"schedule mismatch: {ident}")
            if g.stage == "check":
                check(d["checked_unique_outputs"] == planes*4, f"missing output coverage: {ident}")
                counts["coverage_checks"] += 1
            counts["schedules"] += 1
            counts["replayed_schedules"] += int(g.replay)
    return dict(counts)


def read_calibration(directory):
    """Keep the optional instrumentation check outside all performance samples."""
    path = directory / "trials.jsonl"
    if not path.exists():
        return None
    rows, pending, digest = load_records(path)
    passed = {}
    for row in rows:
        if row["status"] != "passed":
            continue
        key = row["round"], row["quiet"]
        check(key not in passed and row["round"] in range(1, 5) and type(row["quiet"]) is bool
              and row["stage"] == "calibration" and row["k"] == 36 and row["lost"] == 0
              and row["p"] == 8 and row["load"] == "idle" and row["policy"] == "b1"
              and not row["replay"] and row["bytes_equal"] and row["source_missing"]
              and row["expected_sha256"] == row["actual_sha256"] and row["decode_s"] > 0,
              f"bad calibration: {row['id']}")
        passed[key] = row
    pairs = []
    for n in range(1, 5):
        on, off = passed.get((n, False)), passed.get((n, True))
        if not (on and off):
            continue
        check(on["cpus"] == off["cpus"], "calibration core mismatch")
        pct = 100 * (on["decode_s"] / off["decode_s"] - 1)
        pairs.append({"round": n, "observed": on["id"], "quiet": off["id"],
                      "observed_s": on["decode_s"], "quiet_s": off["decode_s"],
                      "overhead_pct": pct})
    summary = directory / "summary.json"
    complete = len(pairs) == 4 and summary.is_file() and not pending
    pct = median(r["overhead_pct"] for r in pairs) if pairs else None
    if complete:
        source = json.loads(summary.read_text())
        check(source["pairs"] == pairs and source["median_overhead_pct"] == pct,
              "calibration summary is inconsistent with recorded observations")
    return {"status": "complete" if complete else "partial", "attempts": len(rows),
            "passed": len(passed), "nonpassing_ids": [r["id"] for r in rows if r["status"] != "passed"],
            "pairs": pairs, "median_overhead_pct": pct, "trials_sha256": digest}


def rows_for(index, group):
    return [row for _, row in sorted(index.get(group, {}).items())]


def timings(index, group):
    return [row[group.time_key] for row in rows_for(index, group)]


def savings(base, candidate):
    # Subtract first to retain the exact threshold for simple cases such as 10 s -> 9 s.
    return 100 * (base - candidate) / base


def reaches_threshold(values, rounds, wins):
    return (len(values) == rounds and median(values) >= 10 - 1e-10
            and sum(v > 0 for v in values) >= wins)


def freeze_check(index):
    """Recompute policy choices from screen alone, never from held-out timings."""
    scores = {policy: [] for policy in RULES}
    selected, replay, screen_medians = {}, {}, {}
    for lost, load in SCENARIOS:
        key = f"{lost}_{load}"
        cell = Group("screen", 36, lost, 8, load, "static")
        times = {rule: median(timings(index, cell.replace_policy(rule))) for rule in RULES}
        screen_medians[key] = times
        selected[key] = min(RULES, key=lambda x: (times[x], x))
        replay[key] = []
        for rule in RULES:
            scores[rule].append(times[rule] / min(times.values()))
            if rule in DYNAMIC:
                online = timings(index, cell.replace_policy(rule))
                direct = timings(index, cell.replace_policy(rule, True))
                gains = [savings(x, y) for x, y in zip(online, direct, strict=True)]
                if reaches_threshold(gains, 3, 2):
                    replay[key].append(rule)
    averages = {rule: mean(vals) for rule, vals in scores.items()}
    return {"common": min(RULES, key=lambda x: (averages[x], x)), "selected": selected,
            "replay": replay, "relative_scores": averages, "decode_medians_s": screen_medians}


def compare_freeze(recorded, audit):
    for field in ("common", "selected"):
        check(audit[field] == recorded[field], f"incorrect frozen field: {field}")
    ordered = lambda x: {k: sorted(v) for k, v in x["replay"].items()}
    check(ordered(recorded) == ordered(audit), "incorrect replay selection")
    if "scores" in recorded:
        check(recorded["scores"] == audit["relative_scores"], "frozen scores differ")
    if "median_decode_s" in recorded:
        check(recorded["median_decode_s"] == audit["decode_medians_s"], "frozen medians differ")


def summarize_groups(index):
    groups = []
    for group in sorted(index):
        rows = rows_for(index, group)
        values = timings(index, group)
        selected = Counter(r.get("actual_policy") or group.policy for r in rows)
        stats = {**group._asdict(), "rounds": len(rows), "expected_rounds": REPEATS[group.stage],
                 "time_key": group.time_key, "median_s": median(values),
                 "min_s": min(values), "max_s": max(values),
                 "actual_policies": json.dumps(selected, sort_keys=True)}
        for name in METRICS:
            observed = [r[name] for r in rows if r.get(name) is not None]
            stats[f"median_{name}"] = median(observed) if observed else None
        groups.append(stats)
    return groups


def comparisons(index, selection):
    """Produce matched comparisons. No pairing by run order or best-of-round."""
    pairs, summaries = [], []

    def add(kind, base, target):
        left, right = index.get(base, {}), index.get(target, {})
        rounds = sorted(left.keys() & right.keys())
        if not rounds:
            return
        desc = dict(kind=kind, stage=base.stage, k=base.k, lost=base.lost, load=base.load,
                    p=target.p, base_p=base.p, base_policy=base.policy, target_policy=target.policy,
                    target_replay=target.replay, same_policy_and_mode=base == target,
                    time_key=base.time_key)
        records = []
        for r in rounds:
            x, y = left[r][base.time_key], right[r][target.time_key]
            rec = {**desc, "round": r, "base_id": left[r]["id"], "target_id": right[r]["id"],
                   "base_s": x, "target_s": y, "saved_s": x-y, "saved_pct": savings(x, y)}
            for key in ("decode_s", "loop_s"):
                if left[r].get(key) and right[r].get(key):
                    rec[key[:-2]+"_saved_pct"] = savings(left[r][key], right[r][key])
            records.append(rec)
        pairs.extend(records)
        pct = [r["saved_pct"] for r in records]
        seconds = [r["saved_s"] for r in records]
        complete = len(rounds) == REPEATS[base.stage]
        # Only the frozen, paired category can satisfy the proposed research gate.
        gate = None
        if complete and kind == "policy_choice" and base.stage == "network":
            gate = reaches_threshold(pct, 5, 4)
        components = {f"median_{key}": median(rec[key] for rec in records)
                      for key in ("decode_saved_pct", "loop_saved_pct")
                      if all(key in rec for rec in records)}
        summaries.append({**desc, "rounds": len(rounds), "complete": complete,
                          "faster": sum(p > 0 for p in pct), "median_saved_s": median(seconds),
                          "min_saved_s": min(seconds), "max_saved_s": max(seconds),
                          "median_saved_pct": median(pct), "min_saved_pct": min(pct),
                          "max_saved_pct": max(pct), "policy_gate": gate, **components})

    for g in sorted(index):
        if g.replay and g.stage in ("screen", "network"):
            add("replay", g._replace(replay=False), g)
        if g.stage == "screen" and not g.replay and g.policy != "static":
            add("vs_static", g.replace_policy("static"), g)
            if g.policy != "b1":
                add("vs_single_plane", g.replace_policy("b1"), g)
    if selection:
        for lost, load in SCENARIOS:
            key = f"{lost}_{load}"
            for stage in ("confirm", "network"):
                common = Group(stage, 36, lost, 8, load, selection["common"])
                chosen = common.replace_policy(selection["selected"][key])
                add("policy_choice", common, chosen)
                if stage == "network":
                    add("parallel_vs_serial", common._replace(p=1, policy="serial"), common)
                    add("common_vs_single_plane", common.replace_policy("b1"), common)
    return pairs, summaries


def width_table(index):
    rows = []
    for k in WIDTHS:
        planes = 4 ** (k//4)
        batch = planes // 1024
        row = {"k": k, "alpha": planes * 4, "planes": planes, "planes_per_1024_batch": batch}
        for label, rule in (("static", "static"), ("single", "b1"), ("fixed_1024", f"b{batch}")):
            data = timings(index, Group("screen", k, 0, 8, "idle", rule))
            row[f"{label}_n"] = len(data)
            row[f"{label}_s"] = median(data) if data else None
        rows.append(row)
    return rows


def write_csv(path, rows):
    if not rows:
        fields = {"failed_attempts": ["id", "key", "status", "error"],
                  "missing": [*Group._fields, "round"]}.get(path.stem, [])
        path.write_text(",".join(fields)+"\n" if fields else "")
        return
    with path.open("w", newline="") as stream:
        fields = dict.fromkeys(k for r in rows for k in r)
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict))
                             else v for k, v in row.items()})


def analyze(results, output, plots=True, verify_raw=True):
    rows, pending, digest = load_records(results / "trials.jsonl")
    index = index_trials(rows)
    raw_checks = audit_raw(results, index) if verify_raw else None
    freeze_file = results / "selection.json"
    selected = json.loads(freeze_file.read_text()) if freeze_file.is_file() else None
    schedule = expected_groups(selected)
    extra = set(index) - schedule
    check(not extra, f"trials outside matrix: {sorted(extra)}")
    missing = [{**g._asdict(), "round": r} for g in sorted(schedule)
               for r in range(1, REPEATS[g.stage]+1) if r not in index.get(g, {})]
    audit = None
    if not any(r["stage"] == "screen" for r in missing):
        audit = freeze_check(index)
        if selected:
            compare_freeze(selected, audit)
    elif selected:
        raise ValueError("selection recorded before screening finished")

    groups = summarize_groups(index)
    pairs, paired = comparisons(index, selected)
    output.mkdir(parents=True, exist_ok=True)
    failures = [r for r in rows if r["status"] != "passed"]
    for name, data in (("trials", rows), ("failed_attempts", failures), ("groups", groups),
                       ("pairs", pairs), ("paired_summary", paired), ("widths", width_table(index)),
                       ("missing", missing)):
        write_csv(output / f"{name}.csv", data)
    counts = {}
    for stage, repeats in REPEATS.items():
        relevant = [row for row in rows if row["stage"] == stage]
        expected = sum(repeats for g in schedule if g.stage == stage)
        counts[stage] = {"expected": expected or None, "attempts": len(relevant),
                         "status": dict(Counter(r["status"] for r in relevant))}
    complete = selected is not None and not missing and not pending
    gates = [s for s in paired if s["policy_gate"] is not None]
    report = {
        "status": "complete" if complete else "partial", "attempts": len(rows),
        "passed": sum(map(len, index.values())), "failed_or_interrupted": len(failures),
        "nonpassing_ids": [r["id"] for r in failures], "by_stage": counts,
        "missing": len(missing), "pending_line": pending, "trials_sha256": digest,
        "selection_sha256": hashlib.sha256(freeze_file.read_bytes()).hexdigest() if selected else None,
        "selection_audit": audit, "frozen_selection_verified": bool(selected and audit),
        "raw_checks": raw_checks,
        "calibration": read_calibration(results / "calibration"),
        "policy_gate_definition": "Network only, by scenario: median paired savings >=10%, "
                                  "strictly faster >=4 of 5 rounds. Same policy shares the same trial.",
        "policy_gate": gates,
        "rules_change_across_scenarios": len(set(selected["selected"].values())) > 1 if selected else None,
        "measurement": "Check excluded from comparisons. Decode and network wall times are separate. "
                       "saved_pct=100*(base_s-target_s)/base_s, paired by round. "
                       "Replay is a diagnostic, not a deployable policy. No per-process times summed.",
        "figures": []}
    if plots and index:
        from plot_comparisons import draw
        report["figures"] = draw(index, selected, pairs, output / "figures")
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                                   allow_nan=False) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=EXP / "results")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--no-plots", action="store_true")
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    report = analyze(args.results_dir, args.output_dir or args.results_dir / "analysis",
                     plots=not args.no_plots)
    print(json.dumps({k: report[k] for k in ("status", "by_stage", "missing", "figures")},
                     ensure_ascii=False, indent=2))
    if args.require_complete and report["status"] != "complete":
        raise SystemExit("incomplete experiment: see missing.csv and report.json")


if __name__ == "__main__":
    main()
