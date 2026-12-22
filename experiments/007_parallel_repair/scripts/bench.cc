#include <nlohmann/json.hpp>
static double now_ms();
#include "graph.hh"
#include "execute.hh"

static Json verify(int k,int lost,int count) {
    Planner p(k,lost);
    auto compact=p.solve(count);
    auto original=p.solve(count,true);
    int checked=0;
    for(int i=0;i<count;i++) {
        auto& a=*compact[i];
        auto& b=*original[i];
        auto ref=b.getColoring();
        auto& g=p.graph;
        assert(ref.size()==g.vertices.size()+1 && ref.at(REQUESTOR)==a._new_node);
        assert(a.getInMap()==b.getInMap() && a.getOutMap()==b.getOutMap());
        auto& nodes=b.getECDAG()->getECNodeMap();
        auto order=b.getECDAG()->genTopoIdxs();
        assert(order.size()==g.topo.size());
        for(size_t j=0;j<order.size();j++) assert(order[j]==g.vertices[g.topo[j]].id);
        for(size_t j=0;j<g.vertices.size();j++) {
            auto& v=g.vertices[j];
            assert(ref.at(v.id)==a.assignment[j]);
            auto node=nodes.at(v.id);
            auto in=node->getChildIndices();
            auto c=node->getCoefs();
            assert(in.size()==v.degree && c.size()==v.degree);
            for(int x=0;x<v.degree;x++) {
                int e=v.offset+x;
                assert(g.vertices[g.children[e]].id==in[x] && g.coefs[e]==c[x]);
            }
        }
        checked+=ref.size();
    }
    return {{"k",k},{"lost",lost},{"count",count},{"vertices_checked",checked},
            {"coloring_passes",p.graph.rounds},{"mismatches",0}};
}

int main(int argc,char** argv) {
    assert(argc>=5);
    string mode=argv[1];
    int k=stoi(argv[2]),lost=stoi(argv[3]),count=stoi(argv[4]);
    assert((k==20 || k==32) && (lost==0 || lost==k-4));
    if(mode=="verify") cerr<<verify(k,lost,count).dump()<<endl;
    else if(mode=="plan") {
        Planner p(k,lost);
        auto stripes=p.solve(count);
        cerr<<p.graph.vertices.size()<<" vertices, "<<p.graph.topo.size()<<" ops, "
            <<p.graph.rounds<<" placements, "<<stripes[0]->getBdwt()<<" packets"<<endl;
    }
    else {
        assert(argc==7);
        auto data=measure(mode,k,lost,count,argv[5],argv[6]);
        ofstream result(string(argv[6])+"/trace.json");
        result<<data.dump(2)<<endl;
        cerr<<data.at("total_ms")<<" ms"<<endl;
    }
}
