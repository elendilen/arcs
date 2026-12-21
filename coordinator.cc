#include "core/coord_core.hh"
#include <exception>
#include <iostream>

int main(int argc, char** argv) {
  if (argc != 5) {
    std::cerr << "Usage: coordinator <config.json> <manifest.json> <requests.json> <results.json>\n";
    return 2;
  }
  try {
    auto coordinator = arcs::Coordinator(arcs::load_config(argv[1]),
        arcs::load_manifest(argv[2]), arcs::load_requests(argv[3]));
    return coordinator.run(argv[4]) ? 0 : 1;
  } catch (const std::exception& error) {
    std::cerr << "coordinator: " << error.what() << '\n';
    return 1;
  }
}
