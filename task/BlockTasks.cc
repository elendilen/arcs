// Adapted from reference/NCBlob/task/BlockTasks.cc, centralized Clay path.
// We retain one packed read command per helper and a single destination task.
#include "task/Tasks.hh"
#include "protocol/comm.hh"

#include <limits>
#include <stdexcept>

namespace arcs::task {
RepairPlan build_plan(const SystemConfig& config, const Stripe& stripe,
                      const RepairRequest& request) {
  if (request.lost_index < 0 || request.lost_index >= stripe.k + stripe.m)
    throw std::invalid_argument("lost block index is outside the stripe");
  if (request.timeout_ms <= 0)
    throw std::invalid_argument("repair timeout must be positive");
  find_node(config, request.target_node);
  RepairPlan plan;
  plan.parameters = codec::get_parameters(stripe.k, stripe.m, stripe.block_bytes);
  const auto& p = plan.parameters;
  const auto ranges = codec::repair_ranges(p, request.lost_index);
  if (ranges.size() != static_cast<std::size_t>(p.k + p.m - 1) ||
      ranges.contains(request.lost_index))
    throw std::runtime_error("Clay returned an invalid single-block helper set");

  auto base = BlockCommand{};
  base.run_id = config.run_id;
  base.request_id = request.id;
  base.stripe_id = stripe.id;
  base.k = p.k;
  base.m = p.m;
  base.lost_index = request.lost_index;
  base.block_bytes = p.block_bytes;
  base.subchunk_bytes = p.subchunk_bytes;
  base.timeout_ms = request.timeout_ms;

  plan.repair = base;
  plan.repair.kind = "repair";
  plan.repair.block_index = request.lost_index;
  plan.repair.node_id = request.target_node;
  plan.repair.output_key = request.output_key;
  for (const auto& [index, intervals] : ranges) {
    const auto& location = find_block(stripe, index);
    const auto& node = find_node(config, location.node_id);
    auto command = base;
    command.kind = "read";
    command.block_index = index;
    command.node_id = node.id;
    command.source_key = location.key;
    command.data_key = data_key(config, request.id, index);

    // Preserve NCBlob's per-subchunk file reads, even where adjacent offsets
    // could be merged. Merely changing scheduling must not change this baseline.
    for (const auto& range : intervals) {
      if (range.offset > p.block_bytes ||
          range.length > p.block_bytes - range.offset ||
          range.offset % p.subchunk_bytes || range.length % p.subchunk_bytes)
        throw std::runtime_error("Clay read range is outside the aligned block");
      const auto end = range.offset + range.length;
      for (auto offset = range.offset; offset < end; offset += p.subchunk_bytes)
        command.offsets.push_back(offset);
    }
    if (command.offsets.size() != p.alpha / static_cast<std::uint64_t>(p.m))
      throw std::runtime_error("helper input is not exactly one quarter block");
    const auto expected = static_cast<std::uint64_t>(command.offsets.size()) * p.subchunk_bytes;
    if (expected != p.block_bytes / static_cast<std::uint64_t>(p.m))
      throw std::runtime_error("invalid packed helper byte count");
    plan.repair.helpers.push_back(Helper{index, node.id, node.redis,
                                          command.data_key, expected});
    plan.helper_bytes += expected;
    plan.reads.push_back(std::move(command));
  }
  plan.estimated_memory_bytes = codec::estimate_repair_memory(p);
  return plan;
}
} // namespace arcs::task
