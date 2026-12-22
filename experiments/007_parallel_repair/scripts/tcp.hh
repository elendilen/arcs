#pragma once
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <future>
#include <system_error>
#include <chrono>
#include <nlohmann/json.hpp>
using Json = nlohmann::json;
constexpr int B=8<<20, part=B/4;

static double now_ms() {
    return chrono::duration<double,milli>(chrono::steady_clock::now().time_since_epoch()).count();
}
static int checked(int rc) {
    if(rc<0) throw system_error(errno,generic_category());
    return rc;
}

struct Counts {
    long read=0, sent=0, received=0, written=0;
    int ranges=0;
};

// One TCP connection per unordered pair per active stripe, set up before
// the request. Workers share only plan metadata. All payloads cross TCP.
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
            int done=checked(send(f,data,size,MSG_NOSIGNAL));
            if(!done) throw runtime_error("short send");
            size-=done; data+=done;
        }
    }
    void receive(int dst,int src,U8* data,size_t size) {
        int f=fd.at(dst).at(src);
        counts[dst].received+=size;
        while(size) {
            int done=checked(recv(f,data,size,0));
            if(!done) throw runtime_error("short read");
            size-=done; data+=done;
        }
    }
};

struct Job {
    int n,lost,stripe;
    string source,output;
    Net& net;

    int target() const { return n+stripe%2; }
    // A regular selection consists of stride consecutive symbols out of
    // every four strides. Siblings are the only full-chunk WiseCode inputs.
    void read_local(int node,U8* data,int alpha,int stride,bool full=false) const {
        assert(node<n && node!=lost && stride>0 && B%alpha==0);
        int file=checked(open((source+"/"+to_string(stripe)+"-"+to_string(node)).c_str(),O_RDONLY));
        auto& c=net.counts[node];
        int span=full ? B : stride*(B/alpha);
        for(int pos=full ? 0 : (lost%4)*span;pos<B;pos+=4*span) {
            int done=0;
            while(done<span) {
                int got=checked(pread(file,data+done,span-done,pos+done));
                if(!got) throw runtime_error("short helper");
                done+=got;
            }
            data+=span;
            c.read+=span;
            ++c.ranges;
        }
        checked(close(file));
        assert(c.read==(full ? B : part));
    }

    void persist(const U8* data) const {
        int file=checked(open((output+"/"+to_string(stripe)+".bin").c_str(),O_WRONLY|O_CREAT|O_EXCL,0600));
        auto& size=net.counts[target()].written;
        while(size<B) {
            int done=checked(write(file,data+size,B-size));
            if(!done) throw runtime_error("short write");
            size+=done;
        }
        checked(fdatasync(file));
        checked(close(file));
    }

    // Joining worker threads acknowledges completed target I/O. Log volumes
    // per endpoint, not the sum of overlapping per-worker CPU times.
    Json audit(const Table& predicted,bool wise) const {
        Json endpoints=Json::array();
        long total=0,recv=0,read=0,peak=0;
        int ranges=0;
        for(int i=0;i<n+2;i++) {
            auto c=net.counts[i];
            long expected=(i>=n || i==lost) ? 0 : (wise && i%12==lost%12 ? B : part);
            assert(c.read==expected && c.written==(i==target()?B:0));
            assert(c.sent==predicted.at(i)[OUT] && c.received==predicted.at(i)[IN]);
            total+=c.sent; recv+=c.received; read+=c.read;
            ranges+=c.ranges;
            peak=max(peak,max(c.sent,c.received));
            endpoints.push_back({c.read,c.sent,c.received,c.written,c.ranges});
        }
        assert(total==recv && net.counts[target()].received>=B);
        return {{"stripe",stripe},{"target",target()},{"network_bytes",total},{"read_bytes",read},
                {"ranges",ranges},{"peak_bytes",peak},{"target_bytes",net.counts[target()].received},
                {"endpoints",endpoints}};
    }
};
