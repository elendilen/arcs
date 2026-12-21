#include "ec/include/clay_codec.hh"
#include <algorithm>
#include <cstring>
#include <functional>
#include <iostream>
#include <limits>
#include <stdexcept>

namespace {
void check(bool ok, const char* reason) {
  if (!ok) throw std::runtime_error(reason);
}
void rejects(const std::function<void()>& action, const char* reason) {
  bool rejected = false;
  try { action(); } catch (const std::exception&) { rejected = true; }
  check(rejected, reason);
}
}

int main() {
  try {
    using namespace arcs;
    using namespace arcs::codec;
    constexpr std::uint64_t block_bytes = 32 * 64;
    const auto p = get_parameters(8, 4, block_bytes);
    check(p.alpha == 64 && p.subchunk_bytes == 32 && p.d == 11,
          "wrong checked parameters");
    Bytes raw(p.k * p.block_bytes);
    std::uint64_t state = 0x617263735f636f64ULL;
    for (auto& value : raw) {
      state ^= state << 13; state ^= state >> 7; state ^= state << 17;
      value = static_cast<char>((state & 0xff) ? (state & 0xff) : 0xa5);
    }
    const auto blocks = encode(p, raw);
    check(blocks.size() == 12, "wrong encoded block count");
    // Data and parity positions use different repair read distributions.
    for (const int lost : {0, p.k - 1, p.k + p.m - 1}) {
      const auto ranges = repair_ranges(p, lost);
      check(ranges.size() == 11 && !ranges.count(lost), "lost block entered plan");
      std::map<int, Bytes> packed;
      for (const auto& [helper, reads] : ranges) {
        auto& bytes = packed[helper];
        for (const auto& range : reads) {
          const auto& source = blocks.at(helper);
          bytes.insert(bytes.end(), source.begin() + range.offset,
                       source.begin() + range.offset + range.length);
        }
        check(bytes.size() == block_bytes / 4, "helper input was not partial");
      }
      const auto recovered = repair(p, lost, packed);
      check(recovered == blocks.at(lost), "repair bytes differ from encoded block");
      auto missing_helper = packed;
      missing_helper.erase(missing_helper.begin());
      rejects([&] { repair(p, lost, missing_helper); }, "accepted missing helper");
      auto full_helper = packed;
      full_helper.begin()->second.resize(block_bytes);
      rejects([&] { repair(p, lost, full_helper); }, "accepted whole-block helper");
      std::cout << "partial repair passed: lost=" << lost << '\n';
    }
    // These failures must occur before codec allocation or arithmetic overflow.
    rejects([] { get_parameters(32, 4, 1); }, "accepted unaligned block size");
    rejects([] { get_parameters(36, 4, 8 * 1048576ULL); }, "accepted undersized 36+4 block");
    rejects([] { get_parameters(40, 4, 128 * 1048576ULL); }, "enabled unapproved k=40");
    rejects([] { get_parameters(8, 2, 2048); }, "accepted different parity count");
    rejects([] { get_parameters(10, 4, 8192); }, "accepted unapproved shortened code");
    rejects([] { get_parameters(32, 4, 1ULL << 32); }, "accepted uint32 overflow");
    auto wrong = p; wrong.alpha *= 4;
    rejects([&] { repair_ranges(wrong, 0); }, "accepted inconsistent parameters");
    const auto previous = get_parameters(32, 4, 8 * 1024 * 1024ULL);
    check(previous.alpha == 262144 && previous.subchunk_bytes == 32,
          "previously supported configuration query failed");
    check(estimate_repair_memory(previous) <= 1024 * 1024 * 1024ULL,
          "previous configuration no longer fits default admission estimate");
    const auto largest = get_parameters(36, 4, 32 * 1024 * 1024ULL);
    check(largest.alpha == 1048576 && largest.subchunk_bytes == 32 && largest.d == 39,
          "largest approved configuration query failed");
    check(estimate_repair_memory(largest) == 3752ULL * 1024 * 1024,
          "36+4 admission estimate changed unexpectedly");
    std::cout << "codec guards and 36+4 query passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "codec test failed: " << error.what() << '\n';
    return 1;
  }
}
