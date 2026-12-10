/*
 * Multi-Order CRFB Noise-Shaping Sigma-Delta Modulator for DSD64 (2.8224 MHz).
 * Supports:
 * - Legacy API: sdm5_init / sdm5_modulate (5th-order CRFB, TPDF dither)
 * - Extended API: sdm_init / sdm_modulate_ex
 *   - order_mode:
 *       0 = 5th-Order CRFB (Standard, H_inf ~ 1.56)
 *       1 = 5th-Order Gentle Rolloff (Acoustic/Classical, H_inf ~ 1.37)
 *       2 = 7th-Order CRFB (Mastering, 3 resonator pairs, H_inf ~ 1.46)
 *   - dither_mode:
 *       0 = TPDF
 *       1 = RPDF
 *       2 = Shaped TPDF (1st-order high-pass TPDF)
 *       3 = None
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

typedef struct {
    double s[8];
    double prev_dither;
    uint32_t rng;
} sdm_state_t;

EXPORT void sdm5_init(sdm5_state_t *st, uint32_t seed) {
    st->s1 = st->s2 = st->s3 = st->s4 = st->s5 = 0.0;
    st->rng = seed ? seed : 0x12345678u;
}

EXPORT void sdm_init(sdm_state_t *st, uint32_t seed) {
    for (int i = 0; i < 8; ++i) {
        st->s[i] = 0.0;
    }
    st->prev_dither = 0.0;
    st->rng = seed ? seed : 0x12345678u;
}

static inline uint32_t xorshift32(uint32_t *rng) {
    uint32_t x = *rng;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *rng = x;
    return x;
}

static inline double next_tpdf(uint32_t *rng) {
    double r1 = (double)(xorshift32(rng) & 0xFFFFu) * (1.0 / 65536.0);
    double r2 = (double)(xorshift32(rng) & 0xFFFFu) * (1.0 / 65536.0);
    return (r1 - r2) * 0.0008;
}

static inline double next_dither(uint32_t *rng, double *prev_dither, int dither_mode) {
    if (dither_mode == 3) {
        return 0.0;
    }
    if (dither_mode == 1) {
        double r1 = (double)(xorshift32(rng) & 0xFFFFu) * (1.0 / 65536.0);
        return (r1 - 0.5) * 0.0012;
    }
    double tpdf = next_tpdf(rng);
    if (dither_mode == 2) {
        double shaped = (tpdf - *prev_dither) * 0.7;
        *prev_dither = tpdf;
        return shaped;
    }
    return tpdf;
}

/*
 * Legacy 5th-order CRFB API (preserved for backward compatibility).
 */
EXPORT void sdm5_modulate(sdm5_state_t *st, const double *in, uint8_t *out, size_t n_samples) {
    const double c1 = 0.000816;
    const double c2 = 0.00912;
    const double c3 = 0.0558;
    const double c4 = 0.218;
    const double c5 = 0.595;
    const double g1 = 0.00066;
    const double g2 = 0.00215;

    double s1 = st->s1, s2 = st->s2, s3 = st->s3, s4 = st->s4, s5 = st->s5;
    uint32_t rng = st->rng;

    size_t n_bytes = n_samples >> 3;
    size_t idx = 0;

    for (size_t b = 0; b < n_bytes; ++b) {
        uint8_t byte = 0;
        for (int bit = 7; bit >= 0; --bit) {
            double x = in[idx++];
            if (x > 0.5) x = 0.5;
            else if (x < -0.5) x = -0.5;

            double d = next_tpdf(&rng);
            double y = (s5 + x + d >= 0.0) ? 1.0 : -1.0;
            if (y > 0.0) {
                byte |= (uint8_t)(1u << bit);
            }

            double err = x - y;

            double ns1 = s1 + c1 * err - g1 * s2;
            double ns2 = s2 + c2 * err + ns1;
            double ns3 = s3 + c3 * err + ns2 - g2 * s4;
            double ns4 = s4 + c4 * err + ns3;
            double ns5 = s5 + c5 * err + ns4;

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

/*
 * Extended multi-order CRFB API.
 * Modulates `n_samples` (multiple of 8) float64 samples into `n_samples / 8` MSB-first DSD bytes.
 */
EXPORT void sdm_modulate_ex(
    sdm_state_t *st,
    const double *in,
    uint8_t *out,
    size_t n_samples,
    int order_mode,
    int dither_mode
) {
    size_t n_bytes = n_samples >> 3;
    size_t idx = 0;
    uint32_t rng = st->rng;
    double prev_d = st->prev_dither;

    if (order_mode == 2) {
        /* 7th-Order CRFB (OSR=64, 3 resonator pairs @ ~6.8 / 15.2 / 21.0 kHz, H_inf ~ 1.464) */
        const double c1 = 0.00000281;
        const double c2 = 0.00006558;
        const double c3 = 0.00083172;
        const double c4 = 0.00674954;
        const double c5 = 0.04109238;
        const double c6 = 0.17595635;
        const double c7 = 0.53399579;
        const double g1 = 0.00022916;
        const double g2 = 0.00114501;
        const double g3 = 0.00218555;

        double s0 = st->s[0], s1 = st->s[1], s2 = st->s[2], s3 = st->s[3];
        double s4 = st->s[4], s5 = st->s[5], s6 = st->s[6];

        for (size_t b = 0; b < n_bytes; ++b) {
            uint8_t byte = 0;
            for (int bit = 7; bit >= 0; --bit) {
                double x = in[idx++];
                if (x > 0.5) x = 0.5;
                else if (x < -0.5) x = -0.5;

                double d = next_dither(&rng, &prev_d, dither_mode);
                double y = (s6 + x + d >= 0.0) ? 1.0 : -1.0;
                if (y > 0.0) {
                    byte |= (uint8_t)(1u << bit);
                }

                double err = x - y;

                double ns0 = s0 + c1 * err;
                double ns1 = s1 + c2 * err + ns0 - g1 * s2;
                double ns2 = s2 + c3 * err + ns1;
                double ns3 = s3 + c4 * err + ns2 - g2 * s4;
                double ns4 = s4 + c5 * err + ns3;
                double ns5 = s5 + c6 * err + ns4 - g3 * s6;
                double ns6 = s6 + c7 * err + ns5;

                if (ns6 > 3.5 || ns6 < -3.5) {
                    ns0 *= 0.5; ns1 *= 0.5; ns2 *= 0.5; ns3 *= 0.5;
                    ns4 *= 0.5; ns5 *= 0.5; ns6 *= 0.5;
                }

                s0 = ns0; s1 = ns1; s2 = ns2; s3 = ns3;
                s4 = ns4; s5 = ns5; s6 = ns6;
            }
            out[b] = byte;
        }

        st->s[0] = s0; st->s[1] = s1; st->s[2] = s2; st->s[3] = s3;
        st->s[4] = s4; st->s[5] = s5; st->s[6] = s6;
    } else {
        /* 5th-Order CRFB: Standard (mode 0) or Gentle Rolloff (mode 1, H_inf ~ 1.370) */
        const int gentle = (order_mode == 1);
        const double c1 = gentle ? 0.0001940 : 0.000816;
        const double c2 = gentle ? 0.0030694 : 0.00912;
        const double c3 = gentle ? 0.0241873 : 0.0558;
        const double c4 = gentle ? 0.1319137 : 0.218;
        const double c5 = gentle ? 0.4682345 : 0.595;
        const double g1 = gentle ? 0.0005464 : 0.00066;
        const double g2 = gentle ? 0.0018845 : 0.00215;
        const double clamp_lim = gentle ? 3.5 : 4.0;

        double s1 = st->s[0], s2 = st->s[1], s3 = st->s[2], s4 = st->s[3], s5 = st->s[4];

        for (size_t b = 0; b < n_bytes; ++b) {
            uint8_t byte = 0;
            for (int bit = 7; bit >= 0; --bit) {
                double x = in[idx++];
                if (x > 0.5) x = 0.5;
                else if (x < -0.5) x = -0.5;

                double d = next_dither(&rng, &prev_d, dither_mode);
                double y = (s5 + x + d >= 0.0) ? 1.0 : -1.0;
                if (y > 0.0) {
                    byte |= (uint8_t)(1u << bit);
                }

                double err = x - y;

                double ns1 = s1 + c1 * err - g1 * s2;
                double ns2 = s2 + c2 * err + ns1;
                double ns3 = s3 + c3 * err + ns2 - g2 * s4;
                double ns4 = s4 + c4 * err + ns3;
                double ns5 = s5 + c5 * err + ns4;

                if (ns5 > clamp_lim || ns5 < -clamp_lim) {
                    ns1 *= 0.5; ns2 *= 0.5; ns3 *= 0.5; ns4 *= 0.5; ns5 *= 0.5;
                }

                s1 = ns1; s2 = ns2; s3 = ns3; s4 = ns4; s5 = ns5;
            }
            out[b] = byte;
        }

        st->s[0] = s1; st->s[1] = s2; st->s[2] = s3; st->s[3] = s4; st->s[4] = s5;
    }

    st->prev_dither = prev_d;
    st->rng = rng;
}
