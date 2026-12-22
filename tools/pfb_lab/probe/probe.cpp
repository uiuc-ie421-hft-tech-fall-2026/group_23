// Offline diagnostic for one Pluto RX pair. All frequencies are in Hz.
// Public navigation signal reference: IS-GPS-200N section 3.3.2.3, table 3-Ia.
#include <algorithm>
#include <array>
#include <cmath>
#include <complex>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <stdexcept>
#include <string>
#include <vector>

namespace probe {
using C = std::complex<double>;
using Vec = std::vector<C>;
constexpr double fs = 2e6, tau = 6.28318530717958647693;
constexpr int slice = 65536;
constexpr int ms = 2000, fftlen = 4096, per_block = 20;
constexpr int half_span = 12000, step = 500;
constexpr double l1 = 1575420000.0;

// Reuse the same twiddles and permutation for every block.
struct FFT {
    int n;
    std::vector<int> rev;
    Vec w;
    explicit FFT(int length) : n(length), rev(n), w(n) {
        for (int i=1; i<n; ++i) rev[i] = (rev[i>>1] >> 1) | ((i&1) ? n/2 : 0);
        for (int h=1; h<n; h*=2)
            for (int k=0; k<h; ++k) w[h+k]=std::polar(1.,-tau*k/(2*h));
    }
    void apply(Vec &a, bool inverse=false) const {
        for (int i=0; i<n; ++i) if (rev[i]>i) std::swap(a[i], a[rev[i]]);
        for (int h=1; h<n; h*=2) {
            for (int j=0; j<n; j+=2*h) {
                for (int k=0; k<h; ++k) {
                    C t=inverse ? std::conj(w[h+k]) : w[h+k];
                    C u=a[j+k], v=a[j+k+h]*t;
                    a[j+k]=u+v;
                    a[j+k+h]=u-v;
                }
            }
        }
        if (inverse) for (auto &v:a) v/=n;
    }
};

Vec read(const char *name, size_t length) {
    std::ifstream f(name, std::ios::binary);
    std::vector<unsigned char> bytes(length*4);
    if (!f.read(reinterpret_cast<char*>(bytes.data()),bytes.size()) || f.peek()!=EOF)
        throw std::runtime_error("Capture size changed.");
    Vec samples(length);
    auto load = [&](size_t p) {
        int v = bytes[p]+256*bytes[p+1];
        if (v>=32768) v-=65536;
        if (v < -2048 || v > 2047) throw std::runtime_error("Expected sign-extended 12-bit samples.");
        return double(v);
    };
    for (size_t i=0; i<length; ++i) samples[i] = {load(i*4),load(i*4+2)};
    return samples;
}

int strongest(const std::vector<double> &power, int center) {
    const int radius=slice/256; // half of one 15,625 Hz channel spacing
    int best=center;
    for (int i=center-radius; i<center+radius; ++i)
        if (power[(slice+i)%slice]>power[(slice+best)%slice]) best=i;
    return best;
}

void spectral(const Vec &x, double lo) {
    const int ns=int(x.size()/slice);
    const double df=fs/slice;
    constexpr int target=4*slice/128, radius=slice/256;
    FFT fft(slice);
    Vec a(slice);
    std::vector<double> window(slice), power(slice), total(slice);
    for (int k=0;k<slice;++k) window[k]=0.5-0.5*std::cos(tau*k/slice);
    std::vector<int> peaks;
    std::vector<std::vector<double>> band;
    for (int m=0;m<ns;++m) {
        for (int k=0;k<slice;++k) a[k]=x[m*slice+k]*window[k];
        fft.apply(a);
        for (int k=0;k<slice;++k) total[k]+=(power[k]=std::norm(a[k]));
        peaks.push_back(strongest(power,target));
        band.emplace_back(power.begin()+target-radius,power.begin()+target+radius);
    }
    std::cout<<std::fixed<<std::setprecision(2)<<"Hann FFT   "<<df<<" Hz grid, "<<ns<<" slices of 32.768 ms\n";
    int k=strongest(total,target), c=strongest(total,0);
    double center=0, near=0;
    for (int i=-radius;i<radius;++i) {
        center+=total[(slice+i)%slice];
        if (std::abs(i*df)<=500) near+=total[(slice+i)%slice];
    }
    if (center>0) std::cout<<"Center band    strongest line "<<c*df<<" Hz from LO, "
        <<100*near/center<<"% of its power within +/-500 Hz\n";
    if (total[k]==0) { std::cout<<"No power in bin 4's frequency range.\n"; return; }
    std::cout<<"Bin 4 range    strongest mean line +"<<k*df<<" Hz from LO, nominal RF "
             <<std::setprecision(6)<<(lo+k*df)*1e-6<<" MHz\n"<<std::setprecision(2);
    int aligned=0, elevated=0;
    for (int j=0;j<ns;++j) {
        if (std::abs(peaks[j]-k)<=2) ++aligned;
        auto &b=band[j];
        double local=0;
        for (int i=std::max(target-radius,k-2); i<=std::min(target+radius-1,k+2); ++i)
            local=std::max(local,b[i-target+radius]);
        std::sort(b.begin(), b.end());
        const double median=(b[radius]+b[radius-1])/2;
        if (local>0 && local>=10*median) ++elevated;
    }
    std::cout<<"Slice maxima within +/-"<<2*df<<" Hz of that line    "<<aligned<<"/"<<ns<<"\n"
             <<"Slices with a line there >=10 dB over the local median    "<<elevated<<"/"<<ns<<"\n";
}

// Legacy civil C/A spreading code, GPS PRNs 1 through 32. Table 3-Ia
// also supplies an independent ten-chip prefix check for every PRN.
std::array<int,1023> ca(int prn) {
    static constexpr int taps[][2]={
        {2,6},{3,7},{4,8},{5,9},{1,9},{2,10},{1,8},{2,9},
        {3,10},{2,3},{3,4},{5,6},{6,7},{7,8},{8,9},{9,10},
        {1,4},{2,5},{3,6},{4,7},{5,8},{6,9},{1,3},{4,6},
        {5,7},{6,8},{7,9},{8,10},{1,6},{2,7},{3,8},{4,9}};
    static constexpr int prefix[]={
        01440,01620,01710,01744,01133,01455,01131,01454,
        01626,01504,01642,01750,01764,01772,01775,01776,
        01156,01467,01633,01715,01746,01763,01063,01706,
        01743,01761,01770,01774,01127,01453,01625,01712};
    const auto &t=taps[prn-1];
    std::array<int,1023> chips{};
    int g=1023,h=1023,first=0;
    for (int i=0;i<1023;++i) {
        int bit=((g>>9)^(h>>(t[0]-1))^(h>>(t[1]-1)))&1;
        if (i<10) first=(first<<1)|bit;
        chips[i]=1-2*bit;
        const int fb1=((g>>2)^(g>>9))&1;
        const int fb2=((h>>1)^(h>>2)^(h>>5)^(h>>7)^(h>>8)^(h>>9))&1;
        g=((g<<1)&1023)|fb1;
        h=((h<<1)&1023)|fb2;
    }
    if (first!=prefix[prn-1] || g!=1023 || h!=1023)
        throw std::runtime_error("PRN reference self-test failed for "+std::to_string(prn));
    return chips;
}

struct Peak {
    double ratio=0, separation=0;
    int lag=0, residual=0;
};
using Scores=std::array<double,ms>;
void update(Peak &best, const Scores &p, int offset) {
    const double avg=std::accumulate(p.begin(),p.end(),0.)/ms;
    if (avg<=0.) return;
    int k=int(std::max_element(p.begin(),p.end())-p.begin());
    if (p[k]<=best.ratio*avg) return;
    double next=0;
    for (int i=0;i<ms;++i) {
        int gap=std::abs(i-k);
        if (std::min(gap,ms-gap)>3) next=std::max(next,p[i]);
    }
    best={p[k]/avg,p[k]/std::max(1.e-18,next),k,offset};
}

// Exact 2,000-sample circular correlation. Zero-padding to 4,096 gives a
// linear correlation. Add the negative lags back before taking power.
void accumulate(const FFT &plan, const Vec &data, const Vec &code, Vec &work, Scores &p) {
    for (int k=0;k<fftlen;++k) work[k]=data[k]*code[k];
    plan.apply(work,true);
    p[0]+=std::norm(work[0]);
    for (int k=1;k<ms;++k) p[k]+=std::norm(work[k]+work[fftlen-ms+k]);
}

void gps(const Vec &x, double lo) {
    const double nominal=l1-lo;
    if (x.size()<size_t(2*per_block*ms)) throw std::runtime_error("Need at least 40 ms.");
    std::cout<<"GPS L1 C/A screen    nominal offset "<<std::showpos<<nominal<<std::noshowpos
             <<" Hz, +/-12 kHz, 500 Hz steps, PRNs 1-32\n"
             <<"First two 20 ms blocks. Results are preliminary candidates only."<<std::endl;
    FFT plan(fftlen);
    std::vector<Vec> codes(32,Vec(fftlen)), data(2*per_block,Vec(fftlen));
    Vec work(fftlen),rotator(ms);
    for (int r=0;r<32;++r) {
        auto chips=ca(r+1);
        for (int k=0;k<ms;++k) codes[r][k]=double(chips[(2*k+1)*1023/(2*ms)]);
        plan.apply(codes[r]);
        for (auto &v:codes[r]) v=std::conj(v);
    }
    std::array<std::array<Peak,2>,32> best{};
    for (int offset=-half_span;offset<=half_span;offset+=step) {
        for (int k=0;k<ms;++k) rotator[k]=std::polar(1.,-tau*(nominal+offset)*k/fs);
        for (int m=0;m<2*per_block;++m) {
            auto &v=data[m];
            auto begin=x.begin()+m*ms;
            const C mean=std::accumulate(begin,begin+ms,C{})/double(ms);
            for (int k=0;k<ms;++k) v[k]=(begin[k]-mean)*rotator[k];
            std::fill(v.begin()+ms,v.end(),C{});
            plan.apply(v);
        }
        for (int r=0;r<32;++r) for (int block=0;block<2;++block) {
            Scores scores{};
            for (int j=0;j<per_block;++j)
                accumulate(plan,data[block*per_block+j],codes[r],work,scores);
            update(best[r][block],scores,offset);
        }
    }
    int hits=0;
    for (int r=0;r<32;++r) {
        auto a=best[r][0],b=best[r][1];
        int gap=std::abs(a.lag-b.lag);
        if (std::min(a.ratio,b.ratio)<2.5 || std::min(a.separation,b.separation)<1.3 ||
            std::min(gap,ms-gap)>2 || std::abs(a.residual-b.residual)>step) continue;
        ++hits;
        std::cout<<"Candidate PRN "<<r+1<<"   offsets "<<a.residual<<"/"<<b.residual
                 <<" Hz   lags "<<a.lag<<"/"<<b.lag<<" samples   peak/mean "<<a.ratio<<"/"<<b.ratio
                 <<"   peak/next "<<a.separation<<"/"<<b.separation<<"\n";
    }
    if (hits==0) std::cout<<"No PRN passed the two-block screen. This cannot rule out GPS reception.\n";
    else std::cout<<"A repeated peak needs tracking and further checks before claiming reception.\n";
}
}

int main(int argc,char **argv) try {
    if (argc!=5) throw std::runtime_error("Use the Python ZIP launcher.");
    const size_t n=std::stoull(argv[2]);
    if (n<probe::slice || n>(1u<<24) || n%probe::slice) throw std::runtime_error("Invalid input size");
    auto x=probe::read(argv[1],n);
    auto lo=std::stod(argv[3]);
    probe::spectral(x,lo);
    if (std::string(argv[4])=="gps") probe::gps(x,lo);
    return 0;
} catch(const std::exception &e) {
    std::cerr<<e.what()<<"\n";
    return 1;
}
