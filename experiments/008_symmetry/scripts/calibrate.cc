#include "base.hh"
#include <map>
#include <fstream>
// Small-width A/B: the same upstream algorithm, with and without graph
// access changes. Both sides use the same collision-free output ID.
int main(int argc,char** argv) {
    assert(argc==5);
    int n=stoi(argv[1]),k=stoi(argv[2]),lost=stoi(argv[3]);
    Shape c(n,k,8*Mi,lost);
    REQUESTOR=requestor(c);
    vector<int> nodes(n);iota(nodes.begin(),nodes.end(),0);
    double t=ms();
    Clay clay(n,k,c.w,{to_string(n-1)});
    Stripe stripe(0,nodes);
    stripe.genRepairECDAG(&clay,lost);
    BalanceSolution sol(1,2,n);
    sol.init({&stripe},&clay,"Clay",nullptr);
    Table table(n+2,vector<int>(2));
    double g=ms();
    sol.genBalanceColoringForSingleFailure(&stripe,lost,"standby",table);
    double f=ms();
    auto a=stripe.getColoring();
    map<int,int> sorted(a.begin(),a.end());
    ofstream log(argv[4]);
    for(auto [id,p]:sorted)log<<id<<" "<<p<<"\n";
    cerr<<n<<","<<k<<","<<lost<<","<<a.size()<<","<<g-t<<","<<f-g<<","<<f-t<<endl;
}
