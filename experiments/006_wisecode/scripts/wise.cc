// Experiment 006. Independent WiseCode implementation, Cai et al., OSDI '26,
// sections 2.3, 3.1-2, 4.1 and 5. Limited to full 12-column repeats, m=4.
// This file replaces only the experiment build's codec adapter.
#include "ec/include/clay_codec.hh"
#include "coefficients.hh"
#include "jerasure.h"

#include <algorithm>
#include <array>
#include <limits>
#include <stdexcept>
#include <vector>

namespace arcs::codec {
namespace {
constexpr int M = 4, A = 64, W = 16, T = 12;
void check(bool ok, const char* what) {
  if (!ok) throw std::invalid_argument(what);
}
int step(int i) { return 1 << (2 * ((i % T) / M)); }
int digit(int i, int j) { return (j / step(i)) % M; }
int row_with(int i, int j, int v) { return j + (v - digit(i, j)) * step(i); }
bool chosen(int lost, int j) { return digit(lost, j) == lost % M; }
bool needed(int lost, int i, int j) {
  return i % T == lost % T || chosen(lost, j);
}
using Vec = std::array<int, M>;
Vec powers(int k, int i, int j) {
  int x = (k == 20 ? lambda24 : lambda36)[M*i + digit(i, j)];
  int y = galois_single_multiply(x, x, W);
  return {1, x, y, galois_single_multiply(x, y, W)};
}
void madd(char* dst, const char* src, int factor, int size) {
  if (factor)
    galois_w16_region_multiply(const_cast<char*>(src), factor, size, dst, 1);
}

// Each selected row has four equations. A symbol contributes to its own row
// and (if different) the row obtained by replacing its s digit with x.
// When both need the same weighted value, multiply once and reuse it.
struct Equations {
  int size;
  std::array<int, A> slot{};
  Bytes sums, temp;
  Equations(int bytes, int lost) : size(bytes), temp(bytes) {
    int n = 0;
    for (int j = 0; j < A; ++j)
      slot[j] = (lost < 0 || chosen(lost, j)) ? n++ : -1;
    sums.resize(static_cast<std::size_t>(n) * M * size);
  }
  char* at(int j, int h) {
    check(slot[j] >= 0, "row outside solve");
    return sums.data() + (slot[j]*M + h)*size;
  }
  void add(int k, int i, int j, const char* src) {
    int other = row_with(i, j, i % M);
    bool first = slot[j] >= 0, second = other != j && slot[other] >= 0;
    check(first || second, "irrelevant input symbol");
    auto weights = powers(k, i, j);
    for (int h = 0; h < M; ++h) {
      if (first && second) {
        galois_w16_region_multiply(const_cast<char*>(src), weights[h], size, temp.data(), 0);
        madd(at(j,h), temp.data(), 1, size);
        madd(at(other,h), temp.data(), 1, size);
      } else {
        madd(at(first ? j : other,h), src, weights[h], size);
      }
    }
  }
};

std::vector<int> inverse(std::vector<int> matrix, int n) {
  std::vector<int> inv(n*n);
  check(jerasure_invert_matrix(matrix.data(), inv.data(), n, W) == 0,
        "singular WiseCode matrix");
  return inv;
}
} // namespace

Parameters get_parameters(int k, int m, std::uint64_t bytes) {
  check((k == 20 || k == 32) && m == M, "unsupported WiseCode shape");
  check(bytes && bytes % (A*32) == 0 && bytes <= (1ULL<<28), "invalid block bytes");
  return Parameters{k, m, k+m-1, A, bytes, bytes/A};
}

std::map<int, std::vector<ReadRange>> repair_ranges(const Parameters& p, int lost) {
  check(lost >= 0 && lost < p.k+M, "invalid lost block");
  std::map<int, std::vector<ReadRange>> ranges;
  for (int i = 0; i < p.k+M; ++i) {
    if (i == lost) continue;
    for (int j = 0; j < A; ++j)
      if (needed(lost,i,j)) ranges[i].push_back({j*p.subchunk_bytes, p.subchunk_bytes});
  }
  return ranges;
}

std::vector<Bytes> encode(const Parameters& p, const Bytes& raw) {
  check(raw.size() == p.k*p.block_bytes, "invalid raw data size");
  const int b = static_cast<int>(p.subchunk_bytes);
  Equations eq(b, -1);
  std::vector<Bytes> blocks(p.k+M);
  for (int i = 0; i < p.k; ++i) {
    const char* start = raw.data() + i*p.block_bytes;
    blocks[i].assign(start, start + p.block_bytes);
    for (int j = 0; j < A; ++j) eq.add(p.k, i, j, start + j*b);
  }
  // The final four columns all have s=2. For each fixed pair of low
  // digits solve the same 16 x 16 parity system, independently of other rows.
  constexpr int N = M*M;
  std::vector<int> matrix(N*N);
  for (int u = 0; u < M; ++u) {
    int i = p.k + u;
    blocks[i].resize(p.block_bytes);
    for (int d = 0; d < M; ++d) {
      auto w = powers(p.k, i, d*step(i));
      for (int row = 0; row < M; ++row)
        if (row == d || row == u)
          for (int h = 0; h < M; ++h)
            matrix[(row*M+h)*N + u*M+d] = w[h];
    }
  }
  const auto inv = inverse(matrix, N);
  for (int r = 0; r < A/M; ++r)
    for (int dst = 0; dst < N; ++dst) {
      char* out = blocks[p.k + dst/M].data() + (r + (dst%M)*(A/M))*b;
      for (int col = 0; col < N; ++col)
        madd(out, eq.at(r + (col/M)*(A/M), col%M), inv[dst*N+col], b);
    }
  return blocks;
}

Bytes repair(const Parameters& p, int lost, const std::map<int, Bytes>& packed) {
  check(lost >= 0 && lost < p.k+M && !packed.contains(lost) &&
        packed.size() == static_cast<std::size_t>(p.d), "incorrect helper set");
  int b = static_cast<int>(p.subchunk_bytes);
  Equations eq(b, lost);
  for (const auto& [i, payload] : packed) {
    check(i >= 0 && i < p.k+M, "unknown helper");
    check(payload.size() == (i%T == lost%T ? p.block_bytes : p.block_bytes/M),
          "incorrect WiseCode input size");
    const char* pos = payload.data();
    for (int j = 0; j < A; ++j) {
      if (!needed(lost,i,j)) continue;
      eq.add(p.k, i, j, pos);
      pos += b;
    }
    check(pos == payload.data()+payload.size(), "unused helper data");
  }
  // Each of the 16 selected rows determines four distinct missing symbols.
  std::vector<int> matrix(M*M);
  for (int d = 0; d < M; ++d) {
    auto w = powers(p.k, lost, d*step(lost));
    for (int h = 0; h < M; ++h) matrix[h*M+d] = w[h];
  }
  auto inv = inverse(matrix, M);
  Bytes out(p.block_bytes);
  for (int j = 0; j < A; ++j) {
    if (!chosen(lost,j)) continue;
    for (int d = 0; d < M; ++d)
      for (int h = 0; h < M; ++h)
        madd(out.data() + b*row_with(lost,j,d), eq.at(j,h), inv[d*M+h], b);
  }
  return out;
}

std::uint64_t estimate_repair_memory(const Parameters& p) {
  const auto siblings = (p.k + M)/T - 1;
  const auto packed = (p.d + (M-1)*siblings)*(p.block_bytes/M);
  return 2*(p.k+M+2)*p.block_bytes + 3*packed + 64*A + (64ULL<<20);
}
} // namespace arcs::codec
