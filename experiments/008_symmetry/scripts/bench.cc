#include <execinfo.h>
#include "wise.hh"
#include <hiredis/hiredis.h>
#include <fstream>
#include <signal.h>
#include <sys/prctl.h>
// ru_maxrss may include the parent Python resident set from before exec.
// VmHWM belongs to the current process image, including any warm preparation.
static long high_water(){
    ifstream file("/proc/self/status");
    string line;
    while(getline(file,line)) if(line.rfind("VmHWM:",0)==0)return stol(line.substr(6));
    throw runtime_error("no VmHWM");
}
enum Mode { Hyper,Fast,Single,Double,Expanded,Low };
struct Params{
    int n,k,B,num,forced,port,fd,out;
    Mode mode;
    bool warm,overlap;
    int width()const{return num>1?2:1;}
    int endpoints()const{return n*width();}
};
static void signal_to(int fd,char ch){assert(checked(write(fd,&ch,1))==1);}
static void expect(int fd,char ch){char a;assert(checked(read(fd,&a,1))==1 && a==ch);}
struct Channel {
    redisContext* r;
    Channel(int port):r(redisConnect("127.0.0.1",port)){assert(r && !r->err);}
    ~Channel(){redisFree(r);}
    void queues(vector<Wire>& wires,bool sending){
        for(int i=0;i<int(wires.size());i++){
            auto& s=wires[i].data;
            int ret=sending?redisAppendCommand(r,"RPUSH lane%d %b",i,s.data(),s.size())
                           :redisAppendCommand(r,"LPOP lane%d",i);
            assert(ret==REDIS_OK);
        }
        for(auto& w:wires){
            void* ptr=nullptr;
            assert(redisGetReply(r,&ptr)==REDIS_OK);
            auto* result=(redisReply*)ptr;
            if(sending)assert(result->type==REDIS_REPLY_INTEGER && result->integer==1);
            else {
                assert(result->type==REDIS_REPLY_STRING);
                w.data.assign(result->str,result->len);
            }
            freeReplyObject(ptr);
        }
    }
};
struct Header {
    Shape c;
    Placement pos;
    int stripe,p;
    Mode mode;
};
struct Phase{
    double start=0,graph=0,color=0,translate=0,end=0;
    long bytes=0,plans=0,choices=0;
};
struct Coordinator {
    Params cfg;
    map<int,unique_ptr<Full>> full;
    map<int,Pattern> pattern;
    map<int,Wise> wise;
    Coordinator(Params cfg):cfg(cfg){}
    void decide(Shape c,Phase& m){
        double a=ms(),b;
        if(cfg.mode==Hyper || cfg.mode==Fast){
            if(full.count(c.f))return;
            auto& f=full[c.f];
            f=make_unique<Full>(c);
            f->build(cfg.mode==Fast);
            b=ms();
            f->assign();m.choices+=f->ops.size();
        }else if(cfg.mode==Low){
            if(wise.count(c.f))return;
            auto w=Wise(c);
            b=ms();
            w.decide(c,cfg.width()==2);
            wise.emplace(c.f,w);
        }else{
            bool key=c.partial(c.fy());
            if(pattern.count(key))return;
            Representative rep(c,cfg.mode!=Single);
            b=ms();
            pattern[key]=rep.color();m.choices+=c.q;
        }
        m.plans++;m.graph+=b-a;m.color+=ms()-b;
    }
    vector<Wire> prepare(int first,Phase& m){
        int L=cfg.width(),n=cfg.n;
        vector<Placement> pos;
        for(int a=0;a<L;a++){
            pos.emplace_back(n,first+a,cfg.forced);
            decide(Shape(n,cfg.k,cfg.B,pos.back().f),m);
        }
        Slots schedule;
        if(cfg.mode==Low && L==2){
            double t=ms();
            schedule=match(Shape(n,cfg.k,cfg.B,pos[0].f),pos.data());
            m.color+=ms()-t;
        }
        vector<Wire> wires(cfg.endpoints());
        for(int a=0;a<L;a++){
            Shape c(n,cfg.k,cfg.B,pos[a].f);
            vector<Program> program(n+1);
            Emit emit{program.data(),-1};
            if(cfg.mode==Hyper || cfg.mode==Fast)full.at(c.f)->emit(emit);
            if(cfg.mode==Expanded) Expansion(c,pattern.at(c.partial(c.fy()))).expand(emit);
            for(int i=1;i<=n;i++){
                int p=pos[a].local[i];
                auto& w=wires[a*n+i-1];
                w.put(Header{c,pos[a],first+a,p,cfg.mode});
                if(cfg.mode==Low){
                    w.putv(schedule);
                    wise.at(c.f).send(c,p,w);
                }else if(cfg.mode==Single || cfg.mode==Double) w.put(pattern.at(c.partial(c.fy())));
                else {program[p].finish();program[p].pack(w);}
                m.bytes+=w.data.size();
            }
        }
        return wires;
    }
    void run(int writefd,int readfd){
        rlimit lim{16ULL<<30,16ULL<<30};
        checked(setrlimit(RLIMIT_AS,&lim));
        Channel channel(cfg.port);
        vector<Phase> log(cfg.num/cfg.width());
        expect(readfd,'R');
        double warm=0;
        Phase pre;
        if(cfg.warm){
            auto t=ms();
            decide(Shape(cfg.n,cfg.k,cfg.B,cfg.forced),pre);warm=ms()-t;
        }
        auto initial=high_water();
        long resident=0,total=0;
        ifstream("/proc/self/statm")>>total>>resident;
        double start=ms();
        for(int i=0;i<int(log.size());i++){
            auto& a=log[i];a.start=ms();
            auto wires=prepare(i*cfg.width(),a);
            a.translate=ms()-a.start-a.graph-a.color;
            channel.queues(wires,true);
            signal_to(writefd,'Q'); expect(readfd,'A');
            a.end=ms();
            signal_to(writefd,'G');expect(readfd,'K');
        }
        expect(readfd,'F');
        auto end=ms(),peak=double(high_water());
        Json report={{"start",start},{"end",end},{"peak",peak},{"warm_ms",warm},{"warm_plans",pre.plans},
            {"before_peak",initial},{"before_rss",resident*sysconf(_SC_PAGESIZE)/1024}};
        for(auto& a:log)report["phases"].push_back({a.start,a.graph,a.color,a.translate,a.end,a.bytes,a.plans,a.choices});
        ofstream("control.json")<<report.dump()<<endl;
    }
};

// A pool of per-physical-node endpoints. The ingress thread hands each worker
// its own Redis payload. The controller and data process share no plan objects.
struct Workers {
    Params cfg;
    unique_ptr<Net> net[2];
    vector<thread> pool;
    vector<Wire> inbox;
    mutex mu;
    condition_variable changed;
    int generation=0,done=0,live=0;
    bool stopping=false;
    unique_ptr<Barrier> barrier;
    Workers(Params c):cfg(c){
        for(int a=0;a<cfg.width();a++)net[a]=make_unique<Net>(cfg.n+2);
        for(int i=0;i<cfg.endpoints();i++)pool.emplace_back([this,i]{
            ClayWorker clay; WiseWorker wise;
            int gen=0;
            unique_lock<mutex> lk(mu);
            live++;changed.notify_all();
            for(;;){
                changed.wait(lk,[&]{return stopping || gen!=generation;});
                if(stopping)return;
                gen=generation;
                lk.unlock();
                Wire& w=inbox[i];
                Header h=w.get<Header>();
                int lane=i/cfg.n,p=h.p;
                Job j{h.c,h.pos,h.stripe,cfg.fd,cfg.out,*net[lane]};
                assert(j.phys(p)==i%cfg.n+1+(p==cfg.n?lane:0));
                if(h.mode==Low) wise.run(j,p,w,*barrier);
                else{
                    Program a;
                    if(h.mode==Single || h.mode==Double){
                        double t=ms();
                        Emit mine{&a,p};
                        Expansion(h.c,w.get<Pattern>()).expand(mine);
                        a.finish();
                        j.count(p).expand=ms()-t;
                    }else a.unpack(w);
                    assert(w.p==w.data.size());
                    clay.run(j,p,a);
                }
                lk.lock();
                if(++done==cfg.endpoints()){end=ms();changed.notify_all();}
            }
        });
        unique_lock<mutex> lk(mu);changed.wait(lk,[&]{return live==cfg.endpoints();});
    }
    ~Workers(){
        {lock_guard<mutex> lk(mu);stopping=true;changed.notify_all();}
        for(auto& th:pool)th.join();
    }
    struct Batch{
        double start=0,end=0,expand=0;
        long bytes=0,read=0,written=0,buffer=0,ops=0,cross=0;
        array<long,maxN+2> sent{},received{};
    };
    double end=0;
    void collect(Batch& b){
        unique_lock<mutex> lk(mu);
        changed.wait(lk,[&]{return done==cfg.endpoints();});b.end=end;
        for(auto& w:inbox)b.bytes+=w.data.size();
        for(int a=0;a<cfg.width();a++){
            long tx=0,rx=0;
            for(int i=0;i<cfg.n+2;i++){
                auto& x=net[a]->counts[i];
                b.sent[i]+=x.sent;b.received[i]+=x.received;
                b.expand=max(b.expand,x.expand);
                b.read+=x.read;b.written+=x.written;b.ops+=x.instructions;
                b.buffer=max(b.buffer,x.buffer);b.cross=max(b.cross,x.cross);
                tx+=x.sent;rx+=x.received;x={};
            }
            assert(tx==rx && tx>0);
        }
        assert(b.written==long(cfg.B)*cfg.width());
    }
    void run(int readfd,int writefd){
        Channel channel(cfg.port);
        vector<Batch> stats(cfg.num/cfg.width());
        signal_to(writefd,'R');
        for(int i=0;i<int(stats.size());i++){
            vector<Wire> pending(cfg.endpoints());
            expect(readfd,'Q');channel.queues(pending,false);
            signal_to(writefd,'A');expect(readfd,'G');
            if(i && cfg.overlap)collect(stats[i-1]);
            {
                lock_guard<mutex> lk(mu);
                inbox.swap(pending);barrier=make_unique<Barrier>();
                done=0;generation++;stats[i].start=ms();changed.notify_all();
            }
            if(!cfg.overlap)collect(stats[i]);
            signal_to(writefd,'K');
        }
        if(cfg.overlap)collect(stats.back());
        signal_to(writefd,'F');
        Json report={{"peak",high_water()}};
        for(auto& a:stats)report["phases"].push_back({a.start,a.end,a.expand,a.bytes,a.read,a.written,
            a.buffer,a.ops,a.sent,a.received,a.cross});
        ofstream("worker.json")<<report.dump()<<endl;
    }
};
int main(int argc,char** argv){
    if(argc==5){
        int n=stoi(argv[1]),forced=stoi(argv[3]);
        for(int i=0;i<stoi(argv[2]);i++){
            Placement p(n,i,forced);
            cout<<n<<","<<i<<","<<p.f;
            for(int j=0;j<n;j++)cout<<","<<p.phys[j];
            cout<<"\n";
        }
        return 0;
    }
    assert(argc==12);
    Params cfg{stoi(argv[1]),stoi(argv[2]),stoi(argv[3]),stoi(argv[4]),stoi(argv[5]),stoi(argv[6]),
               stoi(argv[7]),stoi(argv[8]),Mode(stoi(argv[9])),bool(stoi(argv[10])),bool(stoi(argv[11]))};
    signal(SIGPIPE,SIG_IGN);
    signal(SIGSEGV,[](int sig){void* frames[30];int n=backtrace(frames,30);backtrace_symbols_fd(frames,n,2);_exit(128+sig);});
    gf16(2,2);galois_single_multiply(2,2,8);gf_mul(1,2);
    assert(cfg.num==1 || cfg.num%2==0);
    int req[2],ack[2];checked(pipe(req));checked(pipe(ack));
    auto pid=checked(fork());
    if(pid==0){
        prctl(PR_SET_PDEATHSIG,SIGKILL);
        close(req[1]);close(ack[0]);
        Workers(cfg).run(req[0],ack[1]);return 0;
    }
    close(req[0]);close(ack[1]);close(cfg.fd);close(cfg.out);
    Coordinator(cfg).run(req[1],ack[0]);
    int status;
    checked(waitpid(pid,&status,0));
    assert(WIFEXITED(status) && WEXITSTATUS(status)==0);
}
