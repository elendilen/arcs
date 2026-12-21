#pragma once
#include "common/types.hh"
#include <functional>
#include <string>
#include <cstdint>
#include <unistd.h>
#include <sys/mman.h>
#include <stdexcept>
namespace four {
extern arcs::Json metrics;
extern unsigned* writes;
inline void mark(unsigned index) {
  if (writes && __atomic_fetch_add(writes+index,1u,__ATOMIC_RELAXED)!=0) _exit(66);
}
inline double now(){
  timespec t{}; clock_gettime(CLOCK_MONOTONIC,&t);
  return t.tv_sec + t.tv_nsec*1e-9;
}
inline void need(bool condition,const std::string& error){
  if(!condition)throw std::runtime_error(error);
}
struct Region {
  size_t stride,bytes;
  char* ptr;
  explicit Region(size_t n,size_t len):stride(len),bytes(n*len){
    ptr=static_cast<char*>(mmap(nullptr,bytes,PROT_READ|PROT_WRITE,MAP_SHARED|MAP_ANONYMOUS,-1,0));
    need(ptr!=MAP_FAILED,"shared memory allocation failed");
  }
  Region(const Region&)=delete;
  char* slice(int i){return ptr+stride*i;}
  ~Region(){munmap(ptr,bytes);}
};
void dispatch(int count, const std::function<void(int)>& plane);
}
