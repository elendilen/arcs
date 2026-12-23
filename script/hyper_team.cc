// One request per process. The coordinator, group agents and persistent logical
// node threads exchange compact messages via real Redis queues on loopback.
#include "scheduler/hyper/team_worker.hh"
#include "scheduler/hyper/load_guard.hh"
#include <hiredis/hiredis.h>
#include <fstream>

namespace arcs::team {
struct Bus {
    redisContext *controller,*workers;
    explicit Bus(int port){
        controller=redisConnect("127.0.0.1",port);
        workers=redisConnect("127.0.0.1",port);
        assert(controller && workers && !controller->err && !workers->err);
    }
    ~Bus(){redisFree(controller);redisFree(workers);}
    long transfer(vector<Wire>& batch,bool feedback=false){
        auto src=feedback?workers:controller,dst=feedback?controller:workers;
        long bytes=0;
        for(size_t i=0;i<batch.size();i++){
            auto& w=batch[i];
            int rc=redisAppendCommand(src,"RPUSH team%u %b",unsigned(i),w.data.data(),w.data.size());
            assert(rc==REDIS_OK);
            bytes+=w.data.size();
            rc=redisAppendCommand(dst,"LPOP team%u",unsigned(i));
            assert(rc==REDIS_OK);
        }
        for(auto& w:batch){
            void* p=nullptr;
            int rc=redisGetReply(src,&p);
            assert(rc==REDIS_OK && static_cast<redisReply*>(p)->integer==1);
            freeReplyObject(p);
        }
        for(auto& w:batch){
            void* p=nullptr;
            int rc=redisGetReply(dst,&p);
            assert(rc==REDIS_OK);
            auto reply=static_cast<redisReply*>(p);
            assert(reply->type==REDIS_REPLY_STRING && reply->len==w.data.size());
            w.data.assign(reply->str,reply->len);
            w.p=0;
            freeReplyObject(p);
        }
        return bytes;
    }
};

struct Round {
    int copy=0, batch=0, start=0, count=0;
    Action act;
    double decision=0,control=0,execution=0,feedback=0;
    long down=0,up=0;
    vector<Record> nodes;
    explicit Round(int n):nodes(n+1){}
};
struct Pool {
    Shape c;
    Placement physical;
    Net net;
    vector<unique_ptr<NodeAgent>> agents;
    vector<thread> threads;
    Mode mode;
    int tile,copies;
    mutex mu;
    condition_variable cv;
    int gen=0,active=0,finished=0;
    bool stopping=false;
    Round* current=nullptr;
    vector<Wire> plan,commands;
    Pool(Shape c,int unit,int tile,int copies,int in,int out,Mode mode):
        c(c),physical(c.n,0,c.f),net(c.n+1),agents(c.n+1),mode(mode),tile(tile),copies(copies),
        plan(c.n),commands(c.n){
        for(int i=1;i<=c.n;i++){
            int p=physical.local[i];
            agents[p]=make_unique<NodeAgent>(c,physical,net,p,unit,in,out,mode>=Ready);
            threads.emplace_back([this,i,p]{
                int seen=0;
                unique_lock<mutex> lk(mu);
                active++;
                cv.notify_all();
                for(;;){
                    cv.wait(lk,[&]{return stopping || gen!=seen;});
                    if(stopping)return;
                    seen=gen;
                    auto& round=*current;
                    lk.unlock();
                    execute(*agents[p],i-1,round);
                    lk.lock();
                    if(++finished==this->c.n) cv.notify_all();
                }
            });
        }
        unique_lock<mutex> lk(mu);
        cv.wait(lk,[&]{return active==c.n;});
    }
    ~Pool(){
        {lock_guard<mutex> lk(mu); stopping=true;}
        cv.notify_all();
        for(auto& t:threads)t.join();
    }
    void execute(NodeAgent& node,int i,Round& r){
        auto& rec=r.nodes[node.p];
        double start=ms();
        bool prime=!r.batch;
        if(prime && !r.copy){
            Wire& w=plan[i];
            if(mode<=Expanded){
                Program all;
                all.unpack(w);
                node.explicit_plan=partition(c,all,tile);
            }else node.compiler=make_unique<LocalCompiler>(c,w.get<Pattern>(),node.p);
            assert(w.p==w.data.size());
        }
        Action a;
        if(!prime && mode>=Ready){
            a=commands[i].get<Action>();
            assert(commands[i].p==commands[i].data.size());
        }
        Program generated;
        if(node.compiler){
            if(prime)generated=node.compiler->pairs();
            else generated=node.compiler->batch(r.start,r.count,a,rec.changed);
        }
        auto& program=node.compiler ? generated:node.explicit_plan.at(r.batch);
        rec.expand=ms()-start;
        if(prime)node.read(r.copy,copies,rec);
        node.run(program,prime,r.copy,r.start,r.count,a,rec);
        rec.elapsed=ms()-start;
    }
    void run(Round& r){
        unique_lock<mutex> lk(mu);
        current=&r;finished=0;gen++;
        cv.notify_all();
        cv.wait(lk,[&]{return finished==c.n;});
    }
};

struct Timing {
    double graph=0,placement=0,translate=0,dispatch=0,sync=0,elapsed=0;
    long bytes=0;
};
Pattern build(Pool& pool,Bus& bus,Timing& t){
    double start=ms();
    // Jerasure initializes its shared GF(256) tables lazily. Do that once
    // before concurrent local compilers can enter matrix inversion.
    if(galois_single_multiply(2,3,8)!=6) throw runtime_error("GF table init");
    Shape c=pool.c;
    vector<Program> nodes(c.n+1);
    Emit emit{nodes.data(),-1};
    Pattern pat;
    unique_ptr<Full> full;
    unique_ptr<Representative> mini;
    if(pool.mode==FullGraph) full=make_unique<Full>(c),full->build(true);
    else mini=make_unique<Representative>(c,true);
    double built=ms();
    if(full) full->assign();
    else pat=mini->color();
    double placed=ms();
    if(full)full->emit(emit);
    else if(pool.mode==Expanded)Expansion(c,pat).expand(emit);
    for(int i=1;i<=c.n;i++){
        auto& p=nodes[pool.physical.local[i]];
        auto& w=pool.plan[i-1];
        if(pool.mode<=Expanded){p.finish();p.pack(w);}
        else w.put(pat);
    }
    double packed=ms();
    t.bytes=bus.transfer(pool.plan);
    t.graph=built-start;t.placement=placed-built;t.translate=packed-placed;t.dispatch=ms()-packed;
    return pat;
}
void report(Pool& pool,const Timing& t,vector<Round>& rounds){
    auto& c=pool.c;
    Json j={{"elapsed_ms",t.elapsed},{"graph_ms",t.graph},{"placement_ms",t.placement},
            {"translate_ms",t.translate},{"dispatch_ms",t.dispatch},{"sync_ms",t.sync},
            {"command_bytes",t.bytes},{"gbps",arcs::hyper::data_gbps},{"peak_kib",rss_kib()}};
    vector<long> tx(c.n+1),rx(c.n+1);
    for(auto& r:rounds){
        Json b={{"copy",r.copy},{"batch",r.batch},{"first",r.start},{"count",r.count},
                {"decision_ms",r.decision},{"control_ms",r.control},{"execution_ms",r.execution},
                {"feedback_ms",r.feedback},{"down",r.down},{"up",r.up},
                {"changed",r.nodes[c.n].changed},{"group",r.act.group},
                {"slot",r.act.slot},{"priority",r.act.priority}};
        for(int p=0;p<=c.n;p++) if(p!=c.f){
            auto& s=r.nodes[p];auto& o=s.obs;
            tx[p]+=o.tx;rx[p]+=o.rx;
            b["nodes"].push_back({{"p",p},{"read",s.reads},{"written",s.writes},{"tx",o.tx},{"rx",o.rx},
                {"read_ms",s.read},{"write_ms",s.write},{"elapsed_ms",s.elapsed},{"expand_ms",s.expand},
                {"setup_ms",s.setup},{"exchange_ms",s.exchange},{"compute_ms",o.busy},
                {"rx_ms",o.wait},{"critical",o.critical},{"critical_ms",o.critical_ms},
                {"reductions",o.reductions},{"peak_queue",o.peak_queue},{"early",o.early},{"signature",s.signature}});
        }
        j["rounds"].push_back(move(b));
    }
    for(int p=0;p<=c.n;p++) if(p!=c.f){
        auto& worker=*pool.agents[p];
        int i=worker.physical(p);
        auto& port=pool.net.ports[i];
        assert(tx[p]==port.tx.bytes && rx[p]==port.rx.bytes);
        j["nodes"].push_back({{"p",p},{"physical",i},{"tx",tx[p]},{"rx",rx[p]},
             {"tx_sleep_ns",port.tx.sleep_ns},{"rx_sleep_ns",port.rx.sleep_ns},
             {"read",worker.reads},{"written",worker.writes}});
    }
    ofstream("trace.json")<<j.dump()<<endl;
}
void repair(Shape c,Mode mode,int unit,int copies,int tile,int port,int fd,int out){
    Bus bus(port);
    Pool pool(c,unit,tile,copies,fd,out,mode);
    Timing t;
    CoordinatorAgent global;
    Geometry g(c);
    vector<Round> rounds;
    vector<Observation> obs;
    int batches=(c.w/4+tile-1)/tile;
    rounds.reserve((batches+1)*copies);
    double start=ms();
    auto pat=build(pool,bus,t);
    unique_ptr<Expansion> layout;
    if(mode==Guarded)layout=make_unique<Expansion>(c,pat);
    for(int copy=0;copy<copies;copy++){
        for(int b=0;b<=batches;b++){
            auto& r=rounds.emplace_back(c.n);
            r.copy=copy;r.batch=b;
            if(b){
                r.start=(b-1)*tile;r.count=min(tile,c.w/4-r.start);
                if(mode>=Ready){
                    double d=ms();
                    r.act=global.decide(g,obs,mode);
                    if(layout && !obs.empty())
                        r.act=LoadGuard(*layout,global,r.start,r.count).select(r.act);
                    r.decision=ms()-d;
                    d=ms();
                    for(auto& w:pool.commands){w=Wire{};w.put(r.act);}
                    r.down=bus.transfer(pool.commands);
                    r.control=ms()-d;
                }
            }
            double d=ms();
            pool.run(r);
            r.execution=ms()-d;
            if(b && mode>=Ready){
                d=ms();
                vector<Wire> reports(c.n);
                for(int i=1;i<=c.n;i++) reports[i-1].put(r.nodes[pool.physical.local[i]].obs);
                r.up=bus.transfer(reports,true);
                obs.resize(c.n+1);
                for(int i=1;i<=c.n;i++)
                    obs[pool.physical.local[i]]=reports[i-1].get<Observation>();
                r.feedback=ms()-d;
            }
        }
    }
    double beforeSync=ms();
    checked(fdatasync(out));
    double confirmed=ms();
    t.sync=confirmed-beforeSync;
    t.elapsed=confirmed-start;
    report(pool,t,rounds);
}
} // namespace arcs::team
int main(int argc,char** argv){
    using namespace arcs::team;
    assert(argc==11);
    int k=stoi(argv[1]),lost=stoi(argv[2]),unit=stoi(argv[3]),copies=stoi(argv[4]);
    int tile=stoi(argv[5]),port=stoi(argv[6]),fd=stoi(argv[7]),out=stoi(argv[8]);
    arcs::hyper::data_gbps=stoi(argv[9]);
    assert(k>=8 && k<=32 && k%4==0 && copies>0 && tile>0 && unit>=32 && unit<=65536);
    assert(arcs::hyper::data_gbps==10 || !arcs::hyper::data_gbps);
    // Shape supplies logical geometry only. No oversized byte count enters a
    // legacy int: the actual vector width and block length are stored separately.
    Shape s(k+4,k,32*power(4,(k+4)/4),lost);
    repair(s,mode(argv[10]),unit,copies,tile,port,fd,out);
}
