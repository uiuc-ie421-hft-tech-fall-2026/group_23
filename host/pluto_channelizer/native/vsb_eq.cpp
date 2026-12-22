// Adaptive 8-VSB equalizer: fractionally spaced complex FFE + real DFE, LMS per symbol.
// Built on first use by pluto_channelizer/native/__init__.py (g++ -O3 -shared).
#include <cmath>
#include <complex>
#include <cstdint>
#include <vector>

using cd = std::complex<double>;

static inline double slice8(double z) {
    double d = 2.0 * std::floor(z / 2.0) + 1.0;          // nearest odd integer
    if (d > 7.0) d = 7.0;
    if (d < -7.0) d = -7.0;
    return d;
}

extern "C" {

// u: 2 samples per symbol (interleaved re,im), symbol j's centre at u[2j + off].
// known[j] != 0: symbol j is known (value known_val[j]); used for training always.
// Warm-up: passes-1 passes over the first train_len symbols (the first one blind, using
// reduced-constellation errors), so the taps match the channel at the start. Then one pass
// over everything, decision-directed, falling back to blind errors while the running mean
// squared error says lock is lost (> lost_mse), so a fade can't leave it stuck.
// Outputs: z (soft), d (decisions), final taps wf (2*nf doubles), wb (nb doubles).
// Returns the number of symbols processed.
int64_t vsb_equalize(const double* u, int64_t n_u, int64_t n_sym, int64_t off,
                     const uint8_t* known, const double* known_val,
                     int32_t nf, int32_t centre, int32_t nb,
                     double mu_f, double mu_b, int64_t train_len, int32_t passes, double lost_mse,
                     double* z_out, double* d_out, double* wf_out, double* wb_out,
                     const double* wf_init, const double* wb_init, int64_t start, double known_boost,
                     double guard) {
    // guard > 0: when |z - decision| > guard the decision is unreliable, so feed back the clipped
    // soft value instead and skip the LMS update (limits decision-error propagation).
    std::vector<cd> wf(nf, cd(0, 0));
    std::vector<double> wb(nb, 0.0);
    wf[centre] = cd(1.0, 0.0);
    if (wf_init) for (int k = 0; k < nf; ++k) wf[k] = cd(wf_init[2 * k], wf_init[2 * k + 1]);
    if (wb_init) for (int m = 0; m < nb; ++m) wb[m] = wb_init[m];
    std::vector<double> hist(nb, 0.0);                   // past decisions, hist[0] = most recent
    const double R = 21.0 / 4.0;                         // E[s^2]/E|s| for 8 levels (RCA)
    // normalise input power to the 8-VSB symbol power (21) + pilot
    double p = 0;
    int64_t np = 0;
    for (int64_t i = 0; i < n_u && i < 2000000; ++i) { p += u[2 * i] * u[2 * i] + u[2 * i + 1] * u[2 * i + 1]; ++np; }
    double g = wf_init ? 1.0 : std::sqrt(21.0 / (p / std::max<int64_t>(np, 1) + 1e-30));
    for (int pass = 0; pass < passes; ++pass) {
        bool last = pass == passes - 1;
        int64_t end = last ? n_sym : std::min<int64_t>(n_sym, train_len);
        std::fill(hist.begin(), hist.end(), 0.0);
        double ema = 1.0;
        for (int64_t j = last ? start : 0; j < end; ++j) {
            int64_t base = 2 * j + off - centre;
            if (base < 0 || base + nf > n_u) { if (last) { z_out[j] = 0; d_out[j] = 0; } continue; }
            cd y(0, 0);
            const double* v = u + 2 * base;
            for (int k = 0; k < nf; ++k) y += wf[k] * cd(v[2 * k] * g, v[2 * k + 1] * g);
            double fb = 0;
            for (int m = 0; m < nb; ++m) fb += wb[m] * hist[m];
            double zr = y.real() - fb;
            double d, e;
            if (known[j]) { d = known_val[j]; e = d - zr; }
            else {
                d = slice8(zr);
                bool blind = (pass == 0 && !last) || (last && ema > lost_mse);
                e = blind ? ((zr >= 0 ? R : -R) - zr) : (d - zr);
                ema += 1e-3 * ((d - zr) * (d - zr) - ema);
            }
            double mf = known[j] ? known_boost * mu_f : mu_f;
            double mb = known[j] ? known_boost * mu_b : mu_b;
            double fbv = d;
            if (!known[j] && guard > 0 && std::fabs(e) > guard) {
                mf = 0; mb = 0;
                fbv = zr > 7.0 ? 7.0 : (zr < -7.0 ? -7.0 : zr);
            }
            for (int k = 0; k < nf; ++k) wf[k] += mf * e * std::conj(cd(v[2 * k] * g, v[2 * k + 1] * g));
            for (int m = 0; m < nb; ++m) wb[m] -= mb * e * hist[m];
            for (int m = nb - 1; m > 0; --m) hist[m] = hist[m - 1];
            if (nb) hist[0] = fbv;
            if (last) { z_out[j] = zr; d_out[j] = d; }
        }
    }
    for (int k = 0; k < nf; ++k) { wf_out[2 * k] = wf[k].real(); wf_out[2 * k + 1] = wf[k].imag(); }
    for (int m = 0; m < nb; ++m) wb_out[m] = wb[m];
    return n_sym;
}

}
