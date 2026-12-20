#include <stdint.h>

/* Classic 7G v2.0.4 (osos_decrypted.bin) verified addresses */
#define USEC_TIMER           (*(volatile uint32_t *)0x3C7000B4u)
#define PLAYER_SINGLETON     (*(uint8_t *volatile *)0x089CA7CCu)

/* Shared ARM-mode interworking bridges @ 0x0BF80B2C (0..4 args) and 0x0BF80B4C (5..8 args)
 * for ALL RetailOS/IRAM calls from Thumb (enforced by build-time Thumb interworking gate). */
#define OS_CALL0(fn)                     (((uint32_t (*)(uint32_t))0x0BF80B2Cu)(fn))
#define OS_CALL1(fn,a)                   (((uint32_t (*)(uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a)))
#define OS_CALL3(fn,a,b,c)               (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c)))
#define OS_CALL5(fn,a,b,c,d,e)           (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B4Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d),(uint32_t)(e)))
#define OS_CALL8(fn,a,b,c,d,e,f,g,h)     (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B4Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d),(uint32_t)(e),(uint32_t)(f),(uint32_t)(g),(uint32_t)(h)))

#define FN_GET_PREFS_MGR()               ((uint8_t *)OS_CALL0(0x0816724Cu))
#define FN_PREFS_MARK_DIRTY(p)           ((void)OS_CALL1(0x08053794u, (p)))
#define FN_ALLOC(sz)                     ((uint8_t *)OS_CALL1(0x0829FEFCu, (sz)))
#define FN_FREE(p)                       ((void)OS_CALL1(0x0829FE4Cu, (p)))
#define FN_IRAM_FREE(p)                  ((void)OS_CALL1(0x220038E8u, (p)))
#define FN_SLEEP_MS(ms)                  ((void)OS_CALL1(0x0809BC68u, (ms)))

#define FN_PCMQ_INST()                   ((uint8_t *)OS_CALL0(0x0802D100u))
#define FN_PCMQ_WRITE(a,b,c,d,e,f,g,h)   ((int)OS_CALL8(0x22006F40u, (a), (b), (c), (d), (e), (f), (g), (h)))
#define FN_PCMQ_RESET(a,b,c)             ((int)OS_CALL3(0x220073B0u, (a), (b), (c)))
#define FN_PCMQ_OPEN(a,b,c)              ((int)OS_CALL3(0x220072CCu, (a), (b), (c)))
#define FN_AUDIO_INST()                  ((uint8_t *)OS_CALL0(0x0802D188u))
#define FN_AUDIO_IS_PLAYING(a)           ((int)OS_CALL1(0x0802D200u, (a)))

#define FN_PQ_GET_NEXT_ITEM(a,b,c,d,e)   ((uint8_t *)OS_CALL5(0x08048D48u, (a), (b), (c), (d), (e)))

#define PCMQ_ACTIVE_FLAG     (*(volatile uint8_t *)0x2200AED5u)

/* AAC PCM timestamps include encoder priming, while the database duration is
 * gapless. An AAC file's 2112 priming samples and AAC frame alignment produce a
 * 178283-frame tail at 44.1 kHz: 1883 frames more than the nominal four seconds.
 * Duration and PCM timestamps are not decoder EOF. Keep the complete tail,
 * including up to 250 ms of timestamp/frame and metadata rounding slack. */
#define XFADE_TAIL_SLACK_MS  250u
#define XFADE_BUF_BYTES      1200000u /* 6.25 s * 48000 * 4 */
#define XFADE_MIN_Q_MS       300u

#define XFADE_IDLE           0u
#define XFADE_ARMED          1u
#define XFADE_CAPTURING      2u
#define XFADE_MIXING         3u

/* The Snappy mode byte owns both the mode and its durable migration tag.
 * Keep the tag in this byte rather than claiming another Preferences field.
 * Old firmware reads the same low two bits; a new choice keeps the tag. */
#define XFADE_PREF_OFFSET    0xB79u
#define XFADE_PREF_TAG       0xA4u
#define XFADE_PREF_TAG_MASK  0xFCu
#define XFADE_DEFAULT_MODE   2u /* 4 seconds */

#define XFADE_MAGIC          0x44414658u /* 'XFAD' */

typedef struct {
    uint32_t magic;          /* +0x00: 'XFAD' */
    uint32_t mode;           /* +0x04: 0=Off, 1=2s, 2=4s, 3=6s */
    uint32_t state;          /* +0x08: 0=IDLE, 1=ARMED, 2=CAPTURING, 3=MIXING */
    uint32_t pcmq_big;       /* +0x0C: 0=128KB(743ms), 1=256KB(1486ms) */
    uint32_t buf_ptr;        /* +0x10: 1.20 MB tail buffer pointer */
    uint32_t captures;       /* +0x14: completed tail captures */
    uint32_t mixes;          /* +0x18: started mixes */
    uint32_t aborts;         /* +0x1C: data-path aborts */
    uint32_t underrun_skips; /* +0x20: aborted captures due to <300ms runway */
    uint32_t resets;         /* +0x24: live PCMQueue::Reset call counter */
    uint32_t drain_us;       /* +0x28: last capture drain duration (us) */
    uint32_t captured_bytes; /* +0x2C: last captured tail bytes */
    uint32_t min_q_ms;       /* +0x30: minimum PCMQueue runway (ms) during last capture */
    uint32_t sr_a;           /* +0x34: Track A sample rate */
    uint32_t dur_a_ms;       /* +0x38: Track A duration (ms) */
    uint32_t supp_reason;    /* +0x3C: 0=armed, 1=off, 2=rep1, 3=eoq, 4=same_tr, 5=same_alb, 6=short_a, 7=short_b, 8=fmt, 9=no_buf, 10=no_big_pcmq */
} xfade_diag_t;

typedef struct {
    xfade_diag_t diag;
    uint8_t *buf;
    uint32_t ring_wr;
    uint32_t ring_rd;
    uint32_t ring_filled;
    uint32_t max_cap;
    uint32_t total_mix;
    uint32_t mix_rd;
    uint32_t cap_a_stream;
    uint32_t mix_stream;
    uint32_t cap_t0_us;
    uint32_t prev_pos_ms;
    uint32_t xf_ms;
    uint32_t dur_a_ms;
    uint32_t sr_a;
    uint8_t  armed_next;
    uint8_t  pcmq_big;
    uint8_t  pcmq_reconfig_pending;
    uint8_t  has_stream;
    uint32_t next_dur_ms;
    uint32_t cur_track_gen;
    uint32_t cap_last_pos_ms;
    uint8_t  saw_eof;
    uint32_t capture_excess_bytes; /* +0x8C: bytes beyond nominal fade length */
    uint32_t capture_first_pos_ms; /* +0x90: first captured PCM timestamp */
} xfade_state_t;

#define XFADE_ST ((xfade_state_t *)0x0BF86000u)

/* 33-entry Q15 equal-power sin(i/32 * pi/2) * 32768 table (max interp err < 0.003 dB) */
static const uint16_t k_eqpow[33] = {
        0,  1608,  3212,  4808,  6393,  7962,  9512, 11039,
    12540, 14010, 15447, 16846, 18205, 19520, 20788, 22006,
    23170, 24279, 25330, 26320, 27246, 28106, 28899, 29622,
    30274, 30853, 31357, 31786, 32138, 32413, 32610, 32729,
    32768
};

static inline int is_sdram_ptr(const void *p) {
    uint32_t a = (uint32_t)p;
    return (a - 0x08000000u) < 0x04000000u;
}

static uint32_t udiv32(uint32_t n, uint32_t d) {
    if (d == 0u) return 0u;
    uint32_t q = 0u, r = 0u;
    for (int i = 31; i >= 0; i--) {
        r = (r << 1) | ((n >> i) & 1u);
        if (r >= d) {
            r -= d;
            q |= (1u << i);
        }
    }
    return q;
}

static void xfade_ensure_init(void) {
    xfade_state_t *st = XFADE_ST;
    if (st->diag.magic == XFADE_MAGIC) return;
    uint32_t *p = (uint32_t *)st;
    for (uint32_t i = 0; i < sizeof(*st) / 4u; i++) p[i] = 0u;
    st->diag.magic = XFADE_MAGIC;
}

/* Return persisted Preferences struct (pref+0x0000..0x0B8F, dirty at +0xB90), or NULL */
static uint8_t *xfade_get_prefs(void) {
    uint8_t *pm = FN_GET_PREFS_MGR();
    if (!is_sdram_ptr(pm)) return (uint8_t *)0;
    uint8_t *sdb = *(uint8_t **)(pm + 0xA8u);
    if (!is_sdram_ptr(sdb)) return (uint8_t *)0;
    uint8_t *prefs = *(uint8_t **)(sdb + 0xF00u);
    if (!is_sdram_ptr(prefs)) return (uint8_t *)0;
    return prefs;
}

uint32_t xfade_get_mode(void);
void xfade_toggle_setting(void);
void xfade_on_track_open(uint8_t *tr);
int xfade_pcm_write(uint8_t *mecca, uint8_t *pcmq, uint32_t chan,
                    int16_t *pcm_buf, uint32_t num_frames, uint32_t *meta4);
int xfade_pcmq_reset(uint8_t *pcmq, uint32_t r1, uint32_t r2);
int xfade_pcmq_open(uint8_t *pcmq, uint32_t r1, uint32_t r2);

/* Fixed entry vector at 0x0BF83000 */
__attribute__((naked, target("arm"), section(".text.entry")))
void xfade_entry_vector(void) {
    __asm__ volatile(
        "b xfade_get_mode\n"        /* +0x00 */
        "b xfade_toggle_setting\n"  /* +0x04 */
        "b xfade_on_track_open\n"   /* +0x08 */
        "b xfade_pcm_write\n"       /* +0x0C */
        "b xfade_pcmq_reset\n"      /* +0x10 */
        "b xfade_pcmq_open\n"       /* +0x14 */
    );
}

uint32_t xfade_get_mode(void) {
    xfade_ensure_init();
    uint8_t *prefs = xfade_get_prefs();
    if (!prefs) return 0u;
    uint8_t *setting = prefs + XFADE_PREF_OFFSET;
    if ((*setting & XFADE_PREF_TAG_MASK) != XFADE_PREF_TAG) {
        *setting = XFADE_PREF_TAG | XFADE_DEFAULT_MODE;
        FN_PREFS_MARK_DIRTY(prefs);
    }
    uint32_t m = (uint32_t)(*setting & 3u);
    XFADE_ST->diag.mode = m;
    return m;
}

/* Reconfigure PCMQueue between 128 KB (32x4KB, stock) and 256 KB (32x8KB, 1486ms).
 * Condition (c): ONLY mutate IRAM/buffer while DMA is stopped! */
__attribute__((noinline, target("arm")))
static void xfade_arm_icache_sync(void) {
    __asm__ volatile(
        "mov r0, #0\n"
        "mcr p15, 0, r0, c7, c10, 4\n"
        "mcr p15, 0, r0, c7, c5, 0\n"
        ::: "r0", "memory"
    );
}

static void xfade_maybe_reconfig_pcmq(uint32_t want_big) {
    xfade_state_t *st = XFADE_ST;
    int need_free_buf = (!want_big && st->buf != (uint8_t *)0);
    if (want_big == (uint32_t)st->pcmq_big && !need_free_buf) {
        st->pcmq_reconfig_pending = 0u;
        return;
    }
    uint8_t *aud = FN_AUDIO_INST();
    if (aud && FN_AUDIO_IS_PLAYING(aud) != 0) {
        st->pcmq_reconfig_pending = 1u;
        return;
    }
    if (need_free_buf) {
        FN_FREE(st->buf);
        st->buf = (uint8_t *)0;
        st->diag.buf_ptr = 0u;
    }
    if (want_big == (uint32_t)st->pcmq_big) {
        st->pcmq_reconfig_pending = 0u;
        return;
    }
    uint8_t *pcmq = FN_PCMQ_INST();
    if (!pcmq) {
        st->pcmq_reconfig_pending = 1u;
        return;
    }

    /* Free existing ring buffer so next PCMQueue::Open allocates the new size */
    void *old_buf = *(void **)pcmq;
    if (old_buf) {
        FN_IRAM_FREE(old_buf);
        *(void **)pcmq = (void *)0;
    }
    PCMQ_ACTIVE_FLAG = 0u;

    /* Patch the 10 lsr #0xC <-> #0xE sites in IRAM PCMQueue (4KB <-> 16KB slots, 32 inline slots) */
    static const uint16_t lsr_offs[10] = {
        0x00D8u, 0x0244u, 0x0318u, 0x04B0u, 0x04E0u,
        0x04E8u, 0x05B8u, 0x05D0u, 0x0628u, 0x0750u
    };
    for (uint32_t i = 0; i < 10u; i++) {
        volatile uint32_t *p = (volatile uint32_t *)(0x22006B00u + lsr_offs[i]);
        uint32_t w = *p & ~0xF80u;
        *p = w | (want_big ? 0x700u : 0x600u);
    }
    /* Patch cmp fp, #0x1000 <-> #0x4000 @ 0x2200711C */
    *(volatile uint32_t *)0x2200711Cu = want_big ? 0xE35B0901u : 0xE35B0A01u;
    /* Patch mov #0x20000 <-> #0x80000 @ 0x220071D4 (SetSampleRate), 0x22007308, 0x22007318, 0x22007414 (128KB <-> 512KB = 2972ms) */
    *(volatile uint32_t *)0x220071D4u = want_big ? 0x23A01702u : 0x23A01802u;
    *(volatile uint32_t *)0x22007308u = want_big ? 0xE3A00702u : 0xE3A00802u;
    *(volatile uint32_t *)0x22007318u = want_big ? 0xE3A01702u : 0xE3A01802u;
    *(volatile uint32_t *)0x22007414u = want_big ? 0xE3A00702u : 0xE3A00802u;

    /* ARM926EJ-S DSB + invalidate I-cache */
    xfade_arm_icache_sync();

    *(uint32_t *)(pcmq + 0x24u) = want_big ? 0x80000u : 0x20000u;
    st->pcmq_big = (uint8_t)want_big;
    st->pcmq_reconfig_pending = 0u;
    st->diag.pcmq_big = want_big;
}

void xfade_toggle_setting(void) {
    xfade_ensure_init();
    uint8_t *prefs = xfade_get_prefs();
    if (!prefs) return;
    uint32_t m = (xfade_get_mode() + 1u) & 3u;
    *(uint8_t *)(prefs + XFADE_PREF_OFFSET) = (uint8_t)(XFADE_PREF_TAG | m);
    FN_PREFS_MARK_DIRTY(prefs);
    XFADE_ST->diag.mode = m;
    if (m == 0u) {
        XFADE_ST->diag.state = XFADE_IDLE;
        XFADE_ST->armed_next = 0u;
    }
    xfade_maybe_reconfig_pcmq(m != 0u ? 1u : 0u);
}

static int xfade_is_consec_album_pair(const uint8_t *tr_a, const uint8_t *tr_b) {
    if (!is_sdram_ptr(tr_a) || !is_sdram_ptr(tr_b)) return 0;
    uint32_t alb_a = *(const uint32_t *)(tr_a + 0x34u);
    uint32_t alb_b = *(const uint32_t *)(tr_b + 0x34u);
    if (alb_a == 0u || alb_a != alb_b) return 0;
    uint8_t comp = (*(const uint8_t *)(tr_a + 0x15u)) | (*(const uint8_t *)(tr_b + 0x15u));
    if ((comp & 2u) == 0u) {
        if (*(const uint32_t *)(tr_a + 0x2Cu) != *(const uint32_t *)(tr_b + 0x2Cu))
            return 0;
    }
    uint16_t da = *(const uint16_t *)(tr_a + 0x88u);
    uint16_t db = *(const uint16_t *)(tr_b + 0x88u);
    uint16_t ta = *(const uint16_t *)(tr_a + 0x84u);
    uint16_t tb = *(const uint16_t *)(tr_b + 0x84u);
    if (da == db) return (ta != 0u && (uint16_t)(ta + 1u) == tb);
    return ((uint16_t)(da + 1u) == db && tb == 1u);
}

static uint32_t xfade_find_cur_entry_id(uint8_t *ctx, const uint8_t *tr) {
    uint8_t *q_hdr = *(uint8_t **)(ctx + 0x40u);
    if (!is_sdram_ptr(q_hdr)) return 0u;
    uint32_t q_cnt = *(const uint16_t *)(q_hdr + 0x2Eu);
    if (q_cnt == 0u || q_cnt > 20000u) return 0u;
    uint32_t sort_key = ((*(const uint8_t *)(ctx + 0x18Cu)) & 1u) ? 2u : *(const uint32_t *)(ctx + 0xC8u);
    if (sort_key > 3u) sort_key = 1u;
    uint8_t *arr = *(uint8_t **)(ctx + 0x3ACu + (sort_key << 2));
    if (!is_sdram_ptr(arr) && sort_key != 1u)
        arr = *(uint8_t **)(ctx + 0x3ACu + 4u);
    if (!is_sdram_ptr(arr)) return 0u;
    uint8_t **entries = (uint8_t **)(arr + 0x10u);
    for (uint32_t i = 0; i < q_cnt; i++) {
        uint8_t *ent = entries[i];
        if (!is_sdram_ptr(ent)) continue;
        if (*(uint8_t **)(ent + 0x20u) == tr)
            return *(const uint32_t *)(ent + 0x10u);
    }
    return 0u;
}

void xfade_on_track_open(uint8_t *tr) {
    xfade_ensure_init();
    xfade_state_t *st = XFADE_ST;
    st->cur_track_gen++;
    uint32_t supp = 3u;

    uint32_t mode = xfade_get_mode();
    if (mode == 0u) {
        if (st->diag.state != XFADE_IDLE) st->diag.state = XFADE_IDLE;
        supp = 1u;
        goto suppress;
    }

    /* Try to apply pending PCMQueue expansion if DMA is currently stopped */
    xfade_maybe_reconfig_pcmq(1u);
    if (!st->pcmq_big) { supp = 10u; goto suppress; }

    /* Lazy-allocate 1.20 MB tail buffer on first track open when On */
    if (!st->buf) {
        uint8_t *b = FN_ALLOC(XFADE_BUF_BYTES);
        if (!is_sdram_ptr(b)) { supp = 9u; goto suppress; }
        st->buf = b;
        st->diag.buf_ptr = (uint32_t)b;
    }
    if (!is_sdram_ptr(tr)) goto suppress;

    uint32_t xf_ms = mode * 2000u; /* 2000, 4000, 6000 */
    uint32_t dur_a = *(const uint32_t *)(tr + 0x5Cu);
    st->diag.dur_a_ms = dur_a;
    if (dur_a < (xf_ms * 2u + 2000u)) { supp = 6u; goto suppress; }

    uint8_t *player = PLAYER_SINGLETON;
    if (!is_sdram_ptr(player)) goto suppress;
    uint8_t *ctx = *(uint8_t **)(player + 0x64u);
    if (!is_sdram_ptr(ctx)) goto suppress;

    /* Repeat flag: ctx+0x184 (u16): 0=Off, 1=All, 2=One */
    if (*(const uint16_t *)(ctx + 0x184u) == 2u) { supp = 2u; goto suppress; }

    uint32_t cur_eid = xfade_find_cur_entry_id(ctx, tr);
    if (cur_eid == 0u) goto suppress;

    /* Stock read-only next-item peek: PlayQueue::GetNextItem(ctx, cur_eid, 0x33, 0, 0) (arg3=0 ascending) */
    uint8_t *next_ent = FN_PQ_GET_NEXT_ITEM(ctx, cur_eid, 0x33u, 0u, 0u);
    if (!is_sdram_ptr(next_ent)) goto suppress;
    uint8_t *next_tr = *(uint8_t **)(next_ent + 0x20u);
    if (!is_sdram_ptr(next_tr)) goto suppress;
    if (next_tr == tr) { supp = 4u; goto suppress; }
    if (xfade_is_consec_album_pair(tr, next_tr)) { supp = 5u; goto suppress; }
    if (*(const uint32_t *)(next_tr + 0x5Cu) < (xf_ms * 2u)) { supp = 7u; goto suppress; }

    st->diag.supp_reason = 0u;
    if (st->diag.state == XFADE_MIXING || st->diag.state == XFADE_CAPTURING) {
        st->armed_next = 1u;
        st->next_dur_ms = dur_a;
    } else {
        st->xf_ms = xf_ms;
        st->dur_a_ms = dur_a;
        st->has_stream = 0u;
        st->armed_next = 0u;
        st->diag.state = XFADE_ARMED;
    }
    return;

suppress:
    st->diag.supp_reason = supp;
    st->armed_next = 0u;
    if (st->diag.state == XFADE_ARMED)
        st->diag.state = XFADE_IDLE;
}

static void xfade_ring_push(xfade_state_t *st, const uint8_t *src, uint32_t n) {
    uint32_t cap = st->max_cap;
    if (n == 0u || cap == 0u) return;
    uint32_t wr = st->ring_wr;
    const uint32_t *s = (const uint32_t *)src;
    uint32_t words = n >> 2;
    for (uint32_t i = 0; i < words; i++) {
        *(uint32_t *)(st->buf + wr) = s[i];
        wr += 4u;
        if (wr == cap) wr = 0u;
    }
    st->ring_wr = wr;
    uint32_t filled = st->ring_filled + n;
    if (filled > cap) filled = cap;
    st->ring_filled = filled;
}

static void xfade_mix_inplace(xfade_state_t *st, int16_t *dst, uint32_t n_bytes) {
    uint32_t total = st->total_mix;
    uint32_t rd = st->mix_rd;
    if (rd >= total) return;
    uint32_t cap = st->max_cap;
    uint32_t rpos = st->ring_rd;
    uint32_t frames = n_bytes >> 2;
    uint32_t rem_frames = (total - rd) >> 2;
    if (frames > rem_frames) frames = rem_frames;

    /* Step LUT once every 64 frames (~1.45 ms) for fast, click-free equal-power curve */
    uint32_t done = 0u;
    while (done < frames) {
        uint32_t blk = frames - done;
        if (blk > 64u) blk = 64u;
        /* idx_q8 in [0..32*256], scaled by >>2 on tot_f to avoid u32 overflow at 6s @ 48kHz */
        uint32_t pos_f = (rd + (done << 2)) >> 2;
        uint32_t tot_f4 = total >> 4;
        uint32_t q8 = (tot_f4 > 0u) ? udiv32(pos_f << 11, tot_f4) : (32u << 8);
        if (q8 > (32u << 8)) q8 = 32u << 8;
        uint32_t idx = q8 >> 8;
        uint32_t frac = q8 & 0xFFu;
        int32_t g_in, g_out;
        if (idx >= 32u) {
            g_in = 32768;
            g_out = 0;
        } else {
            g_in = (int32_t)k_eqpow[idx] + ((((int32_t)k_eqpow[idx + 1u] - (int32_t)k_eqpow[idx]) * (int32_t)frac) >> 8);
            uint32_t oi = 32u - idx;
            g_out = (int32_t)k_eqpow[oi] + ((((int32_t)k_eqpow[oi - 1u] - (int32_t)k_eqpow[oi]) * (int32_t)frac) >> 8);
        }

        for (uint32_t k = 0; k < blk; k++) {
            const int16_t *a = (const int16_t *)(st->buf + rpos);
            int32_t l = ((int32_t)a[0] * g_out + (int32_t)dst[0] * g_in) >> 15;
            int32_t r = ((int32_t)a[1] * g_out + (int32_t)dst[1] * g_in) >> 15;
            if (l > 32767) l = 32767; else if (l < -32768) l = -32768;
            if (r > 32767) r = 32767; else if (r < -32768) r = -32768;
            dst[0] = (int16_t)l;
            dst[1] = (int16_t)r;
            dst += 2;
            rpos += 4u;
            if (rpos >= cap) rpos = 0u;
        }
        done += blk;
    }

    st->ring_rd = rpos;
    st->mix_rd = rd + (done << 2);
    if (st->mix_rd >= total) {
        if (st->armed_next) {
            st->armed_next = 0u;
            st->dur_a_ms = st->next_dur_ms;
            st->has_stream = 1u;
            st->cap_a_stream = st->mix_stream;
            st->diag.state = XFADE_ARMED;
        } else {
            st->diag.state = XFADE_IDLE;
        }
    }
}

static uint32_t xfade_pcmq_buffered_ms(uint8_t *pcmq, uint32_t sr) {
    uint32_t rptr = *(const uint32_t *)(pcmq + 0x08u);
    uint32_t wptr = *(const uint32_t *)(pcmq + 0x0Cu);
    uint32_t sz   = *(const uint32_t *)(pcmq + 0x24u);
    uint32_t used = (wptr >= rptr) ? (wptr - rptr) : (sz - (rptr - wptr));
    /* ms = (used * 1000) / (sr * 4) = (used * 250) / sr */
    return udiv32(used * 250u, sr);
}

/* Flush captured ring unfaded into PCMQueue::Write (underrun-safety fallback) */
static void xfade_flush_tail_unfaded(xfade_state_t *st, uint8_t *pcmq, uint32_t chan,
                                     uint32_t w3, uint32_t pos_ms, uint32_t stream_id) {
    uint32_t filled = st->ring_filled;
    uint32_t cap = st->max_cap;
    uint32_t rpos = (filled == cap) ? st->ring_wr : 0u;
    while (filled > 0u) {
        uint32_t chunk = filled;
        if (chunk > 4096u) chunk = 4096u;
        if (rpos + chunk > cap) chunk = cap - rpos;
        uint32_t frames = chunk >> 2;
        int retries = 0;
        while (FN_PCMQ_WRITE(pcmq, chan, (int16_t *)(st->buf + rpos), frames,
                             w3, pos_ms, 0u, stream_id) != 0) {
            FN_SLEEP_MS(5u);
            if (++retries > 200) return;
        }
        rpos += chunk;
        if (rpos >= cap) rpos = 0u;
        filled -= chunk;
    }
}

int xfade_pcm_write(uint8_t *mecca, uint8_t *pcmq, uint32_t chan,
                    int16_t *pcm_buf, uint32_t num_frames, uint32_t *meta4) {
    xfade_ensure_init();
    xfade_state_t *st = XFADE_ST;
    uint32_t w3        = meta4[0];
    uint32_t pos_ms    = meta4[1];
    uint32_t flags     = meta4[2];
    uint32_t stream_id = meta4[3];

    uint32_t state = st->diag.state;
    if (state == XFADE_IDLE) goto pass_thru;

    uint32_t sr   = *(const uint32_t *)(mecca + 0x2A178u);
    uint32_t bits = *(const uint32_t *)(mecca + 0x2A17Cu);
    uint32_t ch   = *(const uint32_t *)(mecca + 0x2A180u);
    uint32_t bytes = num_frames << 2;

    if (state == XFADE_ARMED) {
        if (!st->has_stream) {
            st->cap_a_stream = stream_id;
            st->has_stream = 1u;
            st->prev_pos_ms = pos_ms;
        }
        if (stream_id == st->cap_a_stream && !(flags & 2u) &&
            (sr == 44100u || sr == 48000u) && ch == 2u && bits == 16u && bytes > 0u) {
            /* Trigger capture when within xf_ms of dur_a_ms */
            if (pos_ms + st->xf_ms >= st->dur_a_ms && pos_ms < st->dur_a_ms + 2000u) {
                uint32_t max_cap = udiv32((st->xf_ms + XFADE_TAIL_SLACK_MS) * sr, 1000u) * 4u;
                if (max_cap > XFADE_BUF_BYTES) max_cap = XFADE_BUF_BYTES;
                st->max_cap = max_cap;
                st->ring_wr = 0u;
                st->ring_rd = 0u;
                st->ring_filled = 0u;
                st->sr_a = sr;
                st->diag.sr_a = sr;
                st->cap_t0_us = USEC_TIMER;
                st->cap_last_pos_ms = pos_ms;
                st->capture_first_pos_ms = pos_ms;
                st->capture_excess_bytes = 0u;
                st->saw_eof = 0u;
                st->diag.min_q_ms = 9999u;
                st->diag.state = XFADE_CAPTURING;
                state = XFADE_CAPTURING;
            }
        }
        if (state == XFADE_ARMED) {
            st->prev_pos_ms = pos_ms;
            goto pass_thru;
        }
    }

    if (state == XFADE_CAPTURING) {
        /* Track A real decoder EOF emits a 0-frame flags&2 chunk right before Track B's flags&1 chunk:
         * remember saw_eof and attach flags|=2 to Track B's first mixed chunk so PCMQueue::Read fires
         * 0x22007260 (Now Playing flip + play_count increment + 0:00 reset) right at fade start! */
        if ((flags & 2u) && stream_id == st->cap_a_stream) {
            st->saw_eof = 1u;
            return 0;
        }

        /* Real decoder boundary reached: Track B's exact first chunk */
        if ((flags & 1u) || stream_id != st->cap_a_stream) {
            if (st->saw_eof) {
                flags |= 2u;
                st->saw_eof = 0u;
            }
            st->diag.drain_us = USEC_TIMER - st->cap_t0_us;
            st->diag.captured_bytes = st->ring_filled;
            uint32_t nominal = udiv32(st->xf_ms, 1000u) * st->sr_a * 4u;
            st->capture_excess_bytes = st->ring_filled > nominal ? st->ring_filled - nominal : 0u;
            if (sr == st->sr_a && ch == 2u && bits == 16u && st->ring_filled >= 4096u) {
                st->total_mix = st->ring_filled;
                st->ring_rd = (st->ring_filled == st->max_cap) ? st->ring_wr : 0u;
                st->mix_rd = 0u;
                st->mix_stream = stream_id;
                st->prev_pos_ms = pos_ms;
                st->diag.captures++;
                st->diag.mixes++;
                st->diag.state = XFADE_MIXING;
                if (bytes > 0u) xfade_mix_inplace(st, pcm_buf, bytes);
            } else {
                st->diag.state = XFADE_IDLE;
                st->diag.aborts++;
            }
            goto pass_thru;
        }

        /* Data-path jump check during capture (e.g. user scrub) */
        if ((pos_ms + 1000u) < st->cap_last_pos_ms || pos_ms > (st->cap_last_pos_ms + 2000u)) {
            st->diag.state = XFADE_IDLE;
            st->diag.aborts++;
            goto pass_thru;
        }
        st->cap_last_pos_ms = pos_ms;

        /* Condition (a) Runway safety: if remaining PCMQueue < 300 ms, flush tail unfaded & skip fade */
        uint32_t q_ms = xfade_pcmq_buffered_ms(pcmq, st->sr_a);
        if (q_ms < st->diag.min_q_ms) st->diag.min_q_ms = q_ms;
        if (q_ms < XFADE_MIN_Q_MS) {
            st->diag.underrun_skips++;
            st->diag.drain_us = USEC_TIMER - st->cap_t0_us;
            st->diag.state = XFADE_IDLE;
            xfade_flush_tail_unfaded(st, pcmq, chan, w3, pos_ms, stream_id);
            goto pass_thru;
        }

        /* Never overwrite unplayed Track A samples. If metadata is outside the
         * bounded slack, preserve source order by falling back to unfaded audio. */
        if (bytes > st->max_cap - st->ring_filled) {
            st->diag.state = XFADE_IDLE;
            st->diag.aborts++;
            xfade_flush_tail_unfaded(st, pcmq, chan, w3, pos_ms, stream_id);
            goto pass_thru;
        }
        /* Buffer the complete Track A tail through its real decoder boundary. */
        if (bytes > 0u) xfade_ring_push(st, (const uint8_t *)pcm_buf, bytes);
        return 0;
    }

    if (state == XFADE_MIXING) {
        /* Data-path-only abort checks: new track, stream change, format mismatch, or scrub jump */
        if ((flags & 1u) || (flags & 2u) || stream_id != st->mix_stream ||
            sr != st->sr_a || ch != 2u || bits != 16u ||
            (pos_ms + 1000u) < st->prev_pos_ms || pos_ms > (st->prev_pos_ms + 2000u)) {
            st->diag.state = XFADE_IDLE;
            st->armed_next = 0u;
            st->diag.aborts++;
        } else {
            st->prev_pos_ms = pos_ms;
            if (bytes > 0u) xfade_mix_inplace(st, pcm_buf, bytes);
        }
    }

pass_thru:
    return FN_PCMQ_WRITE(pcmq, chan, pcm_buf, num_frames, w3, pos_ms, flags, stream_id);
}

int xfade_pcmq_reset(uint8_t *pcmq, uint32_t r1, uint32_t r2) {
    xfade_ensure_init();
    xfade_state_t *st = XFADE_ST;
    st->diag.resets++;
    /* Abort active capture/mix on manual skip/seek/stop, but preserve XFADE_ARMED
     * (UpdateSoundCheck arms the new track just before PCMQueue::Reset flushes the old one). */
    if (st->diag.state == XFADE_CAPTURING || st->diag.state == XFADE_MIXING) {
        st->diag.state = XFADE_IDLE;
        st->armed_next = 0u;
    } else if (st->diag.state == XFADE_ARMED) {
        st->has_stream = 0u;
    }
    return FN_PCMQ_RESET(pcmq, r1, r2);
}

int xfade_pcmq_open(uint8_t *pcmq, uint32_t r1, uint32_t r2) {
    xfade_ensure_init();
    xfade_maybe_reconfig_pcmq(xfade_get_mode() != 0u ? 1u : 0u);
    return FN_PCMQ_OPEN(pcmq, r1, r2);
}
