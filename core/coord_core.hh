#pragma once
#include "common/types.hh"
#include "scheduler/policy.hh"
#include <filesystem>
#include <memory>

namespace arcs {
class Coordinator {
public:
  Coordinator(SystemConfig config, Manifest manifest,
              std::vector<RepairRequest> requests,
              std::unique_ptr<scheduler::Policy> policy = scheduler::make_fifo_policy());
  // Persist every completion/failure before returning. False means at least
  // one requested repair failed, was rejected, or was not launched after error.
  bool run(const std::filesystem::path& results_path);
private:
  SystemConfig config_;
  Manifest manifest_;
  std::vector<RepairRequest> requests_;
  std::unique_ptr<scheduler::Policy> policy_;
};
} // namespace arcs
