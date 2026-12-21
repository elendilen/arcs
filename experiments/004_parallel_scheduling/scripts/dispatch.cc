// Offline and end-to-end experiments use the same single-threaded launcher.
// fork happens only inside this new executable, never inside a threaded Worker.
#include "dispatch.hh"
#include <algorithm>
#include <atomic>
#include <fstream>
#include <iostream>
#include <sstream>
#include <sched.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <thread>
#include <numeric>
#include <filesystem>
namespace four {
arcs::Json metrics=arcs::Json::object();
unsigned* writes=nullptr;
using namespace std;
static_assert(atomic<int>::is_always_lock_free);
struct Batch{int first,len;};
struct alignas(128) Unit{
  double start,end,claims,cpu;
  long peak_kib;
  int batches,planes;
};
struct Shared{
  alignas(128) atomic<int> next{0};
  alignas(128) atomic<int> ready{0};
  alignas(128) atomic<int> start{0};
  Unit u[16]{};
};
double cpu_time(){
  timespec t{};clock_gettime(CLOCK_PROCESS_CPUTIME_ID,&t);
  return t.tv_sec+1e-9*t.tv_nsec;
}
static auto load_sample(const vector<int>& cores){
  map<int,pair<long,long>> sample;
  ifstream input("/proc/stat");
  string line;
  while(getline(input,line)){
    if(!line.starts_with("cpu")||!isdigit(line[3]))continue;
    istringstream ss(line.substr(3));
    int id;long user,nice,sys,idle,wait,irq,soft,steal;
    if(ss>>id>>user>>nice>>sys>>idle>>wait>>irq>>soft>>steal)
      sample[id]={user+nice+sys+irq+soft+steal,idle+wait};
  }
  return sample;
}
static string adaptive(const vector<int>& cores){
  double start=now();
  auto first=load_sample(cores);
  usleep(80000);
  auto last=load_sample(cores);
  vector<double> util;
  for(int core:cores){
    long active=last.at(core).first-first.at(core).first;
    long idle=last.at(core).second-first.at(core).second;
    util.push_back(double(active)/max(1L,idle+active));
  }
  metrics["observed_load"]=util;
  metrics["decision_s"]=now()-start;
  auto [low,high]=minmax_element(util.begin(),util.end());
  return (*high-*low>=0.5)?"guided":"static";
}
static int take(atomic<int>& next,int n,int p,int batch,int& length) {
  if(batch>0){
    int first=next.fetch_add(batch,memory_order_relaxed);
    length=min(batch,n-first);
    return first;
  }
  int first=next.load(memory_order_relaxed);
  while(first<n){
    length=(n-first+2*p-1)/(2*p);
    if(next.compare_exchange_weak(first,first+length,memory_order_relaxed))return first;
  }
  return n;
}
void dispatch(int n, const function<void(int)>& plane){
  double began=now();
  vector<int> cores;
  stringstream ss(getenv("A4_CORES")); string item;
  while(getline(ss,item,','))cores.push_back(stoi(item));
  int p=int(cores.size());
  need(p>0&&p<=16&&n%p==0,"bad partition");
  string policy=getenv("A4_POLICY");
  string dir=getenv("A4_DIR");
  if(policy=="adaptive")policy=adaptive(cores);
  bool fixed=policy=="static";
  int batch=policy.starts_with("b")?stoi(policy.substr(1)):0;
  need(fixed||policy=="guided"||batch>0,"unknown policy");
  bool replay=getenv("A4_TRACE")!=nullptr;
  bool check=getenv("A4_CHECK")!=nullptr;
  bool quiet=getenv("A4_QUIET")!=nullptr;
  need(!quiet||(!check&&!replay),"bad instrument options");
  Region state(1,sizeof(Shared)),schedule(p,n*sizeof(Batch)),coverage(1,4*n*sizeof(unsigned));
  auto* shared=new(state.ptr)Shared{};
  if(check)writes=(unsigned*)coverage.ptr;
  auto jobs=[&](int i){return reinterpret_cast<Batch*>(schedule.slice(i));};
  vector<int> assigned(p,0);
  if(replay){
    ifstream stream(getenv("A4_TRACE"),ios::binary);
    int q=0,m=0;stream.read((char*)&q,4);stream.read((char*)&m,4);
    need(stream&&q==p&&m==n,"bad replay dimensions");
    vector<bool> seen(n);
    for(int i=0;i<p;++i){
      stream.read((char*)&assigned[i],4);
      need(stream&&assigned[i]>=0&&assigned[i]<=n,"bad replay count");
      stream.read((char*)jobs(i),assigned[i]*sizeof(Batch));
      need(bool(stream),"short replay file");
      for(int j=0;j<assigned[i];++j){
        auto [a,len]=jobs(i)[j];
        need(a>=0&&a<n&&len>0&&len<=n-a,"bad batch");
        for(int k=a;k<a+len;++k){need(!seen[k],"repeated plane");seen[k]=true;}
      }
    }
    need(count(seen.begin(),seen.end(),true)==n,"bad coverage");
  }
  int pid0=getpid();vector<int> workers;
  need(distance(filesystem::directory_iterator("/proc/self/task"),filesystem::directory_iterator{})==1,"parallel launch must be single-threaded");
  for(int i=0;i<p;i++){
    int pid=fork();
    if(pid<0)throw runtime_error("fork failed");
    if(pid==0){
      prctl(PR_SET_PDEATHSIG,SIGKILL);
      if(getppid()!=pid0)_exit(77);
      cpu_set_t set;CPU_ZERO(&set);CPU_SET(cores[i],&set);
      if(sched_setaffinity(0,sizeof(set),&set))_exit(71);
      auto& u=shared->u[i];Batch* history=jobs(i);
      shared->ready.fetch_add(1);
      while(!shared->start.load(memory_order_acquire))__builtin_ia32_pause();
      try{
        u.start=now();double cpu0=cpu_time();
        for(;;){
          int a=0,len=0;
          if(replay){
            if(u.batches==assigned[i])break;
            a=history[u.batches].first;len=history[u.batches].len;
          }else if(fixed){
            if(u.batches)break;
            a=i*(n/p);len=n/p;
          }else{
            double before=quiet?0:now();
            a=take(shared->next,n,p,batch,len);
            if(!quiet)u.claims+=now()-before;
            if(a>=n)break;
          }
          if(!quiet&&!replay)history[u.batches]={a,len};
          for(int z=a;z<a+len;++z)plane(z);
          ++u.batches;u.planes+=len;
        }
        u.end=now();u.cpu=cpu_time()-cpu0;
        rusage r{};getrusage(RUSAGE_SELF,&r);u.peak_kib=r.ru_maxrss;
        _exit(0);
      }catch(...){_exit(72);}
    }
    workers.push_back(pid);
  }
  while(shared->ready.load()!=p&&now()-began<15)usleep(50);
  double started=now();shared->start.store(1,memory_order_release);
  bool ok=shared->ready.load()==p;
  for(int pid:workers){
    int status=0;pid_t result;
    do{result=waitpid(pid,&status,0);}while(result<0&&errno==EINTR);
    if(result!=pid||!WIFEXITED(status)||WEXITSTATUS(status)){
      cerr<<"child status "<<status<<endl;ok=false;
    }
  }
  need(ok,"failed parallel decode");
  double finished=now(),first=finished,last=started,claim=0,cpu=0;
  int planes=0,batches=0;
  auto stats=arcs::Json::array();
  for(int i=0;i<p;i++){
    auto& u=shared->u[i];
    first=min(first,u.end);last=max(last,u.end);claim=max(claim,u.claims);
    cpu+=u.cpu;planes+=u.planes;batches+=u.batches;
    stats.push_back({{"core",cores[i]},{"batches",u.batches},{"planes",u.planes},{"elapsed_s",u.end-u.start},
      {"start_s",u.start-started},{"end_s",u.end-started},{"claim_s",u.claims},{"cpu_s",u.cpu},{"peak_kib",u.peak_kib}});
  }
  need(planes==n,"incorrect plane count");
  if(check){
    need(all_of(writes,writes+n*4,[](unsigned x){return x==1;}),"missing output subchunks");
    writes=nullptr;metrics["checked_unique_outputs"]=n*4;
  }
  if(!quiet){
    ofstream trace(dir+"/schedule.bin",ios::binary);
    trace.write((char*)&p,4);trace.write((char*)&n,4);
    vector<bool> seen(n);
    for(int i=0;i<p;++i){
      int count=shared->u[i].batches;
      trace.write((char*)&count,4);trace.write((char*)jobs(i),count*sizeof(Batch));
      for(int j=0;j<count;j++){
        auto [a,len]=jobs(i)[j];
        for(int z=a;z<a+len;z++){if(seen[z])throw runtime_error("duplicate batch");seen[z]=true;}
      }
    }
    trace.close();need(bool(trace),"schedule write failed");
    need(count(seen.begin(),seen.end(),true)==n,"incomplete schedule");
  }
  metrics.update({{"workers",stats},{"actual_policy",policy},{"replay",replay},{"loop_s",last-started},
      {"tail_s",last-first},{"claim_max_s",claim},{"child_cpu_s",cpu},{"batches",batches},{"planes",planes},
      {"fork_and_setup_s",started-began},{"reap_s",finished-last},{"record_and_check_s",now()-finished},{"quiet",quiet}});
}
} // namespace four
