#pragma once
#include <condition_variable>
#include "coefficients.hh"
#include "tcp.hh"

// Weighted RepairBoost for two simultaneous CR repairs. Expand a sibling
// transmission to four 2-MiB units. Each slot is a maximum bipartite matching
// (unit-capacity max flow), with heavy senders tried first for ties.
struct Boost {
    vector<array<int,2>> slots;
    mutex lock;
    condition_variable ready;
    int current=0,finished=0;

    Boost(int n,int lost) {
        vector<array<int,2>> weight(n);
        int remaining=0;
        for(int i=0;i<n;i++) if(i!=lost) {
            int w=i%12==lost%12 ? 4 : 1;
            weight[i]={w,w};
            remaining+=2*w;
        }
        vector<int> order(n);
        iota(order.begin(),order.end(),0);
        while(remaining) {
            stable_sort(order.begin(),order.end(),[&](int i,int j){
                return weight[i][0]+weight[i][1]>weight[j][0]+weight[j][1];
            });
            vector<int> peer(n,-1);
            vector<bool> used(n);
            auto extend=[&](auto& self,int dest)->bool {
                for(int i:order) if(weight[i][dest] && !used[i]) {
                    used[i]=true;
                    if(peer[i]<0 || self(self,peer[i])) {
                        peer[i]=dest;
                        return true;
                    }
                }
                return false;
            };
            for(int dst=0;dst<2;dst++) {
                fill(used.begin(),used.end(),false);
                extend(extend,dst);
            }
            array<int,2> slot{-1,-1};
            for(int i:order) if(peer[i]>=0) {
                int dst=peer[i];
                assert(slot[dst]==-1 && weight[i][dst]);
                slot[dst]=i;
                --weight[i][dst];
                --remaining;
            }
            assert(slot[0]!=slot[1]);
            slots.push_back(slot);
        }
    }
    void wait_for(int t) {
        unique_lock<mutex> g(lock);
        ready.wait(g,[&]{return current>=t;});
        assert(current==t);
    }
    // Both target workers must confirm receipt before the next slot opens.
    void complete(int t) {
        unique_lock<mutex> g(lock);
        assert(current==t);
        if(++finished==2) {
            finished=0;
            ++current;
            ready.notify_all();
        }
    }
};

struct Term {
    int node, offset;
    array<int,4> coef;
};
struct WisePlan {
    static constexpr int sub=B/64, slice=32768;
    int n,lost,target;
    string mode;
    vector<int> destination,relay,rows;
    vector<vector<vector<Term>>> terms;
    Table traffic;
    Boost* boost;
    mutable promise<void> first_delivered;
    mutable vector<double> first_sent,last_sent;
    mutable double first_received=0;

    bool sibling(int i) const { return i%12==lost%12; }
    static int stride(int i) { return 1<<(2*((i%12)/4)); }
    static int digit(int i,int j) { return j/stride(i)%4; }
    static int replace_digit(int i,int j,int d) { return j+(d-digit(i,j))*stride(i); }
    static int mul(int x,int y) { return galois_single_multiply(x,y,16); }

    WisePlan(const Job& job,string method,Boost* scheduler):
        n(job.n), lost(job.lost),target(job.target()),mode(method),
        destination(n+2,-1),terms(n+2,vector<vector<Term>>(16)),
        traffic(n+2,vector<int>(2)),boost(scheduler) {
        first_sent.resize(n);
        last_sent.resize(n);
        bool direct=mode=="rb";
        assert(direct || mode=="ppr" || mode=="rp");
        if(!direct) for(int i=0;i<n;i++) if(i!=lost && sibling(i)) relay.push_back(i);
        int ordinary=0;
        auto edge=[&](int i,int j,int len){
            destination[i]=j;
            traffic[i][OUT]+=len;
            traffic[j][IN]+=len;
        };
        // With at most two relays the two whole-partial reduction rounds
        // deliver one sibling at a time to the root. RP instead forms a chain.
        for(int r=0;r<int(relay.size());r++)
            edge(relay[r],mode=="rp" && r+1<int(relay.size()) ? relay[r+1]:target,B);
        for(int i=0;i<n;i++) if(i!=lost && (direct || !sibling(i))) {
            int group=ordinary++%(relay.size()+1);
            edge(i,group<int(relay.size()) ? relay[group]:target,sibling(i)?B:part);
        }
        if(!direct) assert(ordinary==11*int(relay.size()+1));
        // Premultiply each helper column by the 4x4 inverse for the missing
        // chunk. Each reducer can thus operate independently on its own inputs.
        const int* lambda=n==24?lambda24:lambda36;
        auto powers=[&](int i,int d) {
            int x=lambda[4*i+d],xx=mul(x,x);
            return array<int,4>{1,x,xx,mul(x,xx)};
        };
        int matrix[16],inv[16];
        for(int d=0;d<4;d++) {
            auto v=powers(lost,d);
            for(int h=0;h<4;h++) matrix[4*h+d]=v[h];
        }
        if(jerasure_invert_matrix(matrix,inv,4,16)!=0) throw logic_error("singular");
        int packed[64]={};
        for(int j=0;j<64;j++) if(digit(lost,j)==lost%4) {
            packed[j]=rows.size(); rows.push_back(j);
        }
        assert(rows.size()==16);
        for(int i=0;i<n;i++) if(i!=lost) {
            int reduce=!direct && sibling(i) ? i : destination[i];
            for(int r=0;r<16;r++) {
                int j=rows[r];
                for(int d=0;d<4;d++) {
                    if(digit(i,j)!=i%4 && d!=digit(i,j)) continue;
                    int input=replace_digit(i,j,d);
                    assert(sibling(i) || digit(lost,input)==lost%4);
                    Term term{i,(sibling(i)?input:packed[input])*sub,{}};
                    auto v=powers(i,d);
                    for(int u=0;u<4;u++) for(int h=0;h<4;h++) term.coef[u]^=mul(inv[4*u+h],v[h]);
                    terms[reduce][r].push_back(term);
                }
            }
        }
    }

    using Buffers=vector<vector<U8>>;
    // The RP wire slice holds four 8-KiB parts of one row's four recovered
    // symbols. Whole-chunk PPR uses the same order, with 128-KiB parts.
    void partial(const Buffers& inputs,int p,int r,int off,int len,U8* dest) const {
        for(auto& t:terms[p][r]) {
            auto src=inputs[t.node].data()+t.offset+off;
            for(int d=0;d<4;d++) if(t.coef[d])
                galois_w16_region_multiply((char*)src,t.coef[d],len,(char*)dest+d*len,1);
        }
    }
    void unpack(vector<U8>& out,const U8* data,int r,int off,int len) const {
        for(int d=0;d<4;d++) {
            int z=replace_digit(lost,rows[r],d);
            memcpy(out.data()+z*sub+off,data+d*len,len);
        }
    }
    void run(const Job& job,int p) const {
        auto& net=job.net;
        int t=job.stripe%2;
        bool direct=mode=="rb", root=p==target;
        Buffers inputs(n);
        if(!root) {
            inputs[p].resize(sibling(p)?B:part);
            job.read_local(p,inputs[p].data(),64,stride(lost),sibling(p));
            if(direct) {
                int off=0;
                for(int s=0;s<int(boost->slots.size());s++) if(boost->slots[s][t]==p) {
                    boost->wait_for(s);
                    net.send_to(p,target,inputs[p].data()+off,part);
                    off+=part;
                }
                assert(off==int(inputs[p].size()));
                return;
            }
            if(!sibling(p)) {
                net.send_to(p,destination[p],inputs[p].data(),part);
                return;
            }
        }
        if(direct) {
            vector<int> pos(n,0);
            for(int s=0;s<int(boost->slots.size());s++) {
                boost->wait_for(s);
                int src=boost->slots[s][t];
                if(src>=0) {
                    if(inputs[src].empty()) inputs[src].resize(sibling(src)?B:part);
                    net.receive(p,src,inputs[src].data()+pos[src],part);
                    pos[src]+=part;
                }
                boost->complete(s);
            }
        } else {
            for(int i=0;i<n;i++) if(!sibling(i) && destination[i]==p) {
                inputs[i].resize(part);
                net.receive(p,i,inputs[i].data(),part);
            }
        }
        vector<U8> out(root?B:0);
        bool pipeline=mode=="rp";
        int frame=pipeline?slice:B, len=pipeline?slice/4:sub;
        vector<U8> combined(frame),incoming(frame);
        for(int seq=0;seq<B/frame;seq++) {
            fill(combined.begin(),combined.end(),0);
            int row=seq/(sub/len),off=seq%(sub/len)*len;
            int num=frame/(4*len);
            for(int j=0;j<num;j++) partial(inputs,p,row+j,off,len,combined.data()+4*len*j);
            for(int src:relay) if(destination[src]==p) {
                net.receive(p,src,incoming.data(),frame);
                if(root && seq==0 && (pipeline || src==relay.front())) {
                    first_received=now_ms();
                    if(!pipeline && relay.size()==2) first_delivered.set_value();
                }
                for(int i=0;i<frame;i++) combined[i]^=incoming[i];
            }
            if(root) {
                for(int j=0;j<num;j++) unpack(out,combined.data()+4*len*j,row+j,off,len);
            } else {
                if(!pipeline && relay.size()==2 && p==relay.back())
                    first_delivered.get_future().wait();
                if(seq==0) first_sent[p]=now_ms();
                net.send_to(p,destination[p],combined.data(),frame);
                if(seq==B/frame-1) last_sent[p]=now_ms();
            }
        }
        if(root) job.persist(out.data());
    }
};
