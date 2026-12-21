// The lightweight control path is derived from NCBlob's centralized repair
// dispatch (repair_failure_domain), without Blob/PG/trace metadata machinery.
#include "core/coord_core.hh"
#include "ec/include/clay_codec.hh"
#include "metrics/recorder.hh"
#include "protocol/BlockCommand.hh"
#include "protocol/comm.hh"
#include "task/Tasks.hh"

#include <algorithm>
#include <chrono>
#include <limits>
#include <map>
#include <set>
#include <stdexcept>
#include <system_error>
#include <utility>
#include <cerrno>
#include <fcntl.h>
#include <unistd.h>

namespace arcs {
namespace {
struct Entry {
  RepairRequest request;
  Json report;
  std::uint64_t memory_bytes = 0;
  Clock::time_point admitted;
  Clock::time_point deadline;
  bool active = false;
  std::set<std::string> helper_nodes;
};

bool is_terminal(const Entry& entry) {
  const auto status = entry.report.at("status").get<std::string>();
  return status == "success" || status == "failed";
}

Json initial_report(const RepairRequest& request) {
  return Json{{"request_id", request.id}, {"stripe_id", request.stripe_id},
      {"lost_index", request.lost_index}, {"target_node", request.target_node},
      {"output_key", request.output_key}, {"status", "pending"}, {"error", ""},
      {"expected_sha256", ""}, {"actual_sha256", ""}, {"helper_count", 0},
      {"helper_bytes", 0}, {"estimated_memory_bytes", 0},
      {"timings_ms", {{"queue", 0.0}, {"planning", 0.0}, {"decision", 0.0},
                      {"dispatch", 0.0}, {"active", 0.0}, {"end_to_end", 0.0}}},
      {"worker_timings", Json::object()}, {"helper_results", Json::array()}};
}

bool hash_is_valid(const std::string& digest) {
  return digest.size() == 64 && std::all_of(digest.begin(), digest.end(),
      [](unsigned char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); });
}
} // namespace

Coordinator::Coordinator(SystemConfig config, Manifest manifest,
                         std::vector<RepairRequest> requests,
                         std::unique_ptr<scheduler::Policy> policy)
    : config_(std::move(config)), manifest_(std::move(manifest)),
      requests_(std::move(requests)), policy_(std::move(policy)) {
  if (!policy_) throw std::invalid_argument("a scheduling policy is required");
}

bool Coordinator::run(const std::filesystem::path& results_path) {
  // A direct CLI invocation has the same no-overwrite guarantee as run_local.
  // Reserve the output atomically: neither an earlier result nor a config or
  // manifest accidentally passed as output may be truncated by the first save.
  if (results_path.empty()) throw std::invalid_argument("empty result path");
  if (!results_path.parent_path().empty())
    std::filesystem::create_directories(results_path.parent_path());
  auto temporary = results_path; temporary += ".tmp";
  if (std::filesystem::exists(std::filesystem::symlink_status(temporary)))
    throw std::runtime_error("result temporary path already exists; use a fresh output path");
  const int output_fd = ::open(results_path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (output_fd < 0)
    throw std::system_error(errno, std::generic_category(), "cannot exclusively create result path");
  ::close(output_fd);
  const auto begin = Clock::now();
  Recorder recorder(std::filesystem::path(config_.metrics_dir) / "coordinator.jsonl",
                    config_.run_id, "coordinator");
  std::vector<Entry> entries;
  entries.reserve(requests_.size());
  for (const auto& request : requests_) {
    Entry entry{};
    entry.request = request;
    entry.report = initial_report(request);
    entries.push_back(std::move(entry));
    recorder.emit(Json{{"event", "request_start"}, {"request_id", request.id},
        {"start_ns", std::chrono::duration_cast<std::chrono::nanoseconds>(begin.time_since_epoch()).count()}});
  }
  auto document = Json{{"schema_version", 1}, {"run_id", config_.run_id},
      {"policy", policy_->name()}, {"requests", Json::array()},
      {"summary", Json::object()},
      {"time_definition", "coordinator monotonic wall time; worker phases overlap and are not summed"}};
  std::size_t inflight = 0;
  std::uint64_t reserved = 0;
  std::map<std::string, std::uint64_t> reserved_by_node;

  const auto persist = [&] {
    document["requests"] = Json::array();
    std::size_t success = 0, failed = 0, pending = 0, running = 0;
    for (const auto& entry : entries) {
      document["requests"].push_back(entry.report);
      const auto status = entry.report.at("status").get<std::string>();
      success += status == "success";
      failed += status == "failed";
      pending += status == "pending";
      running += status == "running";
    }
    document["summary"] = Json{{"requested", entries.size()}, {"success", success},
        {"failed", failed}, {"pending", pending}, {"running", running},
        {"elapsed_ms", elapsed_ms(begin)}, {"max_inflight", config_.max_inflight},
        {"memory_budget_bytes", config_.memory_budget_bytes},
        {"status", pending || running ? "running" : (failed || entries.empty() ? "failed" : "success")}};
    write_json(results_path, document);
  };

  const auto finish = [&](Entry& entry, bool success, const std::string& error) {
    if (is_terminal(entry)) return;
    if (entry.active) {
      --inflight;
      reserved -= entry.memory_bytes;
      reserved_by_node[entry.request.target_node] -= entry.memory_bytes;
      entry.report["timings_ms"]["active"] = elapsed_ms(entry.admitted);
      entry.active = false;
    }
    entry.report["status"] = success ? "success" : "failed";
    entry.report["error"] = error;
    const auto completed = Clock::now();
    entry.report["timings_ms"]["end_to_end"] =
        std::chrono::duration<double,std::milli>(completed-begin).count();
    recorder.emit(Json{{"event", "request_complete"}, {"request_id", entry.request.id},
        {"status", entry.report["status"]}, {"error", error},
        {"end_ns", std::chrono::duration_cast<std::chrono::nanoseconds>(completed.time_since_epoch()).count()},
        {"end_to_end_ms", entry.report["timings_ms"]["end_to_end"]}});
    // Every completion is an atomically replaced JSON snapshot. A later failed
    // request must not erase results that have already completed.
    persist();
  };

  persist();
  try {
    if (config_.run_id != manifest_.run_id)
      throw std::invalid_argument("configuration and manifest run_id differ");
    if (entries.empty()) throw std::invalid_argument("no repair requests supplied");
    if (!config_.max_inflight || !config_.memory_budget_bytes)
      throw std::invalid_argument("concurrency and memory budgets must be positive");

    std::map<std::string, std::size_t> id_counts;
    std::map<std::pair<std::string, std::string>, std::size_t> output_counts;
    std::map<std::string, std::set<int>> lost_by_stripe;
    std::set<std::pair<std::string, std::string>> inputs;
    for (const auto& stripe : manifest_.stripes) {
      for (const auto& block : stripe.blocks) {
        const auto& node = find_node(config_, block.node_id);
        inputs.emplace(node.data_dir, block.key);
      }
    }
    for (const auto& entry : entries) {
      ++id_counts[entry.request.id];
      lost_by_stripe[entry.request.stripe_id].insert(entry.request.lost_index);
      try {
        const auto& node = find_node(config_, entry.request.target_node);
        ++output_counts[{node.data_dir, entry.request.output_key}];
      } catch (const std::exception&) { /* Record the precise request error below. */ }
    }

    // Preflight oversized work before the policy loop: a request that can never
    // fit must fail explicitly, not leave FIFO waiting indefinitely.
    for (auto& entry : entries) {
      const auto preflight_start = Clock::now();
      try {
        const auto& request = entry.request;
        validate_token(request.id, "request id");
        validate_token(request.output_key, "output key");
        if (id_counts.at(request.id) != 1)
          throw std::invalid_argument("duplicate request id");
        if (lost_by_stripe.at(request.stripe_id).size() != 1)
          throw std::invalid_argument("each stripe may have only one missing block in a run");
        if (request.timeout_ms <= 0)
          throw std::invalid_argument("repair timeout must be positive");
        const auto& node = find_node(config_, request.target_node);
        const auto output = std::make_pair(node.data_dir, request.output_key);
        if (output_counts.at(output) != 1)
          throw std::invalid_argument("duplicate recovery output key");
        if (inputs.contains(output))
          throw std::invalid_argument("recovery output would overwrite an original block");
        const auto& stripe = find_stripe(manifest_, request.stripe_id);
        const auto parameters = codec::get_parameters(stripe.k, stripe.m, stripe.block_bytes);
        const auto& lost = find_block(stripe, request.lost_index);
        if (!hash_is_valid(lost.sha256))
          throw std::invalid_argument("missing block must have an expected SHA-256 digest");
        entry.report["expected_sha256"] = lost.sha256;
        entry.memory_bytes = codec::estimate_repair_memory(parameters);
        entry.report["estimated_memory_bytes"] = entry.memory_bytes;
        if (entry.memory_bytes > config_.memory_budget_bytes)
          throw std::invalid_argument("repair cannot fit the coordinator memory budget");
        if (entry.memory_bytes > config_.worker_memory_bytes)
          throw std::invalid_argument("repair cannot fit the destination worker memory budget");
      } catch (const std::exception& error) {
        finish(entry, false, std::string("preflight: ") + error.what());
      }
      entry.report["timings_ms"]["preflight"] = elapsed_ms(preflight_start);
      recorder.duration(entry.request.id, "preflight", preflight_start);
    }

    RedisConnection results(config_.control, config_.io_timeout_ms);
    results.erase(result_key(config_));
    bool stop_admission = false;
    while (std::any_of(entries.begin(), entries.end(),
                       [](const Entry& entry) { return !is_terminal(entry); })) {
      if (stop_admission) {
        for (auto& entry : entries)
          if (!entry.active && !is_terminal(entry))
            finish(entry, false, "not launched after an earlier execution failure");
      }

      scheduler::State state;
      state.inflight = inflight;
      state.reserved_memory_bytes = reserved;
      state.max_inflight = config_.max_inflight;
      state.memory_budget_bytes = config_.memory_budget_bytes;
      state.worker_memory_budget_bytes = config_.worker_memory_bytes;
      state.reserved_by_node = reserved_by_node;
      if (!stop_admission) {
        for (const auto& entry : entries)
          if (!entry.active && !is_terminal(entry))
            state.ready.push_back({entry.request, entry.memory_bytes});
      }
      if (!state.ready.empty()) {
        const auto decision_start = Clock::now();
        const auto action = policy_->choose(state);
        const auto decision_ms = elapsed_ms(decision_start);
        scheduler::validate_action(state, action);
        recorder.duration("policy", "decision", decision_start,
                          Json{{"selected", action.request_ids}, {"policy", policy_->name()}});
        if (action.request_ids.empty() && !inflight)
          throw std::runtime_error("policy returned no action although admissible work is ready");
        for (const auto& id : action.request_ids) {
          auto& entry = *std::find_if(entries.begin(), entries.end(),
              [&](const Entry& candidate) { return candidate.request.id == id; });
          const auto launch_start = Clock::now();
          entry.report["timings_ms"]["queue"] = elapsed_ms(begin);
          entry.report["timings_ms"]["decision"] = decision_ms;
          entry.admitted = launch_start;
          entry.deadline = launch_start + std::chrono::milliseconds(entry.request.timeout_ms);
          entry.active = true;
          ++inflight;
          reserved += entry.memory_bytes;
          reserved_by_node[entry.request.target_node] += entry.memory_bytes;
          entry.report["status"] = "running";
          try {
            const auto planning_start = Clock::now();
            const auto plan = task::build_plan(config_, find_stripe(manifest_, entry.request.stripe_id),
                                                entry.request);
            entry.report["timings_ms"]["planning"] = elapsed_ms(planning_start);
            recorder.duration(id, "planning", planning_start,
                Json{{"helper_count", plan.reads.size()}, {"alpha", plan.parameters.alpha}});
            entry.report["helper_count"] = plan.reads.size();
            entry.report["helper_bytes"] = plan.helper_bytes;
            entry.report["alpha"] = plan.parameters.alpha;
            entry.report["block_bytes"] = plan.parameters.block_bytes;
            for (const auto& helper : plan.repair.helpers) entry.helper_nodes.insert(helper.node_id);

            const auto dispatch_start = Clock::now();
            const auto send = [&](const BlockCommand& command) {
              const auto command_start = Clock::now();
              const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
                  entry.deadline - Clock::now()).count();
              if (remaining <= 0) throw std::runtime_error("deadline expired before dispatch completed");
              const auto timeout = static_cast<int>(std::min<std::int64_t>(config_.io_timeout_ms, remaining));
              RedisConnection connection(find_node(config_, command.node_id).redis, timeout);
              const auto wire = serialize_command(command);
              connection.push(command_key(config_, command.node_id), wire,
                              config_.data_ttl_seconds);
              const auto command_end = Clock::now();
              recorder.interval(id, "command_dispatch", command_start, command_end,
                  Json{{"command_role", command.kind}, {"block_index", command.block_index},
                       {"destination_node", command.node_id}, {"wire_bytes", wire.size()}});
            };
            // All helper reads are submitted before the destination gather task.
            // Colocated nodes also have separate fixed read/repair pools, so
            // waiting destinations cannot starve their own helper reads.
            for (const auto& command : plan.reads) send(command);
            send(plan.repair);
            entry.report["timings_ms"]["dispatch"] = elapsed_ms(dispatch_start);
            recorder.duration(id, "dispatch", dispatch_start,
                              Json{{"command_count", plan.reads.size() + 1}});
            persist();
          } catch (const std::exception& error) {
            finish(entry, false, std::string("dispatch: ") + error.what());
            stop_admission = true;
            break;
          }
        }
      }

      for (auto& entry : entries) {
        if (entry.active && Clock::now() >= entry.deadline) {
          finish(entry, false, "repair deadline exceeded");
          stop_admission = true;
        }
      }
      if (!inflight) continue;

      auto wait = std::chrono::milliseconds(200);
      for (const auto& entry : entries) {
        if (!entry.active) continue;
        const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
            entry.deadline - Clock::now());
        wait = std::min(wait, std::max(std::chrono::milliseconds(1), remaining));
      }
      const auto wire = results.pop(result_key(config_), wait);
      if (!wire) continue;
      const auto result_received = Clock::now();
      const auto result = deserialize_result(*wire);
      recorder.emit(Json{{"event", "result_received"}, {"request_id", result.request_id},
          {"role", result.role}, {"source_node", result.node_id},
          {"received_ns", std::chrono::duration_cast<std::chrono::nanoseconds>(result_received.time_since_epoch()).count()}});
      if (result.run_id != config_.run_id) {
        recorder.emit(Json{{"event", "ignored_result"}, {"reason", "different run_id"}});
        continue;
      }
      const auto found = std::find_if(entries.begin(), entries.end(),
          [&](const Entry& entry) { return entry.request.id == result.request_id; });
      if (found == entries.end() || !found->active) {
        recorder.emit(Json{{"event", "ignored_result"}, {"request_id", result.request_id},
                           {"reason", "unknown or completed request"}});
        continue;
      }
      auto& entry = *found;
      if (result.role == "read" && entry.helper_nodes.contains(result.node_id)) {
        entry.report["helper_results"].push_back(Json(result));
        if (!result.success) {
          finish(entry, false, std::string("helper failed: ") + result.error);
          stop_admission = true;
        }
      } else if (result.role == "repair" && result.node_id == entry.request.target_node) {
        entry.report["worker_timings"] = result.timings;
        entry.report["actual_sha256"] = result.sha256;
        if (!result.success) {
          finish(entry, false, std::string("destination failed: ") + result.error);
          stop_admission = true;
        } else if (result.output_key != entry.request.output_key ||
                   result.bytes != find_stripe(manifest_, entry.request.stripe_id).block_bytes ||
                   result.sha256 != entry.report.at("expected_sha256").get<std::string>()) {
          finish(entry, false, "destination output metadata or SHA-256 does not match manifest");
          stop_admission = true;
        } else {
          finish(entry, true, "");
        }
      } else {
        finish(entry, false, "result role or node does not match the dispatched request");
        stop_admission = true;
      }
    }
  } catch (const std::exception& error) {
    document["error"] = error.what();
    for (auto& entry : entries)
      if (!is_terminal(entry)) finish(entry, false, std::string("coordinator: ") + error.what());
  }
  persist();
  return !entries.empty() && std::all_of(entries.begin(), entries.end(),
      [](const Entry& entry) { return entry.report.at("status") == "success"; });
}
} // namespace arcs
