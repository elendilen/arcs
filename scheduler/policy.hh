#pragma once

#include "common/types.hh"
#include <limits>
#include <memory>

namespace arcs::scheduler {

struct Candidate {
  RepairRequest request;
  std::uint64_t memory_bytes = 0;
};

// The policy sees complete repair requests, not Clay's internal subchunks.
// A future model may fill observations from metrics without changing workers.
struct State {
  std::vector<Candidate> ready;
  std::size_t inflight = 0;
  std::uint64_t reserved_memory_bytes = 0;
  std::size_t max_inflight = 1;
  std::uint64_t memory_budget_bytes = 0;
  std::uint64_t worker_memory_budget_bytes = std::numeric_limits<std::uint64_t>::max();
  std::map<std::string, std::uint64_t> reserved_by_node;
  Json observations = Json::object();
};

// Selecting several requests also controls the amount of admitted concurrency.
// The coordinator validates every action before sending any commands.
struct Action {
  std::vector<std::string> request_ids;
};

class Policy {
public:
  virtual ~Policy() = default;
  virtual std::string name() const = 0;
  virtual Action choose(const State&) = 0;
};

class FifoPolicy final : public Policy {
public:
  std::string name() const override { return "fifo"; }
  Action choose(const State&) override;
};

void validate_action(const State&, const Action&);
std::unique_ptr<Policy> make_fifo_policy();
} // namespace arcs::scheduler
