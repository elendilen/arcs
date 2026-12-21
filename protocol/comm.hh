#pragma once
#include "common/types.hh"
#include <chrono>
#include <memory>
#include <optional>
#include <span>

struct redisContext;
namespace arcs {
// As in NCBlob, both commands and helper data travel through Redis over TCP.
// Each connection has a single owner; the receiving loop never shares it with
// a worker task. Credentials are configurable and are never included in logs.
class RedisConnection {
public:
  RedisConnection(const Endpoint&, int timeout_ms = 30000);
  ~RedisConnection();
  RedisConnection(const RedisConnection&) = delete;
  RedisConnection& operator=(const RedisConnection&) = delete;
  void push(const std::string& key, std::span<const char> data, int ttl_seconds = 600);
  std::optional<Bytes> pop(const std::string& key, std::chrono::milliseconds wait);
  void erase(const std::string& key);
  bool ping();
private:
  redisContext* context_ = nullptr;
};
std::string command_key(const SystemConfig&, const std::string& node);
std::string result_key(const SystemConfig&);
std::string data_key(const SystemConfig&, const std::string& request, int block);
} // namespace arcs
