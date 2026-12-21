#pragma once
#include "ec/include/clay_codec.hh"
#include <sys/mman.h>
#include <sys/wait.h>
#include <spawn.h>
#include <unistd.h>
#include <stdexcept>
// Avoid forking the multithreaded worker. Pass only the already received
// one-quarter payloads via an anonymous memory file to the decoder.
namespace four {
inline arcs::Bytes bridge(const arcs::codec::Parameters& p,int lost,const std::map<int,arcs::Bytes>& inputs){
  int fd=memfd_create("arcs4",MFD_CLOEXEC);
  if(fd<0)throw std::runtime_error("memfd failed");
  struct Guard{int fd;~Guard(){close(fd);}} guard{fd};
  if(inputs.size()!=size_t(p.d)||p.m!=4||inputs.contains(lost))throw std::runtime_error("helper count");
  for(auto& [i,data]:inputs){
    if(i<0||i>=p.k+p.m||data.size()!=p.block_bytes/4||write(fd,data.data(),data.size())!=ssize_t(data.size()))
      throw std::runtime_error("bridge write failed");
  }
  posix_spawn_file_actions_t actions;
  posix_spawn_file_actions_init(&actions);
  posix_spawn_file_actions_adddup2(&actions,fd,STDIN_FILENO);
  char* exe=getenv("A4_ENGINE");
  std::string k=std::to_string(p.k),l=std::to_string(lost);
  char* args[]={exe,k.data(),l.data(),nullptr};
  pid_t pid=0;
  int err=posix_spawn(&pid,exe,&actions,nullptr,args,environ);
  posix_spawn_file_actions_destroy(&actions);
  if(err)throw std::runtime_error("decoder spawn failed");
  int status=0;pid_t result;
  do{result=waitpid(pid,&status,0);}while(result<0&&errno==EINTR);
  if(result!=pid||!WIFEXITED(status)||WEXITSTATUS(status))throw std::runtime_error("decoder exit error");
  arcs::Bytes out(p.block_bytes);
  if(pread(fd,out.data(),out.size(),0)!=ssize_t(out.size()))throw std::runtime_error("bridge read failed");
  return out;
}
}
