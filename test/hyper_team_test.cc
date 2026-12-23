#include "scheduler/hyper/load_guard.hh"
using namespace arcs::team;

static void check(int k,int f){
    Shape c(k+4,k,32*power(4,(k+4)/4),f);
    Pattern pat=Representative(c,true).color();
    vector<Program> all(c.n+1);
    Emit emit{all.data(),-1};
    Expansion(c,pat).expand(emit);
    for(int p=0;p<=c.n;p++)if(p!=c.f){
        all[p].finish();
        LocalCompiler local(c,pat,p);
        auto split=partition(c,all[p],37);
        int changed=0;
        for(int b=0;b<int(split.size());b++){
            int r=(b-1)*37;
            auto own=b?local.batch(r,min(37,c.w/4-r),Action{},changed):local.pairs();
            auto& ref=split[b];
            assert(own.links==ref.links && own.ops.size()==ref.ops.size());
            unordered_map<int,Inst> byId;
            for(auto op:ref.ops)byId.emplace(op.id,op);
            for(auto op:own.ops){
                auto x=byId.at(op.id);
                assert(x.fan==op.fan && x.level==op.level);
                for(int j=0;j<x.fan;j++){
                    assert(ref.arg[x.off+j]==own.arg[op.off+j]);
                    assert(ref.coef[x.off+j]==own.coef[op.off+j]);
                }
                byId.erase(op.id);
            }
            assert(byId.empty() && !changed);
        }
    }
    CoordinatorAgent agent;
    vector<Observation> prev(c.n+1);
    Geometry g(c);
    int hot=4*g.freeY[0];
    prev[hot].busy=200;
    prev[c.n].critical=hot;
    prev[c.n].critical_ms=2;
    auto a=agent.decide(g,prev,Adaptive);
    assert(a.priority[hot]==c.n && a.group[0]!=0 && a.slot[0][0]==1);
    assert(agent.decide(g,prev,Ready).group[0]==0);
    assert(agent.decide(g,{},Adaptive).slot[0][0]==-1);
    LocalCompiler layout(c,pat,c.n);
    for(int first=0;first<layout.selected;first+=1024){
        int count=min(1024,layout.selected-first);
        LoadGuard guard(layout,agent,first,count);
        auto bounded=guard.select(a);
        int actual[maxN]{},reference[maxN]{};
        for(int r=first;r<first+count;r++){
            for(int p:layout.reducers(c.plane(r),bounded)) actual[p]++;
            for(int p:layout.reducers(c.plane(r),Action{})) reference[p]++;
        }
        assert(*max_element(begin(reference),end(reference))==guard.peak);
        assert(*max_element(begin(actual),end(actual))<=guard.peak);
    }
}
int main(){
    for(int f=0;f<12;f++)check(8,f);
    for(int k:{12,20,24,28,32})check(k,0);
    cout<<"17 geometries, exact static template links/ops/coefficients and feedback OK"<<endl;
}
