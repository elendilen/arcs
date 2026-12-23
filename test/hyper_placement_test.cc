#include "scheduler/hyper/placement.hh"

using namespace arcs::hyper;

static void rejected(const Full& graph, int id, int8_t value) {
  auto bad = graph.owner;
  bad.at(id) = value;
  try {
    inspect(graph, bad);
    throw std::runtime_error("illegal placement accepted");
  } catch (const std::invalid_argument&) {
  }
}

// Compare the independent ledger with the actual deduplicated worker programs.
static void check(Shape c) {
  Full original(c);
  original.build(true);
  original.assign();
  std::set<std::string> assignments;
  for (Rule rule : {Rule{0, 0, 0}, Rule{8, 16, 0}, Rule{8, 1, 32}}) {
    Full graph(c);
    graph.build(true);
    auto audit = schedule(graph, rule);
    if (rule.baseline())
      assert(original.owner == graph.owner);
    assignments.insert(audit.assignment);
    assert(graph.inputs == original.inputs && graph.coefs == original.coefs);
    std::vector<Program> programs(c.n + 1);
    Emit emitter{programs.data(), -1};
    graph.emit(emitter);
    for (int p = 0; p <= c.n; ++p) {
      auto& a = programs[p];
      a.finish();
      int64_t tx = 0, rx = 0;
      for (auto link : a.links)
        (((link >> 43) & 1) ? rx : tx) += c.B / c.w;
      assert(tx == audit.sent[p] && rx == audit.received[p]);
      assert(a.arg.size() == size_t(audit.operands[p]));
      if (p == c.f)
        assert(a.ops.empty() && a.links.empty());
    }
    int leaf = graph.inputs.front();
    assert(!graph.level[leaf]);
    rejected(graph, leaf, c.f);
    rejected(graph, c.f * c.w, c.f);
    rejected(graph, c.f * c.w, -1);
    rejected(graph, c.f * c.w, c.n);
  }
  assert(assignments.size() > 1);
}

int main() {
  for (int f = 0; f < 14; ++f)
    check(Shape(14, 10, Mi, f));
  for (int n : {12, 16, 24}) {
    check(Shape(n, n - 4, Mi, 0));
    check(Shape(n, n - 4, Mi, n - 1));
  }
  std::cout << "HyperParaRC placement, constraints and traffic checks passed\n";
}
