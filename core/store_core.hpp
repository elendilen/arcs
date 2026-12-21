#pragma once

// File-only adaptation of NCBlob/core/store_core.hpp. LocalStore still sends
// every requested range to Rust; the thin C ABI replaces the original cxx
// generated bridges so the selected storage can be built without old bundles.
#include <array>
#include <cctype>
#include <cstdint>
#include <filesystem>
#include <span>
#include <stdexcept>
#include <string>

extern "C" {
int arcs_store_size(const char*, std::uint64_t*, char*, std::size_t);
int arcs_store_read_range(const char*, std::uint64_t, unsigned char*, std::size_t, char*, std::size_t);
int arcs_store_write_new(const char*, const unsigned char*, std::size_t, char*, std::size_t);
int arcs_store_sync(const char*, char*, std::size_t);
}

namespace arcs {
class LocalStore {
public:
  explicit LocalStore(const std::filesystem::path& root) {
    std::filesystem::create_directories(root);
    root_ = std::filesystem::canonical(root);
    if (!std::filesystem::is_directory(root_))
      throw std::invalid_argument("storage root is not a directory");
  }

  // A flat readable key includes run/stripe/chunk or run/request/output.
  // It is never hashed; colocated chunks cannot silently collide.
  std::filesystem::path path_for(const std::string& key) const {
    if (key.empty() || key.size() > 240 || key == "." || key == "..")
      throw std::invalid_argument("invalid storage key");
    for (const unsigned char c : key) {
      if (!std::isalnum(c) && c != '_' && c != '-' && c != '.' && c != ':')
        throw std::invalid_argument("storage key contains a path separator or invalid character");
    }
    return root_ / key;
  }

  bool contains(const std::string& key) const {
    const auto path = path_for(key);
    if (std::filesystem::is_symlink(std::filesystem::symlink_status(path)))
      throw std::invalid_argument("symbolic links are not storage blocks");
    return std::filesystem::is_regular_file(path);
  }

  std::uint64_t size(const std::string& key) const {
    std::uint64_t out = 0;
    const auto path = path_for(key).string();
    std::array<char, 1024> error{};
    check(arcs_store_size(path.c_str(), &out, error.data(), error.size()), error);
    return out;
  }

  void read_range(const std::string& key, std::span<char> output, std::uint64_t offset) const {
    const auto path = path_for(key).string();
    std::array<char, 1024> error{};
    check(arcs_store_read_range(path.c_str(), offset,
        reinterpret_cast<unsigned char*>(output.data()), output.size(), error.data(), error.size()), error);
  }

  void write_new(const std::string& key, std::span<const char> input) const {
    const auto path = path_for(key).string();
    std::array<char, 1024> error{};
    check(arcs_store_write_new(path.c_str(), reinterpret_cast<const unsigned char*>(input.data()),
        input.size(), error.data(), error.size()), error);
  }

  void sync(const std::string& key) const {
    const auto path = path_for(key).string();
    std::array<char, 1024> error{};
    check(arcs_store_sync(path.c_str(), error.data(), error.size()), error);
  }

private:
  static void check(int result, const std::array<char, 1024>& error) {
    if (result != 0) throw std::runtime_error(std::string("local storage: ") + error.data());
  }
  std::filesystem::path root_;
};
} // namespace arcs
