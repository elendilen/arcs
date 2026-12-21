#pragma once
#include "common/types.hh"
#include <chrono>
#include <fstream>
#include <mutex>

namespace arcs {
using Clock = std::chrono::steady_clock;
double elapsed_ms(Clock::time_point start);
class Recorder {
public:
  Recorder(const std::filesystem::path& path, std::string run_id, std::string node_id);
  void emit(Json event);
  void duration(const std::string& request, const std::string& phase,
                Clock::time_point start, Json fields = Json::object());
  // Explicit endpoints keep the measured work separate from JSON/log output.
  void interval(const std::string& request, const std::string& phase,
                Clock::time_point start, Clock::time_point end,
                Json fields = Json::object());
private:
  std::ofstream file_;
  std::string run_id_, node_id_;
  std::mutex mutex_;
};
} // namespace arcs
