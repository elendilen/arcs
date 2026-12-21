#!/usr/bin/env python3
"""Checks for ordering, preservation and cancellation without Redis or sockets."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("baseline_runner", Path(__file__).with_name("run.py"))
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class RunnerTests(unittest.TestCase):
    def test_archived_data_directory_uses_explicit_migration_mapping(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            RUNNER.atomic_json(root / "experiments/migration_001_split.json", {
                "old_prefix": "experiments/001_baseline_profile/",
                "baseline_prefix": "experiments/001_baseline/",
            })
            suffix = Path("results/runs/k08_lost00_r1/data/n000")
            recorded = root / "experiments/001_baseline_profile" / suffix
            with patch.object(RUNNER, "ROOT", root):
                self.assertEqual(RUNNER.resolve_recorded_directory(recorded),
                                 root / "experiments/001_baseline" / suffix)
                unrelated = root / "another_experiment/data"
                self.assertEqual(RUNNER.resolve_recorded_directory(unrelated), unrelated)
            self.assertFalse(recorded.exists())

    def test_balanced_interleaved_order(self):
        trials = RUNNER.make_trials("main")
        self.assertEqual(len(trials), 48)
        self.assertEqual(len({t["id"] for t in trials}), 48)
        for repeat in [1, 2, 3]:
            batch = trials[(repeat - 1) * 16:repeat * 16]
            self.assertEqual({(t["k"], t["lost_index"]) for t in batch},
                             {(k, lost) for k in range(8, 37, 4) for lost in [0, k + 3]})
            self.assertTrue(all(t["repeat"] == repeat and t["block_bytes"] == 32 * 2**20 for t in batch))
        self.assertEqual(trials, RUNNER.make_trials("main"))

    def test_auxiliary_modes_cannot_enter_main(self):
        self.assertEqual([t["k"] for t in RUNNER.make_trials("pilot")], [8, 36])
        self.assertTrue(all(t["repeat"] == 0 and t["block_bytes"] == 32 * 2**20
                            for t in RUNNER.make_trials("pilot")))
        self.assertEqual(RUNNER.make_trials("smoke")[0]["block_bytes"], 2**17)

    def test_old_8mib_checkpoint_is_rejected_without_rewriting_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old_trials = [{"id": f"old_k{k}_lost{lost}_r{repeat}", "k": k, "m": 4,
                           "lost_index": lost, "repeat": repeat, "block_bytes": 8 * 2**20}
                          for repeat in [1, 2, 3] for k in range(8, 33, 4) for lost in [0, k + 3]]
            RUNNER.atomic_json(root / "summary.json", {"mode": "main", "trials": old_trials})
            RUNNER.atomic_json(root / "order.json", {"trials": old_trials})
            RUNNER.atomic_json(root / "environment.json", {})
            saved = {name: (root / name).read_bytes()
                     for name in ["summary.json", "order.json", "environment.json"]}
            args = SimpleNamespace(run_main=True, pilot=False, results_dir=root, seed=RUNNER.SEED,
                                   build_dir=root / "build", resume=True)
            with patch.object(RUNNER, "collect_environment", return_value={}):
                with self.assertRaisesRegex(RuntimeError, "trial order changed"):
                    RUNNER.run(args)
            for name, original in saved.items():
                self.assertEqual((root / name).read_bytes(), original)

    def test_attempts_preserve_prior_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "k08_lost00_r1"
            first.mkdir()
            (first / "failure.txt").write_text("preserve this failure")
            orphan = root / "k08_lost00_r1__attempt02"
            orphan.mkdir()
            number, next_path = RUNNER.next_attempt(root, first.name, [{"number": 1}])
            self.assertEqual(number, 3)
            self.assertFalse(next_path.exists())
            self.assertEqual((first / "failure.txt").read_text(), "preserve this failure")

    def test_success_flag_alone_is_not_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            RUNNER.atomic_json(root / "verification.json", {"status": "passed"})
            valid, _ = RUNNER.verify_completed(root, RUNNER.make_trials("smoke")[0])
            self.assertFalse(valid)

    def test_launcher_interrupt_runs_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            ready, stopped = Path(temp) / "ready", Path(temp) / "stopped"
            code = ("from pathlib import Path\nimport time\n"
                    f"Path({str(ready)!r}).write_text('ready')\n"
                    "try:\n time.sleep(60)\nfinally:\n"
                    f" Path({str(stopped)!r}).write_text('cleanup ran')\n")
            process = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready.exists())
                RUNNER.stop_owned_launcher(process, grace=5)
                self.assertIsNotNone(process.poll())
                self.assertEqual(stopped.read_text(), "cleanup ran")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    unittest.main()
