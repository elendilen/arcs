#include "protocol/BlockCommand.hh"
#include <stdexcept>

namespace arcs {
namespace {
Bytes pack(const Json& j) {
  auto bytes = Json::to_msgpack(j);
  return Bytes(bytes.begin(), bytes.end());
}
Json unpack(std::span<const char> data) {
  if (data.empty()) throw std::runtime_error("empty MessagePack message");
  return Json::from_msgpack(data.begin(), data.end());
}
}
Bytes serialize_command(const BlockCommand& c) { return pack(Json(c)); }
BlockCommand deserialize_command(std::span<const char> b) { return unpack(b).get<BlockCommand>(); }
Bytes serialize_result(const TaskResult& r) { return pack(Json(r)); }
TaskResult deserialize_result(std::span<const char> b) { return unpack(b).get<TaskResult>(); }
Bytes serialize_data(const DataPacket& p) {
  // MessagePack's binary type avoids converting payload bytes to JSON numbers.
  std::vector<std::uint8_t> bytes(p.data.begin(), p.data.end());
  return pack(Json{{"success",p.success},{"error",p.error},{"data",Json::binary(std::move(bytes))}});
}
DataPacket deserialize_data(std::span<const char> b) {
  auto j = unpack(b);
  DataPacket p; p.success = j.at("success").get<bool>(); p.error = j.at("error").get<std::string>();
  if (!j.at("data").is_binary()) throw std::runtime_error("helper payload is not binary");
  const auto& data = j.at("data").get_binary(); p.data.assign(data.begin(), data.end());
  return p;
}
} // namespace arcs
