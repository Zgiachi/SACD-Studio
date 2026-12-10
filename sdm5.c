/*
 * 5th-Order CRFB Noise-Shaping Sigma-Delta Modulator for DSD64 (2.8224 MHz).
 * Uses stable 5th-order NTF with 2 resonator pairs pushing quantization noise
 * above the 24 kHz audio band, plus state-stability clamping for 0 dBFS safety.
 * Outputs packed MSB-first 1-bit DSD bytes.
 */

#include <stdint.h>
#include <stddef.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif

typedef struct {
    double s1, s2, s3, s4, s5;
    uint32_t rng;
} sdm5_state_t;

EXPORT void sdm5_init(sdm5_state_t *st, uint32_t seed) {
    st->s1 = st->s2 = st->s3 = st->s4 = st->s5 = 0.0;
    st->rng = seed ? seed : 0x12345678u;
}

static inline double next_tpdf(uint32_t *rng) {
    uint32_t x = *rng;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    double r1 = (double)(x & 0xFFFFu) * (1.0 / 65536.0);
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    double r2 = (double)(x & 0xFFFFu) * (1.0 / 65536.0);
    *rng = x;
    return (r1 - r2) * 0.0008;
}

/*
 * Modulate `n_samples` (must be a multiple of 8) float64 samples in `in`
 * into `n_samples / 8` MSB-first DSD bytes in `out`.
 */
EXPORT void sdm5_modulate(sdm5_state_t *st, const double *in, uint8_t *out, size_t n_samples) {
    /* 5th-order CRFB coefficients (OSR=64, H_inf ~ 1.5, Lee-stable) */
    const double c1 = 0.000816;
    const double c2 = 0.00912;
    const double c3 = 0.0558;
    const double c4 = 0.218;
    const double c5 = 0.595;
    const double g1 = 0.00066;   /* Resonator pair 1 (~11 kHz notch) */
    const double g2 = 0.00215;   /* Resonator pair 2 (~20 kHz notch) */

    double s1 = st->s1, s2 = st->s2, s3 = st->s3, s4 = st->s4, s5 = st->s5;
    uint32_t rng = st->rng;

    size_t n_bytes = n_samples >> 3;
    size_t idx = 0;

    for (size_t b = 0; b < n_bytes; ++b) {
        uint8_t byte = 0;
        for (int bit = 7; bit >= 0; --bit) {
            double x = in[idx++];
            /* Scarlet Book recommends <= 50% modulation depth (-6 dB DSD) */
            if (x > 0.5) x = 0.5;
            else if (x < -0.5) x = -0.5;

            /* 1-bit quantizer with subtle TPDF dither */
            double d = next_tpdf(&rng);
            double y = (s5 + x + d >= 0.0) ? 1.0 : -1.0;
            if (y > 0.0) {
                byte |= (uint8_t)(1u << bit);
            }

            double err = x - y;

            /* 5th-order CRFB integrator chain with 2 resonator feedback pairs */
            double ns1 = s1 + c1 * err - g1 * s2;
            double ns2 = s2 + c2 * err + ns1;
            double ns3 = s3 + c3 * err + ns2 - g2 * s4;
            double ns4 = s4 + c4 * err + ns3;
            double ns5 = s5 + c5 * err + ns4;

            /* Stability guard: prevent integrator runaway on extreme transients */
            if (ns5 > 4.0 || ns5 < -4.0) {
                ns1 *= 0.5; ns2 *= 0.5; ns3 *= 0.5; ns4 *= 0.5; ns5 *= 0.5;
            }

            s1 = ns1; s2 = ns2; s3 = ns3; s4 = ns4; s5 = ns5;
        }
        out[b] = byte;
    }

    st->s1 = s1; st->s2 = s2; st->s3 = s3; st->s4 = s4; st->s5 = s5;
    st->rng = rng;
}
