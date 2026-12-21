"""No codec or Redis invocation. Tests the trial plan and checkpoint state machine."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import run


def rows(stage, selection=None):
    return [s for r in range(1, run.REPS[stage]+1) for lane in run.lanes(stage, r, selection)
            for s in lane]


def sample():
    # Each of three scenarios picks guided, one picks static. b1 has
    # exactly 10% replay gains in the median round of all scenarios.
    measurements = []
    for trial in rows('screen'):
        best = 'static' if (trial['lost'], trial['load']) == (0, 'busy') else 'guided'
        cost = 10 if trial['policy'] == best else 20
        if trial['replay'] and trial['policy'] == 'b1':
            cost -= {1: 0, 2: 2, 3: 3}[trial['round']]
        measurements.append(dict(trial, decode_s=cost, status='passed'))
    return measurements


def fake(work, spec, cpus, trace):
    assert not work.exists()
    assert spec['cpus'] == cpus and len(cpus) == spec['p']
    if spec['replay']:
        assert trace.read_text() == spec['key'].removesuffix('_replay')
    else:
        assert trace is None
    work.mkdir()
    (work / 'schedule.bin').write_text(spec['key'])
    return dict(decode_s=2, total_s=4) if spec['stage'] == 'network' else dict(decode_s=2)


class RunnerTests(unittest.TestCase):
    def test_matrix(self):
        self.assertEqual(len(rows('check')), 11)
        s = rows('screen')
        self.assertEqual(len(s), 219)
        self.assertEqual(len(set(t['key'] for t in s)), 219)
        self.assertEqual(sum(t['replay'] for t in s), 75)
        for rep in (1, 2, 3):
            assignments = {}
            for idx, lane in enumerate(run.lanes('screen', rep)):
                for i, spec in enumerate(lane):
                    group = tuple(spec[k] for k in ['k', 'p', 'lost', 'load'])
                    self.assertEqual(assignments.setdefault(group, idx), idx)
                    if spec['replay']:
                        self.assertEqual(lane[i-1]['key'] + '_replay', spec['key'])
        for k in (24, 28, 32, 36):
            fixed = 'b' + str(4**(k//4) // 1024)
            self.assertEqual(3, sum(t['k'] == k and t['p']==8 and not t['lost']
                                    and t['load']=='idle' and t['policy']==fixed
                                    and not t['replay'] for t in s))

    def test_selection(self):
        selection = run.freeze(sample())
        self.assertEqual(selection['common'], 'guided')
        self.assertEqual(selection['selected']['0_busy'], 'static')
        self.assertTrue(all(p == ['b1'] for p in selection['replay'].values()))
        self.assertEqual(len(rows('confirm', selection)), 25)
        self.assertEqual(len(rows('network', selection)), 85)
        ties = run.freeze([dict(r, decode_s=2) for r in sample()])
        self.assertEqual(ties['common'], 'adaptive')
        self.assertTrue(all(not p for p in ties['replay'].values()))

    def test_resume(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            runner = run.Runner(root, fake)
            with self.assertRaisesRegex(RuntimeError, 'Incomplete check'):
                runner.stage('screen')
            for stage in run.STAGES:
                runner.stage(stage)
            expected = 11 + 219 + 20 + 60
            self.assertEqual(len(runner.passed), expected)
            self.assertEqual(len(runner.ids), expected)
            saved = runner.log.read_bytes()
            runner = run.Runner(root, fake)
            for stage in run.STAGES:
                runner.stage(stage)
            self.assertEqual(runner.log.read_bytes(), saved)
            (root/'selection.json').write_text('{}')
            with self.assertRaisesRegex(RuntimeError, 'Stored selection'):
                runner.stage('confirm')

    def test_failure_and_interruption(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            runner = run.Runner(root, lambda *_: 1/0)
            spec = run.lanes('check',1)[0][0]
            with self.assertRaises(ZeroDivisionError):
                runner.run_lane(0, [spec])
            interrupted = dict(spec, id=spec['key']+'__a02')
            run.save(root/'active_0.json', interrupted)
            runner = run.Runner(root, fake)
            runner.run_lane(0, [spec])
            events = [json.loads(row) for row in runner.log.read_text().splitlines()]
            self.assertEqual([e['status'] for e in events], ['failed','interrupted','passed'])
            self.assertEqual(events[-1]['id'], spec['key']+'__a03')

    def test_invalid_measurement(self):
        for failed in (dict(decode_s=0), dict(decode_s=1, bytes_equal=False),
                       dict(decode_s=1, status='failed')):
            with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
                runner = run.Runner(Path(directory), lambda *_: failed)
                with self.assertRaises(ValueError):
                    runner.run_lane(0, [run.lanes('check', 1)[0][0]])
                self.assertFalse(runner.passed)
                self.assertEqual(json.loads(runner.log.read_text())['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
