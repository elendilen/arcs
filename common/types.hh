#pragma once

#include <nlohmann/json.hpp>
#include <cstdint>
#include <filesystem>
#include <map>
#include <string>
#include <vector>

namespace arcs {
using Json = nlohmann::json;
using Bytes = std::vector<char>;

struct Endpoint {
  std::string host = "127.0.0.1";
  int port = 6379;
  std::string password;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(Endpoint, host, port, password)

struct Node {
  std::string id;
  Endpoint redis;
  std::string data_dir;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(Node, id, redis, data_dir)

struct SystemConfig {
  int schema_version = 1;
  std::string run_id;
  std::string name_space = "arcs";
  Endpoint control;
  std::vector<Node> nodes;
  int worker_threads = 2;
  std::size_t worker_queue_limit = 64;
  std::uint64_t worker_memory_bytes = 1073741824ULL;
  std::size_t max_inflight = 1;
  std::uint64_t memory_budget_bytes = 2147483648ULL;
  int io_timeout_ms = 30000;
  int data_ttl_seconds = 600;
  std::string metrics_dir;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(SystemConfig, schema_version,
    run_id, name_space, control, nodes, worker_threads, worker_queue_limit,
    worker_memory_bytes, max_inflight, memory_budget_bytes, io_timeout_ms,
    data_ttl_seconds, metrics_dir)

struct BlockLocation {
  int index = -1;
  std::string node_id;
  std::string key;
  std::string sha256;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(BlockLocation, index, node_id, key, sha256)

struct Stripe {
  std::string id;
  int k = 0;
  int m = 4;
  std::uint64_t block_bytes = 0;
  std::vector<BlockLocation> blocks;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(Stripe, id, k, m, block_bytes, blocks)

struct Manifest {
  int schema_version = 1;
  std::string run_id;
  std::vector<Stripe> stripes;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(Manifest, schema_version, run_id, stripes)

struct RepairRequest {
  std::string id;
  std::string stripe_id;
  int lost_index = -1;
  std::string target_node;
  std::string output_key;
  int timeout_ms = 120000;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(RepairRequest, id, stripe_id,
    lost_index, target_node, output_key, timeout_ms)

struct ReadRange {
  std::uint64_t offset = 0;
  std::uint64_t length = 0;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(ReadRange, offset, length)

struct Helper {
  int block_index = -1;
  std::string node_id;
  Endpoint redis;
  std::string data_key;
  std::uint64_t expected_bytes = 0;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(Helper, block_index, node_id,
    redis, data_key, expected_bytes)

const Node& find_node(const SystemConfig&, const std::string& id);
const Stripe& find_stripe(const Manifest&, const std::string& id);
const BlockLocation& find_block(const Stripe&, int index);
void validate_token(const std::string& value, const std::string& field);
SystemConfig load_config(const std::filesystem::path&);
Manifest load_manifest(const std::filesystem::path&);
std::vector<RepairRequest> load_requests(const std::filesystem::path&);
Json read_json(const std::filesystem::path&);
void write_json(const std::filesystem::path&, const Json&);
std::string sha256(const Bytes&);
std::string sha256_file(const std::filesystem::path&);
} // namespace arcs
