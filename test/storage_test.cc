#include "core/store_core.hpp"
#include <unistd.h>
#include <array>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>

namespace {
void require(bool condition,const char* message) { if (!condition) throw std::runtime_error(message); }
template<class F> void rejects(F action) {
  try { action(); } catch (const std::exception&) { return; }
  throw std::runtime_error("invalid storage operation was accepted");
}
} // namespace
int main() {
  const auto root=std::filesystem::temp_directory_path()/("arcs-storage-test-"+std::to_string(getpid()));
  try {
    std::filesystem::create_directory(root);
    arcs::LocalStore store(root);
    const std::array<char,8> bytes{'a','b','c','d','e','f','g','h'};
    store.write_new("run__s0__chunk_0",bytes);
    store.write_new("run__s0__chunk_1",bytes);
    require(store.size("run__s0__chunk_0")==8,"wrong stored size");
    std::array<char,3> range{};
    store.read_range("run__s0__chunk_0",range,2);
    require(range==std::array<char,3>{'c','d','e'},"wrong range bytes");
    rejects([&]{store.read_range("run__s0__chunk_0",range,7);});
    rejects([&]{store.write_new("run__s0__chunk_0",bytes);});
    rejects([&]{store.path_for("../outside");});
    rejects([&]{store.read_range("missing",range,0);});
    store.write_new("run__r0__recovered",bytes);
    store.sync("run__r0__recovered");
    std::filesystem::create_symlink(store.path_for("run__s0__chunk_0"),root/"link");
    rejects([&]{store.read_range("link",range,0);});
    rejects([&]{store.write_new("link",bytes);});
    std::filesystem::remove_all(root);
    std::cout << "storage boundaries, isolation, no-overwrite and sync passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    std::filesystem::remove_all(root);
    return 1;
  }
}
