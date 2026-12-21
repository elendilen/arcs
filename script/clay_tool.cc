// Data preparation is separate from the workers. A repair process never shares
// its codec instance, U_buf, or raw input with this encoder.
#include "common/types.hh"
#include "core/store_core.hpp"
#include "ec/include/clay_codec.hh"

#include <algorithm>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>

namespace {
using namespace arcs;

std::uint64_t integer(const char* text) {
  std::size_t used = 0;
  const std::string value(text);
  if (value.empty() || value.front() == '-') throw std::invalid_argument("expected a positive integer");
  auto result = std::stoull(value, &used);
  if (used != value.size()) throw std::invalid_argument("invalid integer");
  return result;
}

int small_integer(const char* text) {
  auto value = integer(text);
  if (value > static_cast<std::uint64_t>(std::numeric_limits<int>::max()))
    throw std::invalid_argument("integer exceeds int range");
  return static_cast<int>(value);
}

std::string stripe_name(int index) {
  std::ostringstream out;
  out << 's' << std::setw(3) << std::setfill('0') << index;
  return out.str();
}

Json parameters_json(const codec::Parameters& p) {
  return Json{{"k", p.k}, {"m", p.m}, {"d", p.d}, {"alpha", p.alpha},
      {"block_bytes", p.block_bytes}, {"subchunk_bytes", p.subchunk_bytes},
      {"estimated_repair_memory_bytes", codec::estimate_repair_memory(p)}};
}

void generate(const std::filesystem::path& config_path,
              const std::filesystem::path& manifest_path,
              int k, int stripes, std::uint64_t block_bytes) {
  if (std::filesystem::exists(manifest_path))
    throw std::invalid_argument("manifest already exists; use a fresh run directory");
  auto config = load_config(config_path);
  if (stripes < 1 || stripes > 64) throw std::invalid_argument("stripe count must be between 1 and 64");
  auto p = codec::get_parameters(k, 4, block_bytes);
  // Data generation holds raw bytes and full encoded stripes. Its budget is
  // deliberately separate from destination-worker repair admission estimates.
  const auto preparation_budget = (5ULL * (p.k + p.m) + 4) * p.block_bytes +
                                  64 * p.alpha + 64 * 1024 * 1024ULL;
  if (preparation_budget > config.memory_budget_bytes)
    throw std::invalid_argument("data preparation cannot fit the configured memory budget");

  Manifest manifest;
  manifest.run_id = config.run_id;
  for (int index = 0; index < stripes; ++index) {
    Stripe stripe;
    stripe.id = stripe_name(index);
    stripe.k = p.k; stripe.m = p.m; stripe.block_bytes = p.block_bytes;
    for (int block = 0; block < p.k+p.m; ++block) {
      const auto& node = config.nodes[static_cast<std::size_t>(block) % config.nodes.size()];
      BlockLocation location;
      location.index = block; location.node_id = node.id;
      location.key = config.run_id + "__" + stripe.id + "__chunk_" + std::to_string(block);
      if (LocalStore(node.data_dir).contains(location.key))
        throw std::invalid_argument("generated block already exists: " + location.key);
      stripe.blocks.push_back(std::move(location));
    }
    manifest.stripes.push_back(std::move(stripe));
  }

  for (int index = 0; index < stripes; ++index) {
    auto& stripe = manifest.stripes[index];
    Bytes raw(static_cast<std::size_t>(p.k) * p.block_bytes);
    std::uint32_t state = 0x95ed3a71u ^ static_cast<std::uint32_t>(index + 1);
    for (auto& byte : raw) {
      state ^= state << 13; state ^= state >> 17; state ^= state << 5;
      byte = static_cast<char>(state & 0xffu);
    }
    auto encoded = codec::encode(p, raw);
    Bytes{}.swap(raw);
    for (auto& block : stripe.blocks) {
      const auto& node = find_node(config, block.node_id);
      LocalStore store(node.data_dir);
      const auto& bytes = encoded.at(block.index);
      block.sha256 = sha256(bytes);
      store.write_new(block.key, bytes);
      store.sync(block.key);
    }
    std::cerr << "Prepared " << stripe.id << ": " << p.k << "+" << p.m
              << ", alpha=" << p.alpha << ", block_bytes=" << p.block_bytes << '\n';
  }
  if (!manifest_path.parent_path().empty())
    std::filesystem::create_directories(manifest_path.parent_path());
  // The run directory is exclusively created by the launcher. Refuse an
  // existing manifest instead of replacing records from an earlier run.
  const auto manifest_dir = manifest_path.parent_path().empty() ?
      std::filesystem::path(".") : manifest_path.parent_path();
  LocalStore manifest_store(manifest_dir);
  const auto serialized = Json(manifest).dump(2) + '\n';
  manifest_store.write_new(manifest_path.filename().string(),
      std::span<const char>(serialized.data(), serialized.size()));
  manifest_store.sync(manifest_path.filename().string());
  std::cout << parameters_json(p).dump() << '\n';
}
} // namespace

int main(int argc, char** argv) {
  try {
    if (argc == 5 && std::string(argv[1]) == "params") {
      auto p = arcs::codec::get_parameters(small_integer(argv[2]), small_integer(argv[3]), integer(argv[4]));
      std::cout << parameters_json(p).dump() << '\n';
      return 0;
    }
    if (argc == 7 && std::string(argv[1]) == "generate") {
      generate(argv[2], argv[3], small_integer(argv[4]), small_integer(argv[5]), integer(argv[6]));
      return 0;
    }
    std::cerr << "Usage: clay_tool params K M BLOCK_BYTES\n"
                 "       clay_tool generate CONFIG_JSON MANIFEST_JSON K STRIPES BLOCK_BYTES\n";
    return 2;
  } catch (const std::exception& error) {
    std::cerr << "clay_tool: " << error.what() << '\n';
    return 1;
  }
}
