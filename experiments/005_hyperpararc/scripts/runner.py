"""Run one timed repair with private workers, a budget, and output verification."""

import json
import os
import signal
import socket
import struct
import subprocess
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from pathlib import Path

from build_hyper import BUILD
from prepare import BUDGET, EXP, ROOT, digest, write_json


REDIS = ROOT / '.deps' / 'redis'
STOP = threading.Event()
TRACE_RECORD = struct.Struct('<QQQQII')
STAGES = dict(request=1, graph_ready=2, placement_ready=3, plan_ready=4,
              dispatch_done=5, output_written=6, output_synced=7, plan_tasks=8,
              wire_commands=9, init_begin=21, init_end=22, tune_begin=23, tune_end=24)


def records(path):
    if not path.is_file():
        return []
    data = path.read_bytes()
    size = len(data) // TRACE_RECORD.size * TRACE_RECORD.size
    return list(TRACE_RECORD.iter_unpack(data[:size]))


def timestamp(events, name):
    return next((r[0] for r in events if r[5] == STAGES[name]), None)


def sample_rss(pid):
    try:
        for line in Path(f'/proc/{pid}/status').read_bytes().splitlines():
            if line.startswith(b'VmRSS:'):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def setup_setting(path, settings):
    path.parent.mkdir(parents=True, exist_ok=True)
    root = ET.Element('setting')
    for key, values in settings.items():
        attribute = ET.SubElement(root, 'attribute')
        ET.SubElement(attribute, 'name').text = key
        for value in values if isinstance(values, list) else [values]:
            ET.SubElement(attribute, 'value').text = str(value)
    ET.ElementTree(root).write(path, encoding='unicode')


class TrialProcesses:
    def __init__(self, cpus):
        self.cpus = cpus
        self.children = []
        self.files = ExitStack()
        self.peak_rss_bytes = 0

    def start(self, role, command, cwd, env=None):
        cwd.mkdir(parents=True, exist_ok=True)
        log = self.files.enter_context((cwd / 'stdout.log').open('w'))
        full = ['taskset', '-c', ','.join(map(str, self.cpus)), 'prlimit',
                '--core=0', '--as=17179869184', '--', *map(str, command)]
        child = subprocess.Popen(full, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        self.children.append((role, child))
        return child

    def wait(self, target, timeout, started, poll_seconds):
        created = time.monotonic()
        request_start = None
        while True:
            self.peak_rss_bytes = max(self.peak_rss_bytes, sum(
                sample_rss(p.pid) for _, p in self.children if p.poll() is None))
            if target.poll() is not None:
                return 'completed' if target.returncode == 0 else 'failed'
            if STOP.is_set():
                return 'interrupted'
            if self.peak_rss_bytes > BUDGET:
                return 'memory_budget_exceeded'
            exited = [role for role, p in self.children if p is not target and p.poll() is not None]
            if exited:
                raise RuntimeError('worker or Redis exited during repair: ' + ', '.join(exited))
            if request_start is None:
                request_start = started()
                if request_start is None and time.monotonic() - created > 120:
                    return 'startup_timeout'
            if request_start is not None and time.monotonic() - request_start >= timeout:
                return 'timeout'
            STOP.wait(poll_seconds)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        for _, process in reversed(self.children):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for _, process in reversed(self.children):
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        self.files.close()


def verify(oracle, repaired, size):
    if not repaired.is_file():
        return {'verified': False, 'reason': 'output_missing'}
    expected = oracle.read_bytes()
    observed = repaired.read_bytes()
    return {'verified': len(expected) == size and expected == observed,
            'expected_sha256': digest(oracle), 'repaired_sha256': digest(repaired),
            'repaired_bytes': len(observed), 'output_file': str(repaired.relative_to(EXP))}


def ping(address, port):
    with socket.create_connection((address, port), timeout=.3) as client:
        client.sendall(b'*1\r\n$4\r\nPING\r\n')
        return client.recv(64).startswith(b'+PONG')


def run_hyper(row, dest, cpus, port, detailed):
    n, k, alpha, failed, size = [row[key] for key in ('n', 'k', 'alpha', 'failed', 'chunk_bytes')]
    addresses = [f'127.42.0.{node + 10}' for node in range(n)]
    controller, standby = '127.42.0.250', '127.42.0.100'
    running_addresses = [controller, standby, *[a for a in addresses if a != addresses[failed]]]
    dataset = ROOT / row['dataset']
    store, offline = dest / 'stripeStore', dest / 'offline'
    store.mkdir()
    offline.mkdir()
    (store / 'placement').write_text('stripe-0 ' + ' '.join(
        f'stripe-0-{i}:{address}' for i, address in enumerate(addresses)) + ' \n')
    filename = f'Clay_{n}_{k}_{alpha}.xml'
    # balance opens the XML reader before deciding how to assign the tasks.
    # This empty header has no assignment to reuse.
    (offline / filename).write_text(
        f'<tradeoff><attribute><name>ecn</name><value>{n}</value></attribute></tradeoff>')

    def config(cwd, address, node=None):
        blocks = cwd / 'blocks'
        blocks.mkdir(parents=True)
        if node is not None and node < n:
            os.link(dataset / f'stripe-0-{node}', blocks / f'stripe-0-{node}')
        setup_setting(cwd / 'conf' / 'sysSetting.xml', {
            'controller.addr': controller, 'prsgenerator.addr': controller, 'agents.addr': addresses,
            'fullnode.addr': [standby], 'repairnodes.addr': [standby], 'local.addr': address,
            'controller.thread.num': 1, 'agent.thread.num': 20, 'cmddist.thread.num': 4,
            'network.bandwidth': 1000, 'block.directory': blocks, 'stripestore.directory': store,
            'tradeoffpoint.directory': offline, 'tradeoffpointAffinity.directory': offline,
            'block.bytes': size, 'packet.bytes': size // alpha, 'code.name': 'Clay',
            'code.ecn': n, 'code.eck': k, 'code.ecw': alpha, 'batch.size': 1,
            'sendgroup.size': 1, 'recvgroup.size': 1, 'computegroup.size': 1,
        })

    base_env = dict(os.environ, LD_LIBRARY_PATH=str(REDIS / 'usr/lib/x86_64-linux-gnu'),
                    ARCS_REDIS_PORT=str(port), MALLOC_ARENA_MAX='2')

    def trace_env(cwd):
        env = dict(base_env, ARCS_TRACE_STAGES=str(cwd / 'stages.bin'))
        if detailed:
            env.update(ARCS_TRACE_DETAIL='1', ARCS_TRACE_FILE=str(cwd / 'trace.bin'))
        return env

    for key in tuple(base_env):
        if key.startswith('ARCS_') and key != 'ARCS_REDIS_PORT':
            del base_env[key]
    for address in running_addresses:
        with socket.socket() as candidate:
            candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            candidate.bind((address, port))

    coord = dest / 'controller'
    config(coord, controller)
    with TrialProcesses(cpus) as procs:
        for address in running_addresses:
            cwd = dest / 'redis' / address
            procs.start('redis:' + address, [REDIS / 'usr/bin/redis-server', '--bind', address,
                        '--port', port, '--save', '', '--appendonly', 'no', '--protected-mode', 'yes',
                        '--maxmemory', 64 * 1024**2, '--loglevel', 'warning', '--dir', cwd], cwd,
                        base_env)
        deadline = time.monotonic() + 10
        for address in running_addresses:
            while True:
                try:
                    if ping(address, port):
                        break
                except OSError:
                    pass
                if time.monotonic() >= deadline or STOP.is_set():
                    raise RuntimeError('private Redis readiness timeout')
                STOP.wait(.025)

        for node, address in enumerate([*addresses, standby]):
            if node != failed:
                cwd = dest / f'node-{node}'
                config(cwd, address, node)
                procs.start('worker:' + str(node), [BUILD / 'ParaAgent'], cwd, trace_env(cwd))
        for node in range(n):
            if node != failed:
                (dataset / f'stripe-0-{node}').read_bytes()

        env = trace_env(coord)
        env['ARCS_MODE'] = 'PARALLEL_TUNING'
        coordinator = BUILD / 'ParaCoordinator'
        command = [coordinator, 'balance', failed, 'standby']
        child = procs.start('controller', command, coord, env)

        def request_start():
            start = timestamp(records(coord / 'stages.bin'), 'request')
            return start / 1e9 if start else None

        status = procs.wait(child, row['timeout_seconds'], request_start, .08)
    timing = records(coord / 'stages.bin')
    repaired = dest / f'node-{n}' / 'blocks' / f'stripe-0-{failed}.repair'
    worker = records(dest / f'node-{n}' / 'stages.bin')
    stages = {name: timestamp(timing + worker, name) for name in STAGES if name not in (
        'plan_tasks', 'wire_commands')}
    last = max(((t, name) for name, t in stages.items() if t is not None), default=(0, 'setup'))[1]
    result = {'status': status, 'peak_sum_rss_bytes': procs.peak_rss_bytes, 'port': port,
              'returncode': child.returncode, 'phase': last, 'stages_ns': stages,
              'command': list(map(str, command)),
              'wire_commands': sum(r[3] for r in timing if r[5] == STAGES['wire_commands']),
              'control_messages': [{'destination_ip': r[2], 'commands': r[3]} for r in timing
                                   if r[5] == STAGES['wire_commands']],
              'tasks': next((r[3] for r in timing if r[5] == STAGES['plan_tasks']), None)}
    if result['status'] == 'completed':
        result.update(verify(dataset / f'stripe-0-{failed}', repaired, size))
        if result['verified'] and stages['output_synced'] and stages['request']:
            result['total_seconds'] = (stages['output_synced'] - stages['request']) / 1e9
            result['native_write_seconds'] = (stages['output_written'] - stages['request']) / 1e9
        else:
            result.update(status='incorrect', reason='output bytes or sync marker missing')
    result['model'] = next((r[2] for r in timing if r[5] == 25), None)
    if result['model'] != 3 and status == 'completed':
        result.update(status='incorrect', reason='not PARALLEL_TUNING')
    return result


def trial(row, dest, cpus, port, detailed=True):
    result_path = dest / 'result.json'
    if result_path.is_file():
        result = json.loads(result_path.read_text())
        if result['status'] != 'interrupted':
            return result
    if dest.exists():
        preserved = dest.parent / f'{dest.name}.interrupted-{time.time_ns()}'
        dest.rename(preserved)
    dest.mkdir(parents=True)
    write_json(dest / 'case.json', row)
    started = time.monotonic()
    result = {'phase': 'input_preflight'}
    try:
        if STOP.is_set():
            result.update(status='interrupted')
        elif row['support'] != 'ready':
            result.update(status='unsupported', reason=row['support'])
        else:
            result = run_hyper(row, dest, cpus, port, detailed)
    except Exception as error:
        result.update(status='failed', error=str(error))
        (dest / 'exception.log').write_text(traceback.format_exc())
    result = {**row, **result, 'cpu_affinity': list(cpus), 'detailed_trace': detailed,
              'attempt_seconds_including_setup': time.monotonic() - started,
              'memory_budget_bytes': BUDGET}
    write_json(result_path, result)
    total = result.get('total_seconds')
    summary = f'{total:.6f} s' if total is not None else result.get('error', result.get('phase'))
    print(dest.relative_to(EXP), row['system'], result['status'], summary, flush=True)
    return result
