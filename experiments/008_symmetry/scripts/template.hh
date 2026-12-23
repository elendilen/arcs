#pragma once
#include "plan.hh"

// Only logical roles are transmitted. No lists indexed by real plane or GF
// coefficients are present. The representative has zero free coordinates.
struct Pattern {
    int m=0,rotate=0,shortFail=0;
    int8_t weight[16]{};
    int8_t group[4]{},slot[4]{}; // one reducer for each relative MDS output
    int fan=0;
    int8_t role[maxN]{},relative[maxN]{};
};
struct Geometry {
    Shape c;
    int yf,xf,selected,freeY[16],m=0,index[16]{},shortY=-1;
    Geometry(Shape c):c(c),yf(c.fy()),xf(c.fx()),selected(c.w/c.q){
        for(int y=0;y<c.t;y++) if(y!=yf){
            if(c.partial(y)) shortY=y;
            else {index[y]=m; freeY[m++]=y;}
        }
    }
    int owner(int y,int x,int z,int other)const{
        int a=c.real(y*c.q+x),b=c.real(y*c.q+other);
        if(a>=c.n) return b>=c.n ? -1:b;
        if(b>=c.n) return a;
        int diff=(x-other+c.q)%c.q;
        if(diff*2!=c.q) return diff*2<c.q?a:b;
        int sum=0;
        for(int i=0;i<m;i++) if(freeY[i]!=y) sum+=c.digit(z,freeY[i]);
        return sum%2 ? max(a,b):min(a,b);
    }
};

// An actual miniature ECDAG, with fixed boundary colors for PRT and PFT.
// Only q inner MDS decisions are free. No call to Clay::Decode in this path.
struct Representative: Geometry {
    Pattern pat;
    Stripe stripe;
    unique_ptr<BalanceSolution> solver;
    unordered_map<int,int> colors;
    vector<int> decisions;
    Representative(Shape s,bool rotate):Geometry(s),stripe(0,vector<int>{}){
        REQUESTOR=requestor(c);
        auto* dag=new ECDAG;
        stripe.attach(dag);
        pat.m=m; pat.rotate=rotate; pat.shortFail=c.partial(yf);
        for(int j=0;j<m;j++) pat.weight[j]=(c.n==10 && j>=2)?2:1;
        int id=0;
        auto fixed=[&](int p){colors[id]=p;return id++;};
        vector<int> inputs;
        for(int j=0;j<m+(shortY>=0);j++){
            int y=j<m?freeY[j]:shortY;
            for(int x=0;x<c.q;x++){
                pat.role[pat.fan]=j<m?j:-1;
                pat.relative[pat.fan++]=x;
                int real=c.real(c.q*y+x);
                int i=fixed(real<c.n?real:-1);
                if(x) {
                    int pair=fixed(c.real(c.q*y));
                    int v=fixed(owner(y,x,0,0));
                    dag->Join(v,{i,pair},{1,1});
                    i=v;
                }
                inputs.push_back(i);
            }
        }
        vector<int> outputs;
        for(int d=0;d<c.q;d++){
            int v=fixed(-1);
            decisions.push_back(v);
            dag->Join(v,inputs,vector<int>(inputs.size(),1));
            if(d){
                int col=c.real(yf*c.q+(xf+d)%c.q);
                int a=fixed(col<c.n?col:-1);
                int b=fixed(col<c.n?col:c.n);
                dag->Join(b,{a,v},{1,1});
                v=b;
            }
            outputs.push_back(v);
        }
        dag->Concact(outputs);colors[REQUESTOR]=c.n;
        stripe.setColoring(colors);
        solver=make_unique<BalanceSolution>(1,2,c.n);
    }
    Pattern color(){
        stripe.evaluateColoring();
        Table empty(c.n+2,vector<int>(2));
        int d=0;
        for(int id:decisions){
            auto cand=stripe.getECDAG()->getECNodeMap().at(id)->getChildColors(colors);
            cand.erase(remove_if(cand.begin(),cand.end(),[&](int p){
                return p<0 || c.logical(p)/c.q==shortY;
            }),cand.end());
            assert(!cand.empty());
            int chosen=solver->chooseColor_fullnode(&stripe,cand,empty,id);
            stripe.changeColor(id,chosen);colors[id]=chosen;
            int logical=c.logical(chosen);
            pat.group[d]=index[logical/c.q];
            pat.slot[d]=logical%c.q;
            d++;
        }
        return pat;
    }
};

// Same systematic Vandermonde and PFT equations as Clay::generate_matrix.
// All repaired planes of one lost group use the same inverse. Its columns
// below are in true logical order, never the rotated template order.
struct Matrix {
    U8 rows[4][maxN]{};
    Matrix(const Shape& c){
        int k=c.N-c.q;
        int gen[maxN*maxN]{},sub[maxN*maxN]{},inv[maxN*maxN]{};
        for(int i=0;i<k;i++) gen[i*k+i]=1;
        for(int r=0;r<c.q;r++) for(int j=0,a=1;j<k;j++){
            gen[(k+r)*k+j]=a;
            a=gf_mul(a,r+1);
        }
        int u=0;
        for(int i=0;i<c.N;i++) if(i/c.q!=c.fy())
            memcpy(sub+(u++)*k,gen+i*k,k*sizeof(int));
        assert(u==k && jerasure_invert_matrix(sub,inv,k,8)==0);
        for(int x=0;x<c.q;x++)for(int j=0;j<k;j++)for(int i=0;i<k;i++)
            rows[x][j]^=gf_mul(gen[(c.fy()*c.q+x)*k+i],inv[i*k+j]);
    }
};
struct Expansion:Geometry {
    Pattern pat;
    Matrix matrix;
    Expansion(Shape c,const Pattern& p):Geometry(c),pat(p),matrix(c){
        assert(p.m==m && p.shortFail==c.partial(yf) && p.fan==c.N-c.q);
    }
    int shift(int z)const{
        if(!pat.rotate || !m) return 0;
        int b=0;
        for(int j=0;j<m;j++) b+=pat.weight[j]*c.digit(z,freeY[j]);
        return b%m;
    }
    void one(Emit& e,int z)const{
        int b=shift(z),dst[4],inputs[maxN],n=c.n,q=c.q;
        for(int d=0;d<q;d++){
            int y=freeY[(pat.group[d]+b)%m];
            int x=(pat.slot[d]+c.digit(z,y))%q;
            dst[(xf+d)%q]=c.real(y*q+x);
        }
        // Only the endpoint with x>z[y] emits the unordered pair. Both
        // outputs are generated by its unique owner, possibly for a future
        // batch. Stage queues retain the true symbol IDs across 64-plane tiles.
        for(int j=0;j<pat.fan;j++){
            int role=pat.role[j];
            int y=role<0?shortY:freeY[(role+b)%m],r=c.digit(z,y);
            int x=role<0 ? pat.relative[j]:(pat.relative[j]+r)%q;
            int i=y*q+x, raw=c.coupled(i,z);
            int src=c.real(i),level=0;
            int id=raw;
            if(x!=r){
                int yx=y*q+r;
                src=owner(y,x,z,r);
                id=raw+c.N*c.w;
                level=1;
                if(x>r && src>=0){
                    int other=c.coupled(yx,c.replace(z,y,x));
                    int in[2]={raw,other};
                    int a=c.real(i),v=c.real(yx);
                    e.link(raw,0,a>=n?-1:a,src);
                    e.link(other,0,v>=n?-1:v,src);
                    static const U8 p0[2]={1,1},p1[2]={1,2};
                    e.op(id,1,src,2,in,p0);
                    e.op(other+c.N*c.w,1,src,2,in,p1);
                }
            }else if(src>=n) src=-1;
            inputs[i-(y>yf?q:0)]=id;
            if(src>=0)for(int h=0;h<q;h++) e.link(id,level,src,dst[h]);
        }
        for(int x=0;x<q;x++){
            int i=yf*q+x,u=c.uncoupled(i,z);
            e.op(u,2,dst[x],pat.fan,inputs,matrix.rows[x]);
            if(x==xf){ e.link(u,2,dst[x],n);continue; }
            int col=c.real(i),p=col<n?col:n;
            int id=c.f*c.w+c.replace(z,yf,x);
            int in[2]={c.coupled(i,z),u};
            const U8 co[2]={U8(x>xf?1:2),1};
            e.link(u,2,dst[x],p);
            e.op(id,3,p,2,in,co);
            e.link(id,3,p,n);
        }
    }
    void expand(Emit& e,int tile=64)const{
        for(int a=0;a<selected;a+=tile)
            for(int i=a;i<min(a+tile,selected);i++) one(e,c.plane(i));
    }
};
