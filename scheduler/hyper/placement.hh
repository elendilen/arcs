#pragma once

// Adapter for the compact, complete HyperParaRC ECDAG in 008. The requestor
// is a separate sink. The producer of its last symbol can be any legal helper.
#include "plan.hh"
#include <fstream>
#include <nlohmann/json.hpp>
#include <tuple>

namespace arcs::hyper {
using Json = nlohmann::json;

// The offline agent can only change the three bounded weights. All zero calls
// the original HyperParaRC tie-breaking and placement code without alteration.
struct Rule {
  int peak, traffic, compute;
  bool baseline() const { return !peak && !traffic && !compute; }
};

inline Rule load_rule(const std::string& path) {
  std::ifstream file(path);
  Json j = Json::parse(file);
  if (!j.is_object() || j.size() != 3)
    throw std::invalid_argument("expected three placement weights");
  auto weight = [&](const char* name) {
    const auto& x = j.at(name);
    if (!x.is_number_integer() || x < 0 || x > 64)
      throw std::invalid_argument("invalid placement weight");
    return x.get<int>();
  };
  return {weight("peak"), weight("traffic"), weight("compute")};
}

// A candidate has no mutable access to the graph, only a private owner vector.
// Greedy searches use the same topological order and input affinity as Full.
// A remote symbol is charged once per destination, even with several consumers.
inline std::vector<int8_t> place(const Full& graph, Rule rule) {
  const Shape& c = graph.c;
  auto owner = graph.owner;
  std::vector<uint64_t> delivered(owner.size());
  std::array<int, maxN> in{}, out{}, work{};
  for (int i : graph.order) {
    auto op = graph.ops[i];
    const int* args = graph.inputs.data() + op.off;
    uint64_t candidates = 0;
    for (int j = 0; j < op.fan; ++j) {
      int p = owner[args[j]];
      if (p >= 0)
        candidates |= 1ULL << p;
    }
    if (!candidates)
      continue; // only shortened, all-zero inputs
    const bool final = op.id / c.w == c.f;
    std::tuple<int64_t, int, int, int> best;
    int chosen = -1;
    for (auto left = candidates; left; left &= left - 1) {
      const int p = __builtin_ctzll(left);
      int extra = 0, high = out[p] + final;
      // Temporarily charge all affected sources, including multiple different
      // symbols sent by the same source. Undo before trying the next node.
      int undo[maxN];
      for (int j = 0; j < op.fan; ++j) {
        int id = args[j], src = owner[id];
        if (src < 0 || src == p || (delivered[id] & (1ULL << p)))
          continue;
        high = std::max(high, ++out[src]);
        undo[extra++] = src;
      }
      for (int j = 0; j < extra; ++j)
        --out[undo[j]];
      high = std::max(high, in[p] + extra);
      // Estimate incremental pressure on affected helpers. The fixed sink
      // always receives exactly one block. Work counts input operands.
      int64_t cost = int64_t(c.k) * (rule.peak * high + rule.traffic * extra) +
                     int64_t(rule.compute) * (work[p] + op.fan);
      auto score = std::make_tuple(cost, extra, high, p);
      if (chosen < 0 || score < best) {
        best = score;
        chosen = p;
      }
    }
    owner[op.id] = chosen;
    work[chosen] += op.fan;
    out[chosen] += final;
    for (int j = 0; j < op.fan; ++j) {
      int id = args[j], src = owner[id];
      if (src < 0 || src == chosen || (delivered[id] & (1ULL << chosen)))
        continue;
      delivered[id] |= 1ULL << chosen;
      ++out[src];
      ++in[chosen];
    }
  }
  return owner;
}

struct Audit {
  std::vector<int64_t> sent, received, operands;
  std::string assignment;
  int vertices = 0;
  double place_ms = 0, audit_ms = 0;
  Json json() const {
    return {{"sent_bytes", sent},   {"received_bytes", received},
            {"operands", operands}, {"assignment_sha256", assignment},
            {"vertices", vertices}, {"place_ms", place_ms},
            {"audit_ms", audit_ms}};
  }
};

// Independent of the decision score. Reconstruct the transfer ledger from the
// immutable dependencies, including each final edge to the fixed requestor.
inline Audit inspect(const Full& graph, const std::vector<int8_t>& owner) {
  const Shape& c = graph.c;
  if (owner.size() != graph.level.size())
    throw std::invalid_argument("owner size");
  Audit a;
  a.sent.resize(c.n + 1);
  a.received.resize(c.n + 1);
  a.operands.resize(c.n + 1);
  std::vector<uint64_t> sent(owner.size());
  std::vector<int> reads(c.n);
  const int bytes = c.B / c.w;
  auto transfer = [&](int id, int src, int dst) {
    if (src < 0 || src == dst || (sent[id] & (1ULL << dst)))
      return;
    sent[id] |= 1ULL << dst;
    a.sent[src] += bytes;
    a.received[dst] += bytes;
  };
  for (auto op : graph.ops) {
    int dst = owner.at(op.id);
    bool live = false, local = false;
    if (dst < -1 || dst >= c.n || dst == c.f)
      throw std::invalid_argument("illegal computation node");
    for (int j = 0; j < op.fan; ++j) {
      int id = graph.inputs[op.off + j], src = owner.at(id);
      if (src < -1 || src >= c.n || src == c.f)
        throw std::invalid_argument("illegal producer");
      if (!graph.level[id]) {
        int col = id / c.w;
        if (col >= c.N || col == c.f || src != (col < c.n ? col : -1) ||
            c.digit(id % c.w, c.fy()) != c.fx())
          throw std::invalid_argument("invalid helper or read plane");
        if (src >= 0 && !sent[id]) {
          ++reads[src];
          sent[id] |= 1ULL << src; // local presence, not a transmission
        }
      }
      live |= src >= 0;
      local |= src == dst;
      if (dst >= 0)
        transfer(id, src, dst);
    }
    if (live != (dst >= 0) || (live && !local))
      throw std::invalid_argument("missing operation or non-affine placement");
    if (dst >= 0) {
      ++a.vertices;
      a.operands[dst] += op.fan;
      if (op.id / c.w == c.f)
        transfer(op.id, dst, c.n);
    }
  }
  for (int i = 0; i < c.n; ++i)
    if (reads[i] != (i == c.f ? 0 : c.w / c.q))
      throw std::invalid_argument("incomplete or excessive helper input");
  if (a.received[c.n] != c.B)
    throw std::invalid_argument("incomplete repair output");
  unsigned char hash[SHA256_DIGEST_LENGTH];
  SHA256(reinterpret_cast<const unsigned char*>(owner.data()), owner.size(), hash);
  for (auto byte : hash) {
    a.assignment += "0123456789abcdef"[byte >> 4];
    a.assignment += "0123456789abcdef"[byte & 15];
  }
  return a;
}

inline Audit schedule(Full& graph, Rule rule) {
  double start = ms();
  if (rule.baseline())
    graph.assign();
  else
    graph.owner = place(graph, rule);
  double placed = ms();
  auto audit = inspect(graph, graph.owner);
  audit.place_ms = placed - start;
  audit.audit_ms = ms() - placed;
  return audit;
}
} // namespace arcs::hyper
