// Offline diagnostic only: links the existing Release objects; no codec source edits.
#define _GNU_SOURCE 1
#include "ec/include/clay_codec.hh"
#include "ec/include/erasure_code_factory.hpp"
#include <rados/buffer.h>
#include <algorithm>
#include <chrono>
#include <csignal>
#include <cstring>
#include <cxxabi.h>
#include <dlfcn.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>

namespace {
using Clock=std::chrono::steady_clock;
using arcs::Json; using arcs::Bytes;
constexpr int max_samples=200000;
std::uintptr_t pcs[max_samples];
volatile std::sig_atomic_t samples=0, dropped=0, sampling=0;
bool counting=false;
struct Counts {std::uint64_t calls=0, inverse_branch=0, data_erasure_cases=0, parity_only_cases=0;};
Counts pft,mds;
void require(bool ok,const std::string& message){if(!ok)throw std::runtime_error(message);}
double cpu(){timespec t{};clock_gettime(CLOCK_THREAD_CPUTIME_ID,&t);return double(t.tv_sec)+double(t.tv_nsec)/1e9;}
double seconds(Clock::time_point t){return std::chrono::duration<double>(Clock::now()-t).count();}
void on_sample(int,siginfo_t*,void* context){
  if(!sampling)return;
  const auto* uc=static_cast<ucontext_t*>(context);
  const auto pc=static_cast<std::uintptr_t>(uc->uc_mcontext.gregs[REG_RIP]);
  const int i=samples;
  if(i<max_samples){pcs[i]=pc;samples=i+1;}else dropped=dropped+1;
}
struct Sampler {
 timer_t timer{}; bool active=false;std::string error;
 void start(){
  samples=0;dropped=0;
  struct sigaction action{};action.sa_sigaction=on_sample;action.sa_flags=SA_SIGINFO;sigemptyset(&action.sa_mask);
  if(sigaction(SIGPROF,&action,nullptr)!=0){error=std::strerror(errno);return;}
  sigevent event{};event.sigev_notify=SIGEV_THREAD_ID;event.sigev_signo=SIGPROF;
  event._sigev_un._tid=static_cast<pid_t>(syscall(SYS_gettid));
  if(timer_create(CLOCK_THREAD_CPUTIME_ID,&event,&timer)!=0){error=std::strerror(errno);return;}
  itimerspec spec{};spec.it_value.tv_nsec=4000000;spec.it_interval.tv_nsec=4000000;
  sampling=1;
  if(timer_settime(timer,0,&spec,nullptr)!=0){sampling=0;error=std::strerror(errno);timer_delete(timer);return;}
  active=true;
 }
 void stop(){if(active){sampling=0;itimerspec spec{};timer_settime(timer,0,&spec,nullptr);timer_delete(timer);active=false;}}
 ~Sampler(){stop();}
};
Json count_json(const Counts& c){return Json{{"calls",c.calls},{"decoding_matrix_inverse_branch",c.inverse_branch},{"data_erasure_cases",c.data_erasure_cases},{"parity_only_cases",c.parity_only_cases}};}
std::string demangle(const char* name){if(!name)return "";int status=0;char* value=abi::__cxa_demangle(name,nullptr,nullptr,&status);std::string result=status==0?value:name;std::free(value);return result;}
Json sample_json(){
 std::map<std::uintptr_t,std::uint64_t> counts;for(int i=0;i<samples;i++)counts[pcs[i]]++;
 Json rows=Json::array();
 for(auto [pc,n]:counts){Dl_info info{};dladdr(reinterpret_cast<void*>(pc),&info);
  const auto base=reinterpret_cast<std::uintptr_t>(info.dli_fbase);
  rows.push_back(Json{{"pc",pc},{"samples",n},{"module",info.dli_fname?info.dli_fname:""},{"module_offset",pc-base},{"module_base",base},{"symbol_addr",reinterpret_cast<std::uintptr_t>(info.dli_saddr)},{"symbol",demangle(info.dli_sname)},{"symbol_offset",info.dli_saddr?pc-reinterpret_cast<std::uintptr_t>(info.dli_saddr):0}});
 }
 return rows;
}
Bytes read_file(const std::filesystem::path& p){std::ifstream f(p,std::ios::binary|std::ios::ate);require(bool(f),"cannot open "+p.string());auto n=f.tellg();require(n>=0,"cannot size source");Bytes b(static_cast<std::size_t>(n));f.seekg(0);f.read(b.data(),b.size());require(bool(f),"short read "+p.string());return b;}
ec::bufferlist aligned_copy(const Bytes& bytes){ec::bufferptr b(ceph::buffer::create_page_aligned(bytes.size()));std::memcpy(b.c_str(),bytes.data(),bytes.size());ec::bufferlist result;result.push_back(std::move(b));return result;}
}
extern "C" int __real_jerasure_matrix_decode(int,int,int,int*,int,int*,char**,char**,int);
extern "C" int __wrap_jerasure_matrix_decode(int k,int m,int w,int* matrix,int row_ones,int* erased,char** data,char** coding,int size){
 if(counting){auto& c=k==2?pft:mds;c.calls++;int edd=0;bool parity0=false;
  for(int i=0;erased[i]>=0;i++){if(erased[i]<k)edd++;if(erased[i]==k)parity0=true;}
  c.data_erasure_cases+=edd>0;c.parity_only_cases+=edd==0;
  c.inverse_branch+=edd>1||(edd>0&&(!row_ones||parity0));
 }
 return __real_jerasure_matrix_decode(k,m,w,matrix,row_ones,erased,data,coding,size);
}
int main(int argc,char**argv){
 try{
  require(argc==5,"usage: diagnose RUN_DIR OUTPUT_JSON MODE(actual|split) OBSERVE(0|1)");
  const auto run=std::filesystem::absolute(argv[1]);const auto output_path=std::filesystem::absolute(argv[2]);
  require(!std::filesystem::exists(output_path),"output exists");std::string mode=argv[3];require(mode=="actual"||mode=="split","unknown mode");bool observe=std::string(argv[4])=="1";
  auto config=arcs::load_config(run/"config.json");auto manifest=arcs::load_manifest(run/"manifest.json");auto requests=arcs::load_requests(run/"requests.json");require(requests.size()==1,"one request required");const auto& request=requests[0];const auto& stripe=arcs::find_stripe(manifest,request.stripe_id);const auto lost=request.lost_index;
  const auto& lost_block=arcs::find_block(stripe,lost);require(!std::filesystem::exists(std::filesystem::path(arcs::find_node(config,lost_block.node_id).data_dir)/lost_block.key),"lost block must remain absent");
  auto prep_start=Clock::now();auto parameters=arcs::codec::get_parameters(stripe.k,stripe.m,stripe.block_bytes);auto ranges=arcs::codec::repair_ranges(parameters,lost);
  std::map<int,Bytes> packed;
  for(const auto& [helper,read_ranges]:ranges){const auto& block=arcs::find_block(stripe,helper);const auto& node=arcs::find_node(config,block.node_id);Bytes source=read_file(std::filesystem::path(node.data_dir)/block.key);require(source.size()==stripe.block_bytes,"wrong healthy file size");auto& payload=packed[helper];payload.reserve(stripe.block_bytes/4);
   for(const auto& range:read_ranges){require(range.offset+range.length<=source.size(),"range outside block");payload.insert(payload.end(),source.begin()+range.offset,source.begin()+range.offset+range.length);}
   require(payload.size()==stripe.block_bytes/4,"decoder receives only legal quarter block");
  }
  const double prepare_s=seconds(prep_start);ranges.clear();
  Json report{{"schema_version",1},{"source_run",run.string()},{"k",stripe.k},{"m",stripe.m},{"lost_index",lost},{"block_bytes",stripe.block_bytes},{"alpha",parameters.alpha},{"subchunk_bytes",parameters.subchunk_bytes},{"helper_count",packed.size()},{"helper_bytes",packed.size()*(stripe.block_bytes/4)},{"mode",mode},{"observe",observe},{"prepare_seconds_excluded",prepare_s},{"input_preparation","offline full healthy-file staging then extraction of only legal quarter-blocks; not a repair I/O or network measurement"},{"sample_hz",250},{"sampling_kind","thread CPU clock signal; interrupted instruction PC only, self samples, no call tree"}};
  Bytes repaired;Json phases=Json::array();
  auto phase=[&](const char* name,auto action){auto t=Clock::now();double c=cpu();action();phases.push_back(Json{{"phase",name},{"wall_s",seconds(t)},{"thread_cpu_s",cpu()-c}});};
  pft={};mds={};counting=observe;Sampler sampler;if(observe)sampler.start();
  const auto begin=Clock::now();const auto cpu_begin=cpu();
  if(mode=="actual"){
   phase("parameter_query",[&]{parameters=arcs::codec::get_parameters(stripe.k,stripe.m,stripe.block_bytes);});
   phase("adapter_repair_including_core_and_cleanup",[&]{repaired=arcs::codec::repair(parameters,lost,packed);});
  }else{
   phase("parameter_query",[&]{parameters=arcs::codec::get_parameters(stripe.k,stripe.m,stripe.block_bytes);});
   ec::ErasureCodeInterfaceRef codec;std::map<int,ec::bufferlist> input,decoded;
   phase("fresh_codec_factory",[&]{ec::ErasureCodeProfile profile{{"k",std::to_string(parameters.k)},{"m",std::to_string(parameters.m)},{"d",std::to_string(parameters.d)}};std::ostringstream errors;codec=ec::ErasureCodeClayFactory{}.make(profile,errors);require(bool(codec),"factory failed: "+errors.str());require(codec->get_sub_chunk_count()==int(parameters.alpha),"wrong alpha");require(codec->get_chunk_size(static_cast<unsigned>(parameters.k*parameters.block_bytes))==parameters.block_bytes,"wrong alignment");});
   phase("input_aligned_copy",[&]{for(const auto& [helper,bytes]:packed)input.emplace(helper,aligned_copy(bytes));});
   phase("clay_decode_call",[&]{require(codec->decode({lost},input,&decoded,int(parameters.block_bytes))==0,"decode failure");});
   phase("output_copy",[&]{require(decoded.size()==1&&decoded.count(lost)&&decoded.at(lost).length()==parameters.block_bytes,"wrong decoded output");const char* p=decoded.at(lost).c_str();repaired.assign(p,p+parameters.block_bytes);});
   phase("codec_input_output_cleanup",[&]{decoded.clear();input.clear();codec.reset();});
  }
  const double wall=seconds(begin),thread_cpu=cpu()-cpu_begin;sampler.stop();counting=false;
  report["measurement"]={{"wall_s",wall},{"thread_cpu_s",thread_cpu},{"phases",phases}};
  report["jerasure_counts"]={{"pft_2_2",count_json(pft)},{"mds",count_json(mds)},{"total_calls",pft.calls+mds.calls},{"note","inverse counts predict the exact branch in unchanged jerasure_matrix_decode; they are not an internal wrapper on inversion"}};
  report["sample_count"]=int(samples);report["dropped_samples"]=int(dropped);report["sampler_error"]=sampler.error;report["samples"]=sample_json();
  // The independent original is read only after the measured decode has ended.
  auto original=read_file(run/"validation/repair_000.original");const auto actual=arcs::sha256(repaired);const bool equal=repaired==original&&actual==lost_block.sha256;
  report["verification"]={{"bytes_equal",equal},{"sha256",actual},{"expected_sha256",lost_block.sha256},{"source_missing",true},{"original_read_after_measurement",true}};
  rusage usage{};getrusage(RUSAGE_SELF,&usage);report["process_peak_rss_kib"]=usage.ru_maxrss;
  std::filesystem::create_directories(output_path.parent_path());arcs::write_json(output_path,report);
  std::cout<<Json{{"status",equal?"passed":"failed"},{"k",stripe.k},{"lost",lost},{"mode",mode},{"observe",observe},{"wall_s",wall},{"samples",int(samples)},{"calls",pft.calls+mds.calls}}.dump()<<'\n';return equal?0:1;
 }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 2;}
}
