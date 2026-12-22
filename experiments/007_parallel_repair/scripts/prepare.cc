// Execute HyperParaRC's native Encode joins, vectorizing across the eight stripes.
// Only this offline encoder is allowed to read all systematic blocks.
#include <numeric>
#include <memory>
#include "ec/Clay.hh"

constexpr int B = 8<<20, stripes = 8;
static int len;
static vector<unsigned char> ready;
static unique_ptr<unsigned char[]> payload;
static unsigned char* loc(int id) {
    return payload.get() + size_t(id)*len;
}
static void encode(int out, const vector<int>& in, const vector<int>& coef) {
    unsigned char c[36], table[32*36], *src[36], *dst = loc(out);
    assert(in.size() == coef.size() && in.size() <= 36 && !ready.at(out));
    for (size_t i=0; i<in.size(); ++i) {
        assert(ready.at(in[i]) && coef[i]>=0 && coef[i]<256);
        src[i]=loc(in[i]);
        c[i]=coef[i];
    }
    ec_init_tables(in.size(),1,c,table);
    ec_encode_data(len,in.size(),1,table,src,&dst);
    ready[out]=1;
}

int main(int argc, char** argv) {
    assert(argc==3);
    int k=stoi(argv[1]), n=k+4, w=1<<(n/2), u=B/w;
    assert(k==20 || k==32);
    len=u*stripes;
    ready.resize(2*n*w);
    payload.reset(new unsigned char[size_t(2)*n*w*len]);
    vector<char> buf(B);
    for(int i=0;i<k;i++) for(int s=0;s<stripes;s++) {
        string name=string(argv[2])+"/"+to_string(s)+"-"+to_string(i);
        ifstream file(name,ios::binary);
        if (!file.read(buf.data(),B)) throw runtime_error(name);
        for(int z=0;z<w;z++) {
            memcpy(loc(i*w+z)+s*u,buf.data()+z*u,u);
            ready[i*w+z]=1;
        }
    }
    Clay clay(n,k,w,{to_string(n-1)});
    record_join=encode;
    delete clay.Encode();
    for(int i=k;i<n;i++) for(int s=0;s<stripes;s++) {
        for(int z=0;z<w;z++) {
            assert(ready[i*w+z]);
            memcpy(buf.data()+z*u,loc(i*w+z)+s*u,u);
        }
        ofstream file(string(argv[2])+"/"+to_string(s)+"-"+to_string(i),ios::binary);
        file.write(buf.data(),B);
        file.close();
        assert(file.good());
    }
}
