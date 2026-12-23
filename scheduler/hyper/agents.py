"""Offline agents for one lost Clay block. No model or search in the repair path."""
from dataclasses import asdict, dataclass, replace
from math import gcd, isfinite
from statistics import median
from time import perf_counter_ns
from typing import Callable


@dataclass(frozen=True)
class Rule:
    peak: int = 0
    traffic: int = 0
    compute: int = 0

    def __post_init__(self):
        if any(type(x) is not int or not 0 <= x <= 64 for x in self.weights):
            raise ValueError('placement weights must be integers in [0, 64]')

    @property
    def weights(self):
        return self.peak, self.traffic, self.compute

    @property
    def signature(self):
        # Multiples have identical scores and tie breaks.
        scale = gcd(*self.weights) or 1
        return tuple(x // scale for x in self.weights)


@dataclass(frozen=True)
class Measurement:
    elapsed_ms: float
    scheduling_ms: float
    sent: tuple[int, ...]      # logical helpers, including the missing slot, then the sink
    received: tuple[int, ...]
    operands: tuple[int, ...]
    read_bytes: int
    assignment: str


@dataclass(frozen=True)
class Result:
    name: str
    agent: str
    rule: Rule
    sample: Measurement
    median_ms: float
    scheduling_ms: float

    @property
    def objectives(self):
        m = self.sample
        return self.median_ms, self.scheduling_ms, max(*m.sent, *m.received), sum(m.sent)


@dataclass(frozen=True)
class Observation:
    parent: str
    rule: Rule
    helper_peak: int
    traffic_bytes: int
    network_skew: float
    compute_skew: float
    traffic_per_read: float
    scheduling_share: float


class PerceptionAgent:
    def observe(self, winner: Result) -> Observation:
        m = winner.sample
        # Exclude the fixed sink and failed node from helper averages.
        helpers = len(m.sent) - 2
        tx, rx = m.sent[:-1], m.received[:-1]
        peak = max(*tx, *rx)
        return Observation(winner.name, winner.rule, peak, sum(m.sent),
                           peak * helpers / max(1, sum(tx), sum(rx)),
                           max(m.operands) * helpers / max(1, sum(m.operands)),
                           sum(m.sent) / m.read_bytes,
                           winner.scheduling_ms / winner.median_ms)


class Designer:
    """Retain a private best and exchange it with the global winner each round."""
    def __init__(self):
        self.best: Result | None = None

    def remember(self, result: Result):
        if self.best is None or result.median_ms < self.best.median_ms:
            self.best = result

    def parent(self, obs: Observation):
        shared = obs.rule if obs.rule != Rule() else Rule(8, 8, 4)
        if self.best is None:
            return shared
        return Rule(*((a + b + 1) // 2 for a, b in zip(shared.weights, self.best.rule.weights)))

    def propose(self, obs: Observation, seen: set[tuple]):
        # Search only changed weights, starting in the direction indicated by
        # the bottleneck. Failed and proportional candidates consume budget too.
        parent = self.parent(obs)
        for field, target in self.targets(obs, parent):
            for value in sorted(range(65), key=lambda x: abs(x - target)):
                if value == getattr(parent, field):
                    continue
                rule = replace(parent, **{field: value})
                if rule.signature not in seen:
                    return rule
        return None


class NetworkAgent(Designer):
    name = 'network'

    def targets(self, obs, parent):
        peak = ('peak', parent.peak * obs.network_skew)
        traffic = ('traffic', parent.traffic * obs.traffic_per_read)
        return (peak, traffic) if obs.network_skew > obs.traffic_per_read else (traffic, peak)


class ComputeAgent(Designer):
    name = 'compute'

    def targets(self, obs, parent):
        # Try to move the high-fan-in joins off heavily loaded helpers.
        return [('compute', parent.compute * obs.compute_skew * 2)]


class FeedbackAgent:
    def __init__(self):
        self.library: list[Result] = []

    def evaluate(self, name, agent, rule, trials: list[Measurement | None]):
        # A failed trial invalidates the whole candidate. No best-of-N retries.
        if not trials or any(m is None for m in trials):
            return None
        reference = trials[0]
        for m in trials:
            if not (isfinite(m.elapsed_ms) and 0 < m.elapsed_ms
                    and 0 <= m.scheduling_ms <= m.elapsed_ms):
                return None
            if (m.assignment, m.sent, m.received, m.operands, m.read_bytes) != (
                    reference.assignment, reference.sent, reference.received,
                    reference.operands, reference.read_bytes):
                return None
        result = Result(name, agent, rule, reference, median(m.elapsed_ms for m in trials),
                        median(m.scheduling_ms for m in trials))
        self.library.append(result)
        return result

    @property
    def winner(self):
        # Stable ties retain the earlier policy. Latency includes the scheduling pass.
        return min(self.library, key=lambda r: r.median_ms)

    def frontier(self):
        def dominates(a, b):
            return (all(x <= y for x, y in zip(a, b)) and a != b)
        return [r.name for r in self.library
                if not any(dominates(other.objectives, r.objectives) for other in self.library)]


def iterate(execute: Callable[[str, Rule, int], Measurement | None], record: Callable,
            rounds: int, repeats: int, initial: Rule = Rule(), *, designers=None) -> Result:
    """Round zero measures the baseline (or a frozen replay). Never rerun a live request."""
    if rounds < 0 or repeats < 1 or (rounds and initial != Rule()):
        raise ValueError('search must start from HyperParaRC and use a positive repeat count')
    perception = PerceptionAgent()
    if designers is None:
        designers = [NetworkAgent(), ComputeAgent()]
    feedback = FeedbackAgent()
    seen = {initial.signature}
    for epoch in range(rounds + 1):
        start = perf_counter_ns()
        obs = perception.observe(feedback.winner) if epoch else None
        sensed = perf_counter_ns()
        proposals = []
        if obs is None:
            proposals.append(('hyper' if initial == Rule() else 'replay', initial, None))
        else:
            for designer in designers:
                proposal = designer.propose(obs, seen)
                if proposal is not None:
                    seen.add(proposal.signature)
                    proposals.append((designer.name, proposal, designer.best.name if designer.best else None))
        decided = perf_counter_ns()
        if not proposals:
            record({'round': epoch, 'status': 'search_exhausted'})
            break
        names = [f'{epoch:02d}-{agent}' for agent, _, _ in proposals]
        samples = {name: [] for name in names}
        # Serial trials avoid competition between designs. Alternate their order.
        for rep in range(repeats):
            order = list(zip(names, proposals))
            if (rep + epoch) % 2:
                order.reverse()
            for name, (_, rule, _) in order:
                samples[name].append(execute(name, rule, rep))
        executed = perf_counter_ns()
        rows = []
        for name, (agent, rule, parent) in zip(names, proposals):
            result = feedback.evaluate(name, agent, rule, samples[name])
            if result:
                for designer in designers:
                    if agent == designer.name:
                        designer.remember(result)
            rows.append(dict(name=name, rule=asdict(rule), private_parent=parent,
                             accepted=result is not None, median_ms=result.median_ms if result else None,
                             scheduling_ms=result.scheduling_ms if result else None,
                             assignment=result.sample.assignment if result else None))
        winner = feedback.winner.name if feedback.library else None
        frontier = feedback.frontier()
        end = perf_counter_ns()
        record(dict(round=epoch, observation=asdict(obs) if obs else None, candidates=rows,
                    winner=winner, pareto=frontier, offline_ns=dict(
                        perception=sensed-start, decision=decided-sensed, execution=executed-decided,
                        feedback=end-executed)))
        if not winner:
            raise RuntimeError('initial repair failed verification, no eligible policy')
    return feedback.winner
