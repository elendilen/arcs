#pragma once
#include "common/types.hh"
#include <map>

namespace arcs::codec {
struct Parameters {
  int k = 0, m = 4, d = 0;
  std::uint64_t alpha = 0, block_bytes = 0, subchunk_bytes = 0;
};
// Fail before large allocation when parameters or existing 32-bit library sizes
// cannot represent this stripe. Only the approved k=8,12,...,36, m=4 is enabled.
Parameters get_parameters(int k, int m, std::uint64_t block_bytes);
std::map<int, std::vector<ReadRange>> repair_ranges(const Parameters&, int lost);
std::vector<Bytes> encode(const Parameters&, const Bytes& raw);
Bytes repair(const Parameters&, int lost, const std::map<int, Bytes>& packed);
std::uint64_t estimate_repair_memory(const Parameters&);
} // namespace arcs::codec
