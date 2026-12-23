// Materialize only the needed healthy positions, from real native Clay encodes.
// A column can exceed 2 GiB. The encoder operates on independent byte lanes
// of a symbol, with bounded 32-bit calls; all external offsets are 64-bit.
#include "data.hh"
#include "encode.hh"

int main(int argc, char** argv) {
    assert(argc == 9 && sizeof(off_t) == 8);
    int k=stoi(argv[1]), n=k+4, lost=stoi(argv[2]), unit=stoi(argv[3]);
    int copies=stoi(argv[4]), in=stoi(argv[5]), truth=stoi(argv[6]), parallel=stoi(argv[7]);
    int seed=stoi(argv[8]);
    assert(k%4 == 0 && n<=maxN && copies>0 && parallel>0 && unit>=32 && unit<=65536);
    int w=power(4,n/4), part=min(unit,256*Mi/w);
    assert(unit%part == 0 && part%32 == 0);
    Shape c(n,k,w*part,lost);
    long B=long(unit)*w*copies;
    Encoder encoder(c);
    auto mapping=[](int fd, long bytes) {
        checked(ftruncate(fd,bytes));
        auto p=mmap(nullptr,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
        if(p==MAP_FAILED) throw system_error(errno,generic_category());
        return static_cast<U8*>(p);
    };
    auto src=mapping(in,n*(B/4)), expected=mapping(truth,B);
    int lanes=unit/part;
    atomic<int> ticket{0};
    vector<thread> threads;
    for (int i=0; i<min(parallel,lanes*copies); ++i) threads.emplace_back([&]{
        unique_ptr<U8[]> buf(new U8[2L*n*c.B]);
        for (int t=ticket++; t<lanes*copies; t=ticket++) {
            encoder.fill(buf.get(),seed+t);
            int s=t/lanes, off=(t%lanes)*part;
            for(int p=0;p<n;p++){
                const U8* raw=buf.get()+p*long(c.B);
                if(p==lost) {
                    for(int z=0; z<w; ++z)
                        memcpy(expected+(long(s)*w+z)*unit+off,raw+long(z)*part,part);
                } else {
                    U8* dst=src+p*(B/4)+long(s)*(w/4)*unit;
                    for(int r=0; r<w/4; ++r)
                        memcpy(dst+long(r)*unit+off,raw+long(c.plane(r))*part,part);
                }
            }
        }
    });
    for(auto& t:threads) t.join();
    checked(munmap(src,n*(B/4)));
    checked(munmap(expected,B));
    cout<<"native_joins "<<encoder.ops.size()<<" copies "<<copies<<" lanes "<<lanes
        <<" block_bytes "<<B<<" unit "<<unit<<" peak_kib "<<rss_kib()<<endl;
}
