#pragma once
#include <array>
#include <algorithm>
#include <atomic>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <future>
#include <memory>
#include <numeric>
#include <random>
#include <string_view>
#include <system_error>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <openssl/sha.h>
#include "ec/Clay.hh"
#include "sol/BalanceSolution.hh"
#include "coefficients.hh"

using U8=unsigned char;
using Bytes=vector<U8>;
using Table=vector<vector<int>>;
constexpr int Mi=1<<20, frame=32768, maxN=32;
static double ms(){
    return chrono::duration<double,milli>(chrono::steady_clock::now().time_since_epoch()).count();
}
static long checked(long x){
    if(x<0) throw system_error(errno,generic_category());
    return x;
}
static void write_at(int fd,const U8* p,long size,long pos){
    while(size){
        long len=checked(pwrite(fd,p,size,pos));
        assert(len); size-=len; p+=len; pos+=len;
    }
}
static void read_at(int fd,U8* p,long size,long pos){
    while(size){
        long len=checked(pread(fd,p,size,pos));
        assert(len); size-=len; p+=len; pos+=len;
    }
}
static int power(int q,int t){
    int x=1;
    while(t--) x*=q;
    return x;
}
struct Shape {
    Shape()=default;
    int n,k,q,t,N,w,B,f; // real width, data width, radix, groups, padded width, alpha, bytes, lost
    Shape(int n,int k,int B,int f):n(n),k(k),q(n-k),t((n+q-1)/q),N(q*t),w(power(q,t)),B(B),f(f){
        assert((q==4 || q==2) && N<=32 && B%w==0 && B/w>=32 && f>=0 && f<n);
    }
    int logical(int i)const {return i<k ? i:i+N-n;}
    int real(int i)const {return i<k ? i:i<k+N-n ? i-k+n:i-(N-n);}
    int fy()const{return logical(f)/q;}
    int fx()const{return logical(f)%q;}
    int step(int y)const{return w/power(q,y+1);}
    int digit(int z,int y)const{return z/step(y)%q;}
    int replace(int z,int y,int x)const{return z+(x-digit(z,y))*step(y);}
    int plane(int rank)const{int d=step(fy());return (rank/d*q+fx())*d+rank%d;}
    int rank(int z)const{int d=step(fy());return z/(q*d)*d+z%d;}
    int coupled(int i,int z)const{return real(i)*w+z;}
    int uncoupled(int i,int z)const{return coupled(i,z)+(i%q==digit(z,i/q)?0:N*w);}
    int a()const{return power(q,3);} // WiseCode, three groups
    int ws(int i)const{return power(q,i/q%3);}
    int wd(int i,int j)const{return j/ws(i)%q;}
    int wr(int i,int j,int d)const{return j+(d-wd(i,j))*ws(i);}
    bool sib(int i)const{return i%(3*q)==f%(3*q);}
    bool partial(int y)const{return n!=N && y==k/q;}
};
struct Placement {
    Placement()=default;
    int f;
    int phys[maxN+2]{},local[maxN+2]{};
    Placement(int n,int stripe,int forced) {
        iota(phys,phys+n+2,0);
        mt19937 rng(12230000+n*10000+stripe);
        shuffle(phys,phys+n,rng);
        f=find(phys,phys+n,0)-phys;
        if(forced==-2) forced=stripe%n; // validation only: erase every logical column
        if(forced>=0) {swap(phys[f],phys[forced]);f=forced;}
        for(int i=0;i<n+2;i++) local[phys[i]]=i;
    }
};
static long offset(const Shape& c,int stripe,int i,bool wise){
    assert(i>=0 && i<c.n && i!=c.f);
    return (long(stripe)*(c.n+c.q)+i+(wise && i>=c.k?c.q:0))*c.B;
}
static int gf16(int a,int b){return galois_single_multiply(a,b,16);}
static int colpower(const Shape& c,int i,int d,int h){
    int a=lambda36[c.q*i+d],u=1;
    for(int j=0;j<h;j++) u=gf16(u,a);
    return u;
}
static void madd(U8* dest,const U8* src,int coef,int b){
    if(coef) galois_w16_region_multiply((char*)src,coef,b,(char*)dest,1);
}
static unsigned long rss_kib(){
    rusage r{};
    checked(getrusage(RUSAGE_SELF,&r));
    return r.ru_maxrss;
}
static int requestor(const Shape& c){
    // Keep the original ID whenever it is outside the real + virtual ID range.
    return 2*c.N*c.w>32767 ? (1<<28):32767;
}
