#pragma once
#include "common/types.hh"
#include "ec/include/clay_codec.hh"
#include "protocol/BlockCommand.hh"

namespace arcs::task {
struct RepairPlan {
  codec::Parameters parameters;
  std::vector<BlockCommand> reads;
  BlockCommand repair;
  std::uint64_t helper_bytes = 0;
  std::uint64_t estimated_memory_bytes = 0;
};

// Extracted from NCBlob's centralized Clay TaskBuilder. The repair algorithm
// determines legal inputs; a scheduling policy cannot select arbitrary inputs.
RepairPlan build_plan(const SystemConfig&, const Stripe&, const RepairRequest&);
} // namespace arcs::task
