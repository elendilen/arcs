#pragma once
#include "scheduler/hyper/team.hh"
#include <poll.h>

namespace arcs::team {
struct Record {
    Observation obs;
    double expand=0, read=0, setup=0, write=0, elapsed=0;
    double exchange[4]{};
    int changed=0;
    long reads=0,writes=0;
    uint64_t signature=14695981039346656037ULL;
    void hash(uint64_t v){signature=(signature^v)*1099511628211ULL;}
};

// Per-node private data. Only local raw positions and level-one outputs must
// survive across repair batches. Byte offsets in the outer block are 64-bit.
struct NodeAgent {
    Shape c;
    Placement placement;
    Net& net;
    int p,unit,fd,out;
    bool ready;
    unordered_map<string,Bytes> tables;
    unique_ptr<U8[]> raw,uncoupled;
    unordered_map<int,U8*> retained;
    vector<Program> explicit_plan;
    unique_ptr<LocalCompiler> compiler;
    long reads=0,writes=0;
    NodeAgent(Shape c,Placement placement,Net& net,int p,int unit,int fd,int out,bool ready):
        c(c),placement(placement),net(net),p(p),unit(unit),fd(fd),out(out),ready(ready){}
    int physical(int x)const{return x==c.n?x:placement.phys[x];}
    void read(int copy,int copies,Record& r){
        if(p==c.n) return;
        double t=ms();
        long size=long(unit)*c.w/4;
        if(!raw) raw.reset(new U8[size]);
        read_at(fd,raw.get(),size,(long(p)*copies+copy)*size);
        r.reads=size;reads+=size;
        r.read=ms()-t;
    }
    U8* existing(int id)const{
        if(id/c.w==p && p<c.n){
            int z=id%c.w;
            assert(c.digit(z,c.fy())==c.fx());
            return raw.get()+long(c.rank(z))*unit;
        }
        return retained.at(id);
    }
    void calculate(const Program& a,const Inst& op,U8** inputs,U8* dest){
        string key((char*)&a.coef[op.off],op.fan);
        auto& tab=tables[key];
        if(tab.empty()){
            tab.resize(op.fan*32);
            ec_init_tables(op.fan,1,(U8*)key.data(),tab.data());
        }
        ec_encode_data(unit,op.fan,1,tab.data(),inputs,&dest);
    }

    struct Stream {
        vector<U8*> send;
        int rx=0, base=-1, taken=0;
    };
    using Streams=array<Stream,maxN+1>;
    // Unique IDs within this batch map to receive or computed slots. A slot's
    // waiters contain exactly the operations that require its arrival.
    struct Slot {U8* ptr;int level;int rx;};
    void run(const Program& a,bool prime,int copy,int beginRank,int count,
             const Action& action,Record& rec){
        auto& signal=rec.obs;
        double t=ms();
        long expectedRx=0;
        for(auto l:a.links){
            assert(source_or_dest(l)!=c.f);
            expectedRx+=arriving(l);
            rec.hash(l);
        }
        long bytes=long(a.ops.size()+expectedRx)*unit;
        unique_ptr<U8[]> buffer(new U8[bytes]);
        unordered_map<int,Slot> loc;
        loc.reserve(a.ops.size()+expectedRx);
        for(int i=0;i<int(a.ops.size());i++){
            auto op=a.ops[i];
            bool added=loc.emplace(op.id,Slot{buffer.get()+long(i)*unit,op.level,-1}).second;
            assert(added);
            if(op.level==2) signal.reductions++;
            rec.hash(op.id);
        }
        auto lookup=[&](int id){
            auto it=loc.find(id);
            if(it!=loc.end())return it->second;
            return Slot{existing(id),-1,-1};
        };
        array<Streams,4> streams;
        int received=0;
        auto rxBase=buffer.get()+long(a.ops.size())*unit;
        for(auto link:a.links){
            int l=stage(link),other=source_or_dest(link),id=symbol(link);
            auto& stream=streams.at(l).at(other);
            if(arriving(link)){
                if(!stream.rx) stream.base=received;
                assert(stream.base+stream.rx==received);
                bool added=loc.emplace(id,Slot{rxBase+long(received)*unit,l,received}).second;
                assert(added);
                stream.rx++;
                received++;
                signal.rx+=unit;
            } else {
                auto slot=lookup(id);
                assert(slot.rx<0 && slot.level<=l);
                stream.send.push_back(slot.ptr);
                signal.tx+=unit;
            }
        }
        vector<U8*> inputs(a.arg.size());
        vector<vector<int>> notify(received);
        vector<int> pending(a.ops.size());
        array<vector<int>,4> runnable;
        for(int i=0;i<int(a.ops.size());i++){
            auto op=a.ops[i];
            assert((op.level==1)==prime);
            for(int j=op.off;j<op.off+op.fan;j++){
                auto slot=lookup(a.arg[j]);
                assert(slot.level<op.level);
                inputs[j]=slot.ptr;
                if(slot.rx>=0 && slot.level==op.level-1){
                    notify[slot.rx].push_back(i);
                    pending[i]++;
                }
            }
            if(!pending[i])runnable[op.level-1].push_back(i);
        }
        rec.setup=ms()-t;
        int done=0;
        const int chunk=max(1,256*1024/unit);
        // Each direction has one writer to the shared pacing clock. Multiple
        // peers never receive separate 10 Gb/s budgets.
        for(int l=prime?0:1;l<=(prime?0:3);l++){
            auto& q=streams[l];
            auto& jobs=runnable[l];
            vector<int> tx,rx;
            int remaining=0;
            for(int other=0;other<=c.n;other++){
                if(!q[other].send.empty())tx.push_back(other);
                if(q[other].rx){rx.push_back(other);remaining+=q[other].rx;}
            }
            if(ready){
                auto pos=find(tx.begin(),tx.end(),action.priority[p]);
                if(pos!=tx.end()) rotate(tx.begin(),pos,pos+1);
            }
            auto send=[&]{
                unique_ptr<U8[]> pack(new U8[long(chunk)*unit]);
                for(int peer:tx){
                    auto& list=q[peer].send;
                    for(int i=0;i<int(list.size());i+=chunk){
                        int n=min(chunk,int(list.size())-i);
                        for(int j=0;j<n;j++)memcpy(pack.get()+j*unit,list[i+j],unit);
                        net.send_to(physical(p),physical(peer),pack.get(),long(unit)*n);
                    }
                }
            };
            auto drain=[&]{
                if(jobs.empty())return;
                double a0=ms();
                if(remaining)signal.early+=jobs.size();
                for(int i:jobs){
                    auto op=a.ops[i];
                    calculate(a,op,inputs.data()+op.off,buffer.get()+long(i)*unit);
                    done++;
                }
                jobs.clear();
                signal.busy+=ms()-a0;
            };
            double start=ms(),prior=signal.busy;
            thread sender;
            if(!tx.empty() && (!rx.empty() || (ready && !jobs.empty()))) sender=thread(send);
            else if(!tx.empty())send();
            if(ready) drain();
            double peerTime[maxN+1]{};
            while(remaining){
                double wait=ms();
                int selected=0;
                if(ready && rx.size()>1){
                    pollfd fds[maxN+1];
                    for(size_t i=0;i<rx.size();i++)
                        fds[i]={net.fd[physical(p)][physical(rx[i])],POLLIN,0};
                    int rc;
                    do {rc=poll(fds,rx.size(),-1);} while(rc<0 && errno==EINTR);
                    checked(rc);
                    while(!fds[selected].revents)selected++;
                }
                int peer=rx[selected];
                auto& st=q[peer];
                int n=min(chunk,st.rx-st.taken),base=st.base+st.taken;
                net.receive(physical(p),physical(peer),rxBase+long(base)*unit,long(n)*unit);
                double spent=ms()-wait;
                peerTime[peer]+=spent;
                signal.wait+=spent;
                if(peerTime[peer]>signal.critical_ms){
                    signal.critical_ms=peerTime[peer];
                    signal.critical=peer;
                }
                for(int j=base;j<base+n;j++) for(int i:notify[j])
                    if(--pending[i]==0) jobs.push_back(i);
                st.taken+=n;
                remaining-=n;
                if(st.taken==st.rx)rx.erase(rx.begin()+selected);
                signal.peak_queue=max(signal.peak_queue,int(jobs.size()));
                if(ready)drain();
            }
            if(sender.joinable())sender.join();
            rec.exchange[l]=ms()-start-(signal.busy-prior);
            drain();
        }
        assert(done==int(a.ops.size()));
        if(prime){
            retained.clear();
            for(auto op:a.ops)retained.emplace(op.id,loc.at(op.id).ptr);
            uncoupled=move(buffer);
        } else if(p==c.n){
            // Contiguous target ranges can span the lost digit only between
            // runs. Write each packet in its true Clay plane position.
            double start=ms();
            int step=c.step(c.fy());
            unique_ptr<U8[]> line(new U8[long(min(count,step))*unit]);
            for(int x=0;x<4;x++){
                for(int r=beginRank;r<beginRank+count;){
                    int n=min(step-r%step,beginRank+count-r);
                    int z=c.replace(c.plane(r),c.fy(),x);
                    for(int j=0;j<n;j++)memcpy(line.get()+long(j)*unit,loc.at(c.f*c.w+z+j).ptr,unit);
                    write_at(out,line.get(),long(n)*unit,(long(copy)*c.w+z)*unit);
                    rec.writes+=long(n)*unit;
                    r+=n;
                }
            }
            writes+=rec.writes;
            rec.write=ms()-start;
        }
    }
};
} // namespace arcs::team
