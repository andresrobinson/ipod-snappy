#ifndef SNAPPY_XFADE_GUARDS_H
#define SNAPPY_XFADE_GUARDS_H

#include <stdint.h>
#ifndef XFADE_GUARD_FAILURE
#define XFADE_GUARD_FAILURE(reason,pcmq) ((void)0)
#endif

/* Integer division helper matching firmware's xfade_udiv32 (no libgcc dependency) */
static inline uint32_t xfade_guard_udiv32(uint32_t n, uint32_t d) {
    if (d == 0u) return 0u;
    uint32_t q = 0u, bit = 1u;
    while (d < 0x80000000u && d < n) { d <<= 1; bit <<= 1; }
    while (bit) {
        if (n >= d) { n -= d; q |= bit; }
        d >>= 1;
        bit >>= 1;
    }
    return q;
}

/* Compute target crossfade frames for Track A -> Track B automatic change:
 *   - User-selected Crossfade length xf_sec (2/4/6 s) is achieved in full whenever
 *     both tracks are >= 2 * xf_sec.
 *   - For a track shorter than 2 * xf_sec, clamp the fade to half the shorter track
 *     (shorter_smp / 2) and set *out_clamped = 1 so caller counts it.
 *   - Returns target fade frames (0 only if xf_sec == 0, sr == 0, or shorter_smp < 2).
 */
static inline uint32_t xfade_guard_calc_fade_frames(uint32_t len_a_smp, uint32_t len_b_smp,
                                                    uint32_t xf_sec, uint32_t sr,
                                                    int *out_clamped) {
    if (out_clamped)
        *out_clamped = 0;
    if (xf_sec == 0u || sr == 0u)
        return 0u;
    uint32_t req_smp = xf_sec * sr;
    uint32_t shorter = (len_a_smp < len_b_smp) ? len_a_smp : len_b_smp;
    if (shorter < 2u)
        return 0u;
    if (shorter < req_smp * 2u) {
        if (out_clamped)
            *out_clamped = 1;
        return shorter >> 1;
    }
    return req_smp;
}

/* PCM format eligibility: strictly 44.1 kHz or 48 kHz, 2-channel stereo, 16-bit */
static inline int xfade_guard_fmt_ok(uint32_t sr, uint8_t ch, uint8_t bits) {
    return (sr == 44100u || sr == 48000u) && ch == 2u && bits == 16u;
}

/* Overflow-safe duration (ms) -> total samples conversion (safe up to >24 h @ 48 kHz) */
static inline uint32_t xfade_guard_dur_to_samples(uint32_t dur_ms, uint32_t sr) {
    uint32_t dur_s   = xfade_guard_udiv32(dur_ms, 1000u);
    uint32_t dur_rem = dur_ms - dur_s * 1000u;
    return dur_s * sr + xfade_guard_udiv32(dur_rem * xfade_guard_udiv32(sr, 100u), 10u);
}

/* A stale database valid-frame count can start banking many seconds early.
 * When both length fields exist, require agreement within 250 ms (padding and
 * duration rounding allowance). This is an eligibility limit, not a repair of
 * the library or permission to suppress native PCM. Missing fields retain the
 * existing duration/samplecount fallback; unrepresentable counts fail closed.
 */
static inline int xfade_guard_length_metadata_ok(uint32_t dur_ms, uint32_t samples,
                                                 uint32_t sr) {
    if (samples == 0xffffffffu)
        return 0;
    if (dur_ms == 0u || samples == 0u)
        return 1;
    if (sr != 44100u && sr != 48000u)
        return 0;
    uint32_t sec = xfade_guard_udiv32(dur_ms, 1000u);
    if (sec > xfade_guard_udiv32(0xffffffffu, sr))
        return 0;
    uint32_t whole = sec * sr;
    uint32_t rem = xfade_guard_dur_to_samples(dur_ms - sec * 1000u, sr);
    if (rem > 0xffffffffu - whole)
        return 0;
    uint32_t expected = whole + rem;
    uint32_t diff = samples > expected ? samples - expected : expected - samples;
    return diff <= (sr >> 2);
}

/* Native TrackRec samplerate is an IEEE single, unlike the PCM integer rate.
 * Unknown rates are checked against either supported PCM rate here; the PCM
 * hook must then validate against the actual rate before capture can begin.
 */
static inline int xfade_guard_native_length_ok(uint32_t dur_ms, uint32_t samples,
                                               uint32_t rate_bits) {
    if (rate_bits == 0x472c4400u)
        return xfade_guard_length_metadata_ok(dur_ms, samples, 44100u);
    if (rate_bits == 0x473b8000u)
        return xfade_guard_length_metadata_ok(dur_ms, samples, 48000u);
    return xfade_guard_length_metadata_ok(dur_ms, samples, 44100u) ||
           xfade_guard_length_metadata_ok(dur_ms, samples, 48000u);
}

/* Recover a stale native count only for the canonical 2112-frame AAC cache
 * priming convention. Native duration is refreshed from the opened file before
 * the Player sends this parameter block. Keep one complete AAC packet beyond the rounded
 * duration so a short duration estimate cannot discard musical samples; do not edit TrackRec or the on-disk database.
 * Other priming/rate conventions and missing/unrepresentable fields stay stock.
 */
static inline uint32_t xfade_guard_native_aac_count(uint32_t dur_ms, uint32_t count,
                                                   uint32_t rate_bits, uint32_t pregap,
                                                   uint32_t postgap, uint32_t tail_bytes) {
    uint32_t sr = rate_bits == 0x472c4400u ? 44100u :
                  rate_bits == 0x473b8000u ? 48000u : 0u;
    if (!sr || !dur_ms || !count || count == 0xffffffffu ||
        pregap != 2112u || postgap > 4096u || !tail_bytes ||
        xfade_guard_length_metadata_ok(dur_ms, count, sr))
        return count;
    /* Avoid wrapping both the duration conversion and frame rounding. */
    if (dur_ms > xfade_guard_udiv32(0xffffffffu - 4096u, sr) * 1000u)
        return count;
    uint32_t frames = xfade_guard_dur_to_samples(dur_ms, sr);
    if (frames > 0xffffffffu - pregap - 2047u)
        return count;
    uint32_t aligned = ((frames + pregap + 1023u) & ~1023u) + 1024u;
    uint32_t corrected = aligned - pregap;
    if (corrected <= pregap + postgap)
        return count;
    return corrected;
}

/* Early-EOF / VBR duration-mismatch boundary detection during Track A tail capture.
 * Returns:
 *   0 = still in Track A
 *   1 = decoder crossed into Track B early (pos_now reset or track_gen incremented; pcm_buf holds B's 1st chunk)
 *   2 = short read (n < req) signaling EOF boundary
 */
static inline int xfade_guard_vbr_boundary(uint32_t pos_now, uint32_t pos0,
                                           uint32_t gen_now, uint32_t gen0,
                                           int n, uint32_t req) {
    if ((pos_now + 16384u) < pos0 || gen_now != gen0)
        return 1;
    if (n > 0 && (uint32_t)n < req)
        return 2;
    return 0;
}

/* Consecutive track/disc check for true in-order album playback:
 *   - Both track numbers must be > 0 (tn_a > 0 && tn_b > 0).
 *   - Same disc (cd_a == cd_b): non-wrapping tn_b == tn_a + 1.
 *   - Next disc (cd_a > 0 && non-wrapping cd_b == cd_a + 1): tn_b == 1 ONLY when
 *     Track A is the known last track of its disc (tot_tn_a > 0 && tn_a == tot_tn_a).
 */
static inline int xfade_guard_consec_track_disc(uint16_t tn_a, uint16_t tot_tn_a, uint16_t cd_a,
                                                uint16_t tn_b, uint16_t cd_b) {
    if (tn_a == 0u || tn_b == 0u)
        return 0;
    if (cd_a == cd_b)
        return ((uint32_t)tn_b == (uint32_t)tn_a + 1u) ? 1 : 0;
    if (cd_a > 0u && (uint32_t)cd_b == (uint32_t)cd_a + 1u)
        return (tn_b == 1u && tot_tn_a > 0u && tn_a == tot_tn_a) ? 1 : 0;
    return 0;
}

/* Exact album identity tuple: (album, album_artist if set else artist, compilation)
 * shared across crossfade join suppression, loudness cache lookup, and loudness scan:
 *   - Non-empty album titles must match (alb_eq != 0).
 *   - Compilation flags must match (comp_a == comp_b).
 *   - Effective artist (album_artist if set, else artist) must match (eff_art_eq != 0),
 *     both for non-compilations and for compilations.
 */
static inline int xfade_guard_album_id_eq(int alb_eq, uint32_t comp_a, uint32_t comp_b,
                                          int eff_art_eq) {
    if (!alb_eq || comp_a != comp_b)
        return 0;
    return eff_art_eq ? 1 : 0;
}

/* ---------------- SDRAM Range, Metadata Pool & Descriptor Extent Guards ----------------
 * PP5022 stock SDRAM windows: cached [0x10000000,0x14000000),
 * uncached alias [0x14000000,0x18000000).
 * Metadata guards retain the narrower data/BSS/heap range on 5G/5.5G v1.3:
 *   - 0x10000000..0x10755a00: stock osos code/rodata
 *   - 0x10760000..0x1079ffff: PATCH_RAM
 *   - 0x10800000..0x14000000: stock .data/.bss/Pixo heap (56 MiB window)
 * Verified stock object extents:
 *   - TrackRec (0x105da4):           0x110 B (272 B slab)
 *   - TrackData/tdat (0xa7200):     >=0x164 B (356 B through pool_album @ +0x138..+0x164)
 *   - String Pool (0xa71d8/0x9eff8): 0x02c B (44 B, magic 'strc' = 0x73747263)
 *   - Queue Item (0x1968c0):        >=0x024 B (36 B through +0x10 tid, +0x20 tr)
 *   - PCMQueue (0x23f8f4):           0x054 B (84 B)
 *   - PCMQueue slot desc (0x1c71c0): 28 B * alloc_slots (1..64 -> 28..1792 B)
 *   - TPCMQueue:                    >=0x0d8 B (216 B through +0x5c, +0x65, +0xc8)
 *   - AudioEngine:                  >=0x2e60 B (11,872 B through +0x2de8, +0x2e5c)
 */
#define XFADE_SDRAM_DATA_MIN        0x10800000u
#define XFADE_SDRAM_DATA_MAX        0x14000000u
#define XFADE_TR_EXTENT             0x00000110u
#define XFADE_TDAT_MIN_EXTENT       0x00000164u
#define XFADE_POOL_EXTENT           0x0000002cu
#define XFADE_POOL_MAGIC            0x73747263u
#define XFADE_POOL_MAX_COUNT        0x00200000u
#define XFADE_QITEM_MIN_EXTENT      0x00000024u
#define XFADE_PCMQ_EXTENT           0x00000054u
#define XFADE_PCMQ_SLOT_DESC_BYTES  28u
#define XFADE_TPCMQUEUE_MIN_EXTENT  0x000000d8u
#define XFADE_ENGINE_MIN_EXTENT     0x00002e60u

static inline int xfade_guard_sdram_span_ok(uint32_t addr, uint32_t byte_len, uint32_t align_mask) {
    if (byte_len == 0u)
        return 0;
    if ((addr & align_mask) != 0u)
        return 0;
    addr &= ~0x04000000u; /* cached and uncached SDRAM aliases */
    if (addr < XFADE_SDRAM_DATA_MIN || addr >= XFADE_SDRAM_DATA_MAX)
        return 0;
    if (byte_len > (XFADE_SDRAM_DATA_MAX - addr))
        return 0;
    return 1;
}

static inline const uint8_t *xfade_sdram_translate(uint32_t addr, const uint8_t *sdram_base) {
#if UINTPTR_MAX == 0xffffffffu
    (void)sdram_base;
    return (const uint8_t *)(uintptr_t)addr;
#else
    return sdram_base + ((addr & ~0x04000000u) - XFADE_SDRAM_DATA_MIN);
#endif
}

/* Validate a stock String Pool (0x09f0c4 -> 0x09eff8) and 1-based offset before any call:
 *   - pool [0x2c B] in SDRAM, magic == 'strc', lock_count >= 0, 0 <= count <= 2M
 *   - off == 0 -> valid empty string (stock 0x09eff8 returns immediately)
 *   - 1 <= off <= count: idx_handle [4 B] -> idx_base [count * 8 B] in SDRAM;
 *     entry (off - 1) has byte_off >= 0, byte_len >= 0; if byte_len > 0,
 *     data_handle [4 B] -> data_base, and [data_base + byte_off, + byte_len) fits in SDRAM.
 */
static inline int xfade_guard_pool_lookup_ok_base(uint32_t pool_addr, uint32_t off,
                                                  const uint8_t *sdram_base) {
    if (!xfade_guard_sdram_span_ok(pool_addr, XFADE_POOL_EXTENT, 3u))
        return 0;
    const uint8_t *pool = xfade_sdram_translate(pool_addr, sdram_base);
    if (*(const uint32_t *)(pool + 0x00u) != XFADE_POOL_MAGIC)
        return 0;
    if (*(const int32_t *)(pool + 0x24u) < 0)
        return 0;
    int32_t count_s = *(const int32_t *)(pool + 0x14u);
    if (count_s < 0 || (uint32_t)count_s > XFADE_POOL_MAX_COUNT)
        return 0;
    if (off == 0u)
        return 1;
    if ((int32_t)off <= 0 || count_s == 0 || off > (uint32_t)count_s)
        return 0;

    uint32_t idx_handle = *(const uint32_t *)(pool + 0x08u);
    if (!xfade_guard_sdram_span_ok(idx_handle, 4u, 3u))
        return 0;
    uint32_t idx_base = *(const uint32_t *)xfade_sdram_translate(idx_handle, sdram_base);
    if (!xfade_guard_sdram_span_ok(idx_base, (uint32_t)count_s * 8u, 3u))
        return 0;

    const uint8_t *entry = xfade_sdram_translate(idx_base + (off - 1u) * 8u, sdram_base);
    int32_t byte_off = *(const int32_t *)(entry + 0u);
    int32_t byte_len = *(const int32_t *)(entry + 4u);
    if (byte_off < 0 || byte_len < 0)
        return 0;
    if (byte_len == 0)
        return 1;

    uint32_t data_handle = *(const uint32_t *)(pool + 0x10u);
    if (!xfade_guard_sdram_span_ok(data_handle, 4u, 3u))
        return 0;
    uint32_t data_base = *(const uint32_t *)xfade_sdram_translate(data_handle, sdram_base);
    data_base &= ~0x04000000u; /* validate offsets in the canonical cached window */
    if (data_base < XFADE_SDRAM_DATA_MIN || data_base >= XFADE_SDRAM_DATA_MAX)
        return 0;
    if ((uint32_t)byte_off > (XFADE_SDRAM_DATA_MAX - data_base))
        return 0;
    return xfade_guard_sdram_span_ok(data_base + (uint32_t)byte_off, (uint32_t)byte_len, 0u);
}

/* Validate TrackRec (0x110 B), tdat (>=0x164 B), pool_artist (aa_off & art_off), and pool_album (alb_off). */
static inline int xfade_guard_tr_meta_ok_base(uint32_t tr_addr, const uint8_t *sdram_base) {
    if (!xfade_guard_sdram_span_ok(tr_addr, XFADE_TR_EXTENT, 3u))
        return 0;
    const uint8_t *tr = xfade_sdram_translate(tr_addr, sdram_base);
    uint32_t tdat_addr = *(const uint32_t *)(tr + 0x00u);
    if (!xfade_guard_sdram_span_ok(tdat_addr, XFADE_TDAT_MIN_EXTENT, 3u))
        return 0;
    uint32_t art_off = *(const uint32_t *)(tr + 0x2cu);
    uint32_t aa_off  = *(const uint32_t *)(tr + 0x30u);
    uint32_t alb_off = *(const uint32_t *)(tr + 0x34u);
    if (!xfade_guard_pool_lookup_ok_base(tdat_addr + 0xe0u, aa_off, sdram_base))
        return 0;
    if (!xfade_guard_pool_lookup_ok_base(tdat_addr + 0xe0u, art_off, sdram_base))
        return 0;
    if (!xfade_guard_pool_lookup_ok_base(tdat_addr + 0x138u, alb_off, sdram_base))
        return 0;
    return 1;
}

/* Validate PCMQueue (0x54 B), slot counts (0 < nslots <= alloc_slots <= 64), indices (< nslots),
 * and descriptor table extent (sbase [alloc_slots * 28 B] in SDRAM) before indexing sbase.
 */
static inline int xfade_guard_pcmq_desc_check_base(uint32_t pcmq_addr,
                                                uint32_t *out_sbase_addr,
                                                uint32_t *out_nslots,
                                                uint32_t *out_idx4,
                                                const uint8_t *sdram_base, int reclaim_only) {
    if (!xfade_guard_sdram_span_ok(pcmq_addr, XFADE_PCMQ_EXTENT, 3u))
        return (XFADE_GUARD_FAILURE(1u,pcmq_addr), 0);
    const uint8_t *pcmq = xfade_sdram_translate(pcmq_addr, sdram_base);
    uint32_t idx1        = *(const volatile uint32_t *)(pcmq + 0x04u);
    uint32_t idx4        = *(const volatile uint32_t *)(pcmq + 0x10u);
    uint32_t nslots      = *(const volatile uint32_t *)(pcmq + 0x1cu);
    uint32_t sbase_addr  = *(const volatile uint32_t *)(pcmq + 0x30u);
    uint32_t alloc_slots = *(const volatile uint32_t *)(pcmq + 0x34u);
    if (nslots == 0u || nslots > 64u)
        return (XFADE_GUARD_FAILURE(2u,pcmq_addr), 0);
    if (alloc_slots < nslots || alloc_slots > 64u)
        return (XFADE_GUARD_FAILURE(3u,pcmq_addr), 0);
    /* Stock publishes ++cursor before its modulo store (0x732c30..34).
     * Reclaim never dereferences idx4; idx1==nslots must be deferred below.
     * Every consumer that indexes idx4 retains the strict check. */
    if (idx1 > nslots || idx4 > nslots ||
        (!reclaim_only && (idx1 == nslots || idx4 == nslots)))
        return (XFADE_GUARD_FAILURE(4u,pcmq_addr), 0);
    if (!xfade_guard_sdram_span_ok(sbase_addr, alloc_slots * XFADE_PCMQ_SLOT_DESC_BYTES, 3u))
        return (XFADE_GUARD_FAILURE(5u,pcmq_addr), 0);
    if (out_sbase_addr) *out_sbase_addr = sbase_addr;
    if (out_nslots)     *out_nslots = nslots;
    if (out_idx4)       *out_idx4 = idx4;
    return 1;
}


static inline int xfade_guard_pcmq_desc_ok_base(uint32_t pcmq_addr,
        uint32_t *out_sbase_addr, uint32_t *out_nslots, uint32_t *out_idx4,
        const uint8_t *sdram_base) {
    return xfade_guard_pcmq_desc_check_base(pcmq_addr, out_sbase_addr,
        out_nslots, out_idx4, sdram_base, 0);
}


/* Combined join bounds gate: validates Track A metadata, Track B metadata, and (when non-zero)
 * PCMQueue descriptor extents; on any bad value increments *io_bounds_errors and returns 0
 * (caller skips crossfade for that join without dereferencing).
 */
static inline int xfade_guard_join_bounds_ok_base(uint32_t tr_a_addr, uint32_t tr_b_addr,
                                                  uint32_t pcmq_addr, const uint8_t *sdram_base,
                                                  uint32_t *io_bounds_errors) {
    if (!xfade_guard_tr_meta_ok_base(tr_a_addr, sdram_base) ||
        !xfade_guard_tr_meta_ok_base(tr_b_addr, sdram_base) ||
        (pcmq_addr != 0u &&
         !xfade_guard_pcmq_desc_ok_base(pcmq_addr, (uint32_t *)0, (uint32_t *)0, (uint32_t *)0, sdram_base))) {
        if (io_bounds_errors)
            (*io_bounds_errors)++;
        return (XFADE_GUARD_FAILURE(29u,pcmq_addr), 0);
    }
    return 1;
}

#define xfade_guard_pool_lookup_ok(pool_addr, off) \
    xfade_guard_pool_lookup_ok_base((pool_addr), (off), (const uint8_t *)XFADE_SDRAM_DATA_MIN)
#define xfade_guard_tr_meta_ok(tr_addr) \
    xfade_guard_tr_meta_ok_base((tr_addr), (const uint8_t *)XFADE_SDRAM_DATA_MIN)
#define xfade_guard_pcmq_desc_ok(pcmq_addr, out_sb, out_ns, out_i4) \
    xfade_guard_pcmq_desc_ok_base((pcmq_addr), (out_sb), (out_ns), (out_i4), (const uint8_t *)XFADE_SDRAM_DATA_MIN)

/* ---------------- Session Allocation-Failure Guards (Zero IRAM Writes) ---------------- */
#define XFADE_STOCK_PCMQ_BYTES  0x00040000u
#define XFADE_BIG_PCMQ_BYTES    0x00140000u

static inline uint8_t *xfade_sdram_translate_mut(uint32_t addr, uint8_t *sdram_base) {
#if UINTPTR_MAX == 0xffffffffu
    (void)sdram_base;
    return (uint8_t *)(uintptr_t)addr;
#else
    return sdram_base + ((addr & ~0x04000000u) - XFADE_SDRAM_DATA_MIN);
#endif
}

/* Apply PCMQueue 1,310,720 B buffer allocation outcome without ever writing executable IRAM:
 *   - Stock PCMQueue::Init (0x1c713c) has already initialized pcmq to stock 0x40000 state.
 *   - On valid SDRAM span [raw_alloc_addr, + XFADE_BIG_PCMQ_BYTES + 16): binds 16-byte-aligned
 *     buffer to pcmq (+0x38, +0x3c, +0x44..+0x50 = 0x140000) and returns 1.
 *   - On failure: leaves stock 0x40000 pcmq fields untouched, latches *io_session_disabled = 1
 *     for the session, increments *io_alloc_errors, and returns 0.
 */
static inline int xfade_guard_pcmq_apply_alloc_base(uint32_t pcmq_addr,
                                                    uint32_t raw_alloc_addr,
                                                    uint8_t *sdram_base,
                                                    uint8_t *io_session_disabled,
                                                    uint32_t *io_alloc_errors) {
    if (!xfade_guard_sdram_span_ok(pcmq_addr, XFADE_PCMQ_EXTENT, 3u) ||
        !xfade_guard_sdram_span_ok(raw_alloc_addr, XFADE_BIG_PCMQ_BYTES + 16u, 3u)) {
        if (io_session_disabled)
            *io_session_disabled = 1u;
        if (io_alloc_errors)
            (*io_alloc_errors)++;
        return 0;
    }
    uint8_t *pcmq = xfade_sdram_translate_mut(pcmq_addr, sdram_base);
    uint32_t aligned = (raw_alloc_addr + 15u) & ~15u;
    *(uint32_t *)(pcmq + 0x38u) = aligned;
    *(uint32_t *)(pcmq + 0x3cu) = aligned;
    *(uint32_t *)(pcmq + 0x44u) = XFADE_BIG_PCMQ_BYTES;
    *(uint32_t *)(pcmq + 0x48u) = XFADE_BIG_PCMQ_BYTES;
    *(uint32_t *)(pcmq + 0x4cu) = XFADE_BIG_PCMQ_BYTES;
    *(uint32_t *)(pcmq + 0x50u) = XFADE_BIG_PCMQ_BYTES;
    return 1;
}

/* Validate crossfade ring+scratch heap allocation; on failure disable crossfade for the
 * entire session and count in *io_alloc_errors, leaving stock code/playback untouched.
 */
static inline int xfade_guard_stream_alloc_ok(uint32_t alloc_addr, uint32_t need_bytes,
                                              uint8_t *io_session_disabled,
                                              uint32_t *io_alloc_errors) {
    if (!xfade_guard_sdram_span_ok(alloc_addr, need_bytes, 3u)) {
        if (io_session_disabled)
            *io_session_disabled = 1u;
        if (io_alloc_errors)
            (*io_alloc_errors)++;
        return 0;
    }
    return 1;
}

/* Exact wrap-modulus byte delta matching patched GetPlayPositionSamples (0x7338e4..0x733900):
 * uses dynamic (buf_end - buf_start) from 0x14937140..0x14937144 (0x40000 stock, 0x140000 big).
 */
static inline uint32_t xfade_guard_play_pos_delta_bytes(uint32_t read_ptr, uint32_t write_ptr,
                                                        uint32_t buf_start, uint32_t buf_end) {
    uint32_t wrap_mod = buf_end - buf_start;
    uint32_t diff = write_ptr - read_ptr;
    return (read_ptr >= write_ptr) ? (diff + wrap_mod) : diff;
}

#define xfade_guard_pcmq_apply_alloc(pcmq_addr, raw_addr, sess_dis, alloc_err) \
    xfade_guard_pcmq_apply_alloc_base((pcmq_addr), (raw_addr), (uint8_t *)XFADE_SDRAM_DATA_MIN, (sess_dis), (alloc_err))

/* ---------------- Shared VID-15 Sliding-Window Capture & Mix Engine ----------------
 * Compiled identically into patch/snappy.c and tools/test_host_vid15_xfade.c.
 *
 * Guarantees for every eligible Track A -> Track B join:
 * 1. Every decoded Track A chunk is consumed once in order (never re-calling in-place
 *    post-process on the same PCMQueue slot).
 * 2. Sliding delay window of capacity cap_max = xf_smp * 4:
 *    - Stage 1 (fill): while ring_filled + in_bytes <= cap_max, incoming Track A bytes
 *      enter the ring and DMA submission is suppressed (*out_suppress_dma = 1) while
 *      upstream pre-fade hardware I2S DMA (232.2 ms) plays seamlessly.
 *    - Stage 2 (slide): once ring_filled + in_bytes > cap_max (e.g. pre-stage margin or
 *      mhit.dur_ms underestimate), the oldest (ring_filled + in_bytes - cap_max) bytes
 *      are popped from ring_rd into pcm_buf and emitted to I2S DMA as unmixed pre-fade
 *      Track A audio, while the new in_bytes enter at ring_wr. Zero samples are ever
 *      overwritten, skipped, or repeated, and I2S DMA refills to 100% before Track A EOF.
 * 3. Stage 3 (mix): on Track B's first chunk (slot 0, sample 0), mix_total = ring_filled
 *    is latched and equal-power quarter-sine crossfade mixes the exact remaining Track A
 *    tail [N_A - mix_total/4 .. N_A - 1] 1-for-1 with Track B [0 .. mix_total/4 - 1].
 */
#define XFADE_STATE_IDLE       0u
#define XFADE_STATE_CAPTURING  1u
#define XFADE_STATE_MIXING     2u
#define XFADE_STATE_FLUSHING   3u /* plain-gapless FIFO fallback when runway runs short */

#define XFADE_SCRATCH_BYTES    20480u
#define XFADE_MAX_TAIL_BYTES   (6u * 48000u * 4u) /* 1,152,000 B: 6 s @ 48 kHz 16-bit stereo */
#define XFADE_MAX_PCMQ_SLOTS   64u
#ifndef XFADE_SW_SLOT_TAG
#define XFADE_SW_SLOT_TAG      0x40000000u
#endif

/* Keep two real descriptors as the fallback scheduling margin. SW-only tags
 * represent banked memory, never audible hardware runway. Caller validates span. */
typedef struct {
    uint32_t magic;
    uint32_t mode;            /* 0=Off, 1=2s, 2=4s, 3=6s */
    uint32_t active_slots;    /* 16 when Off, 64 when On */
    uint32_t next_ok;         /* 1 if current track should fade to next, 0 if album-continuous/last */
    uint32_t captures;        /* completed tail captures */
    uint32_t mixes;           /* started crossfade mixes */
    uint32_t capture_us;      /* last tail capture + open wall time (us) */
    uint32_t captured_bytes;  /* last captured tail length (bytes) */
    uint32_t cur_dur_ms;      /* current track duration (ms) */
    uint32_t cur_sr;          /* current track sample rate (Hz) */
    uint32_t state;           /* 0=IDLE, 1=CAPTURING, 2=MIXING */
    uint32_t track_gen;       /* track open counter */
    uint32_t aborts;          /* fades aborted by data-path track/pos mismatch */
    uint32_t cur_tid;         /* current queue item track ID (cur_item+0x10) */
    uint32_t cur_pos_ms;      /* current playback position in ms */
    uint32_t repeat_mode;     /* 0=Off, 1=All, 2=One (plst+0xe4) */
    uint32_t shuffle_mode;    /* 0=Off, 1=Songs, 2=Albums */
    uint32_t reclaim_fails;   /* fail-safe trips on bounded SW-slot reclaim */
    uint32_t clamped_fades;   /* joins clamped to half shorter track (< 2x fade) */
    uint32_t fmt_mismatches;  /* joins kept on stock path due to rate/format mismatch */
    uint32_t runway_errors;   /* joins fallen back to plain gapless due to short runway */
    uint32_t bounds_errors;   /* joins skipped due to SDRAM/pool/descriptor extent error */
    uint32_t alloc_event;    /* first allocation observation, K/X page 7 */
    uint32_t alloc_errors;    /* heap allocation failures disabling crossfade for session */
#ifdef PATCH_LIVE_FB
    uint8_t last_skip_code;
    uint8_t join_attempts;
    uint8_t mixes_done;
    uint8_t declick_ramps; /* TEST-only; occupies the former padding byte */
#endif
} xfade_diag_t;

#ifdef PATCH_LIVE_FB
/* Read-only two-byte sense payload; each page is a snapshot, counters wrap. */
static inline uint16_t xfade_join_sense_page(uint8_t page, const volatile xfade_diag_t *d,
                                             uint8_t session_disabled) {
    uint8_t a = 0xc0u, q = 0xffu;
    switch (page) {
    case 16: a = 0xd0u; q = d->declick_ramps; break;
    case 2:
        a |= (d->state & 3u) | (d->active_slots >= 64u ? 4u : 0u) | (d->next_ok ? 8u : 0u);
        q = d->last_skip_code; break;
    case 3: a = (uint8_t)d->track_gen; q = d->join_attempts; break;
    case 4: a = (uint8_t)d->captures; q = (uint8_t)d->mixes; break;
    case 5: a = d->mixes_done; q = (uint8_t)d->runway_errors; break;
    case 7: a = 0; q = (uint8_t)d->alloc_event; break;
    case 6: a = (uint8_t)d->bounds_errors;
        q = (d->aborts & 15u) | ((d->fmt_mismatches & 7u) << 4) | (session_disabled ? 128u : 0u); break;
    }
    return ((uint16_t)a << 8) | q;
}
#endif

#define XFADE_HW_DMA_FLOOR_SLOTS 2u
static inline uint32_t xfade_hw_dma_slots(const volatile uint8_t *slots, uint32_t n) {
    uint32_t count = 0u;
    for (uint32_t i = 0u; i < n; i++) {
        const volatile uint8_t *sl = slots + i * 28u;
        if (sl[16] == 9u && (*(const volatile uint32_t *)(sl + 20u) & ~XFADE_SW_SLOT_TAG) != 0u)
            count++;
    }
    return count;
}

#define XFADE_IRAM_PCMQ_READ_PTR_ADDR  0x4001deccu
#define XFADE_UNCACHED_BUF_SPAN_ADDR   0x14937140u /* [0]=buf_start, [1]=buf_end */
#define XFADE_UNCACHED_AUDIO_FLAG_ADDR 0x14937338u /* byte[0]=enable, NOT playback activity */
#define XFADE_UNCACHED_CODEC_STATE_ADDR 0x14937339u /* 0 idle, 1 requested, 2 configured, 3 acknowledged */

typedef uint32_t (*xfade_lock_fn_t)(void);
typedef void (*xfade_unlock_fn_t)(uint32_t cpsr);
typedef void (*xfade_notify_fn_t)(void);

/* Bounded SW-captured slot reclamation (stock notification only after optional unlock):
 *   - Hard cap <= nslots (max 64); validates pcmq & sbase SDRAM extents before every step.
 *   - Uses optional per-step lock/unlock so IRQ/FIQ is never held masked across a loop,
 *     and NO stock function is ever called while our per-step lock is held.
 *   - Matches stock 0x732c74(pcmq, XFADE_SW_SLOT_TAG, 1) descriptor transition:
 *     state (9|7) -> 3, mask 0x40000000 -> 0, idx[1] wrap, and read_ptr (0x4001decc) wrap.
 *   - Returns 1 after bounded progress/deferred wrap; 0 on inconsistency. Never indexes a transient cursor.
 */
static inline __attribute__((always_inline)) int
xfade_guard_reclaim_sw_mode_base(uint32_t pcmq_addr,
                                    uint8_t *sdram_base,
                                    volatile uint32_t *io_read_ptr,
                                    const volatile uint32_t *buf_span,
                                    xfade_lock_fn_t lock_fn,
                                    xfade_unlock_fn_t unlock_fn,
                                    uint32_t *io_bounds_errors,
                                    xfade_notify_fn_t notify_fn, int release_owned) {
    if (!xfade_guard_sdram_span_ok(pcmq_addr, XFADE_PCMQ_EXTENT, 3u)) {
        if (pcmq_addr != 0u && io_bounds_errors)
            (*io_bounds_errors)++;
        return (XFADE_GUARD_FAILURE(6u,pcmq_addr), 0);
    }
    const uint8_t *pcmq_ro = xfade_sdram_translate(pcmq_addr, sdram_base);
    uint32_t cap_steps = *(const volatile uint32_t *)(pcmq_ro + 0x1cu);
    if (cap_steps == 0u || cap_steps > XFADE_MAX_PCMQ_SLOTS) {
        if (io_bounds_errors)
            (*io_bounds_errors)++;
        return (XFADE_GUARD_FAILURE(7u,pcmq_addr), 0);
    }
    for (uint32_t step = 0u; step < cap_steps; step++) {
        uint32_t cpsr = lock_fn ? lock_fn() : 0u;
        uint32_t sbase_addr = 0u, nslots = 0u, idx4 = 0u;
        if (!xfade_guard_pcmq_desc_check_base(pcmq_addr, &sbase_addr, &nslots, &idx4, sdram_base, 1)) {
            if (io_bounds_errors)
                (*io_bounds_errors)++;
            XFADE_GUARD_FAILURE(8u,pcmq_addr);
            if (unlock_fn) unlock_fn(cpsr);
            return 0;
        }
        uint8_t *pcmq = xfade_sdram_translate_mut(pcmq_addr, sdram_base);
        uint32_t idx1 = *(const volatile uint32_t *)(pcmq + 0x04u);
        /* A preempted stock head update owns the final modulo publication.
         * Do not index or overwrite it; the next completion/submit retries. */
        if (idx1 == nslots) {
            if (unlock_fn) unlock_fn(cpsr);
            return 1;
        }
        uint8_t *slot = xfade_sdram_translate_mut(sbase_addr + idx1 * XFADE_PCMQ_SLOT_DESC_BYTES, sdram_base);
        uint32_t cur_mask = *(const volatile uint32_t *)(slot + 0x14u);
        if ((cur_mask & XFADE_SW_SLOT_TAG) == 0u) {
            if (unlock_fn) unlock_fn(cpsr);
            return 1;
        }
        uint8_t st = *(const volatile uint8_t *)(slot + 0x10u);
        uint8_t notify = *(const volatile uint8_t *)(slot + 0x18u);
        uint32_t rem_mask = cur_mask & ~XFADE_SW_SLOT_TAG;
        if ((st != 9u && st != 7u) || (notify != 0u && !notify_fn) || rem_mask != 0u) {
            if (!release_owned || (notify != 0u && !notify_fn)) {
                XFADE_GUARD_FAILURE(9u,pcmq_addr);
                if (unlock_fn) unlock_fn(cpsr);
                return 0;
            }
            /* Fail-safe returns only OUR token. A surviving stock owner
             * retains its state, notification and FIFO head until completion.
             * With no other mask, this is our exclusively owned slot even if
             * its state byte is damaged: retire it instead of waiting forever. */
            if (rem_mask != 0u) {
                *(volatile uint32_t *)(slot + 0x14u) = rem_mask;
                if (unlock_fn) unlock_fn(cpsr);
                if (notify_fn) notify_fn();
                return 1;
            }
        }
        uint32_t slot_bytes = (*(const volatile uint32_t *)(slot + 0x04u)) & ~3u;
        /* +0x18 is stock's queue-full wake request, not another owner.
         * Commit retirement before notifying; never call stock under our lock.
         * No slot access after unlock: the decoder may reuse it immediately. */
        *(volatile uint8_t *)(slot + 0x18u) = 0u;
        *(volatile uint8_t *)(slot + 0x10u) = 3u;
        *(volatile uint32_t *)(slot + 0x14u) = 0u;
        uint32_t next_idx = idx1 + 1u;
        if (next_idx >= nslots)
            next_idx = 0u;
        *(volatile uint32_t *)(pcmq + 0x04u) = next_idx;
        if (io_read_ptr != (volatile uint32_t *)0 && buf_span != (const volatile uint32_t *)0) {
            uint32_t b_start = buf_span[0];
            uint32_t b_end   = buf_span[1];
            if (b_end > b_start) {
                uint32_t rp = *io_read_ptr + slot_bytes;
                if (rp >= b_end)
                    rp = b_start;
                *io_read_ptr = rp;
            }
        }
        if (unlock_fn) unlock_fn(cpsr);
        if ((notify != 0u || release_owned) && notify_fn) notify_fn();
    }
    /* A full ring of valid SW slots has now been reclaimed successfully. */
    return 1;
}

/* Normal retirement remains strict; emergency retirement is entered only
 * after capture has been disabled and its FIFO handed to the flush path. */
static inline __attribute__((always_inline)) int
xfade_guard_reclaim_sw_bounded_base(uint32_t pcmq_addr, uint8_t *sdram_base,
        volatile uint32_t *io_read_ptr, const volatile uint32_t *buf_span,
        xfade_lock_fn_t lock_fn, xfade_unlock_fn_t unlock_fn,
        uint32_t *io_bounds_errors, xfade_notify_fn_t notify_fn) {
    return xfade_guard_reclaim_sw_mode_base(pcmq_addr, sdram_base, io_read_ptr,
        buf_span, lock_fn, unlock_fn, io_bounds_errors, notify_fn, 0);
}

#define xfade_guard_release_sw_owned(pcmq_addr, lock_fn, unlock_fn, io_berr, notify_fn) \
    xfade_guard_reclaim_sw_mode_base((pcmq_addr), (uint8_t *)XFADE_SDRAM_DATA_MIN, \
        (volatile uint32_t *)XFADE_IRAM_PCMQ_READ_PTR_ADDR, \
        (const volatile uint32_t *)XFADE_UNCACHED_BUF_SPAN_ADDR, \
        (lock_fn), (unlock_fn), (io_berr), (notify_fn), 1)

#define xfade_guard_reclaim_sw_bounded(pcmq_addr, lock_fn, unlock_fn, io_berr, notify_fn) \
    xfade_guard_reclaim_sw_bounded_base((pcmq_addr), (uint8_t *)XFADE_SDRAM_DATA_MIN, \
                                        (volatile uint32_t *)XFADE_IRAM_PCMQ_READ_PTR_ADDR, \
                                        (const volatile uint32_t *)XFADE_UNCACHED_BUF_SPAN_ADDR, \
                                        (lock_fn), (unlock_fn), (io_berr), (notify_fn))

static const uint16_t k_xfade_sin_q15_tbl[65] = {
        0u,   804u,  1608u,  2410u,  3212u,  4011u,  4808u,  5602u,
     6393u,  7179u,  7962u,  8739u,  9512u, 10278u, 11039u, 11793u,
    12539u, 13279u, 14010u, 14732u, 15446u, 16151u, 16846u, 17530u,
    18204u, 18868u, 19519u, 20159u, 20787u, 21403u, 22005u, 22594u,
    23170u, 23731u, 24279u, 24811u, 25329u, 25832u, 26319u, 26790u,
    27245u, 27683u, 28105u, 28510u, 28898u, 29268u, 29621u, 29956u,
    30273u, 30571u, 30852u, 31113u, 31356u, 31580u, 31785u, 31971u,
    32137u, 32285u, 32412u, 32521u, 32609u, 32678u, 32728u, 32757u,
    32767u,
};

static inline uint32_t xfade_sin_q15_eval(uint32_t t_q15) {
    if (t_q15 >= 32768u) return 32767u;
    uint32_t idx = t_q15 >> 9;
    uint32_t frac = t_q15 & 511u;
    uint32_t y0 = k_xfade_sin_q15_tbl[idx];
    uint32_t y1 = k_xfade_sin_q15_tbl[idx + 1u];
    return y0 + (((y1 - y0) * frac) >> 9);
}

static inline void xfade_byte_copy(uint8_t *dst, const uint8_t *src, uint32_t n) {
    uint32_t w = n >> 2;
    uint32_t *dw = (uint32_t *)dst;
    const uint32_t *sw = (const uint32_t *)src;
    while (w--) *dw++ = *sw++;
    uint32_t r = n & 3u;
    uint8_t *db = (uint8_t *)dw;
    const uint8_t *sb = (const uint8_t *)sw;
    while (r--) *db++ = *sb++;
}

typedef struct {
    uint8_t *buf;         /* cap_max-sized ring inside XFADE_MAX_TAIL_BYTES */
    uint8_t *scratch;     /* XFADE_SCRATCH_BYTES (20,480 B) swap buffer */
    uint32_t cap_max;     /* target fade tail bytes (xf_smp * 4) */
    uint32_t ring_rd;     /* oldest unread byte offset in [0, cap_max) */
    uint32_t ring_wr;     /* next write byte offset in [0, cap_max) */
    uint32_t ring_filled; /* unread bytes currently in buf (0 .. cap_max) */
    uint32_t mix_total;   /* latched tail bytes when Track B mix starts */
    uint32_t mix_rd;      /* bytes mixed with Track B so far */
    uint32_t fill_step;   /* 3:1 paced Stage-1 fill counter (keeps I2S DMA 100% topped up) */
    uint32_t cap_sr;
    uint8_t  cap_ch;
    uint8_t  cap_bits;
    uint8_t  state;       /* XFADE_STATE_IDLE / CAPTURING / MIXING */
    uint8_t  pad;
} xfade_stream_t;

/* Measure-free pre-stage lead frames before (tot_smp - xf_smp) for 1.5x decode floor:
 *   - Stage-1 1:2 fill (bank 1 chunk, emit 2 chunks -> 1.5x realtime decode floor)
 *     emits 2 * xf_smp pre-fade frames while banking xf_smp tail frames.
 *   - + 3 * sr lossless Stage-2 sliding margin absorbs untagged VBR duration skew
 *     and keeps the 64-slot PCMQueue topped up ahead of Track B open.
 */
static inline uint32_t xfade_guard_pre_stage_frames(uint32_t xf_smp, uint32_t sr) {
    return xf_smp * 2u + sr * 3u;
}

static inline void xfade_stream_reset(xfade_stream_t *s) {
    s->ring_rd = 0u;
    s->ring_wr = 0u;
    s->ring_filled = 0u;
    s->mix_total = 0u;
    s->mix_rd = 0u;
    s->fill_step = 0u;
    s->state = XFADE_STATE_IDLE;
}

static inline void xfade_stream_begin_capture(xfade_stream_t *s, uint32_t cap_max,
                                              uint32_t sr, uint8_t ch, uint8_t bits) {
    if (cap_max > XFADE_MAX_TAIL_BYTES)
        cap_max = XFADE_MAX_TAIL_BYTES;
    cap_max &= ~3u;
    if (s->state == XFADE_STATE_FLUSHING && s->ring_filled <= cap_max &&
        s->cap_sr == sr && s->cap_ch == ch && s->cap_bits == bits) {
        s->cap_max = cap_max;
        s->mix_total = 0u;
        s->mix_rd = 0u;
        s->fill_step = 0u;
        s->state = XFADE_STATE_CAPTURING;
        return;
    }
    s->cap_max = cap_max;
    s->ring_rd = 0u;
    s->ring_wr = 0u;
    s->ring_filled = 0u;
    s->mix_total = 0u;
    s->mix_rd = 0u;
    s->fill_step = 0u;
    s->cap_sr = sr;
    s->cap_ch = ch;
    s->cap_bits = bits;
    s->state = XFADE_STATE_CAPTURING;
}

/* Physical ring wraps at XFADE_MAX_TAIL_BYTES (1,152,000 B >= 56 * 20,480 B) while
 * s->cap_max (<= XFADE_MAX_TAIL_BYTES) sets the target tail bytes. This supports any
 * clamped short-track cap_max (< 20,480 B) and O(1) cap_max updates without copies. */
static inline void xfade_stream_ring_write(xfade_stream_t *s, const uint8_t *src, uint32_t n) {
    const uint32_t cap = XFADE_MAX_TAIL_BYTES;
    if (n == 0u || n > cap) return;
    uint32_t tail = cap - s->ring_wr;
    if (n <= tail) {
        xfade_byte_copy(s->buf + s->ring_wr, src, n);
        s->ring_wr += n;
        if (s->ring_wr >= cap) s->ring_wr = 0u;
    } else {
        xfade_byte_copy(s->buf + s->ring_wr, src, tail);
        xfade_byte_copy(s->buf, src + tail, n - tail);
        s->ring_wr = n - tail;
    }
    s->ring_filled += n;
}

static inline void xfade_stream_ring_read(xfade_stream_t *s, uint8_t *dst, uint32_t n) {
    const uint32_t cap = XFADE_MAX_TAIL_BYTES;
    if (n == 0u || n > cap) return;
    uint32_t tail = cap - s->ring_rd;
    if (n <= tail) {
        xfade_byte_copy(dst, s->buf + s->ring_rd, n);
        s->ring_rd += n;
        if (s->ring_rd >= cap) s->ring_rd = 0u;
    } else {
        xfade_byte_copy(dst, s->buf + s->ring_rd, tail);
        xfade_byte_copy(dst + tail, s->buf, n - tail);
        s->ring_rd = n - tail;
    }
    s->ring_filled -= n;
}

static inline uint32_t xfade_stream_push_and_emit(xfade_stream_t *s, uint8_t *pcm_buf,
                                                  uint32_t in_bytes, uint32_t emit_bytes) {
    if (emit_bytes == 0u) {
        xfade_stream_ring_write(s, pcm_buf, in_bytes);
        return 0u;
    }
    if (in_bytes > XFADE_SCRATCH_BYTES)
        return in_bytes;
    if (emit_bytes <= s->ring_filled) {
        xfade_byte_copy(s->scratch, pcm_buf, in_bytes);
        xfade_stream_ring_read(s, pcm_buf, emit_bytes);
        xfade_stream_ring_write(s, s->scratch, in_bytes);
        return emit_bytes;
    }
    uint32_t rf = s->ring_filled;
    xfade_byte_copy(s->scratch, pcm_buf, in_bytes);
    if (rf > 0u)
        xfade_stream_ring_read(s, pcm_buf, rf);
    uint32_t from_in = emit_bytes - rf;
    xfade_byte_copy(pcm_buf + rf, s->scratch, from_in);
    uint32_t keep_in = in_bytes - from_in;
    if (keep_in > 0u)
        xfade_stream_ring_write(s, s->scratch + from_in, keep_in);
    return emit_bytes;
}

static inline void xfade_stream_begin_flush(xfade_stream_t *s) {
    if (s->ring_filled == 0u)
        xfade_stream_reset(s);
    else
        s->state = XFADE_STATE_FLUSHING;
}

static inline uint32_t xfade_stream_flush_chunk(xfade_stream_t *s, uint8_t *pcm_buf, uint32_t in_bytes) {
    in_bytes &= ~3u;
    if (in_bytes == 0u || s->ring_filled == 0u || s->buf == (uint8_t *)0 || s->scratch == (uint8_t *)0) {
        if (s->ring_filled == 0u)
            xfade_stream_reset(s);
        return in_bytes;
    }
    return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, in_bytes);
}

/* Feed one decoded Track A chunk during XFADE_STATE_CAPTURING (1.5x realtime decode floor):
 *   - Stage 1 (fill): banks 1 chunk and emits 2 chunks per 3 chunks (1.5x realtime floor).
 *   - Real-EOF lock: once Audio latches Track A EOF (a_eof_latched != 0), uses exact
 *     rem_a_bytes (already decoded in PCMQueue) when b_slot_ready != 0 to reach full cap_max;
 *     if rem_a_bytes cannot reach cap_max or PCMQueue runway runs dry (!pcmq_has_more_a
 *     while !a_eof_latched), falls back to plain-gapless XFADE_STATE_FLUSHING and sets
 *     *out_runway_short = 1 (zero silence, zero dropped samples).
 *   - Stage 2 (slide): once ring_filled == cap_max, slides 1-for-1 until real Track A EOF.
 */
static inline uint32_t xfade_stream_feed_a_chunk_ex(xfade_stream_t *s, uint8_t *pcm_buf,
                                                    uint32_t in_bytes,
                                                    int a_eof_latched, uint32_t rem_a_bytes,
                                                    int b_slot_ready, int pcmq_has_more_a,
                                                    int *out_suppress_dma,
                                                    int *out_runway_short) {
    if (out_runway_short)
        *out_runway_short = 0;
    in_bytes &= ~3u;
    rem_a_bytes &= ~3u;
    if (in_bytes == 0u || s->cap_max == 0u || s->buf == (uint8_t *)0 || s->scratch == (uint8_t *)0 ||
        in_bytes > XFADE_SCRATCH_BYTES) {
        *out_suppress_dma = 0;
        return in_bytes;
    }
    if (s->state == XFADE_STATE_FLUSHING) {
        *out_suppress_dma = 0;
        return xfade_stream_flush_chunk(s, pcm_buf, in_bytes);
    }

    if (a_eof_latched && (s->ring_filled + rem_a_bytes) < s->cap_max) {
        xfade_stream_begin_flush(s);
        if (out_runway_short)
            *out_runway_short = 1;
        *out_suppress_dma = 0;
        return xfade_stream_flush_chunk(s, pcm_buf, in_bytes);
    }

    if (s->ring_filled + in_bytes >= s->cap_max) {
        uint32_t emit_bytes = (s->ring_filled + in_bytes) - s->cap_max;
        if ((a_eof_latched && rem_a_bytes <= in_bytes && !b_slot_ready) ||
            (emit_bytes == 0u && !a_eof_latched && !pcmq_has_more_a)) {
            xfade_stream_begin_flush(s);
            if (out_runway_short)
                *out_runway_short = 1;
            *out_suppress_dma = 0;
            return xfade_stream_flush_chunk(s, pcm_buf, in_bytes);
        }
        if (emit_bytes == 0u) {
            s->fill_step = 1u;
            *out_suppress_dma = 1;
            return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, 0u);
        }
        *out_suppress_dma = 0;
        return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, emit_bytes);
    }

    if (a_eof_latched) {
        uint32_t need = s->cap_max - s->ring_filled;
        if (rem_a_bytes <= need + in_bytes) {
            if (b_slot_ready) {
                if (rem_a_bytes > need) {
                    uint32_t emit_pre = rem_a_bytes - need;
                    *out_suppress_dma = 0;
                    return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, emit_pre);
                }
                *out_suppress_dma = 1;
                return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, 0u);
            }
            if (rem_a_bytes <= need) {
                xfade_stream_begin_flush(s);
                if (out_runway_short)
                    *out_runway_short = 1;
                *out_suppress_dma = 0;
                return xfade_stream_flush_chunk(s, pcm_buf, in_bytes);
            }
        }
    }

    if (s->fill_step == 0u) {
        if (!a_eof_latched && !pcmq_has_more_a) {
            xfade_stream_begin_flush(s);
            if (out_runway_short)
                *out_runway_short = 1;
            *out_suppress_dma = 0;
            return xfade_stream_flush_chunk(s, pcm_buf, in_bytes);
        }
        s->fill_step = 1u;
        *out_suppress_dma = 1;
        return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, 0u);
    }
    s->fill_step = (s->fill_step == 1u) ? 2u : 0u;
    *out_suppress_dma = 0;
    return xfade_stream_push_and_emit(s, pcm_buf, in_bytes, in_bytes);
}

static inline uint32_t xfade_stream_feed_a_chunk(xfade_stream_t *s, uint8_t *pcm_buf,
                                                 uint32_t in_bytes, int *out_suppress_dma) {
    return xfade_stream_feed_a_chunk_ex(s, pcm_buf, in_bytes, 0, 0u, 0, 1,
                                        out_suppress_dma, (int *)0);
}

static inline void xfade_stream_mix_b_chunk(xfade_stream_t *s, int16_t *pcm_b, uint32_t bytes) {
    uint32_t rem = (s->mix_total > s->mix_rd) ? (s->mix_total - s->mix_rd) : 0u;
    uint32_t mix_bytes = (bytes < rem) ? bytes : rem;
    uint32_t mix_frames = mix_bytes >> 2;
    uint32_t tot_frames = s->mix_total >> 2;
    const uint32_t cap = XFADE_MAX_TAIL_BYTES;
    if (tot_frames == 0u || mix_frames == 0u || s->cap_max == 0u || s->buf == (uint8_t *)0) {
        xfade_stream_reset(s);
        return;
    }
    uint32_t rd_frame = s->mix_rd >> 2;
    uint32_t step_q30 = xfade_guard_udiv32(0x40000000u, tot_frames);
    uint32_t t_q30 = rd_frame * step_q30;
    uint32_t ring_rd = s->ring_rd;
    int16_t *pb = pcm_b;
    for (uint32_t fi = 0u; fi < mix_frames; fi++) {
        const int16_t *pa = (const int16_t *)(s->buf + ring_rd);
        uint32_t t_q15 = t_q30 >> 15;
        int32_t g_in  = (int32_t)xfade_sin_q15_eval(t_q15);
        int32_t g_out = (int32_t)xfade_sin_q15_eval((t_q15 < 32768u) ? (32768u - t_q15) : 0u);
        int32_t l = ((int32_t)pa[0] * g_out + (int32_t)pb[0] * g_in) >> 15;
        int32_t r = ((int32_t)pa[1] * g_out + (int32_t)pb[1] * g_in) >> 15;
        if (l > 32767) l = 32767; else if (l < -32768) l = -32768;
        if (r > 32767) r = 32767; else if (r < -32768) r = -32768;
        pb[0] = (int16_t)l;
        pb[1] = (int16_t)r;
        pb += 2;
        ring_rd += 4u;
        if (ring_rd >= cap) ring_rd = 0u;
        t_q30 += step_q30;
    }
    s->ring_rd = ring_rd;
    s->ring_filled = (s->ring_filled >= mix_bytes) ? (s->ring_filled - mix_bytes) : 0u;
    s->mix_rd += mix_bytes;
    if (s->mix_rd >= s->mix_total)
        xfade_stream_reset(s);
}

/* Transition on Track B's first chunk:
 *   Returns 1 if full cap_max equal-power mix started (mixed pcm_b in place),
 *           2 if newly fallen back from CAPTURING to plain-gapless FLUSHING (runway short),
 *           3 if continuing an already-active FLUSHING plain-gapless FIFO,
 *           0 if skipped/reset due to format mismatch or empty buffer. */
static inline int xfade_stream_begin_mix_b(xfade_stream_t *s, int16_t *pcm_b, uint32_t nb,
                                           uint32_t sr_b, uint8_t ch_b, uint8_t bits_b) {
    if (sr_b != s->cap_sr || ch_b != s->cap_ch || bits_b != s->cap_bits || nb < 4u) {
        xfade_stream_reset(s);
        return 0;
    }
    if (s->state == XFADE_STATE_FLUSHING) {
        if (s->ring_filled > 0u) {
            (void)xfade_stream_flush_chunk(s, (uint8_t *)pcm_b, nb);
            return 3;
        }
        xfade_stream_reset(s);
        return 0;
    }
    if (s->cap_max >= 4u && s->ring_filled >= s->cap_max) {
        s->mix_total = s->ring_filled;
        s->mix_rd = 0u;
        s->state = XFADE_STATE_MIXING;
        xfade_stream_mix_b_chunk(s, pcm_b, nb);
        return 1;
    }
    /* Runway ran short before full cap_max was banked: plain-gapless FIFO fallback */
    xfade_stream_begin_flush(s);
    if (s->state == XFADE_STATE_FLUSHING)
        (void)xfade_stream_flush_chunk(s, (uint8_t *)pcm_b, nb);
    return 2;
}

/* Post-EOF Track A tail self-drain step when PCMQueue has no ready state-8 slot:
 *   - Called when Track A has reached Audio EOF (a_eof_latched != 0 && rem_a_slots == 0)
 *     and no Track B slot is ready in PCMQueue yet (stalled B open/decode or true EOQ).
 *   - If s->state == XFADE_STATE_CAPTURING:
 *       * eoq != 0: normal end-of-queue drain (sets *out_eoq_draining = 1, state = IDLE).
 *       * eoq == 0: Track B is late past runway -> switches to XFADE_STATE_FLUSHING and
 *                   sets *out_runway_short = 1 (counted once as runway_error).
 *   - Pops up to max_chunk_bytes (e.g. 4,096 B, 4-byte aligned) from s->buf into dst_buf.
 *   - Resets stream to IDLE when ring_filled reaches 0 so a late Track B starts immediately
 *     as a plain join (or stock EOQ/error path takes over cleanly if B never arrives).
 */
static inline uint32_t xfade_stream_pop_post_eof_tail(xfade_stream_t *s, uint8_t *dst_buf,
                                                      uint32_t max_chunk_bytes,
                                                      int a_eof_latched, uint32_t rem_a_slots,
                                                      int eoq, int *out_eoq_draining,
                                                      int *out_runway_short) {
    if (out_runway_short)
        *out_runway_short = 0;
    if (s == (xfade_stream_t *)0 || dst_buf == (uint8_t *)0 || s->buf == (uint8_t *)0 ||
        s->ring_filled == 0u || max_chunk_bytes < 4u)
        return 0u;
    int eoq_drain = (out_eoq_draining && *out_eoq_draining != 0) ? 1 : 0;
    if (!eoq_drain && (!a_eof_latched || rem_a_slots != 0u))
        return 0u;
    if (s->state == XFADE_STATE_CAPTURING) {
        if (eoq) {
            if (out_eoq_draining)
                *out_eoq_draining = 1;
            s->state = XFADE_STATE_IDLE;
        } else {
            xfade_stream_begin_flush(s);
            if (out_runway_short)
                *out_runway_short = 1;
        }
    } else if (eoq && out_eoq_draining) {
        *out_eoq_draining = 1;
    }
    uint32_t chunk = s->ring_filled;
    if (chunk > max_chunk_bytes)
        chunk = max_chunk_bytes;
    chunk &= ~3u;
    if (chunk == 0u)
        return 0u;
    xfade_stream_ring_read(s, dst_buf, chunk);
    if (s->ring_filled == 0u) {
        xfade_stream_reset(s);
        if (out_eoq_draining)
            *out_eoq_draining = 0;
    }
    return chunk;
}

/* Bounded post-EOF Track A tail descriptor commit (100% our own bounded code, ZERO stock callees):
 *   - Replaces stock IRAM 0x4001da34 / 0x40018a5c inside xfade_try_pump_tail_slot so NO stock
 *     callee is ever invoked with IRQ/FIQ masked.
 *   - Validates pcmq, sbase, slot state (3, mask 0), and dst_buf SDRAM span (max_chunk_bytes),
 *     pops <= max_chunk_bytes (4,096 B = <= 1,024 words), commits state 3 -> 8, and advances idx[0]/idx[5].
 */
static inline int xfade_guard_pump_tail_slot_base(uint32_t pcmq_addr,
                                                  uint8_t *sdram_base,
                                                  uint8_t audio_flag0,
                                                  xfade_stream_t *s,
                                                  uint32_t max_chunk_bytes,
                                                  int a_eof_latched,
                                                  uint32_t rem_a_slots,
                                                  int eoq,
                                                  int *io_eoq_draining,
                                                  int *out_runway_short,
                                                  uint32_t *io_bounds_errors) {
    if (out_runway_short)
        *out_runway_short = 0;
    uint32_t sbase_addr = 0u, nslots = 0u, idx4 = 0u;
    if (!xfade_guard_pcmq_desc_ok_base(pcmq_addr, &sbase_addr, &nslots, &idx4, sdram_base)) {
        if (io_bounds_errors)
            (*io_bounds_errors)++;
        XFADE_GUARD_FAILURE(30u,pcmq_addr);
        return 0;
    }
    uint8_t *pcmq = xfade_sdram_translate_mut(pcmq_addr, sdram_base);
    uint32_t idx0 = *(const volatile uint32_t *)(pcmq + 0x00u);
    uint32_t idx5 = *(const volatile uint32_t *)(pcmq + 0x14u);
    if (idx0 != idx5 || idx4 != idx5 || s == (xfade_stream_t *)0 || s->ring_filled == 0u)
        return 0;
    int eoq_drain = (io_eoq_draining && *io_eoq_draining != 0) ? 1 : 0;
    if (!eoq_drain && (!a_eof_latched || rem_a_slots != 0u))
        return 0;
    uint8_t *slot = xfade_sdram_translate_mut(sbase_addr + idx0 * XFADE_PCMQ_SLOT_DESC_BYTES, sdram_base);
    if (*(const volatile uint8_t *)(slot + 0x10u) != 3u ||
        *(const volatile uint32_t *)(slot + 0x14u) != 0u) {
        return 0;
    }
    uint32_t dst_addr = *(const volatile uint32_t *)(slot + 0x00u);
    if (max_chunk_bytes < 4u || !xfade_guard_sdram_span_ok(dst_addr, max_chunk_bytes, 3u)) {
        if (dst_addr != 0u && io_bounds_errors)
            (*io_bounds_errors)++;
        XFADE_GUARD_FAILURE(31u,pcmq_addr);
        return 0;
    }
    uint8_t *dst_buf = xfade_sdram_translate_mut(dst_addr, sdram_base);
    uint32_t chunk = xfade_stream_pop_post_eof_tail(s, dst_buf, max_chunk_bytes,
                                                    a_eof_latched, rem_a_slots, eoq,
                                                    io_eoq_draining, out_runway_short);
    if (chunk == 0u)
        return 0;
    if (audio_flag0 == 1u)
        *(volatile uint32_t *)(slot + 0x08u) = chunk;
    *(volatile uint8_t *)(slot + 0x10u) = 8u;
    *(volatile uint32_t *)(slot + 0x14u) = 0u;
    uint32_t next_idx = idx0 + 1u;
    if (next_idx >= nslots)
        next_idx = 0u;
    *(volatile uint32_t *)(pcmq + 0x00u) = next_idx;
    *(volatile uint32_t *)(pcmq + 0x14u) = next_idx;
    return 1;
}

#define xfade_guard_pump_tail_slot(pcmq_addr, s, max_chunk, a_eof, rem_sl, eoq, io_eoq, out_rs, io_berr) \
    xfade_guard_pump_tail_slot_base((pcmq_addr), (uint8_t *)XFADE_SDRAM_DATA_MIN, \
                                    *(const volatile uint8_t *)XFADE_UNCACHED_AUDIO_FLAG_ADDR, \
                                    (s), (max_chunk), (a_eof), (rem_sl), (eoq), (io_eoq), (out_rs), (io_berr))

/* ---------------- TASK 015 Zero-Pre-UI-Write UI-Up Gate ----------------
 * Zero bytes of RAM are written anywhere before UI-up.
 * Warm-reset safety uses two independent stock Reset invariants (@ 0x0002a0 -> 0x083848):
 *   1. 0x1081e128 is reloaded from ROM 0x69c3cc to 0 on every reset and set to 500u
 *      only at 0x16b08c after AppManager::InitApps, NowPlaying, and root MainMenu push.
 *   2. [0x1084b7ac .. 0x109368d8) is zeroed on every reset (@ 0x0838cc), wiping any
 *      24-byte inactive CLKBLK canary allocated via 0x000a614c on a prior boot.
 */
#define FAILSAFE_STOCK_BSS_START   0x1084b7acu
#define FAILSAFE_STOCK_BSS_END     0x109368d8u
#define FAILSAFE_UI_CANARY_BYTES   24u
#define FAILSAFE_UI_CANARY_MAGIC   0x534e5549u /* 'SNUI' */
#define FAILSAFE_UI_READY_WORD     500u

static inline __attribute__((always_inline)) int
failsafe_ui_canary_span_ok(uint32_t canary_addr) {
    if ((canary_addr & 3u) != 0u)
        return 0;
    if (canary_addr < FAILSAFE_STOCK_BSS_START)
        return 0;
    if (canary_addr > (FAILSAFE_STOCK_BSS_END - FAILSAFE_UI_CANARY_BYTES))
        return 0;
    return 1;
}

static inline int failsafe_ui_hw_prereqs_ok(uint32_t ui_ready_word,
                                            uint8_t lcd_blit_done,
                                            uint32_t app_mgr_addr,
                                            uint32_t np_singleton_addr) {
    if (ui_ready_word != FAILSAFE_UI_READY_WORD || lcd_blit_done == 0u)
        return 0;
    if (!xfade_guard_sdram_span_ok(app_mgr_addr, 4u, 3u))
        return 0;
    if (!xfade_guard_sdram_span_ok(np_singleton_addr, 0x30u, 3u))
        return 0;
    return 1;
}

#define FAILSAFE_BOOT_LATCH_DEFINED           1
#define FAILSAFE_HAS_POST_ALLOC_AUDIO_RECHECK 1
#define FAILSAFE_HAS_MASKED_ATOMIC_INIT       1
#define FAILSAFE_HAS_STOCK_ONLY_LATCH_GATE    1
#define FAILSAFE_HAS_DECOUPLED_XFADE_INIT     1
#define FAILSAFE_BOOT_ONCE_LATCH_ADDR         0x1081db30u /* Reloaded to 0 from ROM 0x69bdd4 ONLY on stock Reset @ 0x838b8 */
#define FAILSAFE_BOOT_ONCE_LATCH_INFLIGHT     0x534e494eu /* 'SNIN' */
#define FAILSAFE_BOOT_ONCE_LATCH_MAGIC        0x534e4f4eu /* 'SNON' */
#define FAILSAFE_BOOT_ONCE_LATCH_ABORTED      0x534e4e4fu /* 'SNNO' */
#define FAILSAFE_INIT_ZERO_MAX_WORDS          128u        /* <= 512 B hard bound under IRQ+FIQ mask */

#define FAILSAFE_XFADE_INIT_UNTRIED           0u
#define FAILSAFE_XFADE_INIT_INFLIGHT          1u
#define FAILSAFE_XFADE_INIT_COMMITTED         2u
#define FAILSAFE_XFADE_INIT_ABORTED           3u

typedef struct {
    volatile uint32_t canary_addr;
    volatile uint32_t canary_nonce;
    volatile uint8_t  latched;
    volatile uint8_t  reinit_blocked;
    volatile uint8_t  alloc_failed;
    volatile uint8_t  xfade_disabled;
    volatile uint8_t  bss_cleared;
    volatile uint8_t  xfade_init_state;
    volatile uint8_t  abort_reason; /* 0 none, 1 cookie, 2 reentry, 3 audio, 4 free list, 5 masked state, 6 allocation, 7 clear range, 8 masked audio */
    volatile uint8_t  pad[1];
} failsafe_boot_latch_t;

/* Reason collection belongs to the live-FB test image, just like its readout. */
#ifdef PATCH_LIVE_FB
#define FAILSAFE_RECORD_ABORT(latch, reason) ((latch)->abort_reason = (reason))
#else
#define FAILSAFE_RECORD_ABORT(latch, reason) ((void)0)
#endif

typedef uint32_t (*failsafe_alloc_clkblk_fn_t)(void);

static inline __attribute__((always_inline)) int
failsafe_ui_canary_valid_base(uint8_t ui_up_latched,
                              uint32_t canary_addr,
                              uint32_t canary_nonce,
                              const uint8_t *sdram_base) {
    if (ui_up_latched == 0u || canary_nonce == 0u)
        return 0;
    if (!failsafe_ui_canary_span_ok(canary_addr))
        return 0;
    const volatile uint32_t *c =
        (const volatile uint32_t *)xfade_sdram_translate(canary_addr, sdram_base);
    if (c[2] != FAILSAFE_UI_CANARY_MAGIC ||
        c[3] != canary_nonce ||
        c[4] != ~canary_nonce ||
        c[5] != 0u) {
        return 0;
    }
    return 1;
}

/* UI-up predicate for ALL non-crossfade Snappy features:
 *   - Depends ONLY on stock Reset-zeroed 0x1081db30 == 'SNON' and stock 0x1081e128 == 500u.
 *   - NEVER reads PATCH_RAM, g_boot_latch, or the crossfade CLKBLK canary, and NEVER depends
 *     on the crossfade init outcome (TASK 028 Lead Decision 2).
 */
static inline __attribute__((always_inline)) int
failsafe_ui_is_up_committed_base(uint32_t ui_ready_word,
                                 const uint8_t *sdram_base) {
    const volatile uint32_t *once_latch =
        (const volatile uint32_t *)xfade_sdram_translate(FAILSAFE_BOOT_ONCE_LATCH_ADDR, sdram_base);
    if (*once_latch != FAILSAFE_BOOT_ONCE_LATCH_MAGIC || ui_ready_word != FAILSAFE_UI_READY_WORD)
        return 0;
    return 1;
}

static inline int failsafe_ui_is_up_base(uint32_t ui_ready_word,
                                         uint8_t ui_up_latched,
                                         uint32_t canary_addr,
                                         uint32_t canary_nonce,
                                         const uint8_t *sdram_base) {
    (void)ui_up_latched;
    (void)canary_addr;
    (void)canary_nonce;
    return failsafe_ui_is_up_committed_base(ui_ready_word, sdram_base);
}

static inline int failsafe_ui_is_up_once_base(uint32_t ui_ready_word,
                                              const failsafe_boot_latch_t *latch,
                                              const uint8_t *sdram_base) {
    (void)latch;
    return failsafe_ui_is_up_committed_base(ui_ready_word, sdram_base);
}

static inline __attribute__((always_inline)) int
failsafe_xfade_bss_ready_base(uint32_t ui_ready_word,
                              const failsafe_boot_latch_t *latch,
                              const uint8_t *sdram_base) {
    if (!failsafe_ui_is_up_committed_base(ui_ready_word, sdram_base))
        return 0;
    if (latch == (const failsafe_boot_latch_t *)0)
        return 0;
    return (latch->bss_cleared != 0u) ? 1 : 0;
}

static inline __attribute__((always_inline)) int
failsafe_xfade_boot_enabled_base(uint32_t ui_ready_word,
                                 failsafe_boot_latch_t *latch,
                                 const uint8_t *sdram_base) {
    if (!failsafe_xfade_bss_ready_base(ui_ready_word, latch, sdram_base))
        return 0;
    if (latch->xfade_disabled != 0u ||
        latch->xfade_init_state != FAILSAFE_XFADE_INIT_COMMITTED) {
        return 0;
    }
    if (!failsafe_ui_canary_valid_base(latch->latched, latch->canary_addr,
                                       latch->canary_nonce, sdram_base)) {
        latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
        latch->latched          = 0u;
        latch->reinit_blocked   = 1u;
        latch->xfade_disabled   = 1u;
        return 0;
    }
    return 1;
}

static inline __attribute__((always_inline)) int
failsafe_audio_is_quiescent(uint8_t codec_state,
                            uint32_t dma_buf_start,
                            uint32_t dma_buf_end) {
    if (codec_state != 0u)
        return 0;
    if (dma_buf_end > dma_buf_start && (dma_buf_end - dma_buf_start) == XFADE_BIG_PCMQ_BYTES)
        return 0;
    return 1;
}

static inline __attribute__((always_inline)) int
failsafe_audio_ptr_is_quiescent(const volatile uint8_t *audio_flag_ptr,
                                const volatile uint32_t *dma_span_ptr,
                                const volatile uint32_t *dma_rw_ptr) {
    /* Pass stock byte[1] (codec handshake), not byte[0] (enable).
     * The global constructor enables byte[0] even on an idle cold boot. */
    uint8_t codec_state = (audio_flag_ptr != (const volatile uint8_t *)0) ? *audio_flag_ptr : 0u;
    uint32_t b_start = (dma_span_ptr != (const volatile uint32_t *)0) ? dma_span_ptr[0] : 0u;
    uint32_t b_end   = (dma_span_ptr != (const volatile uint32_t *)0) ? dma_span_ptr[1] : 0u;
    if (!failsafe_audio_is_quiescent(codec_state, b_start, b_end))
        return 0;
    if (dma_rw_ptr != (const volatile uint32_t *)0 && dma_rw_ptr[0] != dma_rw_ptr[1])
        return 0;
    return 1;
}

/* CPU-side audio/DMA quiescence check ONLY.
 * COP isolation is accepted residual risk (on real PP5022 COP is awake ~86.5%-91.4% of the time).
 */
static inline __attribute__((always_inline)) int
failsafe_audio_cpu_ptr_is_quiescent(const volatile uint8_t *audio_flag_ptr,
                                    const volatile uint32_t *dma_span_ptr,
                                    const volatile uint32_t *dma_rw_ptr,
                                    const volatile uint32_t *fiq_cfg_ptr) {
    if (!failsafe_audio_ptr_is_quiescent(audio_flag_ptr, dma_span_ptr, dma_rw_ptr))
        return 0;
    /* PP5022 0x60004020 is CPU_INT_EN_STAT, not an audio FIQ enable.
     * IRQ/FIQ exclusion is provided by CPSR in the caller. */
    (void)fiq_cfg_ptr;
    return 1;
}

static inline __attribute__((always_inline)) int
failsafe_audio_cop_ptr_is_quiescent(const volatile uint8_t *audio_flag_ptr,
                                    const volatile uint32_t *dma_span_ptr,
                                    const volatile uint32_t *dma_rw_ptr,
                                    const volatile uint32_t *fiq_cfg_ptr,
                                    const volatile uint32_t *cop_ctl_ptr,
                                    const volatile uint8_t *cop_eng_ptr) {
    (void)cop_ctl_ptr;
    (void)cop_eng_ptr;
    return failsafe_audio_cpu_ptr_is_quiescent(audio_flag_ptr, dma_span_ptr,
                                               dma_rw_ptr, fiq_cfg_ptr);
}

/* Once-per-boot post-UI commit for non-crossfade .bss.init_zero + 0x1081db30 = 'SNON':
 *   - Reads ONLY stock-Reset-zeroed 0x1081db30 and hardware UI prereqs before committing.
 *   - Zeroes [ui_zero_start .. ui_zero_end) (non-crossfade scalars/counters + g_boot_latch)
 *     and commits 0x1081db30 = 'SNON' inside ONE bounded IRQ+FIQ-masked section (0 stock calls).
 *   - Completely independent of crossfade init outcome so all non-crossfade Snappy features
 *     behave identically to rc1 (7fb76136).
 */
static inline __attribute__((always_inline)) int
failsafe_ui_commit_once_masked_base(
    failsafe_boot_latch_t *optional_latch,
    uint32_t ui_ready_word,
    uint8_t lcd_blit_done,
    uint32_t app_mgr_addr,
    uint32_t np_singleton_addr,
    xfade_lock_fn_t lock_fn,
    xfade_unlock_fn_t unlock_fn,
    uint8_t *sdram_base,
    uint32_t *ui_zero_start,
    uint32_t *ui_zero_end,
    int *out_do_clear_ui_bss) {
    if (out_do_clear_ui_bss)
        *out_do_clear_ui_bss = 0;

    volatile uint32_t *once_latch =
        (volatile uint32_t *)xfade_sdram_translate_mut(FAILSAFE_BOOT_ONCE_LATCH_ADDR, sdram_base);
    uint32_t once_val = *once_latch;
    if (once_val == FAILSAFE_BOOT_ONCE_LATCH_MAGIC)
        return 1;
    if (once_val != 0u)
        return 0;
    if (!failsafe_ui_hw_prereqs_ok(ui_ready_word, lcd_blit_done, app_mgr_addr, np_singleton_addr))
        return 0;

    uint32_t cpsr = (lock_fn != (xfade_lock_fn_t)0) ? lock_fn() : 0u;

    uint32_t n_words = 0u;
    int range_ok = 1;
    if (ui_zero_start != (uint32_t *)0 || ui_zero_end != (uint32_t *)0) {
        if (ui_zero_start == (uint32_t *)0 || ui_zero_end < ui_zero_start) {
            range_ok = 0;
        } else {
            n_words = (uint32_t)(ui_zero_end - ui_zero_start);
            if (n_words > FAILSAFE_INIT_ZERO_MAX_WORDS)
                range_ok = 0;
        }
    }
    if (*once_latch != 0u || !range_ok) {
        if (*once_latch == 0u)
            *once_latch = FAILSAFE_BOOT_ONCE_LATCH_ABORTED;
        if (unlock_fn != (xfade_unlock_fn_t)0)
            unlock_fn(cpsr);
        return (*once_latch == FAILSAFE_BOOT_ONCE_LATCH_MAGIC) ? 1 : 0;
    }

    volatile uint32_t *zp = (volatile uint32_t *)ui_zero_start;
    volatile uint32_t *zend = zp + n_words;
    while (zp < zend)
        *zp++ = 0u;
    if (optional_latch != (failsafe_boot_latch_t *)0) {
        optional_latch->canary_addr      = 0u;
        optional_latch->canary_nonce     = 0u;
        optional_latch->latched          = 0u;
        optional_latch->reinit_blocked   = 0u;
        optional_latch->alloc_failed     = 0u;
        optional_latch->xfade_disabled   = 0u;
        optional_latch->bss_cleared      = 0u;
        optional_latch->xfade_init_state = FAILSAFE_XFADE_INIT_UNTRIED;
    }
#if defined(__GNUC__)
    __asm__ volatile("" ::: "memory");
#endif
    *once_latch = FAILSAFE_BOOT_ONCE_LATCH_MAGIC;

    if (unlock_fn != (xfade_unlock_fn_t)0)
        unlock_fn(cpsr);
    if (out_do_clear_ui_bss)
        *out_do_clear_ui_bss = 1;
    return 1;
}

/* Strictly once-per-boot, single-masked-section post-UI Crossfade initialization gate:
 *   - Runs ONLY after UI-up commit (*once_latch == 'SNON' and g_boot_latch zeroed).
 *   - Rechecks ONLY CPU-side audio/DMA/FIQ activity (COP isolation is accepted residual risk).
 *   - On abort (active CPU audio/DMA/FIQ, CLKBLK alloc failure, re-entry, oversized clear,
 *     or mid-boot canary corruption), disables ONLY crossfade for that boot without modifying
 *     crossfade BSS or *once_latch ('SNON'), so ui_is_up() stays 1 and every non-crossfade
 *     Snappy feature stays active.
 */
static inline __attribute__((always_inline)) int
failsafe_xfade_try_init_once_masked_base(
    failsafe_boot_latch_t *latch,
    const volatile uint8_t *audio_flag_ptr,
    const volatile uint32_t *dma_span_ptr,
    const volatile uint32_t *dma_rw_ptr,
    const volatile uint32_t *fiq_cfg_ptr,
    uint32_t clk_free_head,
    failsafe_alloc_clkblk_fn_t alloc_fn,
    xfade_lock_fn_t lock_fn,
    xfade_unlock_fn_t unlock_fn,
    uint32_t nonce_seed,
    uint8_t *sdram_base,
    uint32_t *xfade_zero_start,
    uint32_t *xfade_zero_end,
    int *out_do_clear_bss) {
    if (out_do_clear_bss)
        *out_do_clear_bss = 0;
    if (latch == (failsafe_boot_latch_t *)0)
        return 0;

    const volatile uint32_t *once_latch =
        (const volatile uint32_t *)xfade_sdram_translate(FAILSAFE_BOOT_ONCE_LATCH_ADDR, sdram_base);
    if (*once_latch != FAILSAFE_BOOT_ONCE_LATCH_MAGIC)
        return 0;

    uint8_t st = latch->xfade_init_state;
    if (st == FAILSAFE_XFADE_INIT_COMMITTED) {
        if (failsafe_ui_canary_valid_base(latch->latched, latch->canary_addr,
                                          latch->canary_nonce, sdram_base)) {
            return 1;
        }
        FAILSAFE_RECORD_ABORT(latch, 1u);
        latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
        latch->latched          = 0u;
        latch->reinit_blocked   = 1u;
        latch->xfade_disabled   = 1u;
        return 0;
    }
    if (st != FAILSAFE_XFADE_INIT_UNTRIED) {
        FAILSAFE_RECORD_ABORT(latch, 2u);
        latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
        latch->latched          = 0u;
        latch->reinit_blocked   = 1u;
        latch->xfade_disabled   = 1u;
        return 0;
    }

    FAILSAFE_RECORD_ABORT(latch, 0u);
    latch->xfade_init_state = FAILSAFE_XFADE_INIT_INFLIGHT;
    latch->canary_addr      = 0u;
    latch->canary_nonce     = 0u;
    latch->latched          = 0u;
    latch->reinit_blocked   = 0u;
    latch->alloc_failed     = 0u;
    latch->xfade_disabled   = 0u;
    latch->bss_cleared      = 0u;

    if (!failsafe_audio_cpu_ptr_is_quiescent(audio_flag_ptr, dma_span_ptr,
                                             dma_rw_ptr, fiq_cfg_ptr)) {
        FAILSAFE_RECORD_ABORT(latch, 3u);
        latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
        latch->reinit_blocked   = 1u;
        latch->xfade_disabled   = 1u;
        return 0;
    }
    if (clk_free_head == 0u || alloc_fn == (failsafe_alloc_clkblk_fn_t)0) {
        FAILSAFE_RECORD_ABORT(latch, 4u);
        latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
        latch->alloc_failed     = 1u;
        latch->reinit_blocked   = 1u;
        latch->xfade_disabled   = 1u;
        return 0;
    }

    uint32_t clk_addr = alloc_fn();
    uint32_t nonce = (nonce_seed ^ 0xa53c965au) | 1u;

    /* ONE exclusive IRQ+FIQ-masked critical section: inflight check + CPU audio/DMA/FIQ recheck + clear + commit */
    uint32_t cpsr = (lock_fn != (xfade_lock_fn_t)0) ? lock_fn() : 0u;

    int span_ok = failsafe_ui_canary_span_ok(clk_addr);
    uint32_t n_words = 0u;
    int range_ok = 1;
    if (xfade_zero_start != (uint32_t *)0 || xfade_zero_end != (uint32_t *)0) {
        if (xfade_zero_start == (uint32_t *)0 || xfade_zero_end < xfade_zero_start) {
            range_ok = 0;
        } else {
            n_words = (uint32_t)(xfade_zero_end - xfade_zero_start);
            if (n_words > FAILSAFE_INIT_ZERO_MAX_WORDS)
                range_ok = 0;
        }
    }

    if (*once_latch != FAILSAFE_BOOT_ONCE_LATCH_MAGIC ||
        latch->xfade_init_state != FAILSAFE_XFADE_INIT_INFLIGHT ||
        !span_ok || !range_ok ||
        !failsafe_audio_cpu_ptr_is_quiescent(audio_flag_ptr, dma_span_ptr,
                                             dma_rw_ptr, fiq_cfg_ptr)) {
        FAILSAFE_RECORD_ABORT(latch, !span_ok ? 6u : !range_ok ? 7u :
            (latch->xfade_init_state != FAILSAFE_XFADE_INIT_INFLIGHT ||
             *once_latch != FAILSAFE_BOOT_ONCE_LATCH_MAGIC) ? 5u : 8u);
        latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
        latch->latched          = 0u;
        latch->bss_cleared      = 0u;
        if (!span_ok)
            latch->alloc_failed = 1u;
        latch->reinit_blocked   = 1u;
        latch->xfade_disabled   = 1u;
        if (unlock_fn != (xfade_unlock_fn_t)0)
            unlock_fn(cpsr);
        return 0;
    }

    volatile uint32_t *zp = (volatile uint32_t *)xfade_zero_start;
    volatile uint32_t *zend = zp + n_words;
    while (zp < zend)
        *zp++ = 0u;
#if defined(__GNUC__)
    __asm__ volatile("" ::: "memory");
#endif

    volatile uint32_t *c = (volatile uint32_t *)xfade_sdram_translate_mut(clk_addr, sdram_base);
    c[2] = FAILSAFE_UI_CANARY_MAGIC;
    c[3] = nonce;
    c[4] = ~nonce;
    c[5] = 0u; /* keep CLKBLK strictly inactive */

    latch->canary_addr      = clk_addr;
    latch->canary_nonce     = nonce;
    latch->reinit_blocked   = 0u;
    latch->alloc_failed     = 0u;
    latch->xfade_disabled   = 0u;
    latch->bss_cleared      = 1u;
    latch->latched          = 1u;
    latch->xfade_init_state = FAILSAFE_XFADE_INIT_COMMITTED;

    if (unlock_fn != (xfade_unlock_fn_t)0)
        unlock_fn(cpsr);

    if (out_do_clear_bss)
        *out_do_clear_bss = 1;
    return 1;
}

static inline __attribute__((always_inline)) int
failsafe_ui_try_init_once_masked_base(
    failsafe_boot_latch_t *latch,
    uint32_t ui_ready_word,
    uint8_t lcd_blit_done,
    uint32_t app_mgr_addr,
    uint32_t np_singleton_addr,
    const volatile uint8_t *audio_flag_ptr,
    const volatile uint32_t *dma_span_ptr,
    const volatile uint32_t *dma_rw_ptr,
    const volatile uint32_t *fiq_cfg_ptr,
    const volatile uint32_t *cop_ctl_ptr,
    const volatile uint8_t *cop_eng_ptr,
    uint32_t clk_free_head,
    failsafe_alloc_clkblk_fn_t alloc_fn,
    xfade_lock_fn_t lock_fn,
    xfade_unlock_fn_t unlock_fn,
    uint32_t nonce_seed,
    uint8_t *sdram_base,
    uint32_t *init_zero_start,
    uint32_t *init_zero_end,
    int *out_do_clear_bss) {
    (void)cop_ctl_ptr;
    (void)cop_eng_ptr;
    if (out_do_clear_bss)
        *out_do_clear_bss = 0;
    if (latch == (failsafe_boot_latch_t *)0)
        return 0;
    if (!failsafe_ui_commit_once_masked_base(
            latch, ui_ready_word, lcd_blit_done, app_mgr_addr, np_singleton_addr,
            (xfade_lock_fn_t)0, (xfade_unlock_fn_t)0,
            sdram_base, (uint32_t *)0, (uint32_t *)0, (int *)0)) {
        if (*xfade_sdram_translate_mut(FAILSAFE_BOOT_ONCE_LATCH_ADDR, sdram_base) != 0u) {
            latch->xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED;
            latch->latched          = 0u;
            latch->bss_cleared      = 0u;
            latch->reinit_blocked   = 1u;
            latch->xfade_disabled   = 1u;
        }
        return 0;
    }
    return failsafe_xfade_try_init_once_masked_base(
        latch, audio_flag_ptr, dma_span_ptr, dma_rw_ptr, fiq_cfg_ptr,
        clk_free_head, alloc_fn, lock_fn, unlock_fn,
        nonce_seed, sdram_base, init_zero_start, init_zero_end, out_do_clear_bss);
}

static inline int failsafe_ui_try_init_once_recheck_base(
    failsafe_boot_latch_t *latch,
    uint32_t ui_ready_word,
    uint8_t lcd_blit_done,
    uint32_t app_mgr_addr,
    uint32_t np_singleton_addr,
    const volatile uint8_t *audio_flag_ptr,
    const volatile uint32_t *dma_span_ptr,
    const volatile uint32_t *dma_rw_ptr,
    uint32_t clk_free_head,
    failsafe_alloc_clkblk_fn_t alloc_fn,
    uint32_t nonce_seed,
    uint8_t *sdram_base,
    uint32_t *bss_start,
    uint32_t *bss_end,
    int *out_do_clear_bss) {
    return failsafe_ui_try_init_once_masked_base(
        latch, ui_ready_word, lcd_blit_done, app_mgr_addr, np_singleton_addr,
        audio_flag_ptr, dma_span_ptr, dma_rw_ptr,
        (const volatile uint32_t *)0, (const volatile uint32_t *)0, (const volatile uint8_t *)0,
        clk_free_head, alloc_fn, (xfade_lock_fn_t)0, (xfade_unlock_fn_t)0,
        nonce_seed, sdram_base, bss_start, bss_end, out_do_clear_bss);
}

static inline int failsafe_ui_try_init_once_base(failsafe_boot_latch_t *latch,
                                                 uint32_t ui_ready_word,
                                                 uint8_t lcd_blit_done,
                                                 uint32_t app_mgr_addr,
                                                 uint32_t np_singleton_addr,
                                                 uint8_t audio_active_flag,
                                                 uint32_t dma_buf_start,
                                                 uint32_t dma_buf_end,
                                                 uint32_t rtxc_tick,
                                                 uint32_t clk_free_head,
                                                 failsafe_alloc_clkblk_fn_t alloc_fn,
                                                 uint32_t nonce_seed,
                                                 uint8_t *sdram_base,
                                                 int *out_do_clear_bss) {
    (void)rtxc_tick;
    volatile uint8_t a_flag = audio_active_flag;
    volatile uint32_t span[2];
    span[0] = dma_buf_start;
    span[1] = dma_buf_end;
    return failsafe_ui_try_init_once_recheck_base(
        latch, ui_ready_word, lcd_blit_done, app_mgr_addr, np_singleton_addr,
        &a_flag, span, (const volatile uint32_t *)0,
        clk_free_head, alloc_fn, nonce_seed, sdram_base,
        (uint32_t *)0, (uint32_t *)0, out_do_clear_bss);
}

#define XFADE_PDATA_MIN_EXTENT      0x00000b58u
#define XFADE_PDATA_EXTRA_OFF       0x00000b57u
#define XFADE_PDATA_MODE_SHIFT      4u
#define XFADE_PDATA_MODE_MASK       3u

static inline uint32_t xfade_guard_mode_from_pdata_base(uint32_t pdata_addr,
                                                        const uint8_t *sdram_base) {
    if (!xfade_guard_sdram_span_ok(pdata_addr, XFADE_PDATA_MIN_EXTENT, 3u))
        return 0u;
    const uint8_t *pdata = xfade_sdram_translate(pdata_addr, sdram_base);
    return ((uint32_t)pdata[XFADE_PDATA_EXTRA_OFF] >> XFADE_PDATA_MODE_SHIFT) & XFADE_PDATA_MODE_MASK;
}

#define xfade_guard_mode_from_pdata(pdata_addr) \
    xfade_guard_mode_from_pdata_base((pdata_addr), (const uint8_t *)XFADE_SDRAM_DATA_MIN)

/* Post-UI pure-RAM Crossfade arming from pdata[0xb57] (0=Off -> plain release, 1..3 -> 2s/4s/6s). */
static inline int xfade_guard_runtime_enabled(int ui_ready,
                                              uint32_t xfade_mode,
                                              uint8_t session_disabled) {
    return (ui_ready != 0 &&
            xfade_mode != 0u &&
            xfade_mode <= XFADE_PDATA_MODE_MASK &&
            session_disabled == 0u) ? 1 : 0;
}

/* Lazy post-UI-up PCMQueue buffer sync (called only right before 0x23eefc -> 0x1c6dac):
 *   - Captures stock 0x40000 buffer base from pcmq+0x38 before any upgrade.
 *   - Never mutates pcmq unless idle & reconfiguring (pcmq_state == 3 && reconfig_flag == 1).
 *   - When want_big == 0 (pre-UI-up, Crossfade Off, or boot/session disabled), keeps or
 *     restores stock 0x40000 buffer without allocating.
 *   - When want_big != 0, binds 16-byte-aligned 0x140000 buffer via xfade_guard_pcmq_apply_alloc_base.
 */
static inline int xfade_guard_pcmq_sync_config_base(uint32_t pcmq_addr,
                                                    uint8_t pcmq_state,
                                                    uint8_t reconfig_flag,
                                                    int want_big,
                                                    uint32_t raw_alloc_addr,
                                                    uint8_t *sdram_base,
                                                    uint32_t *io_stock_buf_addr,
                                                    uint8_t *io_big_ok,
                                                    uint8_t *io_session_disabled,
                                                    uint32_t *io_alloc_errors) {
    if (!xfade_guard_sdram_span_ok(pcmq_addr, XFADE_PCMQ_EXTENT, 3u)) {
        if (want_big) {
            if (io_session_disabled) *io_session_disabled = 1u;
            if (io_alloc_errors) (*io_alloc_errors)++;
            if (io_big_ok) *io_big_ok = 0u;
        }
        return 0;
    }
    uint8_t *pcmq = xfade_sdram_translate_mut(pcmq_addr, sdram_base);
    if (io_stock_buf_addr && *io_stock_buf_addr == 0u &&
        *(const uint32_t *)(pcmq + 0x4cu) == XFADE_STOCK_PCMQ_BYTES) {
        *io_stock_buf_addr = *(const uint32_t *)(pcmq + 0x38u);
    }
    if (pcmq_state != 3u || reconfig_flag != 1u)
        return (io_big_ok && *io_big_ok != 0u) ? 1 : 0;

    if (!want_big) {
        if (io_stock_buf_addr && *io_stock_buf_addr != 0u &&
            *(const uint32_t *)(pcmq + 0x4cu) != XFADE_STOCK_PCMQ_BYTES) {
            uint32_t sb = *io_stock_buf_addr;
            *(uint32_t *)(pcmq + 0x38u) = sb;
            *(uint32_t *)(pcmq + 0x3cu) = sb;
            *(uint32_t *)(pcmq + 0x44u) = XFADE_STOCK_PCMQ_BYTES;
            *(uint32_t *)(pcmq + 0x48u) = XFADE_STOCK_PCMQ_BYTES;
            *(uint32_t *)(pcmq + 0x4cu) = XFADE_STOCK_PCMQ_BYTES;
            *(uint32_t *)(pcmq + 0x50u) = XFADE_STOCK_PCMQ_BYTES;
        }
        if (io_big_ok)
            *io_big_ok = 0u;
        return 0;
    }

    /* Lazy allocation has not run yet: retain stock queue without latching OOM. */
    if (want_big && raw_alloc_addr == 0u)
        return 0;

    int ok = xfade_guard_pcmq_apply_alloc_base(pcmq_addr, raw_alloc_addr, sdram_base,
                                               io_session_disabled, io_alloc_errors);
    if (!ok && io_stock_buf_addr && *io_stock_buf_addr != 0u) {
        uint32_t sb = *io_stock_buf_addr;
        *(uint32_t *)(pcmq + 0x38u) = sb;
        *(uint32_t *)(pcmq + 0x3cu) = sb;
        *(uint32_t *)(pcmq + 0x44u) = XFADE_STOCK_PCMQ_BYTES;
        *(uint32_t *)(pcmq + 0x48u) = XFADE_STOCK_PCMQ_BYTES;
        *(uint32_t *)(pcmq + 0x4cu) = XFADE_STOCK_PCMQ_BYTES;
        *(uint32_t *)(pcmq + 0x50u) = XFADE_STOCK_PCMQ_BYTES;
    }
    if (io_big_ok)
        *io_big_ok = (uint8_t)ok;
    return ok;
}

#define xfade_guard_pcmq_sync_config(pcmq_addr, st, reconf, want_big, raw_addr, stock_buf, big_ok, sess_dis, alloc_err) \
    xfade_guard_pcmq_sync_config_base((pcmq_addr), (st), (reconf), (want_big), (raw_addr), \
                                      (uint8_t *)XFADE_SDRAM_DATA_MIN, (stock_buf), (big_ok), (sess_dis), (alloc_err))

static inline uint32_t xfade_guard_calc_slots(int xfade_enabled,
                                              uint32_t mode,
                                              uint8_t big_ok,
                                              uint32_t buf_size,
                                              uint32_t chunk_size,
                                              uint32_t *out_slots,
                                              uint32_t *out_total_bytes) {
    uint32_t use_64 = (xfade_enabled != 0 && mode != 0u && big_ok != 0u) ? 1u : 0u;
    uint32_t slots = use_64 ? 64u : 16u;
    uint32_t shift = use_64 ? 6u : 4u;
    if (out_slots) *out_slots = slots;
    if (out_total_bytes) *out_total_bytes = chunk_size << shift;
    return buf_size >> shift;
}

#endif /* SNAPPY_XFADE_GUARDS_H */
