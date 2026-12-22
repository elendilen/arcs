#pragma once
#include <string_view>
#include "tcp.hh"

// Translate a colored DAG into private worker slots. A remotely consumed
// vertex is sent once per destination, even if several operations reuse it.
struct Inst {
    int slot,first,table;
    int count;
};
struct Level {
    vector<Inst> tasks;
    vector<vector<int>> sends,receives;
    Level(int n):sends(n),receives(n){}
};
struct WorkerPlan {
    int slots;
    vector<Level> levels;
    vector<int> args;
    WorkerPlan(int n,int last,int initial):slots(initial),levels(last+1,Level(n)){}
};
struct HyperPlan {
    int w,n,lost,unit,stride;
    vector<WorkerPlan> worker;
    vector<array<U8,32*32>> tables;
    Table traffic;
    HyperPlan(const Graph& g,Stripe& stripe)
        :w(g.w),n(g.n),lost(g.lost),unit(B/w),stride(w>>(2+2*(lost/4))),
         traffic(n+2,vector<int>(2)) {
        int target=stripe._new_node;
        for(int p=0;p<n+2;p++)
            worker.emplace_back(n+2,g.layers,p==target ? w : (p<n && p!=lost ? w/4 : 0));
        auto& owner=stripe.assignment;
        vector<int> slot(owner.size()), head(owner.size(),-1);
        struct Copy { int node,slot,prev; };
        vector<Copy> copies;
        copies.reserve(stripe.getBdwt());
        unordered_map<string_view,int> saved;
        auto remote=[&](int i,int to) {
            int from=owner[i];
            auto v=g.vertices[i];
            if(from==to) return slot[i];
            for(int j=head[i];j>=0;j=copies[j].prev)
                if(copies[j].node==to) return copies[j].slot;
            int dst=to==target ? v.id%w : worker[to].slots++;
            copies.push_back({to,dst,head[i]});
            head[i]=copies.size()-1;
            worker[from].levels[v.level].sends[to].push_back(slot[i]);
            worker[to].levels[v.level].receives[from].push_back(dst);
            traffic[from][OUT]+=unit;
            traffic[to][IN]+=unit;
            return dst;
        };
        int outputs=0;
        vector<bool> covered(w);
        for(int i=0;i<int(g.vertices.size());i++) {
            auto v=g.vertices[i];
            int p=owner.at(i);
            auto& dest=worker[p];
            if(!v.degree) {
                int z=v.id%w;
                assert(p==v.id/w && (z/stride)%4==lost%4);
                slot[i]=z/(4*stride)*stride + z%stride;
                continue;
            }
            string_view coef((const char*)g.coefs.data()+v.offset,v.degree);
            auto [entry,fresh]=saved.emplace(coef,tables.size());
            if(fresh) {
                auto& table=tables.emplace_back();
                ec_init_tables(v.degree,1,(U8*)coef.data(),table.data());
            }
            slot[i]=dest.slots++;
            int base=dest.args.size();
            for(int j=0;j<v.degree;j++) dest.args.push_back(remote(g.children[v.offset+j],p));
            dest.levels[v.level].tasks.push_back({slot[i],base,entry->second,v.degree});
            if(v.final) {
                assert(!covered[v.id%w]);
                covered[v.id%w]=true;
                ++outputs;
                remote(i,target);
            }
        }
        assert(outputs==w);
        auto from=stripe.getOutMap(), to=stripe.getInMap();
        for(int i=0;i<n+2;i++) {
            assert(traffic[i][OUT]==from[i]*unit);
            assert(traffic[i][IN]==to[i]*unit);
        }
    }

    void run(const Job& job,int p) const {
        auto& plan=worker[p];
        vector<U8> storage(size_t(plan.slots)*unit);
        auto ptr=[&](int s){return storage.data()+size_t(s)*unit;};
        if(p<n) job.read_local(p,ptr(0),w,stride);
        vector<U8> incoming,outgoing;
        for(auto& layer:plan.levels) {
            for(auto op:layer.tasks) {
                U8* input[32];
                for(int i=0;i<op.count;i++) input[i]=ptr(plan.args[op.first+i]);
                U8* output=ptr(op.slot);
                ec_encode_data(unit,op.count,1,const_cast<U8*>(tables[op.table].data()),input,&output);
            }
            // Independent directions avoid backpressure cycles. Only local
            // level dependencies are barriers, never the other stripe.
            auto send_frames=[&] {
                for(int peer=0;peer<n+2;peer++) {
                    auto& ids=layer.sends[peer];
                    if(ids.empty()) continue;
                    outgoing.resize(size_t(unit)*ids.size());
                    U8* buf=outgoing.data();
                    for(int s:ids) { memcpy(buf,ptr(s),unit); buf+=unit; }
                    job.net.send_to(p,peer,outgoing.data(),outgoing.size());
                }
            };
            bool sends=any_of(layer.sends.begin(),layer.sends.end(),[](auto& a){return !a.empty();});
            thread sender;
            if(sends) sender=thread(send_frames);
            for(int peer=0;peer<n+2;peer++) {
                auto& ids=layer.receives[peer];
                if(ids.empty()) continue;
                incoming.resize(size_t(unit)*ids.size());
                job.net.receive(p,peer,incoming.data(),incoming.size());
                auto buf=incoming.data();
                for(int s:ids) { memcpy(ptr(s),buf,unit); buf+=unit; }
            }
            if(sends) sender.join();
        }
        if(p==job.target()) job.persist(ptr(0));
    }
};
