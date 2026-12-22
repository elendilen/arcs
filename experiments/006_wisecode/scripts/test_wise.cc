// Functional test outside the benchmark. Test all 60 single-column failures
// and independently evaluate all parity checks on small nonzero messages.
#include "ec/include/clay_codec.hh"
#include "coefficients.hh"
#include "jerasure.h"
#include <iostream>
#include <cstring>
#include <random>
#include <stdexcept>

using namespace arcs;
static void check(bool ok) { if (!ok) throw std::runtime_error("WiseCode check failed"); }
int main() {
  constexpr int B = 8192, L = B/64;
  for (int k : {20,32}) {
    std::mt19937 rand(k);
    auto p = codec::get_parameters(k,4,B);
    Bytes raw(k*B);
    for (auto &c : raw) c = static_cast<char>(rand());
    auto blocks = codec::encode(p, raw);
    check(blocks.size() == static_cast<std::size_t>(k+4));
    for (int i = 0; i < k; ++i)
      check(std::memcmp(blocks[i].data(), raw.data()+B*i,B) == 0);
    // Iterate by equation, separate from the symbol-based encoder.
    for (int row = 0; row < 64; ++row) {
      int expected[4][L/2] = {};
      for (int i = 0; i < k+4; ++i) {
        int stride = std::array<int,3>{1,4,16}[(i/4)%3];
        int d = (row/stride)%4;
        for (int digit = 0; digit < 4; ++digit) {
          if (d != i%4 && digit != d) continue;
          int j = row + (digit-d)*stride;
          int a = (k==20? lambda24:lambda36)[4*i+digit];
          for (int t = 0; t < L/2; ++t) {
            std::uint16_t word;
            std::memcpy(&word,blocks[i].data()+j*L+2*t,2);
            for (auto& eq : expected) {
              eq[t] ^= word;
              word = galois_single_multiply(word,a,16);
            }
          }
        }
      }
      for (auto& eq : expected) for (int x : eq) check(!x);
    }
    for (int lost = 0; lost < k+4; ++lost) {
      std::map<int,Bytes> packed;
      for (auto& [i, ranges] : codec::repair_ranges(p,lost)) {
        check(i!=lost);
        auto& buf = packed[i];
        for (auto range : ranges) {
          auto x = blocks[i].begin()+range.offset;
          buf.insert(buf.end(),x,x+range.length);
        }
        check(buf.size() == ((i-lost)%12 == 0 ? B : B/4));
      }
      check(codec::repair(p,lost,packed) == blocks[lost]);
      packed.begin()->second.pop_back();
      bool rejected=false;
      try { (void)codec::repair(p,lost,packed); }
      catch (const std::invalid_argument&) { rejected=true; }
      check(rejected);
    }
    std::cout << k << "+4 verified 256 equations, " << k+4
              << " repairs and " << k+4 << " truncated-input rejections\n";
  }
}
