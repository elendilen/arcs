"""Small checks for staging, archived traces and failure preservation. No sockets."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("trial_network", Path(__file__).with_name("network.py"))
net = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(net)


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=net.EXP)
        self.addCleanup(self.scratch.cleanup)
        self.addCleanup(net.close_network_cache)
        self.root = Path(self.scratch.name)

    def fake_run(self):
        run = self.root / "fixture"
        blocks = []
        for i in range(40):
            node = f"n{i:03}"
            key = f"run__chunk_{i}"
            source = run / "data" / node / key
            source.parent.mkdir(parents=True)
            if i:
                source.write_bytes(bytes([i]) * 64)
            blocks.append({"index": i, "node_id": node, "key": key,
                           "sha256": net.LOCAL.file_hash(source) if i else "0" * 64})
        stripe = {"k": 36, "m": 4, "block_bytes": 64, "blocks": blocks, "id": "s000"}
        net.LOCAL.write_json(run / "manifest.json", {"run_id": "old", "stripes": [stripe]})
        net.LOCAL.write_json(run / "requests.json", [{
            "id": "repair_000", "target_node": "n000", "stripe_id": "s000", "lost_index": 0}])
        return run

    def test_trials_share_only_staged_inodes(self):
        run = self.fake_run()
        source = run / "data/n001/run__chunk_1"
        first, second = self.root / "trial1", self.root / "trial2"
        first.mkdir()
        second.mkdir()
        with patch.object(net, "BLOCK_BYTES", 64):
            net._stage(run, first, 0, "first", 1800)
            net._stage(run, second, 0, "second", 1800)
        a, b = first / "n001/first__s000__chunk_1", second / "n001/second__s000__chunk_1"
        self.assertTrue(a.samefile(b))
        self.assertFalse(a.samefile(source))
        self.assertEqual(a.stat().st_mode & 0o222, 0)
        self.assertEqual(source.stat().st_nlink, 1)
        self.assertEqual(source.read_bytes(), a.read_bytes())
        self.assertEqual(list((second / "n000").iterdir()), [])
        self.assertEqual(json.loads((run / "manifest.json").read_text())["run_id"], "old")

    def test_rejects_reappeared_fault_and_corrupt_input(self):
        run = self.fake_run()
        missing = run / "data/n000/run__chunk_0"
        missing.write_bytes(b"should not be here")
        with patch.object(net, "BLOCK_BYTES", 64):
            with self.assertRaisesRegex(RuntimeError, "requested fault"):
                net._stage(run, self.root, 0, "invalid", 1800)
            missing.unlink()
            (run / "data/n001/run__chunk_1").write_bytes(bytes([2]) * 64)
            second = self.root / "second"
            second.mkdir()
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                net._stage(run, second, 0, "invalid2", 1800)

    def test_verified_timings_against_archived_traces(self):
        for lost in (0, 39):
            run = net.INPUTS / f"k36_lost{lost:02}_r1"
            result = json.loads((run / "result.json").read_text())["requests"][0]
            evidence = net._verify(run, run, run / "data",
                                   json.loads((run / "manifest.json").read_text()),
                                   json.loads((run / "requests.json").read_text())[0])
            self.assertEqual(evidence["helper_bytes"], 312 * 2**20)
            self.assertEqual(evidence["read_operations"], 10223616)
            self.assertEqual(evidence["total_s"], result["timings_ms"]["end_to_end"] / 1000)
            self.assertEqual(evidence["decode_s"], result["worker_timings"]["decode"] / 1000)

    def test_early_failure_kept_and_no_overwrite(self):
        trial = self.root / "failed"
        with self.assertRaises(FileNotFoundError):
            net.run_network(trial, 0, self.root / "missing-worker", {})
        record = trial / "verification.json"
        saved = record.read_bytes()
        self.assertEqual(json.loads(saved)["status"], "failed")
        self.assertTrue(json.loads(saved)["all_owned_processes_stopped"])
        with self.assertRaises(FileExistsError):
            net.run_network(trial, 0, self.root / "missing-worker", {})
        self.assertEqual(record.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
