#pragma once

#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <cstdio>
#include <fcntl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include <vector>

class DataPacket;

namespace arcs_trace {

enum Kind : uint32_t {
    request = 1, graph_ready, placement_ready, plan_ready, dispatch_done, output_written,
    output_synced, plan_tasks, wire_commands, read_io, write_io, compute, setup,
    queue_push, queue_pop, send_packet, recv_packet, thread_start, send_io, plan_load,
    init_begin, init_end, tune_begin, tune_end, model
};

struct Record {
    uint64_t begin, end, key, amount;
    uint32_t thread, kind;
};
static_assert(sizeof(Record) == 40, "unexpected native trace layout");

inline uint64_t now() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return uint64_t(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

inline bool detailed() {
    static const bool enabled = std::getenv("ARCS_TRACE_DETAIL") != nullptr;
    return enabled;
}

inline uint32_t thread_id() {
    static thread_local const uint32_t id = syscall(SYS_gettid);
    return id;
}

inline void append(const char* path, const Record* records, size_t count) {
    if (!path) return;
    const int fd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) std::abort();
    const size_t bytes = count * sizeof(Record);
    ssize_t written;
    do { written = write(fd, records, bytes); } while (written < 0 && errno == EINTR);
    if (written != static_cast<ssize_t>(bytes)) std::abort();
    close(fd);
}

inline void mark(Kind kind, uint64_t key = 0, uint64_t amount = 0) {
    static const char* path = std::getenv("ARCS_TRACE_STAGES");
    const uint64_t t = now();
    const Record record{t, t, key, amount, thread_id(), kind};
    append(path, &record, 1);
}

struct Buffer {
    std::vector<Record> entries;
    void flush() {
        if (entries.empty()) return;
        append(std::getenv("ARCS_TRACE_FILE"), entries.data(), entries.size());
        entries.clear();
    }
    ~Buffer() { flush(); }
};

inline void event(Kind kind, uint64_t begin, uint64_t key = 0, uint64_t amount = 0) {
    if (!detailed()) return;
    static thread_local Buffer buffer;
    const uint64_t end = now();
    buffer.entries.push_back({begin ? begin : end, end, key, amount, thread_id(), kind});
    if (buffer.entries.size() == 8192) buffer.flush();
}

inline uint64_t start() { return detailed() ? now() : 0; }

inline uint64_t packet_key(unsigned int ip, int dagidx) {
    return (uint64_t(ip) << 32) | uint32_t(dagidx);
}

struct Scope {
    Kind kind;
    uint64_t begin;
    explicit Scope(Kind type) : kind(type), begin(start()) {}
    void finish() {
        if (!begin) return;
        event(kind, begin);
        begin = 0;
    }
    ~Scope() { finish(); }
};

inline ssize_t read_fragment(int fd, void* dst, size_t bytes, off_t offset) {
    const uint64_t begin = start();
    const ssize_t n = pread(fd, dst, bytes, offset);
    event(read_io, begin, offset, n > 0 ? n : 0);
    return n;
}

inline void sync_output(const char* path) {
    mark(output_written);
    const uint64_t begin = start();
    const int fd = open(path, O_RDWR);
    if (fd < 0 || fdatasync(fd) || close(fd)) std::abort();
    event(write_io, begin);
    mark(output_synced);
}

}  // namespace arcs_trace
