#include "scheduler/policy.hh"

#include <algorithm>
#include <set>
#include <stdexcept>

namespace arcs::scheduler {
Action FifoPolicy::choose(const State& state) {
  Action action;
  if (state.inflight >= state.max_inflight ||
      state.reserved_memory_bytes > state.memory_budget_bytes) return action;
  auto free_slots = state.max_inflight - state.inflight;
  auto free_memory = state.memory_budget_bytes - state.reserved_memory_bytes;
  auto node_reserved = state.reserved_by_node;
  for (const auto& candidate : state.ready) {
    // Strict FIFO: do not skip a temporarily blocked head request. Calls return
    // immediately; completion handling continues while waiting for admission.
    if (action.request_ids.size() == free_slots ||
        candidate.memory_bytes > free_memory) break;
    auto& target_reserved = node_reserved[candidate.request.target_node];
    if (target_reserved > state.worker_memory_budget_bytes ||
        candidate.memory_bytes > state.worker_memory_budget_bytes - target_reserved) break;
    action.request_ids.push_back(candidate.request.id);
    free_memory -= candidate.memory_bytes;
    target_reserved += candidate.memory_bytes;
  }
  return action;
}

void validate_action(const State& state, const Action& action) {
  if (state.inflight > state.max_inflight ||
      action.request_ids.size() > state.max_inflight - state.inflight)
    throw std::invalid_argument("policy action exceeds the in-flight limit");
  if (state.reserved_memory_bytes > state.memory_budget_bytes)
    throw std::invalid_argument("current memory reservation exceeds the budget");
  auto free_memory = state.memory_budget_bytes - state.reserved_memory_bytes;
  auto node_reserved = state.reserved_by_node;
  std::set<std::string> selected;
  for (const auto& id : action.request_ids) {
    if (!selected.insert(id).second)
      throw std::invalid_argument("policy selected a request more than once");
    const auto it = std::find_if(state.ready.begin(), state.ready.end(),
        [&](const Candidate& item) { return item.request.id == id; });
    if (it == state.ready.end())
      throw std::invalid_argument("policy selected a request that is not ready");
    if (it->memory_bytes > free_memory)
      throw std::invalid_argument("policy action exceeds the memory budget");
    auto& target_reserved = node_reserved[it->request.target_node];
    if (target_reserved > state.worker_memory_budget_bytes ||
        it->memory_bytes > state.worker_memory_budget_bytes - target_reserved)
      throw std::invalid_argument("policy action exceeds the destination worker memory budget");
    free_memory -= it->memory_bytes;
    target_reserved += it->memory_bytes;
  }
}

std::unique_ptr<Policy> make_fifo_policy() {
  return std::make_unique<FifoPolicy>();
}
} // namespace arcs::scheduler
