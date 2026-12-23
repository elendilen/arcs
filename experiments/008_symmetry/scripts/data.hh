#pragma once
#include "template.hh"
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <nlohmann/json.hpp>
#include <isa-l/erasure_code.h>
using Json = nlohmann::json;
struct Counts {
    long read=0, sent=0, received=0, written=0, cross=0, buffer=0, instructions=0;
    int ranges=0;
    double expand=0;
};
struct Net {
    int nodes;
    vector<vector<int>> fd;
    vector<Counts> counts;
    Net(int n):nodes(n),fd(n,vector<int>(n,-1)),counts(n) {
        int listener=checked(socket(AF_INET,SOCK_STREAM,0));
        sockaddr_in addr{};
        addr.sin_family=AF_INET;
        addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
        socklen_t len=sizeof(addr);
        checked(bind(listener,(sockaddr*)&addr,len));
        checked(getsockname(listener,(sockaddr*)&addr,&len));
        checked(listen(listener,16));
        for(int i=0;i<n;i++) for(int j=0;j<i;j++) {
            int a=fd[i][j]=checked(socket(AF_INET,SOCK_STREAM,0));
            checked(connect(a,(sockaddr*)&addr,len));
            int b=fd[j][i]=checked(accept(listener,nullptr,nullptr));
            int yes=1;
            for(int f:{a,b}) checked(setsockopt(f,IPPROTO_TCP,TCP_NODELAY,&yes,sizeof(yes)));
        }
        close(listener);
    }
    ~Net() { for(auto& row:fd) for(int f:row) if(f>=0) close(f); }
    void send_to(int src,int dst,const U8* data,size_t size) {
        int f=fd.at(src).at(dst);
        counts[src].sent+=size;
        while(size) {
            int done=checked(send(f,data,min(size,size_t(frame)),MSG_NOSIGNAL));
            if(!done) throw runtime_error("short send");
            size-=done; data+=done;
        }
    }
    void receive(int dst,int src,U8* data,size_t size) {
        int f=fd.at(dst).at(src);
        counts[dst].received+=size;
        while(size) {
            int done=checked(recv(f,data,min(size,size_t(frame)),0));
            if(!done) throw runtime_error("short read");
            size-=done; data+=done;
        }
    }
};
struct Job {
    Shape c;
    Placement placement;
    int stripe,fd,out;
    Net& net;
    int phys(int p)const{return p==c.n?c.n+stripe%2:placement.phys[p];}
    Counts& count(int p)const{return net.counts[phys(p)];}
    void send(int p,int dst,const U8* buf,size_t size)const{
        net.send_to(phys(p),phys(dst),buf,size);
    }
    void receive(int p,int src,U8* buf,size_t size)const{
        net.receive(phys(p),phys(src),buf,size);
    }
    void read(int p,U8* buf,bool wise)const{
        long base=offset(c,stripe,p,wise);
        int stride=wise?c.ws(c.f):c.step(c.fy());
        int len=stride*(c.B/(wise?c.a():c.w));
        int start=(wise?c.f%c.q:c.fx())*len;
        if(wise && c.sib(p)){len=c.B;start=0;}
        for(int i=start;i<c.B;i+=c.q*len){
            read_at(fd,buf,len,base+i);
            buf+=len;count(p).read+=len;count(p).ranges++;
        }
        assert(count(p).read==(wise && c.sib(p)?c.B:c.B/c.q));
    }
    void persist(const U8* buf)const{
        write_at(out,buf,c.B,long(stripe)*c.B);
        checked(fdatasync(out));count(c.n).written+=c.B;
    }
};
struct Buffer {
    unique_ptr<U8[]> ptr;
    long capacity=0;
    U8* resize(long size){
        if(capacity<size){ptr.reset(new U8[size]);capacity=size;}
        return ptr.get();
    }
    U8* data(){return ptr.get();}
};

// Logical workers keep private data and socket queues. Only buffer capacity
// survives a batch. Rebuild coefficients, programs and dependencies each time.
struct ClayWorker {
    Buffer data,sendbuf,recvbuf;
    vector<int> slot;
    using Lists=array<array<vector<int>,maxN+1>,4>;
    Lists tx,rx;
    void run(const Job& j,int p,Program& a){
        const auto& c=j.c;
        const int n=c.n,unit=c.B/c.w;
        for(auto list:{&tx,&rx}) for(auto& phase:*list) for(auto& ids:phase) ids.clear();
        slot.assign(2*c.N*c.w,-1);
        // Slot zero is the all-zero shortened input. Reserve ordered raw
        // symbols at the source, or ordered reconstructed symbols at the sink.
        int next=1;
        if(p!=n)for(int i=0;i<c.w/c.q;i++) slot[p*c.w+c.plane(i)]=next++;
        else for(int i=0;i<c.w;i++) slot[c.f*c.w+i]=next++;
        auto allocate=[&](int id){
            if(slot[id]<0)slot[id]=next++;
            else assert(p==n && id/c.w==c.f);
            return slot[id];
        };
        int outputs=0;
        for(auto op:a.ops){allocate(op.id);outputs+=p==n && op.id/c.w==c.f;}
        for(uint64_t link:a.links) if((link>>43)&1){
            int id=uint32_t(link);
            allocate(id);outputs+=p==n && id/c.w==c.f;
        }
        assert(p!=n || outputs==c.w);
        for(uint64_t link:a.links){
            int dep=link>>44,other=(link>>32)&2047,id=uint32_t(link);
            assert(dep<=3 && other<=n && slot[id]>=0);
            (((link>>43)&1)?rx:tx)[dep][other].push_back(slot[id]);
        }
        // All locally produced PRT symbols remain live through the phase.
        // Count only the outputs paired with inputs across two distinct tiles.
        if(c.w/c.q>64)for(auto op:a.ops) if(op.level==1){
            int z0=a.arg[op.off]%c.w,z1=a.arg[op.off+1]%c.w;
            if(c.rank(z0)/64!=c.rank(z1)/64)j.count(p).cross+=unit;
        }
        for(int& v:a.arg){
            assert(slot[v]>=0 || (v/c.w)%c.N>=c.n);
            v=max(slot[v],0);
        }
        auto* buf=data.resize(long(unit)*next);
        memset(buf,0,unit);
        if(p!=n) j.read(p,buf+unit,false);
        unordered_map<string_view,Bytes> tables;
        for(int dep=0;dep<=3;dep++){
            if(dep)for(auto op:a.ops) if(op.level==dep){
                string_view key((char*)&a.coef[op.off],op.fan);
                auto& tab=tables[key];
                if(tab.empty()){
                    tab.resize(op.fan*32);
                    ec_init_tables(op.fan,1,&a.coef[op.off],tab.data());
                }
                U8* src[maxN];
                for(int i=0;i<op.fan;i++)src[i]=buf+long(unit)*a.arg[op.off+i];
                U8* dest=buf+long(unit)*slot[op.id];
                ec_encode_data(unit,op.fan,1,tab.data(),src,&dest);
            }
            // Independent send and receive prevent cycles in the PRT exchange.
            bool hasSend=false,hasRecv=false;
            for(int r=0;r<=n;r++){
                hasSend|=!tx[dep][r].empty();hasRecv|=!rx[dep][r].empty();
            }
            auto send=[&]{
                for(int r=0;r<=n;r++) if(!tx[dep][r].empty()){
                    auto& ids=tx[dep][r];
                    auto* packed=sendbuf.resize(long(unit)*ids.size());
                    for(size_t i=0;i<ids.size();i++) memcpy(packed+i*unit,buf+long(unit)*ids[i],unit);
                    j.send(p,r,packed,ids.size()*unit);
                }
            };
            thread sender;
            if(hasSend && hasRecv)sender=thread(send);
            else if(hasSend) send();
            if(hasRecv)for(int r=0;r<=n;r++) if(!rx[dep][r].empty()){
                auto& ids=rx[dep][r];
                auto* packed=recvbuf.resize(long(unit)*ids.size());
                j.receive(p,r,packed,ids.size()*unit);
                for(size_t i=0;i<ids.size();i++)memcpy(buf+long(unit)*ids[i],packed+i*unit,unit);
            }
            if(sender.joinable())sender.join();
        }
        if(p==n)j.persist(buf+unit);
        j.count(p).buffer=long(unit)*next;
        j.count(p).instructions=a.ops.size();
    }
};
