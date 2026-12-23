"""Validate one 008 single-block execution independently of the agent scores."""
import hashlib
import math
import os

from scheduler.hyper.agents import Measurement


def require(ok, message):
    if not ok:
        raise ValueError(message)


def compare_output(truth, output, size):
    require(os.fstat(output).st_size == size, 'wrong output length')
    wanted, actual = hashlib.sha256(), hashlib.sha256()
    for start in range(0, size, 1 << 20):
        length = min(1 << 20, size - start)
        expected = os.pread(truth, length, start)
        recovered = os.pread(output, length, start)
        require(len(expected) == length and recovered == expected, 'repaired bytes differ')
        wanted.update(expected)
        actual.update(recovered)
    require(wanted.digest() == actual.digest(), 'repaired SHA-256 differs')
    return actual.hexdigest()


def check_timelines(nodes, n, start, end):
    require(set(nodes) == {str(i) for i in range(1, n + 1)}, 'missing or unexpected worker')
    for node, spans in nodes.items():
        sink = int(node) == n
        expected = [('unpack', -1), ('setup', -1)]
        if not sink:
            expected.append(('read', -1))
        expected.append(('exchange', 0))
        for level in (1, 2, 3):
            expected.extend([('compute', level), ('exchange', level)])
        if sink:
            expected.extend([('write', -1), ('sync', -1)])
        require([(s['phase'], s['level']) for s in spans] == expected, 'unexpected worker stages')
        previous = spans[0]['start_ms']
        require(previous >= start, 'worker started before dispatch')
        for s in spans:
            require(previous == s['start_ms'] and previous <= s['end_ms'] <= end,
                    'inconsistent worker clock')
            previous = s['end_ms']


def measure(case, physical, controller, workers):
    """The graph uses logical columns. TCP counters use shuffled physical nodes."""
    n, k, size, lost = (case[key] for key in ('n', 'k', 'block_bytes', 'lost'))
    require(sorted(physical) == list(range(n)) and physical[lost] == 0, 'wrong failed node')
    c, = controller['phases']
    w, = workers['phases']
    start, end = controller['start'], controller['end']
    audit = controller['schedule']
    require(start <= c[0] < c[4] <= w[0] < w[1] <= end, 'invalid event order')
    check_timelines(workers['nodes'], n, w[0], w[1])
    require(c[5] == w[3] and c[6] == 1 and w[7] == audit['vertices'], 'inconsistent task counts')
    require(w[4] == (n - 1) * size // (n - k), 'invalid helper read volume')
    require(w[5] == size and w[9][n] == size, 'incomplete write or requestor delivery')
    require(sum(w[8]) == sum(w[9]), 'TCP send/receive mismatch')
    if 'data_gbps' in workers:
        for p in range(1, n + 1):
            port = workers['ports'][str(p)]
            require((port['tx'], port['rx']) == (w[8][p], w[9][p]), 'short or unmetered I/O')
            if workers['data_gbps'] == 0:
                require(port['tx_sleep_ns'] == port['rx_sleep_ns'] == 0, 'unexpected throttling')
            else:
                capacity = (w[1] - w[0]) * workers['data_gbps'] * 1e6 / 8
                require(max(port['tx'], port['rx']) <= capacity + 160 * 1024,
                        'node exceeded its directional data cap')
    for key, counters in [('sent_bytes', w[8]), ('received_bytes', w[9])]:
        ordered = [counters[i] for i in [*physical, n]]
        require(not counters[0] and not any(counters[n+1:]), 'failed or unused node in TCP path')
        require(ordered == audit[key], f'planned and actual {key} differ')
    scheduling = c[4] - c[0]
    elapsed = end - start
    phases = dict(graph=c[1], placement=audit['place_ms'], validation=audit['audit_ms'],
                  decision_other=c[2]-audit['place_ms']-audit['audit_ms'], translate=c[3],
                  dispatch=scheduling-sum(c[1:4]), execution=w[1]-w[0],
                  coordination=(c[0]-start)+(w[0]-c[4])+(end-w[1]))
    require(all(math.isfinite(x) and x >= -1e-5 for x in phases.values())
            and abs(sum(phases.values()) - elapsed) < 1e-4, 'inconsistent request clock')
    return Measurement(elapsed, scheduling, tuple(audit['sent_bytes']), tuple(audit['received_bytes']),
                       tuple(audit['operands']), w[4], audit['assignment_sha256']), phases
