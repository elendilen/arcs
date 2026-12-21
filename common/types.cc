#include "common/types.hh"
#include <openssl/evp.h>
#include <algorithm>
#include <array>
#include <fstream>
#include <iomanip>
#include <limits>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>

namespace arcs {
void validate_token(const std::string& value, const std::string& field) {
  if (value.empty() || value.size() > 160 || !std::all_of(value.begin(), value.end(), [](unsigned char c) {
        return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
               (c >= '0' && c <= '9') || c == '_' || c == '-';
      })) throw std::invalid_argument(field + " must be a nonempty alphanumeric/underscore/hyphen token");
}

Json read_json(const std::filesystem::path& path) {
  std::ifstream stream(path);
  if (!stream) throw std::runtime_error("cannot open JSON file: " + path.string());
  return Json::parse(stream);
}

void write_json(const std::filesystem::path& path, const Json& value) {
  if (!path.parent_path().empty()) std::filesystem::create_directories(path.parent_path());
  auto temporary = path; temporary += ".tmp";
  { std::ofstream out(temporary, std::ios::trunc);
    if (!out || !(out << value.dump(2) << '\n')) throw std::runtime_error("cannot write JSON: " + path.string());
  }
  std::filesystem::rename(temporary, path);
}

const Node& find_node(const SystemConfig& config, const std::string& id) {
  auto it = std::find_if(config.nodes.begin(), config.nodes.end(), [&](const auto& n) { return n.id == id; });
  if (it == config.nodes.end()) throw std::invalid_argument("unknown node: " + id);
  return *it;
}
const Stripe& find_stripe(const Manifest& manifest, const std::string& id) {
  auto it = std::find_if(manifest.stripes.begin(), manifest.stripes.end(), [&](const auto& s) { return s.id == id; });
  if (it == manifest.stripes.end()) throw std::invalid_argument("unknown stripe: " + id);
  return *it;
}
const BlockLocation& find_block(const Stripe& stripe, int index) {
  auto it = std::find_if(stripe.blocks.begin(), stripe.blocks.end(), [&](const auto& b) { return b.index == index; });
  if (it == stripe.blocks.end()) throw std::invalid_argument("unknown block index");
  return *it;
}

namespace {
void validate_endpoint(const Endpoint& value) {
  if (value.host.empty() || value.port < 1 || value.port > 65535)
    throw std::invalid_argument("invalid Redis host or port");
}
class Hash {
  std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx_{EVP_MD_CTX_new(), EVP_MD_CTX_free};
public:
  Hash() { if (!ctx_ || EVP_DigestInit_ex(ctx_.get(), EVP_sha256(), nullptr) != 1) throw std::runtime_error("SHA256 init failed"); }
  void update(const void* data, std::size_t bytes) {
    if (EVP_DigestUpdate(ctx_.get(), data, bytes) != 1) throw std::runtime_error("SHA256 update failed");
  }
  std::string finish() {
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{}; unsigned length = 0;
    if (EVP_DigestFinal_ex(ctx_.get(), digest.data(), &length) != 1) throw std::runtime_error("SHA256 finish failed");
    std::ostringstream out;
    for (unsigned i = 0; i < length; ++i) out << std::hex << std::setfill('0') << std::setw(2) << static_cast<int>(digest[i]);
    return out.str();
  }
};
}

SystemConfig load_config(const std::filesystem::path& path) {
  auto c = read_json(path).get<SystemConfig>();
  if (c.schema_version != 1) throw std::invalid_argument("unsupported config schema");
  validate_token(c.run_id, "run_id"); validate_token(c.name_space, "name_space");
  validate_endpoint(c.control);
  if (c.nodes.empty() || c.worker_threads < 2 || c.worker_threads > 128 ||
      !c.worker_queue_limit || !c.worker_memory_bytes || !c.max_inflight ||
      !c.memory_budget_bytes || c.io_timeout_ms < 1 || c.data_ttl_seconds < 1)
    throw std::invalid_argument("config requires positive bounded worker, memory and timeout settings");
  std::set<std::string> ids;
  for (auto& n : c.nodes) {
    validate_token(n.id, "node id"); validate_endpoint(n.redis);
    if (!ids.insert(n.id).second || n.data_dir.empty()) throw std::invalid_argument("duplicate node or empty data_dir");
    std::filesystem::path p(n.data_dir);
    n.data_dir = std::filesystem::absolute(p.is_absolute() ? p : path.parent_path()/p).lexically_normal().string();
  }
  if (c.metrics_dir.empty()) c.metrics_dir = "metrics";
  auto metrics = std::filesystem::path(c.metrics_dir);
  c.metrics_dir = std::filesystem::absolute(metrics.is_absolute() ? metrics : path.parent_path()/metrics).lexically_normal().string();
  return c;
}

Manifest load_manifest(const std::filesystem::path& path) {
  auto m = read_json(path).get<Manifest>();
  if (m.schema_version != 1 || m.stripes.empty()) throw std::invalid_argument("unsupported or empty manifest");
  validate_token(m.run_id, "manifest run_id");
  std::set<std::string> ids;
  for (const auto& s : m.stripes) {
    validate_token(s.id, "stripe id");
    if (!ids.insert(s.id).second || s.k < 1 || s.m < 1 || !s.block_bytes || s.blocks.size() != static_cast<std::size_t>(s.k+s.m))
      throw std::invalid_argument("invalid stripe or block count");
    std::set<int> indices;
    for (const auto& b : s.blocks) {
      validate_token(b.key, "block key"); validate_token(b.node_id, "block node");
      if (b.index < 0 || b.index >= s.k+s.m || !indices.insert(b.index).second || b.sha256.size() != 64)
        throw std::invalid_argument("invalid block index or SHA256");
    }
  }
  return m;
}

std::vector<RepairRequest> load_requests(const std::filesystem::path& path) {
  auto value = read_json(path);
  auto r = (value.is_array() ? value : value.at("requests")).get<std::vector<RepairRequest>>();
  if (r.empty()) throw std::invalid_argument("empty repair requests");
  return r;
}
std::string sha256(const Bytes& bytes) { Hash h; h.update(bytes.data(), bytes.size()); return h.finish(); }
std::string sha256_file(const std::filesystem::path& path) {
  std::ifstream file(path, std::ios::binary);
  if (!file) throw std::runtime_error("cannot open file for SHA256: " + path.string());
  Hash h; std::array<char, 65536> data{};
  while (file) { file.read(data.data(), data.size()); if (file.gcount()) h.update(data.data(), file.gcount()); }
  if (!file.eof()) throw std::runtime_error("file read failed for SHA256");
  return h.finish();
}
} // namespace arcs
