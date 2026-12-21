// ARCS adapter derived from NCBlob ec/ec_intf.cc. The original Clay and
// Jerasure implementations remain separate; this file validates their inputs.
#include "ec/include/clay_codec.hh"
#include "erasure_code_factory.hpp"
#include "exception.hpp"

#include <algorithm>
#include <cstring>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>

namespace arcs::codec {
namespace {
void require(bool condition, const std::string& message) {
  if (!condition) throw std::invalid_argument(message);
}

Parameters checked_shape(int k, int m, std::uint64_t block_bytes) {
  require(m == 4, "ARCS v1 supports exactly four parity blocks");
  require(k >= 8 && k <= 36 && k % 4 == 0,
          "ARCS v1 supports k=8,12,16,20,24,28,32,36 only");
  std::uint64_t alpha = 1;
  for (int i = 0; i < (k + m) / m; ++i) alpha *= 4;
  // The current library uses uint32 object sizes and int block/subchunk
  // offsets. Reject before invoking it, rather than accepting wrapped sizes.
  const std::uint64_t minimum_block = 32 * alpha;
  require(block_bytes != 0 && block_bytes % minimum_block == 0,
          "block_bytes must be a positive multiple of 32 * alpha");
  require(block_bytes <= static_cast<std::uint64_t>(std::numeric_limits<int>::max()),
          "block_bytes exceeds the existing Clay int API");
  require(block_bytes <= std::numeric_limits<unsigned int>::max() /
                            static_cast<std::uint64_t>(k),
          "k * block_bytes exceeds the existing Clay uint32 object-size API");
  return Parameters{k, m, k + m - 1, alpha, block_bytes, block_bytes / alpha};
}

void validate_parameters(const Parameters& p) {
  const auto checked = checked_shape(p.k, p.m, p.block_bytes);
  require(p.d == checked.d && p.alpha == checked.alpha &&
              p.subchunk_bytes == checked.subchunk_bytes,
          "inconsistent Clay parameter object");
}

ec::ErasureCodeInterfaceRef make_codec(const Parameters& p) {
  validate_parameters(p);
  ec::ErasureCodeProfile profile{{"k", std::to_string(p.k)},
                               {"m", std::to_string(p.m)},
                               {"d", std::to_string(p.d)}};
  std::ostringstream errors;
  auto codec = ec::ErasureCodeClayFactory{}.make(profile, errors);
  if (!codec) throw std::runtime_error("Clay initialization failed: " + errors.str());
  require(codec->get_sub_chunk_count() == static_cast<int>(p.alpha),
          "Clay alpha differs from the checked parameters");
  require(codec->get_chunk_count() == static_cast<unsigned int>(p.k + p.m),
          "Clay chunk count differs from the checked parameters");
  require(codec->get_chunk_size(static_cast<unsigned int>(p.k * p.block_bytes)) ==
              p.block_bytes,
          "Clay block alignment differs from the requested block size");
  return codec;
}

ec::bufferlist aligned_copy(const Bytes& bytes) {
  ec::bufferptr buffer(ceph::buffer::create_page_aligned(bytes.size()));
  if (!bytes.empty()) std::memcpy(buffer.c_str(), bytes.data(), bytes.size());
  ec::bufferlist result;
  result.push_back(std::move(buffer));
  return result;
}

void validate_lost(const Parameters& p, int lost) {
  require(lost >= 0 && lost < p.k + p.m, "lost block index is out of range");
}
} // namespace

Parameters get_parameters(int k, int m, std::uint64_t block_bytes) {
  auto parameters = checked_shape(k, m, block_bytes);
  // Query the actual library; alpha is no longer a hand-written lookup table
  // restricted to the small cases supported by the original outer interface.
  const auto codec = make_codec(parameters);
  parameters.alpha = static_cast<std::uint64_t>(codec->get_sub_chunk_count());
  parameters.subchunk_bytes = parameters.block_bytes / parameters.alpha;
  return parameters;
}

std::map<int, std::vector<ReadRange>> repair_ranges(const Parameters& p, int lost) {
  validate_lost(p, lost);
  auto codec = make_codec(p);
  std::set<int> available;
  for (int i = 0; i < p.k + p.m; ++i) if (i != lost) available.insert(i);
  std::map<int, std::vector<std::pair<int, int>>> minimum;
  if (codec->minimum_to_decode({lost}, available, &minimum) != 0)
    throw std::runtime_error("Clay minimum_to_decode failed");
  require(minimum.size() == static_cast<std::size_t>(p.d) && !minimum.count(lost),
          "Clay repair plan does not contain exactly the healthy helpers");
  std::map<int, std::vector<ReadRange>> result;
  for (const auto& [helper, ranges] : minimum) {
    require(available.count(helper) == 1, "Clay selected an unavailable helper");
    auto& output = result[helper];
    std::uint64_t bytes = 0, previous_end = 0;
    for (const auto& [first, count] : ranges) {
      require(first >= 0 && count > 0, "Clay produced an invalid read range");
      const auto begin = static_cast<std::uint64_t>(first);
      const auto length = static_cast<std::uint64_t>(count);
      require(begin >= previous_end && begin + length <= p.alpha,
              "Clay read ranges overlap or exceed the block");
      output.push_back(ReadRange{begin * p.subchunk_bytes, length * p.subchunk_bytes});
      bytes += length * p.subchunk_bytes;
      previous_end = begin + length;
    }
    require(bytes == p.block_bytes / p.m,
            "Clay helper plan does not read exactly one quarter block");
  }
  return result;
}

std::vector<Bytes> encode(const Parameters& p, const Bytes& raw) {
  auto codec = make_codec(p);
  require(raw.size() == static_cast<std::uint64_t>(p.k) * p.block_bytes,
          "raw data must contain exactly k full blocks");
  std::set<int> want;
  for (int i = 0; i < p.k + p.m; ++i) want.insert(i);
  auto input = aligned_copy(raw);
  std::map<int, ec::bufferlist> encoded;
  if (codec->encode(want, input, &encoded) != 0)
    throw std::runtime_error("Clay encode failed");
  require(encoded.size() == want.size(), "Clay returned the wrong encoded block count");
  std::vector<Bytes> output;
  output.reserve(want.size());
  for (int i = 0; i < p.k + p.m; ++i) {
    const auto found = encoded.find(i);
    require(found != encoded.end() && found->second.length() == p.block_bytes,
            "Clay returned an invalid encoded block");
    const char* bytes = found->second.c_str();
    if (i < p.k)
      require(std::memcmp(bytes, raw.data() + i * p.block_bytes, p.block_bytes) == 0,
              "Clay changed a systematic data block");
    output.emplace_back(bytes, bytes + p.block_bytes);
  }
  return output;
}

Bytes repair(const Parameters& p, int lost, const std::map<int, Bytes>& packed) {
  validate_lost(p, lost);
  // A fresh decoder cannot inherit U_buf or encoded bytes from data generation.
  auto codec = make_codec(p);
  require(packed.size() == static_cast<std::size_t>(p.d) && !packed.count(lost),
          "partial repair requires every healthy helper and excludes the lost block");
  std::map<int, ec::bufferlist> input;
  for (const auto& [helper, bytes] : packed) {
    require(helper >= 0 && helper < p.k + p.m && helper != lost,
            "invalid helper index");
    require(bytes.size() == p.block_bytes / p.m,
            "helper payload must be exactly one quarter block; whole-block fallback is forbidden");
    input.emplace(helper, aligned_copy(bytes));
  }
  std::map<int, ec::bufferlist> decoded;
  if (codec->decode({lost}, input, &decoded, static_cast<int>(p.block_bytes)) != 0)
    throw std::runtime_error("Clay partial-data repair failed");
  require(decoded.size() == 1 && decoded.count(lost) == 1 &&
              decoded.at(lost).length() == p.block_bytes,
          "Clay returned the wrong repaired block");
  const char* bytes = decoded.at(lost).c_str();
  return Bytes(bytes, bytes + p.block_bytes);
}

std::uint64_t estimate_repair_memory(const Parameters& p) {
  validate_parameters(p);
  // Admission estimate, not an OS-enforced limit or a proof of peak RSS:
  // two full-stripe buffer allowances, three packed-helper allowances,
  // 64 bytes per plane for bookkeeping, plus 64 MiB of fixed headroom.
  // Includes JSON/transport/copy headroom; observed process RSS is recorded
  // separately and must be checked before increasing the approved range.
  const auto full = static_cast<std::uint64_t>(p.k + p.m + 2) * p.block_bytes;
  const auto packed = static_cast<std::uint64_t>(p.d) * (p.block_bytes / p.m);
  return 2 * full + 3 * packed + 64 * p.alpha + 64 * 1024 * 1024ULL;
}
} // namespace arcs::codec
