#include "scheduler/policy.hh"
#include <functional>
#include <iostream>
#include <stdexcept>

namespace {
void require(bool value, const char* what) {
  if (!value) throw std::runtime_error(what);
}
void rejected(const std::function<void()>& action) {
  bool threw = false;
  try { action(); } catch (const std::invalid_argument&) { threw = true; }
  require(threw, "invalid policy action was accepted");
}
}

int main() {
  try {
    using namespace arcs::scheduler;
    State state;
    for (const auto& id : {"a", "b", "c"}) {
      arcs::RepairRequest request;
      request.id = id;
      state.ready.push_back({request, 30});
    }
    state.max_inflight = 2;
    state.memory_budget_bytes = 100;
    FifoPolicy policy;
    auto action = policy.choose(state);
    require(action.request_ids == std::vector<std::string>({"a", "b"}), "FIFO order/parallelism");
    validate_action(state, action);
    state.inflight = 1;
    state.reserved_memory_bytes = 80;
    require(policy.choose(state).request_ids.empty(), "memory admission did not block");
    // Oversized head requests return immediately; the coordinator rejects them
    // before entering its event loop rather than waiting forever for resources.
    state.inflight = 0;
    state.reserved_memory_bytes = 0;
    state.ready.front().memory_bytes = 110;
    require(policy.choose(state).request_ids.empty(), "FIFO skipped blocked head");
    rejected([&] { validate_action(state, Action{{"a"}}); });
    state.ready.front().memory_bytes = 30;
    rejected([&] { validate_action(state, Action{{"a", "a"}}); });
    rejected([&] { validate_action(state, Action{{"missing"}}); });
    rejected([&] { validate_action(state, Action{{"a", "b", "c"}}); });
    state.inflight = 2;
    require(policy.choose(state).request_ids.empty(), "in-flight admission did not block");
    state.inflight = 0;
    state.worker_memory_budget_bytes = 50;
    state.ready[0].request.target_node = "node-a";
    state.ready[1].request.target_node = "node-a";
    require(policy.choose(state).request_ids == std::vector<std::string>({"a"}),
            "destination worker memory admission did not block second repair");
    rejected([&] { validate_action(state, Action{{"a", "b"}}); });
    state.ready[1].request.target_node = "node-b";
    require(policy.choose(state).request_ids == std::vector<std::string>({"a", "b"}),
            "different destinations were unnecessarily serialized");
    std::cout << "scheduler: FIFO order, bounded admission, and action validation passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "scheduler test: " << error.what() << '\n';
    return 1;
  }
}
