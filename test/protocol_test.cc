#include "protocol/BlockCommand.hh"
#include "common/types.hh"
#include <iostream>
#include <stdexcept>

namespace {
void require(bool ok, const char* why) { if (!ok) throw std::runtime_error(why); }
template<class F> void rejects(F call) {
  try { call(); } catch (const std::exception&) { return; }
  throw std::runtime_error("invalid input was accepted");
}
}
int main() {
  try {
    arcs::BlockCommand command;
    command.kind="read"; command.run_id="run"; command.request_id="r1";
    command.block_index=3; command.lost_index=0; command.block_bytes=8388608;
    command.subchunk_bytes=32; command.offsets={0,32,128};
    command.source_key="run__s000__chunk_3";
    auto bytes=arcs::serialize_command(command);
    auto decoded=arcs::deserialize_command(bytes);
    require(arcs::Json(decoded)==arcs::Json(command),"command MessagePack roundtrip");
    arcs::DataPacket data{true,"",{}};
    for (int i=0;i<256;++i) data.data.push_back(static_cast<char>(i));
    const auto packet=arcs::deserialize_data(arcs::serialize_data(data));
    require(packet.success && packet.data==data.data,"all binary byte values must survive transfer");
    auto failure=arcs::deserialize_data(arcs::serialize_data({false,"missing helper",{}}));
    require(!failure.success && failure.error=="missing helper","helper errors must survive transfer");
    arcs::TaskResult result; result.run_id="run"; result.request_id="r1";
    result.success=false; result.error="io failure"; result.timings={{"read",1.2}};
    require(arcs::Json(arcs::deserialize_result(arcs::serialize_result(result)))==arcs::Json(result),"result association roundtrip");
    rejects([] { arcs::deserialize_command({}); });
    bytes.pop_back(); rejects([&] { arcs::deserialize_command(bytes); });
    rejects([] { arcs::validate_token("../escape","key"); });
    require(arcs::sha256(arcs::Bytes{'a','b','c'})=="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad","SHA256 reference vector");
    std::cout << "protocol: binary transport, errors, identities and invalid inputs passed\n";
    return 0;
  } catch (const std::exception& e) { std::cerr<<e.what()<<'\n'; return 1; }
}
