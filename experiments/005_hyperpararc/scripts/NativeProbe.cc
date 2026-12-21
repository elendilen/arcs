// Native HyperParaRC Clay preflight. Based on the archived 002 native_probe.cc.
// This program never writes to production stores or sends a network command.
#include <chrono>
#include <set>
#include <map>
#include "ec/Clay.hh"
#include "ec/Computation.hh"
#include <random>
#include <memory>
#include <fstream>
#include <sys/stat.h>


using namespace std;
struct Op { vector<int> src,dst; vector<vector<int>> coef; };
vector<Op> operations(ECDAG* dag) {
    vector<Op> out;
    auto nodes=dag->getECNodeMap();
    auto levels=dag->genLeveledTopologicalSorting();
    for(size_t i=1;i<levels.size();++i) for(int id:levels[i])
        out.push_back({nodes.at(id)->getChildIndices(),{id},{nodes.at(id)->getCoefs()}});

    return out;
}
int main(int argc,char** argv) {
    if(argc!=9) return 2;
    string mode=argv[1]; int n=stoi(argv[2]),k=stoi(argv[3]),w=stoi(argv[4]);
    int failed=stoi(argv[5]),B=stoi(argv[6]); string dir=argv[7];
    unique_ptr<Clay> code(new Clay(n,k,w,{to_string(n-1)}));
    if(code->_w!=w || B%w || B/w<32) return 3;
    if(mode=="graph") {
        vector<int> from,to;
        for(int i=0;i<n;++i) for(int j=0;j<w;++j) (i==failed?to:from).push_back(i*w+j);
        auto start=chrono::steady_clock::now();
        unique_ptr<ECDAG> dag(code->Decode(from,to));
        auto nodes=dag->getECNodeMap(); auto leaves=dag->getECLeaves();
        // d=n-1, n is divisible by four. Exactly a quarter of each surviving
        // helper block must be read. For each plane z the digit at the failed
        // group identifies whether the sub-block may be read.
        if (n-k!=4 || n%4!=0 || code->_w!=w) return 7;
        int step=1;
        for(int y=failed/4+1; y<n/4; ++y) step*=4;
        set<int> expected;
        for (int i=0;i<n;i++) if(i!=failed)
            for(int z=0;z<w;z++) if((z/step)%4==failed%4)
                expected.insert(i*w+z);
        if (set<int>(leaves.begin(),leaves.end())!=expected || leaves.size()!=expected.size()) {
            cerr << "unexpected input leaf set" << endl; return 8;
        }
        for(int id:to) if(!nodes.count(id)) { cerr<<"missing target "<<id<<endl; return 9; }
        long real=0,extents=0;
        map<int,vector<int>> byhelper;
        for(int id:leaves) if(id/w<n) { ++real; byhelper[id/w].push_back(id%w); }
        for(auto& p:byhelper) { sort(p.second.begin(),p.second.end()); int prev=-2;
            for(int v:p.second) { if(v!=prev+1) ++extents; prev=v; } }
        cout<<"PROBE_JSON {\"nodes\":"<<nodes.size()<<",\"leaves\":"<<leaves.size()
            <<",\"real_leaves\":"<<real<<",\"extents\":"<<extents
            <<",\"requestor_collision\":"<<(nodes.count(REQUESTOR)?"true":"false")
            <<",\"graph_s\":"<<chrono::duration<double>(chrono::steady_clock::now()-start).count()<<"}"<<endl;
        return 0;
    }
    if(mode!="prepare") return 4;
    mkdir(dir.c_str(),0755);
    int unit=B/w;
    map<int,vector<char>> data;
    mt19937 rng(stoul(argv[8]));
    for(int i=0;i<n;++i) for(int j=0;j<w;++j) {
        auto& buf=data[i*w+j]; buf.resize(unit);
        if(i<k) for(int z=0;z<unit;++z) buf[z]=char(rng()&255);
    }
    unique_ptr<ECDAG> dag(code->Encode());
    auto ops=operations(dag.get());
    for(int id:dag->getECLeaves()) if(!data.count(id)) data[id].resize(unit,0);
    for(auto& op:ops) {
        vector<char*> src,dst; vector<int> matrix;
        for(int id:op.src) { if(!data.count(id)) { cerr<<"missing encode dependency "<<id<<endl; return 5; } src.push_back(data.at(id).data()); }
        for(size_t i=0;i<op.dst.size();++i) {
            int id=op.dst[i]; if(!data.count(id)) data[id].resize(unit,0);
            dst.push_back(data.at(id).data()); matrix.insert(matrix.end(),op.coef[i].begin(),op.coef[i].end());
        }
        Computation::Multi(dst.data(),src.data(),matrix.data(),dst.size(),src.size(),unit,"Isal");
    }
    for(int i=0;i<n;++i) {
        ofstream out(dir+"/stripe-0-"+to_string(i),ios::binary);
        for(int j=0;j<w;++j) out.write(data.at(i*w+j).data(),unit);
        if(!out) return 6;
    }
    cout<<"PROBE_JSON {\"prepared\":true,\"blocks\":"<<n<<",\"block_bytes\":"<<B<<",\"ops\":"<<ops.size()<<"}"<<endl;

    return 0;
}
