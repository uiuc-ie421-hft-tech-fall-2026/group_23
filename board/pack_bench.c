// Synthetic interleaved signed 12-bit IQ in little-endian 16-bit containers.
// No device access. Compiled without autovectorization for scalar controls.
#define _GNU_SOURCE
#include <arm_neon.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error Requires little endian
#endif
enum { N = 524288, METHODS = 4 };
typedef uint8_t byte;
static uint32_t src[2][N] __attribute__((aligned(64)));
static byte dst[2][4*N+64] __attribute__((aligned(64)));

static void copy16(byte *out, const uint32_t *in, size_t n) {
    memcpy(out, in, n*4);
}
static void simple(byte *out, const uint32_t *in, size_t n) {
    for (size_t k=0; k<n; ++k) {
        unsigned i=in[k]&4095, q=(in[k]>>16)&4095;
        *out++=i;
        *out++=(i>>8)|(q<<4);
        *out++=q>>4;
    }
}
static inline unsigned pack(uint32_t x) {
    return (x&4095) | ((x>>4)&0xfff000);
}
static void scalar(byte *out, const uint32_t *in, size_t n) {
    while (n>=4) {
        unsigned a=pack(in[0]), b=pack(in[1]), c=pack(in[2]), d=pack(in[3]);
        uint32_t words[]={a|(b<<24), (b>>8)|(c<<16), (c>>16)|(d<<8)};
        memcpy(out,words,12);
        out+=12; in+=4; n-=4;
    }
    simple(out,in,n);
}
static void neon(byte *out, const uint32_t *in, size_t n) {
    while (n>=8) {
        uint8x8x4_t x=vld4_u8((const byte *)in);
        uint8x8x3_t y;
        y.val[0]=x.val[0];
        y.val[1]=vsli_n_u8(x.val[1],x.val[2],4);
        y.val[2]=vsri_n_u8(vshl_n_u8(x.val[3],4),x.val[2],4);
        vst3_u8(out,y);
        out+=24; in+=8; n-=8;
    }
    simple(out,in,n);
}
static void (*const fn[])(byte *,const uint32_t *,size_t)={copy16,simple,scalar,neon};
static const char *const names[]={"copy16","simple","scalar","neon"};

static void verify(int m,int b,size_t n) {
    const byte *p=dst[b];
    for (size_t k=0;k<n;k++) {
        uint32_t x=src[b][k];
        if (!m) {
            if (memcmp(p+4*k,&x,4)) exit(2);
        } else {
            unsigned v=p[3*k]|(p[3*k+1]<<8)|(p[3*k+2]<<16);
            if ((v&4095)!=(x&4095) || v>>12!=((x>>16)&4095)) exit(2);
        }
    }
    for (size_t i=0;i<64;i++) if (p[n*(m?3:4)+i]!=0xa5) exit(3);
}
static uint64_t ns(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock,&t)) exit(4);
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
int main(void) {
    alarm(30);
    cpu_set_t mask;
    CPU_ZERO(&mask); CPU_SET(1,&mask);
    if (sched_setaffinity(0,sizeof mask,&mask) || setpriority(PRIO_PROCESS,0,10)) {
        perror("benchmark scheduling"); return 5;
    }
    uint32_t x=12345;
    for (int b=0;b<2;b++) for (int i=0;i<N;i++) {
        x^=x<<13; x^=x>>17; x^=x<<5;
        unsigned a=i<4096?(unsigned)i:x&4095;
        unsigned q=i<4096?4095-a:(x>>16)&4095;
        src[b][i]=(uint16_t)(a-2048)|((q-2048)<<16);
    }
    for (int m=0;m<METHODS;m++) for (size_t n=0;n<=33;n++) {
        memset(dst[0],0xa5,256);
        fn[m](dst[0],src[0],n);
        verify(m,0,n);
    }
    // Balance each method's position and preceding method across four rounds.
    const int order[]={0,1,3,2};
    for (int r=0;r<4;r++) for (int j=0;j<METHODS;j++) {
        int m=(order[j]+r)%METHODS;
        for (int b=0;b<2;b++) {
            memset(dst[b],0xa5,sizeof dst[b]);
            fn[m](dst[b],src[b],N);
        }
        int count=0;
        uint64_t start=ns(CLOCK_MONOTONIC), cpu=ns(CLOCK_PROCESS_CPUTIME_ID), wall;
        do {
            int b=count++&1;
            fn[m](dst[b],src[b],N);
            __asm__ volatile("" ::: "memory");
            wall=ns(CLOCK_MONOTONIC)-start;
        } while (wall<300000000);
        cpu=ns(CLOCK_PROCESS_CPUTIME_ID)-cpu;
        for (int b=0;b<2;b++) verify(m,b,N);
        printf("%d,%s,%llu,%llu,%llu\n",r+1,names[m],(unsigned long long)count*N,
               (unsigned long long)wall,(unsigned long long)cpu);
        fflush(stdout);
    }
    return 0;
}
