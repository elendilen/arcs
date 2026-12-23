#include "plan.hh"
int main(int argc,char** argv) {
    int n=stoi(argv[1]),k=stoi(argv[2]),f=stoi(argv[3]);
    Shape c(n,k,8*Mi,f);
    double t=ms();
    Full a(c);a.build(false);double t1=ms();a.assign();double t2=ms();
    Full b(c);b.build(true);b.assign();
    assert(a.owner==b.owner);
    double t3=ms();
    a.compare_native();
    cerr<<n<<","<<k<<","<<f<<","<<a.ref_checked<<","<<a.ops.size()<<","<<t1-t<<","<<t2-t1<<","<<ms()-t3<<","<<rss_kib()<<endl;
}
