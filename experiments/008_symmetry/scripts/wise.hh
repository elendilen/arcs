#pragma once
#include "data.hh"
using Slots=vector<array<int,2>>;
// Match physical senders to two spares. A sibling consumes q units, an
// ordinary helper one. The two stripes need not lose the same column.
static Slots match(const Shape& c,const Placement* placements){
    int n=c.n;
    Slots slots;
    vector<array<int,2>> weight(n);
    int remaining=0;
    for(int p=1;p<n;p++) for(int t=0;t<2;t++){
        auto& a=placements[t];
        int sibling=a.local[p]%(3*c.q)==a.f%(3*c.q);
        remaining+=(weight[p][t]=sibling?c.q:1);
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
    return slots;
}
struct Barrier {
    mutex lock;
    condition_variable ready;
    int current=0,finished=0;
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

struct Wise {
    int coef[maxN][4][4]{},dest[maxN]{};
    Wise(const Shape& c){
        int mat[16],inv[16],q=c.q;
        for(int h=0;h<q;h++) for(int u=0;u<q;u++) mat[q*h+u]=colpower(c,c.f,u,h);
        assert(jerasure_invert_matrix(mat,inv,q,16)==0);
        for(int i=0;i<c.n;i++) if(i!=c.f)
            for(int d=0;d<q;d++) for(int u=0;u<q;u++) for(int h=0;h<q;h++)
                coef[i][d][u]^=gf16(inv[q*u+h],colpower(c,i,d,h));
    }
    void decide(const Shape& c,bool two){
        vector<int> relay;
        if(!two) for(int i=0;i<c.n;i++) if(c.sib(i)&&i!=c.f)relay.push_back(i);
        relay.push_back(c.n);
        for(size_t r=1;r<relay.size();r++) dest[relay[r-1]]=relay[r];
        int a=0;
        for(int i=0;i<c.n;i++) if(i!=c.f && (two || !c.sib(i)))dest[i]=relay[a++%relay.size()];
    }
    void send(const Shape& c,int p,Wire& w)const{
        for(int i=0;i<c.n;i++) w.put(dest[i]);
        for(int i=0;i<c.n;i++) if(i!=c.f && (dest[i]==p || (c.sib(i)&&p==i))){
            for(int d=0;d<c.q;d++)for(int u=0;u<c.q;u++)w.put(uint16_t(coef[i][d][u]));
        }
    }
};
struct WiseWorker {
    Buffer input[maxN],output,mix,carry;
    void run(const Job& j,int p,Wire& wire,Barrier& barrier){
        auto& c=j.c;
        int n=c.n,q=c.q,B=c.B,t=j.stripe%2,len=B/q,sub=B/c.a();
        bool root=p==n;
        Slots slots;
        wire.getv(slots);
        bool direct=!slots.empty();
        int dest[maxN],coef[maxN][4][4];
        for(int i=0;i<n;i++)dest[i]=wire.get<int>();
        for(int i=0;i<n;i++) if(i!=c.f && (dest[i]==p || (c.sib(i)&&p==i)))
            for(int d=0;d<q;d++)for(int u=0;u<q;u++)coef[i][d][u]=wire.get<uint16_t>();
        assert(wire.p==wire.data.size());
        auto reserve=[&](int i){
            int bytes=c.sib(i)?B:len;
            j.count(p).buffer+=bytes;
            return input[i].resize(bytes);
        };
        if(!root){
            auto* src=reserve(p);
            j.read(p,src,true);
            if(direct){
                int off=0;
                for(int r=0;r<int(slots.size());r++) if(slots[r][t]==j.phys(p)){
                    barrier.wait_for(r);j.send(p,n,src+off,len);off+=len;
                }
                assert(off==(c.sib(p)?B:len));
                return;
            }
            if(!c.sib(p)){j.send(p,dest[p],src,len);return;}
        }
        if(direct){
            int pos[maxN]{};
            for(int r=0;r<int(slots.size());r++){
                int peer=slots[r][t];
                barrier.wait_for(r);
                if(peer>=0){
                    int i=j.placement.local[peer];
                    if(!pos[i]) reserve(i);
                    j.receive(p,i,input[i].data()+pos[i],len);
                    pos[i]+=len;
                }
                barrier.complete(r);
            }
            for(int i=0;i<n;i++) if(i!=c.f)assert(pos[i]==(c.sib(i)?B:len));
        }else{
            for(int i=0;i<n;i++) if(!c.sib(i)&&dest[i]==p)
                j.receive(p,i,reserve(i),len);
        }
        // Direct RepairBoost decodes at the spare. RP relays pass a partial
        // result immediately after computing one 32-KiB vector.
        int rows[64],packed[64]{},nr=0;
        for(int z=0;z<c.a();z++) if(c.wd(c.f,z)==c.f%q){packed[z]=nr;rows[nr++]=z;}
        struct Term{U8* src;int* factors;};
        vector<Term> terms[64];
        int relay=-1;
        for(int i=0;i<n;i++) if(i!=c.f && (dest[i]==p || i==p)){
            if(!direct && i!=p && c.sib(i)){assert(relay==-1);relay=i;continue;}
            for(int r=0;r<nr;r++){
                int z=rows[r],digit=c.wd(i,z);
                for(int d=0;d<q;d++) if(digit==i%q || d==digit){
                    int a=c.wr(i,z,d);
                    assert(c.sib(i)||c.wd(c.f,a)==c.f%q);
                    terms[r].push_back({input[i].data()+(c.sib(i)?a:packed[a])*sub,coef[i][d]});
                }
            }
        }
        int chunk=direct?sub:frame/q;
        U8* out=root?output.resize(B):nullptr;
        U8* vector=mix.resize(chunk*q);
        U8* incoming=carry.resize(chunk*q);
        j.count(p).buffer+=(root?B:0)+2*chunk*q;
        for(int r=0;r<nr;r++)for(int off=0;off<sub;off+=chunk){
            memset(vector,0,q*chunk);
            for(auto term:terms[r])for(int d=0;d<q;d++)
                madd(vector+d*chunk,term.src+off,term.factors[d],chunk);
            if(relay>=0){
                j.receive(p,relay,incoming,chunk*q);
                for(int a=0;a<chunk*q;a++)vector[a]^=incoming[a];
            }
            if(root)for(int d=0;d<q;d++)
                memcpy(out+c.wr(c.f,rows[r],d)*sub+off,vector+d*chunk,chunk);
            else j.send(p,dest[p],vector,chunk*q);
        }
        if(root)j.persist(out);
    }
};
