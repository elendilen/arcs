#pragma once
#include "common/types.hh"
#include <span>

namespace arcs {
// Derived from NCBlob's block commands: one read command per helper and one
// gather/decode/write command for the destination, never one RPC per subchunk.
struct BlockCommand {
  std::string kind; // read, repair, shutdown
  std::string run_id;
  std::string request_id;
  std::string stripe_id;
  std::string node_id;
  int k = 0;
  int m = 4;
  int lost_index = -1;
  int block_index = -1; // source index for read; destination index for repair
  std::uint64_t block_bytes = 0;
  std::uint64_t subchunk_bytes = 0;
  std::string source_key;
  std::vector<std::uint64_t> offsets;
  std::string data_key;
  std::vector<Helper> helpers;
  std::string output_key;
  int timeout_ms = 120000;
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(BlockCommand, kind, run_id,
    request_id, stripe_id, node_id, k, m, lost_index, block_index, block_bytes,
    subchunk_bytes, source_key, offsets, data_key, helpers, output_key, timeout_ms)

struct TaskResult {
  std::string run_id;
  std::string request_id;
  std::string node_id;
  std::string role; // read or repair
  bool success = false;
  std::string error;
  std::string output_key;
  std::string sha256;
  std::uint64_t bytes = 0;
  Json timings = Json::object();
};
NLOHMANN_DEFINE_TYPE_NON_INTRUSIVE_WITH_DEFAULT(TaskResult, run_id, request_id,
    node_id, role, success, error, output_key, sha256, bytes, timings)

struct DataPacket {
  bool success = false;
  std::string error;
  Bytes data;
};

Bytes serialize_command(const BlockCommand&);
BlockCommand deserialize_command(std::span<const char>);
Bytes serialize_result(const TaskResult&);
TaskResult deserialize_result(std::span<const char>);
Bytes serialize_data(const DataPacket&);
DataPacket deserialize_data(std::span<const char>);
} // namespace arcs
