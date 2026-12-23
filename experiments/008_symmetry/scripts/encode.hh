#pragma once
#include "base.hh"
// Store all native Clay encoder joins once per shape, exclusively for input preparation.
struct Encoder {
    Shape c;
    struct Op{int out,offset,table;};
    struct Kernel{int length; U8 tab[32*maxN];};
    vector<Kernel> kernels;
    vector<int> inputs;
    vector<Op> ops;
    vector<int> inverse;
    struct Weight {int row,col,factor;};
    vector<Weight> terms,parity;
    inline static Encoder* active;
    unordered_map<string,int> tables;
    Encoder(Shape c):c(c){
        active=this;
        Clay clay(c.n,c.k,c.w,{to_string(c.n-1)});
        record_join=[](int o,const vector<int>& in,const vector<int>& coef){
            auto& self=*active;
            string key(coef.begin(),coef.end());
            auto [pos,fresh]=self.tables.emplace(key,self.tables.size());
            if(fresh){
                Kernel& k=self.kernels.emplace_back();
                k.length=in.size();
                ec_init_tables(k.length,1,(U8*)key.data(),k.tab);
            }
            self.ops.push_back({o,int(self.inputs.size()),pos->second});
            self.inputs.insert(self.inputs.end(),in.begin(),in.end());
        };
        delete clay.Encode();
        record_join=nullptr;
        // Solve the full WiseCode systematic parity equations. Last q real
        // columns can span two groups (14,10), so do not assume a square sub-group.
        int a=c.a(), width=c.q*a;
        vector<int> mat(width*width);
        for(int i=0;i<c.n;i++) for(int j=0;j<a;j++) {
            int other=c.wr(i,j,i%c.q);
            for(int v=0;v<1+(other!=j);v++) for(int h=0;h<c.q;h++){
                int row=(v?other:j)*c.q+h, coef=colpower(c,i,c.wd(i,j),h);
                if(i<c.k) terms.push_back({row,i*a+j,coef});
                else mat[row*width+(i-c.k)*a+j]=coef;
            }
        }
        inverse.resize(mat.size());
        assert(jerasure_invert_matrix(mat.data(),inverse.data(),width,16)==0);
        for(int i=0;i<width;i++) for(int j=0;j<width;j++) if(inverse[i*width+j])
            parity.push_back({i,j,inverse[i*width+j]});
    }
    // layout: k data, q Clay parity, q WiseCode parity, scratch for virtual/U symbols
    void fill(U8* buf,long stripe)const{
        int u=c.B/c.w;
        mt19937_64 random(76121001+stripe+10000*c.n);
        for(long i=0;i<long(c.k)*c.B;i+=8){
            auto x=random();
            memcpy(buf+i,&x,8);
        }
        auto loc=[&](int id){return buf+long(id)*u;};
        if(c.N>c.n) memset(loc(c.n*c.w),0,long(c.N-c.n)*c.B);
        for(auto& op:ops){
            const auto& k=kernels[op.table];
            U8* in[maxN];
            for(int j=0;j<k.length;j++) in[j]=loc(inputs[op.offset+j]);
            U8* dest=loc(op.out);
            ec_encode_data(u,k.length,1,(U8*)k.tab,in,&dest);
        }
        int b=c.B/c.a();
        U8* out=buf+long(c.n)*c.B;
        U8* rhs=out+long(c.q)*c.B;
        memset(out,0,2L*c.q*c.B);
        for(auto& t:terms) madd(rhs+long(t.row)*b,buf+long(t.col)*b,t.factor,b);
        for(auto& t:parity) madd(out+long(t.row)*b,rhs+long(t.col)*b,t.factor,b);
    }
};
