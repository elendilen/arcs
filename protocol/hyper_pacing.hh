#pragma once
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <stdexcept>
#include <thread>

namespace arcs::hyper {
// Each logical node has exactly one sender and one receiver. Both cross all
// peer connections, so a per-socket cap would over-allocate the simulated NIC.
// Only the data plane uses this clock, after each successful partial I/O.
struct Direction {
  using Clock = std::chrono::steady_clock;
  Clock::time_point due{};
  int64_t bytes = 0, sleep_ns = 0;
  void account(int count, int gbps) {
    bytes += count;
    if (!gbps) return;
    auto now = Clock::now();
    // Keep an absolute schedule across wakeups. Discard idle credit beyond
    // 128 KiB so a quiet node cannot bank a whole transfer.
    auto delay = [gbps](int bytes) {
      return std::chrono::nanoseconds((8LL * bytes + gbps - 1) / gbps);
    };
    if (due == Clock::time_point{}) due = now;
    due = std::max(due, now - delay(128 * 1024)) + delay(count);
    if (due > now) {
      std::this_thread::sleep_until(due);
      sleep_ns += std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - now).count();
    }
  }
};
struct Ports {
  Direction tx, rx;
};
// A fresh single-block process receives this value once, before fork().
inline int data_gbps = 0;
} // namespace arcs::hyper
