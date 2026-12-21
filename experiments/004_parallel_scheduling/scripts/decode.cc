#include "dispatch.hh"
#include "ec/include/clay_codec.hh"
#include <fstream>
#include <iostream>
#include <sys/resource.h>
#include <sys/prctl.h>
#include <signal.h>
using namespace std;
using arcs::Bytes;
using arcs::Json;
void require(bool ok,const string& message){four::need(ok,message);}
Bytes read_file(const std::filesystem::path& p){std::ifstream f(p,std::ios::binary|std::ios::ate);require(bool(f),"cannot open "+p.string());auto n=f.tellg();require(n>=0,"cannot size source");Bytes b(static_cast<std::size_t>(n));f.seekg(0);f.read(b.data(),b.size());require(bool(f),"short read "+p.string());return b;}

int main(int argc,char**argv){
 try {
  prctl(PR_SET_PDEATHSIG,SIGKILL);
  std::map<int,Bytes> packed;
  int data_k=0,failed=-1;
  filesystem::path dir(getenv("A4_DIR"));
  if(argc==2){
  const auto run=filesystem::absolute(argv[1]);
  auto config=arcs::load_config(run/"config.json");auto manifest=arcs::load_manifest(run/"manifest.json");auto requests=arcs::load_requests(run/"requests.json");require(requests.size()==1,"one request required");const auto& request=requests[0];const auto& stripe=arcs::find_stripe(manifest,request.stripe_id);const auto lost=request.lost_index;
  const auto& lost_block=arcs::find_block(stripe,lost);require(!std::filesystem::exists(std::filesystem::path(arcs::find_node(config,lost_block.node_id).data_dir)/lost_block.key),"lost block must remain absent");
  auto parameters=arcs::codec::get_parameters(stripe.k,stripe.m,stripe.block_bytes);auto ranges=arcs::codec::repair_ranges(parameters,lost);
  
  for(const auto& [helper,read_ranges]:ranges){const auto& block=arcs::find_block(stripe,helper);const auto& node=arcs::find_node(config,block.node_id);Bytes source=read_file(std::filesystem::path(node.data_dir)/block.key);require(source.size()==stripe.block_bytes,"wrong healthy file size");auto& payload=packed[helper];payload.reserve(stripe.block_bytes/4);
   for(const auto& range:read_ranges){require(range.offset+range.length<=source.size(),"range outside block");payload.insert(payload.end(),source.begin()+range.offset,source.begin()+range.offset+range.length);}
   require(payload.size()==stripe.block_bytes/4,"decoder receives only legal quarter block");
  }

  data_k=stripe.k;failed=lost;
  four::metrics["expected_sha256"]=lost_block.sha256;
  four::metrics["source_missing"]=true;
  }else if(argc==3){
   data_k=stoi(argv[1]);failed=stoi(argv[2]);
   require(data_k==36&&lseek(0,0,SEEK_END)==39*8388608LL,"bridge input length");
   require(lseek(0,0,SEEK_SET)==0,"memfd seek");
   for(int i=0;i<data_k+4;i++)if(i!=failed){
     auto& bytes=packed[i];bytes.resize(8388608);
     require(read(0,bytes.data(),bytes.size())==ssize_t(bytes.size()),"bridge read");
   }
  }else throw runtime_error("usage: decode input_dir or decode k lost");
  double begin=four::now();
  auto p=arcs::codec::get_parameters(data_k,4,33554432);
  auto output=arcs::codec::repair(p,failed,packed);
  double wall=four::now()-begin;
  require(output.size()==33554432,"short result");
  auto &m=four::metrics;
  m["decode_s"]=wall;
  m["k"]=data_k;m["lost"]=failed;m["helper_count"]=packed.size();
  m["helper_bytes"]=packed.size()*8388608;
  if(argc==2){
    auto source=read_file(filesystem::path(argv[1])/"validation/repair_000.original");
    m["actual_sha256"]=arcs::sha256(output);
    m["bytes_equal"]=source==output&&m.at("actual_sha256")==m.at("expected_sha256");
    require(m.at("bytes_equal").get<bool>(),"byte or hash mismatch");
  }else require(pwrite(0,output.data(),output.size(),0)==ssize_t(output.size()),"output bridge");
  rusage usage{};getrusage(RUSAGE_SELF,&usage);m["parent_peak_kib"]=usage.ru_maxrss;
  arcs::write_json(dir/"decode.json",m);
  return 0;
 }catch(const exception&e){cerr<<e.what()<<endl;return 2;}
}
