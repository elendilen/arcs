#pragma once

// ARCS keeps NCBlob's helper-read and gather/decode/write responsibilities.
// The receiver submits whole jobs to fixed read/repair pools; a decode waiting
// for data can never occupy every thread needed to produce that data.
#include "common/types.hh"
#include "core/store_core.hpp"
#include "metrics/recorder.hh"
#include "protocol/BlockCommand.hh"
#include "lib/thread_pool/include/BS_thread_pool.hpp"

#include <atomic>
#include <mutex>

namespace arcs {
class BlockWorker {
public:
  BlockWorker(SystemConfig config, std::string node_id);
  ~BlockWorker();
  void run(std::atomic_bool& stop_requested);

private:
  void validate_command(const BlockCommand&) const;
  std::uint64_t memory_estimate(const BlockCommand&) const;
  void execute(const BlockCommand&, Clock::time_point received,
               Clock::time_point admitted, Clock::time_point deadline,
               std::uint64_t reservation) noexcept;
  void read_and_publish(const BlockCommand&, Clock::time_point deadline,
                        TaskResult& result);
  void fetch_compute_write(const BlockCommand&, Clock::time_point deadline,
                           TaskResult& result);
  void report_failure(const BlockCommand&, const std::string& error,
                      TaskResult result = {}) noexcept;
  void send_result(const TaskResult&, int timeout_ms);
  void check_deadline(Clock::time_point deadline) const;
  int connection_timeout(Clock::time_point deadline) const;
  void phase(TaskResult&, const std::string&, Clock::time_point,
             Json fields = Json::object());

  SystemConfig config_;
  Node node_;
  LocalStore store_;
  Recorder recorder_;
  BS::thread_pool read_pool_;
  BS::thread_pool repair_pool_;
  std::atomic_bool stopping_{false};
  std::atomic_bool* external_stop_ = nullptr;
  std::mutex budget_mutex_;
  std::uint64_t reserved_memory_ = 0;
  std::size_t outstanding_ = 0;
};
} // namespace arcs
