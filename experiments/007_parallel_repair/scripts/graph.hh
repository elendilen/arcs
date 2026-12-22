#pragma once
#include <numeric>
#include <memory>
#include <array>
#include <algorithm>
#include "ec/Clay.hh"
#include "sol/BalanceSolution.hh"

// Native Clay emits Join calls in dependency order. Retain every coefficient,
// vertex ID and input order. Only the storage of the DAG is different.
using U8 = unsigned char;
using Table = vector<vector<int>>;
struct Vertex {
    int id, offset;
    U8 degree, level;
    bool final;
};
struct Graph {
    int n, w, lost, layers=0, rounds=0;
    vector<Vertex> vertices;
    vector<int> children, topo;
    vector<U8> coefs;
    unordered_map<int,int> ids;

    int put(int id, int degree, int level) {
        int i=vertices.size();
        if(!ids.emplace(id,i).second) throw logic_error("DAG duplicate");
        vertices.push_back({id,int(children.size())-degree,U8(degree),U8(level),id/w==lost});
        return i;
    }

    void join(int out, const vector<int>& in, const vector<int>& c) {
        int level=1;
        assert(c.size()==in.size() && !c.empty() && c.size()<=32);
        for(int j=0;j<int(in.size());j++) {
            int id=in[j];
            auto it=ids.find(id);
            int v;
            if(it==ids.end()) {
                assert(id/w<n && id/w!=lost);
                v=put(id,0,0);
            } else v=it->second;
            children.push_back(v);
            assert(c[j]>=0 && c[j]<=255);
            coefs.push_back(c[j]);
            level=max(level,vertices[v].level+1);
        }
        put(out,in.size(),level);
        layers=max(level,layers);
    }

    // Match ECDAG::genTopoIdxs including its two unordered_map traversals and
    // insertion order of each child's parents. Tie order can affect placement.
    void order() {
        assert(!ids.count(REQUESTOR));
        ids.emplace(REQUESTOR,-1);
        unordered_map<int,int> refs;
        for(auto p:ids) refs.emplace(p.first,p.second);
        vector<int> head(vertices.size(),-1), pending(vertices.size());
        struct Link { int parent, next; };
        vector<Link> links(children.size());
        for(int i=int(vertices.size())-1;i>=0;--i) {
            auto v=vertices[i];
            pending[i]=v.degree;
            for(int e=v.offset+v.degree-1;e>=v.offset;e--) {
                int child=children[e];
                links[e]={i,head[child]};
                head[child]=e;
            }
        }
        vector<int> q;
        q.reserve(vertices.size());
        for(auto p:refs) if(p.second>=0 && !pending[p.second]) q.push_back(p.second);
        assert(q.size()==size_t(n-1)*w/4);
        for(size_t i=0;i<q.size();i++) {
            int j=q[i];
            if(vertices[j].degree) topo.push_back(j);
            assert(vertices[j].final==(head[j]==-1));
            for(int e=head[j];e>=0;e=links[e].next) {
                int p=links[e].parent;
                if(--pending[p]==0) q.push_back(p);
            }
        }
        assert(q.size()==vertices.size());
        ids.clear();
        ids.rehash(0);
    }

    // Original GloballyMLP evaluates a vertex only once all inputs have
    // owners. Its only precolored parent can be the final concatenation.
    // A bit per destination replaces the repeated scan over a child's parents.
    void assign(BalanceSolution* sol, Stripe* stripe, string scenario, Table& table) {
        ++rounds;
        vector<int> avoid{lost};
        assert(scenario=="standby");
        int target=stripe->_new_node=sol->getReplacementNode(stripe->getStripeId(),scenario,avoid,table);
        auto before=table;
        auto& color=stripe->assignment;
        color.assign(vertices.size(),255);
        vector<uint64_t> sent(vertices.size());
        for(int i=0;i<int(vertices.size());i++) if(!vertices[i].degree) color[i]=vertices[i].id/w;
        State current=sol->evalTable(table);
        for(int i:topo) {
            auto v=vertices[i];
            const int* input=children.data()+v.offset;
            int candidates[32], count=0, src[32];
            uint64_t seen=0, masks[32];
            for(int j=0;j<v.degree;j++) {
                int s=src[j]=color[input[j]];
                assert(s<n && s!=lost);
                auto bit=uint64_t(1)<<s;
                masks[j]=sent[input[j]]|bit;
                if(!(seen&bit)) candidates[count++]=s;
                seen|=bit;
            }
            int best=-1;
            State optimum(INT_MAX,INT_MAX);
            // Temporary increments reproduce the table passed to upstream
            // isBetter, including its non-standard tie-breaking on output.
            for(int j=0;j<count;j++) {
                int dst=candidates[j], add=0, undo[32];
                auto bit=uint64_t(1)<<dst;
                int high=current._load;
                if(v.final) {
                    high=max(high,++table[dst][OUT]);
                    high=max(high,++table[target][IN]);
                }
                for(int x=0;x<v.degree;x++) if(!(masks[x]&bit)) {
                    int from=src[x];
                    high=max(high,++table[from][OUT]);
                    undo[add++]=from;
                }
                table[dst][IN]+=add;
                State state(max(high,table[dst][IN]),current._bdwt+add+v.final);
                if(sol->isBetter(state,dst,optimum,best,table)) {
                    optimum=state;
                    best=dst;
                }
                table[dst][IN]-=add;
                while(add) --table[undo[--add]][OUT];
                if(v.final) { --table[dst][OUT]; --table[target][IN]; }
            }
            assert(best>=0);
            current=optimum;
            color[i]=best;
            auto bit=uint64_t(1)<<best;
            for(int x=0;x<v.degree;x++) if(!(masks[x]&bit)) {
                sent[input[x]]|=bit;
                ++table[src[x]][OUT];
                ++table[best][IN];
            }
            if(v.final) { ++table[best][OUT]; ++table[target][IN]; }
        }
        for(int p=0;p<n+2;p++) for(int j=0;j<2;j++) before[p][j]=table[p][j]-before[p][j];
        stripe->set_counts(before);
    }
};
static Graph* active=nullptr;

struct Planner {
    int n,w,lost;
    double before_decode, before_order;
    Clay clay;
    Graph graph;
    Planner(int k,int failed):n(k+4),w(1<<(n/2)),lost(failed),clay(n,k,w,{to_string(n-1)}),graph{n,w,lost} {
        REQUESTOR=n==24 ? 32767 : (1<<28);
        active=&graph;
        record_join=[](int out,const vector<int>& inputs,const vector<int>& coef){active->join(out,inputs,coef);};
        before_decode=now_ms();
        delete clay.Decode({},{lost*w});
        record_join=nullptr;
        before_order=now_ms();
        graph.order();
    }

    // A single-request graph can serve all stripes with the same lost column.
    // All placements, including the upstream withdraw/reinsert loop, are fresh.
    vector<unique_ptr<Stripe>> solve(int count,bool reference=false) {
        vector<int> nodes(n);
        iota(nodes.begin(),nodes.end(),0);
        vector<unique_ptr<Stripe>> owned;
        vector<Stripe*> stripes;
        for(int i=0;i<count;i++) {
            owned.emplace_back(new Stripe(i,nodes));
            stripes.push_back(owned.back().get());
        }
        if(!reference) compact_color=[](BalanceSolution* s,Stripe* stripe,string mode,Table& table){
            active->assign(s,stripe,mode,table);
        };
        BalanceSolution sol(count,2,n);
        sol.init(stripes,&clay,"Clay",nullptr);
        sol.genRepairBatchesForSingleFailure_new(lost,"standby",false,PARALLEL_INIT,true);
        assert(sol._batch_list.size()==1);
        delete sol._batch_list.front();
        compact_color=nullptr;
        return owned;
    }
};
