"""Synthetic schedules only. No model, repair or network code is executed."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze as a

SELECTION = {"common": "guided",
             "selected": {"0_idle": "static", "0_busy": "guided",
                          "39_idle": "static", "39_busy": "guided"},
             "replay": {"0_idle": ["b16"], "0_busy": [], "39_idle": [], "39_busy": []}}


def synthetic_rows():
    for g in sorted(a.expected_groups(SELECTION)):
        for r in range(1, a.REPEATS[g.stage]+1):
            online_key = f"{g.stage}_{g.k}_{g.lost}_{g.p}_{g.load}_{g.policy}_{r}"
            key = online_key + ("_replay" if g.replay else "")
            # Planted screen: static wins in idle, guided under interference.
            base = {"static": 1 if g.load == "idle" else 1.4, "guided": 1.045,
                    "serial": 3.7}.get(g.policy, 1.13)
            v = (1 + .017*(r-2)) * base * 21 / (g.p**.76)
            if g.replay:
                v *= .83 if g.policy == "b16" and g.load == "idle" and g.lost == 0 else 1+.02*(r-2)
            row = dict(g._asdict(), round=r, id=key+"__a01", key=key, status="passed",
                       decode_s=v, cpus=list(range(8, 8+g.p)))
            if g.stage == "network":
                row["total_s"] = v+4
            if g.replay:
                row["online_id"] = online_key+"__a01"
            yield row


def fixture(root):
    rows = list(synthetic_rows())
    (root / "trials.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
    (root / "selection.json").write_text(json.dumps(SELECTION))


class AnalysisTests(unittest.TestCase):
    def test_coverage_and_screen_only_selection(self):
        rows = list(synthetic_rows())
        self.assertEqual(sum(r["stage"] == "check" for r in rows), 11)
        self.assertEqual(sum(r["stage"] == "screen" for r in rows), 219)
        index = a.index_trials(rows)
        audit = a.freeze_check(index)
        a.compare_freeze(SELECTION, audit)
        wrong = dict(SELECTION, common="static")
        with self.assertRaises(ValueError):
            a.compare_freeze(wrong, audit)
        self.assertEqual([r["planes_per_1024_batch"] for r in a.width_table(index)], [4,16,64,256])

    def test_retries_are_preserved_not_counted_as_extra_samples(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            fixture(root)
            interrupted = dict(next(synthetic_rows()), status="interrupted", id="first_interrupted")
            with (root/"trials.jsonl").open("a") as stream:
                stream.write(json.dumps(interrupted)+"\n")
            report = a.analyze(root, root/"out", plots=False, verify_raw=False)
            self.assertEqual(report["status"], "complete")
            self.assertEqual(report["nonpassing_ids"], ["first_interrupted"])
            self.assertEqual(report["attempts"], report["passed"]+1)
            self.assertEqual(len(report["policy_gate"]), 4)
            self.assertTrue(all(not row["policy_gate"] for row in report["policy_gate"]))

    def test_missing_or_partial_last_record(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            (root / "trials.jsonl").write_text(json.dumps(next(synthetic_rows()))+'\n{"key":"')
            report = a.analyze(root, root/"out", plots=False, verify_raw=False)
            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["missing"], 229)
            self.assertTrue(report["pending_line"])
            self.assertEqual(report["policy_gate"], [])

    def test_duplicate_and_nonfinite_passes_rejected(self):
        row = next(synthetic_rows())
        with self.assertRaises(ValueError):
            a.index_trials([row, dict(row, id="repeat")])
        with self.assertRaises(ValueError):
            a.index_trials([dict(row, decode_s=float("nan"))])

    def test_replay_cannot_use_another_schedule_or_core_set(self):
        rows = list(synthetic_rows())
        replay = next(row for row in rows if row["replay"])
        replay["schedule_sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "wrong replay source"):
            a.index_trials(rows)
        replay.pop("schedule_sha256")
        replay["cpus"] = list(range(replay["p"]))
        with self.assertRaisesRegex(ValueError, "mismatched core"):
            a.index_trials(rows)

    def test_calibration_is_independent_and_recomputed(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            fixture(root)
            directory = root / "calibration"
            directory.mkdir()
            rows = [dict(stage="calibration", id=f"r{i}_{quiet}", status="passed",
                         k=36, lost=0, p=8, load="idle", policy="b1", replay=False, round=i,
                         quiet=quiet, decode_s=10 if quiet else 11, cpus=list(range(8)),
                         source_missing=True, expected_sha256="x", actual_sha256="x", bytes_equal=True)
                    for i in range(1, 5) for quiet in (True, False)]
            (directory/"trials.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
            summary = a.read_calibration(directory)
            self.assertEqual(summary["status"], "partial")
            (directory/"summary.json").write_text(json.dumps(summary))
            report = a.analyze(root, root/"out", plots=False, verify_raw=False)
            self.assertEqual(report["calibration"]["status"], "complete")
            self.assertAlmostEqual(report["calibration"]["median_overhead_pct"], 10)
            self.assertEqual(report["passed"], len(list(synthetic_rows())))
            (directory/"summary.json").write_text(json.dumps(dict(summary, median_overhead_pct=2)))
            with self.assertRaisesRegex(ValueError, "calibration summary"):
                a.read_calibration(directory)

    def test_paired_gains_include_reversals_and_zero_case(self):
        index = a.index_trials(list(synthetic_rows()))
        base = a.Group("network", 36, 0, 8, "idle", "guided")
        chosen = base.replace_policy("static")
        for r, (x,y) in enumerate(zip([10,10,20,30,40], [9,6,18,33,39]),1):
            index[base][r]["total_s"], index[chosen][r]["total_s"] = x,y
        _, summaries = a.comparisons(index, SELECTION)
        gate = [r for r in summaries if r["policy_gate"] is not None]
        target = next(g for g in gate if g["lost"] == 0 and g["load"] == "idle")
        self.assertEqual(target["median_saved_pct"], 10)
        self.assertEqual(target["faster"], 4)
        self.assertTrue(target["policy_gate"])
        self.assertTrue(all(g["median_saved_pct"] == 0 and g["faster"] == 0
                            for g in gate if g["load"] == "busy"))
        self.assertFalse(a.reaches_threshold([12,12,12,-1,-1],5,4))
        self.assertFalse(a.reaches_threshold([9,9,9,10,11],5,4))

    def test_missing_pair_not_matched_to_another_round(self):
        index = a.index_trials(list(synthetic_rows()))
        del index[a.Group("network", 36, 0, 8, "idle", "guided")][2]
        del index[a.Group("network", 36, 0, 8, "idle", "static")][3]
        pairs, summaries = a.comparisons(index, SELECTION)
        def match(r):
            return (r["kind"], r["stage"], r["lost"], r["load"]) == ("policy_choice","network",0,"idle")
        self.assertEqual([p["round"] for p in pairs if match(p)], [1,4,5])
        self.assertIsNone(next(s for s in summaries if match(s))["policy_gate"])


if __name__ == "__main__":
    unittest.main()
