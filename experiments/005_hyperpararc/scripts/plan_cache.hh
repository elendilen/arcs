#pragma once

#include "ec/NodeBatchTask.hh"
#include "common/Stripe.hh"
#include "trace.hh"
#include <algorithm>
#include <fstream>
#include <iomanip>
#include <memory>
#include <stdexcept>

// The cache stores native task objects before wire encoding. Both paths call
// NodeBatchTask::sendCommands to build and transmit the same Redis commands.
namespace arcs_cache {

// Invert BalanceSolution::genOfflineColoringForSingleFailure using the same
// native intermediate-node order. Call only after waiting for all workers.
inline void save_placement(const char* path, Stripe* stripe, int n, int k, int w,
                           int failed_node, int target_node) {
    const int failed = stripe->getFailBlkIdx(failed_node);
    const auto placement = stripe->getPlacement();
    const auto coloring = stripe->getColoring();
    const auto ids = stripe->getECDAG()->genItmIdxs();
    const int digits = std::to_string(n).size();
    if (failed < 0 || failed >= n || placement.size() != size_t(n))
        throw std::runtime_error("invalid stripe placement");
    std::ofstream out(path);
    out << "<tradeoff>\n"
        << "<attribute><name>code</name><value>Clay</value></attribute>\n"
        << "<attribute><name>ecn</name><value>" << n << "</value></attribute>\n"
        << "<attribute><name>eck</name><value>" << k << "</value></attribute>\n"
        << "<attribute><name>ecw</name><value>" << w << "</value></attribute>\n"
        << "<attribute><name>digits</name><value>" << digits << "</value></attribute>\n"
        << "<attribute><name>point</name><value>" << failed << ":";
    for (const int idx : ids) {
        const int node = coloring.at(idx);
        if (node == -1) {
            out << std::string(digits, 'a');
            continue;
        }
        int logical = failed;
        if (node != target_node && node != stripe->_new_node) {
            const auto it = std::find(placement.begin(), placement.end(), node);
            if (it == placement.end()) throw std::runtime_error("unknown node in coloring");
            logical = it - placement.begin();
        }
        out << std::setfill('0') << std::setw(digits) << logical;
    }
    out << "</value></attribute>\n</tradeoff>\n";
    out.close();
    if (!out) throw std::runtime_error("could not save coloring");
}

inline void put(std::ostream& out, uint32_t value) {
    out.write(reinterpret_cast<const char*>(&value), sizeof(value));
}

inline uint32_t get(std::istream& in) {
    uint32_t value;
    if (!in.read(reinterpret_cast<char*>(&value), sizeof(value)))
        throw std::runtime_error("truncated cached plan");
    return value;
}

inline uint32_t count(std::istream& in, uint32_t max_count = 1000000) {
    uint32_t value = get(in);
    if (value > max_count) throw std::runtime_error("invalid cached plan size");
    return value;
}

inline void put_indices(std::ostream& out, const std::vector<int>& values) {
    put(out, values.size());
    for (int value : values) put(out, value);
}

inline std::vector<int> get_indices(std::istream& in) {
    std::vector<int> values(count(in));
    for (int& value : values) value = get(in);
    return values;
}

inline void put_string(std::ostream& out, const std::string& value) {
    put(out, value.size());
    out.write(value.data(), value.size());
}

inline std::string get_string(std::istream& in) {
    std::string value(count(in, 4096), '\0');
    if (!value.empty() && !in.read(&value[0], value.size()))
        throw std::runtime_error("truncated cached block name");
    return value;
}

inline void put_usage(std::ostream& out, std::pair<bool, bool> usage) {
    put(out, unsigned(usage.first) + 2 * unsigned(usage.second));
}

inline std::pair<bool, bool> get_usage(std::istream& in) {
    const uint32_t usage = count(in, 3);
    return {bool(usage & 1), bool(usage & 2)};
}

inline void save_task(std::ostream& out, const Task& task) {
    put(out, task._type);
    switch (task._type) {
    case 0:
        put_string(out, task._blk_name);
        put_indices(out, task._dagidx_list);
        for (auto usage : task._usage_list) put_usage(out, usage);
        break;
    case 1:
        put_indices(out, task._dagidx_list);
        for (const auto& receivers : task._send_to_list) put_indices(out, receivers);
        break;
    case 2:
        put_indices(out, task._dagidx_list);
        break;
    case 3:
        put(out, task._compute_list.size());
        for (const auto* item : task._compute_list) {
            put(out, item->_dstidx);
            put_indices(out, item->_srclist);
            put_indices(out, item->_coefs);
            put_usage(out, item->_usage);
        }
        break;
    case 4:
        put_indices(out, task._collect_list);
        put_string(out, task._repaired_block);
        break;
    default:
        throw std::runtime_error("unsupported native task type");
    }
}

inline Task* load_task(std::istream& in, int batch, int stripe) {
    std::unique_ptr<Task> task(new Task(batch, stripe));
    task->_type = count(in, 4);
    switch (task->_type) {
    case 0:
        task->_blk_name = get_string(in);
        task->_dagidx_list = get_indices(in);
        for (size_t i = 0; i < task->_dagidx_list.size(); ++i) task->_usage_list.push_back(get_usage(in));
        break;
    case 1:
        task->_dagidx_list = get_indices(in);
        for (size_t i = 0; i < task->_dagidx_list.size(); ++i) task->_send_to_list.push_back(get_indices(in));
        break;
    case 2:
        task->_dagidx_list = get_indices(in);
        break;
    case 3: {
        const uint32_t items = count(in);
        for (uint32_t i = 0; i < items; ++i) {
            int dst = get(in);
            auto src = get_indices(in);
            auto coefficients = get_indices(in);
            auto usage = get_usage(in);
            task->_compute_list.push_back(new ComputeItem(dst, src, coefficients, usage));
        }
        break;
    }
    case 4:
        task->_collect_list = get_indices(in);
        task->_repaired_block = get_string(in);
        break;
    }
    return task.release();
}

inline void save(const char* path, const std::unordered_map<int, NodeBatchTask*>& tasks) {
    std::ofstream out(path, std::ios::binary);
    put(out, 1);
    put(out, tasks.size());
    for (const auto& entry : tasks) {
        const auto* node = entry.second;
        put(out, entry.first);
        put(out, node->_ip);
        put(out, node->_batch_id);
        put_indices(out, node->_stripe_id_list);
        put_indices(out, node->_num_list);
        for (int stripe : node->_stripe_id_list)
            for (const auto* task : node->_taskmap.at(stripe)) save_task(out, *task);
    }
    if (!out) throw std::runtime_error("could not save native plan");
}

inline void replay(const char* path, unsigned int coordinator) {
    arcs_trace::mark(arcs_trace::plan_load);
    std::ifstream in(path, std::ios::binary);
    if (get(in) != 1) throw std::runtime_error("invalid native plan format");
    const uint32_t nodes = count(in, 128);
    std::vector<std::pair<int, std::unique_ptr<NodeBatchTask>>> plan;
    size_t task_count = 0;
    for (uint32_t i = 0; i < nodes; ++i) {
        const int node = get(in);
        const unsigned int ip = get(in);
        const int batch = get(in);
        const auto stripes = get_indices(in);
        const auto counts = get_indices(in);
        if (stripes.size() != counts.size()) throw std::runtime_error("invalid stripe sizes");
        std::unordered_map<int, std::vector<Task*>> tasks;
        for (size_t j = 0; j < stripes.size(); ++j) {
            int stripe = stripes[j];
            task_count += counts[j];
            for (int k = 0; k < counts[j]; ++k) tasks[stripe].push_back(load_task(in, batch, stripe));
        }
        plan.emplace_back(node, std::unique_ptr<NodeBatchTask>(
            new NodeBatchTask(batch, stripes, counts, tasks, ip)));
    }
    arcs_trace::mark(arcs_trace::request);
    arcs_trace::mark(arcs_trace::plan_ready);
    arcs_trace::mark(arcs_trace::plan_tasks, nodes, task_count);
    std::vector<std::thread> threads;
    for (const auto& entry : plan) {
        auto* task = entry.second.get();
        threads.emplace_back([=]{ task->sendCommands(); });
    }
    for (auto& thread : threads) thread.join();
    arcs_trace::mark(arcs_trace::dispatch_done);
    threads.clear();
    for (const auto& entry : plan) {
        auto* task = entry.second.get();
        const int node = entry.first;
        threads.emplace_back([=]{ task->waitFinishFlag(node, coordinator); });
    }
    for (auto& thread : threads) thread.join();
}

}  // namespace arcs_cache
