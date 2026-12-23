#include "template.hh"
// Check the symbolic schedule independently of the transport: all mathematical
// joins, orientations, branch-dependent masks, senders and receivers.
static void check(Shape c){
    Full full(c); full.build(true);full.assign();
    vector<int> index(full.owner.size(),-1);
    for(int i=0;i<(int)full.ops.size();i++) index[full.ops[i].id]=i;
    auto pat=Representative(c,false).color();
    for(int rot:{0,1}){
        pat.rotate=rot;
        Expansion exp(c,pat);
        int pairs=0;
        vector<int> hist(pat.m);
        for(int s=0;s<exp.selected;s++){
            int z=c.plane(s);
            ++hist.at(exp.shift(z));
            assert(c.digit(z,c.fy())==c.fx());
            for(int y=0;y<c.t;y++) if(y!=c.fy()){
                int r=c.digit(z,y);
                for(int x=0;x<c.q;x++) if(x!=r){
                    int zp=c.replace(z,y,x);
                    assert(exp.owner(y,x,z,r)==exp.owner(y,r,zp,x));
                    if(x>r) pairs++;
                }
            }
        }
        assert(pairs==exp.selected*(c.t-1)*(c.q-1)/2);
        vector<Program> nodes(c.n+1);
        Emit global{nodes.data(),-1};exp.expand(global);
        vector<int> times(index.size()), producer(index.size(),-1), outputs(c.w);
        for(int i=0;i<c.N*c.w;i++) if(i/c.w<c.n && i/c.w!=c.f) producer[i]=i/c.w;
        long links=0;
        for(int p=0;p<=c.n;p++){
            auto& a=nodes[p];a.finish();
            Program local;
            Emit e{&local,p};exp.expand(e,3);local.finish();
            Wire x,y;a.pack(x);local.pack(y);assert(x.data==y.data);
            for(auto op:a.ops){
                assert(index.at(op.id)>=0);
                auto ref=full.ops[index[op.id]];
                assert(op.fan==ref.fan && op.level==ref.level);
                for(int j=0;j<op.fan;j++){
                    assert(a.arg[op.off+j]==full.inputs[ref.off+j]);
                    assert(a.coef[op.off+j]==full.coefs[ref.off+j]);
                }
                assert(!times[op.id]++);
                producer[op.id]=p;
                if(op.id/c.w==c.f) outputs[op.id%c.w]++;
            }
        }
        for(auto& op:full.ops) if(full.owner[op.id]>=0) assert(times[op.id]==1);
        for(int n:outputs) assert(n==1);
        vector<Program> want(c.n+1);Emit route{want.data(),-1};
        for(auto& a:full.ops){
            int dest=producer[a.id];
            for(int j=0;j<a.fan;j++){
                int id=full.inputs[a.off+j];
                route.link(id,full.level[id],producer[id],dest);
            }
            if(a.id/c.w==c.f) route.link(a.id,a.level,dest,c.n);
        }
        for(int p=0;p<=c.n;p++){
            want[p].finish();
            assert(nodes[p].links==want[p].links);
            links+=want[p].links.size();
        }
        cout<<c.n<<","<<c.k<<","<<c.f<<","<<rot<<","<<c.w<<","<<pairs<<","<<full.ops.size()<<","<<links/2<<","<<*min_element(hist.begin(),hist.end())<<","<<*max_element(hist.begin(),hist.end())<<endl;
    }
}
int main(int argc,char** argv){
    cout<<"n,k,lost,rotate,alpha,pairs,joins,transfers,min_planes,max_planes"<<endl;
    for(int n:{6,10,14,16,20,24,28,32}){
        int k=n-(n<=10?2:4);
        for(int f=0;f<n;f++){
            if(n>=28 && f>0 && f!=n-1 && f!=k-4) continue;
            cerr<<"checking "<<n<<" "<<f<<endl;
            check(Shape(n,k,8*Mi,f));
        }
    }
}
