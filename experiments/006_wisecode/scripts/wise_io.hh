#pragma once
#include <cstdint>

namespace arcs {
// Four parity blocks, 64 subchunks, three base-4 digits. Each of the twelve
// template columns appears once per repetition. A sibling supplies all rows.
inline std::uint64_t wise_input_size(std::uint64_t units, int helper, int lost) {
  return helper % 12 == lost % 12 ? units : units / 4;
}
} // namespace arcs
