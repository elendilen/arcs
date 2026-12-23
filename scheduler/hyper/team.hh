#pragma once
// Group agents own four physical roles each. Decisions are relative to the
// representative plane, so a policy never transmits a list of actual planes.
#include "data.hh"
#include <cmath>

namespace arcs::team {
constexpr int groups=maxN/4;
enum Mode { FullGraph, Expanded, Shared, Ready, Adaptive, Guarded };
inline Mode mode(const string& name){
    if(name.size()!=1 || string("FXSRAG").find(name)==string::npos)
        throw invalid_argument("unknown mode");
    return Mode(string("FXSRAG").find(name));
}

// With four columns the diagonal and its immediate cyclic successor
// always own an input. Alternate only between these two when splitting.
inline int resolve_slot(int choice,int digit,int relative,int bit){
    if(choice==-2) return (digit+bit)%4;
    if(choice==-1) return (digit+relative)%4;
    return choice;
}

struct Observation {
    double busy=0, wait=0; // ms performing local arithmetic, ms waiting for data
    int64_t tx=0, rx=0;
    int reductions=0, peak_queue=0, early=0, critical=-1;
    double critical_ms=0;
};
struct Action {
    int8_t group[groups];       // index in the surviving groups, identity by default
    int8_t slot[groups][4];     // -1 template, -2 split, otherwise absolute slot
    int8_t priority[maxN+1];    // peer that waited on this node
    Action(){
        iota(begin(group),end(group),0);
        for(auto& row:slot) fill(begin(row),end(row),-1);
        fill(begin(priority),end(priority),-1);
    }
};
struct GroupAgent {
    // A diagnosis only affects future batches. Queue and transfer costs give a
    // slow or saturated reducer less work, with hysteresis against timer noise.
    array<double,4> cost{};
    double load=0;
    void observe(const Observation* nodes) {
        load=0;
        for(int x=0;x<4;x++){
            const auto& v=nodes[x];
            double demand=v.busy+max(v.tx,v.rx)/1.25e6+0.125*v.wait+0.002*v.peak_queue;
            cost[x]=0.45*cost[x]+0.55*demand;
            load=max(load,cost[x]);
        }
    }
    void specialize(int index,Action& a)const {
        // The raw diagonal and the next slot cyclically always hold a real
        // MDS input. Restrict deviations to these legal locations.
        for(int digit=0;digit<4;digit++){
            int other=(digit+1)%4;
            int preferred=cost[digit]<=cost[other]?digit:other;
            if(load>1.25*cost[preferred]+0.03)
                a.slot[index][digit]=preferred;
        }
    }
};

struct CoordinatorAgent {
    array<GroupAgent,groups> local;
    Action decide(const Geometry& g,const vector<Observation>& obs,Mode mode){
        Action a;
        if(mode<Ready || obs.empty()) return a;
        // Local consumers explicitly report the slowest inbound dependency.
        double stalls[maxN+1]{};
        for(int p=0;p<=g.c.n;p++){
            int src=obs[p].critical;
            if(src>=0 && src<g.c.n && obs[p].critical_ms>stalls[src]){
                stalls[src]=obs[p].critical_ms;
                a.priority[src]=p;
            }
        }
        if(mode==Ready) return a;
        for(int y=0;y<g.c.t;y++) local[y].observe(&obs[y*4]);
        int high=0,low=0;
        auto load=[&](int i){return local[g.freeY[i]].load;};
        for(int i=0;i<g.m;i++){
            if(load(i)>load(high)) high=i;
            if(load(i)<load(low)) low=i;
            local[g.freeY[i]].specialize(i,a);
        }
        // Shift one class of planes. Leave other roles shared. If several
        // outputs share the same reducer the remap preserves co-location.
        if(load(high)>1.30*load(low)+0.05) a.group[high]=low;
        return a;
    }
};

inline int symbol(uint64_t key){return uint32_t(key);}
inline int source_or_dest(uint64_t key){return (key>>32)&2047;}
inline bool arriving(uint64_t key){return key&(1ULL<<43);}
inline int stage(uint64_t key){return key>>44;}

// In the full and coordinator-expanded controls regroup the real instructions
// by consumer phase. All cross-plane pairs complete before any adaptive tile.
inline vector<Program> partition(const Shape& c,const Program& a,int tile){
    vector<Program> out(1+(c.w/4+tile-1)/tile);
    auto bucket=[&](int id){return 1+c.rank(id%c.w)/tile;};
    for(auto op:a.ops){
        int b=op.level==1?0:bucket(op.id);
        out.at(b).add(op.id,op.level,op.fan,a.arg.data()+op.off,a.coef.data()+op.off);
    }
    for(auto link:a.links){
        int id=symbol(link), col=id/c.w, z=id%c.w;
        bool pair=stage(link)==0 && col/4!=c.fy() && col%4!=c.digit(z,col/4);
        if(stage(link)==0 && !pair) link|=1ULL<<44;
        out.at(pair?0:bucket(id)).links.push_back(link);
    }
    for(auto& p:out) p.finish();
    return out;
}

// The compiler touches the local group's input roles and this node's own
// reducers only. It never constructs an all-node ECDAG on a worker.
struct LocalCompiler: Expansion {
    int me;
    LocalCompiler(Shape c,Pattern p,int me):Expansion(c,p),me(me){
        assert(c.q==4 && c.N==c.n && me!=c.f);
    }
    int producer(int i,int z)const {
        int y=i/4,x=i%4,r=c.digit(z,y);
        return x==r ? i:owner(y,x,z,r);
    }
    Program pairs()const {
        Program a;
        if(me==c.n || me/4==yf) return a;
        Emit e{&a,me};
        int y=me/4,x=me%4;
        for(int s=0;s<selected;s++){
            int z=c.plane(s),r=c.digit(z,y);
            if(x==r) continue;
            int peer=y*4+r, zp=c.replace(z,y,x);
            int hi=x>r?c.coupled(me,z):c.coupled(peer,zp);
            int lo=x>r?c.coupled(peer,zp):c.coupled(me,z);
            int p=owner(y,x,z,r);
            e.link(hi,0,hi/c.w,p);
            e.link(lo,0,lo/c.w,p);
            if(p==me){
                int args[]={hi,lo};
                U8 one[]={1,1},two[]={1,2};
                a.add(hi+c.N*c.w,1,2,args,one);
                a.add(lo+c.N*c.w,1,2,args,two);
            }
        }
        a.finish();
        return a;
    }
    array<int,4> reducers(int z,const Action& act)const{
        array<int,4> dst{};
        int b=shift(z);
        for(int d=0;d<4;d++){
            int idx=act.group[(pat.group[d]+b)%m];
            assert(0<=idx && idx<m);
            int y=freeY[idx],digit=c.digit(z,y),alt=act.slot[idx][digit];
            int x=resolve_slot(alt,digit,pat.slot[d],c.rank(z)&1);
            assert(x>=0 && x<4);
            dst[(xf+d)%4]=4*y+x;
        }
        return dst;
    }
    Program batch(int first,int count,const Action& act,int& changed)const{
        Program a;
        Emit e{&a,me};
        bool helper=me<c.n && me/4!=yf;
        for(int s=first;s<first+count;s++){
            int z=c.plane(s);
            auto dst=reducers(z,act);
            if(me==c.n){
                auto original=reducers(z,Action{});
                for(int x=0;x<4;x++) changed+=dst[x]!=original[x];
            }
            if(helper){
                // Every local producer sends each symbol only once per distinct
                // reducer even if that reducer emits multiple MDS outputs.
                for(int i=me/4*4;i<me/4*4+4;i++) if(producer(i,z)==me){
                    int id=c.uncoupled(i,z);
                    for(int p:dst) if(p!=me) e.link(id,1,me,p);
                }
                if(find(dst.begin(),dst.end(),me)==dst.end()) continue;
                int inputs[maxN],j=0;
                for(int i=0;i<c.n;i++) if(i/4!=yf){
                    int id=c.uncoupled(i,z);
                    inputs[j++]=id;
                    e.link(id,1,producer(i,z),me);
                }
                for(int x=0;x<4;x++) if(dst[x]==me)
                    a.add(c.uncoupled(yf*4+x,z),2,j,inputs,matrix.rows[x]);
            }
            for(int x=0;x<4;x++){
                int col=yf*4+x, u=c.uncoupled(col,z);
                if(x==xf){ e.link(u,2,dst[x],c.n); continue; }
                e.link(u,2,dst[x],col);
                int id=c.f*c.w+c.replace(z,yf,x);
                if(me==col){
                    int args[]={c.coupled(col,z),u};
                    U8 coeff[]={U8(x>xf?1:2),1};
                    a.add(id,3,2,args,coeff);
                }
                e.link(id,3,col,c.n);
            }
        }
        a.finish();
        return a;
    }
};
} // namespace arcs::team
