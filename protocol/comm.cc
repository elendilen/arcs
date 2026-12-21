#include "protocol/comm.hh"
#include <hiredis/hiredis.h>
#include <algorithm>
#include <stdexcept>

namespace arcs {
namespace {
using Reply = std::unique_ptr<redisReply, decltype(&freeReplyObject)>;
Reply checked(void* value, redisContext*) {
  Reply reply(static_cast<redisReply*>(value), freeReplyObject);
  if (!reply) throw std::runtime_error("Redis connection failed or timed out");
  if (reply->type == REDIS_REPLY_ERROR) throw std::runtime_error("Redis operation rejected: " + std::string(reply->str, reply->len));
  return reply;
}
std::string prefix(const SystemConfig& config) { return config.name_space + ":" + config.run_id + ":"; }
}
RedisConnection::RedisConnection(const Endpoint& e, int timeout_ms) {
  if (timeout_ms < 1) throw std::invalid_argument("Redis timeout must be positive");
  timeval timeout{timeout_ms / 1000, (timeout_ms % 1000) * 1000};
  context_ = redisConnectWithTimeout(e.host.c_str(), e.port, timeout);
  if (!context_ || context_->err) {
    if (context_) redisFree(context_);
    context_ = nullptr; throw std::runtime_error("cannot connect to Redis " + e.host + ":" + std::to_string(e.port));
  }
  if (redisSetTimeout(context_, timeout) != REDIS_OK) { redisFree(context_); context_=nullptr; throw std::runtime_error("cannot set Redis timeout"); }
  try {
    if (!e.password.empty()) checked(redisCommand(context_, "AUTH %b", e.password.data(), e.password.size()), context_);
  } catch (...) { redisFree(context_); context_=nullptr; throw; }
}
RedisConnection::~RedisConnection() { if (context_) redisFree(context_); }
void RedisConnection::push(const std::string& key, std::span<const char> data, int ttl_seconds) {
  if (ttl_seconds < 1) throw std::invalid_argument("Redis TTL must be positive");
  // RPUSH and expiry execute atomically; an interrupted producer cannot leave
  // unbounded orphan transfer buffers in Redis. Scope is only this run's key.
  static constexpr char script[] = "local n=redis.call('RPUSH',KEYS[1],ARGV[1]); redis.call('EXPIRE',KEYS[1],ARGV[2]); return n";
  checked(redisCommand(context_, "EVAL %s 1 %b %b %d", script, key.data(), key.size(), data.data(), data.size(), ttl_seconds), context_);
}
std::optional<Bytes> RedisConnection::pop(const std::string& key, std::chrono::milliseconds wait) {
  Reply r(nullptr, freeReplyObject);
  if (wait.count() <= 0) r = checked(redisCommand(context_, "LPOP %b", key.data(), key.size()), context_);
  else {
    const double seconds = std::max(0.001, wait.count()/1000.0);
    r = checked(redisCommand(context_, "BLPOP %b %.3f", key.data(), key.size(), seconds), context_);
  }
  if (r->type == REDIS_REPLY_NIL) return std::nullopt;
  const redisReply* value = r.get();
  if (wait.count() > 0) {
    if (r->type != REDIS_REPLY_ARRAY || r->elements != 2) throw std::runtime_error("invalid Redis pop response");
    value = r->element[1];
  }
  if (value->type != REDIS_REPLY_STRING) throw std::runtime_error("Redis pop did not return bytes");
  return Bytes(value->str, value->str+value->len);
}
void RedisConnection::erase(const std::string& key) { checked(redisCommand(context_, "DEL %b", key.data(), key.size()), context_); }
bool RedisConnection::ping() {
  auto r=checked(redisCommand(context_, "PING"),context_);
  return r->type == REDIS_REPLY_STATUS && std::string_view(r->str,r->len)=="PONG";
}
std::string command_key(const SystemConfig& c, const std::string& node) { return prefix(c)+"command:"+node; }
std::string result_key(const SystemConfig& c) { return prefix(c)+"result"; }
std::string data_key(const SystemConfig& c, const std::string& request, int block) { return prefix(c)+"data:"+request+":"+std::to_string(block); }
} // namespace arcs
