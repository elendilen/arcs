#pragma once
#include "base.hh"
struct Wire {
    string data;
    size_t p=0;
    template<class T> void put(const T& v){
        static_assert(is_trivially_copyable_v<T>);
        data.append((const char*)&v,sizeof(v));
    }
    template<class T> T get(){
        assert(p+sizeof(T)<=data.size());
        T out;
        memcpy(&out,data.data()+p,sizeof(T));
        p+=sizeof(T);
        return out;
    }
    template<class T> void putv(const vector<T>& v){
        static_assert(is_trivially_copyable_v<T>);
        put(uint32_t(v.size()));
        if(v.size()) data.append((const char*)v.data(),v.size()*sizeof(T));
    }
    template<class T> void getv(vector<T>& v){
        size_t count=get<uint32_t>();
        assert(p+count*sizeof(T)<=data.size());
        v.resize(count);
        if(count) memcpy(v.data(),data.data()+p,count*sizeof(T));
        p+=count*sizeof(T);
    }
};
// IDs refer to the original Clay numbering (including shortened columns).
// Zero-valued virtual inputs never allocate a wire edge.
struct Inst {int id,off,fan,level;};
struct Program {
    vector<int> arg;
    Bytes coef;
    vector<Inst> ops;
    // Edge order on each socket is canonical, independent of the order of expansion.
    vector<uint64_t> links;
    void add(int id,int level,int fan,const int* ids,const U8* co){
        ops.push_back({id,(int)arg.size(),fan,level});
        arg.insert(arg.end(),ids,ids+fan);coef.insert(coef.end(),co,co+fan);
    }
    void finish(){
        sort(links.begin(),links.end());
        links.erase(unique(links.begin(),links.end()),links.end());
    }
    void pack(Wire& out)const{
        out.putv(ops);out.putv(arg);out.putv(coef);out.putv(links);
    }
    void unpack(Wire& in){
        in.getv(ops);in.getv(arg);in.getv(coef);in.getv(links);
        assert(arg.size()==coef.size());
    }
};

// 'me' is -1 at the coordinator. A worker only creates its own instructions.
struct Emit {
    Program* list;
    int me;
    bool mine(int p)const{return me<0 || me==p;}
    Program& at(int p){return list[me<0?p:0];}
    void link(int id,int level,int from,int to){
        if(from==to || from<0 || to<0) return;
        uint64_t key=(uint64_t(level)<<44)|uint32_t(id);
        if(mine(from)) at(from).links.push_back(key|(uint64_t(to)<<32));
        if(mine(to)) at(to).links.push_back(key|(1ULL<<43)|(uint64_t(from)<<32));
    }
    void op(int id,int level,int dest,int size,const int* in,const U8* co){
        if(dest>=0 && mine(dest)) at(dest).add(id,level,size,in,co);
    }
};

// Keep the complete ECDAG, including all original Join coefficients. Native
// and compact modes only differ in how the graph/topological order are built.
struct Full {
    Shape c;
    vector<Inst> ops;
    vector<int> inputs,order;
    Bytes coefs;
    vector<int8_t> owner;
    Bytes level;
    inline static Full* active;
    unordered_map<int,int> ids;
    size_t ref_checked=0;
    int leaves=0;

    explicit Full(Shape s):c(s),owner(2*s.N*s.w,-2),level(owner.size()){}
    void join(int id,const vector<int>& in,const vector<int>& co,bool compact){
        int depth=1;
        for(int v:in){
            if(owner.at(v)==-2){
                assert(v<c.N*c.w && v/c.w!=c.f);
                owner[v]=(v/c.w<c.n ? v/c.w:-1);
                if(compact) ids.emplace(v,-1);
                ++leaves;
            }
            depth=max(depth,int(level[v])+1);
        }
        assert(owner.at(id)==-2 && in.size()==co.size() && depth<=3);
        owner[id]=-1;
        level[id]=depth;
        if(compact) ids.emplace(id,ops.size());
        ops.push_back({id,(int)inputs.size(),(int)in.size(),depth});
        inputs.insert(inputs.end(),in.begin(),in.end());
        coefs.insert(coefs.end(),co.begin(),co.end());
    }
    // Two hash traversals and the insertion order of parents matter for ties.
    void compact_order(){
        ids.emplace(REQUESTOR,-2);
        unordered_map<int,int> refs;
        for(auto a:ids) refs.insert(a);
        vector<int> head(owner.size(),-1),next(inputs.size()),parent(inputs.size()),pending(ops.size());
        for(int i=(int)ops.size()-1;i>=0;i--){
            Inst op=ops[i];
            pending[i]=op.fan;
            for(int e=op.off+op.fan-1;e>=op.off;--e){
                int v=inputs[e];parent[e]=i;next[e]=head[v];head[v]=e;
            }
        }
        vector<int> q;
        for(auto [id,v]:refs) if(v==-1) q.push_back(id);
        for(size_t i=0;i<q.size();i++){
            for(int e=head[q[i]];e>=0;e=next[e]){
                int p=parent[e];
                if(!--pending[p]) {order.push_back(p);q.push_back(ops[p].id);}
            }
        }
        ids.clear();ids.rehash(0);
        assert(order.size()==ops.size());
    }

    void build(bool compact){
        REQUESTOR=requestor(c);
        Clay clay(c.n,c.k,c.w,{to_string(c.n-1)});
        if(compact){
            active=this;
            record_join=[](int id,const vector<int>& in,const vector<int>& co){active->join(id,in,co,true);};
            delete clay.Decode({},{c.f*c.w});
            record_join=nullptr;
            compact_order();
        }else{
            unique_ptr<ECDAG> dag(clay.Decode({},{c.f*c.w}));
            vector<int> out(c.w);
            iota(out.begin(),out.end(),c.f*c.w);
            dag->Concact(out);
            auto& nodes=dag->getECNodeMap();
            for(int id:dag->genTopoIdxs()){
                auto* v=nodes.at(id);
                order.push_back(ops.size());
                join(id,v->getChildIndices(),v->getCoefs(),false);
            }
            assert(nodes.size()==ops.size()+leaves+1);
        }
        assert(leaves==(c.N-1)*c.w/c.q);
    }
    // Incremental form of GloballyMLP from 007. A colored child contributes
    // only its first transmission to each destination. The only precolored
    // parent at this point is the requestor. Call upstream isBetter verbatim.
    void assign(){
        BalanceSolution sol(1,2,c.n);
        Table table(c.n+2,vector<int>(2));
        vector<uint64_t> sent(owner.size());
        State current(0,0);
        for(int i:order){
            auto op=ops[i];
            const int* input=inputs.data()+op.off;
            bool final=op.id/c.w==c.f;
            int cand[maxN],count=0,src[maxN];
            uint64_t seen=0,mask[maxN];
            for(int j=0;j<op.fan;j++){
                int s=src[j]=owner[input[j]];
                if(s<0){mask[j]=~0ULL;continue;}
                uint64_t bit=1ULL<<s;
                if(!(seen&bit)) cand[count++]=s;
                seen|=bit; mask[j]=sent[input[j]]|bit;
            }
            if(!count) continue;
            int best=-1;
            State opt(INT_MAX,INT_MAX);
            for(int j=0;j<count;j++){
                int dest=cand[j],high=current._load,add=0,undo[maxN];
                uint64_t bit=1ULL<<dest;
                if(final){
                    high=max(high,++table[dest][OUT]);
                    high=max(high,++table[c.n][IN]);
                }
                for(int x=0;x<op.fan;x++) if(!(mask[x]&bit)){
                    high=max(high,++table[src[x]][OUT]);undo[add++]=src[x];
                }
                table[dest][IN]+=add;
                State state(max(high,table[dest][IN]),current._bdwt+add+final);
                if(sol.isBetter(state,dest,opt,best,table)){opt=state;best=dest;}
                table[dest][IN]-=add;
                while(add) --table[undo[--add]][OUT];
                if(final){--table[dest][OUT];--table[c.n][IN];}
            }
            assert(best>=0);
            current=opt;owner[op.id]=best;
            for(int x=0;x<op.fan;x++) if(!(mask[x]&(1ULL<<best))){
                sent[input[x]]|=1ULL<<best;
                table[src[x]][OUT]++;table[best][IN]++;
            }
            if(final){table[best][OUT]++;table[c.n][IN]++;}
        }
    }
    void emit(Emit& e)const{
        for(auto op:ops){
            int p=owner[op.id];
            if(p<0) continue;
            e.op(op.id,op.level,p,op.fan,inputs.data()+op.off,coefs.data()+op.off);
            for(int j=0;j<op.fan;j++){
                int v=inputs[op.off+j];
                e.link(v,level[v],owner[v],p);
            }
            if(op.id/c.w==c.f) e.link(op.id,op.level,p,c.n);
        }
    }
    // Outside timing only. Original pointer DAG + original evaluateChange and
    // changeColor. Tests compare actual final node IDs, not just total loads.
    void compare_native(){
        REQUESTOR=requestor(c);
        Clay clay(c.n,c.k,c.w,{to_string(c.n-1)});
        vector<int> nodes(c.n);iota(nodes.begin(),nodes.end(),0);
        Stripe stripe(0,nodes);
        stripe.genRepairECDAG(&clay,c.f);
        BalanceSolution sol(1,2,c.n);
        sol.init({&stripe},&clay,"Clay",nullptr);
        Table table(c.n+2,vector<int>(2));
        sol.genBalanceColoringForSingleFailure(&stripe,c.f,"standby",table);
        auto a=stripe.getColoring();
        assert(a.at(REQUESTOR)==c.n && a.size()==ops.size()+leaves+1);
        for(auto [id,p]:a) if(id!=REQUESTOR) assert(owner.at(id)==p);
        ref_checked=a.size();
    }
};
