#include "core/coord_core.hh"
#include <unistd.h>
#include <chrono>
#include <fstream>
#include <iostream>
#include <stdexcept>

namespace {
void require(bool ok,const char* why) { if (!ok) throw std::runtime_error(why); }
template<class F> void rejects(F call) {
  try { call(); } catch (const std::exception&) { return; }
  throw std::runtime_error("existing output was accepted");
}
}
int main() {
  auto path=std::filesystem::temp_directory_path()/
      ("arcs-output-test-"+std::to_string(::getpid())+"-"+
       std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
  try {
    std::filesystem::create_directory(path);
    arcs::SystemConfig config; config.run_id="guard"; config.metrics_dir=(path/"metrics").string();
    arcs::Manifest manifest; manifest.run_id=config.run_id;
    arcs::Coordinator coordinator(config,manifest,{});
    const auto existing=path/"existing.json";
    arcs::write_json(existing,arcs::Json{{"original","preserve me"}});
    const auto before=arcs::sha256_file(existing);
    rejects([&] { coordinator.run(existing); });
    require(arcs::sha256_file(existing)==before,"an existing result or input was overwritten");
    const auto next=path/"new.json";
    { std::ofstream file(next.string()+".tmp"); file<<"existing temporary data"; }
    rejects([&] { coordinator.run(next); });
    require(!std::filesystem::exists(next),"a conflicting temporary file was ignored");
    const auto fresh=path/"fresh.json";
    require(!coordinator.run(fresh),"an empty request list should fail");
    require(arcs::read_json(fresh).at("summary").at("status")=="failed",
            "fresh failed runs must preserve a readable result");
    std::filesystem::remove_all(path);
    std::cout<<"coordinator: output preservation and failed result persistence passed\n";
    return 0;
  } catch(const std::exception& e) {
    std::cerr<<e.what()<<'\n'; std::filesystem::remove_all(path); return 1;
  }
}
