"""Synthetic feedback tests. No benchmark samples or network services needed."""
import os
import tempfile
import unittest
from dataclasses import replace

from metrics.hyper_repair import check_timelines, compare_output, measure
from scheduler.hyper.agents import (
    ComputeAgent, FeedbackAgent, Measurement, NetworkAgent, PerceptionAgent, Rule, iterate,
)


def sample(time, assignment='a'):
    return Measurement(time, 2, (0, 6, 4, 0), (0, 1, 1, 8), (0, 8, 4, 0), 8, assignment)


def spans(sink=False):
    phases = [('unpack', -1), ('setup', -1)]
    if not sink:
        phases.append(('read', -1))
    phases += [('exchange', 0), ('compute', 1), ('exchange', 1), ('compute', 2),
               ('exchange', 2), ('compute', 3), ('exchange', 3)]
    if sink:
        phases += [('write', -1), ('sync', -1)]
    return [dict(phase=p, level=l, start_ms=i+10, end_ms=i+11)
            for i, (p, l) in enumerate(phases)]


class AgentsTest(unittest.TestCase):
    def test_feedback_reaches_both_designers(self):
        log = []
        times = {'00-hyper': 30, '01-network': 20, '01-compute': 22,
                 '02-network': 21, '02-compute': 16}

        def run(name, rule, rep):
            return sample(times[name], str(rule.weights))

        winner = iterate(run, log.append, 2, 1)
        self.assertEqual(winner.name, '02-compute')
        self.assertEqual([e['winner'] for e in log], ['00-hyper', '01-network', '02-compute'])
        self.assertEqual(log[2]['observation']['parent'], '01-network')
        self.assertEqual(log[2]['candidates'][1]['private_parent'], '01-compute')
        signatures = {Rule(**c['rule']).signature for r in log for c in r['candidates']}
        self.assertEqual(len(signatures), 5)
        self.assertEqual(log[2]['pareto'], ['02-compute'])

    def test_observation_drives_proposal(self):
        feedback = FeedbackAgent()
        result = feedback.evaluate('b', 'hyper', Rule(), [sample(20)])
        obs = PerceptionAgent().observe(result)
        network, compute = NetworkAgent(), ComputeAgent()
        self.assertNotEqual(network.propose(obs, set()),
                            network.propose(replace(obs, network_skew=3), set()))
        self.assertNotEqual(compute.propose(obs, set()),
                            compute.propose(replace(obs, compute_skew=3), set()))

    def test_median_latency_overrides_low_traffic_or_best_trial(self):
        f = FeedbackAgent()
        f.evaluate('base', 'hyper', Rule(), [sample(10)])
        f.evaluate('fast', 'compute', Rule(2, 3, 4),
                   [replace(sample(t), sent=(0, 9, 5, 0), received=(0, 3, 3, 8)) for t in [7, 80, 6]])
        f.evaluate('lucky', 'network', Rule(2, 4, 1), [sample(4), sample(16), sample(15)])
        self.assertEqual(f.winner.median_ms, 7)
        self.assertEqual(f.frontier(), ['base', 'fast'])

    def test_invalid_or_partial_candidate_cannot_win(self):
        log = []

        def execute(name, rule, rep):
            if name == '00-hyper':
                return sample(50)
            if name.endswith('network'):
                return sample(3) if rep == 0 else None
            return sample(4, str(rep))  # inconsistent assignment across repeats

        winner = iterate(execute, log.append, 1, 2)
        self.assertEqual(winner.rule, Rule())
        self.assertTrue(all(not x['accepted'] for x in log[1]['candidates']))
        with self.assertRaises(RuntimeError):
            iterate(lambda *_: None, log.append, 1, 1)
        self.assertIsNone(log[-1]['winner'])

    def test_replay_never_searches(self):
        calls = []
        rule = Rule(1, 2, 3)

        def execute(name, action, rep):
            calls.append(action)
            return sample(20)

        iterate(execute, lambda _: None, 0, 2, rule)
        self.assertEqual(calls, [rule, rule])
        for bad in (-1, 65, False, 1.1):
            with self.assertRaises(ValueError):
                Rule(peak=bad)

    def test_actual_delivery_and_exclusive_clock(self):
        case = dict(n=3, k=1, block_bytes=8, lost=0)
        s = sample(22)
        ctl = dict(start=0, end=22, phases=[[1, 1, 2, 1, 8, 80, 1, 2]],
                   schedule=dict(vertices=2, place_ms=1, audit_ms=0.5, operands=s.operands,
                                 sent_bytes=list(s.sent), received_bytes=list(s.received),
                                 assignment_sha256=s.assignment))
        w = [10, 21, 0, 80, 8, 8, 0, 2, [0, 4, 6, 0], [0, 1, 1, 8]]
        workers = dict(phases=[w], nodes={'1': spans(), '2': spans(), '3': spans(True)})
        result, phases = measure(case, [0, 2, 1], ctl, workers)
        self.assertEqual(sum(phases.values()), result.elapsed_ms)
        self.assertEqual(phases['execution'], 11)  # simultaneous nodes counted once
        workers['ports'] = {
            str(i): dict(tx=w[8][i], rx=w[9][i], tx_sleep_ns=0, rx_sleep_ns=0)
            for i in (1, 2, 3)}
        for rate in (10, 0):
            workers['data_gbps'] = rate
            self.assertEqual(measure(case, [0, 2, 1], ctl, workers)[0], result)
        sink = workers['ports']['3']
        sink['rx_sleep_ns'] = 100
        with self.assertRaisesRegex(ValueError, 'unexpected throttling'):
            measure(case, [0, 2, 1], ctl, workers)
        workers['data_gbps'] = 10
        sink['rx'] -= 1
        with self.assertRaisesRegex(ValueError, 'unmetered I/O'):
            measure(case, [0, 2, 1], ctl, workers)
        sink['rx'] += 1
        # Another 16 MiB cannot fit into the 11 ms window at 10 Gbps.
        w[8][1] = workers['ports']['1']['tx'] = 4 + (16 << 20)
        w[9][2] = workers['ports']['2']['rx'] = 1 + (16 << 20)
        with self.assertRaisesRegex(ValueError, 'exceeded'):
            measure(case, [0, 2, 1], ctl, workers)
        w[8][1], w[9][2] = 4, 1
        del workers['data_gbps']
        for index, wrong in [(4, 16), (5, 0), (8, [0, 6, 4, 0]), (9, [0, 1, 2, 7])]:
            before, w[index] = w[index], wrong
            with self.assertRaises(ValueError):
                measure(case, [0, 2, 1], ctl, workers)
            w[index] = before
        workers['nodes']['1'][2]['end_ms'] = 25
        with self.assertRaises(ValueError):
            check_timelines(workers['nodes'], 3, 10, 21)

    def test_independent_validation_rejects_corruption(self):
        with tempfile.TemporaryFile() as truth, tempfile.TemporaryFile() as output:
            os.write(truth.fileno(), b'abcd')
            os.write(output.fileno(), b'abce')
            with self.assertRaises(ValueError):
                compare_output(truth.fileno(), output.fileno(), 4)


if __name__ == '__main__':
    unittest.main()
