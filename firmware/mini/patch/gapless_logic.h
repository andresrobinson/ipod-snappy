/* Shared pure-C logic and large-library cap definitions for Snappy on iPod Mini 2G.
 * Included directly by patch/gapless.c (ARM firmware) AND host unit tests so host tests
 * execute the exact same compiled C functions that ship in the firmware image.
 */
#ifndef GAPLESS_LOGIC_H
#define GAPLESS_LOGIC_H

#include <stdint.h>

/* B08: Raised large-library caps (heap-allocated on demand via STOCK_MALLOC; 0 B static .bss).
 * Supports up to 16,383 tracks, 4,096 albums, and 2,048 distinct album-artist strings.
 */
#define SNAPPY_LOUD_ALBUM_SLOTS   4096u
#define SNAPPY_LOUD_TID_SLOTS     16384u
#define SNAPPY_AART_MAX_STRS      2048u
#define SNAPPY_AART_POOL_CAP      32768u
#define SNAPPY_BROWSE_DEDUP_SLOTS 8192u
#define SNAPPY_BROWSE_MAX_ITEMS   4096u

static inline uint16_t snappy_fold_u16_ci(uint16_t c) {
    if (c >= (uint16_t)'A' && c <= (uint16_t)'Z') {
        return (uint16_t)(c + 32u);
    }
    if (c >= 0x00c0u && c <= 0x00deu && c != 0x00d7u) {
        return (uint16_t)(c + 32u);
    }
    return c;
}

/* B11: AAC Seek stores the packet counter before Decode pre-increments it.
 * Its 1024-sample grid already has the natural decode loop's priming origin.
 * Keep zero-target restarts at zero even if the codec counter is stale. */
static inline uint64_t gapless_aac_seek_bytes(uint32_t target_ms, uint32_t frame,
                                              uint32_t bytes_per_sample) {
    return target_ms == 0u ? 0ull : (uint64_t)frame * 1024ull * bytes_per_sample;
}

/* Accept the codec coordinate only within two AAC frames of target samples, excluding pregap.
 * Subtract the smaller unsigned value to avoid overflow in the distance. */
static inline int gapless_b11_use_frame(uint32_t vtable, uint32_t frame_samples,
                                       uint32_t target_ms, uint64_t ref_bytes,
                                       uint64_t new_bytes, uint32_t bps) {
    uint64_t distance = new_bytes >= ref_bytes ? new_bytes - ref_bytes : ref_bytes - new_bytes;
    return vtable == 0x2398cu && frame_samples == 1024u && target_ms != 0u &&
           distance <= 2048ull * bps;
}

/* B04: 64-bit byte-offset calculation for gapless track end (> 6.21h @ 48 kHz safe). */
static inline uint64_t gapless_calc_end_bytes(uint32_t eff_pregap, uint32_t samplecount,
                                              uint32_t bytes_per_sample) {
    return ((uint64_t)eff_pregap + (uint64_t)samplecount) * (uint64_t)bytes_per_sample;
}

/* B03: Clear crossfade pending state on track EOF whenever the ending track did not
 * capture a new crossfade tail (prevents < 2s Track B from carrying Track A's tail into Track C).
 */
static inline int xfade_should_clear_on_eof(int user_interrupted, int xfade_capturing) {
    return (user_interrupted || !xfade_capturing) ? 1 : 0;
}

/* B05: Detect mixed-codec / slot-size change while seamless gapless is active so
 * TPCMQUEUE is drained before DMA reset and any captured crossfade tail is cleared.
 */
static inline int pcmq_reinit_needs_drain(uint8_t seamless_active, uint32_t slot_bytes,
                                          uint32_t last_slot_bytes) {
    return (seamless_active != 0u && slot_bytes != last_slot_bytes) ? 1 : 0;
}

/* B07: Album dedup hash — splits same-name non-compilation albums by (album, album_artist)
 * even when aart_id == 0 (falls back to track artist), while keeping compilations merged.
 */
static inline uint64_t browse_hash_album_row(const uint16_t *alb, uint32_t alb_len,
                                             const uint16_t *artist, uint32_t artist_len,
                                             uint16_t aart_id, int is_comp, int top_albums) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (uint32_t i = 0u; i < alb_len; i++) {
        uint16_t c = snappy_fold_u16_ci(alb[i]);
        h ^= (uint64_t)(c & 0xffu);
        h *= 0x100000001b3ULL;
        h ^= (uint64_t)(c >> 8);
        h *= 0x100000001b3ULL;
    }
    if (top_albums && !is_comp) {
        if (aart_id != 0u) {
            h ^= ((uint64_t)aart_id * 0x9e3779b97f4a7c15ULL);
            h *= 0x100000001b3ULL;
        } else if (artist != (const uint16_t *)0 && artist_len > 0u) {
            uint32_t a0 = 0u;
            while (a0 < artist_len && artist[a0] <= 0x20u) a0++;
            uint32_t a1 = artist_len;
            while (a1 > a0 && artist[a1 - 1u] <= 0x20u) a1--;
            if (a1 > a0) {
                h ^= 0x5a5a5a5a5a5a5a5aULL;
                h *= 0x100000001b3ULL;
                for (uint32_t i = a0; i < a1; i++) {
                    uint16_t c = snappy_fold_u16_ci(artist[i]);
                    h ^= (uint64_t)(c & 0xffu);
                    h *= 0x100000001b3ULL;
                    h ^= (uint64_t)(c >> 8);
                    h *= 0x100000001b3ULL;
                }
            }
        }
    }
    if (h == 0ULL) h = 1ULL;
    return h;
}

/* B09: Bounded poll for ARC USB controller registers (ENDPTFLUSH / ENDPTSTAT / ENDPTPRIME).
 * Returns 1 if *reg cleared to 0 within timeout_us, or 0 if it timed out (give-up).
 * Uses wrap-safe unsigned subtraction against the 1 MHz PP5020_USEC_TIMER. */
static inline uint32_t snappy_usb_wait_zero_bounded(
        const volatile uint32_t *reg,
        const volatile uint32_t *usec_timer,
        uint32_t timeout_us,
        uint32_t *out_elapsed_us) {
    uint32_t t0 = *usec_timer;
    while (*reg != 0u) {
        uint32_t dt = *usec_timer - t0;
        if (dt >= timeout_us) {
            if (out_elapsed_us) *out_elapsed_us = dt;
            return 0u;
        }
    }
    if (out_elapsed_us) *out_elapsed_us = *usec_timer - t0;
    return 1u;
}

/* B09: Bounded replacement for stock 0x110330 (USB Bus Reset full-endpoint flush).
 * Identical hardware register sequence to stock 0x110330..0x1103bc, except each of
 * the 4 spin loops (ENDPTFLUSH, inner ENDPTFLUSH, outer ENDPTSTAT retry, ENDPTPRIME)
 * is bounded to timeout_us (10 ms) with a clean give-up fallback.
 * Returns number of timed-out waits (0 = normal clean reset). */
static inline uint32_t snappy_usb_bus_reset_flush_regs(
        volatile uint32_t *reg_devaddr,
        volatile uint32_t *reg_setupstat,
        volatile uint32_t *reg_prime,
        volatile uint32_t *reg_flush,
        volatile uint32_t *reg_stat,
        volatile uint32_t *reg_complete,
        volatile uint32_t *reg_post,
        const volatile uint32_t *usec_timer,
        uint32_t timeout_us,
        uint32_t *out_elapsed_us) {
    uint32_t t0 = *usec_timer;
    uint32_t timeouts = 0u;

    *reg_devaddr = 0u;
    *reg_setupstat = *reg_setupstat;
    *reg_complete = *reg_complete;

    /* Loop 1 (0x110364): initial flush all endpoints */
    *reg_flush = 0xffffffffu;
    if (!snappy_usb_wait_zero_bounded(reg_flush, usec_timer, timeout_us, (uint32_t *)0)) {
        timeouts++;
    } else {
        /* Loops 2 & 3 (0x110380 & 0x110374..0x110398): retry flush while ENDPTSTAT != 0 */
        uint32_t t_outer = *usec_timer;
        while (*reg_stat != 0u) {
            if ((*usec_timer - t_outer) >= timeout_us) {
                timeouts++;
                break;
            }
            *reg_flush = 0xffffffffu;
            if (!snappy_usb_wait_zero_bounded(reg_flush, usec_timer, timeout_us, (uint32_t *)0)) {
                timeouts++;
                break;
            }
        }
    }

    /* Loop 4 (0x1103a0): wait for ENDPTPRIME == 0 */
    if (!snappy_usb_wait_zero_bounded(reg_prime, usec_timer, timeout_us, (uint32_t *)0)) {
        timeouts++;
    }

    *reg_post |= 0x40u;
    if (out_elapsed_us) *out_elapsed_us = *usec_timer - t0;
    return timeouts;
}

static inline uint32_t snappy_usb_bus_reset_flush_bounded(
        uint8_t *ctrl,
        const volatile uint32_t *usec_timer,
        uint32_t timeout_us,
        uint32_t *out_elapsed_us) {
    return snappy_usb_bus_reset_flush_regs(
        *(volatile uint32_t **)(ctrl + 0x4cu),
        *(volatile uint32_t **)(ctrl + 0x64u),
        *(volatile uint32_t **)(ctrl + 0x68u),
        *(volatile uint32_t **)(ctrl + 0x6cu),
        *(volatile uint32_t **)(ctrl + 0x70u),
        *(volatile uint32_t **)(ctrl + 0x74u),
        *(volatile uint32_t **)(ctrl + 0xa8u),
        usec_timer, timeout_us, out_elapsed_us);
}

/* B10a: Encode (mhit.filetype, mhit.samplerate) into a nonzero 8-bit tag, and provide
 * bounded open-addressed insert/lookup into fmt_sr_by_slot[SNAPPY_LOUD_TID_SLOTS].
 * Overflow behavior: insert silently stops after 256 probes (never writes out of bounds);
 * lookup returns 0 (unknown), and snappy_xfade_fmt_sr_ok() fails CLOSED (returns 0 -> crossfade OFF). */
static inline uint8_t snappy_encode_fmt_sr(uint32_t mhit_filetype, uint32_t mhit_sr_hz) {
    uint8_t fc = (mhit_filetype == 0x2041344du) ? 1u :
                 (mhit_filetype == 0x2033504du) ? 2u :
                 (mhit_filetype == 0x20564157u) ? 3u :
                 (mhit_filetype == 0x46464941u) ? 4u : 5u;
    uint8_t sc = (mhit_sr_hz == 44100u) ? 1u :
                 (mhit_sr_hz == 48000u) ? 2u :
                 (mhit_sr_hz == 32000u) ? 3u :
                 (mhit_sr_hz == 22050u) ? 4u : 5u;
    return (uint8_t)((sc << 4) | fc);
}

static inline int snappy_xfade_fmt_sr_ok(uint8_t cur_fmt_sr, uint8_t next_fmt_sr) {
    return (cur_fmt_sr != 0u && next_fmt_sr != 0u && cur_fmt_sr == next_fmt_sr) ? 1 : 0;
}

static inline int snappy_fmt_sr_insert(uint16_t *tid_lo_arr, uint16_t *alb_slot_arr,
                                       uint16_t *aart_arr, uint8_t *fmt_sr_arr,
                                       uint32_t tid, uint16_t alb_slot, uint16_t aart_id,
                                       uint8_t fmt_sr) {
    if (tid == 0u) return 0;
    uint16_t tlo = (uint16_t)(tid & 0xffffu);
    uint32_t tidx = (tid * 2654435761u) >> (32u - 14u);
    for (uint32_t p = 0u; p < 256u; p++) {
        uint32_t s = (tidx + p) & (SNAPPY_LOUD_TID_SLOTS - 1u);
        if ((alb_slot_arr[s] == 0u && aart_arr[s] == 0u && fmt_sr_arr[s] == 0u) ||
            tid_lo_arr[s] == tlo) {
            tid_lo_arr[s] = tlo;
            alb_slot_arr[s] = alb_slot;
            aart_arr[s] = aart_id;
            fmt_sr_arr[s] = fmt_sr;
            return 1;
        }
    }
    return 0; /* table full / probe cap hit: drop safely, no OOB write */
}

static inline uint8_t snappy_fmt_sr_lookup(const uint16_t *tid_lo_arr, const uint16_t *alb_slot_arr,
                                           const uint16_t *aart_arr, const uint8_t *fmt_sr_arr,
                                           uint32_t tid) {
    if (tid == 0u) return 0u;
    uint16_t tlo = (uint16_t)(tid & 0xffffu);
    uint32_t tidx = (tid * 2654435761u) >> (32u - 14u);
    for (uint32_t p = 0u; p < 256u; p++) {
        uint32_t s = (tidx + p) & (SNAPPY_LOUD_TID_SLOTS - 1u);
        uint8_t fs = fmt_sr_arr[s];
        if (alb_slot_arr[s] == 0u && aart_arr[s] == 0u && fs == 0u) return 0u;
        if (tid_lo_arr[s] == tlo) return fs;
    }
    return 0u;
}

#endif /* GAPLESS_LOGIC_H */
