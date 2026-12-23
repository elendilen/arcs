#include "encode.hh"
int main(int argc,char** argv){
    assert(argc==9);
    int n=stoi(argv[1]),k=stoi(argv[2]),B=stoi(argv[3]),num=stoi(argv[4]),f=stoi(argv[5]);
    int fd=stoi(argv[6]),truth=stoi(argv[7]),parallel=stoi(argv[8]);
    Shape c(n,k,B,0);
    Encoder enc(c);
    checked(ftruncate(fd,long(num)*(n+c.q)*B));
    checked(ftruncate(truth,long(num)*2*B));
    atomic<int> next(0);
    vector<thread> crew;
    for(int i=0;i<min(parallel,num);i++) crew.emplace_back([&]{
        unique_ptr<U8[]> buf(new U8[long(c.N)*2*B]);
        for(int s=next.fetch_add(1);s<num;s=next.fetch_add(1)){
            Placement place(n,s,f);
            Shape x(n,k,B,place.f);
            enc.fill(buf.get(),s);
            for(int p=0;p<n+c.q;p++){
                bool wise=p>=n;
                int col=wise ? p-c.q:p;
                U8* data=buf.get()+long(p)*B;
                if(col==place.f) {
                    write_at(truth,data,B,(2L*s+wise)*B);
                    if(col<k) write_at(truth,data,B,(2L*s+1)*B);
                } else write_at(fd,data,B,offset(x,s,col,wise));
            }
        }
    });
    for(auto& th:crew) th.join();
    cerr<<"generated "<<num<<" stripes, "<<enc.ops.size()<<" native joins, "<<rss_kib()<<" KiB peak"<<endl;
}
