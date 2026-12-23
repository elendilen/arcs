#pragma once

#include <array>
#include <nlohmann/json.hpp>

// One worker thread owns one timeline for the single request. Sender threads
// are joined before the exchange mark. Serialize only after completion ACK.
namespace arcs::hyper {
struct Timeline {
  struct Span {
    const char* phase;
    int level;
    double begin, end;
  };
  std::array<Span, 12> spans{};
  int count = 0;
  double last = 0;

  void mark(const char* phase, int level = -1) {
    double end = ms();
    spans.at(count++) = {phase, level, last, end};
    last = end;
  }

  nlohmann::json json() const {
    auto result = nlohmann::json::array();
    for (int i = 0; i < count; ++i) {
      const auto& s = spans[i];
      result.push_back(
          {{"phase", s.phase}, {"level", s.level}, {"start_ms", s.begin}, {"end_ms", s.end}});
    }
    return result;
  }
};
} // namespace arcs::hyper
