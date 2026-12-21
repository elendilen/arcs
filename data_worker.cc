#include "common/types.hh"
#include "core/worker_core.hh"
#include <atomic>
#include <csignal>
#include <iostream>

namespace {
std::atomic_bool stop_requested{false};
static_assert(std::atomic_bool::is_always_lock_free);
extern "C" void stop_handler(int) { stop_requested.store(true,std::memory_order_relaxed); }
}
int main(int argc,char** argv) {
  if (argc != 3) {
    std::cerr << "usage: data_worker CONFIG_JSON NODE_ID\n";
    return 2;
  }
  try {
    std::signal(SIGINT,stop_handler);
    std::signal(SIGTERM,stop_handler);
    arcs::BlockWorker worker(arcs::load_config(argv[1]),argv[2]);
    worker.run(stop_requested);
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "worker failed: " << error.what() << '\n';
    return 1;
  }
}
