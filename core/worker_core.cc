// Adapted from reference/NCBlob/core/worker_core.cc. The actual work remains
// doReadClay -> Redis, then doFetch -> doCompute -> doWrite. This version adds
// request-scoped keys/results, bounded admission/waits, and explicit file sync.
#include "core/worker_core.hh"
#include "ec/include/clay_codec.hh"
#include "protocol/comm.hh"

#include <algorithm>
#include <fstream>
#include <iostream>
#include <limits>
#include <set>
#include <stdexcept>

namespace arcs {
namespace {
void require(bool condition, const std::string& message) {
  if (!condition) throw std::invalid_argument(message);
}

struct IoSnapshot {
  std::map<std::string, std::uint64_t> counters;
  bool available = false;
};

IoSnapshot process_io() {
  // A process-wide sample, not per-thread accounting. Experiment 001 has one
  // request in flight and one source block per helper process. Keep the scope
  // in the trace so concurrent runs cannot silently interpret it per request.
  IoSnapshot sample;
  std::ifstream file("/proc/self/io");
  std::string key;
  std::uint64_t value = 0;
  while (file >> key >> value) {
    if (!key.empty() && key.back() == ':') key.pop_back();
    sample.counters.emplace(std::move(key), value);
  }
  sample.available = sample.counters.contains("read_bytes");
  return sample;
}

Json io_delta(const IoSnapshot& before, const IoSnapshot& after) {
  Json fields{{"io_accounting_scope", "process_delta"},
              {"storage_read_bytes", nullptr}, {"process_rchar", nullptr},
              {"process_syscr", nullptr}};
  if (!before.available || !after.available) {
    fields["io_accounting_error"] = "/proc/self/io unavailable";
    return fields;
  }
  for (const auto& [counter, output] : std::map<std::string,std::string>{
           {"read_bytes", "storage_read_bytes"}, {"rchar", "process_rchar"},
           {"syscr", "process_syscr"}}) {
    const auto first = before.counters.find(counter);
    const auto last = after.counters.find(counter);
    if (first != before.counters.end() && last != after.counters.end() &&
        last->second >= first->second)
      fields[output] = last->second - first->second;
  }
  return fields;
}

TaskResult initial_result(const SystemConfig& config, const Node& node,
                          const BlockCommand& command) {
  TaskResult result;
  result.run_id = config.run_id;
  result.request_id = command.request_id;
  result.node_id = node.id;
  result.role = command.kind;
  result.output_key = command.output_key;
  return result;
}
} // namespace

BlockWorker::BlockWorker(SystemConfig config, std::string node_id)
    : config_(std::move(config)), node_(find_node(config_, node_id)),
      store_(node_.data_dir),
      recorder_(std::filesystem::path(config_.metrics_dir)/(node_.id+".jsonl"),
                config_.run_id, node_.id),
      read_pool_(static_cast<BS::concurrency_t>(std::max(1, config_.worker_threads-1))),
      repair_pool_(1) {
  require(config_.worker_threads >= 2, "workers require at least two configured threads");
}

BlockWorker::~BlockWorker() {
  // Also drain on a receive-connection exception. Pool threads must finish
  // before the budget mutex, stop flags, store and recorder are destroyed.
  stopping_.store(true,std::memory_order_relaxed);
  read_pool_.wait();
  repair_pool_.wait();
}

void BlockWorker::validate_command(const BlockCommand& c) const {
  require(c.run_id == config_.run_id, "command run_id does not match this worker");
  require(c.node_id == node_.id, "command addressed to a different worker");
  require(c.kind == "read" || c.kind == "repair" || c.kind == "shutdown", "unknown command kind");
  if (c.kind == "shutdown") return;
  validate_token(c.request_id, "request id");
  validate_token(c.stripe_id, "stripe id");
  require(c.timeout_ms > 0, "command timeout must be positive");
  const auto p = codec::get_parameters(c.k, c.m, c.block_bytes);
  require(c.subchunk_bytes == p.subchunk_bytes, "command has incorrect subchunk size");
  require(c.lost_index >= 0 && c.lost_index < c.k+c.m, "invalid lost block index");
  if (c.kind == "read") {
    require(c.block_index >= 0 && c.block_index < c.k+c.m && c.block_index != c.lost_index,
            "a helper cannot read the failed block");
    store_.path_for(c.source_key); // Reject path traversal before queue admission.
    require(c.data_key == arcs::data_key(config_, c.request_id, c.block_index),
            "helper data key does not match the request and block");
    require(c.offsets.size() == p.alpha/static_cast<std::uint64_t>(c.m),
            "helper command must request exactly alpha/m subchunks");
    std::uint64_t previous_end = 0;
    for (const auto offset : c.offsets) {
      require(offset >= previous_end && offset <= p.block_bytes &&
                  p.subchunk_bytes <= p.block_bytes-offset,
              "helper offsets overlap or exceed the block");
      require(offset % p.subchunk_bytes == 0, "helper offset is not a subchunk boundary");
      previous_end = offset+p.subchunk_bytes;
    }
  } else {
    require(c.block_index == c.lost_index, "repair destination differs from the lost block");
    store_.path_for(c.output_key);
    require(c.helpers.size() == static_cast<std::size_t>(p.d), "repair requires every healthy helper");
    std::set<int> seen;
    for (const auto& h : c.helpers) {
      const auto& source_node = find_node(config_, h.node_id);
      require(h.block_index >= 0 && h.block_index < c.k+c.m &&
                  h.block_index != c.lost_index && seen.insert(h.block_index).second,
              "invalid or duplicate helper block");
      require(h.expected_bytes == c.block_bytes/static_cast<std::uint64_t>(c.m),
              "helper must provide exactly one quarter block");
      require(h.data_key == arcs::data_key(config_, c.request_id, h.block_index),
              "repair helper key does not match the request");
      require(h.redis.host == source_node.redis.host && h.redis.port == source_node.redis.port &&
                  h.redis.password == source_node.redis.password,
              "helper endpoint differs from the node configuration");
    }
  }
}

std::uint64_t BlockWorker::memory_estimate(const BlockCommand& c) const {
  if (c.kind == "repair")
    return codec::estimate_repair_memory(codec::get_parameters(c.k,c.m,c.block_bytes));
  // Payload plus MessagePack/Redis copies and command-offset storage. This is
  // admission accounting, not an operating-system RSS guarantee.
  return 4*(c.block_bytes/static_cast<std::uint64_t>(c.m)) +
      3*c.offsets.size()*sizeof(std::uint64_t) + 4*1024*1024ULL;
}

void BlockWorker::check_deadline(Clock::time_point deadline) const {
  if (stopping_.load(std::memory_order_relaxed) ||
      (external_stop_ && external_stop_->load(std::memory_order_relaxed)))
    throw std::runtime_error("worker stopping");
  if (Clock::now() >= deadline) throw std::runtime_error("worker task deadline exceeded");
}

int BlockWorker::connection_timeout(Clock::time_point deadline) const {
  check_deadline(deadline);
  const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline-Clock::now()).count();
  return static_cast<int>(std::max<std::int64_t>(1, std::min<std::int64_t>(config_.io_timeout_ms,left)));
}

void BlockWorker::phase(TaskResult& result, const std::string& name,
                        Clock::time_point start, Json fields) {
  const auto end = Clock::now();
  result.timings[name] = std::chrono::duration<double,std::milli>(end-start).count();
  fields["role"] = result.role;
  recorder_.interval(result.request_id, name, start, end, std::move(fields));
}

void BlockWorker::read_and_publish(const BlockCommand& c, Clock::time_point deadline,
                                  TaskResult& result) {
  check_deadline(deadline);
  const auto io_before = process_io();
  const auto start = Clock::now();
  require(store_.size(c.source_key) == c.block_bytes, "source block size differs from the manifest");
  Bytes payload(c.block_bytes/static_cast<std::uint64_t>(c.m));
  std::size_t position = 0;
  for (const auto offset : c.offsets) {
    check_deadline(deadline);
    // Intentionally retain NCBlob's one open/seek/read_exact per subchunk.
    // Consecutive ranges are not merged behind the experiment's back.
    store_.read_range(c.source_key,
        std::span<char>(payload.data()+position,static_cast<std::size_t>(c.subchunk_bytes)), offset);
    position += static_cast<std::size_t>(c.subchunk_bytes);
  }
  const auto read_end = Clock::now();
  const auto io_after = process_io();
  result.bytes = payload.size();
  auto read_fields = io_delta(io_before, io_after);
  read_fields.update(Json{{"role","read"},{"block_index",c.block_index},
      {"data_key",c.data_key},{"read_operations",c.offsets.size()},
      {"logical_bytes",payload.size()}});
  result.timings["read"] = std::chrono::duration<double,std::milli>(read_end-start).count();
  recorder_.interval(c.request_id,"read",start,read_end,std::move(read_fields));
  check_deadline(deadline);
  const auto push_start = Clock::now();
  const auto connect_start = Clock::now();
  RedisConnection local(node_.redis,connection_timeout(deadline));
  phase(result,"data_connect",connect_start,
        Json{{"block_index",c.block_index},{"data_key",c.data_key}});
  const auto pack_start = Clock::now();
  auto message = serialize_data(DataPacket{true,"",std::move(payload)});
  phase(result,"data_pack",pack_start,
        Json{{"block_index",c.block_index},{"data_key",c.data_key},{"wire_bytes",message.size()}});
  // Redis makes the packet visible during this RPC. Its exact enqueue instant
  // lies inside [start,end]; analysis must not equate RPC return with readiness.
  const auto publish_start = Clock::now();
  local.push(c.data_key,message,config_.data_ttl_seconds);
  const auto publish_end = Clock::now();
  result.timings["data_publish"] =
      std::chrono::duration<double,std::milli>(publish_end-publish_start).count();
  recorder_.interval(c.request_id,"data_publish",publish_start,publish_end,
      Json{{"role","read"},{"block_index",c.block_index},{"data_key",c.data_key},
           {"wire_bytes",message.size()}});
  phase(result,"push",push_start,Json{{"block_index",c.block_index},
      {"data_key",c.data_key},{"wire_bytes",message.size()}});
}

void BlockWorker::fetch_compute_write(const BlockCommand& c, Clock::time_point deadline,
                                     TaskResult& result) {
  check_deadline(deadline);
  std::map<int,Bytes> inputs;
  const auto fetch_start = Clock::now();
  for (const auto& h : c.helpers) {
    check_deadline(deadline);
    const auto helper_start = Clock::now();
    const auto connect_start = Clock::now();
    RedisConnection source(h.redis,connection_timeout(deadline));
    recorder_.duration(c.request_id,"helper_connect",connect_start,
        Json{{"role","repair"},{"block_index",h.block_index},
             {"helper_node",h.node_id},{"data_key",h.data_key}});
    std::optional<Bytes> message;
    const auto wait_start = Clock::now();
    while (!message) {
      check_deadline(deadline);
      const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline-Clock::now());
      message = source.pop(h.data_key,std::max(std::chrono::milliseconds(1),
          std::min(std::chrono::milliseconds(200),left)));
    }
    const auto wait_end = Clock::now();
    recorder_.interval(c.request_id,"helper_wait",wait_start,wait_end,
        Json{{"role","repair"},{"block_index",h.block_index},
             {"helper_node",h.node_id},{"data_key",h.data_key}});
    const auto unpack_start = Clock::now();
    auto packet = deserialize_data(*message);
    if (!packet.success) throw std::runtime_error("helper "+h.node_id+" failed: "+packet.error);
    require(packet.data.size() == h.expected_bytes, "received helper payload has incorrect size");
    const auto logical_bytes = packet.data.size();
    inputs.emplace(h.block_index,std::move(packet.data));
    recorder_.duration(c.request_id,"helper_unpack",unpack_start,
        Json{{"role","repair"},{"block_index",h.block_index},
             {"helper_node",h.node_id},{"data_key",h.data_key},{"logical_bytes",logical_bytes}});
    recorder_.duration(c.request_id,"helper_fetch",helper_start,
        Json{{"role","repair"},{"block_index",h.block_index},
             {"helper_node",h.node_id},{"data_key",h.data_key},{"logical_bytes",logical_bytes}});
  }
  phase(result,"fetch",fetch_start);

  check_deadline(deadline);
  const auto decode_start = Clock::now();
  const auto p = codec::get_parameters(c.k,c.m,c.block_bytes);
  // A fresh codec receives only independent packed helper payloads, never the
  // original failed file or encoder state. Internal Clay compute is unchanged.
  auto repaired = codec::repair(p,c.lost_index,inputs);
  phase(result,"decode",decode_start,Json{{"helper_count",inputs.size()},
      {"helper_bytes",static_cast<std::uint64_t>(p.d)*c.block_bytes/c.m},
      {"block_index",c.block_index}});
  inputs.clear();
  check_deadline(deadline);
  result.bytes = repaired.size();
  const auto hash_start = Clock::now();
  result.sha256 = arcs::sha256(repaired);
  phase(result,"hash",hash_start,Json{{"block_index",c.block_index}});

  const auto write_start = Clock::now();
  store_.write_new(c.output_key,repaired);
  phase(result,"write",write_start,Json{{"logical_bytes",repaired.size()},{"block_index",c.block_index}});
  check_deadline(deadline);
  const auto sync_start = Clock::now();
  store_.sync(c.output_key);
  phase(result,"sync",sync_start,Json{{"block_index",c.block_index}});
  check_deadline(deadline);
}

void BlockWorker::send_result(const TaskResult& result, int timeout_ms) {
  RedisConnection control(config_.control,timeout_ms);
  const auto message = serialize_result(result);
  control.push(result_key(config_),message,config_.data_ttl_seconds);
}

void BlockWorker::report_failure(const BlockCommand& c, const std::string& error,
                               TaskResult result) noexcept {
  try {
    if (c.run_id != config_.run_id || c.node_id != node_.id || c.request_id.empty()) {
      // A stale/malformed command is a local protocol error. Never relabel it
      // as a failure of a same-named request belonging to the current run.
      recorder_.emit(Json{{"event","command_rejected"},{"error",error}});
      return;
    }
    if (result.request_id.empty()) result = initial_result(config_,node_,c);
    result.success = false;
    result.error = c.kind == "read" ? "block "+std::to_string(c.block_index)+": "+error : error;
    // A failed helper must wake the target's data wait, not merely notify the
    // coordinator. Restrict the publication to this worker's request key.
    if (c.kind == "read" && c.run_id == config_.run_id && c.block_index >= 0 &&
        c.data_key == arcs::data_key(config_,c.request_id,c.block_index)) {
      try {
        RedisConnection local(node_.redis,std::min(config_.io_timeout_ms,1000));
        const auto packet = serialize_data(DataPacket{false,result.error,{}});
        local.push(c.data_key,packet,config_.data_ttl_seconds);
      } catch (const std::exception& failure) {
        std::cerr << "worker " << node_.id << " cannot publish helper failure: " << failure.what() << '\n';
      }
    }
    try { send_result(result,std::min(config_.io_timeout_ms,1000)); }
    catch (const std::exception& failure) {
      std::cerr << "worker " << node_.id << " cannot report task failure: " << failure.what() << '\n';
    }
    recorder_.emit(Json{{"event","task_failed"},{"request_id",c.request_id},
        {"role",c.kind},{"error",error}});
  } catch (const std::exception& failure) {
    std::cerr << "worker " << node_.id << " failure reporting ended: " << failure.what() << '\n';
  } catch (...) {
    std::cerr << "worker failure reporting ended with an unknown exception\n";
  }
}

void BlockWorker::execute(const BlockCommand& c, Clock::time_point received,
                          Clock::time_point admitted, Clock::time_point deadline,
                          std::uint64_t reservation) noexcept {
  auto result = initial_result(config_,node_,c);
  try {
    const auto execute_start = Clock::now();
    recorder_.interval(c.request_id,"task_queue",admitted,execute_start,
        Json{{"role",c.kind},{"block_index",c.block_index}});
    phase(result,"worker_queue",received);
    if (c.kind == "read") read_and_publish(c,deadline,result);
    else fetch_compute_write(c,deadline,result);
    result.success = true;
    const auto report_start = Clock::now();
    send_result(result,connection_timeout(deadline));
    recorder_.duration(c.request_id,"result",report_start,
        Json{{"role",c.kind},{"block_index",c.block_index},{"success",true}});
  } catch (const std::exception& error) {
    report_failure(c,error.what(),std::move(result));
  } catch (...) {
    report_failure(c,"unknown worker task failure",std::move(result));
  }
  std::lock_guard<std::mutex> lock(budget_mutex_);
  reserved_memory_ -= reservation;
  --outstanding_;
}

void BlockWorker::run(std::atomic_bool& stop_requested) {
  external_stop_ = &stop_requested;
  RedisConnection receiver(node_.redis,config_.io_timeout_ms);
  if (!receiver.ping()) throw std::runtime_error("worker Redis did not answer PING");
  recorder_.emit(Json{{"event","worker_ready"},{"worker_threads",config_.worker_threads},
      {"helper_threads",config_.worker_threads-1},{"repair_threads",1},
      {"queue_limit",config_.worker_queue_limit},{"memory_budget_bytes",config_.worker_memory_bytes}});
  while (!stop_requested.load(std::memory_order_relaxed) && !stopping_.load(std::memory_order_relaxed)) {
    auto message = receiver.pop(command_key(config_,node_.id),std::chrono::milliseconds(200));
    if (!message) continue;
    const auto received = Clock::now();
    BlockCommand c;
    try {
      c = deserialize_command(*message);
      validate_command(c);
      if (c.kind == "shutdown") { stopping_.store(true,std::memory_order_relaxed); break; }
      const auto reserve = memory_estimate(c);
      // Allocate/copy before reserving resources. If allocation or admission
      // fails, the original command is still available for a correlated error.
      auto command = std::make_shared<BlockCommand>(c);
      {
        std::lock_guard<std::mutex> lock(budget_mutex_);
        require(outstanding_ < config_.worker_queue_limit+static_cast<std::size_t>(config_.worker_threads),
                "worker task queue limit reached");
        require(reserve <= config_.worker_memory_bytes &&
                    reserved_memory_ <= config_.worker_memory_bytes-reserve,
                "worker memory admission rejected the task");
        reserved_memory_ += reserve;
        ++outstanding_;
      }
      const auto admitted = Clock::now();
      const auto deadline = received+std::chrono::milliseconds(c.timeout_ms);
      try {
        recorder_.interval(c.request_id,"command_management",received,admitted,
            Json{{"role",c.kind},{"block_index",c.block_index},{"data_key",c.data_key}});
        auto job = [this,command,received,admitted,deadline,reserve] {
          execute(*command,received,admitted,deadline,reserve);
        };
        if (command->kind == "read") read_pool_.detach_task(std::move(job));
        else repair_pool_.detach_task(std::move(job));
      } catch (...) {
        { std::lock_guard<std::mutex> lock(budget_mutex_);
          reserved_memory_ -= reserve; --outstanding_; }
        throw;
      }
    } catch (const std::exception& error) {
      report_failure(c,error.what());
    }
  }
  // The pools contain only complete jobs, not producer/consumer stages waiting
  // on each other. Queue deadlines and short data polls bound shutdown waits.
  stopping_.store(true,std::memory_order_relaxed);
  read_pool_.wait();
  repair_pool_.wait();
  recorder_.emit(Json{{"event","worker_stopped"}});
}
} // namespace arcs
