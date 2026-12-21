#!/usr/bin/env python3
"""Build the native HyperParaRC repair path with experiment-only observations."""

import argparse
import difflib
import hashlib
import json
from pathlib import Path
import shlex
import shutil
import subprocess

EXP = Path(__file__).resolve().parents[1]
REFERENCE = EXP / 'source' / 'HyperParaRC'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


SCRIPTS = EXP / 'scripts'
SOURCE = EXP / 'results' / 'source' / 'HyperParaRC'
BUILD = EXP / 'results' / 'build' / 'hyper'
REPLAY = BUILD / 'ParaCoordinatorReplay'


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f'expected one match for {old!r}')
    return text.replace(old, new, 1)


def function(text, signature, edit):
    start = text.index(signature)
    end = text.index('\n}\n', start) + 3
    return text[:start] + edit(text[start:end]) + text[end:]


def worker(text):
    def task(body, ready):
        brace = body.index('{') + 1
        body = (body[:brace] + '\n    arcs_trace::event(arcs_trace::thread_start, 0);'
                '\n    arcs_trace::Scope setup(arcs_trace::setup);' + body[brace:])
        return replace(body, ready, 'setup.finish();\n    ' + ready)

    def read(body):
        body = task(body, 'int readLen = 0, readl = 0;')
        return replace(body, 'readl = pread(', 'readl = arcs_trace::read_fragment(')

    def send(body):
        body = task(body, '// 4. send')
        body = replace(body, 'redisAppendCommand(writeCtx, "RPUSH %s %b", key.c_str(), raw, rawlen); count++; replylist.push(sendto);', '''redisAppendCommand(writeCtx, "RPUSH %s %b", key.c_str(), raw, rawlen);
                if (arcs_trace::detailed()) {
                    unsigned int ip = sendto < _conf->_agentsIPs.size()
                        ? _conf->_agentsIPs[sendto] : _conf->_repairIPs[sendto - _conf->_agentsIPs.size()];
                    arcs_trace::event(arcs_trace::send_packet, 0, arcs_trace::packet_key(ip, dagidx), len);
                }
                count++; replylist.push(sendto);''')
        reply = 'redisGetReply(writeCtx, (void**)&rReply);'
        if body.count(reply) != 2:
            raise ValueError('expected timed replies inside and after the send loop')
        return body.replace(reply, '{ arcs_trace::Scope io(arcs_trace::send_io); ' + reply + ' }')

    def receive(body):
        body = task(body, '// 3. recv')
        return replace(body, 'redisGetReply(readCtx, (void**)&rReply);\n            char* content', '''auto reply_begin = arcs_trace::start();
            redisGetReply(readCtx, (void**)&rReply);
            if (arcs_trace::detailed() && rReply && rReply->elements > 1)
                arcs_trace::event(arcs_trace::recv_packet, reply_begin,
                                  arcs_trace::packet_key(recv_ip, dagidx), rReply->element[1]->len - 4);
            char* content''')

    def compute(body):
        body = task(body, '// 2. perform ec computation')
        return replace(body, 'Computation::Multi(code, data, matrix, 1, srclist.size(), subpktbytes, "Isal");',
                       '''{
                arcs_trace::Scope work(arcs_trace::compute);
                Computation::Multi(code, data, matrix, 1, srclist.size(), subpktbytes, "Isal");
            }''')

    def persist(body):
        body = task(body, 'ofstream ofs(fullpath);')
        body = replace(body, 'ofstream ofs(fullpath);',
                       'auto open_begin = arcs_trace::start();\n    ofstream ofs(fullpath);')
        body = replace(body, 'ofs.open(fullpath, ios::app);',
                       'ofs.open(fullpath, ios::app);\n    arcs_trace::event(arcs_trace::write_io, open_begin);')
        body = replace(body, 'ofs.write(curPkt->getData(), len);', '''auto write_begin = arcs_trace::start();
                ofs.write(curPkt->getData(), len);
                arcs_trace::event(arcs_trace::write_io, write_begin, 0, len);''')
        return replace(body, 'ofs.close();\n    gettimeofday(&time2, NULL);', '''auto close_begin = arcs_trace::start();
    ofs.close();
    arcs_trace::event(arcs_trace::write_io, close_begin);
    arcs_trace::sync_output(fullpath.c_str());
    gettimeofday(&time2, NULL);''')

    for name, edit in [('readRealBlock', read), ('sendOneByOne', send), ('recvList', receive),
                       ('computeOneByOne', compute), ('persist', persist)]:
        text = function(text, f'void Worker::{name}(', edit)
    return text


def queues(text):
    text = replace(text, '_queue.push_back(value);', '''_queue.push_back(value);
            if (std::is_same<T, DataPacket*>::value)
                arcs_trace::event(arcs_trace::queue_push, 0, reinterpret_cast<uintptr_t>(this));''')
    text = replace(text, 'T pop(){', '''T pop(){
        const auto trace_start = std::is_same<T, DataPacket*>::value ? arcs_trace::start() : 0;''')
    return replace(text, '_queue.pop_front();', '''_queue.pop_front();
        if (trace_start)
            arcs_trace::event(arcs_trace::queue_pop, trace_start, reinterpret_cast<uintptr_t>(this));''')


def coordinator(text):
    text = '#include "plan_cache.hh"\n' + text
    text = replace(text, '    GlobalData::getInstance()->testModel = PARALLEL_TUNING;', '''
    const char* mode = std::getenv("ARCS_MODE");
    if (mode && std::string(mode) == "OFFLINE")
        GlobalData::getInstance()->testModel = OFFLINE;
    else if (!mode || std::string(mode) == "PARALLEL_TUNING")
        GlobalData::getInstance()->testModel = PARALLEL_TUNING;
    else
        throw std::runtime_error("Invalid ARCS_MODE");
    if (!std::getenv("ARCS_REPLAY_PLAN")) {
        arcs_trace::mark(arcs_trace::model, GlobalData::getInstance()->testModel);
        std::cout << "ARCS_MODE=" << (mode ? mode : "PARALLEL_TUNING") << std::endl;
    }
    ''')
    text = replace(text, '    StripeStore* ss = new StripeStore(conf);', '''    if (const char* cached = std::getenv("ARCS_REPLAY_PLAN")) {
        arcs_cache::replay(cached, conf->_coorIp);
        delete conf;
        return 0;
    }
    StripeStore* ss = new StripeStore(conf);''')
    return replace(text, '    Coordinator* coor = new Coordinator(conf, ss);',
                   '    arcs_trace::mark(arcs_trace::request);\n    Coordinator* coor = new Coordinator(conf, ss);')


def batch(text):
    text = '#include "plan_cache.hh"\n' + text
    text = replace(text, '    int threadnum = batchtaskmap.size();', '''    arcs_trace::mark(arcs_trace::plan_ready);
    size_t tasks = 0;
    for (const auto& entry : batchtaskmap)
        for (int count : entry.second->_num_list) tasks += count;
    arcs_trace::mark(arcs_trace::plan_tasks, batchtaskmap.size(), tasks);
    int threadnum = batchtaskmap.size();''')
    text = replace(text, '    gettimeofday(&time4, NULL);',
                   '    arcs_trace::mark(arcs_trace::dispatch_done);\n    gettimeofday(&time4, NULL);')
    return replace(text, '    // 3. clean', '''    if (const char* plan = std::getenv("ARCS_SAVE_PLAN")) arcs_cache::save(plan, batchtaskmap);
    if (const char* xml = std::getenv("ARCS_SAVE_XML")) {
        if (_stripe_list.size() != 1 || fail2repair.size() != 1)
            throw std::runtime_error("XML export requires one stripe and one standby");
        arcs_cache::save_placement(xml, _stripe_list.front(), ecn, eck, ecw,
                                   fail2repair.begin()->first, fail2repair.begin()->second);
    }
    // 3. clean''')


def balance(text):
    # Request to graph-ready covers startup, XML parsing and construction of
    # the DAG. The assignment must be measured *before* the consumer can pop
    # the batch. The producer thread can return after task assembly begins.
    def mark_batch(body):
        for name in ('genOfflineColoringForSingleFailure', 'genBalanceColoringForSingleFailure'):
            call = f'                {name}(curstripe, fail_node_id, scenario, loadtable);'
            body = replace(body, call, '                arcs_trace::mark(arcs_trace::init_begin);\n'
                           + call + '\n                arcs_trace::mark(arcs_trace::init_end);')
        return replace(body, '            _batch_queue.push(curbatch);',
                       '            arcs_trace::mark(arcs_trace::placement_ready);\n'
                       '            _batch_queue.push(curbatch);')

    text = function(text, 'void BalanceSolution::genRepairBatchesForSingleFailure_new(', mark_batch)
    call = '        genBalanceColoringForSingleFailure(stripe, fail_node_id, scenario, loadTable);'
    text = replace(text, call, '        arcs_trace::mark(arcs_trace::tune_begin);\n'
                   + call + '\n        arcs_trace::mark(arcs_trace::tune_end);')
    return replace(text, '    vector<int> itm_offline_coloring = getColoringByIdx(fail_block_idx);',
                   '''    vector<int> itm_offline_coloring = getColoringByIdx(fail_block_idx);
    if (itm_offline_coloring.size() != itm_idx.size())
        throw std::runtime_error("offline plan size does not match DAG");''')


def build():
    for item in ('src', 'CMakeLists.txt'):
        if (REFERENCE / item).is_dir():
            shutil.copytree(REFERENCE / item, SOURCE / item, dirs_exist_ok=True)
        else:
            shutil.copy2(REFERENCE / item, SOURCE / item)
    BUILD.mkdir(parents=True, exist_ok=True)
    edits = {
        'src/ParaCoordinator.cc': coordinator,
        'src/common/Worker.cc': worker,
        'src/util/BlockingQueue.hh': queues,
        'src/sol/RepairBatch.cc': batch,
        'src/util/RedisUtil.cc': lambda text: text.replace(
            ', 6379);', ', std::atoi(std::getenv("ARCS_REDIS_PORT")));'),
        'src/ec/NodeBatchTask.cc': lambda text: replace(
            text, '    int count=0;',
            '    arcs_trace::mark(arcs_trace::wire_commands, ip, sendkeys.size() + 1);\n    int count=0;'),
        'src/common/Stripe.cc': lambda text: replace(
            text, '    _ecdag->Concact(to);',
            '    _ecdag->Concact(to);\n    arcs_trace::mark(arcs_trace::graph_ready);'),
        'src/sol/BalanceSolution.cc': balance,
    }
    patch = []
    for name, edit in edits.items():
        path = SOURCE / name
        old = path.read_text()
        new = edit(old)
        path.write_text(new)
        patch.extend(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                          fromfile=f'upstream/{name}', tofile=f'experiment/{name}'))
    (BUILD / 'observations.patch').write_text(''.join(patch))
    commands = [
        ['cmake', '-S', str(SOURCE), '-B', str(BUILD), '-DCMAKE_BUILD_TYPE=Release',
         f'-DCMAKE_CXX_FLAGS=-include {SCRIPTS}/trace.hh -I{SCRIPTS} -I{SOURCE}/src'],
        ['cmake', '--build', str(BUILD), '-j', '12', '--target', 'ParaCoordinator', 'ParaAgent'],
    ]
    for name, cmd in zip(('configure', 'compile'), commands):
        with (BUILD / f'{name}.log').open('w') as log:
            subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True)
    write_json(BUILD / 'manifest.json', {'commands': commands, 'hashes': {
        str(path.relative_to(EXP)): digest(path) for path in (
            BUILD / 'ParaAgent', BUILD / 'ParaCoordinator', BUILD / 'observations.patch',
            SCRIPTS / 'trace.hh', SCRIPTS / 'plan_cache.hh',
        )}})


def build_replay():
    # Link the replay entry point with the same libraries used by the live trials.
    original = (REFERENCE / 'src' / 'ParaCoordinator.cc').read_text()
    updated = coordinator(original)
    destination = BUILD / 'replay-source'
    destination.mkdir(exist_ok=True)
    source = destination / 'ParaCoordinator.cc'
    source.write_text(updated)
    src_build = BUILD / 'src'
    link_file = src_build / 'CMakeFiles/ParaCoordinator.dir/link.txt'
    command = shlex.split(link_file.read_text())
    index = command.index('CMakeFiles/ParaCoordinator.dir/ParaCoordinator.cc.o')
    command[index:index + 1] = ['-std=gnu++11', str(source)]
    command[command.index('-o') + 1] = str(REPLAY)
    with (BUILD / 'replay-compile.log').open('w') as log:
        subprocess.run(command, cwd=src_build, stdout=log, stderr=subprocess.STDOUT, check=True)
    write_json(BUILD / 'replay-manifest.json', {'command': command, 'hashes': {
        str(path.relative_to(EXP)): digest(path) for path in (
            source, REPLAY, BUILD / 'ParaCoordinator', BUILD / 'ParaAgent',
            SCRIPTS / 'trace.hh', SCRIPTS / 'plan_cache.hh',
        )}})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--replay-only', action='store_true', help='reuse the measured build libraries')
    if not parser.parse_args().replay_only:
        build()
    build_replay()
