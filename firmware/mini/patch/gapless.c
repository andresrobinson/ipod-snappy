/*
 * AAC Gapless Audio Playback Patch for Stock iPod Mini 2G (Firmware-7.2.6.1 / PP5020)
 *
 * Architecture:
 *  1. hook_mhit_parsed (0x000b0470): captures pregap (+0xb8), samplecount (+0xbc),
 *     postgap (+0xc8) from the already-read 0xf4-byte mhit stack buffer.
 *  2. hook_location_parsed (0x000b2104): hashes the track's ASCII ipod_path suffix
 *     and stores (hash -> pregap, samplecount) in a 16,384-slot table at 0x00350000.
 *  3. hook_decode_loop (0x0010d39c): replaces stock IRAM decode loop (0x4001b914) for
 *     AAC gapless tracks with a 4-slot COP decode pipeline + 8 KB PCM Repacker FIFO
 *     that skips `pregap` samples, truncates at `pregap + samplecount`, and packs
 *     Track A's tail and Track B's head back-to-back into fixed-size 4096-byte DMA buffers.
 *  4. hook_eof_drain (0x0010d4b8), hook_eof_stop (0x0010d4c0), hook_dma_reset (0x0010cf00):
 *     suppress DMA drain/stop/reset on seamless same-sample-rate track transitions.
 */

#if !defined(PATCH_GAPLESS) && !defined(PATCH_NOWPLAYING) && !defined(PATCH_HOLDSELECT) && !defined(PATCH_LIVE_FB)
#define PATCH_GAPLESS
#define PATCH_NOWPLAYING
#define PATCH_HOLDSELECT
#endif

#include <stdint.h>
#include "stock_mini_2g.h"
#include "gapless_logic.h"

/* ---- Stock Mini 7.2.6.1 function addresses ---- */
typedef void (*fn_mhit_post_t)(void *mhit, uint32_t read_len, uint32_t hdr_len);
typedef int  (*fn_set_loc_t)(void *track, const char *path, uint32_t len);
typedef void (*fn_dma_reset_t)(void *pcmq, uint32_t a, uint32_t b);
typedef void (*fn_decode_loop_t)(uint8_t *engine, uint32_t *codec);
typedef void (*fn_engine_void_t)(uint8_t *engine);
typedef int  (*fn_engine_int_t)(uint8_t *engine, uint32_t arg);
typedef uint32_t (*fn_get_speed_t)(uint8_t *engine);
typedef uint32_t (*fn_pcmq_reinit_t)(void *pcmq, uint32_t frame_bytes);
typedef void (*fn_pcmq_acquire_t)(void *pcmq, uint8_t **out_buf);
typedef void (*fn_pcmq_commit_t)(void *pcmq);
typedef void (*fn_pcmq_wake_t)(void *pcmq);
typedef void (*fn_pcmq_start_t)(void *pcmq);
typedef int  (*fn_iram_poll_t)(uint8_t *engine, uint32_t *codec);
typedef void (*fn_sleep_yield_t)(void);
typedef int  (*fn_cache_op_t)(int unused, int invalidate);

#define STOCK_MHIT_POST      ((fn_mhit_post_t)0x0003f4c4)
#define STOCK_SET_LOCATION   ((fn_set_loc_t)0x000a693c)
#define STOCK_DMA_RESET      ((fn_dma_reset_t)0x00109f8c)
#define STOCK_PCMQ_REINIT    ((fn_pcmq_reinit_t)0x00143c80)
#define STOCK_DECODE_LOOP    ((fn_decode_loop_t)0x00020c28)
#define STOCK_EOF_DRAIN      ((fn_engine_void_t)0x0010dd90)
#define STOCK_EOF_STOP       ((fn_engine_void_t)0x0010dce0)
typedef int  (*fn_pcmq_empty_t)(void *pcmq);
typedef void (*fn_pcmq_void_t)(void *pcmq);
typedef uint32_t (*fn_set_vol_t)(uint8_t *engine, uint32_t vol);
typedef void (*fn_cstr_to_pstr_t)(const char *cstr, void *pstr, uint32_t max_len);
#define STOCK_SET_VOL        ((fn_set_vol_t)0x001467f4)
#define STOCK_CSTR_TO_PSTR   ((fn_cstr_to_pstr_t)0x00045d80)
#define STOCK_PCMQ_FLUSH     ((fn_pcmq_void_t)0x0014e8b8)
#define STOCK_CHECK_PENDING  ((fn_engine_int_t)0x00123dc8)
#define STOCK_PCMQ_IS_EMPTY  ((fn_pcmq_empty_t)0x001238d0)
#define STOCK_CACHE_FLUSH    ((fn_sleep_yield_t)0x000642b8)

/* PP5020 hardware cache flush + invalidate with IRQ/FIQ masked (mirrors Apple 0x003241c4..0x00324204) */
#ifdef PATCH_GAPLESS
static inline void pp5020_cache_flush_inv(void) {
    uint32_t cpsr;
    __asm__ volatile(
        "mrs %0, cpsr\n"
        "orr r12, %0, #0xc0\n"
        "msr cpsr_c, r12\n"
        : "=r"(cpsr) :: "r12", "memory"
    );
    *(volatile uint32_t *)0xf000f044u |= 6u;
#ifdef PATCH_XFADE2
    extern void hook_xf2_cache(void);
    hook_xf2_cache();
    __asm__ volatile("msr cpsr_c,%0" :: "r"(cpsr) : "memory");
    for (uint32_t a=0x10000000u; a<0x10002000u; a+=256u) {
        __asm__ volatile("orr r12,%0,#0xc0\nmsr cpsr_c,r12" :: "r"(cpsr) : "r12","memory");
        for (unsigned i=0; i<256; i+=16) (void)*(volatile uint8_t *)(a+i);
        __asm__ volatile("msr cpsr_c,%0" :: "r"(cpsr) : "memory");
    }
#else
    while (*(volatile uint32_t *)0x6000c000u & 0x8000u) {
    }
    for (uint32_t a = 0x10000000u; a < 0x10002000u; a += 16u) {
        (void)*(volatile uint8_t *)a;
    }
    __asm__ volatile("msr cpsr_c, %0\n" :: "r"(cpsr) : "memory");
#endif
}
#endif
#if defined(PATCH_GAPLESS) && defined(PATCH_XFADE2)
static void __attribute__((noinline)) xf2_drain_cache_flush(void) {
    pp5020_cache_flush_inv();
}
#endif

typedef uint32_t (*fn_create_task_t)(const char *name, void (*fn)(void), uint32_t arg,
                                     uint32_t prio, uint32_t stack_sz, uint32_t a, uint32_t b);
typedef void (*fn_post_key_t)(int keycode, int is_down, int is_isr);
typedef void (*fn_post_event_t)(void *ev, int is_isr);
typedef void (*fn_np_adjust_rating_t)(uint8_t *np, int delta);
typedef int  (*fn_np_handle_event_t)(uint8_t *np, void *event);
typedef const void *(*fn_get_view_res_t)(uint32_t tag, int res_id);
typedef int  (*fn_commit_rating_t)(void *db, uint32_t track_idx, void *rec);
typedef void (*fn_lcd_blit_t)(void *a, int32_t *rect, int c);

typedef uint8_t *(*fn_get_root_win_t)(void);
#define STOCK_GET_ROOT_WIN     ((fn_get_root_win_t)0x0006966c)
#define STOCK_CREATE_TASK      ((fn_create_task_t)0x00098928)
#define STOCK_POST_KEY         ((fn_post_key_t)0x000a5ecc)
#define STOCK_POST_EVENT       ((fn_post_event_t)0x000a5ea4)
#define STOCK_NP_ADJUST_RATING ((fn_np_adjust_rating_t)0x0003c7e8)
#define STOCK_NP_HANDLE_EVENT  ((fn_np_handle_event_t)0x0007d060)
#define STOCK_GET_VIEW_RES     ((fn_get_view_res_t)0x0006f6a0)
#define STOCK_COMMIT_RATING    ((fn_commit_rating_t)0x000c3ef4)
#define STOCK_LCD_BLIT         ((fn_lcd_blit_t)0x000bd464)
#define PP5020_USEC_TIMER      (*(volatile uint32_t *)0x60005010u)
#ifdef PATCH_B12_TIMING
volatile uint32_t g_b12_usb_usec;
#endif
#ifdef PATCH_RATE_SWITCH_TEST
volatile uint32_t g_rate_test_usec;
#endif

#define KEY_PLAY               0x10
#define KEY_MENU               0x6e
#define KEY_SELECT             0x6f
#define EV_KEY_PRESS_AND_HOLD  0x6b502648u /* 'kP&H' */

typedef void (*fn_timer_set_t)(void *timer, uint32_t ms);
#define STOCK_TIMER_SET      ((fn_timer_set_t)0x0009a8d0)

#if defined(DEV_AUTOPLAY) || defined(PATCH_SCREENDUMP)
typedef uint32_t (*fn_sem_create_t)(uint32_t init_count);
typedef void (*fn_sem_wait_t)(uint32_t sem);
typedef void (*fn_timer_init_t)(void *timer, uint32_t sem, uint32_t a, uint32_t b);
typedef void (*fn_timer_start_t)(void *timer);
#define STOCK_SEM_CREATE     ((fn_sem_create_t)0x00098578)
#define STOCK_SEM_WAIT       ((fn_sem_wait_t)0x0009aa7c)
#define STOCK_TIMER_INIT     ((fn_timer_init_t)0x0009a5f0)
#define STOCK_TIMER_START    ((fn_timer_start_t)0x0009a908)
#endif

/* IRAM helpers used by stock 0x4001b914 */
#define IRAM_GET_SPEED       ((fn_get_speed_t)0x4001b8c0)
#define IRAM_PCMQ_ACQUIRE    ((fn_pcmq_acquire_t)0x4001da50)
#define IRAM_PCMQ_COMMIT     ((fn_pcmq_commit_t)0x4001b4f0)
#define IRAM_PCMQ_WAKE       ((fn_pcmq_wake_t)0x4001b4bc)
#define IRAM_PCMQ_START      ((fn_pcmq_start_t)0x4001b400)
#define IRAM_PCMQ_RESUME     ((fn_pcmq_start_t)0x4001b408)
#define IRAM_POLL_MSG        ((fn_iram_poll_t)0x4001b5b4)
#define IRAM_YIELD           ((fn_sleep_yield_t)0x4001b410)

#ifdef PATCH_GAPLESS
static inline void *mini_vcall_ptr(uint32_t *obj, uint32_t slot_off) {
    uint32_t vtable = *obj;
    int32_t rel = *(int32_t *)(vtable + slot_off);
    return (void *)((vtable + (uint32_t)rel) & ~3u);
}

static inline int codec_decode_frame(uint32_t *codec, uint8_t *buf, uint32_t frame_bytes) {
    typedef int (*fn_t)(uint32_t *, uint8_t *, uint32_t);
    return ((fn_t)mini_vcall_ptr(codec, 0x0c))(codec, buf, frame_bytes);
}

/* Both status vcalls must use the XF2 Thumb bridge. An ARM sibling
 * branch would forward a Thumb LR to a stock MOV pc,lr. */
#ifdef PATCH_XFADE2
__attribute__((target("thumb")))
#endif
static inline int codec_is_frame_ready(uint32_t *codec) {
    typedef int (*fn_t)(uint32_t *);
    return ((fn_t)mini_vcall_ptr(codec, 0x10))(codec);
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb")))
#endif
static inline int codec_is_eof(uint32_t *codec) {
    typedef int (*fn_t)(uint32_t *);
    return ((fn_t)mini_vcall_ptr(codec, 0x14))(codec);
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb")))
#endif
static inline void codec_close(uint32_t *codec) {
    typedef void (*fn_t)(uint32_t *);
    ((fn_t)mini_vcall_ptr(codec, 0x08))(codec);
}

static inline uint32_t codec_get_frame_bytes(uint32_t *codec) {
    typedef uint32_t (*fn_t)(uint32_t *);
    return ((fn_t)mini_vcall_ptr(codec, 0x20))(codec);
}
#endif

/* ---- Runtime state in .bss (0x00350000 .. 0x0038efff, 252 KB) ---- */
#define GAPLESS_MAGIC      0x4741504Cu /* "GAPL" */
#define HASH_SLOTS         16384u      /* 192 KB -> supports up to 16,383 tracks with open addressing */
#define MAX_FRAME_BYTES    16384u      /* AAC=4096 B, MP3=4608 B, ALAC=16384 B (4096 stereo 16-bit samples) */
#define SCRATCH_SLOTS      8u          /* 8 x 16384 B = 128 KB ring (in SDRAM heap via STOCK_MALLOC) */
#define FIFO_CAP           32768u      /* 2 x MAX_FRAME_BYTES repacker FIFO (in SDRAM heap) */
#define MFIL_CACHE_SLOTS   32u         /* Maps MFIL virtual object ptr -> (pregap, samplecount) */

typedef struct {
    uint32_t key;
    uint32_t pregap;
    uint32_t samplecount;
#ifdef PATCH_XFADE2
    uint32_t source_key;
#endif
} gapless_entry_t;

#ifdef PATCH_XFADE2
/* Crossfade seconds, 0 = Off or Preferences not read yet. The CPU sets it with
 * the menu word; both cores read it uncached (spare word of xf2_watch_line). */
extern volatile uint32_t g_xf2_fade_sec;
__asm__(".equ g_xf2_fade_sec, xf2_watch_line + 0x14000010\n.global g_xf2_fade_sec");
#define xf2_fade_sec() g_xf2_fade_sec
#define XF_CFG_FADE_SEC xf2_fade_sec()
static void xf2_fade_load(uint32_t m) {
    g_xf2_fade_sec = (0x0624u >> (4u * (((m >> 26) & 1u) | ((m >> 13) & 2u)))) & 15u;
}
#include "xfade2_failsafe.h"
#include "xfade_policy.h"
#if defined(PATCH_CROSSFADE)
/* This build plays without overlap until the new engine is armed. */
#define xf2_legacy_crossfade_path() 0
#endif
#endif

extern uint32_t __patch_bss_start;
extern uint32_t __patch_bss_end;

static uint32_t g_magic;
#ifdef PATCH_GAPLESS
static uint32_t g_pending_pregap;
static uint32_t g_pending_samplecount;

/* Seamless transition state across Track A -> Track B */
static uint32_t g_seamless_active;
static uint32_t g_last_samplerate;
static uint32_t g_last_frame_bytes;
static uint32_t g_last_slot_bytes;
static uint32_t g_fifo_len;
static uint32_t g_ring_wr;
static uint32_t g_ring_rd;
static uint16_t g_ring_off[SCRATCH_SLOTS];
static uint16_t g_ring_len[SCRATCH_SLOTS];
#endif
#ifdef PATCH_NOWPLAYING
static uint8_t g_star_drawn;
#endif
#if defined(PATCH_HOLDSELECT) || defined(PATCH_NOOTG)
static volatile uint8_t g_hold_sel_consumed;
#endif
#ifdef PATCH_HOLDSELECT
static volatile uint8_t g_rate_toggle_pending;
static volatile uint32_t g_rate_toggle_tick;
#endif
#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT)
#define FILTER_NONE         0u
#define FILTER_COMPILATIONS 1u
#define FILTER_LIKED        2u
#define FILTER_ARTIST         3u
#define FILTER_ALBUM          4u
#define FILTER_RECENTLY_ADDED 5u
static volatile uint8_t g_db_filter_mode;
static volatile uint8_t g_artists_browse;
static volatile uint8_t g_queue_dirty;
static uint8_t *g_last_db;
#endif
#if defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_CROSSFADE) || defined(PATCH_RADIO) || defined(PATCH_COMPILATIONS) || defined(PATCH_FASTSLIDE)
#define MENU_BIT_FASTSLIDE     (1u << 20)
#define MENU_BIT_EXTRAS        (1u << 21)
#define MENU_BIT_AUDIOBOOKS    (1u << 23)
#define MENU_BIT_PODCASTS      (1u << 28)
#define MENU_BIT_COMPOSERS     (1u << 29)
#define STR_PODCASTS_SET_ID    0x00007fe1u
#define STR_PODCASTS_LABEL_ID  0x00007fe0u
#define STR_COMPOSERS_SET_ID   0x00007fdfu
#define STR_COMPOSERS_LABEL_ID 0x00007fdeu
#define STR_AUDIOBOOKS_SET_ID  0x00007fdbu
#define STR_AUDIOBOOKS_LABEL_ID 0x00007fdau
#define STR_FASTSLIDE_SET_ID   0x00007fd9u
#define STR_FASTSLIDE_LABEL_ID 0x00007fd8u
#ifndef PATCH_XFADE2
static const char k_str_podcasts_set[]   = "Podcasts";
static const char k_str_composers_set[]  = "Composers";
static const char k_str_audiobooks_set[] = "Audiobooks";
#ifdef PATCH_FASTSLIDE
static const char k_str_fastslide_set[]  = "Fast Slide";
#endif
#endif
static uint32_t g_last_menu_mask = 0x0b181201u;
#endif
#if defined(PATCH_GAPLESS) || defined(PATCH_CROSSFADE)
typedef void *(*fn_stock_malloc_t)(uint32_t size);
#define STOCK_MALLOC           ((fn_stock_malloc_t)0x000fb7b0u)
#endif
#ifdef PATCH_XFADE2
static uint32_t __attribute__((unused,target("thumb"))) gapless_udiv64_32(uint64_t num, uint32_t den) {
#else
static uint32_t __attribute__((unused)) gapless_udiv64_32(uint64_t num, uint32_t den) {
#endif
    uint32_t q = 0u;
    uint64_t r = 0u;
    for (int i = 63; i >= 0; i--) {
        r = (r << 1) | ((num >> i) & 1u);
        if (r >= (uint64_t)den) {
            r -= (uint64_t)den;
            if (i < 32) q |= (1u << i);
        }
    }
    return q;
}

#ifdef PATCH_CROSSFADE
#define STR_CROSSFADE_SET_ID   0x00007fe8u
#define STR_CROSSFADE_LABEL_ID 0x00007fe7u
#define MENU_BIT_CROSSFADE     (1u << 26)
#ifndef PATCH_XFADE2
static const char k_str_crossfade[] = "Crossfade";
#endif
#define xfade_udiv64_32 gapless_udiv64_32

#define XFADE_SEC              2u
#define XFADE_MAX_BYTES        (48000u * XFADE_SEC * 4u) /* 384,000 B (2.0s @ 48kHz / 2.18s @ 44.1kHz) */

typedef struct {
    uint32_t magic;            /* 0x58464431 ("XFD1") */
    uint32_t captures;         /* non-continuous tails captured */
    uint32_t mixes;            /* Track B crossfade intros completed */
    uint32_t skips_continuous; /* continuous album-in-order joins skipped (0 ms gapless) */
    uint32_t last_len_bytes;   /* bytes captured in last tail */
    uint32_t last_mix_us;      /* max µs per 1024-frame mix chunk */
    uint32_t last_next_ok;     /* 1 = next join is non-continuous, 0 = continuous/end */
    uint32_t buf_ptr;          /* malloc'd g_xfade_buf address */
} xfade_telem_t;

volatile xfade_telem_t g_xfade_telem;
#ifdef PATCH_CROSSFADE
static uint8_t *g_xfade_buf;
static uint8_t g_ring_mode[8]; /* 0=normal -> g_fifo, 1=tail -> g_xfade_buf, 2=intro mix */
#endif
static volatile uint8_t g_xfade_next_ok;
static volatile uint8_t g_has_next_track; /* B06/B10b: 1 if playlist has a next track (even if AudioQueue holds 1 slot) */
static uint8_t g_xfade_pending;
static uint32_t g_xfade_len;
static uint32_t g_xfade_rd;
static uint32_t g_xfade_total;
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) xf2_prepare_next(const uint8_t *,const uint8_t *,const uint8_t *);
#endif

#ifdef PATCH_CROSSFADE
/* 65-entry Q15 quarter-sine LUT: sin(pi/2 * i / 64) * 32767 for equal-power crossfade */
static const uint16_t k_xfade_sin_q15[65] = {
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

#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) xfade_sin_q15(uint32_t t_q15) {
#else
static inline uint32_t xfade_sin_q15(uint32_t t_q15) {
#endif
    if (t_q15 >= 32768u) return 32767u;
    uint32_t idx = t_q15 >> 9;          /* 0..63 */
    uint32_t frac = t_q15 & 511u;       /* 0..511 */
    uint32_t y0 = k_xfade_sin_q15[idx];
    uint32_t y1 = k_xfade_sin_q15[idx + 1u];
    return y0 + (((y1 - y0) * frac) >> 9);
}

#endif /* PATCH_CROSSFADE */

/* Ram-only continuous-join detector at track start:
 * Uses the proven (album, album_artist) slot table (loudness_lookup_album_slot) on the
 * playback Track object (entry+0x20, dbid at +0xe0, track_num at +0x84, disc_num at +0x88).
 * Returns 1 if Track A -> Track B should crossfade (non-continuous join),
 * or 0 if last track in queue or continuous album-in-order join (keep 0 ms gapless).
 */
#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint16_t loudness_lookup_album_slot(uint32_t tid);
#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void loudness_flush_pending(void);

static uint8_t xfade_eval_next_ok(const uint8_t *ctrl, const uint8_t *cur_entry, const uint8_t *cur_tr) {
    g_has_next_track = 0u;
    if (ctrl == (const uint8_t *)0 || cur_entry == (const uint8_t *)0 || cur_tr == (const uint8_t *)0) {
        return 0u;
    }
    loudness_flush_pending();
    const uint8_t *q = *(const uint8_t *const *)(ctrl + 0x2a4u);
    if (q == (const uint8_t *)0) return 0u;
    const uint8_t *q_hdr = *(const uint8_t *const *)(q + 0x24u);
    if (q_hdr == (const uint8_t *)0) return 0u;
    uint16_t q_len = *(const uint16_t *)(q_hdr + 0x2eu);

    const uint8_t *prefs = *(const uint8_t *const *)ctrl;
    uint8_t repeat_mode = (prefs != (const uint8_t *)0) ? prefs[0x1cu] : 0u;
    /* Repeat One is seamless in legacy mode. Armed XF2 uses the same
     * consecutive-track rule as every other boundary. */
    if (repeat_mode == 2u) {
        g_has_next_track = 1u;
#ifdef PATCH_XFADE2
        if (xf2_fs_hooks_armed()) return 1u;
#endif
        return 0u;
    }
    if (q_len < 2u) {
        if (repeat_mode == 1u && q_len == 1u) g_has_next_track = 1u;
#ifdef PATCH_XFADE2
        if (xf2_fs_hooks_armed()) return g_has_next_track;
#endif
        return 0u;
    }

    int sort_key = ctrl[0x233u] ? 4 : 39;
    int rev = ctrl[0x233u] ? 0 : (int)((q[0xe5u] >> 1) & 1u);
    int cur_idx = ((int (*)(const void *, int, int))0x0006ec8c)(cur_entry, sort_key, rev);
    if (cur_idx < 0) return 0u;
    int next_idx = cur_idx + 1;
    if (next_idx >= (int)q_len) {
        if (repeat_mode == 1u) {
            next_idx = 0; /* Repeat = All: wrap last -> first */
        } else {
            return 0u;    /* Repeat = Off: true last track in queue (g_has_next_track stays 0 -> B06) */
        }
    }
    g_has_next_track = 1u;

#if !defined(PATCH_XFADE2)
    uint8_t shuf_on  = (prefs != (const uint8_t *)0) ? prefs[0x20u] : 0u;
    uint8_t shuf_alb = (prefs != (const uint8_t *)0) ? prefs[0x92u] : 0u;
#endif

    const uint8_t *next = ((const uint8_t *(*)(const void *, int, int, int))0x0006b614)(
        q, sort_key, rev, next_idx);
    const uint8_t *ntr = next ? *(const uint8_t *const *)(next + 0x20u) : (const uint8_t *)0;
#ifdef PATCH_XFADE2
    if (!ntr && xf2_fs_hooks_armed()) return 1u;
#endif
    if (ntr == (const uint8_t *)0) return 0u;
#if defined(PATCH_XFADE2)
    if (xf2_fs_hooks_armed()) {
        xf2_prepare_next(ctrl, next, ntr);
    }
#endif
    uint32_t cur_dbid = *(const uint32_t *)(cur_tr + 0xe0u);
    uint32_t next_dbid = *(const uint32_t *)(ntr + 0xe0u);
#if defined(PATCH_XFADE2)
    if (!xf2_fs_hooks_armed())
#endif
    {
        extern uint8_t loudness_lookup_fmt_sr(uint32_t tid);
        uint8_t cf = loudness_lookup_fmt_sr(cur_dbid);
        uint8_t nf = loudness_lookup_fmt_sr(next_dbid);
        if (!snappy_xfade_fmt_sr_ok(cf, nf)) return 0u;
    }

#if !defined(PATCH_XFADE2)
    if (shuf_on != 0u && shuf_alb == 0u) return 1u;
    if ((q[0xe4u] & 1u) != 0u && !(shuf_on != 0u && shuf_alb != 0u)) return 1u;
#endif

    uint16_t cur_slot = loudness_lookup_album_slot(cur_dbid);
#ifdef PATCH_XFADE2
    uint16_t next_slot = loudness_lookup_album_slot(next_dbid);
    {
#else
    if (cur_slot != 0u && loudness_lookup_album_slot(next_dbid) == cur_slot) {
#endif
        uint16_t cur_trk = *(const uint16_t *)(cur_tr + 0x84u);
        uint16_t cur_disc = *(const uint16_t *)(cur_tr + 0x88u);
        uint16_t ntrk = *(const uint16_t *)(ntr + 0x84u);
        uint16_t ndisc = *(const uint16_t *)(ntr + 0x88u);
#if defined(PATCH_XFADE2)
        if (xf_album_gapless_join(cur_slot, next_slot, cur_disc, ndisc, cur_trk, ntrk)) {
#else
        if (cur_disc == ndisc &&
            ((cur_trk > 0u && cur_trk + 1u == ntrk) || (cur_trk == 0u && ntrk == 0u))) {
#endif
            g_xfade_telem.skips_continuous += 1u;
            return 0u;
        }
    }
    return 1u;
}
#endif
#ifdef PATCH_HOLDSELECT
static volatile uint8_t g_popup_src;       /* 1 = Now Playing, 2 = Song List */
static volatile uint8_t g_popup_is_liked;  /* 1 = rating 100 ("Unlike"), 0 = ("Like") */
static volatile uint8_t g_popup_snap_pending;
static uint8_t *g_popup_tr;                /* target TrackRecord * */
static int32_t g_popup_prev_title_str;
static uint32_t g_popup_prev_title_cls;
static uint16_t g_popup_artist[128];
static uint32_t g_popup_artist_len;
static uint16_t g_popup_album[128];
static uint32_t g_popup_album_len;
#endif

#ifdef DEV_AUTOPLAY
static uint32_t g_dbg_hits;
static uint32_t g_dbg_misses;
static uint32_t g_dbg_inserts;

static inline char hex_digit(uint32_t v) {
    v &= 0xfu;
    return (char)(v < 10u ? ('0' + v) : ('A' + (v - 10u)));
}

/* Update the 7-byte "Version" label at 0x001a0aa8 in RAM with live telemetry: "HxxMyy!" */
static void update_about_telemetry(void) {
    volatile char *lbl = (volatile char *)0x001a0aa8;
    lbl[0] = 'H';
    lbl[1] = hex_digit(g_dbg_hits >> 4);
    lbl[2] = hex_digit(g_dbg_hits);
    lbl[3] = 'M';
    lbl[4] = hex_digit(g_dbg_misses >> 4);
    lbl[5] = hex_digit(g_dbg_misses);
    lbl[6] = '!';
    lbl[7] = '\0';
}
#endif

#ifdef PATCH_GAPLESS
#define ALAC_CODEC_VTABLE      0x00024460u
static uint8_t *g_scratch_buf; /* SCRATCH_SLOTS * MAX_FRAME_BYTES (128 KB, 32-byte aligned in SDRAM heap) */
static uint8_t *g_fifo_buf;    /* FIFO_CAP (32 KB, 32-byte aligned in SDRAM heap) */
static inline uint8_t *scratch_slot(uint32_t slot) {
    return g_scratch_buf + (slot * MAX_FRAME_BYTES);
}
static void ensure_gapless_bufs(void) {
    if (g_scratch_buf == (uint8_t *)0) {
        uint8_t *raw = (uint8_t *)STOCK_MALLOC(SCRATCH_SLOTS * MAX_FRAME_BYTES + FIFO_CAP + 64u);
        if (raw != (uint8_t *)0) {
            uint32_t aligned = ((uint32_t)raw + 31u) & ~31u;
            g_scratch_buf = (uint8_t *)aligned;
            g_fifo_buf = (uint8_t *)(aligned + SCRATCH_SLOTS * MAX_FRAME_BYTES);
        }
    }
}
static uint32_t g_table_key[HASH_SLOTS];
static uint32_t g_table_samplecount[HASH_SLOTS];
static uint16_t g_table_pregap[HASH_SLOTS];
static gapless_entry_t g_mfil_cache[MFIL_CACHE_SLOTS];
static uint32_t g_mfil_wr;
#endif

/* Reloaded fresh from flash on EVERY boot (cold or warm); guards against stale .bss before force_bss_init() */
static volatile uint32_t g_boot_inited = 0x11111111u;

#ifdef PATCH_XFADE2
static void xf2_reset_controls(void);
#endif
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) force_bss_init(void) {
#else
static void force_bss_init(void) {
#endif
#ifdef PATCH_XFADE2
    /* Revoke authorization before clearing any owner, even on re-entry. */
    g_boot_inited = 0;
    xf2_watch_stop();
    g_xf2_host_state = XF2_HOST_IDLE;
#endif
    uint32_t *p = &__patch_bss_start;
    while (p < &__patch_bss_end) {
        *p++ = 0;
    }
#ifdef PATCH_XFADE2
    STOCK_CACHE_FLUSH(); /* before any store through the uncached alias */
    xf2_reset_controls();
#endif
    g_magic = GAPLESS_MAGIC;
    g_boot_inited = 0xCAFEBABEu;
    STOCK_CACHE_FLUSH();
#ifdef PATCH_XFADE2
    /* Keep an ARM return address inside the stock flush. */
    __asm__ volatile("" ::: "memory");
#endif
}

static void __attribute__((unused)) ensure_bss_init(void) {
    if (g_magic == GAPLESS_MAGIC) {
        return;
    }
    force_bss_init();
}

#ifdef PATCH_HEAP_DIAG9
#include "heap_diag9.h"
#endif
#ifdef PATCH_HEAP_DIAG10
#include "heap_diag10.h"
#endif

#ifdef PATCH_LOUDNESS
#define STOCK_STREAM_READ    ((int (*)(void *, uint32_t *, void *))0x00039ba8u)
#define STOCK_STREAM_SKIP    ((int (*)(void *, int32_t))0x0003134cu)
#define STOCK_READER_READ    ((int (*)(void *, void *, uint32_t))0x0004b8d8u)
#define STOCK_PATH_TO_FSREF  ((int (*)(const void *, void *))0x0006e940u)
#define STOCK_FS_OPEN        ((int (*)(const void *, uint32_t, uint32_t, int32_t *))0x0008ea68u)
#define STOCK_FS_READ        ((int (*)(int32_t, void *, uint32_t, uint32_t, uint32_t *))0x0008ead4u)
#define STOCK_FS_CLOSE       ((int (*)(int32_t))0x0008e9c8u)
#define STOCK_SET_SOUNDCHECK ((int (*)(void *, uint32_t))0x000d56b8u)

#define LOUD_ALBUM_SLOTS SNAPPY_LOUD_ALBUM_SLOTS
#define LOUD_TID_SLOTS   SNAPPY_LOUD_TID_SLOTS
#define AART_MAX_STRS    SNAPPY_AART_MAX_STRS
#define AART_POOL_CAP    SNAPPY_AART_POOL_CAP

typedef struct {
    uint32_t key;
    uint32_t total_dur_ms;
    uint64_t weighted_sc;
} loud_album_t;

typedef struct {
    uint16_t tid_lo;
    uint16_t alb_slot; /* 1-based index into g_loud_albums, 0 = empty */
} loud_tid_t;

typedef struct {
    loud_album_t albums[LOUD_ALBUM_SLOTS];
    loud_tid_t   tids[LOUD_TID_SLOTS];
    uint16_t     aart_by_loud_slot[LOUD_TID_SLOTS];
    uint8_t      fmt_sr_by_slot[LOUD_TID_SLOTS];
    uint16_t     aart_chars[AART_POOL_CAP];
    uint16_t     aart_off[AART_MAX_STRS];
    uint8_t      aart_len[AART_MAX_STRS];
    uint32_t     aart_hash[AART_MAX_STRS];
} loud_tables_t;

static loud_tables_t *g_lt;
#ifdef PATCH_XFADE2
static loud_tables_t * __attribute__((target("thumb"))) loud_ensure_tables(void) {
#else
static loud_tables_t *loud_ensure_tables(void) {
#endif
    if (g_lt == (loud_tables_t *)0) {
        g_lt = (loud_tables_t *)STOCK_MALLOC(sizeof(loud_tables_t));
        if (g_lt != (loud_tables_t *)0) {
            uint32_t *p = (uint32_t *)g_lt;
            for (uint32_t i = 0u; i < (sizeof(loud_tables_t) / 4u); i++) p[i] = 0u;
        }
    }
    return g_lt;
}
#define g_loud_albums       (g_lt->albums)
#define g_loud_tids         (g_lt->tids)
#define g_aart_by_loud_slot (g_lt->aart_by_loud_slot)
#define g_fmt_sr_by_slot    (g_lt->fmt_sr_by_slot)
#define g_aart_chars        (g_lt->aart_chars)
#define g_aart_off          (g_lt->aart_off)
#define g_aart_len          (g_lt->aart_len)
#define g_aart_hash         (g_lt->aart_hash)

static uint32_t g_loud_pending_tid;
static uint32_t g_loud_pending_dur_ms;
static uint32_t g_loud_pending_sc;
static uint8_t  g_loud_pending_comp;
static uint8_t  g_loud_pending_fmt_sr;
static uint32_t g_loud_cur_mhod_type;
static uint32_t g_loud_alb_hash;
static uint32_t g_loud_art_hash;
static uint32_t g_loud_aart_hash;
static uint16_t g_loud_pending_aart_id;
static uint16_t g_aart_cnt;
static uint16_t g_aart_used_chars;

#ifdef PATCH_XFADE2 /* same code; the test image has no room for copies */
#define aart_fold_ci snappy_fold_u16_ci
#else
static inline uint16_t aart_fold_ci(uint16_t c) {
    if (c >= (uint16_t)'A' && c <= (uint16_t)'Z') return (uint16_t)(c + 32u);
    if (c >= 0x00C0u && c <= 0x00DEu && c != 0x00D7u) return (uint16_t)(c + 32u);
    return c;
}
#endif

static uint16_t aart_intern(const uint8_t *buf, uint32_t byte_len, uint32_t h) {
    if (buf == (const uint8_t *)0 || byte_len < 2u || h == 0u) return 0u;
    if (loud_ensure_tables() == (loud_tables_t *)0) return 0u;
    uint32_t n = byte_len >> 1;
    uint32_t start = 0u;
    while (start < n) {
        uint16_t c = (uint16_t)buf[start * 2u] | ((uint16_t)buf[start * 2u + 1u] << 8);
        if (c == 0u) return 0u;
        if (c > 0x20u) break;
        start++;
    }
    uint32_t len = 0u;
    while (start + len < n && len < 127u) {
        uint16_t c = (uint16_t)buf[(start + len) * 2u] |
                     ((uint16_t)buf[(start + len) * 2u + 1u] << 8);
        if (c == 0u) break;
        len++;
    }
    if (len == 0u) return 0u;
    for (uint32_t i = 0u; i < g_aart_cnt; i++) {
        if (g_aart_hash[i] == h && g_aart_len[i] == len) {
            const uint16_t *ex = &g_aart_chars[g_aart_off[i]];
            uint32_t eq = 1u;
            for (uint32_t k = 0u; k < len; k++) {
                uint16_t c = (uint16_t)buf[(start + k) * 2u] |
                             ((uint16_t)buf[(start + k) * 2u + 1u] << 8);
                if (aart_fold_ci(ex[k]) != aart_fold_ci(c)) {
                    eq = 0u;
                    break;
                }
            }
            if (eq) return (uint16_t)(i + 1u);
        }
    }
    if (g_aart_cnt >= AART_MAX_STRS ||
        (uint32_t)g_aart_used_chars + len > AART_POOL_CAP) {
        return 0u;
    }
    uint32_t idx = g_aart_cnt;
    uint32_t off = g_aart_used_chars;
    for (uint32_t k = 0u; k < len; k++) {
        g_aart_chars[off + k] = (uint16_t)buf[(start + k) * 2u] |
                                ((uint16_t)buf[(start + k) * 2u + 1u] << 8);
    }
    g_aart_off[idx] = (uint16_t)off;
    g_aart_len[idx] = (uint8_t)len;
    g_aart_hash[idx] = h;
    g_aart_used_chars = (uint16_t)(off + len);
    g_aart_cnt = (uint16_t)(idx + 1u);
    return g_aart_cnt;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint16_t aart_lookup_tr(const uint8_t *tr) {
    if (tr == (const uint8_t *)0 || g_lt == (loud_tables_t *)0) return 0u;
    uint32_t tid = *(const uint32_t *)(tr + 0xe0u);
    if (tid == 0u) return 0u;
    uint16_t tlo = (uint16_t)(tid & 0xffffu);
    uint32_t tidx = (tid * 2654435761u) >> (32u - 14u);
    for (uint32_t p = 0u; p < 256u; p++) {
        uint32_t s = (tidx + p) & (LOUD_TID_SLOTS - 1u);
        uint16_t slot1 = g_loud_tids[s].alb_slot;
        uint16_t aid = g_aart_by_loud_slot[s];
        if (slot1 == 0u && aid == 0u) return 0u;
        if (g_loud_tids[s].tid_lo == tlo) {
            return aid;
        }
    }
    return 0u;
}

/* Hook at 0x0004c688 (replaces bl 0x74b28 in FilterTrack Artist match) and helper for
 * Browse Artist / Hold-Select: returns MHOD 22 (album_artist) when non-empty, else MHOD 4.
 */
#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) tr_get_eff_artist_body(
    const uint8_t *tr, const uint16_t **out_s, uint32_t *out_len);
uint32_t hook_tr_get_eff_artist(const uint8_t *tr, const uint16_t **out_s, uint32_t *out_len) {
    return tr_get_eff_artist_body(tr, out_s, out_len);
}
static uint32_t __attribute__((target("thumb"),noinline)) tr_get_eff_artist_body(
    const uint8_t *tr, const uint16_t **out_s, uint32_t *out_len) {
#else
uint32_t hook_tr_get_eff_artist(const uint8_t *tr, const uint16_t **out_s, uint32_t *out_len) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && tr != (const uint8_t *)0) {
        uint16_t aid = aart_lookup_tr(tr);
        if (aid >= 1u && aid <= g_aart_cnt) {
            if (out_s != (const uint16_t **)0) *out_s = &g_aart_chars[g_aart_off[aid - 1u]];
            if (out_len != (uint32_t *)0) *out_len = (uint32_t)g_aart_len[aid - 1u];
            return 0u;
        }
    }
    return ((uint32_t (*)(const void *, const uint16_t **, uint32_t *))0x00074b28)(
        tr, out_s, out_len);
}

#ifdef PATCH_XFADE2
#define udiv64_32 gapless_udiv64_32
#else
static uint32_t udiv64_32(uint64_t num, uint32_t den) {
    if (den == 0u) return 0u;
    uint32_t q = 0u;
    uint64_t rem = 0u;
    for (int i = 63; i >= 0; i--) {
        rem = (rem << 1) | ((num >> i) & 1u);
        if (rem >= (uint64_t)den) {
            rem -= (uint64_t)den;
            if (i < 32) q |= (1u << i);
        }
    }
    return q;
}
#endif

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint32_t fnv1a_utf16_ci(const uint8_t *buf, uint32_t byte_len) {
    if (buf == (const uint8_t *)0 || byte_len < 2u) return 0u;
    uint32_t h = 2166136261u;
    uint32_t n = byte_len & ~1u;
    if (n > 256u) n = 256u;
    for (uint32_t i = 0u; i < n; i += 2u) {
        uint8_t lo = buf[i];
        uint8_t hi = buf[i + 1u];
        if (lo == 0u && hi == 0u) break;
        if (hi == 0u && lo >= 'A' && lo <= 'Z') lo = (uint8_t)(lo + ('a' - 'A'));
        h ^= lo;
        h *= 16777619u;
        if (hi != 0u) {
            h ^= hi;
            h *= 16777619u;
        }
    }
    return h ? h : 1u;
}

static void loudness_flush_pending(void) {
    uint32_t tid = g_loud_pending_tid;
    if (tid != 0u && (g_loud_alb_hash != 0u || g_loud_pending_aart_id != 0u) &&
        loud_ensure_tables() != (loud_tables_t *)0) {
        uint16_t slot1 = 0u;
        if (g_loud_alb_hash != 0u) {
            /* Group by album + album artist (fallback to track artist, or compilation sentinel) */
            uint32_t art_key = g_loud_aart_hash;
            if (art_key == 0u) {
                art_key = g_loud_pending_comp ? 0xC011A710u : g_loud_art_hash;
            }
            uint32_t alb_key = (g_loud_alb_hash * 16777619u) ^ art_key;
            if (alb_key == 0u) alb_key = 1u;

            uint32_t idx = alb_key & (LOUD_ALBUM_SLOTS - 1u);
            for (uint32_t p = 0u; p < LOUD_ALBUM_SLOTS; p++) {
                uint32_t s = (idx + p) & (LOUD_ALBUM_SLOTS - 1u);
                if (g_loud_albums[s].key == 0u || g_loud_albums[s].key == alb_key) {
                    g_loud_albums[s].key = alb_key;
                    if (g_loud_pending_sc > 0u && g_loud_pending_sc < 0xffffu && g_loud_pending_dur_ms > 0u) {
                        g_loud_albums[s].weighted_sc += (uint64_t)g_loud_pending_sc * (uint64_t)g_loud_pending_dur_ms;
                        g_loud_albums[s].total_dur_ms += g_loud_pending_dur_ms;
                    }
                    slot1 = (uint16_t)(s + 1u);
                    break;
                }
            }
        }
        if (slot1 != 0u || g_loud_pending_aart_id != 0u || g_loud_pending_fmt_sr != 0u) {
            uint16_t tlo = (uint16_t)(tid & 0xffffu);
            uint32_t tidx = (tid * 2654435761u) >> (32u - 14u);
            for (uint32_t p = 0u; p < 256u; p++) {
                uint32_t s = (tidx + p) & (LOUD_TID_SLOTS - 1u);
                if ((g_loud_tids[s].alb_slot == 0u && g_aart_by_loud_slot[s] == 0u && g_fmt_sr_by_slot[s] == 0u) ||
                    g_loud_tids[s].tid_lo == tlo) {
                    g_loud_tids[s].tid_lo = tlo;
                    g_loud_tids[s].alb_slot = slot1;
                    g_aart_by_loud_slot[s] = g_loud_pending_aart_id;
                    g_fmt_sr_by_slot[s] = g_loud_pending_fmt_sr;
                    break;
                }
            }
        }
    }
    g_loud_pending_tid = 0u;
    g_loud_pending_dur_ms = 0u;
    g_loud_pending_sc = 0u;
    g_loud_pending_comp = 0u;
    g_loud_pending_fmt_sr = 0u;
    g_loud_alb_hash = 0u;
    g_loud_art_hash = 0u;
    g_loud_aart_hash = 0u;
    g_loud_pending_aart_id = 0u;
}

static uint16_t loudness_lookup_album_slot(uint32_t tid) {
    if (tid == 0u || g_lt == (loud_tables_t *)0) return 0u;
    uint16_t tlo = (uint16_t)(tid & 0xffffu);
    uint32_t tidx = (tid * 2654435761u) >> (32u - 14u);
    for (uint32_t p = 0u; p < 256u; p++) {
        uint32_t s = (tidx + p) & (LOUD_TID_SLOTS - 1u);
        uint16_t slot1 = g_loud_tids[s].alb_slot;
        if (slot1 == 0u && g_aart_by_loud_slot[s] == 0u && g_fmt_sr_by_slot[s] == 0u) return 0u;
        if (g_loud_tids[s].tid_lo == tlo) {
            return slot1;
        }
    }
    return 0u;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb")))
#endif
uint8_t loudness_lookup_fmt_sr(uint32_t tid) {
    if (tid == 0u || g_lt == (loud_tables_t *)0) return 0u;
    uint16_t tlo = (uint16_t)(tid & 0xffffu);
    uint32_t tidx = (tid * 2654435761u) >> (32u - 14u);
    for (uint32_t p = 0u; p < 256u; p++) {
        uint32_t s = (tidx + p) & (LOUD_TID_SLOTS - 1u);
        uint16_t slot1 = g_loud_tids[s].alb_slot;
        uint8_t fs = g_fmt_sr_by_slot[s];
        if (slot1 == 0u && g_aart_by_loud_slot[s] == 0u && fs == 0u) return 0u;
        if (g_loud_tids[s].tid_lo == tlo) return fs;
    }
    return 0u;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint16_t loudness_album_sc_from_slot(uint16_t slot1) {
    if (g_lt == (loud_tables_t *)0 || slot1 == 0u || slot1 > LOUD_ALBUM_SLOTS) return 0u;
    const loud_album_t *a = &g_loud_albums[slot1 - 1u];
    if (a->total_dur_ms == 0u) return 0u;
    uint32_t avg = udiv64_32(a->weighted_sc + (uint64_t)(a->total_dur_ms >> 1), a->total_dur_ms);
    if (avg < 1u) avg = 1u;
    if (avg > 65534u) avg = 65534u;
    return (uint16_t)avg;
}

/* Decide at track start whether the current track is playing as part of an album in order:
 * - Shuffle must be off on the active play queue (q->flags & 1 == 0; catches Settings > Shuffle,
 *   Shuffle Songs, and Shuffle Liked).
 * - Previous or next queued track must belong to the same (album, album_artist) with consecutive
 *   track numbers on the same disc (or both track_num == 0 if untagged).
 */
#ifdef PATCH_SCREENDUMP
volatile uint32_t g_loud_dbg[16];
#endif

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static int loudness_is_album_context(const uint8_t *ctrl, const uint8_t *cur_entry,
                                     const uint8_t *cur_tr, uint16_t cur_slot1) {
    if (ctrl == (const uint8_t *)0 || cur_entry == (const uint8_t *)0 ||
        cur_tr == (const uint8_t *)0 || cur_slot1 == 0u) {
        return 0;
    }
    const uint8_t *prefs = *(const uint8_t *const *)ctrl;
    /* Real Shuffle state from SetShuffle (0x000c66cc): prefs[0x20]=enabled, prefs[0x92]=albums.
     * Shuffle == Songs (on && !albums) -> always track gain; Shuffle == Albums -> album gain.
     * Also check active queue shuffle bit q[0xe4]&1 (set by 0x000d93bc -> 0x000c4c20) when not
     * Shuffle == Albums (catches Main Menu Shuffle Songs / Shuffle Liked when Settings Shuffle=Off).
     */
    uint8_t shuf_on  = (prefs != (const uint8_t *)0) ? prefs[0x20u] : 0u;
    uint8_t shuf_alb = (prefs != (const uint8_t *)0) ? prefs[0x92u] : 0u;
    if (shuf_on != 0u && shuf_alb == 0u) return 0;
    const uint8_t *q = *(const uint8_t *const *)(ctrl + 0x2a4u);
    if (q == (const uint8_t *)0) return 0;
    if ((q[0xe4u] & 1u) != 0u && !(shuf_on != 0u && shuf_alb != 0u)) return 0;

    const uint8_t *q_hdr = *(const uint8_t *const *)(q + 0x24u);
    if (q_hdr == (const uint8_t *)0) return 0;
    uint16_t q_len = *(const uint16_t *)(q_hdr + 0x2eu);
    if (q_len < 2u) return 0;

    int sort_key = ctrl[0x233u] ? 4 : 39;
    int rev = ctrl[0x233u] ? 0 : (int)((q[0xe5u] >> 1) & 1u);
    int cur_idx = ((int (*)(const void *, int, int))0x0006ec8c)(cur_entry, sort_key, rev);
#ifdef PATCH_SCREENDUMP
    g_loud_dbg[8] = (uint32_t)cur_idx;
    g_loud_dbg[9] = *(const uint32_t *)(q + 0xa8u);
#endif
    if (cur_idx < 0 || cur_idx >= (int)q_len) return 0;

    uint16_t cur_trk = *(const uint16_t *)(cur_tr + 0x84u);
    uint16_t cur_disc = *(const uint16_t *)(cur_tr + 0x88u);

    if (cur_idx > 0) {
        const uint8_t *prev = ((const uint8_t *(*)(const void *, int, int, int))0x0006b614)(
            q, sort_key, rev, cur_idx - 1);
        const uint8_t *ptr = prev ? *(const uint8_t *const *)(prev + 0x20u) : (const uint8_t *)0;
        if (ptr != (const uint8_t *)0) {
            uint32_t pdbid = *(const uint32_t *)(ptr + 0xe0u);
            if (loudness_lookup_album_slot(pdbid) == cur_slot1) {
                uint16_t ptrk = *(const uint16_t *)(ptr + 0x84u);
                uint16_t pdisc = *(const uint16_t *)(ptr + 0x88u);
                if (pdisc == cur_disc &&
                    ((cur_trk > 0u && ptrk + 1u == cur_trk) || (cur_trk == 0u && ptrk == 0u))) {
                    return 1;
                }
            }
        }
    }
    if (cur_idx + 1 < (int)q_len) {
        const uint8_t *next = ((const uint8_t *(*)(const void *, int, int, int))0x0006b614)(
            q, sort_key, rev, cur_idx + 1);
        const uint8_t *ntr = next ? *(const uint8_t *const *)(next + 0x20u) : (const uint8_t *)0;
#ifdef PATCH_SCREENDUMP
        g_loud_dbg[10] = (uint32_t)next;
        g_loud_dbg[11] = ntr ? *(const uint32_t *)(ntr + 0xe0u) : 0xdead0003u;
#endif
        if (ntr != (const uint8_t *)0) {
            uint32_t ndbid = *(const uint32_t *)(ntr + 0xe0u);
            if (loudness_lookup_album_slot(ndbid) == cur_slot1) {
                uint16_t ntrk = *(const uint16_t *)(ntr + 0x84u);
                uint16_t ndisc = *(const uint16_t *)(ntr + 0x88u);
                if (ndisc == cur_disc &&
                    ((cur_trk > 0u && cur_trk + 1u == ntrk) || (cur_trk == 0u && ntrk == 0u))) {
                    return 1;
                }
            }
        }
    }
    return 0;
}

#if 0 /* ReplayGain disk scan disabled: synchronous disk I/O at track start stalls gapless joins */
/* Convert signed ReplayGain centi-dB (e.g. -724 for -7.24 dB) to Apple Sound Check
 * linear power: sc = 1000 * 10^(-gain_db / 10). Clamped to [1, 65534].
 */
static uint16_t rg_cdb_to_sc(int32_t cdb) {
    /* Q16 tables for 10^(k/10) (k=0..9 dB) and 10^(k/100) (k=0..9 * 0.1 dB) */
    static const uint32_t k_pow10_db[10] = {
        65536u, 82505u, 103868u, 130762u, 164619u,
        207243u, 260904u, 328458u, 413504u, 520570u
    };
    static const uint32_t k_pow10_01db[10] = {
        65536u, 67063u, 68625u, 70223u, 71859u,
        73533u, 75246u, 76999u, 78793u, 80628u
    };
    /* x_cdb = -cdb (positive x_cdb means attenuation -> sc > 1000) */
    int32_t x = -cdb;
    if (x > 1800) x = 1800;   /* -18 dB -> sc ~ 63096 */
    if (x < -1800) x = -1800; /* +18 dB -> sc ~ 16 */
    int neg = 0;
    if (x < 0) {
        neg = 1;
        x = -x;
    }
    /* Round centi-dB to tenths of a dB without hardware divide */
    uint32_t ux = (uint32_t)(x + 5);
    uint32_t tens = 0u, ones = 0u, frac = 0u;
    while (ux >= 1000u) { ux -= 1000u; tens++; }
    while (ux >= 100u)  { ux -= 100u;  ones++; }
    while (ux >= 10u)   { ux -= 10u;   frac++; }

    /* mag_q16 = 10^(x / 10) in Q16 */
    uint64_t mag = (uint64_t)k_pow10_db[ones] * (uint64_t)k_pow10_01db[frac];
    mag >>= 16;
    while (tens > 0u) {
        mag *= 10u;
        tens--;
    }
    uint32_t sc;
    if (!neg) {
        /* sc = 1000 * mag_q16 / 65536 */
        uint64_t num = mag * 1000u + 32768u;
        sc = (uint32_t)(num >> 16);
    } else {
        /* sc = 1000 * 65536 / mag_q16 */
        uint32_t den = (uint32_t)mag;
        if (den == 0u) return 1000u;
        sc = udiv64_32(((uint64_t)1000u << 16) + (den >> 1), den);
    }
    if (sc < 1u) sc = 1u;
    if (sc > 65534u) sc = 65534u;
    return (uint16_t)sc;
}

static uint8_t ascii_lo(uint8_t c) {
    return (c >= 'A' && c <= 'Z') ? (uint8_t)(c + ('a' - 'A')) : c;
}

static int parse_rg_db_after(const uint8_t *buf, uint32_t len, uint32_t pos, int32_t *out_cdb) {
    /* Skip NUL / MP4 data atom header (up to 28 bytes) to reach '+', '-', or digit */
    uint32_t end = pos + 28u;
    if (end > len) end = len;
    uint32_t i = pos;
    while (i < end) {
        uint8_t c = buf[i];
        if (c == '+' || c == '-' || (c >= '0' && c <= '9')) break;
        i++;
    }
    if (i >= end) return 0;
    int neg = 0;
    if (buf[i] == '-') { neg = 1; i++; }
    else if (buf[i] == '+') { i++; }
    if (i >= len || buf[i] < '0' || buf[i] > '9') return 0;
    int32_t whole = 0;
    while (i < len && buf[i] >= '0' && buf[i] <= '9') {
        whole = whole * 10 + (int32_t)(buf[i] - '0');
        if (whole > 30) return 0;
        i++;
    }
    int32_t frac = 0;
    if (i < len && buf[i] == '.') {
        i++;
        if (i < len && buf[i] >= '0' && buf[i] <= '9') {
            frac += (int32_t)(buf[i] - '0') * 10;
            i++;
            if (i < len && buf[i] >= '0' && buf[i] <= '9') {
                frac += (int32_t)(buf[i] - '0');
            }
        }
    }
    int32_t cdb = whole * 100 + frac;
    *out_cdb = neg ? -cdb : cdb;
    return 1;
}

static void scan_rg_chunk(const uint8_t *buf, uint32_t len, uint16_t *alb_sc, uint16_t *trk_sc) {
    static const char k_rg_alb[] = "replaygain_album_gain";
    static const char k_rg_trk[] = "replaygain_track_gain";
    if (len < 24u) return;
    for (uint32_t i = 0u; i + 22u < len; i++) {
        if (ascii_lo(buf[i]) != 'r' || ascii_lo(buf[i + 1u]) != 'e') continue;
        if (*alb_sc == 0u) {
            uint32_t k = 0u;
            while (k < 21u && ascii_lo(buf[i + k]) == (uint8_t)k_rg_alb[k]) k++;
            if (k == 21u) {
                int32_t cdb = 0;
                if (parse_rg_db_after(buf, len, i + 21u, &cdb)) {
                    *alb_sc = rg_cdb_to_sc(cdb);
                }
            }
        }
        if (*trk_sc == 0u) {
            uint32_t k = 0u;
            while (k < 21u && ascii_lo(buf[i + k]) == (uint8_t)k_rg_trk[k]) k++;
            if (k == 21u) {
                int32_t cdb = 0;
                if (parse_rg_db_after(buf, len, i + 21u, &cdb)) {
                    *trk_sc = rg_cdb_to_sc(cdb);
                }
            }
        }
        if (*alb_sc != 0u && *trk_sc != 0u) return;
    }
}

static void loudness_read_replaygain(uint32_t tid) {
    g_loud_rg_cached_tid = tid;
    g_loud_rg_album_sc = 0u;
    g_loud_rg_track_sc = 0u;
    if (g_loud_last_pstr[0] == 0u) return;

    uint8_t fsref[264];
    for (uint32_t i = 0u; i < sizeof(fsref); i++) fsref[i] = 0u;
    if (STOCK_PATH_TO_FSREF(g_loud_last_pstr, fsref) != 0) return;

    int32_t fd = -1;
    if (STOCK_FS_OPEN(fsref, 0x64617461u /* 'data' */, 1u, &fd) != 0 || fd < 0) return;

    /* Read up to 48 KiB in 1024 B chunks with 64 B overlap across chunk boundaries */
    uint8_t buf[64 + 1024];
    uint32_t carry = 0u;
    for (uint32_t blk = 0u; blk < 48u; blk++) {
        uint32_t nread = 0u;
        if (STOCK_FS_READ(fd, buf + carry, 1024u, 0u, &nread) != 0 || nread == 0u) break;
        uint32_t total = carry + nread;
        scan_rg_chunk(buf, total, &g_loud_rg_album_sc, &g_loud_rg_track_sc);
        if (g_loud_rg_album_sc != 0u && g_loud_rg_track_sc != 0u) break;
        if (nread < 1024u) break;
        carry = (total >= 64u) ? 64u : total;
        for (uint32_t i = 0u; i < carry; i++) {
            buf[i] = buf[total - carry + i];
        }
    }
    STOCK_FS_CLOSE(fd);
}
#endif /* 0 */

/* Hook at 0x000b0750 (replaces bl 0x3f4c4): record current MHOD type */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) mhod_hdr_body(uint8_t *mhod_hdr, uint32_t read_len, uint32_t hdr_len);
void hook_mhod_hdr(uint8_t *mhod_hdr, uint32_t read_len, uint32_t hdr_len) {
    mhod_hdr_body(mhod_hdr, read_len, hdr_len);
}
static void mhod_hdr_body(uint8_t *mhod_hdr, uint32_t read_len, uint32_t hdr_len) {
#else
void hook_mhod_hdr(uint8_t *mhod_hdr, uint32_t read_len, uint32_t hdr_len) {
#endif
    ensure_bss_init();
    if (mhod_hdr != (uint8_t *)0 && read_len >= 16u) {
        g_loud_cur_mhod_type = *(const uint32_t *)(mhod_hdr + 0x0cu);
    } else {
        g_loud_cur_mhod_type = 0u;
    }
    STOCK_MHIT_POST(mhod_hdr, read_len, hdr_len);
}

/* Hook at 0x000b2164 (replaces bl 0x4b8d8): hash Album (3) & Artist (4) UTF-16LE strings */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) mhod_str_read_body(void *reader, void *buf, uint32_t len);
int hook_mhod_str_read(void *reader, void *buf, uint32_t len) {
    return mhod_str_read_body(reader, buf, len);
}
static int mhod_str_read_body(void *reader, void *buf, uint32_t len) {
#else
int hook_mhod_str_read(void *reader, void *buf, uint32_t len) {
#endif
    int ret = STOCK_READER_READ(reader, buf, len);
    if (ret == 0 && g_boot_inited == 0xCAFEBABEu && buf != (void *)0 && len >= 2u) {
        if (g_loud_cur_mhod_type == 3u) {
            g_loud_alb_hash = fnv1a_utf16_ci((const uint8_t *)buf, len);
        } else if (g_loud_cur_mhod_type == 4u) {
            g_loud_art_hash = fnv1a_utf16_ci((const uint8_t *)buf, len);
        }
    }
    return ret;
}

/* Hook at 0x000b0a30 (replaces bl 0x3134c): read & hash MHOD 22 (Album Artist) */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) mhod_skip_body(void *, int32_t);
int hook_mhod_skip(void *file, int32_t skip) {
    return mhod_skip_body(file, skip);
}
static int mhod_skip_body(void *file, int32_t skip) {
#else
int hook_mhod_skip(void *file, int32_t skip) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && g_loud_cur_mhod_type == 22u && skip > 16) {
        uint32_t hdr[4];
        uint32_t n = 16u;
        int r = STOCK_STREAM_READ(file, &n, hdr);
        if (r != 0) return r;
        skip -= (int32_t)n;
        uint32_t slen = hdr[1];
        if (slen > (uint32_t)skip) slen = (uint32_t)skip;
        uint32_t to_read = (slen <= 256u) ? slen : 256u;
        if (to_read >= 2u) {
            uint8_t tmp[256];
            n = to_read;
            r = STOCK_STREAM_READ(file, &n, tmp);
            if (r != 0) return r;
            skip -= (int32_t)n;
            g_loud_aart_hash = fnv1a_utf16_ci(tmp, n);
            g_loud_pending_aart_id = aart_intern(tmp, n, g_loud_aart_hash);
        }
        if (skip <= 0) return 0;
    }
    return STOCK_STREAM_SKIP(file, skip);
}

#ifdef PATCH_XFADE2
static uint16_t g_xf2_ring_gain[8];
static uint8_t g_xf2_ring_bits[8];
static uint32_t g_xf2_decode_bits;
static uint32_t g_xf2_session_live;
static void __attribute__((target("thumb"),noinline)) xf2_cancel(uint8_t *);
static uint32_t g_xf2_decode_gain;
static int __attribute__((target("thumb"),noinline)) xf2_capture_decode_gain(uint8_t *,uint32_t *);
static void xf2_drain(uint8_t *);
static int xf2_dma_starved(uint8_t *engine);
static void __attribute__((target("thumb"),noinline)) xf2_gain_copy(uint8_t *,const uint8_t *,uint32_t,uint32_t,uint32_t);
static void xf2_mark_buffer(uint8_t *);
static int xf2_on(void);
static void __attribute__((target("thumb"),noinline)) xf2_track(void *,uint8_t *ctrl);
static void __attribute__((target("thumb"),noinline)) xf2_open_mark(uint32_t step);
static void __attribute__((target("thumb"),noinline)) xf2_decode_tag(uint32_t tag);
static void __attribute__((target("thumb"),noinline)) xf2_cache_flush(void);
static void __attribute__((target("thumb"),noinline)) xf2_handback(uint8_t *,uint8_t *);
static void __attribute__((target("thumb"),noinline)) xf2_clear_gained_marks(void);
static uint32_t __attribute__((target("thumb"),noinline)) xf2_native_decline_reason(uint8_t *,uint32_t *,const gapless_entry_t *,uint32_t);
static int __attribute__((target("thumb"),noinline)) xf2_decode(uint8_t *,uint32_t *,const gapless_entry_t *,uint32_t,uint64_t *,uint64_t,uint64_t);
static int xf2_fallback_drain(uint8_t *,uint32_t *,const gapless_entry_t *,uint32_t);
extern uint32_t g_xf2_active;
extern uint32_t g_xf2_stock_track;
static int xf2_usb_range(uint32_t,uint32_t);
#endif

/* Hook at 0x000a3ecc (replaces bl 0xd56b8): auto-select Album vs Track Sound Check.
 * Note: 100% RAM-only (zero disk I/O at track start so continuous gapless joins never stall).
 */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) set_soundcheck_body(void *player, uint32_t stock_sc, uint8_t *ctrl);
int hook_set_soundcheck_impl(void *player, uint32_t stock_sc, uint8_t *ctrl) {
    return set_soundcheck_body(player, stock_sc, ctrl);
}
static int __attribute__((target("thumb"),noinline)) set_soundcheck_body(void *player, uint32_t stock_sc, uint8_t *ctrl) {
#else
int hook_set_soundcheck_impl(void *player, uint32_t stock_sc, uint8_t *ctrl) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && ctrl != (uint8_t *)0) {
        loudness_flush_pending();
        const uint8_t *prefs = *(const uint8_t *const *)ctrl;
        uint8_t enabled = prefs ? prefs[0xb1eu] : 0u;
        const uint8_t *entry = *(const uint8_t *const *)(ctrl + 0x2a8u);
        const uint8_t *tr = entry ? *(const uint8_t *const *)(entry + 0x20u) : (const uint8_t *)0;
        uint32_t sc = stock_sc;
        if (enabled != 0u && tr != (const uint8_t *)0) {
            uint32_t dbid = *(const uint32_t *)(tr + 0xe0u);
            uint16_t alb_slot = loudness_lookup_album_slot(dbid);
            int use_album = loudness_is_album_context(ctrl, entry, tr, alb_slot);
            if (use_album) {
                uint16_t alb_sc = loudness_album_sc_from_slot(alb_slot);
                if (alb_sc != 0u) sc = alb_sc;
            }
#ifdef PATCH_SCREENDUMP
            const uint8_t *q = *(const uint8_t *const *)(ctrl + 0x2a4u);
            const uint8_t *qh = q ? *(const uint8_t *const *)(q + 0x24u) : (const uint8_t *)0;
            g_loud_dbg[0] = (uint32_t)q;
            g_loud_dbg[1] = q ? (uint32_t)q[0xe4u] | ((uint32_t)q[0xe5u] << 8) | ((uint32_t)ctrl[0x233u] << 16) : 0xdead0001u;
            g_loud_dbg[2] = qh ? *(const uint16_t *)(qh + 0x2eu) : 0xdead0002u;
            g_loud_dbg[3] = dbid;
            g_loud_dbg[4] = alb_slot;
            g_loud_dbg[5] = *(const uint16_t *)(tr + 0x84u) | ((uint32_t)*(const uint16_t *)(tr + 0x88u) << 16);
            g_loud_dbg[6] = (uint32_t)use_album;
            g_loud_dbg[7] = sc;
            g_loud_dbg[12] = *(const uint32_t *)(tr + 0x1cu);
            g_loud_dbg[13] = *(const uint32_t *)(entry + 0x14u);
            g_loud_dbg[14] = *(const uint32_t *)(entry + 0x18u);
            g_loud_dbg[15] = *(const uint32_t *)(entry + 0x1cu);
#endif
        }
        return STOCK_SET_SOUNDCHECK(player, sc);
    }
    return STOCK_SET_SOUNDCHECK(player, stock_sc);
}

__attribute__((naked)) void hook_set_soundcheck(void) {
    __asm__ volatile(
        "mov r2, r5\n\t"
        "b   hook_set_soundcheck_impl\n\t"
    );
}
#endif /* PATCH_LOUDNESS */

#ifdef PATCH_LIVE_FB
/* Dev-only live USB control channel state (excluded from release builds). */
typedef struct {
    volatile uint32_t op;         /* 1 = key, 2 = raw wheel ticks */
    volatile uint32_t arg0;       /* keycode / signed wheel ticks */
    volatile uint32_t arg1;       /* action (0=tap,1=down,2=up,3=hold) */
    volatile uint32_t pending;
    volatile uint32_t cmd_seq;
    volatile uint32_t cmd_status;
    volatile uint32_t cur_tid;
    volatile uint32_t cur_dur_ms;
    volatile uint32_t cur_screen_id;
    volatile uint32_t cur_row;
    volatile uint8_t *cur_engine;
} dev_ctl_state_t;

static dev_ctl_state_t g_dev_ctl;
#ifdef PATCH_OVERLAY_ID
static uint32_t g_dev_state_reply[12];
#else
static uint32_t g_dev_state_reply[8];
#endif
#endif

#ifdef PATCH_CROSSFADE
/* Hook at 0x000a3e9c (replaces bl 0xd5658): runs unconditionally on every track start
 * (regardless of Sound Check On/Off) to classify continuous vs non-continuous next join.
 */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) xfade_track_start_body(void *player, uint8_t *ctrl);
int hook_xfade_track_start_impl(void *player, uint8_t *ctrl) {
    return xfade_track_start_body(player, ctrl);
}
static int xfade_track_start_body(void *player, uint8_t *ctrl) {
#else
int hook_xfade_track_start_impl(void *player, uint8_t *ctrl) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && ctrl != (uint8_t *)0) {
        const uint8_t *entry = *(const uint8_t *const *)(ctrl + 0x2a8u);
        const uint8_t *tr = entry ? *(const uint8_t *const *)(entry + 0x20u) : (const uint8_t *)0;
        g_xfade_telem.magic = 0x58464431u;
        g_xfade_next_ok = xfade_eval_next_ok(ctrl, entry, tr);
        g_xfade_telem.last_next_ok = g_xfade_next_ok;
#ifdef PATCH_XFADE2
        if (xf2_fs_hooks_armed()) {
            xf2_track(player, ctrl);
        }
#endif
#ifdef PATCH_LIVE_FB
        if (tr != (const uint8_t *)0) {
            g_dev_ctl.cur_tid = *(const uint32_t *)(tr + 0xe0u);
            g_dev_ctl.cur_dur_ms = *(const uint32_t *)(tr + 0x5cu);
        }
#endif
#ifdef PATCH_CROSSFADE
        int legacy_xf_alloc = 1;
#if defined(PATCH_XFADE2)
        legacy_xf_alloc = xf2_legacy_crossfade_path();
#endif
        if (legacy_xf_alloc &&
            g_xfade_buf == (uint8_t *)0 && (g_last_menu_mask & MENU_BIT_CROSSFADE) != 0u) {
#if (!defined(PATCH_HEAP_DIAG9) || PATCH_HEAP_DIAG9 != 2) && (!defined(PATCH_HEAP_DIAG10) || PATCH_HEAP_DIAG10 != 2)
            g_xfade_buf = (uint8_t *)STOCK_MALLOC(XFADE_MAX_BYTES);
#endif
            g_xfade_telem.buf_ptr = (uint32_t)g_xfade_buf;
        }
#endif
    }
#ifdef PATCH_HEAP_DIAG9
    heap9_sample(2u);
#endif
#ifdef PATCH_HEAP_DIAG10
    heap10_request(2u);
#endif
    return ((int (*)(void *))0x000d5658u)(player);
}

__attribute__((naked)) void hook_xfade_track_start(void) {
    __asm__ volatile(
        "mov r1, r5\n\t"
        "b   hook_xfade_track_start_impl\n\t"
    );
}
#endif /* PATCH_CROSSFADE */

#ifdef PATCH_GAPLESS

static void fast_memcpy(uint8_t *dst, const uint8_t *src, uint32_t n) {
    if ((((uintptr_t)dst | (uintptr_t)src) & 3u) == 0u) {
        /* 32-byte (8-word) LDMIA/STMIA SDRAM burst loop */
        while (n >= 32u) {
            uint32_t t0, t1, t2, t3, t4, t5, t6, t7;
            __asm__ volatile (
                "ldmia %[s]!, {%[r0], %[r1], %[r2], %[r3], %[r4], %[r5], %[r6], %[r7]}\n\t"
                "stmia %[d]!, {%[r0], %[r1], %[r2], %[r3], %[r4], %[r5], %[r6], %[r7]}\n\t"
                : [s] "+r" (src), [d] "+r" (dst),
                  [r0] "=&r" (t0), [r1] "=&r" (t1), [r2] "=&r" (t2), [r3] "=&r" (t3),
                  [r4] "=&r" (t4), [r5] "=&r" (t5), [r6] "=&r" (t6), [r7] "=&r" (t7)
                :
                : "memory"
            );
            n -= 32u;
        }
        while (n >= 4u) {
            *(uint32_t *)dst = *(const uint32_t *)src;
            dst += 4;
            src += 4;
            n -= 4u;
        }
    }
    while (n--) {
        *dst++ = *src++;
    }
}

static void fast_memmove_down(uint8_t *dst, const uint8_t *src, uint32_t n) {
    if ((((uintptr_t)dst | (uintptr_t)src) & 3u) == 0u) {
        while (n >= 4u) {
            *(uint32_t *)dst = *(const uint32_t *)src;
            dst += 4;
            src += 4;
            n -= 4u;
        }
    }
    while (n--) {
        *dst++ = *src++;
    }
}

static inline uint8_t norm_ch(uint8_t c) {
    if (c >= 'A' && c <= 'Z') c = (uint8_t)(c + ('a' - 'A'));
    if (c == ':' || c == '\\') c = '/';
    return c;
}

/* FNV-1a hash of the last 12 characters of an ASCII path (explicit length, trimming trailing NUL/space). */
#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint32_t hash_path_ascii_len(const char *s, uint32_t len) {
    while (len > 0u && (s[len - 1u] == '\0' || s[len - 1u] == ' ')) len--;
    uint32_t start = (len > 12u) ? (len - 12u) : 0u;
    uint32_t h = 2166136261u;
    for (uint32_t i = start; i < len; i++) {
        h ^= norm_ch((uint8_t)s[i]);
        h *= 16777619u;
    }
    return h ? h : 1u;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint32_t hash_path_auto(const uint8_t *p, uint32_t max_chars) {
    /* Detect UTF-16LE (p[0]!=0, p[1]==0) or UTF-16BE (p[0]==0, p[1]!=0) vs ASCII */
    if ((p[0] != 0u && p[1] == 0u) || (p[0] == 0u && p[1] != 0u)) {
        const uint16_t *s = (const uint16_t *)p;
        uint32_t len = 0u;
        while (len < max_chars && s[len] != 0u) len++;
        uint32_t start = (len > 12u) ? (len - 12u) : 0u;
        uint32_t h = 2166136261u;
        for (uint32_t i = start; i < len; i++) {
            uint16_t ch = s[i];
            uint8_t c = (ch & 0xffu) ? (uint8_t)(ch & 0xffu) : (uint8_t)(ch >> 8);
            h ^= norm_ch(c);
            h *= 16777619u;
        }
        return h ? h : 1u;
    }
    const char *s = (const char *)p;
    uint32_t len = 0u;
    while (len < max_chars && s[len] != '\0') len++;
    return hash_path_ascii_len(s, len);
}

static void table_insert(uint32_t key, uint32_t pregap, uint32_t samplecount) {
    uint32_t idx = key & (HASH_SLOTS - 1u);
    for (uint32_t probe = 0; probe < 2048u; probe++) {
        uint32_t s = (idx + probe) & (HASH_SLOTS - 1u);
        if (g_table_key[s] == 0u || g_table_key[s] == key) {
            g_table_key[s] = key;
            g_table_pregap[s] = (uint16_t)(pregap & 0xffffu);
            g_table_samplecount[s] = samplecount;
            return;
        }
    }
}

static int table_lookup(uint32_t key, uint32_t *out_pregap, uint32_t *out_samplecount) {
    uint32_t idx = key & (HASH_SLOTS - 1u);
    for (uint32_t probe = 0; probe < 2048u; probe++) {
        uint32_t s = (idx + probe) & (HASH_SLOTS - 1u);
        if (g_table_key[s] == 0u) return 0;
        if (g_table_key[s] == key) {
            *out_pregap = g_table_pregap[s];
            *out_samplecount = g_table_samplecount[s];
            return 1;
        }
    }
    return 0;
}

/* ---- Hook 1: mhit parser (0x000b0470, replaces bl 0x0003f4c4) ---- */
#endif /* PATCH_GAPLESS */
#if defined(PATCH_GAPLESS) || defined(PATCH_LOUDNESS)
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) mhit_parsed_body(uint8_t *mhit, uint32_t read_len, uint32_t hdr_len);
void hook_mhit_parsed(uint8_t *mhit, uint32_t read_len, uint32_t hdr_len) {
    mhit_parsed_body(mhit, read_len, hdr_len);
}
static void mhit_parsed_body(uint8_t *mhit, uint32_t read_len, uint32_t hdr_len) {
#else
void hook_mhit_parsed(uint8_t *mhit, uint32_t read_len, uint32_t hdr_len) {
#endif
    ensure_bss_init();
#ifdef PATCH_GAPLESS
    if (read_len >= 0xd0u) {
        uint32_t pg = *(const uint32_t *)(mhit + 0xb8u) & 0x7fffu;
        if (mhit[0x1cu] == 1u) {
            pg |= 0x8000u; /* MHIT type1 == 1: MP3 Xing/Info header frame present */
        }
        g_pending_pregap = pg;
        g_pending_samplecount = *(const uint32_t *)(mhit + 0xbcu);
    } else {
        g_pending_pregap = 0;
        g_pending_samplecount = 0;
    }
#endif
#ifdef PATCH_LOUDNESS
    loudness_flush_pending();
    if (read_len >= 0x74u) {
        g_loud_pending_tid    = *(const uint32_t *)(mhit + 0x70u); /* unique persistent dbid_lo -> tr+0xe0 */
        g_loud_pending_comp   = mhit[0x1eu];
        g_loud_pending_dur_ms = *(const uint32_t *)(mhit + 0x28u);
        g_loud_pending_sc     = *(const uint32_t *)(mhit + 0x4cu);
        uint32_t ft = *(const uint32_t *)(mhit + 0x18u);
        uint32_t sr = (*(const uint32_t *)(mhit + 0x3cu)) >> 16;
        g_loud_pending_fmt_sr = snappy_encode_fmt_sr(ft, sr);
    }
#endif
    STOCK_MHIT_POST(mhit, read_len, hdr_len);
}
#endif
#ifdef PATCH_GAPLESS

/* ---- Hook 2: location MHOD parser (0x000b2104, replaces bl 0x000a693c STOCK_SET_LOCATION) ---- */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) location_parsed_body(void *track, const char *path, uint32_t len);
int hook_location_parsed(void *track, const char *path, uint32_t len) {
    return location_parsed_body(track, path, len);
}
static int __attribute__((target("thumb"),noinline)) location_parsed_body(void *track, const char *path, uint32_t len) {
#else
int hook_location_parsed(void *track, const char *path, uint32_t len) {
#endif
    ensure_bss_init();
    if (g_pending_samplecount > 0u && path != (const char *)0 && len > 0u) {
        uint32_t key = hash_path_ascii_len(path, len);
        table_insert(key, g_pending_pregap, g_pending_samplecount);
#ifdef DEV_AUTOPLAY
        g_dbg_inserts++;
#endif
        g_pending_pregap = 0;
        g_pending_samplecount = 0;
    }
    return STOCK_SET_LOCATION(track, path, len);
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void mfil_cache_set(uint32_t mfil_obj, uint32_t pregap, uint32_t samplecount
#ifdef PATCH_XFADE2
                           ,uint32_t source_key
#endif
                           ) {
    if (mfil_obj == 0u) return;
    /* Update existing slot for this mfil_obj (or clear it if samplecount == 0) */
    for (uint32_t i = 0; i < MFIL_CACHE_SLOTS; i++) {
        if (g_mfil_cache[i].key == mfil_obj) {
            g_mfil_cache[i].pregap = pregap;
            g_mfil_cache[i].samplecount = samplecount;
#ifdef PATCH_XFADE2
            g_mfil_cache[i].source_key=source_key;
#endif
            return;
        }
    }
#if !defined(PATCH_XFADE2)
    if (samplecount == 0u) return;
#elif defined(PATCH_XFADE2_FAILSAFE)
    if (samplecount == 0u && !xf2_fs_hooks_armed()) return;
#else
    if (samplecount == 0u) return;
#endif
    uint32_t slot = g_mfil_wr++ & (MFIL_CACHE_SLOTS - 1u);
    g_mfil_cache[slot].key = mfil_obj;
    g_mfil_cache[slot].pregap = pregap;
    g_mfil_cache[slot].samplecount = samplecount;
#ifdef PATCH_XFADE2
    g_mfil_cache[slot].source_key=source_key;
#endif
}

static const gapless_entry_t *mfil_cache_lookup(uint32_t mfil_obj) {
    if (mfil_obj == 0u) return (const gapless_entry_t *)0;
    for (uint32_t i = 0; i < MFIL_CACHE_SLOTS; i++) {
        if (g_mfil_cache[i].key == mfil_obj) {
            return (g_mfil_cache[i].samplecount > 0u) ? &g_mfil_cache[i] : (const gapless_entry_t *)0;
        }
    }
    return (const gapless_entry_t *)0;
}

#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"))) parse_leading_decimal_auto(const uint8_t *p, uint32_t max_chars) {
#else
static uint32_t parse_leading_decimal_auto(const uint8_t *p, uint32_t max_chars) {
#endif
    uint32_t val = 0u;
    int is_u16 = ((p[0] != 0u && p[1] == 0u) || (p[0] == 0u && p[1] != 0u));
    int saw_digit = 0;
    for (uint32_t i = 0; i < max_chars; i++) {
        uint8_t c;
        if (is_u16) {
            uint16_t ch = ((const uint16_t *)p)[i];
            if (ch == 0u) break;
            c = (ch & 0xffu) ? (uint8_t)(ch & 0xffu) : (uint8_t)(ch >> 8);
        } else {
            c = p[i];
            if (c == 0u) break;
        }
        if (c >= '0' && c <= '9') {
            val = val * 10u + (uint32_t)(c - '0');
            saw_digit = 1;
        } else {
            break;
        }
    }
    return saw_digit ? val : 0u;
}

#endif /* PATCH_GAPLESS */

#if defined(PATCH_GAPLESS) || defined(PATCH_LOUDNESS)
/* ---- Hook 2b: MFIL queue builder (0x000d4bf0, replaces bl 0x00045d80 STOCK_CSTR_TO_PSTR) ----
 * For iTunesDB tracks ('MFIL'), Apple replaces the real path (r4+4) with "<mfil_obj>.m4a"
 * where mfil_obj = *(uint32_t *)(r4 + 0x110). Capture the mapping right here before conversion.
 */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) mfil_queue_body(const char *path_in_r4, void *dst_pstr, uint32_t max_len);
void hook_mfil_queue(const char *path_in_r4, void *dst_pstr, uint32_t max_len) {
    mfil_queue_body(path_in_r4, dst_pstr, max_len);
}
static void mfil_queue_body(const char *path_in_r4, void *dst_pstr, uint32_t max_len) {
#else
void hook_mfil_queue(const char *path_in_r4, void *dst_pstr, uint32_t max_len) {
#endif
    ensure_bss_init();
#ifdef PATCH_XFADE2
    xf2_open_mark(2u);
#endif
#ifdef PATCH_GAPLESS
    ensure_gapless_bufs();
    if (path_in_r4 != (const char *)0) {
        uint32_t mfil_obj = *(const uint32_t *)((const uint8_t *)path_in_r4 + 0x10cu);
        uint32_t key = hash_path_auto((const uint8_t *)path_in_r4, 255u);
        uint32_t pregap = 0u, scnt = 0u;
        if (table_lookup(key, &pregap, &scnt)) {
            mfil_cache_set(mfil_obj, pregap, scnt
#ifdef PATCH_XFADE2
                           , xf2_fs_hooks_armed() ? key : 0u
#endif
                           );
        } else {
            mfil_cache_set(mfil_obj, 0u, 0u
#ifdef PATCH_XFADE2
                           , xf2_fs_hooks_armed() ? key : 0u
#endif
                           );
        }
    }
#endif
    STOCK_CSTR_TO_PSTR(path_in_r4, dst_pstr, max_len);
}
#endif /* PATCH_GAPLESS || PATCH_LOUDNESS */

#if defined(DEV_AUTOPLAY) || defined(PATCH_SCREENDUMP)
static uint32_t g_auto_timer[16];
static uint32_t g_auto_sem;

static void sleep_ms(uint32_t ms) {
    STOCK_TIMER_SET(g_auto_timer, ms);
    STOCK_TIMER_START(g_auto_timer);
    STOCK_SEM_WAIT(g_auto_sem);
}
#endif

#ifdef DEV_AUTOPLAY
static void autoplay_task(void) {
    g_auto_sem = STOCK_SEM_CREATE(0u);
    STOCK_TIMER_INIT(g_auto_timer, g_auto_sem, 0u, 0u);

    /* Sleep 25s at 0% CPU for cold boot + iTunesDB load (~22.6s) to land on Main Menu */
    sleep_ms(25000u);

    /* Tap Select 4 times: Music -> Playlists -> !GaplessTest -> Track 1 */
    for (uint32_t i = 0; i < 4u; i++) {
        STOCK_POST_KEY(KEY_SELECT, 1, 0);
        sleep_ms(60u);
        STOCK_POST_KEY(KEY_SELECT, 0, 0);
        sleep_ms(1200u);
    }
    /* Park thread at 0% CPU forever */
    for (;;) {
        STOCK_SEM_WAIT(g_auto_sem);
    }
}
#endif

#ifdef PATCH_SCREENDUMP
static void tap_key(int key, uint32_t hold_ms, uint32_t after_ms) {
    STOCK_POST_KEY(key, 1, 0);
    sleep_ms(hold_ms);
    STOCK_POST_KEY(key, 0, 0);
    sleep_ms(after_ms);
}

/* Dump exact 138x110 2-bpp LCD framebuffer (3960 bytes) to partition 2 for pixel-exact verification */
static void __attribute__((unused)) dump_fb_file(const char *rel_path) {
    uint8_t spec[264];
    uint8_t fobj[40];
    for (uint32_t i = 0; i < sizeof(spec); i++) spec[i] = 0;
    for (uint32_t i = 0; i < sizeof(fobj); i++) fobj[i] = 0;
    *(uint32_t *)spec = ((uint32_t (*)(void))0x0009d37c)();
    uint32_t idx = 0;
    while (rel_path[idx] && idx < 250u) {
        spec[4u + idx] = (uint8_t)rel_path[idx];
        idx++;
    }
    int32_t fd = -1;
    ((int (*)(void *, uint32_t, uint32_t, int32_t *))0x0008ea68)(spec, 0x64617461u, 2u, &fd);
    if (fd >= 0) {
        ((int (*)(int32_t))0x0008e9c8)(fd);
    }
    if (((int (*)(void *, void *, uint32_t, uint32_t))0x00039b3c)(spec, fobj, 0u, 0x64617461u) == 0) {
        uint32_t n = 3960u;
        ((int (*)(void *, uint32_t *, const void *))0x00039e8c)(fobj, &n, MINI_LCD_FB);
        ((int (*)(void *))0x00039818)(fobj);
    }
}

/* Debug-only scripted UI walkthrough for hardware verification (NEVER in release builds). */

#if !defined(PATCH_LOUDNESS)
static uint8_t g_test_step;
#endif

/* Inject real click-wheel scroll ticks via stock wheel accumulator (0x10419770) + 'Weel' event.
 * Stock menu views discard the first 'Weel' event (to init last_time) and divide raw ticks by 5
 * (with 200ms idle reset so spacing >= 250ms keeps 1x acceleration: 5 raw ticks == 1 exact row).
 */
static void post_wheel_raw(int32_t raw_ticks, uint32_t after_ms) {
    *(volatile int32_t *)(0x10419768u + 8u) += raw_ticks;
    uint32_t ev[3];
    ev[0] = 0x5765656cu; /* 'Weel' */
    ev[1] = 0u;
    ev[2] = 0u;
    STOCK_POST_EVENT(ev, 0);
    sleep_ms(after_ms);
}

static void __attribute__((unused)) post_wheel_rows(int32_t rows, uint32_t after_ms) {
    /* Prime newly-opened view's wheel accumulator (first 'Weel' event only sets last_time). */
    post_wheel_raw(0, 60u);
    int32_t step = (rows >= 0) ? 5 : -5;
    uint32_t count = (uint32_t)((rows >= 0) ? rows : -rows);
    for (uint32_t i = 0; i < count; i++) {
        post_wheel_raw(step, 250u);
    }
    if (after_ms > 0u) {
        sleep_ms(after_ms);
    }
}

#if defined(PATCH_LIVE_FB) && defined(PATCH_SCREENDUMP)
static volatile uint32_t g_live_ejected;
#endif

#if defined(PATCH_HOLDSELECT) || defined(PATCH_NOOTG)
void hook_hw_key(int keycode, int is_down, int is_isr);
#endif

static void screendump_task(void) {
    g_auto_sem = STOCK_SEM_CREATE(0u);
    STOCK_TIMER_INIT(g_auto_timer, g_auto_sem, 0u, 0u);

#ifdef PATCH_LIVE_FB
    /* Wait for host `eject` (SCSI START STOP UNIT LoEj=1) to return to normal UI */
    while (!g_live_ejected) {
        sleep_ms(200u);
    }
#ifdef PATCH_RADIO
    sleep_ms(12000u);
    /* 1. Music menu: verify NO Compilations, NO Podcasts, NO Composers */
    tap_key(KEY_SELECT, 60u, 3500u);    /* Shot 0: Music top (Playlists/Artists/Albums/Liked/Songs) */
    post_wheel_rows(5, 250u);           /* Scroll to bottom: Albums/Liked/Songs/Genres/Audiobooks */
    sleep_ms(3500u);                    /* Shot 1: Music bottom */
    /* 2. Open Music > Artists (compilation-only artists excluded!) */
    post_wheel_rows(-6, 250u);          /* Top -> down 1 to Artists[1] */
    post_wheel_rows(1, 250u);
    tap_key(KEY_SELECT, 60u, 3500u);    /* Shot 2: Artists list */
    tap_key(KEY_MENU, 60u, 600u);
    /* 3. Open Music > Albums (compilation albums intact as 1 album!) */
    post_wheel_rows(1, 250u);           /* Albums[2] */
    tap_key(KEY_SELECT, 60u, 3500u);    /* Shot 3: Albums list */
    tap_key(KEY_MENU, 60u, 600u);
    tap_key(KEY_MENU, 60u, 600u);
    /* 4. Settings -> verify Podcasts Off, Composers Off (no Compilations toggle), toggle Podcasts On->Off */
    post_wheel_rows(2, 250u);           /* Settings[2] */
    tap_key(KEY_SELECT, 60u, 800u);     /* Settings */
    post_wheel_rows(5, 250u);           /* Scroll to Composers[5] so Podcasts[4] & Composers[5] visible */
    sleep_ms(3500u);                    /* Shot 4: Settings (Podcasts Off, Composers Off) */
    post_wheel_rows(-1, 250u);          /* Highlight Podcasts[4] */
    tap_key(KEY_SELECT, 60u, 3500u);    /* Shot 5: Podcasts -> On */
    tap_key(KEY_SELECT, 60u, 1500u);    /* Restore Podcasts -> Off */
#elif defined(PATCH_CROSSFADE)
    sleep_ms(5500u);
    /* 0. Cleanly restore Extras -> Clock -> Alarm Clock -> Alarm back to Off */
    post_wheel_rows(1, 300u);
    tap_key(KEY_SELECT, 60u, 700u);     /* Extras */
    tap_key(KEY_SELECT, 60u, 700u);     /* Clock */
    tap_key(KEY_SELECT, 60u, 700u);     /* Alarm Clock */
    tap_key(KEY_SELECT, 60u, 500u);     /* Alarm -> Off */
    for (uint32_t i = 0u; i < 3u; i++) tap_key(KEY_MENU, 60u, 500u);
    /* 1. Main Menu (now on Extras[1]) -> down 1 to Settings[2], Select -> down 8 to Crossfade */
    post_wheel_rows(1, 300u);
    tap_key(KEY_SELECT, 60u, 800u);
    post_wheel_rows(8, 300u);
    /* Normalize to Off first, then capture Off -> On -> Off, then leave On for album join */
    if ((g_last_menu_mask & MENU_BIT_CROSSFADE) != 0u) {
        tap_key(KEY_SELECT, 60u, 500u);
    }
    sleep_ms(4000u);                    /* Shot 0: Crossfade Off */
    tap_key(KEY_SELECT, 60u, 4000u);    /* Shot 1: Crossfade On  */
    tap_key(KEY_SELECT, 60u, 4000u);    /* Shot 2: Crossfade Off */
    tap_key(KEY_SELECT, 60u, 1000u);    /* Leave On for continuous album join test */
    /* 2. Back to Main Menu -> Music -> Albums -> "Awaken, My Love!" -> #1 Me And Your Mama */
    tap_key(KEY_MENU, 60u, 600u);
    post_wheel_rows(-2, 300u);
    tap_key(KEY_SELECT, 60u, 700u);     /* Music */
    post_wheel_rows(2, 300u);
    tap_key(KEY_SELECT, 60u, 700u);     /* Albums */
    post_wheel_rows(1, 300u);           /* Skip "All" -> "Awaken, My Love!" */
    tap_key(KEY_SELECT, 60u, 700u);     /* Enter album */
    tap_key(KEY_SELECT, 60u, 2000u);    /* Play #1 Me And Your Mama (6:19) */
    /* Scrub to ~96% (~-0:15) so #1 -> #2 continuous join happens cleanly on L6 */
    tap_key(KEY_SELECT, 60u, 400u);
    post_wheel_raw(0, 60u);
    for (uint32_t i = 0u; i < 70u; i++) {
        post_wheel_raw(5, 65u);
    }
    sleep_ms(28000u);                   /* Record #1 -> #2 continuous join on L6 */
    /* 3. Restore Crossfade -> Off in Preferences */
    for (uint32_t i = 0u; i < 4u; i++) {
        tap_key(KEY_MENU, 60u, 500u);
    }
    post_wheel_rows(2, 300u);
    tap_key(KEY_SELECT, 60u, 800u);
    post_wheel_rows(8, 300u);
    if ((g_last_menu_mask & MENU_BIT_CROSSFADE) != 0u) {
        tap_key(KEY_SELECT, 60u, 1500u);
    }
#elif defined(PATCH_HOLDSELECT)
    sleep_ms(1500u);
    /* Navigate Main Menu -> Music -> Playlists -> Loved -> Möbius Strip (Now Playing) */
    for (uint32_t i = 0; i < 4u; i++) {
        tap_key(KEY_SELECT, 60u, 1000u);
    }
    sleep_ms(1500u);
    /* 1. Hold-Select on Now Playing -> "Options" pop-up (hold 4s) */
    hook_hw_key(KEY_SELECT, 1, 0); sleep_ms(700u); hook_hw_key(KEY_SELECT, 0, 0);
    sleep_ms(4000u);
    /* 2. Menu -> Now Playing with title restored to "Now Playing" (hold 4s) */
    tap_key(KEY_MENU, 60u, 4000u);
    /* 3. Menu -> Loved playlist (0x330f) -> Hold-Select -> "Options" pop-up (hold 4s) */
    tap_key(KEY_MENU, 60u, 1000u);
    hook_hw_key(KEY_SELECT, 1, 0); sleep_ms(700u); hook_hw_key(KEY_SELECT, 0, 0);
    sleep_ms(4000u);
    /* 4. Menu -> Loved playlist with dynamic title restored to "Loved" (hold 4s) */
    tap_key(KEY_MENU, 60u, 4000u);
    /* 5. Back to Main Menu (Menu x3) -> Settings (down 2, Select) -> shows "Hold Select On" (hold 4s) */
    tap_key(KEY_MENU, 60u, 800u);
    tap_key(KEY_MENU, 60u, 800u);
    tap_key(KEY_MENU, 60u, 800u);
    post_wheel_rows(2, 300u);
    tap_key(KEY_SELECT, 60u, 4000u);
    /* 6. Scroll down 2 to "Hold Select" -> Select -> toggles to "Off" (hold 4s) */
    post_wheel_rows(2, 300u);
    tap_key(KEY_SELECT, 60u, 4000u);
    /* 7. Select again -> toggles back to "On" (hold forever) */
    tap_key(KEY_SELECT, 60u, 2000u);
#else
    sleep_ms(12000u);
    /* Screen 2: Music menu (hold 12s) */
    tap_key(KEY_SELECT, 60u, 12000u);
    /* Screen 3: Settings > About (hold forever) */
    tap_key(KEY_MENU, 60u, 800u);
    post_wheel_rows(2, 400u);
    tap_key(KEY_SELECT, 60u, 1000u);
    tap_key(KEY_SELECT, 60u, 1000u);
#endif
#else
    sleep_ms(26000u);
#endif

    for (;;) {
        STOCK_SEM_WAIT(g_auto_sem);
    }
}
#endif

#ifdef PATCH_SCREENDUMP
static void screendump_task(void);
#endif

#ifndef PATCH_VERSION_STR
#define PATCH_VERSION_STR "snappy1.2"
#endif
#ifndef PATCH_VERSION_NUM
#define PATCH_VERSION_NUM "1.2"
#endif

#define STR_SNAPPY_LABEL_ID 0x00007ff7u
#define STR_SNAPPY_VER_ID   0x00007ff6u

static const char k_str_snappy_label[] = "Snappy";
static const char k_str_snappy_ver[]   = PATCH_VERSION_NUM " mini";

/* Replacement for stock Settings > About View 0x2633 @ 0x001ae6f8 (13 -> 15 children).
 * Keeps stock "Version   1.4.1" untouched and adds a "Snappy   1.1" row right below it.
 */
static const uint32_t k_about_view_snappy[] = {
    15u,
    /* stock [0] iPod Name */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00003341u, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x80000002u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257d0000u, 0x00000000u, 0x00000004u,
    /* stock [1..2] Songs */
    0x00000054u, 0x00001580u, 0x53747220u, 0x0000332au, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u, 0x00000000u, 0x00000000u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x00000200u,
    0xffffffffu, 0x257cff31u, 0x00000000u, 0x00000004u,
    /* stock [3..4] Capacity */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00003342u, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u, 0x00000000u, 0x00000000u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x00000200u,
    0xffffffffu, 0x257cff30u, 0x00000000u, 0x00000004u,
    /* stock [5..6] Available */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00003343u, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u, 0x00000000u, 0x00000000u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x00000200u,
    0xffffffffu, 0x257cff2fu, 0x00000000u, 0x00000004u,
    /* stock [7..8] Version (1.4.1 untouched) */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00003345u, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u, 0x00000000u, 0x00000000u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x00000200u,
    0xffffffffu, 0x257cff2eu, 0x00000000u, 0x00000004u,
    /* NEW [9..10] Snappy   1.1 */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u | STR_SNAPPY_VER_ID, 0x00000000u, 0x00000000u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x00000200u,
    0xffffffffu, 0x257c0000u | STR_SNAPPY_LABEL_ID, 0x00000000u, 0x00000004u,
    /* stock [9..10] S/N */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x257cff2du, 0x00000000u, 0x00000004u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00003347u, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u, 0x00000000u, 0x00000000u,
    /* stock [11..12] Model */
    0x00000054u, 0x00001580u, 0x53747220u, 0x00000000u, 0xffffffffu, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000300u, 0x00000000u, 0x00000000u, 0x80000002u,
    0x00000006u, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x257cff2cu, 0x00000000u, 0x00000004u,
    0x00000054u, 0x00001580u, 0x53747220u, 0x00003348u, 0x00003300u, 0x00000000u,
    0x01000a00u, 0x00000000u, 0x00000100u, 0x00000000u, 0x00000000u, 0x80000014u,
    0x0000000au, 0x00000000u, 0x80000008u, 0x00000012u, 0x00000000u, 0x80000002u,
    0xfffffff9u, 0x257e0000u, 0x00000000u, 0x00000000u,
};

#ifdef PATCH_LIVE_FB
#ifdef PATCH_XFADE2
#define dev_ctl_div_u64_u32 gapless_udiv64_32
#else
static uint32_t dev_ctl_div_u64_u32(uint64_t num, uint32_t den) {
    if (den == 0u) return 0u;
    uint32_t q = 0u;
    uint64_t rem = 0u;
    for (int i = 63; i >= 0; i--) {
        rem = (rem << 1) | ((num >> i) & 1ull);
        if (rem >= (uint64_t)den) {
            rem -= (uint64_t)den;
            if (i < 32) q |= (1u << i);
        }
    }
    return q;
}
#endif

static int dev_ctl_is_list(const uint8_t *lv) {
    if (lv == (const uint8_t *)0) return 0;
    uint32_t vt = *(const uint32_t *)lv;
    if (vt < 0x00018000u || vt >= 0x00040000u) return 0;
    uint32_t fn130 = (vt + (uint32_t)*(const int32_t *)(vt + 0x130u)) & ~3u;
    uint32_t fn158 = (vt + (uint32_t)*(const int32_t *)(vt + 0x158u)) & ~3u;
    return (fn130 == 0x00082254u || fn158 == 0x000976a4u);
}

#if defined(PATCH_OVERLAY_ID) && defined(PATCH_XFADE2_FAILSAFE)
#define HOST_OVERLAY_UNKNOWN 0xffffu
static volatile uint32_t g_host_overlay, g_host_overlay_time;

static void __attribute__((target("thumb"),noinline)) host_refresh_overlay(void) {
    if (g_dev_ctl.cur_screen_id != 0xff3eu || g_dev_ctl.pending) {
        g_host_overlay = HOST_OVERLAY_UNKNOWN;
        return;
    }
#include "overlay_snapshot.inc"
    g_host_overlay_time = PP5020_USEC_TIMER;
    g_host_overlay = mode | (armed << 8) | (view_id << 16);
}
#endif

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void dev_ctl_refresh_ui_state(void) {
    uint8_t *mgr = STOCK_GET_ROOT_WIN();
    uint32_t screen_id = 0u;
    uint32_t hi_row = 0xffffffffu;
    if (mgr != (uint8_t *)0) {
        uint8_t *lv = *(uint8_t **)(mgr + 0x24u);
        if (lv != (uint8_t *)0) {
            screen_id = (uint32_t)*(const uint16_t *)(lv + 0x1cu);
            if (dev_ctl_is_list(lv)) {
                hi_row = (uint32_t)STOCK_LISTVIEW_GET_SEL(lv);
            }
        }
    }
    g_dev_ctl.cur_screen_id = screen_id;
    g_dev_ctl.cur_row = hi_row;
#if defined(PATCH_XFADE2_FAILSAFE) && defined(PATCH_OVERLAY_ID)
    host_refresh_overlay();
#endif
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void dev_ctl_exec_on_ui(void) {
    if (!g_dev_ctl.pending) return;
    uint32_t op   = g_dev_ctl.op;
    uint32_t arg0 = g_dev_ctl.arg0;
    uint32_t arg1 = g_dev_ctl.arg1;
    g_dev_ctl.pending = 0u;

    uint32_t status = 0u;
#if defined(PATCH_XFADE2_FAILSAFE) && defined(PATCH_OVERLAY_ID)
    /* A queued action can outlive the overlay observed by the host. */
    if (g_dev_ctl.cur_screen_id == 0xff3eu) {
        host_refresh_overlay();
        uint32_t mode = g_host_overlay & 255u;
        if ((op == 2u && mode != 1u) ||
            (op == 1u && arg0 == KEY_SELECT && mode != 0u)) {
            g_dev_ctl.cmd_status = 2u;
            g_dev_ctl.cmd_seq += 1u;
            return;
        }
    }
#endif
    if (op == 1u) {
        int key = (int)(arg0 & 0xffu);
        if (arg1 == 0u) {
            STOCK_POST_KEY(key, 1, 0);
            STOCK_POST_KEY(key, 0, 0);
        } else if (arg1 == 1u) {
            STOCK_POST_KEY(key, 1, 0);
        } else if (arg1 == 2u) {
            STOCK_POST_KEY(key, 0, 0);
        } else if (arg1 == 3u) {
            uint32_t ev[8];
            for (uint32_t i = 0u; i < 8u; i++) ev[i] = 0u;
            ev[0] = EV_KEY_PRESS_AND_HOLD;
            ev[5] = ((uint32_t)key << 16);
            STOCK_POST_EVENT(ev, 0);
        } else {
            status = 1u;
        }
    } else if (op == 2u) {
        /* Raw wheel ticks via stock wheel accumulator + 'Weel' event */
        int32_t ticks = (int32_t)arg0;
        *(volatile int32_t *)(0x10419768u + 8u) += ticks;
        uint32_t ev[3];
        ev[0] = 0x5765656cu; /* 'Weel' */
        ev[1] = 0u;
        ev[2] = 0u;
        STOCK_POST_EVENT(ev, 0);
    } else {
        status = 99u;
    }

    dev_ctl_refresh_ui_state();
    g_dev_ctl.cmd_status = status;
    g_dev_ctl.cmd_seq += 1u;
}
#endif /* PATCH_LIVE_FB (dev_ctl helpers) */

#ifdef PATCH_XFADE2_FAILSAFE
/* Private one-shot timer bound to the UI mailbox by stock 0x87184.
 * Arm before the UI enters 0x78f64, even if Main will never redraw. */
static uint32_t g_host_timer[10];
static void host_timer_start(void) {
    ((void (*)(void *))0x9a908u)(g_host_timer);
}

void hook_host_timer_init(void) {
    ((void (*)(void *, void *, unsigned))0x87184u)(0, g_host_timer, 0);
    STOCK_TIMER_SET(g_host_timer, 50u);
    host_timer_start();
}

static volatile uint8_t g_host_tick;
uint32_t hook_host_timer(uint32_t *ev) {
    if (ev[3] != (uint32_t)g_host_timer)
        return ((uint32_t (*)(uint32_t *))0xd20dcu)(ev);
    g_host_tick = 1;
    return 1u;
}

#ifdef PATCH_XFADE2_FAILSAFE
void hook_decode_loop(uint8_t *,uint32_t *);
/* Enter the linked call sites with a private null sentinel. No live
 * playback or second host command is needed at idle Main. */
static void __attribute__((target("thumb"),noinline)) xf2_xhng(unsigned type) {
    if (type==XF_UI) {
        xf2_host_irq_save();
        /* A masked CPU cannot take the IRQ. Poll the same supervisor. */
        for (;;) xf2_supervise();
    }
    if (type==XF_WORKER) {
        g_xf2_worker_at=g_xf2_ui_at;
        g_xf2_busy=1;
        __asm__ volatile("mov r4,#0\nldr r3,=0x151324\nbx r3\n.align 2\n.ltorg" ::: "r3","r4","memory");
        __builtin_unreachable();
    }
    if (type==XF_DECODER) hook_decode_loop(0,0);
}
#endif

/* UI dispatcher only, before the blocking receive. Stock ignores r0. */
static void __attribute__((target("thumb"),noinline)) ui_receive_body(void *mailbox, void *ev, void *sender) {
    if (g_host_tick && (uint32_t)mailbox == g_host_timer[9] &&
            g_boot_inited == 0xCAFEBABEu) {
        g_host_tick = 0;
        g_xf2_ui_at = PP5020_USEC_TIMER;
        xf2_core_mark(2u);
#ifdef PATCH_XFADE2_FAILSAFE
        if (XF_XHNG && XF_XHNG<=XF_DECODER && xf2_fs_hooks_armed() && !g_xf2_usb_busy &&
            g_xf2_ui_at-g_xhng_at>=100000u)
            xf2_xhng(XF_XHNG);
#endif
        host_timer_start();
        if (g_xf2_disarming)
            xf2_host_scsi_disarm();
#ifdef PATCH_XFADE2_FAILSAFE
        xf2_host_auto();
#endif
        if (g_xf2_host_state == XF2_HOST_PENDING)
            xf2_host_try_arm();
#ifdef PATCH_LIVE_FB
#ifdef PATCH_OVERLAY_ID
        host_refresh_overlay();
#endif
        dev_ctl_exec_on_ui();
#endif
    }
    ((void (*)(void *, void *, void *))0x7727cu)(mailbox, ev, sender);
}
void hook_ui_receive(void *mailbox, void *ev, void *sender) {
    ui_receive_body(mailbox, ev, sender);
}
#endif

/* Hook at 0x000a7984 (replaces bl 0x00112e9c STOCK_SCSI_EXEC):
 * Release builds: ONLY F7 42 "REBT" (cold reboot to Disk Mode; no other debug commands).
 * Dev builds (PATCH_LIVE_FB): additionally enables F7 52/53/4B/54 live capture & profiler.
 */
#ifdef PATCH_LIVE_FB
typedef struct {
    volatile uint32_t magic;           /* 0x50524f46 "PROF" */
    volatile uint32_t blit_cnt;
    volatile uint32_t key_us;
    volatile uint32_t first_blit_us;
    volatile uint32_t last_blit_us;
    volatile uint32_t browse_start_us;
    volatile uint32_t browse_us;
    volatile uint32_t slide_start_us;
    volatile uint32_t slide_setup_us;
} runthrough_prof_t;
volatile runthrough_prof_t g_prof;
static uint32_t g_fb_snap[3960u / 4u];
static volatile uint8_t g_fb_snap_en;
static volatile uint8_t g_prof_await_first_blit;
typedef struct {
    uint32_t dt_us;
    uint32_t dur_us;
    int16_t  r0, r1, r2, r3;
} blit_log_entry_t;
#define BLIT_LOG_MAX 256u
volatile blit_log_entry_t g_blit_log[BLIT_LOG_MAX];
volatile uint32_t g_blit_log_cnt;
#endif

#ifdef PATCH_BATTMON
typedef struct {
    uint32_t magic;            /* 0x42415454 "BATT" */
    uint32_t active;           /* 1 while accumulating */
    uint32_t reset_us;         /* USEC_TIMER at start */
    uint32_t last_sample_us;   /* last CPU sample timestamp */
    uint32_t total_us_lo;      /* total elapsed wall us */
    uint32_t total_us_hi;
    uint32_t cpu_idle_us_lo;   /* exact CPU sleep us */
    uint32_t cpu_idle_us_hi;
    uint32_t cop_idle_us_lo;   /* exact COP sleep us (COP-written) */
    uint32_t cop_idle_us_hi;
    uint32_t boost_us_lo;      /* CPU PLL clock-boost us */
    uint32_t boost_us_hi;
    uint32_t disk_on_us_lo;    /* IDE/disk powered us */
    uint32_t disk_on_us_hi;
    uint32_t bl_on_us_lo;      /* Backlight PWM on us */
    uint32_t bl_on_us_hi;
    uint32_t disk_spinups;     /* 0->1 transitions of DEV_EN bit 10 (IDE0) */
    uint32_t cpu_sleeps;       /* count of cpu_sleep calls */
    uint32_t cop_sleeps;       /* count of cop_sleep calls (COP-written) */
    uint32_t last_clk_src;     /* raw 0x60006020 */
    uint32_t last_pll_ctl;     /* raw 0x60006034 */
    uint32_t last_dev_en;      /* raw 0x6000600c */
    uint32_t last_pwm0;        /* raw 0x7000a000 */
    uint32_t prev_disk_on;     /* edge detector */
} battmon_t;

volatile battmon_t g_battmon;

static __attribute__((noinline)) void battmon_add64(volatile uint32_t *lo, volatile uint32_t *hi, uint32_t add) {
    uint32_t old = *lo;
    uint32_t nw = old + add;
    *lo = nw;
    if (nw < old) {
        *hi = *hi + 1u;
    }
}

void hook_battmon_cpu_sleep(void) {
    volatile battmon_t *bm = (volatile battmon_t *)((uint32_t)&g_battmon | 0x10000000u);
    uint32_t t0 = *(const volatile uint32_t *)0x60005010u;
    *(volatile uint32_t *)0x60007000u = 0x80000000u;
    __asm__ volatile ("nop\n\tnop" ::: "memory");
    uint32_t t1 = *(const volatile uint32_t *)0x60005010u;
    if (bm->active) {
        uint32_t sleep_dt = t1 - t0;
        uint32_t wall_dt = t1 - bm->last_sample_us;
        bm->last_sample_us = t1;
        battmon_add64(&bm->total_us_lo, &bm->total_us_hi, wall_dt);
        battmon_add64(&bm->cpu_idle_us_lo, &bm->cpu_idle_us_hi, sleep_dt);
        bm->cpu_sleeps = bm->cpu_sleeps + 1u;

        uint32_t clk = *(const volatile uint32_t *)0x60006020u;
        uint32_t pll = *(const volatile uint32_t *)0x60006034u;
        uint32_t dev = *(const volatile uint32_t *)0x6000600cu;
        uint32_t pwm = *(const volatile uint32_t *)0x7000a000u;
        uint32_t cop = *(const volatile uint32_t *)0x60007004u;
        bm->last_clk_src = clk;
        bm->last_pll_ctl = pll;
        bm->last_dev_en  = dev;
        bm->last_pwm0    = pwm;

        if ((cop & 0x80000000u) != 0u) {
            battmon_add64(&bm->cop_idle_us_lo, &bm->cop_idle_us_hi, wall_dt);
            bm->cop_sleeps = bm->cop_sleeps + 1u;
        }
        /* PP5020 boosted clock: PLL enabled (bit 31) and main clock > base (pll_ctl[23:0] != 0) */
        if ((pll & 0x80000000u) != 0u && ((clk & 0xf0000000u) != 0u)) {
            battmon_add64(&bm->boost_us_lo, &bm->boost_us_hi, wall_dt);
        }
        uint32_t disk_on = (dev & (1u << 10)) ? 1u : 0u;
        if (disk_on) {
            battmon_add64(&bm->disk_on_us_lo, &bm->disk_on_us_hi, wall_dt);
            if (!bm->prev_disk_on) {
                bm->disk_spinups = bm->disk_spinups + 1u;
            }
        }
        bm->prev_disk_on = disk_on;
        if ((pwm & 0x80000000u) != 0u) {
            battmon_add64(&bm->bl_on_us_lo, &bm->bl_on_us_hi, wall_dt);
        }
    }
}

void hook_battmon_cop_sleep(void) {
    volatile battmon_t *bm = (volatile battmon_t *)((uint32_t)&g_battmon | 0x10000000u);
    uint32_t t0 = *(const volatile uint32_t *)0x60005010u;
    *(volatile uint32_t *)0x60007004u = 0x80000000u;
    __asm__ volatile ("nop\n\tnop" ::: "memory");
    uint32_t t1 = *(const volatile uint32_t *)0x60005010u;
    if (bm->active) {
        battmon_add64(&bm->cop_idle_us_lo, &bm->cop_idle_us_hi, t1 - t0);
        bm->cop_sleeps = bm->cop_sleeps + 1u;
    }
}
#endif /* PATCH_BATTMON */

#ifndef PATCH_XFADE2
uint32_t hook_scsi_exec(void *lun, void *cmd_obj) {
#else
static uint32_t __attribute__((target("thumb"),noinline)) xf2_scsi_body(void *lun, void *cmd_obj);
static uint32_t __attribute__((target("thumb"),noinline)) xf2_scsi_timed(void *lun, void *cmd_obj);
/* Serialized BOT command, including ordinary stock CDBs that can
 * occupy the receiver ahead of an F7 53 request. */
uint32_t hook_scsi_exec(void *lun, void *cmd_obj) {
    return xf2_scsi_timed(lun, cmd_obj);
}
static uint32_t xf2_scsi_timed(void *lun, void *cmd_obj) {
    g_xf2_usb_at = PP5020_USEC_TIMER;
    g_xf2_usb_busy = 1;
#ifdef PATCH_XFADE2_FAILSAFE
    /* The next real BOT command parks here, after XHNG returned OK. */
    if (XF_XHNG == XF_USB && xf2_fs_hooks_armed()) for (;;) {}
#endif
    uint32_t result = xf2_scsi_body(lun, cmd_obj);
    g_xf2_usb_progress_at = PP5020_USEC_TIMER;
    g_xf2_usb_busy = 0;
    return result;
}
static uint32_t xf2_scsi_body(void *lun, void *cmd_obj) {
    xf2_core_mark(3u);
#endif
    uint8_t *cdb = (uint8_t *)cmd_obj + 0x0cu;
    /* Release-safe reboot-to-Disk-Mode: F7 42 "REBT" -> cold reset from flash */
    if (cdb[0] == 0xF7u && cdb[1] == 0x42u &&
        cdb[2] == 0x52u && cdb[3] == 0x45u &&
        cdb[4] == 0x42u && cdb[5] == 0x54u) {
        STOCK_REBOOT();
        return 0u;
    }
#ifdef PATCH_XFADE2_FAILSAFE
    if (g_boot_inited == 0xCAFEBABEu && cdb[0] == 0xF7u && cdb[1] == 0x42u) {
        if (cdb[2]=='X' && cdb[3]=='H' && cdb[4]=='N' && cdb[5]=='G' &&
            !cdb[7] && ((unsigned)(cdb[6]-1)<4 || cdb[6]==XF_COP_YIELD || cdb[6]==XF_COP_PUBLISH) &&
            g_xf2_host_state==XF2_HOST_ARMED && !XF_XHNG) {
            g_xhng_at=PP5020_USEC_TIMER;
            XF_XHNG=cdb[6];
            return 0;
        }
        if (cdb[2] == 0x41u && cdb[3] == 0x52u && cdb[4] == 0x4du && cdb[5] == 0x45u) {
            xf2_host_poll_ui_ready();
            xf2_host_scsi_arm();
            return 0u;
        }
        if (cdb[2] == 0x44u && cdb[3] == 0x53u && cdb[4] == 0x41u && cdb[5] == 0x52u) {
            g_xf2_auto_off = 1u;
            xf2_host_scsi_disarm();
            return 0u;
        }
        if (cdb[2] == 'C' && cdb[3] == 'L' && cdb[4] == 'R' && cdb[5] == 'F') {
            XF_BOOT_FAULT = 0;
            if ((XF2_PLAY ^ XF2_FAULT_TAG) <= XF_FAULT_MAX) XF2_PLAY = 0;
            volatile uint32_t *slot = xf2_fault_slot();
            slot[0] = 0;
            for (unsigned i = 0; i < XF2_DETAIL_WORDS; i++) {
                slot[1u + i] = 0;
                g_xf2_boot_detail[i] = 0;
            }
            return 0u;
        }
        if (cdb[2] == 'X' && cdb[3] == 'F' && cdb[4] == '2' && cdb[5] == 'D') {
            uint32_t len = 0;
            const void *buf = xf2_diag_snapshot(&len);
            STOCK_CACHE_FLUSH();
            g_xf2_usb_send_at = PP5020_USEC_TIMER;
            void *bot = *(void **)((uint8_t *)cmd_obj + 0x08u);
            uint32_t sent = STOCK_USB_BOT_SEND(bot, buf, len);
            *(uint32_t *)((uint8_t *)cmd_obj + 0x04u) += sent;
            *(uint32_t *)((uint8_t *)cmd_obj + 0x1cu) = (sent != len) ? 1u : 0u;
            return 0u;
        }
        if (cdb[2] == 0x58u && cdb[3] == 0x46u && cdb[4] == 0x32u && cdb[5] == 0x53u) {
            uint32_t reply[12u + XF2_DETAIL_WORDS];
            if (g_xf2_disarming) xf2_host_scsi_disarm();
            uint32_t irq = xf2_host_irq_save();
            xf2_host_poll_ui_ready();
            uint8_t host_st = g_xf2_host_state;
            uint8_t menu_up = g_xf2_ui_menu_up;
            uint32_t scsi_code = g_xf2_host_scsi_code;
            uint32_t counts = ((uint32_t)g_arm_received << 8) |
                ((uint32_t)g_arm_deferred << 16) | ((uint32_t)g_arm_completed << 24);
            xf2_host_irq_restore(irq);
            reply[0] = 0x58463248u; /* XF2H */
            reply[1] = (uint32_t)(host_st == XF2_HOST_ARMED) |
                ((uint32_t)menu_up << 8) |
                ((uint32_t)(host_st == XF2_HOST_PENDING) << 16) |
                (scsi_code << 24) |
                ((uint32_t)g_xf2_slide_hits << 1) |
                ((uint32_t)g_xf2_schedules << 9) |
                ((uint32_t)g_xf2_polls << 17);
            reply[2] = g_xf2_block_max_usec;
            reply[3] = g_xf2_block_over20;
            xf2_xf2s_cov_fill(&reply[4]);
            uint32_t stage = XF2_STAGE ^ XF2_STAGE_TAG;
            if (stage <= 4u) counts |= stage << 4;
            uint32_t play = XF2_PLAY;
            if ((play ^ XF2_PLAY_TAG) <= 7u) counts |= (play ^ XF2_PLAY_TAG) << 1;
            /* Bit 7 distinguishes a fault from the two stage fields; bit 6
             * distinguishes a live current-boot fault (1) from a previous-boot cause (0). */
            uint32_t fault = 0u, live = 0u;
            if ((XF_BOOT_FAULT ^ XF2_FAULT_TAG) - 1u < XF_FAULT_MAX) {
                fault = XF_BOOT_FAULT ^ XF2_FAULT_TAG;
            } else if ((play ^ XF2_FAULT_TAG) - 1u < XF_FAULT_MAX) {
                fault = play ^ XF2_FAULT_TAG;
                live = 64u;
            }
            if (fault)
                counts = (counts & ~255u) | 128u | live | (fault << 1);
            reply[11] |= counts; /* reason is 0 or 1 */
            for (unsigned i = 0; i < XF2_DETAIL_WORDS; i++)
                reply[12u + i] = fault ? g_xf2_boot_detail[i] : 0u;
            STOCK_CACHE_FLUSH();
            void *bot = *(void **)((uint8_t *)cmd_obj + 0x08u);
            uint32_t sent = STOCK_USB_BOT_SEND(
                bot, (const void *)((uint32_t)reply | 0x10000000u), sizeof(reply));
            *(uint32_t *)((uint8_t *)cmd_obj + 0x04u) += sent;
            *(uint32_t *)((uint8_t *)cmd_obj + 0x1cu) = (sent != sizeof(reply)) ? 1u : 0u;
            return 0u;
        }
    }
#endif
#ifdef PATCH_BATTMON
    if (cdb[0] == 0xF7u && cdb[1] == 0x55u) {
        volatile uint32_t *p = (volatile uint32_t *)((uint32_t)&g_battmon | 0x10000000u);
        volatile battmon_t *bm = (volatile battmon_t *)p;
        if (cdb[2] == 1u) {
            bm->active = 0u;
            for (uint32_t i = 0u; i < (sizeof(battmon_t) / 4u); i++) p[i] = 0u;
            uint32_t now = *(const volatile uint32_t *)0x60005010u;
            bm->magic = 0x42415454u;
            bm->reset_us = now;
            bm->last_sample_us = now;
            bm->prev_disk_on = (*(const volatile uint32_t *)0x6000600cu & (1u << 10)) ? 1u : 0u;
            bm->active = 1u;
        } else if (cdb[2] == 0u) {
            bm->active = 0u;
        }
        return 0u;
    }
#endif /* PATCH_BATTMON */

#ifdef PATCH_USB_SPIN_INST
    if (cdb[0] == 0xF7u && cdb[1] == 0x56u) {
        extern void usb_spin_arm_fault_inject(void);
        usb_spin_arm_fault_inject();
        STOCK_CACHE_FLUSH();
        return 0u;
    }
#endif /* PATCH_USB_SPIN_INST */

#ifdef PATCH_LIVE_FB
#ifdef PATCH_HEAP_DIAG10
    if (cdb[0] == 0xF7u && cdb[1] == 0x55u) {
        heap10_request(cdb[2]);
        return 0u;
    }
#endif
#ifdef PATCH_HEAP_DIAG9
    if (cdb[0] == 0xF7u && cdb[1] == 0x55u) {
        heap9_sample(cdb[2]);
        return 0u;
    }
#endif
    if (cdb[0] == 0xF7u && cdb[1] == 0x54u) {
        if (cdb[2] == 1u) {
            g_fb_snap_en = 1u;
        } else if (cdb[2] == 2u) {
            g_fb_snap_en = 0u;
        }
        return 0u;
    }
    if (cdb[0] == 0xF7u && cdb[1] == 0x52u) {
        uint32_t addr = ((uint32_t)cdb[2] << 24) | ((uint32_t)cdb[3] << 16) |
                        ((uint32_t)cdb[4] << 8)  |  (uint32_t)cdb[5];
        uint32_t len  = ((uint32_t)cdb[6] << 8)  |  (uint32_t)cdb[7];
#ifdef PATCH_HEAP_DIAG10
        /* Diagnostic USB reads can only copy the published static telemetry. */
        uint32_t base = (uint32_t)&g_heap10 | 0x10000000u;
        if (addr < base || len > sizeof(g_heap10) ||
            addr-base > sizeof(g_heap10)-len) return 0u;
#endif
#ifdef PATCH_XFADE2
        if (xf2_fs_hooks_armed() && !xf2_usb_range(addr, len)) {
            return 0u;
        }
#endif
        void *bot = *(void **)((uint8_t *)cmd_obj + 0x08u);
        uint32_t sent = STOCK_USB_BOT_SEND(bot, (const void *)addr, len);
        *(uint32_t *)((uint8_t *)cmd_obj + 0x04u) += sent;
        *(uint32_t *)((uint8_t *)cmd_obj + 0x1cu) = (sent != len) ? 1u : 0u;
        return 0u; /* GOOD */
    }
    if (cdb[0] == 0xF7u && cdb[1] == 0x53u) {
#ifdef PATCH_B12_TIMING
        g_b12_usb_usec = PP5020_USEC_TIMER;
        STOCK_CACHE_FLUSH();
#endif
#ifdef PATCH_RATE_SWITCH_TEST
        g_rate_test_usec = PP5020_USEC_TIMER;
        STOCK_CACHE_FLUSH();
#endif
        uint32_t pos_ms = 0u;
        const uint8_t *eng = (const uint8_t *)g_dev_ctl.cur_engine;
        if (eng != (const uint8_t *)0) {
            uint32_t sr = *(const volatile uint32_t *)(eng + 0x2e40u);
            uint32_t lo = *(const volatile uint32_t *)(eng + 0x2e08u);
            uint32_t hi = *(const volatile uint32_t *)(eng + 0x2e0cu);
            if (sr >= 8000u && sr <= 48000u && hi == 0u) {
                pos_ms = dev_ctl_div_u64_u32((uint64_t)lo * 1000ull, sr);
            }
        }
        g_dev_state_reply[0] = 0x534e5053u; /* "SNPS" */
        g_dev_state_reply[1] = g_dev_ctl.cur_screen_id;
        g_dev_state_reply[2] = g_dev_ctl.cur_row;
        g_dev_state_reply[3] = g_dev_ctl.cur_tid;
        g_dev_state_reply[4] = pos_ms;
        g_dev_state_reply[5] = g_dev_ctl.cur_dur_ms;
        g_dev_state_reply[6] = g_dev_ctl.cmd_seq;
        g_dev_state_reply[7] = g_dev_ctl.cmd_status;
        uint32_t reply_len = 32u;
#ifdef PATCH_OVERLAY_ID
        /* Opt-in extension; legacy F7 53 remains eight words.
         * Mini live captures (Task 012): ff3e+0xf0 is zero in every
         * overlay, so it cannot identify the child. Resolve stock child Views
         * through ScreenManager::FindView (relative vtable slot +0x9c).
         * View::IsVisible (dc470) tests flags+0x20, mask 0x1800 == 0x0800.
         * Exactly one overlay must be visible, parented to the current focus.
         * Stock np+0x1908 independently arms scrub (5e840 / 923ec).
         */
        if (cdb[2] == 1u) {
#ifdef PATCH_XFADE2_FAILSAFE
            /* Never resolve stock UI objects on the USB task. */
            uint32_t overlay = g_host_overlay;
            if (g_dev_ctl.pending || g_dev_ctl.cur_screen_id != 0xff3eu ||
                PP5020_USEC_TIMER - g_host_overlay_time > 150000u)
                overlay = HOST_OVERLAY_UNKNOWN;
            uint32_t mode = overlay & 255u;
            uint32_t armed = (overlay >> 8) & 255u;
            uint32_t view_id = overlay >> 16;
#else
#include "overlay_snapshot.inc"
#endif
            g_dev_state_reply[8] = 0x4f564c31u; /* OVL1 */
            g_dev_state_reply[9] = mode;
            g_dev_state_reply[10] = view_id;
            g_dev_state_reply[11] = armed;
            reply_len = sizeof(g_dev_state_reply);
        }
#endif
        STOCK_CACHE_FLUSH();
        void *bot = *(void **)((uint8_t *)cmd_obj + 0x08u);
        uint32_t sent = STOCK_USB_BOT_SEND(bot, (const void *)((uint32_t)g_dev_state_reply | 0x10000000u), reply_len);
        *(uint32_t *)((uint8_t *)cmd_obj + 0x04u) += sent;
        *(uint32_t *)((uint8_t *)cmd_obj + 0x1cu) = (sent != reply_len) ? 1u : 0u;
        return 0u;
    }
    if (cdb[0] == 0xF7u && cdb[1] == 0x4bu) {
        uint8_t sub = cdb[2];
        if (sub == 1u) {
            g_dev_ctl.op = 1u;
            g_dev_ctl.arg0 = (uint32_t)cdb[3];
            g_dev_ctl.arg1 = (uint32_t)cdb[4];
        } else if (sub == 2u) {
            int16_t ticks = (int16_t)(((uint16_t)cdb[3] << 8) | (uint16_t)cdb[4]);
            g_dev_ctl.op = 2u;
            g_dev_ctl.arg0 = (uint32_t)(int32_t)ticks;
            g_dev_ctl.arg1 = 0u;
        }
        g_prof.magic = 0x50524f46u;
        g_prof.key_us = *(const volatile uint32_t *)0x60005010u;
        g_prof.first_blit_us = 0u;
        g_prof.browse_us = 0u;
        g_prof.slide_start_us = 0u;
        g_prof.slide_setup_us = 0u;
        g_prof_await_first_blit = 1u;
        g_blit_log_cnt = 0u;
        g_dev_ctl.pending = 1u;
#ifndef PATCH_XFADE2_FAILSAFE
        uint32_t ev[8];
        for (uint32_t i = 0u; i < 8u; i++) ev[i] = 0u;
        ev[0] = EV_KEY_PRESS_AND_HOLD;
        ev[5] = (0xfeu << 16);
        STOCK_POST_EVENT(ev, 0);
#endif
        return 0u;
    }
#ifdef PATCH_SCREENDUMP
    if (cdb[0] == 0x1bu && (cdb[4] & 3u) == 2u) {
        g_live_ejected = 1u;
    }
#endif
#endif /* PATCH_LIVE_FB */
    return STOCK_SCSI_EXEC(lun, cmd_obj);
}

/* ---- Boot Hook (0x000887c4, replaces bl 0x00098928 STOCK_CREATE_TASK) ----
 * Always active in release builds: unconditionally clears patch .bss on every cold or warm
 * boot (PP5020 SDRAM retains stale .bss across warm reboots!) and sets g_boot_inited.
 */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) xf2_boot_capture_fault(void) {
    volatile uint32_t *slot = xf2_fault_slot();
    uint32_t fault = slot[0];
    uint32_t dtag = slot[1];
    slot[0] = 0;
    XF_BOOT_FAULT = 0;
    XF2_PLAY = 0;
    if ((fault ^ XF2_FAULT_TAG) - 1u < XF_FAULT_MAX) {
        XF_BOOT_FAULT = fault;
        if ((dtag & 0xffffff00u) == XF2_DETAIL_TAG) {
            for (unsigned i = 0; i < XF2_DETAIL_WORDS; i++)
                g_xf2_boot_detail[i] = slot[1u + i];
        }
    }
    for (unsigned i = 0; i < XF2_DETAIL_WORDS; i++) slot[1u + i] = 0;
}
#endif
uint32_t hook_boot_init(const char *name, void (*fn)(void), uint32_t arg,
                        uint32_t prio, uint32_t stack_sz, uint32_t a, uint32_t b) {
    force_bss_init();
#ifdef PATCH_XFADE2
    xf2_boot_capture_fault();
#endif
#ifdef PATCH_HEAP_DIAG9
    heap9_sample(1u); /* early boot; tail site is lazy, recorded separately */
#endif
#ifdef PATCH_HEAP_DIAG10
    heap10_request(1u); /* first existing-worker dispatch, not pre-stock boot */
#endif
#ifdef PATCH_USB_SPIN_INST
    {
        extern void usb_spin_arm_fault_inject(void);
        usb_spin_arm_fault_inject();
    }
#endif
    uint32_t ret = STOCK_CREATE_TASK(name, fn, arg, prio, stack_sz, a, b);
#ifdef DEV_AUTOPLAY
    STOCK_CREATE_TASK("AutoPlay", autoplay_task, 0, prio, stack_sz, 0, 0);
#endif
#ifdef PATCH_SCREENDUMP
    STOCK_CREATE_TASK("ScrDump", screendump_task, 0, prio, stack_sz, 0, 0);
#endif
    return ret;
}

/* ---- Phase 6: Binary Like Toggle (Hold Select) + Top-Right Star + 3-Line Title/Artist/Album ----
 * - On-The-Go disabled everywhere: 'kP&H' for KEY_SELECT is intercepted and never posted.
 * - Hold Select on Now Playing toggles liked status: rating == 100 -> 0, else -> 100 (5 stars),
 *   via stock NowPlaying::AdjustRating (clicker + Play Counts dirty).
 * - Shows ONE crisp 9x9 star in the upper-right corner under the battery icon, aligned with the
 *   track-count row ("X of Y", y=22..30, right-aligned at x=124..132) ONLY when Now Playing is
 *   actually on display (np->view_node->state == 1) and rating == 100. Nothing under progress bar.
 * - Replaces Now Playing's 2-child text resource (0x001b0db0: Title + Artist) with a native 3-child
 *   Pixo layout: Title (0x3320) / Artist (0x3321) / Album (0x3322), 13px each + 1px gap = 41px
 *   total, fitting cleanly above the progress bar on the 138x110 LCD.
 */

#if defined(PATCH_NOWPLAYING) || defined(PATCH_HOLDSELECT)
/* Exact Pixo visibility check (stock View::IsVisible at 0x000dc470):
 *   Look up View `view_id` via ScreenManager (0x0006966c, vtable +0x9c).
 *   Stock View::IsVisible is: (v->flags & 0x1800) == 0x0800.
 *   Zero TLS dependency (safe from any task).
 */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"))) is_view_visible(uint32_t view_id) {
#else
static int is_view_visible(uint32_t view_id) {
#endif
    uint8_t *mgr = STOCK_GET_ROOT_WIN();
    if (mgr == (uint8_t *)0) return 0;
    uint32_t vt = *(const uint32_t *)mgr;
    int32_t rel = *(const int32_t *)(vt + 0x9cu);
    typedef uint8_t *(*fn_find_view_t)(uint8_t *, uint32_t);
    fn_find_view_t find_view = (fn_find_view_t)((vt + (uint32_t)rel) & ~3u);
    const uint8_t *v = find_view(mgr, view_id);
    if (v == (const uint8_t *)0) return 0;

    return ((*(const uint32_t *)(v + 0x20u) & 0x1800u) == 0x0800u) ? 1 : 0;
}

static int is_nowplaying_visible(const uint8_t *np) {
    if (np == (const uint8_t *)0) return 0;
    return is_view_visible(0x3308u);
}
#endif

#ifdef PATCH_NOWPLAYING
/* Crisp 9x9 5-pointed star bitmap (bit 8 = left, bit 0 = right) */
static const uint16_t k_star_9x9[9] = {
    0x010u, /* ....X.... */
    0x010u, /* ....X.... */
    0x038u, /* ...XXX... */
    0x1FFu, /* XXXXXXXXX */
    0x0FEu, /* .XXXXXXX. */
    0x07Cu, /* ..XXXXX.. */
    0x06Cu, /* ..XX.XX.. */
    0x0C6u, /* .XX...XX. */
    0x082u, /* .X.....X. */
};

#endif /* PATCH_NOWPLAYING */

#if defined(PATCH_FASTSLIDE) || defined(PATCH_LIVE_FB)
void hook_slide_to_view(void *mgr, uint32_t view_id, uint32_t dir,
                        uint32_t speed, uint32_t dur) {
#ifdef PATCH_FASTSLIDE
    if (g_boot_inited == 0xCAFEBABEu && (g_last_menu_mask & MENU_BIT_FASTSLIDE) != 0u) {
        if (speed > 15u) speed = 15u;
        if (dur > 60u) dur = 60u;
    }
#endif
#ifdef PATCH_LIVE_FB
    uint32_t s_t0 = *(const volatile uint32_t *)0x60005010u;
    if (g_prof.slide_start_us == 0u) g_prof.slide_start_us = s_t0;
#endif
    ((void (*)(void *, uint32_t, uint32_t, uint32_t, uint32_t))0x000d5958)(
        mgr, view_id, dir, speed, dur);
#ifdef PATCH_XFADE2_FAILSAFE
    if (view_id == 0x2512u) {
        xf2_count(&g_xf2_slide_hits);
    }
#endif
#ifdef PATCH_LIVE_FB
    g_prof.slide_setup_us = *(const volatile uint32_t *)0x60005010u - s_t0;
#endif
}
#endif

#ifdef PATCH_NOWPLAYING
/* Lockstep marquee sync for Now Playing Title (0x3320), Artist (0x3321), Album (0x3322). */
static uint8_t *g_np_m_w[3];
static uint8_t  g_np_m_waiting[3];

static int np_marquee_is_scrolling(const uint8_t *w) {
    if (w == (const uint8_t *)0) return 0;
    int32_t text_w = *(const int32_t *)(w + 0xf0u);
    int32_t box_w  = *(const int32_t *)(w + 0xdcu);
    return (text_w > box_w && box_w > 0);
}

/* Hook at 0x00059548 (ScrollingText::Draw text-change reset) & 0x000c92e0 (OnShow):
 * Registers NP widgets and resets all 3 lines to x=0 in lockstep on track change / view show.
 */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) np_scroll_reset_body(uint8_t *w, uint32_t is_pause);
void hook_np_scroll_reset(uint8_t *w, uint32_t is_pause) {
    np_scroll_reset_body(w, is_pause);
}
static void __attribute__((target("thumb"),noinline)) np_scroll_reset_body(uint8_t *w, uint32_t is_pause) {
#else
void hook_np_scroll_reset(uint8_t *w, uint32_t is_pause) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && w != (uint8_t *)0) {
        uint16_t wid = *(const uint16_t *)(w + 0x1cu);
        if (wid >= 0x3320u && wid <= 0x3322u) {
            uint32_t slot = (uint32_t)(wid - 0x3320u);
            g_np_m_w[slot] = w;
            g_np_m_waiting[0] = 0u;
            g_np_m_waiting[1] = 0u;
            g_np_m_waiting[2] = 0u;
            for (uint32_t k = 0u; k < 3u; k++) {
                uint8_t *sib = g_np_m_w[k];
                if (sib != (uint8_t *)0 && sib != w) {
                    int32_t sx = *(const int32_t *)(sib + 0xecu);
                    *(int32_t *)(sib + 0xecu) = 0;
                    sib[0x124u] = 0u;
                    if (sx != 0) {
                        ((void (*)(void *))0x0008c2dc)(sib); /* Invalidate/redraw at x=0 */
                    }
                    ((void (*)(void *, uint32_t))0x000cb8d8)(sib, 1u);
                }
            }
        }
    }
    ((void (*)(void *, uint32_t))0x000cb8d8)(w, is_pause);
}

/* Hook at 0x0007cb10 (ScrollingText::HandleTimerEvent):
 * When any NP line wraps back to x=0 (is_pause==1, scroll_x==0), hold it cleanly at x=0
 * until all active scrolling NP siblings also arrive at x=0, then start one shared 5s pause.
 */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) np_scroll_tick_body(uint8_t *w, uint32_t is_pause);
void hook_np_scroll_tick(uint8_t *w, uint32_t is_pause) {
    np_scroll_tick_body(w, is_pause);
}
static void np_scroll_tick_body(uint8_t *w, uint32_t is_pause) {
#else
void hook_np_scroll_tick(uint8_t *w, uint32_t is_pause) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && w != (uint8_t *)0) {
        uint16_t wid = *(const uint16_t *)(w + 0x1cu);
        if (wid >= 0x3320u && wid <= 0x3322u) {
            uint32_t slot = (uint32_t)(wid - 0x3320u);
            g_np_m_w[slot] = w;
            if (is_pause == 1u && *(const int32_t *)(w + 0xecu) == 0) {
                g_np_m_waiting[slot] = 1u;
                int all_ready = 1;
                for (uint32_t k = 0u; k < 3u; k++) {
                    if (g_np_m_w[k] != (uint8_t *)0 &&
                        np_marquee_is_scrolling(g_np_m_w[k]) &&
                        g_np_m_waiting[k] == 0u) {
                        all_ready = 0;
                        break;
                    }
                }
                if (!all_ready) {
                    ((void (*)(void *))0x000cc7f4)(w + 0xfcu); /* Stop timer, hold at x=0 */
                    return;
                }
                g_np_m_waiting[0] = 0u;
                g_np_m_waiting[1] = 0u;
                g_np_m_waiting[2] = 0u;
                for (uint32_t k = 0u; k < 3u; k++) {
                    if (g_np_m_w[k] != (uint8_t *)0 && np_marquee_is_scrolling(g_np_m_w[k])) {
                        ((void (*)(void *, uint32_t))0x000cb8d8)(g_np_m_w[k], 1u);
                    }
                }
                return;
            }
        }
    }
    ((void (*)(void *, uint32_t))0x000cb8d8)(w, is_pause);
}

/* Native Pixo 3-child replacement for 0x001b0db0 (Title 0x3320 / Artist 0x3321 / Album 0x3322).
 * Uses exact stock line height (15px = 0x0f) and stock inter-line gap (1px = 0x01) -> 47px total
 * (15 + 1 + 15 + 1 + 15), preventing descender (g, j, p, q, y) clipping inside 0xff3d (y=16..63).
 */
static const uint32_t k_np_3line_children[] = {
    0x00000003u, /* child_count = 3 */

    /* Child 0: 0x3320 Track Title (size=0x64, class=0x3180 scrolling Str, h=15 stock) */
    0x00000064u, 0x00003180u, 0x53747220u,
    0x00003320u, 0x00003300u, 0x00000000u, 0x00000800u,
    0x00000000u, 0x80000002u, 0x00000000u, 0x00000000u,
    0x80000002u, 0x00000002u, 0x00000000u, 0x80000008u,
    0x0000000fu, 0x00000000u, 0x80000002u, 0xfffffffeu,
    0x257d0000u, 0x00000000u, 0x00000004u, 0x0000008cu,
    0x00001388u, 0x00000004u, 0x00000019u,

    /* Child 1: 0x3321 Artist (size=0x64, class=0x3180 scrolling Str, 1px below prev, h=15 stock) */
    0x00000064u, 0x00003180u, 0x53747220u,
    0x00003321u, 0x00003300u, 0x00000000u, 0x00000800u,
    0x00000000u, 0x00000300u, 0x00000001u, 0x00000000u,
    0x80000002u, 0x00000002u, 0x00000000u, 0x80000008u,
    0x0000000fu, 0x00000000u, 0x80000002u, 0xfffffffeu,
    0x257d0000u, 0x00000000u, 0x00000004u, 0x0000008cu,
    0x00001388u, 0x00000004u, 0x00000019u,

    /* Child 2: 0x3322 Album (size=0x64, class=0x3180 scrolling Str, 1px below prev, h=15 stock) */
    0x00000064u, 0x00003180u, 0x53747220u,
    0x00003322u, 0x00003300u, 0x00000000u, 0x00000800u,
    0x00000000u, 0x00000300u, 0x00000001u, 0x00000000u,
    0x80000002u, 0x00000002u, 0x00000000u, 0x80000008u,
    0x0000000fu, 0x00000000u, 0x80000002u, 0xfffffffeu,
    0x257d0000u, 0x00000000u, 0x00000004u, 0x0000008cu,
    0x00001388u, 0x00000004u, 0x00000019u,
};

/* Upper-right star under battery icon, aligned with "X of Y" track-count row (y=22..30, x=124..132) */
#define STAR_X0 124u
#define STAR_Y0 22u

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void draw_top_right_star(int liked) {
    uint8_t *fb = MINI_LCD_FB;
    for (uint32_t dy = 0; dy < 9u; dy++) {
        uint32_t py = STAR_Y0 + dy;
        uint16_t row_bits = k_star_9x9[dy];
        for (uint32_t dx = 0; dx < 9u; dx++) {
            uint32_t px = STAR_X0 + dx;
            uint8_t pix = (liked && ((row_bits >> (8u - dx)) & 1u)) ? 3u : 0u;
            uint32_t shift = (3u - (px & 3u)) * 2u;
            uint32_t off = py * MINI_LCD_STRIDE + (px >> 2);
            fb[off] = (uint8_t)((fb[off] & ~(3u << shift)) | (pix << shift));
        }
    }
}

#endif /* PATCH_NOWPLAYING */

/* Hook at all 7 'View' callers of 0x0006f6a0 (creation + layout + resize) */
#ifdef PATCH_XFADE2
static const void * __attribute__((target("thumb"),noinline)) get_view_res_body(uint32_t tag, int res_id);
const void *hook_get_view_res(uint32_t tag, int res_id) {
    return get_view_res_body(tag, res_id);
}
static const void * __attribute__((target("thumb"),noinline)) get_view_res_body(uint32_t tag, int res_id) {
#else
const void *hook_get_view_res(uint32_t tag, int res_id) {
#endif
    const void *p = STOCK_GET_VIEW_RES(tag, res_id);
    if (g_boot_inited == 0xCAFEBABEu) {
        if (p == (const void *)0x001ae6f8u || (tag == 0x56696577u && res_id == 0x2633)) {
            return (const void *)k_about_view_snappy;
        }
#ifdef PATCH_NOWPLAYING
        if (p == (const void *)0x001b0db0u || (tag == 0x56696577u && res_id == 0x3312)) {
            return (const void *)k_np_3line_children;
        }
#endif
    }
    return p;
}

#ifdef PATCH_FASTSLIDE
static uint32_t g_last_body_hash;
static uint8_t  g_last_body_valid;

static uint32_t hash_lcd_body(void) {
    const uint32_t *p = (const uint32_t *)(MINI_LCD_FB + 19u * 36u);
    uint32_t h = 2166136261u;
    for (uint32_t i = 0u; i < (91u * 36u / 4u); i++) {
        h ^= p[i];
        h *= 16777619u;
    }
    return h;
}
#endif

#if defined(PATCH_NOWPLAYING) || defined(PATCH_LIVE_FB)
/* Patched into LCD_BlitRect pointer at 0x000c8450 (replaces 0x000bd464).
 * Stock 0xbd464 returns immediately when c != 0 (offscreen / locked port);
 * fast-exit here too so per-glyph offscreen draws pay zero hook overhead.
 */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) lcd_blit_body(void *, int32_t *, int);
void hook_lcd_blit(void *a, int32_t *rect, int c) {
    lcd_blit_body(a, rect, c);
}
static void lcd_blit_body(void *a, int32_t *rect, int c) {
#else
void hook_lcd_blit(void *a, int32_t *rect, int c) {
#endif
    if (c != 0) {
        return;
    }
    if (g_boot_inited == 0xCAFEBABEu && rect != (int32_t *)0) {
#ifdef PATCH_LIVE_FB
        dev_ctl_refresh_ui_state();
#endif
#ifdef PATCH_NOWPLAYING
        uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
        if (is_nowplaying_visible(np)) {
            int liked = (*(const uint16_t *)(np + 0x1262u) == 100u);
            if (liked) {
                if (rect[0] <= (int32_t)(STAR_Y0 + 8u) && rect[2] >= (int32_t)STAR_Y0) {
                    draw_top_right_star(1);
                    g_star_drawn = 1u;
                }
            } else if (g_star_drawn) {
                /* Clear a previously drawn star only while still on Now Playing (e.g. track advance) */
                draw_top_right_star(0);
                g_star_drawn = 0u;
                int32_t star_rect[4] = {(int32_t)STAR_Y0, (int32_t)STAR_X0,
                                        (int32_t)(STAR_Y0 + 8u), (int32_t)(STAR_X0 + 8u)};
                STOCK_LCD_BLIT(a, star_rect, c);
            }
        } else {
            /* Never draw or clear anything outside Now Playing */
            g_star_drawn = 0u;
        }
#endif
#ifdef PATCH_FASTSLIDE
        if ((g_last_menu_mask & MENU_BIT_FASTSLIDE) != 0u) {
            if (rect[0] == 19 && rect[1] == 0 && rect[2] == 110 && rect[3] == 138) {
                uint32_t h = hash_lcd_body();
                if (g_last_body_valid && h == g_last_body_hash) {
                    return; /* Identical 91x138 body already on LCD: skip 9.2ms redundant flush */
                }
                g_last_body_hash = h;
                g_last_body_valid = 1u;
            } else if (rect[2] > 19) {
                g_last_body_valid = 0u;
            }
        } else {
            g_last_body_valid = 0u;
        }
#endif
    }
#ifdef PATCH_LIVE_FB
    uint32_t blit_t0 = *(const volatile uint32_t *)0x60005010u;
#endif
    STOCK_LCD_BLIT(a, rect, c);
#ifdef PATCH_LIVE_FB
    if (g_boot_inited == 0xCAFEBABEu) {
        uint32_t now = *(const volatile uint32_t *)0x60005010u;
#ifdef PATCH_XFADE2_FAILSAFE
        /* Main is container 0x25e4. Use the focused leaf sampled for F7 53
         * only after the real LCD transfer, including on the boot path. */
        if (rect && !g_xf2_ui_menu_up) {
            uint32_t deadline = g_xf2_ui_ready_deadline;
            if (!deadline && g_dev_ctl.cur_screen_id == 0x2512u)
                xf2_host_schedule_ui_ready();
            else if (deadline && now - deadline < 0x80000000u)
                xf2_host_poll_ui_ready();
        }
#endif
        uint32_t idx = g_blit_log_cnt;
        if (idx < BLIT_LOG_MAX && rect != (int32_t *)0) {
            g_blit_log[idx].dt_us = blit_t0 - g_prof.key_us;
            g_blit_log[idx].dur_us = now - blit_t0;
            g_blit_log[idx].r0 = (int16_t)rect[0];
            g_blit_log[idx].r1 = (int16_t)rect[1];
            g_blit_log[idx].r2 = (int16_t)rect[2];
            g_blit_log[idx].r3 = (int16_t)rect[3];
            g_blit_log_cnt = idx + 1u;
        }
        g_prof.magic = 0x50524f46u;
        g_prof.blit_cnt += 1u;
        if (g_prof_await_first_blit) {
            g_prof.first_blit_us = now;
            g_prof_await_first_blit = 0u;
        }
        g_prof.last_blit_us = now;
        if (g_fb_snap_en != 0u) {
            const uint32_t *src = (const uint32_t *)MINI_LCD_FB;
            uint32_t *dst = (uint32_t *)g_fb_snap;
            for (uint32_t i = 0u; i < (3960u / 4u); i++) {
                dst[i] = src[i];
            }
        }
    }
#endif
}

#endif /* PATCH_NOWPLAYING || PATCH_LIVE_FB */

#if defined(PATCH_NOWPLAYING) || defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED)
/* Hook at 0x0003c858 inside NowPlaying::AdjustRating (replaces bl 0x000c3ef4) */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) rating_commit_body(void *db, uint32_t track_idx, void *rec_in_np);
int hook_rating_commit(void *db, uint32_t track_idx, void *rec_in_np) {
    return rating_commit_body(db, track_idx, rec_in_np);
}
static int rating_commit_body(void *db, uint32_t track_idx, void *rec_in_np) {
#else
int hook_rating_commit(void *db, uint32_t track_idx, void *rec_in_np) {
#endif
    int ret = STOCK_COMMIT_RATING(db, track_idx, rec_in_np);
    if (g_boot_inited == 0xCAFEBABEu && rec_in_np != (void *)0) {
        uint8_t *np = (uint8_t *)rec_in_np - 0x20u;
        uint16_t rating = *(const uint16_t *)(np + 0x1262u);
#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED)
        /* Mirror rating into in-memory TrackRecord[0x7e] so Liked / Shuffle Liked reflect toggles immediately */
        if (db != (void *)0) {
            void *tbl = *(void **)((uint8_t *)db + 0x44u);
            if (tbl != (void *)0) {
                typedef uint32_t (*fn_get_sort_t)(void *);
                typedef uint8_t *(*fn_get_entry_t)(void *, uint32_t, uint32_t, uint32_t);
                uint32_t sort_id = ((fn_get_sort_t)0x000693b4)(db);
                uint8_t *entry = ((fn_get_entry_t)0x0006b614)(tbl, sort_id, 0u, track_idx);
                if (entry != (uint8_t *)0) {
                    uint8_t *tr = *(uint8_t **)(entry + 0x20u);
                    if (tr != (uint8_t *)0) {
                        tr[0x7eu] = (uint8_t)rating;
                    }
                }
            }
        }
#endif
#ifdef PATCH_NOWPLAYING
        if (is_nowplaying_visible(np)) {
            int liked = (rating == 100u);
            draw_top_right_star(liked);
            g_star_drawn = liked ? 1u : 0u;
            int32_t star_rect[4] = {(int32_t)STAR_Y0, (int32_t)STAR_X0,
                                    (int32_t)(STAR_Y0 + 8u), (int32_t)(STAR_X0 + 8u)};
            STOCK_LCD_BLIT((void *)0, star_rect, 0);
        }
#endif
    }
    return ret;
}
#endif /* PATCH_NOWPLAYING || PATCH_LIKED || PATCH_SHUFFLELIKED */

#if defined(PATCH_HOLDSELECT) || defined(PATCH_NOOTG)
#ifdef PATCH_HOLDSELECT
#define CMD_HOLD_POPUP       0x00007ff5u
#define MENU_HOLD_POPUP      0x00007ff4u
#define CMD_POPUP_LIKE       0x00007ff3u
#define CMD_POPUP_ARTIST     0x00007ff2u
#define CMD_POPUP_ALBUM      0x00007ff1u
#define STR_POPUP_LIKE_ID    0x00007ff0u
#define STR_POPUP_UNLIKE_ID  0x00007fefu
#define STR_POPUP_ARTIST_ID  0x00007feeu
#define STR_POPUP_ALBUM_ID   0x00007fedu
#define STR_POPUP_TITLE_ID   0x00007fecu
#define STR_HOLD_POPUP_SET_ID   0x00007febu
#define CMD_HOLD_POPUP_EXIT     0x00007feau
#define STR_HOLD_POPUP_LABEL_ID 0x00007fe9u
#define MENU_BIT_HOLD_POPUP     (1u << 25)
#ifdef PATCH_RADIO
#define CMD_POPUP_RADIO         0x00007fe5u
#define STR_POPUP_RADIO_ID      0x00007fe4u
#define STR_RADIO_SET_ID        0x00007fe3u
#define STR_RADIO_LABEL_ID      0x00007fe2u
#define MENU_BIT_RADIO          (1u << 27)
#endif

static const char k_str_popup_like[]   = "Like";
static const char k_str_popup_unlike[] = "Unlike";
#ifndef PATCH_XFADE2
static const char k_str_popup_artist[] = "Browse Artist";
static const char k_str_popup_album[]  = "Browse Album";
#ifdef PATCH_RADIO
static const char k_str_popup_radio[]  = "Start Radio";
#endif
static const char k_str_popup_title[]  = "Options";
static const char k_str_hold_popup_set[] = "Hold Select";

static const uint32_t k_menu_hold_popup[] = {
    3u,
    /* 0: Like / Unlike (dynamic label via STR_POPUP_LIKE_ID) */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_LIKE,   0x00000000u, (0x0307u << 16) | STR_POPUP_LIKE_ID,   0x00000000u, 0x00005001u, STR_POPUP_LIKE_ID,   0x00000000u,
    /* 1: Browse Artist */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_ARTIST, 0x00000000u, (0x0308u << 16) | STR_POPUP_ARTIST_ID, 0x00000000u, 0x00005001u, STR_POPUP_ARTIST_ID, 0x00000000u,
    /* 2: Browse Album */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_ALBUM,  0x00000000u, (0x0309u << 16) | STR_POPUP_ALBUM_ID,  0x00000000u, 0x00005001u, STR_POPUP_ALBUM_ID,  0x00000000u,
};
#ifdef PATCH_RADIO
static const uint32_t k_menu_hold_popup_4[] = {
    4u,
    /* 0: Like / Unlike */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_LIKE,   0x00000000u, (0x0307u << 16) | STR_POPUP_LIKE_ID,   0x00000000u, 0x00005001u, STR_POPUP_LIKE_ID,   0x00000000u,
    /* 1: Browse Artist */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_ARTIST, 0x00000000u, (0x0308u << 16) | STR_POPUP_ARTIST_ID, 0x00000000u, 0x00005001u, STR_POPUP_ARTIST_ID, 0x00000000u,
    /* 2: Browse Album */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_ALBUM,  0x00000000u, (0x0309u << 16) | STR_POPUP_ALBUM_ID,  0x00000000u, 0x00005001u, STR_POPUP_ALBUM_ID,  0x00000000u,
    /* 3: Start Radio */
    0x00000024u, 0x00000024u, 0x00001b42u, CMD_POPUP_RADIO,  0x00000000u, (0x030au << 16) | STR_POPUP_RADIO_ID,  0x00000000u, 0x00005001u, STR_POPUP_RADIO_ID,  0x00000000u,
};
#endif
#endif /* !PATCH_XFADE2 */
#endif

/* Hook at 0x00091e2c inside key-hold timer task (replaces bl 0x000a5ea4 PostEvent) */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) hold_post_event_body(void *ev, int is_isr);
void hook_hold_post_event(void *ev, int is_isr) {
    hold_post_event_body(ev, is_isr);
}
static void __attribute__((target("thumb"),noinline)) hold_post_event_body(void *ev, int is_isr) {
#else
void hook_hold_post_event(void *ev, int is_isr) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && ev != (void *)0) {
        uint32_t *w = (uint32_t *)ev;
        uint32_t ev_type = w[0];
        uint32_t keycode = (w[5] >> 16) & 0xffu;
        if ((ev_type == EV_KEY_PRESS_AND_HOLD || ev_type == 0x6b417574u /* 'kAut' */) &&
            keycode == (uint32_t)KEY_SELECT) {
            if (!g_hold_sel_consumed) {
                /* Mark Select hold consumed so release suppresses 'kUp '. */
                g_hold_sel_consumed = 1u;
                /* Normalize 'kAut' -> 'kP&H' so 0x91e40 does not re-arm auto-repeat
                 * and the UI thread dispatches it directly to hook_ui_hold_event (0x00168d8c).
                 */
                w[0] = EV_KEY_PRESS_AND_HOLD;
#ifdef PATCH_HOLDSELECT
                STOCK_POST_EVENT(ev, is_isr);
#endif
            }
            return;
        }
    }
    STOCK_POST_EVENT(ev, is_isr);
}

#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) hw_key_body(int keycode, int is_down, int is_isr);
void hook_hw_key(int keycode, int is_down, int is_isr) {
    hw_key_body(keycode, is_down, is_isr);
}
static void __attribute__((target("thumb"),noinline)) hw_key_body(int keycode, int is_down, int is_isr) {
#else
void hook_hw_key(int keycode, int is_down, int is_isr) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && keycode == KEY_SELECT) {
        if (is_down) {
            g_hold_sel_consumed = 0u;
        } else if (g_hold_sel_consumed) {
            g_hold_sel_consumed = 0u;
            *(volatile uint8_t *)(0x103c9f0cu + 4u + (uint32_t)KEY_SELECT) = 0u;
            /* Stop the hold timer just as 0x000a8ed8..0x000a8ee4 does on 'kUp ' */
            if (*(const volatile uint8_t *)(0x103c9eec + 1u) == (uint8_t)KEY_SELECT) {
                ((void (*)(void *))0x0009a9d8u)((void *)0x103c9f8cu);
                *(volatile uint8_t *)(0x103c9eec + 1u) = 0u;
            }
            return;
        }
    }
    STOCK_POST_KEY(keycode, is_down, is_isr);
}
#endif /* PATCH_HOLDSELECT || PATCH_NOOTG */

#ifdef PATCH_HOLDSELECT
#ifdef PATCH_RADIO
#define RADIO_POOL_MAX   96u
#define RADIO_QUEUE_MAX  50u
#define RADIO_GCACHE_MAX 48u

static struct {
    uint16_t pool_idx[RADIO_POOL_MAX];
    int16_t  pool_score[RADIO_POOL_MAX];
    uint32_t pool_art[RADIO_POOL_MAX];
    uint32_t pool_alb[RADIO_POOL_MAX];
    uint8_t  pool_used[RADIO_POOL_MAX];
    uint32_t gcache_id[RADIO_GCACHE_MAX];
    uint16_t gcache_fam[RADIO_GCACHE_MAX];
    uint16_t picked_idx[RADIO_QUEUE_MAX];
    uint32_t picked_art[RADIO_QUEUE_MAX];
    uint32_t picked_alb[RADIO_QUEUE_MAX];
} g_radio_work;

/* Live telemetry readable over F7 52 (RAM read):
 * [0]=0x52414431 ("RAD1"), [1]=build_us, [2]=total_tracks, [3]=eligible_tracks,
 * [4]=pool_count, [5]=queued_count, [6]=seed_tid, [7]=unique_artists
 */
volatile uint32_t g_radio_dbg[8];

static uint32_t radio_xorshift32(uint32_t *st) {
    uint32_t x = *st;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *st = x;
    return x;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static int radio_utf16_has_kw(const uint16_t *s, uint32_t len, const char *kw) {
    uint32_t klen = 0u;
    while (kw[klen] != '\0') klen++;
    if (klen == 0u || len < klen) return 0;
    for (uint32_t i = 0u; i + klen <= len; i++) {
        uint32_t j = 0u;
        for (; j < klen; j++) {
            uint16_t ch = s[i + j];
            if (ch >= 'A' && ch <= 'Z') ch = (uint16_t)(ch + 32u);
            if (ch != (uint16_t)(uint8_t)kw[j]) break;
        }
        if (j == klen) return 1;
    }
    return 0;
}

static uint16_t radio_classify_genre(const uint8_t *tr) {
    const uint16_t *s = (const uint16_t *)0;
    uint32_t len = 0u;
    STOCK_TR_GET_GENRE(tr, &s, &len);
    if (s == (const uint16_t *)0 || len == 0u) return 0u;
    uint16_t m = 0u;
    if (radio_utf16_has_kw(s, len, "rock") || radio_utf16_has_kw(s, len, "indie") ||
        radio_utf16_has_kw(s, len, "alt") || radio_utf16_has_kw(s, len, "grunge") ||
        radio_utf16_has_kw(s, len, "britpop") || radio_utf16_has_kw(s, len, "shoegaze") ||
        radio_utf16_has_kw(s, len, "new wave")) m |= (1u << 0);
    if (radio_utf16_has_kw(s, len, "pop") || radio_utf16_has_kw(s, len, "dance") ||
        radio_utf16_has_kw(s, len, "disco") || radio_utf16_has_kw(s, len, "synth")) m |= (1u << 1);
    if (radio_utf16_has_kw(s, len, "elec") || radio_utf16_has_kw(s, len, "house") ||
        radio_utf16_has_kw(s, len, "techno") || radio_utf16_has_kw(s, len, "trance") ||
        radio_utf16_has_kw(s, len, "ambient") || radio_utf16_has_kw(s, len, "dubstep") ||
        radio_utf16_has_kw(s, len, "chill") || radio_utf16_has_kw(s, len, "downtempo") ||
        radio_utf16_has_kw(s, len, "trip") || radio_utf16_has_kw(s, len, "edm") ||
        radio_utf16_has_kw(s, len, "idm")) m |= (1u << 2);
    if (radio_utf16_has_kw(s, len, "hip") || radio_utf16_has_kw(s, len, "rap") ||
        radio_utf16_has_kw(s, len, "trap")) m |= (1u << 3);
    if (radio_utf16_has_kw(s, len, "r&b") || radio_utf16_has_kw(s, len, "rnb") ||
        radio_utf16_has_kw(s, len, "soul") || radio_utf16_has_kw(s, len, "funk") ||
        radio_utf16_has_kw(s, len, "motown") || radio_utf16_has_kw(s, len, "gospel")) m |= (1u << 4);
    if (radio_utf16_has_kw(s, len, "jazz") || radio_utf16_has_kw(s, len, "blues") ||
        radio_utf16_has_kw(s, len, "swing") || radio_utf16_has_kw(s, len, "bossa") ||
        radio_utf16_has_kw(s, len, "fusion")) m |= (1u << 5);
    if (radio_utf16_has_kw(s, len, "folk") || radio_utf16_has_kw(s, len, "acoustic") ||
        radio_utf16_has_kw(s, len, "singer") || radio_utf16_has_kw(s, len, "americana") ||
        radio_utf16_has_kw(s, len, "bluegrass")) m |= (1u << 6);
    if (radio_utf16_has_kw(s, len, "metal") || radio_utf16_has_kw(s, len, "punk") ||
        radio_utf16_has_kw(s, len, "hardcore") || radio_utf16_has_kw(s, len, "emo") ||
        radio_utf16_has_kw(s, len, "thrash")) m |= (1u << 7);
    if (radio_utf16_has_kw(s, len, "country") || radio_utf16_has_kw(s, len, "western")) m |= (1u << 8);
    if (radio_utf16_has_kw(s, len, "class") || radio_utf16_has_kw(s, len, "orchestr") ||
        radio_utf16_has_kw(s, len, "chamber") || radio_utf16_has_kw(s, len, "opera") ||
        radio_utf16_has_kw(s, len, "piano") || radio_utf16_has_kw(s, len, "symphon") ||
        radio_utf16_has_kw(s, len, "baroque") || radio_utf16_has_kw(s, len, "soundtrack") ||
        radio_utf16_has_kw(s, len, "score")) m |= (1u << 9);
    if (radio_utf16_has_kw(s, len, "reggae") || radio_utf16_has_kw(s, len, "ska") ||
        radio_utf16_has_kw(s, len, "dub")) m |= (1u << 10);
    if (radio_utf16_has_kw(s, len, "latin") || radio_utf16_has_kw(s, len, "salsa") ||
        radio_utf16_has_kw(s, len, "world") || radio_utf16_has_kw(s, len, "afro") ||
        radio_utf16_has_kw(s, len, "celtic") || radio_utf16_has_kw(s, len, "flamenco")) m |= (1u << 11);
    return m;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static uint16_t radio_genre_family_cached(const uint8_t *tr, uint32_t gen_id, uint32_t *cache_len) {
    if (gen_id == 0u) return 0u;
    uint32_t n = *cache_len;
    for (uint32_t i = 0u; i < n; i++) {
        if (g_radio_work.gcache_id[i] == gen_id) {
            return g_radio_work.gcache_fam[i];
        }
    }
    uint16_t fam = radio_classify_genre(tr);
    if (n < RADIO_GCACHE_MAX) {
        g_radio_work.gcache_id[n] = gen_id;
        g_radio_work.gcache_fam[n] = fam;
        *cache_len = n + 1u;
    }
    return fam;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static int radio_start_from_tr(uint8_t *db, uint8_t *np, const uint8_t *seed_tr) {
    if (db == (uint8_t *)0 || seed_tr == (const uint8_t *)0) return 0;
    uint8_t **pls = *(uint8_t ***)(db + 0xa7cu);
    uint32_t n_pls = *(const uint32_t *)(db + 0xa80u);
    uint8_t *master = (pls != (uint8_t **)0 && n_pls > 0u) ? pls[0] : (uint8_t *)0;
    if (master == (uint8_t *)0) return 0;
    uint8_t *mhdr = *(uint8_t **)(master + 0x24u);
    if (mhdr == (uint8_t *)0) return 0;
    uint32_t total = (uint32_t)*(const uint16_t *)(mhdr + 0x2eu);
    if (total == 0u) return 0;

    typedef uint8_t *(*fn_get_entry_t)(void *, uint32_t, uint32_t, uint32_t);
    fn_get_entry_t get_entry = (fn_get_entry_t)0x0006b614u;

    uint32_t t0 = PP5020_USEC_TIMER;
    uint32_t seed_tid  = *(const uint32_t *)(seed_tr + 0x1cu);
    uint32_t seed_art  = *(const uint32_t *)(seed_tr + 0x28u);
    uint32_t seed_alb  = *(const uint32_t *)(seed_tr + 0x30u);
    uint32_t seed_gen  = *(const uint32_t *)(seed_tr + 0x3cu);
    uint16_t seed_year = *(const uint16_t *)(seed_tr + 0x7au);

    uint32_t gcache_len = 0u;
    uint16_t seed_fam = radio_genre_family_cached(seed_tr, seed_gen, &gcache_len);
    uint32_t rng = (t0 ^ (seed_tid * 0x9e3779b1u)) | 1u;

    uint32_t pool_cnt = 0u;
    uint32_t eligible = 0u;
    uint8_t *seed_entry = (uint8_t *)0;

    for (uint32_t i = 0u; i < total; i++) {
        uint8_t *entry = get_entry(master, 1u, 0u, i);
        if (entry == (uint8_t *)0) continue;
        const uint8_t *tr = *(const uint8_t *const *)(entry + 0x20u);
        if (tr == (const uint8_t *)0) continue;

        uint32_t tid = *(const uint32_t *)(tr + 0x1cu);
        if (tr == seed_tr || (seed_tid != 0u && tid == seed_tid)) {
            seed_entry = entry;
            continue;
        }
        /* Skip podcasts / skip-when-shuffling and zero-duration entries */
        if ((tr[0xa6u] & 0x03u) != 0u) continue;
        if (*(const uint32_t *)(tr + 0x5cu) == 0u) continue;
        eligible++;

        uint32_t art = *(const uint32_t *)(tr + 0x28u);
        uint32_t alb = *(const uint32_t *)(tr + 0x30u);
        uint32_t gen = *(const uint32_t *)(tr + 0x3cu);
        uint16_t yr  = *(const uint16_t *)(tr + 0x7au);
        uint8_t  rat = tr[0x7eu];
        uint32_t pc  = *(const uint32_t *)(tr + 0x90u);

        int32_t score = 0;
        if (seed_gen != 0u && gen == seed_gen) {
            score += 40;
        } else if (seed_fam != 0u && gen != 0u) {
            uint16_t fam = radio_genre_family_cached(tr, gen, &gcache_len);
            if ((fam & seed_fam) != 0u) score += 22;
        }
        if (seed_art != 0u && art == seed_art) score += 26;
        if (seed_alb != 0u && alb == seed_alb) score -= 6;
        if (seed_year >= 1900u && yr >= 1900u) {
            uint32_t dy = (yr >= seed_year) ? (uint32_t)(yr - seed_year) : (uint32_t)(seed_year - yr);
            if (dy <= 3u) score += 14;
            else if (dy <= 8u) score += 9;
            else if (dy <= 15u) score += 4;
        }
        if (rat >= 100u) score += 12;
        else if (rat >= 80u) score += 7;
        else if (rat >= 60u) score += 3;
        if (pc >= 10u) score += 6;
        else if (pc >= 3u) score += 4;
        else if (pc >= 1u) score += 2;
        score += (int32_t)(((radio_xorshift32(&rng) & 15u) * 3u) >> 2);

        /* Enforce max 6 tracks per artist in the 128-slot candidate pool */
        uint32_t art_cnt = 0u;
        uint32_t art_min_j = 0u;
        int16_t  art_min_s = 32767;
        if (art != 0u) {
            for (uint32_t j = 0u; j < pool_cnt; j++) {
                if (g_radio_work.pool_art[j] == art) {
                    art_cnt++;
                    if (g_radio_work.pool_score[j] < art_min_s) {
                        art_min_s = g_radio_work.pool_score[j];
                        art_min_j = j;
                    }
                }
            }
        }
        if (art_cnt >= 6u) {
            if (score > (int32_t)art_min_s) {
                g_radio_work.pool_idx[art_min_j]   = (uint16_t)i;
                g_radio_work.pool_score[art_min_j] = (int16_t)score;
                g_radio_work.pool_art[art_min_j]   = art;
                g_radio_work.pool_alb[art_min_j]   = alb;
            }
        } else if (pool_cnt < RADIO_POOL_MAX) {
            g_radio_work.pool_idx[pool_cnt]   = (uint16_t)i;
            g_radio_work.pool_score[pool_cnt] = (int16_t)score;
            g_radio_work.pool_art[pool_cnt]   = art;
            g_radio_work.pool_alb[pool_cnt]   = alb;
            pool_cnt++;
        } else {
            uint32_t min_j = 0u;
            int16_t  min_s = g_radio_work.pool_score[0];
            for (uint32_t j = 1u; j < RADIO_POOL_MAX; j++) {
                if (g_radio_work.pool_score[j] < min_s) {
                    min_s = g_radio_work.pool_score[j];
                    min_j = j;
                }
            }
            if (score > (int32_t)min_s) {
                g_radio_work.pool_idx[min_j]   = (uint16_t)i;
                g_radio_work.pool_score[min_j] = (int16_t)score;
                g_radio_work.pool_art[min_j]   = art;
                g_radio_work.pool_alb[min_j]   = alb;
            }
        }
    }

    if (seed_entry == (uint8_t *)0) return 0;

    for (uint32_t j = 0u; j < pool_cnt; j++) {
        g_radio_work.pool_used[j] = 0u;
    }

    /* Slot 0 is always the seed track */
    g_radio_work.picked_idx[0] = 0xffffu;
    g_radio_work.picked_art[0] = seed_art;
    g_radio_work.picked_alb[0] = seed_alb;
    uint32_t q_cnt = 1u;

    for (uint32_t k = 1u; k < RADIO_QUEUE_MAX && (k - 1u) < pool_cnt; k++) {
        int32_t best_j = -1;
        int32_t best_eff = -32768;
        for (int pass = 0; pass < 2 && best_j < 0; pass++) {
            for (uint32_t j = 0u; j < pool_cnt; j++) {
                if (g_radio_work.pool_used[j]) continue;
                uint32_t art = g_radio_work.pool_art[j];
                uint32_t alb = g_radio_work.pool_alb[j];
                uint32_t art_seen = 0u;
                if (art != 0u) {
                    for (uint32_t p = 0u; p < q_cnt; p++) {
                        if (g_radio_work.picked_art[p] == art) art_seen++;
                    }
                    uint32_t cap = (art == seed_art) ? 4u : 3u;
                    if (pass == 0 && art_seen >= cap) continue;
                }
                int32_t eff = (int32_t)g_radio_work.pool_score[j];
                if (art != 0u) {
                    if (art == g_radio_work.picked_art[k - 1u]) eff -= 100;
                    else if ((k >= 2u && art == g_radio_work.picked_art[k - 2u]) ||
                             (k >= 3u && art == g_radio_work.picked_art[k - 3u])) eff -= 45;
                    eff -= (int32_t)(art_seen * 12u);
                }
                if (alb != 0u && alb == g_radio_work.picked_alb[k - 1u]) eff -= 25;
                if (eff > best_eff) {
                    best_eff = eff;
                    best_j = (int32_t)j;
                }
            }
        }
        if (best_j < 0) break;
        g_radio_work.pool_used[best_j] = 1u;
        g_radio_work.picked_idx[q_cnt] = g_radio_work.pool_idx[best_j];
        g_radio_work.picked_art[q_cnt] = g_radio_work.pool_art[best_j];
        g_radio_work.picked_alb[q_cnt] = g_radio_work.pool_alb[best_j];
        q_cnt++;
    }

    /* Count unique artists in the resulting queue for telemetry */
    uint32_t uniq_art = 0u;
    for (uint32_t p = 0u; p < q_cnt; p++) {
        uint32_t a = g_radio_work.picked_art[p];
        int dup = 0;
        for (uint32_t r = 0u; r < p; r++) {
            if (g_radio_work.picked_art[r] == a) { dup = 1; break; }
        }
        if (!dup) uniq_art++;
    }

    /* Build stock PlayQueue in exact curated order */
    STOCK_DB_FREE_QUEUE(db);
    void *new_q = (void *)0;
    if (STOCK_DB_ALLOC_QUEUE(db, &new_q) != 0 || new_q == (void *)0) return 0;

    STOCK_Q_APPEND(seed_entry, new_q, 0u, 0u);
    for (uint32_t k = 1u; k < q_cnt; k++) {
        uint8_t *e = get_entry(master, 1u, 0u, (uint32_t)g_radio_work.picked_idx[k]);
        if (e != (uint8_t *)0) {
            STOCK_Q_APPEND(e, new_q, 0u, 0u);
        }
    }

    *(void **)(db + 0x44u) = new_q;
    STOCK_Q_SET_SHUFFLE(new_q, 0u);

    uint8_t *first = get_entry(new_q, 1u, 0u, 0u);
    if (first == (uint8_t *)0) {
        STOCK_DB_FREE_QUEUE(db);
        return 0;
    }

    uint8_t *db_owner = *(uint8_t **)db;
    void *ctrl = (db_owner != (uint8_t *)0) ? *(void **)(db_owner + 4u) : (void *)0;
    if (ctrl == (void *)0) return 0;

    if (STOCK_CTRL_SET_QUEUE(ctrl, first) != 0) {
        STOCK_DB_FREE_QUEUE(db);
        return 0;
    }
    if (STOCK_CTRL_PLAY_ENTRY(ctrl, first, 1u) != 0) {
        STOCK_DB_FREE_QUEUE(db);
        return 0;
    }
    STOCK_NOTIFY_TAG(0x706c5347u); /* 'plSG' */
    if (np != (uint8_t *)0) {
        STOCK_NP_REFRESH(np);
    }
    g_queue_dirty = 1u;

    g_radio_dbg[0] = 0x52414431u; /* "RAD1" */
    g_radio_dbg[1] = PP5020_USEC_TIMER - t0;
    g_radio_dbg[2] = total;
    g_radio_dbg[3] = eligible;
    g_radio_dbg[4] = pool_cnt;
    g_radio_dbg[5] = q_cnt;
    g_radio_dbg[6] = seed_tid;
    g_radio_dbg[7] = uniq_art;
    return 1;
}
#endif /* PATCH_RADIO */

static void popup_snapshot_tr(const uint8_t *tr) {
    g_popup_artist_len = 0u;
    g_popup_album_len = 0u;
    if (tr == (const uint8_t *)0) return;

    const uint16_t *p = (const uint16_t *)0;
    uint32_t len = 0u;
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
    hook_tr_get_eff_artist(tr, &p, &len);
#else
    STOCK_TR_GET_ARTIST(tr, &p, &len);
#endif
    if (p != (const uint16_t *)0 && len > 0u) {
        if (len > 128u) len = 128u;
        for (uint32_t i = 0; i < len; i++) g_popup_artist[i] = p[i];
        g_popup_artist_len = len;
    }
    p = (const uint16_t *)0;
    len = 0u;
    STOCK_TR_GET_ALBUM(tr, &p, &len);
    if (p != (const uint16_t *)0 && len > 0u) {
        if (len > 128u) len = 128u;
        for (uint32_t i = 0; i < len; i++) g_popup_album[i] = p[i];
        g_popup_album_len = len;
    }
}

/* Patched into UI-thread 'kP&H' dispatch entry at 0x00168d8c (replaces 0x00091d70).
 * Runs directly on the UI thread when 'kP&H' is dequeued.
 */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) ui_hold_event_body(void *);
void hook_ui_hold_event(void *ev) {
    ui_hold_event_body(ev);
}
static void ui_hold_event_body(void *ev) {
#else
void hook_ui_hold_event(void *ev) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && ev != (void *)0) {
        const uint32_t *w = (const uint32_t *)ev;
        uint32_t keycode = (w[5] >> 16) & 0xffu;
#ifdef PATCH_LIVE_FB
        if (keycode == 0xfeu) {
            dev_ctl_exec_on_ui();
            return;
        }
#endif
        if (keycode == (uint32_t)KEY_SELECT) {
            if ((g_last_menu_mask & MENU_BIT_HOLD_POPUP) != 0u && !is_view_visible(0x261au)) {
                uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
                uint8_t *db = (np != (uint8_t *)0) ? *(uint8_t **)(np + 0x1cu) : (uint8_t *)0;
                uint8_t *mgr = STOCK_GET_ROOT_WIN();
                int ok = 0;
                if (is_view_visible(0x3308u) && np != (uint8_t *)0 && db != (uint8_t *)0) {
                    int32_t track_idx = *(int32_t *)(np + 0x147cu);
                    if (track_idx >= 0) {
                        uint8_t *tr = (uint8_t *)0;
                        void *tbl = *(void **)(db + 0x44u);
                        if (tbl != (void *)0) {
                            typedef uint32_t (*fn_get_sort_t)(void *);
                            typedef uint8_t *(*fn_get_entry_t)(void *, uint32_t, uint32_t, uint32_t);
                            uint32_t sort_id = ((fn_get_sort_t)0x000693b4)(db);
                            uint8_t *entry = ((fn_get_entry_t)0x0006b614)(tbl, sort_id, 0u, (uint32_t)track_idx);
                            if (entry != (uint8_t *)0) {
                                tr = *(uint8_t **)(entry + 0x20u);
                            }
                        }
                        g_popup_src = 1u;
                        g_popup_tr = tr;
                        g_popup_is_liked = (*(const uint16_t *)(np + 0x1262u) == 100u) ? 1u : 0u;
                        g_popup_snap_pending = 1u;
                        g_popup_artist_len = 0u;
                        g_popup_album_len = 0u;
                        ok = 1;
                    }
                } else if ((is_view_visible(0x3301u) || is_view_visible(0x330fu)) &&
                           db != (uint8_t *)0 && mgr != (uint8_t *)0) {
                    void *lv = *(void **)(mgr + 0x24u);
                    int32_t row = (lv != (void *)0) ? STOCK_LISTVIEW_GET_SEL(lv) : -1;
                    uint32_t cnt = *(const uint32_t *)(db + 0xab0u);
                    uint8_t **arr = *(uint8_t ***)(db + 0xaacu);
                    if (row >= 0 && (uint32_t)row < cnt && arr != (uint8_t **)0) {
                        uint8_t *entry = arr[row];
                        uint8_t *tr = (entry != (uint8_t *)0) ? *(uint8_t **)(entry + 0x20u) : (uint8_t *)0;
                        if (tr != (uint8_t *)0) {
                            g_popup_src = 2u;
                            g_popup_tr = tr;
                            g_popup_is_liked = (tr[0x7eu] == 100u) ? 1u : 0u;
                            g_popup_snap_pending = 1u;
                            g_popup_artist_len = 0u;
                            g_popup_album_len = 0u;
                            ok = 1;
                        }
                    }
                }
                if (ok) {
                    void *app = STOCK_GET_APPMGR();
                    if (app != (void *)0) {
                        STOCK_APPMGR_PUSH_STATE_DEF(app, CMD_HOLD_POPUP);
                    }
                }
            }
            return; /* Always suppress stock On-The-Go hold-Select */
        }
    }
    STOCK_UI_HOLD_EVENT(ev);
}
/* Hook at 0x000a8ebc inside key-hold timer starter (replaces bl 0x0009a8d0 STOCK_TIMER_SET).
 * Stock press-and-hold threshold is 2000 ms (set at 0x00088a1c into 0x103c9eec + 0x14).
 * Shorten ONLY KEY_SELECT to 500 ms (0.5 s) while leaving Menu (backlight) and Play (sleep) at 2.0 s.
 */
void hook_hold_timer_start(void *timer, uint32_t ms) {
    if (g_boot_inited == 0xCAFEBABEu &&
        *(const volatile uint8_t *)(0x103c9eec + 1u) == (uint8_t)KEY_SELECT) {
        ms = 500u;
    }
    STOCK_TIMER_SET(timer, ms);
}

/* Patched into NowPlaying vtable slot +0x24 (0x0002633c -> replaces 0x0007d060) */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) nowplaying_event_body(uint8_t *np, void *event);
int hook_nowplaying_event(uint8_t *np, void *event) {
    return nowplaying_event_body(np, event);
}
static int __attribute__((target("thumb"),noinline)) nowplaying_event_body(uint8_t *np, void *event) {
#else
int hook_nowplaying_event(uint8_t *np, void *event) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && g_rate_toggle_pending) {
        g_rate_toggle_pending = 0u;
        if (is_nowplaying_visible(np) && (PP5020_USEC_TIMER - g_rate_toggle_tick) < 3000000u) {
            void *db = *(void **)(np + 0x1c);
            int32_t track_idx = *(int32_t *)(np + 0x147c);
            if (db != (void *)0 && track_idx != -1) {
                uint16_t cur = *(uint16_t *)(np + 0x1262u);
                *(int32_t *)(np + 0x1920u) = (int32_t)cur;
                /* Toggle: liked (100) -> unrated (0); anything else -> liked (100) */
                STOCK_NP_ADJUST_RATING(np, (cur == 100u) ? -100 : 100);
            }
        }
    }
    return STOCK_NP_HANDLE_EVENT(np, event);
}
#elif defined(PATCH_LIVE_FB)
void hook_ui_hold_event(void *ev) {
    if (g_boot_inited == 0xCAFEBABEu && ev != (void *)0) {
        const uint32_t *w = (const uint32_t *)ev;
        uint32_t keycode = (w[5] >> 16) & 0xffu;
        if (keycode == 0xfeu) {
            dev_ctl_exec_on_ui();
            return;
        }
    }
    ((void (*)(void *))0x00091d70)(ev);
}
#endif /* PATCH_HOLDSELECT */

#if defined(PATCH_HOLDSELECT) || defined(PATCH_CROSSFADE) || defined(PATCH_COMPILATIONS)
#ifdef PATCH_HOLDSELECT
#define EXTRA_SET_HOLD 1u
#ifdef PATCH_RADIO
#define EXTRA_SET_RADIO 1u
#else
#define EXTRA_SET_RADIO 0u
#endif
#else
#define EXTRA_SET_HOLD 0u
#define EXTRA_SET_RADIO 0u
#endif
#ifdef PATCH_FASTSLIDE
#define EXTRA_SET_FASTSLIDE 1u
#else
#define EXTRA_SET_FASTSLIDE 0u
#endif
#define EXTRA_SET_MUSIC_VIS 3u /* Podcasts + Composers + Audiobooks (default Off) */
#ifdef PATCH_CROSSFADE
#define EXTRA_SET_XFADE 1u
#else
#define EXTRA_SET_XFADE 0u
#endif
#ifndef PATCH_XFADE2
/* Replacement for stock Settings Menu ('Menu' 0x278d @ 0x19ded8, stock count=15):
 * Inserts Hold Select (default On, bit 25), Start Radio (default On, bit 27),
 * Fast Slide (default On, bit 22), Podcasts (default Off, bit 28),
 * Composers (default Off, bit 29), Audiobooks (default Off, bit 23) below Main Menu,
 * and Crossfade (default Off, bit 26) below Sound Check.
 */
static const uint32_t k_settings_menu_custom[] = {
    15u + EXTRA_SET_HOLD + EXTRA_SET_RADIO + EXTRA_SET_FASTSLIDE + EXTRA_SET_MUSIC_VIS + EXTRA_SET_XFADE,
    /* [0] About */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001b6au, 0x00000000u, 0x0307ffafu, 0x000025aeu, 0x00000008u, 0x0000ffafu, 0x00000000u,
    /* [1] Main Menu */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001b72u, 0x00000000u, 0x0308ffaeu, 0x0000278fu, 0x00002780u, 0x0000ffaeu, 0x00000000u,
#ifdef PATCH_HOLDSELECT
    /* Hold Select (On/Off toggle, default On; w6=setting ID, w8=label Str ID) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_HOLD_POPUP_LABEL_ID, STR_HOLD_POPUP_SET_ID, 0x00002780u, STR_HOLD_POPUP_LABEL_ID, 0x00000000u,
#ifdef PATCH_RADIO
    /* Start Radio (On/Off toggle, default On, Preferences+0xb34 bit 27) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_RADIO_LABEL_ID, STR_RADIO_SET_ID, 0x00002780u, STR_RADIO_LABEL_ID, 0x00000000u,
#endif
#endif
#ifdef PATCH_FASTSLIDE
    /* Fast Slide (On/Off toggle, default On, Preferences+0xb34 bit 22) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_FASTSLIDE_LABEL_ID, STR_FASTSLIDE_SET_ID, 0x00002780u, STR_FASTSLIDE_LABEL_ID, 0x00000000u,
#endif
    /* Podcasts (On/Off toggle, default Off, bit 28) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_PODCASTS_LABEL_ID, STR_PODCASTS_SET_ID, 0x00002780u, STR_PODCASTS_LABEL_ID, 0x00000000u,
    /* Composers (On/Off toggle, default Off, bit 29) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_COMPOSERS_LABEL_ID, STR_COMPOSERS_SET_ID, 0x00002780u, STR_COMPOSERS_LABEL_ID, 0x00000000u,
    /* Audiobooks (On/Off toggle, default Off, bit 23) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_AUDIOBOOKS_LABEL_ID, STR_AUDIOBOOKS_SET_ID, 0x00002780u, STR_AUDIOBOOKS_LABEL_ID, 0x00000000u,
    /* Shuffle, Repeat, Backlight Timer, EQ, Sound Check */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0309ffadu, 0x000027b5u, 0x00002780u, 0x0000ffadu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030affacu, 0x000027b9u, 0x00002780u, 0x0000ffacu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f6au, 0x0000ffaau, 0x030bffabu, 0x000027a3u, 0x00002780u, 0x0000ffabu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f6eu, 0x0000ffa3u, 0x030cffdeu, 0x000027abu, 0x00002780u, 0x0000ffdeu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f9eu, 0x00000000u, 0x030d27beu, 0x000027bdu, 0x00002780u, 0x000027beu, 0x00000000u,
#ifdef PATCH_CROSSFADE
    /* Crossfade (On/Off toggle, default Off, Preferences+0xb34 bit 26) */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_CROSSFADE_LABEL_ID, STR_CROSSFADE_SET_ID, 0x00002780u, STR_CROSSFADE_LABEL_ID, 0x00000000u,
#endif
    /* Remaining stock Settings items */
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030eff9fu, 0x0000283eu, 0x00002780u, 0x0000ff9fu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001feau, 0x00000000u, 0x030fff9eu, 0x000027b3u, 0x00002780u, 0x0000ff9eu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff9du, 0x000027e0u, 0x00002780u, 0x0000ff9du, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f2au, 0x00000000u, 0x0000ff9cu, 0x00002835u, 0x00002780u, 0x0000ff9cu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f32u, 0x00000000u, 0x0000ff9bu, 0x00002836u, 0x00002780u, 0x0000ff9bu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001fc2u, 0x00000000u, 0x0000ffd8u, 0x000027c0u, 0x00002780u, 0x0000ffd8u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001b62u, 0x00000000u, 0x0000ff9au, 0x000025aeu, 0x00000008u, 0x0000ff9au, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f9au, 0x0000ff98u, 0x0000ff99u, 0x00002838u, 0x00002780u, 0x0000ff99u, 0x00000000u,
};
#endif
#endif

#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_CROSSFADE)
typedef uint32_t (*fn_run_tcmd_t)(uint32_t cmd, void *args);
typedef int (*fn_filter_track_t)(uint8_t *db, uint8_t *entry);
typedef void (*fn_db_void_t)(uint8_t *db);
#define STOCK_RUN_TCMD           ((fn_run_tcmd_t)0x00097b98)
#define STOCK_FILTER_TRACK       ((fn_filter_track_t)0x0004c5ec)
#define STOCK_FREE_GENRES        ((fn_db_void_t)0x0008c380)
#define STOCK_FREE_ARTISTS       ((fn_db_void_t)0x0008c3b8)
#define STOCK_FREE_COMPOSERS     ((fn_db_void_t)0x0008c3f0)
#define STOCK_FREE_ALBUMS        ((fn_db_void_t)0x0008c428)
#define STOCK_FREE_TRACKS        ((fn_db_void_t)0x0008c4fc)
#define STOCK_CLEAR_FILTER_CACHE ((fn_db_void_t)0x0008c524)

#define CMD_COMPILATIONS        0x00007ffeu
#define STR_COMPILATIONS_ID     0x00007ffdu
#define CMD_LIKED               0x00007ffcu
#define STR_LIKED_ID            0x00007ffbu
#define CMD_SHUFFLE_LIKED       0x00007ffau
#define STR_SHUFFLE_LIKED_ID    0x00007ff9u
#define CMD_RECENTLY_ADDED      0x00007fd6u
#define STR_RECENTLY_ADDED_ID   0x00007fd5u
#define STR_RECENTLY_ADDED_SET  0x00007fd4u
#define STR_SHUFFLE_LIKED_SET   0x00007ff5u
#define MENU_BIT_RECENTLY_ADDED 0x80000000u

#ifdef PATCH_COMPILATIONS
static const char k_str_compilations[] = "Compilations";
#define EXTRA_COMP 1u
#else
#define EXTRA_COMP 0u
#endif
#ifdef PATCH_LIKED
static const char k_str_liked[] = "Liked";
#define EXTRA_LIKED 1u
#else
#define EXTRA_LIKED 0u
#endif
#ifdef PATCH_SHUFFLELIKED
static const char k_str_shuffle_liked[] = "Shuffle Liked";
static const char k_str_recently_added[] = "Recently Added";

#ifndef PATCH_XFADE2
/* 23-entry replacement for stock Main Menu ('Menu' 0x2512 @ 0x19d7b8, stock count=21):
 * Visible order: Music, Shuffle Liked, Recently Added, Shuffle Songs, Backlight, Settings (+ stock Now Playing).
 */
static const uint32_t k_main_menu_shuffleliked[] = {
    23u,
    /* Music */
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001e0eu, 0x00000000u, 0x030725f3u, 0x000025aeu, 0x00000008u, 0x000025f3u, 0x00000000u,
    /* Shuffle Liked */
    0x00000024u, 0x00000020u, 0x00001b3eu, CMD_SHUFFLE_LIKED, 0x00000000u, STR_SHUFFLE_LIKED_ID, 0x00000000u, 0x00005001u, STR_SHUFFLE_LIKED_ID, 0x00000000u,
    /* Recently Added */
    0x00000024u, 0x00000022u, 0x00001b3eu, CMD_RECENTLY_ADDED, 0x00000000u, STR_RECENTLY_ADDED_ID, 0x000025aeu, 0x00000008u, STR_RECENTLY_ADDED_ID, 0x00000000u,
    /* Shuffle Songs */
    0x00000024u, 0x00000020u, 0x00001b3eu, 0x00001c06u, 0x00000000u, 0x0000260bu, 0x00000000u, 0x00005001u, 0x0000260bu, 0x00000000u,
    /* Backlight */
    0x00000024u, 0x00000020u, 0x00001b3eu, 0x00001edau, 0x00000000u, 0x00002602u, 0x00000000u, 0x00005001u, 0x00002602u, 0x00000000u,
    /* Optional stock items (toggled via Settings > Main Menu prefs) */
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001dcau, 0x00000000u, 0x03082605u, 0x000025aeu, 0x00000008u, 0x00002605u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001e96u, 0x00000000u, 0x030925f1u, 0x000025aeu, 0x00000008u, 0x000025f1u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001e56u, 0x00000000u, 0x030a25f5u, 0x000025aeu, 0x00000008u, 0x000025f5u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001e16u, 0x00000000u, 0x030b25f2u, 0x000025aeu, 0x00000008u, 0x000025f2u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001e72u, 0x00000000u, 0x030c260cu, 0x000025aeu, 0x00000008u, 0x0000260cu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001eb2u, 0x00000000u, 0x030d25f6u, 0x000025aeu, 0x00000008u, 0x000025f6u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001e3au, 0x00000000u, 0x030e25f7u, 0x000025aeu, 0x00000008u, 0x000025f7u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b3eu, 0x00001dfau, 0x00000000u, 0x030f2606u, 0x000025aeu, 0x00000008u, 0x00002606u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x00001c76u, 0x00000000u, 0x00002604u, 0x000025aeu, 0x00000008u, 0x00002604u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x0000224eu, 0x00000000u, 0x000025f8u, 0x000025aeu, 0x00000008u, 0x000025f8u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x000020eeu, 0x00000000u, 0x000025fcu, 0x000025aeu, 0x00000008u, 0x000025fcu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x00002132u, 0x00000000u, 0x000025fdu, 0x000025aeu, 0x00000008u, 0x000025fdu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x00002132u, 0x00000000u, 0x000025feu, 0x000025aeu, 0x00000008u, 0x000025feu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x000021f2u, 0x00000000u, 0x00002600u, 0x000025aeu, 0x00000008u, 0x00002600u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x00001c7eu, 0x00000000u, 0x000025fbu, 0x000025aeu, 0x00000008u, 0x000025fbu, 0x00000000u,
    0x00000024u, 0x00000020u, 0x00001b3eu, 0x00001ef2u, 0x00000000u, 0x00002603u, 0x00000000u, 0x00005001u, 0x00002603u, 0x00000000u,
    /* Settings */
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x00001f1au, 0x00000000u, 0x0000ffbfu, 0x000025aeu, 0x00000008u, 0x0000ffbfu, 0x00000000u,
    /* Now Playing (stock, visible only while playing) */
    0x00000024u, 0x00000022u, 0x00001b3eu, 0x00001d22u, 0x00000000u, 0x000025f0u, 0x000025aeu, 0x00000008u, 0x000025f0u, 0x00000000u,
};
#endif

/* Replacement for Settings > Main Menu ('Menu' 0x278f @ 0x19e134, stock count=19 -> 21).
 * Adds "Shuffle Liked" (bit 24) and "Recently Added" (bit 31) toggles.
 */
#define MENU_BIT_SHUFFLE_LIKED 0x01000000u
#ifndef PATCH_XFADE2
static const uint32_t k_settings_main_menu_shuffleliked[] = {
    21u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0307ff95u, 0x000025f3u, 0x00002780u, 0x0000ff95u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0308ff94u, 0x00002605u, 0x00002780u, 0x0000ff94u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0309ff93u, 0x000025f1u, 0x00002780u, 0x0000ff93u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030aff92u, 0x000025f5u, 0x00002780u, 0x0000ff92u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030bff91u, 0x000025f2u, 0x00002780u, 0x0000ff91u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030cff90u, 0x0000260cu, 0x00002780u, 0x0000ff90u, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030dff8fu, 0x000025f6u, 0x00002780u, 0x0000ff8fu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030eff8eu, 0x000025f7u, 0x00002780u, 0x0000ff8eu, 0x00000000u,
    0x00000024u, 0x00000026u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x030fff8du, 0x00002606u, 0x00002780u, 0x0000ff8du, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff8cu, 0x00002604u, 0x00002780u, 0x0000ff8cu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff8bu, 0x000025f8u, 0x00002780u, 0x0000ff8bu, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff8au, 0x000025fcu, 0x00002780u, 0x0000ff8au, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff89u, 0x000025fdu, 0x00002780u, 0x0000ff89u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff88u, 0x00002600u, 0x00002780u, 0x0000ff88u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff87u, 0x000025fbu, 0x00002780u, 0x0000ff87u, 0x00000000u,
    /* Shuffle Songs */
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff86u, 0x0000260bu, 0x00002780u, 0x0000ff86u, 0x00000000u,
    /* Shuffle Liked */
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x00007ff5u, STR_SHUFFLE_LIKED_ID, 0x00002780u, 0x00007ff5u, 0x00000000u,
    /* Recently Added */
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, STR_RECENTLY_ADDED_SET, STR_RECENTLY_ADDED_ID, 0x00002780u, STR_RECENTLY_ADDED_SET, 0x00000000u,
    /* Backlight, Sleep, Reset Main Menu */
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff85u, 0x00002602u, 0x00002780u, 0x0000ff85u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x00001f5eu, 0x00000000u, 0x0000ff84u, 0x00002603u, 0x00002780u, 0x0000ff84u, 0x00000000u,
    0x00000024u, 0x00000022u, 0x00001b42u, 0x0000200eu, 0x0000ff82u, 0x0000ff83u, 0x00002839u, 0x00002780u, 0x0000ff83u, 0x00000000u,
};
#endif
#endif /* PATCH_SHUFFLELIKED */

#if defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_CROSSFADE) || defined(PATCH_RADIO) || defined(PATCH_COMPILATIONS) || defined(PATCH_FASTSLIDE)
static inline uint32_t custom_menu_xor_bits(void) {
    uint32_t bits = 0u;
#ifdef PATCH_SHUFFLELIKED
    bits |= MENU_BIT_SHUFFLE_LIKED | MENU_BIT_RECENTLY_ADDED;
#endif
#ifdef PATCH_HOLDSELECT
    bits |= MENU_BIT_HOLD_POPUP;
#ifdef PATCH_RADIO
    bits |= MENU_BIT_RADIO;
#endif
#endif
#ifdef PATCH_FASTSLIDE
    bits |= MENU_BIT_FASTSLIDE;
#endif
    return bits;
}

#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED)
#ifdef PATCH_XFADE2
static const uint32_t * __attribute__((target("thumb"),noinline)) build_music_menu(void);
#else
static const uint32_t *build_music_menu(void);
#endif
static void *g_music_menu_view;
#ifdef PATCH_XFADE2
static void *g_group_view; /* stock Settings > Main Menu, shared by our four groups */
#endif
static uint8_t g_reloading_music_menu;
static uint8_t g_menu_mask_loaded;

#ifdef PATCH_XFADE2
/* Read a menu's rows again. Stock's ReloadMenu (0x7ee80) frees the old rows
 * first, then leaves the old row through them. Away from the first row that
 * restarted the player, so bind the new rows before freeing the old ones. */
static void __attribute__((target("thumb"),noinline)) menu_view_reload(uint8_t *view, uint32_t screen) {
    if (!view) return;
    uint8_t *mgr = STOCK_GET_ROOT_WIN();
    if (!mgr) return;
    uint32_t vt = *(const uint32_t *)mgr;
    if (!((void *(*)(uint8_t *, uint32_t))(vt + *(const uint32_t *)(vt + 0x9cu)))(mgr, screen))
        return; /* gone: stock builds it again with the current rows */
    uint32_t *old = *(uint32_t **)(view + 0xe8u);
    uint8_t *rows = *(uint8_t **)(view + 0x8cu);
    ((void (*)(void *, uint32_t))0x000bf59c)(view, 0u); /* MenuView: select row 0 */
    if (rows) *(uint32_t *)(rows + 0x14u) = 0u;         /* row the list last drew */
    void *res = *(void **)(view + 0x14u);
    void *menu = res ? ((void *(*)(void *, uint32_t))0x000492f4)(res, screen)
                     : ((void *(*)(uint32_t))0x00049334)(screen);
    if (!menu) return;
    ((void (*)(void *, void *))0x000c44b4)(view, menu);
    if (old) ((void (*)(void *, uint32_t))(old[0] + *(const uint32_t *)old[0]))(old, 1u);
}
static void __attribute__((target("thumb"),noinline)) reload_music_menu_if_needed(void) {
#else
static void reload_music_menu_if_needed(void) {
#endif
#ifdef PATCH_XFADE2
    if (!g_reloading_music_menu) {
        g_reloading_music_menu = 1u;
        menu_view_reload(g_music_menu_view, 0x25eeu);
        g_reloading_music_menu = 0u;
    }
    return;
#endif
    if (g_music_menu_view != (void *)0 && !g_reloading_music_menu) {
        g_reloading_music_menu = 1u;
        ((void (*)(void *))0x0007ee80)(g_music_menu_view);
        g_reloading_music_menu = 0u;
    }
}

void hook_bind_menu(void *view, void *menu) {
    if (g_boot_inited == 0xCAFEBABEu && view != (void *)0) {
        int16_t mid = *(const int16_t *)((const uint8_t *)view + 28u);
        if (mid == 0x25ee) {
            g_music_menu_view = view;
        }
#ifdef PATCH_XFADE2
        if (mid == 0x278f) g_group_view = view;
#endif
    }
    ((void (*)(void *, void *))0x000c44b4)(view, menu);
}
#endif

#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) get_menu_mask_body(void *prefs);
uint32_t hook_get_menu_mask(void *prefs) {
    return get_menu_mask_body(prefs);
}
static uint32_t get_menu_mask_body(void *prefs) {
#else
uint32_t hook_get_menu_mask(void *prefs) {
#endif
    uint32_t m = ((uint32_t (*)(void *))0x0006d2f0)(prefs);
    if (g_boot_inited == 0xCAFEBABEu) {
        m ^= custom_menu_xor_bits();
        uint32_t prev = g_last_menu_mask;
        (void)prev;
        g_last_menu_mask = m;
#ifdef PATCH_XFADE2
        xf2_fade_load(m);
#endif
#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED)
        uint32_t vis_bits = MENU_BIT_PODCASTS | MENU_BIT_COMPOSERS | MENU_BIT_AUDIOBOOKS;
        if (!g_menu_mask_loaded || ((m ^ prev) & vis_bits) != 0u) {
            g_menu_mask_loaded = 1u;
            reload_music_menu_if_needed();
        }
#endif
    }
    return m;
}

#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) set_menu_mask_body(void *prefs, uint32_t mask);
void hook_set_menu_mask(void *prefs, uint32_t mask) {
    set_menu_mask_body(prefs, mask);
}
static void set_menu_mask_body(void *prefs, uint32_t mask) {
#else
void hook_set_menu_mask(void *prefs, uint32_t mask) {
#endif
    if (g_boot_inited == 0xCAFEBABEu) {
        uint32_t prev = g_last_menu_mask;
        (void)prev;
        g_last_menu_mask = mask;
#ifdef PATCH_XFADE2
        xf2_fade_load(mask);
#endif
        mask ^= custom_menu_xor_bits();
        ((void (*)(void *, uint32_t))0x000c4358)(prefs, mask);
#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED)
        uint32_t vis_bits = MENU_BIT_PODCASTS | MENU_BIT_COMPOSERS | MENU_BIT_AUDIOBOOKS;
        if (((g_last_menu_mask ^ prev) & vis_bits) != 0u) {
            reload_music_menu_if_needed();
        }
#endif
        return;
    }
    ((void (*)(void *, uint32_t))0x000c4358)(prefs, mask);
}

#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) get_menu_bit_body(uint32_t str_id);
uint32_t hook_get_menu_bit(uint32_t str_id) {
    return get_menu_bit_body(str_id);
}
static uint32_t __attribute__((target("thumb"),noinline)) get_menu_bit_body(uint32_t str_id) {
#else
uint32_t hook_get_menu_bit(uint32_t str_id) {
#endif
    if (g_boot_inited == 0xCAFEBABEu) {
#ifdef PATCH_SHUFFLELIKED
        if (str_id == STR_SHUFFLE_LIKED_ID) {
            return MENU_BIT_SHUFFLE_LIKED;
        }
        if (str_id == STR_RECENTLY_ADDED_ID) {
            return MENU_BIT_RECENTLY_ADDED;
        }
#endif
#ifdef PATCH_HOLDSELECT
        if (str_id == STR_HOLD_POPUP_SET_ID) {
            return MENU_BIT_HOLD_POPUP;
        }
#ifdef PATCH_RADIO
        if (str_id == STR_RADIO_SET_ID) {
            return MENU_BIT_RADIO;
        }
#endif
#endif
#ifdef PATCH_CROSSFADE
        if (str_id == STR_CROSSFADE_SET_ID) {
            return MENU_BIT_CROSSFADE;
        }
#endif
        if (str_id == STR_PODCASTS_SET_ID) {
            return MENU_BIT_PODCASTS;
        }
        if (str_id == STR_COMPOSERS_SET_ID) {
            return MENU_BIT_COMPOSERS;
        }
        if (str_id == STR_AUDIOBOOKS_SET_ID) {
            return MENU_BIT_AUDIOBOOKS;
        }
#ifdef PATCH_FASTSLIDE
        if (str_id == STR_FASTSLIDE_SET_ID) {
            return MENU_BIT_FASTSLIDE;
        }
#endif
        if (str_id == 0x00002604u) { /* Extras (Main Menu & Settings > Main Menu): spare bit 21 -> default Off */
            return MENU_BIT_EXTRAS;
        }
    }
    return ((uint32_t (*)(uint32_t))0x00068830)(str_id);
}

#ifdef PATCH_SHUFFLELIKED
/* VM native call hook (0x0009026c & 0x000902b4: mov pc, ip -> b hook_vm_native_call).
 * Fast path (r3 != 3): 2 instructions, zero overhead.
 * Whenever Main Menu (0x2512) updates Shuffle Songs (0x260b) visibility (flag 3),
 * mirror the Shuffle Liked visibility state from g_last_menu_mask bit 24.
 */
typedef uint32_t (*vm_fn6_t)(void *, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);

uint32_t vm_call_hook(void *a0, uint32_t a1, uint32_t a2, uint32_t a3,
                      uint32_t a4, uint32_t a5, vm_fn6_t fn) {
    uint32_t r = fn(a0, a1, a2, a3, a4, a5);
    if (g_boot_inited == 0xCAFEBABEu && a1 == 0x2512u && a2 == 0x260bu && a3 == 3u) {
        uint32_t en = (g_last_menu_mask & MENU_BIT_SHUFFLE_LIKED) ? 1u : 0u;
        fn(a0, 0x2512u, STR_SHUFFLE_LIKED_ID, 3u, en, a5);
        uint32_t ra_en = (g_last_menu_mask & MENU_BIT_RECENTLY_ADDED) ? 1u : 0u;
        fn(a0, 0x2512u, STR_RECENTLY_ADDED_ID, 3u, ra_en, a5);
    }
    return r;
}

__attribute__((naked)) void hook_vm_native_call(void) {
    __asm__ volatile(
        "cmp r3, #3\n\t"
        "movne pc, ip\n\t"
        "push {r4, r5, r6, lr}\n\t"
        "ldr r4, [sp, #16]\n\t"
        "ldr r5, [sp, #20]\n\t"
        "mov r6, ip\n\t"
        "push {r4, r5, r6, r7}\n\t"
        "bl vm_call_hook\n\t"
        "add sp, sp, #16\n\t"
        "pop {r4, r5, r6, pc}\n\t"
    );
}
#endif /* PATCH_SHUFFLELIKED */

#ifndef PATCH_XFADE2
/* Intercept Settings value query (0x0006ff24: bgt 0x700f8) so custom On/Off toggles
 * (Shuffle Liked 0x7ff9, Hold Select 0x7feb, Crossfade 0x7fe8, Start Radio 0x7fe3,
 * Podcasts 0x7fe1, Composers 0x7fdf, Compilations 0x7fdd) route to 0x0007099c.
 */
__attribute__((naked)) void hook_setting_val_ext(void) {
    __asm__ volatile(
        "ldr ip, =0x00007ff9\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007feb\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fe8\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fe3\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fe1\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fdf\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fdd\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fdb\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fd9\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr ip, =0x00007fd5\n\t"
        "cmp r2, ip\n\t"
        "ldreq pc, =0x0007099c\n\t"
        "ldr pc, =0x000700f8\n\t"
        ".ltorg\n\t"
    );
}

/* Intercept Settings click dispatch (0x000c5260: bgt 0xc53ac) so custom On/Off toggles
 * route to 0x000c5e40.
 */
__attribute__((naked)) void hook_setting_click_ext(void) {
    __asm__ volatile(
        "ldr ip, =0x00007ff9\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007feb\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fe8\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fe3\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fe1\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fdf\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fdd\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fdb\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fd9\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr ip, =0x00007fd5\n\t"
        "cmp r0, ip\n\t"
        "ldreq pc, =0x000c5e40\n\t"
        "ldr pc, =0x000c53ac\n\t"
        ".ltorg\n\t"
    );
}
#endif /* !PATCH_XFADE2 */
#endif

#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED)
/* Dynamic Music Menu ('Menu' 0x25ee @ 0x19dd40) builder:
 * Respects Settings toggles: Compilations (bit 30, default On), Podcasts (bit 28, default Off),
 * and Composers (bit 29, default Off).
 */
static uint32_t g_music_menu_dyn[1u + 10u * 10u];

#ifdef PATCH_XFADE2
#include "xfade2_menus.h"
#else
static const uint32_t *build_music_menu(void) {
    static const uint32_t k_all[10][10] = {
        /* 0: Playlists */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001dcau, 0x00000000u, 0x0307ffbeu, 0x00000000u, 0x00005001u, 0x0000ffbeu, 0x00000000u },
        /* 1: Artists */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001e9au, 0x00000000u, 0x0308ffbdu, 0x00000000u, 0x00005001u, 0x0000ffbdu, 0x00000000u },
        /* 2: Albums */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001e5eu, 0x00000000u, 0x0309ffbcu, 0x00000000u, 0x00005001u, 0x0000ffbcu, 0x00000000u },
        /* 3: Compilations (optional, Settings > Compilations bit 30, default On) */
        { 0x00000024u, 0x00000024u, 0x00001b42u,
#ifdef PATCH_COMPILATIONS
          CMD_COMPILATIONS, 0x00000000u, 0x030f7ffdu, 0x00000000u, 0x00005001u, STR_COMPILATIONS_ID,
#else
          0u, 0u, 0u, 0u, 0u, 0u,
#endif
          0x00000000u },
        /* 4: Liked */
        { 0x00000024u, 0x00000024u, 0x00001b42u,
#ifdef PATCH_LIKED
          CMD_LIKED, 0x00000000u, 0x03107ffbu, 0x00000000u, 0x00005001u, STR_LIKED_ID,
#else
          0u, 0u, 0u, 0u, 0u, 0u,
#endif
          0x00000000u },
        /* 5: Songs */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001e16u, 0x00000000u, 0x030affbbu, 0x00000000u, 0x00005001u, 0x0000ffbbu, 0x00000000u },
        /* 6: Podcasts (Settings > Podcasts bit 28, default Off) */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001e76u, 0x00000000u, 0x030bffbau, 0x00000000u, 0x00005001u, 0x0000ffbau, 0x00000000u },
        /* 7: Genres */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001eb6u, 0x00000000u, 0x030cffb9u, 0x00000000u, 0x00005001u, 0x0000ffb9u, 0x00000000u },
        /* 8: Composers (Settings > Composers bit 29, default Off) */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001e42u, 0x00000000u, 0x030dffb8u, 0x00000000u, 0x00005001u, 0x0000ffb8u, 0x00000000u },
        /* 9: Audiobooks */
        { 0x00000024u, 0x00000024u, 0x00001b42u, 0x00001dfau, 0x00000000u, 0x030effb7u, 0x00000000u, 0x00005001u, 0x0000ffb7u, 0x00000000u },
    };
    uint32_t m = g_last_menu_mask;
    uint32_t n = 0u;
    for (uint32_t i = 0u; i < 10u; i++) {
        if (i == 3u) continue; /* Compilations menu item removed; compilations live in Albums */
        if (i == 4u) {
#ifndef PATCH_LIKED
            continue;
#endif
        }
        if (i == 6u && (m & MENU_BIT_PODCASTS) == 0u) continue;
        if (i == 8u && (m & MENU_BIT_COMPOSERS) == 0u) continue;
        if (i == 9u && (m & MENU_BIT_AUDIOBOOKS) == 0u) continue;
        for (uint32_t w = 0u; w < 10u; w++) {
            g_music_menu_dyn[1u + n * 10u + w] = k_all[i][w];
        }
        n++;
    }
    g_music_menu_dyn[0] = n;
    return g_music_menu_dyn;
}
#endif
#endif
#endif /* PATCH_COMPILATIONS || PATCH_LIKED || PATCH_SHUFFLELIKED */

static __attribute__((naked)) const void *orig_get_resource(void *res, uint32_t tag, uint32_t id) {
    (void)res; (void)tag; (void)id;
    __asm__ volatile(
#ifdef PATCH_XFADE2
        /* Supply an ARM LR to stock, then exchange back to resource_body. */
        "push {r4, lr}\nbl 1f\npop {r4, lr}\nbx lr\n1:\n"
#endif
        "push {r2, r3, r4, r5, r6, lr}\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x00071c04\n"
    );
}

/* Patched at GetResource entry 0x00071c00 (b hook_get_resource) */
#ifdef PATCH_XFADE2
/* Keep both stock boundaries in ARM. Stock returns via LDM pc. */
static const void * __attribute__((target("thumb"),noinline)) resource_body(void *,uint32_t,uint32_t);
const void *hook_get_resource(void *res, uint32_t tag, uint32_t id) {
    return resource_body(res, tag, id);
}
static const void *resource_body(void *res, uint32_t tag, uint32_t id) {
#else
const void *hook_get_resource(void *res, uint32_t tag, uint32_t id) {
#endif
    if (g_boot_inited == 0xCAFEBABEu) {
        if (tag == 0x53747220u && id == STR_SNAPPY_LABEL_ID) { /* 'Str ' Snappy */
            return (const void *)k_str_snappy_label;
        }
        if (tag == 0x53747220u && id == STR_SNAPPY_VER_ID) { /* 'Str ' 1.1 */
            return (const void *)k_str_snappy_ver;
        }
#ifdef PATCH_XFADE2
        if (tag == 0x4d656e75u) {
            const void *menu = menu_resource(id);
            if (menu) return menu;
        }
        if (tag == 0x53747220u) {
            const char *text = menu_string(id);
            if (text) return text;
            if (id == STR_SHUFFLE_LIKED_SET) return k_str_shuffle_liked;
        }
#else
#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED)
        if (tag == 0x4d656e75u && id == 0x25eeu) { /* 'Menu' Music */
            return (const void *)build_music_menu();
        }
#endif
#ifdef PATCH_SHUFFLELIKED
        if (tag == 0x4d656e75u && id == 0x2512u) { /* 'Menu' Main */
            return (const void *)k_main_menu_shuffleliked;
        }
        if (tag == 0x4d656e75u && id == 0x278fu) { /* 'Menu' Settings > Main Menu */
            return (const void *)k_settings_main_menu_shuffleliked;
        }
#endif
#endif /* !PATCH_XFADE2 */
#ifdef PATCH_SHUFFLELIKED
        if (tag == 0x53747220u && id == STR_SHUFFLE_LIKED_ID) { /* 'Str ' Shuffle Liked */
            return (const void *)k_str_shuffle_liked;
        }
        if (tag == 0x53747220u && (id == STR_RECENTLY_ADDED_ID || id == STR_RECENTLY_ADDED_SET)) {
            return (const void *)k_str_recently_added;
        }
        if (tag == 0x53747220u && g_db_filter_mode == FILTER_RECENTLY_ADDED &&
            (id < 0x7000u || id >= 0x8000u)) {
            const char *orig_s = (const char *)orig_get_resource(res, tag, id);
            if (orig_s != (const char *)0 &&
                orig_s[0] == 'A' && orig_s[1] == 'l' && orig_s[2] == 'b' &&
                orig_s[3] == 'u' && orig_s[4] == 'm' && orig_s[5] == 's' && orig_s[6] == '\0') {
                return (const void *)k_str_recently_added;
            }
        }
#endif
#ifdef PATCH_COMPILATIONS
        if (tag == 0x53747220u && id == STR_COMPILATIONS_ID) { /* 'Str ' Compilations */
            return (const void *)k_str_compilations;
        }
#endif
#ifdef PATCH_LIKED
        if (tag == 0x53747220u && id == STR_LIKED_ID) { /* 'Str ' Liked */
            return (const void *)k_str_liked;
        }
        if (tag == 0x53747220u && g_db_filter_mode == FILTER_LIKED &&
            (id < 0x7000u || id >= 0x8000u)) {
            const char *orig_s = (const char *)orig_get_resource(res, tag, id);
            if (orig_s != (const char *)0 &&
                orig_s[0] == 'S' && orig_s[1] == 'o' && orig_s[2] == 'n' &&
                orig_s[3] == 'g' && orig_s[4] == 's' && orig_s[5] == '\0') {
                return (const void *)k_str_liked;
            }
        }
#endif
#ifndef PATCH_XFADE2
#if defined(PATCH_HOLDSELECT) || defined(PATCH_CROSSFADE) || defined(PATCH_COMPILATIONS) || defined(PATCH_FASTSLIDE)
        if (tag == 0x4d656e75u && id == 0x278du) { /* 'Menu' Settings */
            return (const void *)k_settings_menu_custom;
        }
        if (tag == 0x53747220u && id == STR_PODCASTS_LABEL_ID) {
            return (const void *)k_str_podcasts_set;
        }
        if (tag == 0x53747220u && id == STR_COMPOSERS_LABEL_ID) {
            return (const void *)k_str_composers_set;
        }
        if (tag == 0x53747220u && id == STR_AUDIOBOOKS_LABEL_ID) {
            return (const void *)k_str_audiobooks_set;
        }
#ifdef PATCH_FASTSLIDE
        if (tag == 0x53747220u && id == STR_FASTSLIDE_LABEL_ID) {
            return (const void *)k_str_fastslide_set;
        }
#endif
#endif
#ifdef PATCH_CROSSFADE
        if (tag == 0x53747220u && id == STR_CROSSFADE_LABEL_ID) {
            return (const void *)k_str_crossfade;
        }
#endif
#ifdef PATCH_HOLDSELECT
        if (tag == 0x4d656e75u && id == MENU_HOLD_POPUP) {
#ifdef PATCH_RADIO
            if ((g_last_menu_mask & MENU_BIT_RADIO) != 0u) {
                return (const void *)k_menu_hold_popup_4;
            }
#endif
            return (const void *)k_menu_hold_popup;
        }
        if (tag == 0x53747220u && id == STR_HOLD_POPUP_LABEL_ID) {
            return (const void *)k_str_hold_popup_set;
        }
#ifdef PATCH_RADIO
        if (tag == 0x53747220u && (id == STR_POPUP_RADIO_ID || id == STR_RADIO_LABEL_ID)) {
            return (const void *)k_str_popup_radio;
        }
#endif
#endif /* HOLDSELECT */
#endif /* !PATCH_XFADE2 */
#ifdef PATCH_HOLDSELECT
        if (tag == 0x53747220u && id == STR_POPUP_LIKE_ID) {
            return (const void *)(g_popup_is_liked ? k_str_popup_unlike : k_str_popup_like);
        }
        if (tag == 0x53747220u && id == STR_POPUP_UNLIKE_ID) {
            return (const void *)k_str_popup_unlike;
        }
#ifndef PATCH_XFADE2
        if (tag == 0x53747220u && id == STR_POPUP_ARTIST_ID) {
            return (const void *)k_str_popup_artist;
        }
        if (tag == 0x53747220u && id == STR_POPUP_ALBUM_ID) {
            return (const void *)k_str_popup_album;
        }
        if (tag == 0x53747220u && id == STR_POPUP_TITLE_ID) {
            return (const void *)k_str_popup_title;
        }
#endif
#endif
    }
    return orig_get_resource(res, tag, id);
}

#if defined(PATCH_COMPILATIONS) || defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT)
#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void invalidate_browse_caches(uint8_t *db, int all) {
    if (db != (uint8_t *)0) {
        STOCK_FREE_ALBUMS(db);
        STOCK_FREE_TRACKS(db);
        if (all) {
            STOCK_FREE_ARTISTS(db);
            STOCK_FREE_COMPOSERS(db);
            STOCK_FREE_GENRES(db);
        }
        STOCK_CLEAR_FILTER_CACHE(db);
    }
    /* Force playback queue rebuild on next track selection when switching between
     * filtered (Liked / Shuffle Liked / Compilations) and unfiltered (Songs / Albums) views.
     */
    g_queue_dirty = 1u;
}

/* Hook at 0x000bfef8 and 0x000bff98 (replaces bl 0x0006c81c is_same_queue) */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) is_same_queue_body(void *db, int idx, uint8_t *is_same);
int hook_is_same_queue(void *db, int idx, uint8_t *is_same) {
    return is_same_queue_body(db, idx, is_same);
}
static int is_same_queue_body(void *db, int idx, uint8_t *is_same) {
#else
int hook_is_same_queue(void *db, int idx, uint8_t *is_same) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && g_queue_dirty) {
        g_queue_dirty = 0u;
        if (is_same != (uint8_t *)0) {
            *is_same = 0u;
        }
        return 0;
    }
    return ((int (*)(void *, int, uint8_t *))0x0006c81c)(db, idx, is_same);
}

/* Hook at 0x0008c678 inside RunTCmd (replaces bl 0x00097b98) */
#ifdef PATCH_XFADE2
static void __attribute__((target("arm"),noinline)) xf2_slide_popup_arm(void *mgr) {
    STOCK_SLIDE_TO_VIEW(mgr, 0x261a, 1u, 30u, 300u);
}
static uint32_t __attribute__((target("thumb"),noinline)) run_tcmd_body(uint32_t cmd, void *args);
uint32_t hook_run_tcmd(uint32_t cmd, void *args) {
    return run_tcmd_body(cmd, args);
}
static uint32_t __attribute__((target("thumb"),noinline)) run_tcmd_body(uint32_t cmd, void *args) {
#else
uint32_t hook_run_tcmd(uint32_t cmd, void *args) {
#endif
    if (g_boot_inited == 0xCAFEBABEu) {
#ifdef PATCH_HOLDSELECT
        if (cmd == CMD_HOLD_POPUP) {
            void *app = STOCK_GET_APPMGR();
            uint8_t *mgr = STOCK_GET_ROOT_WIN();
            if (app != (void *)0 && mgr != (uint8_t *)0) {
                /* Save previous header title binding so CMD_HOLD_POPUP_EXIT restores it on pop */
                g_popup_prev_title_str = STOCK_APPMGR_GET_STR_ID(app, 0x261fu);
                g_popup_prev_title_cls = STOCK_APPMGR_GET_STR_CLS(app, 0x261fu);
                uint8_t *top = *(uint8_t **)((uint8_t *)app + 0x104u);
                if (top != (uint8_t *)0) {
                    *(uint32_t *)(top + 0x10u) = CMD_HOLD_POPUP_EXIT;
                }
                STOCK_APPMGR_SET_STR(app, 0x261fu, STR_POPUP_TITLE_ID);
                STOCK_APPMGR_BIND_KEY(app, 3u, (uint32_t)KEY_MENU, 0x1ac2u);
#ifdef PATCH_XFADE2
                xf2_slide_popup_arm(mgr);
#else
                STOCK_SLIDE_TO_VIEW(mgr, 0x261a, 1u, 30u, 300u);
#endif
                void *menu_view = *(void **)(mgr + 0x24u);
                if (menu_view != (void *)0) {
                    STOCK_LOAD_MENU_RES(menu_view, MENU_HOLD_POPUP);
                    /* MenuView::SetModel calls vt[+0x140](0) before SetRowCount, leaving no row
                     * selected; re-select row 0 now that the 3-item model is populated.
                     */
                    uint32_t mv_vt = *(const uint32_t *)menu_view;
                    int32_t mv_rel = *(const int32_t *)(mv_vt + 0x140u);
                    ((void (*)(void *, int))((mv_vt + (uint32_t)mv_rel) & ~3u))(menu_view, 0);
                }
                STOCK_APPMGR_BIND_KEY(app, 3u, (uint32_t)KEY_SELECT, 0x1b52u);
                STOCK_APPMGR_BIND_KEY(app, 3u, (uint32_t)KEY_MENU, 0x1ac2u);
            }
            return 0u;
        }
#ifdef PATCH_XFADE2
        if (cmd - CMD_GROUP_FIRST < 4u) {
            uint32_t group = cmd - CMD_GROUP_FIRST;
            if (group != g_settings_group) {
                g_settings_group = group;
                menu_view_reload(g_group_view, 0x278fu);
            }
            return STOCK_RUN_TCMD(0x1b72u, args); /* stock Settings > Main Menu */
        }
#endif
        if (cmd == CMD_HOLD_POPUP_EXIT) {
            void *app = STOCK_GET_APPMGR();
            if (app != (void *)0) {
                void *prov = (g_popup_prev_title_cls != 0u)
                             ? STOCK_GET_SINGLETON(g_popup_prev_title_cls)
                             : (void *)0;
                if (prov != (void *)0) {
                    STOCK_APPMGR_SET_STR_PROV(app, 0x261fu, (uint32_t)g_popup_prev_title_str, prov);
                } else {
                    STOCK_APPMGR_SET_STR(app, 0x261fu, (uint32_t)g_popup_prev_title_str);
                }
            }
            return 0u;
        }
        if (cmd == CMD_POPUP_LIKE) {
            uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
            void *app = STOCK_GET_APPMGR();
            if (g_popup_src == 1u && np != (uint8_t *)0) {
                uint16_t cur = *(const uint16_t *)(np + 0x1262u);
                *(int32_t *)(np + 0x1920u) = (int32_t)cur;
                STOCK_NP_ADJUST_RATING(np, (cur == 100u) ? -100 : 100);
            } else if (g_popup_src == 2u && g_popup_tr != (uint8_t *)0) {
                uint8_t new_r = (g_popup_tr[0x7eu] == 100u) ? 0u : 100u;
                g_popup_tr[0x7eu] = new_r;
                /* If this track is also currently playing, mirror into Now Playing & commit */
                if (np != (uint8_t *)0) {
                    uint8_t *db = *(uint8_t **)(np + 0x1cu);
                    int32_t np_idx = *(int32_t *)(np + 0x147cu);
                    if (db != (uint8_t *)0 && np_idx >= 0) {
                        void *tbl = *(void **)(db + 0x44u);
                        if (tbl != (void *)0) {
                            typedef uint32_t (*fn_get_sort_t)(void *);
                            typedef uint8_t *(*fn_get_entry_t)(void *, uint32_t, uint32_t, uint32_t);
                            uint32_t sort_id = ((fn_get_sort_t)0x000693b4)(db);
                            uint8_t *entry = ((fn_get_entry_t)0x0006b614)(tbl, sort_id, 0u, (uint32_t)np_idx);
                            if (entry != (uint8_t *)0 && *(uint8_t **)(entry + 0x20u) == g_popup_tr) {
                                uint16_t cur = *(const uint16_t *)(np + 0x1262u);
                                *(int32_t *)(np + 0x1920u) = (int32_t)cur;
                                STOCK_NP_ADJUST_RATING(np, (new_r == 100u) ? (100 - (int)cur) : -(int)cur);
                            }
                        }
                    }
                }
            }
            if (app != (void *)0) {
                STOCK_APPMGR_POP_STATE(app);
            }
            return 0u;
        }
        if (cmd == CMD_POPUP_ARTIST) {
            uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
            uint8_t *db = (np != (uint8_t *)0) ? *(uint8_t **)(np + 0x1cu) : g_last_db;
            if (g_popup_tr != (uint8_t *)0 && db != (uint8_t *)0) {
                g_db_filter_mode = FILTER_ARTIST;
                invalidate_browse_caches(db, 1);
                return STOCK_RUN_TCMD(0x1e5eu, args); /* Music > Albums filtered to this Artist */
            }
            void *app = STOCK_GET_APPMGR();
            if (app != (void *)0) STOCK_APPMGR_POP_STATE(app);
            return 0u;
        }
        if (cmd == CMD_POPUP_ALBUM) {
            uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
            uint8_t *db = (np != (uint8_t *)0) ? *(uint8_t **)(np + 0x1cu) : g_last_db;
            if (g_popup_tr != (uint8_t *)0 && db != (uint8_t *)0) {
                g_db_filter_mode = FILTER_ALBUM;
                invalidate_browse_caches(db, 1);
                return STOCK_RUN_TCMD(0x1e16u, args); /* Music > Songs filtered to this Album */
            }
            void *app = STOCK_GET_APPMGR();
            if (app != (void *)0) STOCK_APPMGR_POP_STATE(app);
            return 0u;
        }
#ifdef PATCH_RADIO
        if (cmd == CMD_POPUP_RADIO) {
            uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
            uint8_t *db = (np != (uint8_t *)0) ? *(uint8_t **)(np + 0x1cu) : g_last_db;
            void *app = STOCK_GET_APPMGR();
            int started = radio_start_from_tr(db, np, g_popup_tr);
            if (app != (void *)0) {
                STOCK_APPMGR_POP_STATE(app);
                if (started && g_popup_src == 2u) {
                    uint32_t vt = *(const uint32_t *)app;
                    int32_t is_np_rel = *(const int32_t *)(vt + 0x128u);
                    int is_np = ((int (*)(void *))((vt + (uint32_t)is_np_rel) & ~3u))(app);
                    if (is_np != 1) {
                        int32_t go_np_rel = *(const int32_t *)(vt + 0x14cu);
                        ((void (*)(void *, int))((vt + (uint32_t)go_np_rel) & ~3u))(app, 1);
                    }
                }
            }
            return 0u;
        }
#endif
#endif
#if defined(PATCH_SCREENDUMP) && defined(PATCH_SHUFFLELIKED) && !defined(PATCH_LOUDNESS)
        if (cmd == 0x1e0eu) {
            if (g_test_step == 0u) {
                g_test_step = 1u;
                cmd = 0x1b6au; /* Settings > About */
            } else if (g_test_step == 1u) {
                g_test_step = 2u;
                cmd = CMD_SHUFFLE_LIKED;
            }
        }
#endif
#ifdef PATCH_COMPILATIONS
        if (cmd == CMD_COMPILATIONS) {
            g_artists_browse = 0u;
            if (g_db_filter_mode != FILTER_COMPILATIONS) {
                g_db_filter_mode = FILTER_COMPILATIONS;
                invalidate_browse_caches(g_last_db, 0);
            }
            return STOCK_RUN_TCMD(0x1e5eu, args); /* Reuse stock Music > Albums browse */
        }
#endif
#ifdef PATCH_LIKED
        if (cmd == CMD_LIKED) {
            /* Always invalidate so Hold-Select rating toggles are reflected immediately */
            g_artists_browse = 0u;
            g_db_filter_mode = FILTER_LIKED;
            invalidate_browse_caches(g_last_db, 0);
            return STOCK_RUN_TCMD(0x1e16u, args); /* Reuse stock Music > Songs browse */
        }
#endif
#ifdef PATCH_SHUFFLELIKED
        if (cmd == CMD_SHUFFLE_LIKED) {
            g_artists_browse = 0u;
            g_db_filter_mode = FILTER_LIKED;
            invalidate_browse_caches(g_last_db, 0);
            return STOCK_RUN_TCMD(0x1c06u, args); /* Reuse stock Shuffle Songs */
        }
        if (cmd == CMD_RECENTLY_ADDED) {
            g_artists_browse = 0u;
            g_db_filter_mode = FILTER_RECENTLY_ADDED;
            invalidate_browse_caches(g_last_db, 0);
            return STOCK_RUN_TCMD(0x1e56u, args); /* Reuse stock Main > Albums browse with Recently Added header */
        }
#endif
        if (cmd == 0x1e9au || cmd == 0x1e96u) { /* Artists (Music / Main) */
            if (g_db_filter_mode != FILTER_NONE || !g_artists_browse) {
                g_db_filter_mode = FILTER_NONE;
                g_artists_browse = 1u;
                invalidate_browse_caches(g_last_db, 1);
            }
        } else if (g_db_filter_mode != FILTER_NONE || g_artists_browse) {
            switch (cmd) {
                case 0x1e0eu: /* Music */
                case 0x1dcau: /* Playlists */
                case 0x1e5eu: /* Albums (Music) */
                case 0x1e56u: /* Albums (Main) */
                case 0x1e16u: /* Songs */
                case 0x1e76u: /* Podcasts (Music) */
                case 0x1e72u: /* Podcasts (Main) */
                case 0x1eb6u: /* Genres (Music) */
                case 0x1eb2u: /* Genres (Main) */
                case 0x1e42u: /* Composers (Music) */
                case 0x1e3au: /* Composers (Main) */
                case 0x1dfau: /* Audiobooks */
                case 0x1c06u: /* Shuffle Songs */
                    g_db_filter_mode = FILTER_NONE;
                    g_artists_browse = 0u;
                    invalidate_browse_caches(g_last_db, 1);
                    break;
                default:
                    break;
            }
        }
    }
    return STOCK_RUN_TCMD(cmd, args);
}

#ifdef PATCH_XFADE2 /* same code; the test image has no room for copies */
#define fold_u16_ci snappy_fold_u16_ci
#else
static inline uint16_t fold_u16_ci(uint16_t c) {
    if (c >= (uint16_t)'A' && c <= (uint16_t)'Z') return (uint16_t)(c + 32u);
    if (c >= 0x00C0u && c <= 0x00DEu && c != 0x00D7u) return (uint16_t)(c + 32u);
    return c;
}
#endif

/* Unified Snappy collation (matches iPod Video & Classic):
 * - Case-insensitive; Latin-1 (0xC0..0xFF) & Latin Extended-A (0x100..0x17F) fold to base letter (Ö -> o).
 * - Leading punctuation/symbols ignored ('(III)' under I, '† (Anniversary Edition)' under A, pure symbol after Z).
 * - Leading 'The ' skipped as stock (after leading punctuation skip).
 * - Order: Latin A..Z < digits 0..9 < non-Latin scripts (one block after Z, raw UTF-16 order) < pure-symbol.
 */
#ifdef PATCH_XFADE2
#define XF2_THUMB __attribute__((target("thumb")))
#else
#define XF2_THUMB
#endif
static XF2_THUMB uint8_t coll_fold_latin(uint16_t c) {
    if (c >= (uint16_t)'A' && c <= (uint16_t)'Z') return (uint8_t)(c + 32u);
    if (c >= (uint16_t)'a' && c <= (uint16_t)'z') return (uint8_t)c;
    if (c >= 0x00C0u && c <= 0x00FFu) {
        static const uint8_t k_lat1[64] = {
            'a','a','a','a','a','a','a','c','e','e','e','e','i','i','i','i',
            'd','n','o','o','o','o','o', 0 ,'o','u','u','u','u','y','t','s',
            'a','a','a','a','a','a','a','c','e','e','e','e','i','i','i','i',
            'd','n','o','o','o','o','o', 0 ,'o','u','u','u','u','y','t','y'
        };
        return k_lat1[c - 0x00C0u];
    }
    if (c >= 0x0100u && c <= 0x017Fu) {
        static const uint8_t k_lata[128] = {
            'a','a','a','a','a','a','c','c','c','c','c','c','c','c','d','d',
            'd','d','e','e','e','e','e','e','e','e','e','e','g','g','g','g',
            'g','g','g','g','h','h','h','h','i','i','i','i','i','i','i','i',
            'i','i','i','i','j','j','k','k','k','l','l','l','l','l','l','l',
            'l','l','l','n','n','n','n','n','n','n','n','n','o','o','o','o',
            'o','o','o','o','r','r','r','r','r','r','s','s','s','s','s','s',
            's','s','t','t','t','t','t','t','u','u','u','u','u','u','u','u',
            'u','u','u','u','w','w','y','y','y','z','z','z','z','z','z','s'
        };
        return k_lata[c - 0x0100u];
    }
    return 0u;
}

static XF2_THUMB int coll_is_alnum_or_script(uint16_t c) {
    if (coll_fold_latin(c) != 0u) return 1;
    if (c >= (uint16_t)'0' && c <= (uint16_t)'9') return 1;
    if (c < 0x0180u) return 0;
    if (c >= 0x2000u && c <= 0x2BFFu) return 0;
    if (c >= 0x3000u && c <= 0x303Fu) return 0;
    if (c >= 0xFE00u && c <= 0xFE6Fu) return 0;
    if ((c >= 0xFF00u && c <= 0xFF0Fu) || (c >= 0xFF1Au && c <= 0xFF20u) ||
        (c >= 0xFF3Bu && c <= 0xFF40u) || (c >= 0xFF5Bu && c <= 0xFF65u)) return 0;
    return 1;
}

static XF2_THUMB void coll_skip_prefix(const uint16_t *s, uint32_t len,
                             const uint16_t **os, uint32_t *olen) {
    while (len > 0u && !coll_is_alnum_or_script(*s)) {
        s++;
        len--;
    }
    if (len > 4u && coll_fold_latin(s[0]) == 't' && coll_fold_latin(s[1]) == 'h' &&
        coll_fold_latin(s[2]) == 'e' && s[3] == (uint16_t)' ') {
        s += 4;
        len -= 4u;
        while (len > 0u && !coll_is_alnum_or_script(*s)) {
            s++;
            len--;
        }
    }
    *os = s;
    *olen = len;
}

static XF2_THUMB uint32_t coll_char_weight(uint16_t c) {
    if (c >= (uint16_t)'0' && c <= (uint16_t)'9') return 0x0100u + (uint32_t)c;
    uint8_t lat = coll_fold_latin(c);
    if (lat != 0u) return 0x0200u + (uint32_t)lat;
    if (c < 0x0080u) return (uint32_t)c;
    if (!coll_is_alnum_or_script(c)) return 0x0020u;
    return 0x10000u + (uint32_t)c;
}

static XF2_THUMB int coll_cmp_unified(const uint16_t *s1, uint32_t n1,
                            const uint16_t *s2, uint32_t n2) {
    if (s1 == (const uint16_t *)0) n1 = 0u;
    if (s2 == (const uint16_t *)0) n2 = 0u;
    const uint16_t *p1, *p2;
    uint32_t l1, l2;
    coll_skip_prefix(s1, n1, &p1, &l1);
    coll_skip_prefix(s2, n2, &p2, &l2);
    if (l1 == 0u || l2 == 0u) {
        if (l1 != 0u) return -1;
        if (l2 != 0u) return 1;
        uint32_t mn = (n1 < n2) ? n1 : n2;
        for (uint32_t i = 0u; i < mn; i++) {
            if (s1[i] != s2[i]) return (s1[i] < s2[i]) ? -1 : 1;
        }
        return (n1 < n2) ? -1 : (n1 > n2) ? 1 : 0;
    }
    uint32_t mn = (l1 < l2) ? l1 : l2;
    for (uint32_t i = 0u; i < mn; i++) {
        uint32_t w1 = coll_char_weight(p1[i]);
        uint32_t w2 = coll_char_weight(p2[i]);
        if (w1 != w2) return (w1 < w2) ? -1 : 1;
    }
    if (l1 != l2) return (l1 < l2) ? -1 : 1;
    return 0;
}

#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static int utf16_eq_ci_trimmed(const uint16_t *s1, uint32_t n1,
                               const uint16_t *s2, uint32_t n2) {
    if (s1 == (const uint16_t *)0 || s2 == (const uint16_t *)0) return 0;
    while (n1 > 0u && *s1 <= 0x20u) { s1++; n1--; }
    while (n2 > 0u && *s2 <= 0x20u) { s2++; n2--; }
    if (n1 != n2) return 0;
    for (uint32_t i = 0u; i < n1; i++) {
        if (fold_u16_ci(s1[i]) != fold_u16_ci(s2[i])) return 0;
    }
    return 1;
}

#define BROWSE_DEDUP_SLOTS SNAPPY_BROWSE_DEDUP_SLOTS
#define BROWSE_MAX_ITEMS   SNAPPY_BROWSE_MAX_ITEMS
#define BROWSE_KIND_NONE     0u
#define BROWSE_KIND_ARTIST   1u
#define BROWSE_KIND_ALBUM    2u
#define BROWSE_KIND_GENRE    3u
#define BROWSE_KIND_COMPOSER 4u

typedef struct {
    uint32_t        tok;
    const uint16_t *s;
    uint16_t        len;
    uint16_t        aux; /* year for Artist->Albums, aart_id for top-level Albums */
} browse_sort_item_t;

typedef struct {
    union {
        uint64_t           seen[BROWSE_DEDUP_SLOTS];
        browse_sort_item_t sort[BROWSE_MAX_ITEMS];
    } buf;
    uint16_t seen_idx[BROWSE_DEDUP_SLOTS];
    uint32_t meta[BROWSE_MAX_ITEMS];
    uint32_t alb_added[BROWSE_MAX_ITEMS];
    uint16_t alb_row_aart[BROWSE_MAX_ITEMS];
} browse_tables_t;

static browse_tables_t *g_bt;
static browse_tables_t *browse_ensure_tables(void) {
    if (g_bt == (browse_tables_t *)0) {
        g_bt = (browse_tables_t *)STOCK_MALLOC(sizeof(browse_tables_t));
        if (g_bt != (browse_tables_t *)0) {
            uint32_t *p = (uint32_t *)g_bt;
            for (uint32_t i = 0u; i < (sizeof(browse_tables_t) / 4u); i++) p[i] = 0u;
        }
    }
    return g_bt;
}
#define g_browse_buf       (g_bt->buf)
#define g_browse_seen      (g_bt->buf.seen)
#define g_browse_seen_idx  (g_bt->seen_idx)
#define g_browse_meta      (g_bt->meta)
#define g_browse_alb_added (g_bt->alb_added)
#define g_alb_row_aart     (g_bt->alb_row_aart)
static uint32_t g_browse_cnt;
static uint8_t  g_browse_kind;
static uint32_t g_alb_row_cnt;

/* Warm BuildBrowseList+sort cache (once per DB load) for root unfiltered
 * Artists (0), Albums (1), Genres (2), and Recently Added (3).
 * Uses ~4.8 KB SDRAM heap across all 4 lists (0 B static .bss); invalidated on boot / DB reload.
 */
#define BCACHE_SLOTS 4u
typedef struct {
    void     *tdat;
    uint32_t *toks;
    uint16_t *aart; /* non-NULL for Albums / Recently Added */
    uint32_t  cnt;
    uint32_t  cap;
    uint8_t   valid;
} browse_cache_t;
static browse_cache_t g_bcache[BCACHE_SLOTS];
static int8_t g_bcache_cur_slot;

static int bcache_pick_slot(const uint8_t *db, uint32_t kind_arg) {
    if (db == (const uint8_t *)0) return -1;
    /* Only cache unfiltered root lists (Genre +0x70, Artist +0x270, Album +0x670 all empty) */
    if (*(const uint16_t *)(db + 0x70u) != 0u ||
        *(const uint16_t *)(db + 0x270u) != 0u ||
        *(const uint16_t *)(db + 0x670u) != 0u) {
        return -1;
    }
    if (g_db_filter_mode == FILTER_NONE) {
        if (kind_arg == 4u) return 0;     /* Music > Artists */
        if (kind_arg == 2u) return 1;     /* Music > Albums */
        if (kind_arg == 0x40u) return 2;  /* Music > Genres */
    } else if (g_db_filter_mode == FILTER_RECENTLY_ADDED) {
        if (kind_arg == 2u) return 3;     /* Main > Recently Added */
    }
    return -1;
}

/* Hook at 0x00048dc8 (replaces bl 0x93a78 at start of BuildBrowseList loop):
 * Returns >0 (cached count) on warm cache HIT (naked wrapper jumps to 0x48f5c),
 * or 0 on MISS (locks tdat and runs normal BuildBrowseList + hook_browse_end).
 */
#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) browse_begin_body(void *tdat, uint8_t *db, uint32_t *arr, uint32_t kind_arg);
uint32_t hook_browse_begin_impl(void *tdat, uint8_t *db, uint32_t *arr, uint32_t kind_arg) {
    return browse_begin_body(tdat, db, arr, kind_arg);
}
static uint32_t browse_begin_body(void *tdat, uint8_t *db, uint32_t *arr, uint32_t kind_arg) {
#else
uint32_t hook_browse_begin_impl(void *tdat, uint8_t *db, uint32_t *arr, uint32_t kind_arg) {
#endif
    if (g_boot_inited == 0xCAFEBABEu && browse_ensure_tables() != (browse_tables_t *)0) {
#ifdef PATCH_LIVE_FB
        g_prof.browse_start_us = *(const volatile uint32_t *)0x60005010u;
#endif
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
        loudness_flush_pending();
#endif
        int slot = bcache_pick_slot(db, kind_arg);
        g_bcache_cur_slot = (int8_t)slot;
        if (slot >= 0) {
            browse_cache_t *c = &g_bcache[slot];
            if (c->valid && c->tdat == tdat && c->toks != (uint32_t *)0 && c->cnt > 0u) {
                for (uint32_t i = 0u; i < c->cnt; i++) arr[i] = c->toks[i];
                if (c->aart != (uint16_t *)0) {
                    for (uint32_t i = 0u; i < c->cnt; i++) g_alb_row_aart[i] = c->aart[i];
                    g_alb_row_cnt = c->cnt;
                }
#ifdef PATCH_LIVE_FB
                g_prof.browse_us = *(const volatile uint32_t *)0x60005010u - g_prof.browse_start_us;
#endif
                return c->cnt;
            }
        }
        uint32_t *p = (uint32_t *)g_browse_seen;
        for (uint32_t i = 0u; i < BROWSE_DEDUP_SLOTS * 2u; i++) {
            p[i] = 0u;
        }
        g_browse_cnt = 0u;
        g_browse_kind = BROWSE_KIND_NONE;
    } else {
        g_bcache_cur_slot = -1;
    }
    ((void (*)(void *))0x00093a78)(tdat);
    return 0u;
}

__attribute__((naked)) void hook_browse_begin(void) {
    __asm__ volatile(
        "ldr  r3, [sp, #0x218]\n\t"
        "push {lr}\n\t"
        "mov  r1, r5\n\t"
        "mov  r2, r7\n\t"
        "bl   hook_browse_begin_impl\n\t"
        "cmp  r0, #0\n\t"
        "pop  {lr}\n\t"
        "bxeq lr\n\t"
        "mov  r4, r0\n\t"
        "ldr  pc, =0x00048f5c\n\t"
        ".ltorg\n\t"
    );
}

typedef uint32_t (*fn_get_track_str_t)(void *, const uint16_t **, uint32_t *);

#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) browse_get_str_body(
    void *, const uint16_t **, uint32_t *, fn_get_track_str_t);
uint32_t hook_browse_get_str_impl(void *entry, const uint16_t **out_str,
                                  uint32_t *out_len, fn_get_track_str_t fn) {
    return browse_get_str_body(entry, out_str, out_len, fn);
}
static uint32_t browse_get_str_body(void *entry, const uint16_t **out_str,
                                    uint32_t *out_len, fn_get_track_str_t fn) {
#else
uint32_t hook_browse_get_str_impl(void *entry, const uint16_t **out_str,
                                  uint32_t *out_len, fn_get_track_str_t fn) {
#endif
    if (g_boot_inited != 0xCAFEBABEu) {
        return fn(entry, out_str, out_len);
    }
    uint32_t fn_addr = (uint32_t)fn;
    uint8_t kind = BROWSE_KIND_NONE;
    if (fn_addr == 0x0006ea90u) kind = BROWSE_KIND_ARTIST;
    else if (fn_addr == 0x0006ea80u) kind = BROWSE_KIND_ALBUM;
    else if (fn_addr == 0x0006ea98u) kind = BROWSE_KIND_GENRE;
    else if (fn_addr == 0x0006ea88u) kind = BROWSE_KIND_COMPOSER;
    g_browse_kind = kind;

    const uint8_t *tr = (entry != (void *)0)
        ? *(const uint8_t *const *)((const uint8_t *)entry + 0x20u)
        : (const uint8_t *)0;

    uint16_t aart_id = 0u;
    uint32_t ret = 0u;
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
    if (tr != (const uint8_t *)0) {
        aart_id = aart_lookup_tr(tr);
    }
    if (kind == BROWSE_KIND_ARTIST && aart_id >= 1u && aart_id <= g_aart_cnt) {
        *out_str = &g_aart_chars[g_aart_off[aart_id - 1u]];
        *out_len = (uint32_t)g_aart_len[aart_id - 1u];
        ret = 0u;
    } else
#endif
    {
        ret = fn(entry, out_str, out_len);
    }
    if (ret != 0u) return ret;

    const uint16_t *s = *out_str;
    uint32_t n = *out_len;
    if (s == (const uint16_t *)0 || n == 0u) return 1u;
    while (n > 0u && *s <= 0x20u) { s++; n--; }
    if (n == 0u) return 1u;

    if (g_bt == (browse_tables_t *)0) {
        return fn(entry, out_str, out_len);
    }
    int top_albums = (kind == BROWSE_KIND_ALBUM &&
                      g_db_filter_mode != FILTER_ARTIST &&
                      g_db_filter_mode != FILTER_COMPILATIONS &&
                      (g_last_db == (uint8_t *)0 || *(const uint16_t *)(g_last_db + 0x270u) == 0u));
    int is_comp = (tr != (const uint8_t *)0 && (tr[0x11u] & 0x02u) != 0u) ? 1 : 0;
    uint16_t alb_aa = (top_albums && !is_comp) ? aart_id : 0u;
    const uint16_t *art_s = (const uint16_t *)0;
    uint32_t art_len = 0u;
    if (top_albums && !is_comp && alb_aa == 0u && tr != (const uint8_t *)0) {
        STOCK_TR_GET_ARTIST(tr, &art_s, &art_len);
    }
    uint64_t h = browse_hash_album_row(s, n, art_s, art_len, alb_aa, is_comp, top_albums);

    uint16_t yr = (tr != (const uint8_t *)0) ? *(const uint16_t *)(tr + 0x7au) : 0u;
    uint32_t added = (tr != (const uint8_t *)0) ? *(const uint32_t *)(tr + 0x74u) : 0u;
    uint32_t slot = (uint32_t)h & (BROWSE_DEDUP_SLOTS - 1u);
    for (uint32_t p = 0u; p < BROWSE_DEDUP_SLOTS; p++) {
        uint64_t cur = g_browse_seen[slot];
        if (cur == h) {
            if (kind == BROWSE_KIND_ALBUM) {
                uint32_t idx = g_browse_seen_idx[slot];
                if (idx < BROWSE_MAX_ITEMS) {
                    if (yr != 0u) {
                        uint32_t meta = g_browse_meta[idx];
                        uint16_t cur_yr = (uint16_t)(meta >> 16);
                        if (cur_yr == 0u || yr < cur_yr) {
                            g_browse_meta[idx] = ((uint32_t)yr << 16) | (meta & 0xffffu);
                        }
                    }
                    if (added > g_browse_alb_added[idx]) {
                        g_browse_alb_added[idx] = added;
                    }
                }
            }
            return 1u; /* duplicate -> skip */
        }
        if (cur == 0ULL) {
            g_browse_seen[slot] = h;
            uint32_t row = g_browse_cnt;
            g_browse_seen_idx[slot] = (uint16_t)row;
            if (row < BROWSE_MAX_ITEMS) {
                if (kind == BROWSE_KIND_ARTIST) {
                    uint32_t tok = (aart_id != 0u)
                        ? (0x80000000u | (uint32_t)aart_id)
                        : ((tr != (const uint8_t *)0) ? *(const uint32_t *)(tr + 0x28u) : 0u);
                    g_browse_meta[row] = tok;
                } else if (kind == BROWSE_KIND_ALBUM) {
                    g_browse_meta[row] = ((uint32_t)yr << 16) | (uint32_t)alb_aa;
                    g_browse_alb_added[row] = added;
                }
            }
            g_browse_cnt = row + 1u;
            return 0u;
        }
        slot = (slot + 1u) & (BROWSE_DEDUP_SLOTS - 1u);
    }
    return 0u;
}

__attribute__((naked)) void hook_browse_get_str(void) {
    __asm__ volatile(
        "mov r3, sl\n\t"
        "b hook_browse_get_str_impl\n\t"
    );
}

/* Hook at 0x00048e78 (replaces bl 0x40cdc in BuildBrowseList adjacent dedup):
 * hook_browse_get_str already performed exact O(1) dedup (including (album, aart) grouping),
 * so never double-skip adjacent split albums (e.g. III / iii).
 */
int hook_browse_adj_cmp(void *locale, const uint16_t *s1, uint32_t len1,
                        const uint16_t *s2, uint32_t len2) {
    if (g_boot_inited == 0xCAFEBABEu) return 1;
    return ((int (*)(void *, const uint16_t *, uint32_t, const uint16_t *, uint32_t))0x00040cdc)(
        locale, s1, len1, s2, len2);
}

#define STOCK_POOL_GET ((int (*)(void *, uint32_t, const uint16_t **, uint32_t *))0x00073028)

static XF2_THUMB void resolve_aart_str(uint16_t aid, const uint16_t **os, uint32_t *olen) {
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
    if (aid >= 1u && aid <= g_aart_cnt) {
        *os = &g_aart_chars[g_aart_off[aid - 1u]];
        *olen = (uint32_t)g_aart_len[aid - 1u];
        return;
    }
#else
    (void)aid;
#endif
    *os = (const uint16_t *)0;
    *olen = 0u;
}

static XF2_THUMB int cmp_album_top(const browse_sort_item_t *a, const browse_sort_item_t *b) {
    int c = coll_cmp_unified(a->s, a->len, b->s, b->len);
    if (c != 0) return c;
    if (a->aux != b->aux) {
        const uint16_t *sa, *sb;
        uint32_t la, lb;
        resolve_aart_str(a->aux, &sa, &la);
        resolve_aart_str(b->aux, &sb, &lb);
        return coll_cmp_unified(sa, la, sb, lb);
    }
    return 0;
}

/* Hook at 0x00048f58 (replaces bl 0xd8170 at end of BuildBrowseList, while tdat is locked):
 * - Artists: replaces track-artist tokens with album_artist tokens & sorts by unified collation.
 * - Artist -> Albums: sorts by year oldest-first (ties & missing year == 0 by unified collation).
 * - Top-level Albums: sorts by unified collation (ties by album_artist) & records split rows.
 * - Genres / Composers: sorts by unified collation.
 */
#ifdef PATCH_XFADE2
__attribute__((target("thumb")))
#endif
uint32_t hook_browse_end_impl(uint8_t *tdat, uint8_t *db, uint32_t *arr, uint32_t cnt) {
    uint32_t out_cnt = cnt;
    if (g_boot_inited == 0xCAFEBABEu && g_bt != (browse_tables_t *)0 &&
        tdat != (uint8_t *)0 && arr != (uint32_t *)0 &&
        cnt > 0u && cnt <= BROWSE_MAX_ITEMS && g_browse_kind != BROWSE_KIND_NONE) {
        browse_sort_item_t *items = g_browse_buf.sort;
        uint8_t kind = g_browse_kind;

        if (kind == BROWSE_KIND_ARTIST) {
            for (uint32_t i = 0u; i < cnt; i++) {
                uint32_t tok = (i < g_browse_cnt) ? g_browse_meta[i] : arr[i];
                const uint16_t *s = (const uint16_t *)0;
                uint32_t slen = 0u;
                if ((tok & 0x80000000u) != 0u) {
                    resolve_aart_str((uint16_t)(tok & 0x7fffffffu), &s, &slen);
                } else {
                    uint32_t blen = 0u;
                    STOCK_POOL_GET(tdat + 0xdcu, tok, &s, &blen);
                    slen = blen >> 1;
                }
                items[i].tok = tok;
                items[i].s = s;
                items[i].len = (uint16_t)slen;
                items[i].aux = 0u;
            }
            for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
                for (uint32_t i = gap; i < cnt; i++) {
                    browse_sort_item_t tmp = items[i];
                    uint32_t j = i;
                    while (j >= gap && coll_cmp_unified(items[j - gap].s, items[j - gap].len,
                                                        tmp.s, tmp.len) > 0) {
                        items[j] = items[j - gap];
                        j -= gap;
                    }
                    items[j] = tmp;
                }
            }
            for (uint32_t i = 0u; i < cnt; i++) arr[i] = items[i].tok;
        } else if (kind == BROWSE_KIND_ALBUM) {
            int is_artist_view = (db != (uint8_t *)0 && *(const uint16_t *)(db + 0x270u) != 0u) ||
                                 (g_db_filter_mode == FILTER_ARTIST);
            int is_recent = (!is_artist_view && g_db_filter_mode == FILTER_RECENTLY_ADDED);
            for (uint32_t i = 0u; i < cnt; i++) {
                const uint16_t *s = (const uint16_t *)0;
                uint32_t blen = 0u;
                STOCK_POOL_GET(tdat + 0x134u, arr[i], &s, &blen);
                uint32_t meta = (i < g_browse_cnt) ? g_browse_meta[i] : 0u;
                items[i].tok = arr[i];
                items[i].s = s;
                items[i].len = (uint16_t)(blen >> 1);
                items[i].aux = is_artist_view ? (uint16_t)(meta >> 16) : (uint16_t)(meta & 0xffffu);
            }
            if (is_recent) {
                /* Sort by max(date_added) descending, ties by unified album collation; cap at 15 */
                for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
                    for (uint32_t i = gap; i < cnt; i++) {
                        browse_sort_item_t tmp = items[i];
                        uint32_t ta = g_browse_alb_added[i];
                        uint32_t j = i;
                        while (j >= gap) {
                            uint32_t pa = g_browse_alb_added[j - gap];
                            int cmp = (pa != ta) ? ((pa > ta) ? -1 : 1)
                                                 : cmp_album_top(&items[j - gap], &tmp);
                            if (cmp <= 0) break;
                            items[j] = items[j - gap];
                            g_browse_alb_added[j] = pa;
                            j -= gap;
                        }
                        items[j] = tmp;
                        g_browse_alb_added[j] = ta;
                    }
                }
                out_cnt = (cnt > 15u) ? 15u : cnt;
                for (uint32_t i = 0u; i < out_cnt; i++) {
                    arr[i] = items[i].tok;
                    /* Disambiguate if this album name collides with any other album in the library */
                    int split = 0;
                    if (items[i].aux != 0u) {
                        for (uint32_t k = 0u; k < cnt; k++) {
                            if (k != i && utf16_eq_ci_trimmed(items[i].s, items[i].len,
                                                              items[k].s, items[k].len)) {
                                split = 1;
                                break;
                            }
                        }
                    }
                    g_alb_row_aart[i] = split ? items[i].aux : 0u;
                }
                g_alb_row_cnt = out_cnt;
            } else if (is_artist_view) {
                g_alb_row_cnt = 0u;
                for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
                    for (uint32_t i = gap; i < cnt; i++) {
                        browse_sort_item_t tmp = items[i];
                        uint32_t ty = (tmp.aux == 0u) ? 0xffffu : (uint32_t)tmp.aux;
                        uint32_t j = i;
                        while (j >= gap) {
                            browse_sort_item_t *prev = &items[j - gap];
                            uint32_t py = (prev->aux == 0u) ? 0xffffu : (uint32_t)prev->aux;
                            int cmp = (py != ty) ? ((py < ty) ? -1 : 1)
                                                 : coll_cmp_unified(prev->s, prev->len, tmp.s, tmp.len);
                            if (cmp <= 0) break;
                            items[j] = *prev;
                            j -= gap;
                        }
                        items[j] = tmp;
                    }
                }
                for (uint32_t i = 0u; i < cnt; i++) arr[i] = items[i].tok;
            } else {
                for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
                    for (uint32_t i = gap; i < cnt; i++) {
                        browse_sort_item_t tmp = items[i];
                        uint32_t j = i;
                        while (j >= gap && cmp_album_top(&items[j - gap], &tmp) > 0) {
                            items[j] = items[j - gap];
                            j -= gap;
                        }
                        items[j] = tmp;
                    }
                }
                for (uint32_t i = 0u; i < cnt; i++) {
                    arr[i] = items[i].tok;
                    int split = 0;
                    if (i > 0u && utf16_eq_ci_trimmed(items[i - 1u].s, items[i - 1u].len,
                                                      items[i].s, items[i].len)) split = 1;
                    if (i + 1u < cnt && utf16_eq_ci_trimmed(items[i].s, items[i].len,
                                                            items[i + 1u].s, items[i + 1u].len)) split = 1;
                    g_alb_row_aart[i] = split ? items[i].aux : 0u;
                }
                g_alb_row_cnt = cnt;
            }
        } else if (kind == BROWSE_KIND_GENRE || kind == BROWSE_KIND_COMPOSER) {
            uint32_t pool_off = (kind == BROWSE_KIND_GENRE) ? 0x18cu : 0xdcu;
            for (uint32_t i = 0u; i < cnt; i++) {
                const uint16_t *s = (const uint16_t *)0;
                uint32_t blen = 0u;
                STOCK_POOL_GET(tdat + pool_off, arr[i], &s, &blen);
                items[i].tok = arr[i];
                items[i].s = s;
                items[i].len = (uint16_t)(blen >> 1);
                items[i].aux = 0u;
            }
            for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
                for (uint32_t i = gap; i < cnt; i++) {
                    browse_sort_item_t tmp = items[i];
                    uint32_t j = i;
                    while (j >= gap && coll_cmp_unified(items[j - gap].s, items[j - gap].len,
                                                        tmp.s, tmp.len) > 0) {
                        items[j] = items[j - gap];
                        j -= gap;
                    }
                    items[j] = tmp;
                }
            }
            for (uint32_t i = 0u; i < cnt; i++) arr[i] = items[i].tok;
        }
    }
    ((void (*)(void *))0x000d8170)(tdat);
    /* Populate warm browse cache on MISS */
    int slot = (int)g_bcache_cur_slot;
    g_bcache_cur_slot = -1;
    if (g_boot_inited == 0xCAFEBABEu && slot >= 0 && slot < (int)BCACHE_SLOTS &&
        out_cnt > 0u && out_cnt <= BROWSE_MAX_ITEMS) {
        browse_cache_t *c = &g_bcache[slot];
        if (c->toks == (uint32_t *)0 || c->cap < out_cnt) {
            c->toks = (uint32_t *)STOCK_MALLOC(out_cnt * 4u);
            if (slot == 1 || slot == 3) {
                c->aart = (uint16_t *)STOCK_MALLOC(out_cnt * 2u);
            }
            c->cap = (c->toks != (uint32_t *)0) ? out_cnt : 0u;
        }
        if (c->toks != (uint32_t *)0 && c->cap >= out_cnt) {
            for (uint32_t i = 0u; i < out_cnt; i++) c->toks[i] = arr[i];
            if ((slot == 1 || slot == 3) && c->aart != (uint16_t *)0) {
                for (uint32_t i = 0u; i < out_cnt; i++) c->aart[i] = g_alb_row_aart[i];
            }
            c->tdat = tdat;
            c->cnt = out_cnt;
            c->valid = 1u;
        }
    }
#ifdef PATCH_LIVE_FB
    if (g_boot_inited == 0xCAFEBABEu) {
        g_prof.browse_us = *(const volatile uint32_t *)0x60005010u - g_prof.browse_start_us;
    }
#endif
    return out_cnt;
}

__attribute__((naked)) void hook_browse_end(void) {
    __asm__ volatile(
        "push {lr}\n\t"
        "mov  r1, r5\n\t"
        "mov  r2, r7\n\t"
        "mov  r3, r4\n\t"
        "bl   hook_browse_end_impl\n\t"
        "mov  r4, r0\n\t"
        "pop  {pc}\n\t"
    );
}

/* Hook at all 3 callers of GetArtistAtIndex (0x0006b820):
 * Serves interned MHOD 22 strings (bit 31 set) for Artists list rendering & SelectArtist.
 */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) get_artist_at_index_body(
    uint8_t *db, int32_t idx, uint16_t *out_buf);
int hook_get_artist_at_index(uint8_t *db, int32_t idx, uint16_t *out_buf) {
    return get_artist_at_index_body(db, idx, out_buf);
}
static int __attribute__((target("thumb"),noinline)) get_artist_at_index_body(
    uint8_t *db, int32_t idx, uint16_t *out_buf) {
#else
int hook_get_artist_at_index(uint8_t *db, int32_t idx, uint16_t *out_buf) {
#endif
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
    if (g_boot_inited == 0xCAFEBABEu && db != (uint8_t *)0 &&
        out_buf != (uint16_t *)0 && idx >= 0) {
        uint32_t cnt = *(const uint32_t *)(db + 0xa90u);
        uint32_t *arr = *(uint32_t *const *)(db + 0xa8cu);
        if ((uint32_t)idx < cnt && arr != (uint32_t *)0) {
            uint32_t tok = arr[idx];
            if ((tok & 0x80000000u) != 0u) {
                uint32_t aid = tok & 0x7fffffffu;
                if (aid >= 1u && aid <= g_aart_cnt) {
                    uint32_t off = g_aart_off[aid - 1u];
                    uint32_t len = g_aart_len[aid - 1u];
                    if (len > 255u) len = 255u;
                    out_buf[0] = (uint16_t)len;
                    for (uint32_t i = 0u; i < len; i++) {
                        out_buf[1u + i] = g_aart_chars[off + i];
                    }
                    return 0;
                }
            }
        }
    }
#endif
    return ((int (*)(uint8_t *, int32_t, uint16_t *))0x0006b820)(db, idx, out_buf);
}

/* Case-insensitive UTF-16 equality wrapper around stock 0x00040cdc (used by FilterTrack
 * string matches at 0x0004c654..0x0004c7c8).
 */
int hook_utf16_cmp_ci(void *locale, const uint16_t *s1, uint32_t len1,
                      const uint16_t *s2, uint32_t len2) {
    if (g_boot_inited == 0xCAFEBABEu && utf16_eq_ci_trimmed(s1, len1, s2, len2)) {
        return 0;
    }
    return ((int (*)(void *, const uint16_t *, uint32_t, const uint16_t *, uint32_t))0x00040cdc)(
        locale, s1, len1, s2, len2);
}

/* Hook at all 6 callers of FilterTrack (0x0004c5ec).
 * Never write entry[0x1c] = 2 (cache fail), so normal unfiltered views (Songs/Albums/Artists)
 * never see stale cached failures if ClearFilterCache skips clearing [pl+0x124].
 */
#ifdef PATCH_XFADE2
/* Keep the stock entry in ARM and fit the test build in its fixed slot. */
static int __attribute__((target("thumb"),noinline)) filter_body(uint8_t *, uint8_t *);
int hook_filter_track(uint8_t *db, uint8_t *entry) {
    return filter_body(db, entry);
}
static int filter_body(uint8_t *db, uint8_t *entry) {
#else
int hook_filter_track(uint8_t *db, uint8_t *entry) {
#endif
    if (g_boot_inited == 0xCAFEBABEu) {
        g_last_db = db;
        uint8_t mode = g_db_filter_mode;
#ifdef PATCH_COMPILATIONS
        /* Always group compilations out of the root Artists list regardless of whether
         * the Music > Compilations menu item is shown or hidden in Settings.
         */
        if (mode == FILTER_NONE && g_artists_browse && entry != (uint8_t *)0 &&
            *(const uint16_t *)(db + 0x270u) == 0u && *(const uint16_t *)(db + 0x670u) == 0u) {
            const uint8_t *tr = *(const uint8_t *const *)(entry + 0x20u);
            if (tr != (const uint8_t *)0 && (tr[0x11u] & 0x02u) != 0u) {
                return 0;
            }
        }
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
        /* Disambiguate split top-level Albums & Recently Added (e.g. Inner Wave 'III' vs Miike Snow 'iii') */
        if ((mode == FILTER_NONE || mode == FILTER_RECENTLY_ADDED) && entry != (uint8_t *)0 &&
            *(const uint16_t *)(db + 0x270u) == 0u && *(const uint16_t *)(db + 0x670u) != 0u) {
            int32_t sel_idx = *(const int32_t *)(db + 0x68u);
            if (g_bt != (browse_tables_t *)0 && sel_idx >= 0 && (uint32_t)sel_idx < g_alb_row_cnt) {
                uint16_t req_aa = g_alb_row_aart[sel_idx];
                if (req_aa != 0u) {
                    const uint8_t *tr = *(const uint8_t *const *)(entry + 0x20u);
                    if (tr == (const uint8_t *)0 || aart_lookup_tr(tr) != req_aa) {
                        return 0;
                    }
                }
            }
        }
#endif
#endif
        if (mode != FILTER_NONE && entry != (uint8_t *)0) {
            const uint8_t *tr = *(const uint8_t *const *)(entry + 0x20u);
            if (tr == (const uint8_t *)0) {
                return 0;
            }
            if (mode == FILTER_COMPILATIONS && ((tr[0x11u] & 0x02u) == 0u)) {
                return 0;
            }
            if (mode == FILTER_LIKED && tr[0x7eu] != 100u) {
                return 0;
            }
#ifdef PATCH_HOLDSELECT
            if (mode == FILTER_ARTIST || mode == FILTER_ALBUM) {
                if (g_popup_snap_pending) {
                    g_popup_snap_pending = 0u;
                    popup_snapshot_tr(g_popup_tr);
                }
            }
            if (mode == FILTER_ARTIST) {
                const uint16_t *p = (const uint16_t *)0;
                uint32_t len = 0u;
#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
                hook_tr_get_eff_artist(tr, &p, &len);
#else
                STOCK_TR_GET_ARTIST(tr, &p, &len);
#endif
                if (g_popup_artist_len == 0u || p == (const uint16_t *)0 || len == 0u ||
                    !utf16_eq_ci_trimmed(p, len, g_popup_artist, g_popup_artist_len)) {
                    return 0;
                }
            }
            if (mode == FILTER_ALBUM) {
                const uint16_t *p = (const uint16_t *)0;
                uint32_t len = 0u;
                STOCK_TR_GET_ALBUM(tr, &p, &len);
                if (g_popup_album_len == 0u || p == (const uint16_t *)0 || len == 0u ||
                    !utf16_eq_ci_trimmed(p, len, g_popup_album, g_popup_album_len)) {
                    return 0;
                }
            }
#endif
        }
    }
    return STOCK_FILTER_TRACK(db, entry);
}
#endif /* PATCH_COMPILATIONS || PATCH_LIKED || PATCH_SHUFFLELIKED || PATCH_HOLDSELECT */

#ifdef PATCH_GAPLESS
static uint8_t *g_last_engine;

#ifdef PATCH_XFADE2_FAILSAFE
int __attribute__((target("thumb"))) xf2_host_disk_mode(void) {
#ifdef PATCH_LIVE_FB
    return g_dev_ctl.cur_screen_id == 0x3382u;
#else
    return 0;
#endif
}

int __attribute__((target("thumb"))) xf2_host_playback_active(void) {
    if (g_last_engine == (uint8_t *)0) {
        return 0;
    }
    uint8_t st = g_last_engine[0x2994u];
    return st != 1u && st != 2u;
}

int __attribute__((target("thumb"))) xf2_host_xf2_busy(void) {
    return g_xf2_producing || g_xf2_busy != 0u;
}

int __attribute__((target("thumb"))) xf2_host_song_loaded(void) {
    return g_dev_ctl.cur_tid != 0u;
}
/* Something of ours can hang: a song opening, playing or handing back. Same
 * engine choice as xf2_audio_watch, for a start our hooks have not seen. */
int __attribute__((target("thumb"))) xf2_session_running(void) {
    volatile uint8_t *e = g_audio_engine ? g_audio_engine : g_dev_ctl.cur_engine;
    return g_xf2_active || g_xf2_session_live || g_xf2_busy || g_xf2_producing || g_xf2_opening ||
        g_xf2_disarming || g_xf2_stock_loop || xf2_host_playback_active() ||
        (e && (uint8_t)(e[0x2994u] - 1u) >= 2u);
}

void __attribute__((target("thumb"),noinline)) xf2_host_finish_disarm(void) {
    extern uint32_t g_xf2_active;
    XF_XHNG = 0;
    if ((g_xf2_active || g_xf2_session_live || g_xf2_producing) && !g_xf2_stock_loop) {
        g_xf2_need_handback = 1u;
        g_seamless_active = 0;
    }
    g_xf2_active = 0u;
    /* Reclaim session and COP gates immediately so stock takes over cleanly. */
    xf2_session_end();
}
#endif /* PATCH_XFADE2_FAILSAFE */
#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static int flush_fifo_to_pcmq(uint8_t *engine, uint32_t pcm_bytes);
#ifdef PATCH_RATE_SWITCH_TEST
static int flush_direct_to_pcmq(uint8_t *engine, const uint8_t *src, uint32_t pcm_bytes);
#include "rate_switch_test.h"
#endif

#ifdef PATCH_B12_TIMING
/* Read-only timing experiment. Pool layout follows stock 11a4ac/11c024,
 * 144aec/1416b0. Status 9 is READY, not engine submitted counters.
 * IRQ exclusion makes CPU producer + DMA callback publication indivisible.
 * No locks, allocation, USB or logging in the measured path. */
typedef struct {
    uint32_t seq, kind, usec, track, played, dma_started, dma_paused;
    uint32_t ready, slot_bytes, pool_slots, pool_bytes, fifo, ring, heap_free;
    uint32_t flags, value_lo, value_hi, limit_lo, limit_hi, submitted, woken;
} b12_event_t;
typedef struct { uint32_t total, capacity; b12_event_t events[64]; } b12_ring_t;
volatile b12_ring_t g_b12_ring;
/* Keep CPU writes cached consistently; flush each committed publication for USB DMA. */
#define B12_RING g_b12_ring
static b12_event_t g_b12_last_play;
static uint32_t g_b12_initialized;
static uint32_t g_b12_watch, g_b12_dma = 0xffffffffu, g_b12_empty = 0xffffffffu;
static void b12_snapshot(b12_event_t *e, uint32_t kind, uint8_t *eng,
                         uint32_t flags, uint64_t value, uint64_t limit) {
    e->kind = kind; e->usec = PP5020_USEC_TIMER;
    e->track = g_dev_ctl.cur_tid; e->flags = flags;
    e->value_lo = (uint32_t)value; e->value_hi = value >> 32;
    e->limit_lo = (uint32_t)limit; e->limit_hi = limit >> 32;
    e->heap_free = *(volatile uint32_t *)0x103ca028u;
    e->fifo = g_fifo_len; e->ring = g_ring_wr - g_ring_rd;
    e->played = eng ? *(volatile uint32_t *)(eng + 0x2e08u) : 0xffffffffu;
    e->dma_started = eng ? *(volatile uint32_t *)(eng + 0x1940u) : 0xffffffffu;
    e->dma_paused = eng ? *(volatile uint32_t *)(eng + 0x28u) : 0xffffffffu;
    e->submitted = eng ? *(volatile uint32_t *)(eng + 0x1958u) : 0;
    e->woken = eng ? *(volatile uint32_t *)(eng + 0x1954u) : 0;
    e->ready = e->slot_bytes = e->pool_slots = e->pool_bytes = 0;
    uint8_t *q = eng ? *(uint8_t **)(eng + 0x2e80u) : (uint8_t *)0;
    uint8_t *pool = q ? *(uint8_t **)(q + 0x60u) : (uint8_t *)0;
    if (pool) {
        e->pool_slots = *(volatile uint32_t *)(pool + 0x1cu);
        e->slot_bytes = *(volatile uint32_t *)(pool + 0x2cu);
        e->pool_bytes = *(volatile uint32_t *)(pool + 0x28u);
        uint8_t *slots = *(uint8_t **)(pool + 0x30u);
        if (slots && e->pool_slots <= 128u)
            for (uint32_t i = 0; i < e->pool_slots; i++)
                if (*(volatile uint8_t *)(slots + 16u*i + 8u) == 9u) e->ready++;
    }
}
static void b12_publish(const b12_event_t *e) {
    if (!g_b12_initialized) {
        STOCK_CACHE_FLUSH();
        B12_RING.total=0; B12_RING.capacity=64; g_b12_initialized=1;
    }
    uint32_t seq = B12_RING.total + 1u;
    volatile b12_event_t *dst = &B12_RING.events[(seq-1u)&63u];
    dst->seq = 0; const uint32_t *src = (const uint32_t *)e;
    volatile uint32_t *out = (volatile uint32_t *)dst;
    for (uint32_t i=1; i<sizeof(*e)/4u; i++) out[i] = src[i];
    dst->seq = seq; B12_RING.capacity = 64; B12_RING.total = seq;
    STOCK_CACHE_FLUSH();
}
static void b12_record(uint32_t kind, uint8_t *eng, uint32_t flags,
                        uint64_t value, uint64_t limit) {
    uint32_t irq, masked;
    __asm__ volatile("mrs %0, cpsr\norr %1, %0, #0x80\nmsr cpsr_c, %1" : "=r"(irq), "=r"(masked) :: "memory");
    b12_event_t e; b12_snapshot(&e, kind, eng, flags, value, limit); b12_publish(&e);
    __asm__ volatile("msr cpsr_c, %0" :: "r"(irq) : "memory");
}
static void b12_poll(uint8_t *eng) {
    if (!g_b12_watch || !eng) return;
    uint32_t state = *(volatile uint32_t *)(eng+0x1940u) |
                    (*(volatile uint32_t *)(eng+0x28u) << 16);
    if (state != g_b12_dma) { g_b12_dma = state; b12_record(10, eng, 0, state, 0); }
    /* Empty notification is edge-only; raw READY count is attached to every event. */
    uint8_t *q = *(uint8_t **)(eng+0x2e80u);
    uint8_t *pool = q ? *(uint8_t **)(q+0x60u) : (uint8_t *)0;
    if (pool) {
        uint32_t n=*(volatile uint32_t *)(pool+0x1cu), ready=0;
        uint8_t *slots=*(uint8_t **)(pool+0x30u);
        if (slots && n<=128u) for (uint32_t i=0;i<n;i++)
            if (*(volatile uint8_t *)(slots+16u*i+8u)==9u) ready++;
        uint32_t empty = ready==0u;
        if (empty != g_b12_empty) { g_b12_empty=empty; if(empty) b12_record(11,eng,0,0,0); }
    }
}
void b12_track_open_start(uint8_t *eng) { ensure_bss_init(); b12_record(14,eng,0,0,0); }
__attribute__((naked)) void hook_b12_track_open(void) {
    __asm__ volatile("push {r0-r3, ip, lr}\nbl b12_track_open_start\npop {r0-r3, ip, lr}\n"
                     "push {r4-r11, lr}\nldr pc, [pc, #-4]\n.word 0x0010cc50\n");
}
void b12_open_start(void) { b12_record(6,g_last_engine,0,0,0); }
void b12_open_end(void) { b12_record(7,g_last_engine,0,0,0); }
/* Replace stock MOV pc,ip at 10d0fc with BL. Preserve arguments, callee
 * saved registers, return value and 8-byte stack alignment at each call. */
__attribute__((naked)) void hook_b12_open(void) {
    __asm__ volatile(
        "push {r0-r4, lr}\nmov r4, ip\nbl b12_open_start\n"
        "ldmia sp, {r0-r3}\nmov lr, pc\nmov pc, r4\n"
        "stmia sp, {r0-r3}\nbl b12_open_end\n"
        "pop {r0-r4, pc}\n");
}
#define B12_EVENT(k,e,f,v,l) b12_record(k,e,f,v,l)
#else
#define B12_EVENT(k,e,f,v,l) ((void)0)
#endif

/* ---- Hook 9: direct playlist advance without IPC (0x0010d548, replaces bl 0x000fdd14) ---- */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) pre_advance_body(uint8_t *queue);
int hook_pre_advance(uint8_t *queue) {
    return pre_advance_body(queue);
}
static int pre_advance_body(uint8_t *queue) {
#else
int hook_pre_advance(uint8_t *queue) {
#endif
    ensure_bss_init();
    B12_EVENT(5, g_last_engine, 0, 0, 0);
    if (g_seamless_active) {
        uint8_t mode = queue[0x210];
        int ret = 0;
        if (mode == 2u || mode == 3u) ret = 1;
        else if (mode <= 1u) ret = ((int (*)(void *, int))0x0013ce04)(queue, (int)mode);
        if (ret == 0 && !g_has_next_track) {
            /* B06: True end of queue (last track or 1-track list with Repeat=Off).
             * When g_has_next_track == 1 (1-slot AudioQueue waiting on UI IPC for Track B),
             * preserve g_seamless_active and g_xfade_pending so Track B transitions seamlessly! */
            uint8_t *eng = g_last_engine;
            g_seamless_active = 0u;
#ifdef PATCH_CROSSFADE
            g_xfade_pending = 0u;
            g_xfade_len = 0u;
            g_xfade_rd = 0u;
            g_xfade_total = 0u;
#endif
            if (eng != (uint8_t *)0) {
                uint32_t fb = g_last_frame_bytes;
                void *pcmq = *(void **)(eng + 0x2e80u);
                if (fb > 0u && g_scratch_buf != (uint8_t *)0 && g_fifo_buf != (uint8_t *)0) {
                    while (g_ring_rd < g_ring_wr && (g_fifo_len + fb) <= FIFO_CAP) {
#ifdef PATCH_XFADE2
                        xf2_drain_cache_flush();
#else
                        pp5020_cache_flush_inv();
#endif
                        uint32_t slot = g_ring_rd & 7u;
                        const uint8_t *pcm = scratch_slot(slot);
                        uint32_t off = g_ring_off[slot];
                        uint32_t len = g_ring_len[slot];
                        g_ring_rd++;
                        if (len > 0u && g_fifo_len + len <= FIFO_CAP) {
#ifdef PATCH_XFADE2
                            if (xf2_fs_hooks_armed()) {
                                xf2_gain_copy(g_fifo_buf + g_fifo_len, pcm + off, len,
                                              g_xf2_ring_gain[slot], g_xf2_ring_bits[slot]);
                            } else {
                                fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off, len);
                            }
#else
                            fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off, len);
#endif
                            g_fifo_len += len;
                        }
                        if (g_fifo_len >= fb && flush_fifo_to_pcmq(eng, fb) > 0) {
                            while ((int32_t)(*(uint32_t *)(eng + 0x1958u)) > 0) {
                                *(uint32_t *)(eng + 0x1958u) -= 1u;
                                *(uint32_t *)(eng + 0x1954u) += 1u;
                                if (*(uint32_t *)((uint8_t *)pcmq + 0x18u) != 0u) {
                                    IRAM_PCMQ_WAKE(pcmq);
                                }
                            }
                        }
                    }
                }
                g_fifo_len = 0u;
                g_ring_wr = 0u;
                g_ring_rd = 0u;
                STOCK_EOF_DRAIN(eng);
                STOCK_EOF_STOP(eng);
#ifdef PATCH_XFADE2
                if (xf2_fs_hooks_armed()) {
                    xf2_session_end();
                }
#endif
                uint32_t *proc_bc = *(uint32_t **)(eng + 0x90bcu);
                uint32_t *proc_c0 = *(uint32_t **)(eng + 0x90c0u);
                if (proc_bc) codec_close(proc_bc);
                if (proc_c0) codec_close(proc_c0);
            }
        }
        B12_EVENT(17,g_last_engine,(uint32_t)ret,g_has_next_track,0);
        return ret;
    }
    return ((int (*)(void *))0x000fdd14)(queue);
}

/* ---- Hook 10: stop/fade/flush helper (all 5 callers of 0x0010dd08) ---- */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) hook_10dd08_body(void *engine);
void hook_10dd08(void *engine) {
    hook_10dd08_body(engine);
}
static void hook_10dd08_body(void *engine) {
#else
void hook_10dd08(void *engine) {
#endif
    ensure_bss_init();
    if (g_seamless_active) {
        ((void (*)(void *, uint32_t))0x0014575c)(engine, 0u);
        ((void (*)(void *))0x0013b5c4)(engine);
        return;
    }
    ((void (*)(void *))0x0010dd08)(engine);
}

/* ---- Hook 11: DMA callback IsState(engine, STOPPED) check (0x0011aef8, replaces bl 0x00123dc8) ---- */
#ifdef PATCH_XFADE2
static int __attribute__((target("thumb"),noinline)) dma_is_stopped_body(uint8_t *engine, uint32_t state);
int hook_dma_is_stopped(uint8_t *engine, uint32_t state) {
    return dma_is_stopped_body(engine, state);
}
static int dma_is_stopped_body(uint8_t *engine, uint32_t state) {
#else
int hook_dma_is_stopped(uint8_t *engine, uint32_t state) {
#endif
#ifdef PATCH_XFADE2
    if (xf2_fs_hooks_armed() && xf2_dma_starved(engine)) return 1;
#endif
#ifdef PATCH_B12_TIMING
    if (g_boot_inited == 0xCAFEBABEu) b12_poll(engine);
#endif
    if (g_boot_inited == 0xCAFEBABEu && g_seamless_active) {
        void *pcmq = *(void **)(engine + 0x2e80);
        if (pcmq != (void *)0 && STOCK_PCMQ_IS_EMPTY(pcmq) == 0) {
            return 0; /* Keep feeding DMA seamlessly while TPCMQUEUE still has buffered audio */
        }
    }
    return STOCK_CHECK_PENDING(engine, state);
}

/* ---- Hook 12: Volume update at track open (0x0010cd14, replaces bl 0x001467f4) ---- */
#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) set_vol_body(uint8_t *engine, uint32_t vol);
uint32_t hook_set_vol(uint8_t *engine, uint32_t vol) {
    return set_vol_body(engine, vol);
}
static uint32_t set_vol_body(uint8_t *engine, uint32_t vol) {
#else
uint32_t hook_set_vol(uint8_t *engine, uint32_t vol) {
#endif
    ensure_bss_init();
#ifdef PATCH_XFADE2
    xf2_open_mark(4u);
#endif
    B12_EVENT(16,engine,0,0,0);
    if (g_seamless_active) {
        return 0u;
    }
    return STOCK_SET_VOL(engine, vol);
}

/* ---- Hook 3: DMA reset at track open (0x0010cf00, replaces bl 0x00109f8c) ---- */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) dma_reset_body(void *pcmq, uint32_t a, uint32_t b);
void hook_dma_reset(void *pcmq, uint32_t a, uint32_t b) {
    dma_reset_body(pcmq, a, b);
}
static void dma_reset_body(void *pcmq, uint32_t a, uint32_t b) {
#else
void hook_dma_reset(void *pcmq, uint32_t a, uint32_t b) {
#endif
    ensure_bss_init();
#ifdef PATCH_XFADE2
    xf2_open_mark(5u);
#endif
    if (g_seamless_active) {
        return;
    }
    STOCK_DMA_RESET(pcmq, a, b);
}

/* ---- Hook 7: TPCMQUEUE buffer pool reinit (0x0010d304, replaces bl 0x00143c80) ---- */
#ifdef PATCH_XFADE2
static uint32_t __attribute__((target("thumb"),noinline)) pcmq_reinit_body(void *pcmq, uint32_t slot_bytes);
uint32_t hook_pcmq_reinit(void *pcmq, uint32_t slot_bytes) {
    return pcmq_reinit_body(pcmq, slot_bytes);
}
static uint32_t pcmq_reinit_body(void *pcmq, uint32_t slot_bytes) {
#else
uint32_t hook_pcmq_reinit(void *pcmq, uint32_t slot_bytes) {
#endif
    ensure_bss_init();
#ifdef PATCH_XFADE2
    xf2_open_mark(6u);
    /* Native PCM always uses the existing stereo output pool. Decoder
     * packet sizes only affect the producer scratch slots. */
    if (xf2_fs_hooks_armed() && g_xf2_active && g_seamless_active) return 1u;
#endif
#ifdef PATCH_RATE_SWITCH_TEST
    if(rt_phase==1u) {rt_event(23,g_last_engine,slot_bytes);rt_event(24,g_last_engine,g_last_slot_bytes);}
#endif
    if (g_seamless_active) {
        if (!pcmq_reinit_needs_drain(g_seamless_active, slot_bytes, g_last_slot_bytes)) {
            return 1u;
        }
        /* B05: Slot size changed (e.g. AAC 8192 B -> MP3 9216 B or ALAC 32768 B):
         * drain TPCMQUEUE before DMA reset and clear any pending crossfade state!
         */
        g_seamless_active = 0u;
        g_fifo_len = 0u;
        g_ring_wr = 0u;
        g_ring_rd = 0u;
#ifdef PATCH_CROSSFADE
        g_xfade_pending = 0u;
        g_xfade_len = 0u;
        g_xfade_rd = 0u;
        g_xfade_total = 0u;
#endif
        if (g_last_engine != (uint8_t *)0) {
            STOCK_EOF_DRAIN(g_last_engine);
        }
        STOCK_DMA_RESET(pcmq, 0u, 2u);
    }
    return STOCK_PCMQ_REINIT(pcmq, slot_bytes);
}

/* ---- Hook 4: EOF drain wait (0x0010d4b8, replaces bl 0x0010dd90) ---- */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) eof_drain_body(uint8_t *engine);
void hook_eof_drain(uint8_t *engine) {
    eof_drain_body(engine);
}
static void eof_drain_body(uint8_t *engine) {
#else
void hook_eof_drain(uint8_t *engine) {
#endif
    ensure_bss_init();
    if (g_seamless_active) {
        return;
    }
    STOCK_EOF_DRAIN(engine);
}

/* ---- Hook 5: EOF stop playback + close audio procs (0x0010d4c0; 0x10d4c4..0x10d4f0 NOPed) ---- */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) eof_stop_body(uint8_t *engine);
void hook_eof_stop(uint8_t *engine) {
    eof_stop_body(engine);
}
static void eof_stop_body(uint8_t *engine) {
#else
void hook_eof_stop(uint8_t *engine) {
#endif
    ensure_bss_init();
    if (g_seamless_active) {
        return;
    }
    STOCK_EOF_STOP(engine);
#ifdef PATCH_XFADE2
    if (xf2_fs_hooks_armed()) {
        xf2_session_end();
    }
#endif
    uint32_t *proc_bc = *(uint32_t **)(engine + 0x90bc);
    uint32_t *proc_c0 = *(uint32_t **)(engine + 0x90c0);
    if (proc_bc) codec_close(proc_bc);
    if (proc_c0) codec_close(proc_c0);
}

/* Fast path: submit a full pcm_bytes frame directly from scratch slot into TPCMQUEUE
 * without touching g_fifo_buf (cuts per-frame SDRAM traffic in half while keeping STOCK_CACHE_FLUSH). */
static int flush_direct_to_pcmq(uint8_t *engine, const uint8_t *src, uint32_t pcm_bytes) {
    void *pcmq = *(void **)(engine + 0x2e80);
    uint8_t **pcm_slot = (uint8_t **)(engine + 0x1948);
    if (*pcm_slot == (uint8_t *)0) {
        IRAM_PCMQ_ACQUIRE(pcmq, pcm_slot);
        if (*pcm_slot == (uint8_t *)0) {
            return 0;
        }
    }
#ifdef PATCH_XFADE2
    if (xf2_fs_hooks_armed()) {
        xf2_gain_copy(*pcm_slot, src, pcm_bytes,
                      g_xf2_ring_gain[(g_ring_rd - 1u) & 7u],
                      g_xf2_ring_bits[(g_ring_rd - 1u) & 7u]);
        xf2_mark_buffer(*pcm_slot);
    } else {
        fast_memcpy(*pcm_slot, src, pcm_bytes);
    }
#else
    fast_memcpy(*pcm_slot, src, pcm_bytes);
#endif
    STOCK_CACHE_FLUSH();
    *pcm_slot = (uint8_t *)0;
    IRAM_PCMQ_COMMIT(pcmq);
    *(uint32_t *)(engine + 0x1958) += 1u;
#ifdef PATCH_B12_TIMING
    b12_snapshot(&g_b12_last_play, 3, engine, 0, pcm_bytes, 0);
#endif
    return 1;
}

/* Flush full pcm_bytes chunks from g_fifo into TPCMQUEUE */
static int flush_fifo_to_pcmq(uint8_t *engine, uint32_t pcm_bytes) {
    void *pcmq = *(void **)(engine + 0x2e80);
    uint8_t **pcm_slot = (uint8_t **)(engine + 0x1948);
    int submitted = 0;

    while (g_fifo_len >= pcm_bytes) {
        if (*pcm_slot == (uint8_t *)0) {
            IRAM_PCMQ_ACQUIRE(pcmq, pcm_slot);
            if (*pcm_slot == (uint8_t *)0) {
                break; /* TPCMQUEUE full; caller will wake/yield and retry */
            }
        }
        fast_memcpy(*pcm_slot, g_fifo_buf, pcm_bytes);
#ifdef PATCH_XFADE2
        if (xf2_fs_hooks_armed()) {
            xf2_mark_buffer(*pcm_slot);
        }
#endif
        STOCK_CACHE_FLUSH();
        *pcm_slot = (uint8_t *)0;
        g_fifo_len -= pcm_bytes;
        if (g_fifo_len > 0u) {
            fast_memmove_down(g_fifo_buf, g_fifo_buf + pcm_bytes, g_fifo_len);
        }
        IRAM_PCMQ_COMMIT(pcmq);
        *(uint32_t *)(engine + 0x1958) += 1u;
#ifdef PATCH_B12_TIMING
        b12_snapshot(&g_b12_last_play, 3, engine, 0, pcm_bytes, 0);
#endif
        submitted++;
    }
    return submitted;
}

/* ---- Hook 6: IRAM decode loop (0x0010d39c, replaces bl 0x00020c28) ---- */
#if defined(PATCH_B11_DIAG) && !defined(PATCH_LIVE_FB)
#error B11_DIAG_requires_LIVE_FB
#endif
#ifdef PATCH_B11_DIAG
/* Host-readable 32-entry ring. seq commits each slot; total commits the ring.
 * Only AAC owns +0x2cd4; other codecs record UINT32_MAX there. */
typedef struct {
    uint32_t seq, kind, usec, track, target_ms, vtable, codec_before, codec_after;
    uint32_t start_ms, samplerate, bytes_per_sample, last_valid_bytes;
    uint64_t pregap_bytes, end_bytes, decoded_before, decoded_after;
} b11_event_t;
volatile struct { uint32_t total, capacity; b11_event_t events[32]; uint32_t fallbacks; } g_b11_ring;
static uint32_t b11_index(uint32_t *codec) {
    return *codec == 0x2398cu ? *(volatile uint32_t *)((uint8_t *)codec + 0x2cd4u) : 0xffffffffu;
}
#ifdef PATCH_XFADE2
__attribute__((target("thumb"),noinline))
#endif
static void b11_record(uint32_t kind, uint32_t track, uint8_t *engine, uint32_t *codec,
                       uint32_t before, uint32_t start, uint32_t sr, uint32_t bps,
                       uint64_t pregap, uint64_t end, uint64_t old, uint64_t now,
                       uint32_t last) {
    uint32_t seq = g_b11_ring.total + 1u;
    volatile b11_event_t *e = &g_b11_ring.events[(seq - 1u) & 31u];
    e->seq = 0u;
    e->kind = kind; e->usec = PP5020_USEC_TIMER; e->track = track;
    e->target_ms = *(volatile uint32_t *)(engine + 0x131cu);
    e->vtable = *codec; e->codec_before = before; e->codec_after = b11_index(codec);
    e->start_ms = start; e->samplerate = sr; e->bytes_per_sample = bps;
    e->last_valid_bytes = last; e->pregap_bytes = pregap; e->end_bytes = end;
    e->decoded_before = old; e->decoded_after = now;
    e->seq = seq; g_b11_ring.capacity = 32u; g_b11_ring.total = seq;
}
#endif

#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) decode_body(uint8_t *,uint32_t *);
static void __attribute__((target("thumb"),noinline)) decode_loop_body(uint8_t *engine, uint32_t *codec) {
    ensure_bss_init();
    xf2_open_mark(7u);
    xf2_decode_tag(1u);
    g_xf2_decode_at = PP5020_USEC_TIMER;
    g_xf2_producing = xf2_fs_hooks_armed();
    g_xf2_opening = 0;
#ifdef PATCH_XFADE2_FAILSAFE
    if (!engine && XF_XHNG==XF_DECODER) {
        g_xf2_decode_at=g_xf2_ui_at;
        for (;;) {}
    }
#endif
    g_audio_since = 0;
    g_audio_engine = g_xf2_producing ? engine : 0;
    decode_body(engine, codec);
    g_xf2_producing = 0;
    xf2_cache_flush();
    if (g_xf2_disarming) xf2_host_scsi_disarm();
}
void hook_decode_loop(uint8_t *engine, uint32_t *codec) {
    decode_loop_body(engine, codec);
}
static void decode_body(uint8_t *engine, uint32_t *codec) {
#else
void hook_decode_loop(uint8_t *engine, uint32_t *codec) {
#endif
    ensure_bss_init();
    g_last_engine = engine;
#ifdef PATCH_XFADE2
    if (g_xf2_need_handback && !xf2_fs_hooks_armed()) {
        xf2_handback(engine, *(uint8_t **)(engine + 0x2e80u));
    }
    if (xf2_fs_hooks_armed()) {
        /* Invalidate any stale clean line on the audio core before reading UI-written policy/gains. */
        STOCK_CACHE_FLUSH();
        if (!xf2_capture_decode_gain(engine, codec)) {
            xf2_decode_tag(2u);
            return;
        }
    }
#endif
    B12_EVENT(15,engine,0,0,0);
#ifdef PATCH_LIVE_FB
    g_dev_ctl.cur_engine = engine;
#endif

    /* Look up gapless metadata for current track:
     * 1) Direct path hash at engine+0x1740 (for 'FILE' paths)
     * 2) Virtual MFIL object decimal ID "<mfil_obj>.m4a" (for iTunesDB 'MFIL' tracks)
     */
    const uint8_t *eng_path = engine + 0x1740;
    gapless_entry_t tmp_entry;
    const gapless_entry_t *entry = (const gapless_entry_t *)0;
    if (table_lookup(hash_path_auto(eng_path, 256u), &tmp_entry.pregap, &tmp_entry.samplecount)) {
        tmp_entry.key = 1u;
#ifdef PATCH_XFADE2
        if (xf2_fs_hooks_armed()) {
            tmp_entry.source_key = hash_path_auto(eng_path, 256u);
        }
#endif
        entry = &tmp_entry;
    } else {
        uint32_t mfil_obj = parse_leading_decimal_auto(eng_path, 16u);
        entry = mfil_cache_lookup(mfil_obj);
    }

    uint32_t samplerate = *(uint32_t *)(engine + 0x2e40);
    uint32_t slot_bytes = *(uint32_t *)(engine + 0x90c8);
    uint32_t pcm_bytes = codec_get_frame_bytes(codec);
    if (pcm_bytes == 0u) pcm_bytes = slot_bytes;
#ifdef PATCH_XFADE2
    if (xf2_fs_hooks_armed()) {
        if (!xf2_fallback_drain(engine, codec, entry, pcm_bytes)) {
            xf2_decode_tag(3u);
            return;
        }
    }
#endif

    /* Fall back to stock decode loop if no gapless metadata, unsupported frame size, or OOM */
    if (!entry || entry->samplecount == 0u || pcm_bytes == 0u || pcm_bytes > MAX_FRAME_BYTES ||
        g_scratch_buf == (uint8_t *)0) {
#ifdef DEV_AUTOPLAY
        g_dbg_misses++;
        update_about_telemetry();
#endif
        if (g_seamless_active) {
            void *pcmq_fb = *(void **)(engine + 0x2e80);
            g_seamless_active = 0u;
            g_fifo_len = 0u;
            g_ring_wr = 0u;
            g_ring_rd = 0u;
            STOCK_EOF_DRAIN(engine);
            STOCK_DMA_RESET(pcmq_fb, 0u, 2u);
            STOCK_PCMQ_REINIT(pcmq_fb, slot_bytes);
            *(uint32_t *)(engine + 0x1940) = 0u;
        }
#ifdef PATCH_XFADE2
        /* Stock owns this loop and never polls the XF2 cancel request. */
        g_xf2_track_owner = XF2_OWNER_STOCK;
        g_xf2_decline_reason = (uint8_t)xf2_native_decline_reason(engine, codec, entry, pcm_bytes);
        g_xf2_worker_at = PP5020_USEC_TIMER;
        g_xf2_stock_loop = engine;
        g_xf2_producing = 0;
#endif
        STOCK_DECODE_LOOP(engine, codec);
#ifdef PATCH_XFADE2
        g_xf2_stock_loop = 0;
#endif
        return;
    }
#ifdef DEV_AUTOPLAY
    g_dbg_hits++;
    update_about_telemetry();
#endif

    void *pcmq = *(void **)(engine + 0x2e80);

    /* If we transitioned seamlessly and format still matches, keep DMA marked running AND
     * preserve g_ring_wr/g_ring_rd/g_fifo_len so Track A's final 6 frames are evicted from
     * COP's 8 KB write-back cache by Track B's first decoded frames before CPU reads them.
     */
#ifdef PATCH_RATE_SWITCH_TEST
    if(rt_phase==1u) {rt_event(19,engine,pcm_bytes);rt_event(20,engine,slot_bytes);rt_event(21,engine,g_seamless_active);}
    if (rt_phase==1u && (!g_seamless_active || pcm_bytes!=g_last_frame_bytes || pcm_bytes!=4096u || samplerate!=rt_hz)) {
        rt_event(10,engine,1);
        rt_apply(engine);
        rt_phase=0u;
    }
    if(rt_phase==1u) rt_cut=g_ring_wr;
#endif
    if (g_seamless_active &&
#ifdef PATCH_RATE_SWITCH_TEST
        (rt_phase==1u || samplerate == g_last_samplerate) &&
#else
        samplerate == g_last_samplerate &&
#endif
#ifdef PATCH_XFADE2
        ((xf2_fs_hooks_armed() && g_xf2_active) || pcm_bytes == g_last_frame_bytes)) {
#else
        pcm_bytes == g_last_frame_bytes) {
#endif
        if (STOCK_PCMQ_IS_EMPTY(pcmq) == 0) {
            *(uint32_t *)(engine + 0x1940) = 1u;
        }
    } else {
        if (g_seamless_active) {
            g_seamless_active = 0u;
            STOCK_EOF_DRAIN(engine);
            STOCK_DMA_RESET(pcmq, 0u, 2u);
            STOCK_PCMQ_REINIT(pcmq, slot_bytes);
            *(uint32_t *)(engine + 0x1940) = 0u;
        }
        g_fifo_len = 0u;
        g_ring_wr = 0u;
        g_ring_rd = 0u;
#if defined(PATCH_CROSSFADE)
#if defined(PATCH_XFADE2)
        if (xf2_legacy_crossfade_path())
#endif
        {
            g_xfade_pending = 0u;
            g_xfade_len = 0u;
            g_xfade_rd = 0u;
            g_xfade_total = 0u;
        }
#endif
    }
    g_last_samplerate = samplerate;
    g_last_frame_bytes = pcm_bytes;
    g_last_slot_bytes = slot_bytes;

    uint8_t channels = engine[0x2e48];
    uint8_t bits = engine[0x2e49];
    uint32_t bytes_per_sample = (uint32_t)channels * (uint32_t)(bits >> 3);
    if (bytes_per_sample == 0u) bytes_per_sample = 4u;

    uint32_t has_xing = (entry->pregap & 0x8000u) ? 1u : 0u;
    uint32_t raw_pregap = entry->pregap & 0x7fffu;
#ifdef PATCH_XFADE2
    uint32_t frame_samples = xf2_on()?pcm_bytes / bytes_per_sample:
        ((bytes_per_sample == 2u) ? (pcm_bytes >> 1) : (pcm_bytes >> 2));
#else
    uint32_t frame_samples = (bytes_per_sample == 2u) ? (pcm_bytes >> 1) : (pcm_bytes >> 2);
#endif
    uint32_t eff_pregap;
    if (frame_samples == 1152u || frame_samples == 576u) {
        /* MP3 (MPEG-1: 1152, MPEG-2/2.5: 576): Apple's PP5020 MP3 decoder outputs the
         * standard 528-sample Layer III synthesis delay plus one full header frame when
         * MHIT type1 == 1 (Xing/Info header frame present).
         */
        eff_pregap = raw_pregap + 528u + (has_xing ? frame_samples : 0u);
    } else if (frame_samples == 4096u && *codec == ALAC_CODEC_VTABLE) {
        /* ALAC (4096-sample packets, no encoder priming):
         * Apple's stock ALAC Open (0x0d4a34) initializes codec+0x8050 (cur_packet) = 0,
         * and ALAC Decode (0x04d8cc) pre-increments cur_packet += (speed / 1000) BEFORE
         * fetching the packet, skipping Packet 0 (4096 samples) on every track!
         * Setting cur_packet = -1 when starting at 0 ms restores Packet 0 so all N packets
         * are decoded and end_bytes (samplecount) trims the exact trailing zero-pad samples.
         */
        if (*(uint32_t *)(engine + 0x29c0u) == 0u &&
            *(int32_t *)((uint8_t *)codec + 0x8050u) == 0) {
            *(int32_t *)((uint8_t *)codec + 0x8050u) = -1;
        }
        eff_pregap = raw_pregap;
    } else {
        /* Apple's PP5020 AAC decoder already omits the 1024-sample IMDCT priming frame */
        eff_pregap = (raw_pregap >= 1024u) ? (raw_pregap - 1024u) : 0u;
    }
    uint64_t pregap_bytes = (uint64_t)eff_pregap * (uint64_t)bytes_per_sample;
    uint64_t end_bytes = gapless_calc_end_bytes(eff_pregap, entry->samplecount, bytes_per_sample);
    uint32_t start_ms = *(const volatile uint32_t *)(engine + 0x29c0u);
    uint64_t decoded_bytes = 0ull;
    if (start_ms != 0u) {
        uint32_t start_samples = gapless_udiv64_32((uint64_t)start_ms * (uint64_t)samplerate, 1000u);
        uint64_t ref_bytes = (uint64_t)start_samples * bytes_per_sample;
        uint64_t old_bytes = pregap_bytes + ref_bytes;
        uint32_t seek_frame = (*codec == 0x2398cu) ?
            *(const volatile uint32_t *)((const uint8_t *)codec + 0x2cd4u) : 0u;
        uint64_t new_bytes = gapless_aac_seek_bytes(start_ms, seek_frame, bytes_per_sample);
        int use_frame = gapless_b11_use_frame(*codec, frame_samples, start_ms,
                                             ref_bytes, new_bytes, bytes_per_sample);
        decoded_bytes = use_frame ? new_bytes : old_bytes;
#ifdef PATCH_B11_DIAG
        if (!use_frame) g_b11_ring.fallbacks++;
#endif
    }

#ifdef PATCH_XFADE2
    if (xf2_fs_hooks_armed()) {
        if (xf2_decode(engine, codec, entry, pcm_bytes, &decoded_bytes, pregap_bytes, end_bytes)) {
            /* No frame is in flight and all PCM is in the arena. Release the
             * source like the stock loop, or the next track cannot open. */
            codec_close(codec);
            return;
        }
    } else {
        g_xf2_track_owner = XF2_OWNER_STOCK;
        g_xf2_decline_reason = XF2_DECLINE_DISARMED;
    }
#endif

#ifdef PATCH_CROSSFADE
#if defined(PATCH_XFADE2_FAILSAFE)
    int legacy_xfade = xf2_legacy_crossfade_path();
#else
#define legacy_xfade 1
#endif
    int xfade_can_capture = 0;
    int xfade_mixing = (legacy_xfade && g_xfade_pending != 0u && g_xfade_buf != (uint8_t *)0) ? 1 : 0;
    int xfade_capturing = 0;
    uint32_t xfade_trigger_samples = 0u;
    uint64_t xfade_capture_start = 0xffffffffffffffffull;
    if (legacy_xfade && channels == 2u && bits == 16u && (samplerate == 44100u || samplerate == 48000u)) {
        uint32_t xframes = samplerate * XFADE_SEC;
        /* 2.0 s crossfade + ~0.875 s TPCMQUEUE/ring decode lead = 2.875 s */
        xfade_trigger_samples = (samplerate * 3u) - (samplerate >> 3);
        if (entry->samplecount > (xframes * 3u) && g_xfade_next_ok != 0u &&
            (g_last_menu_mask & MENU_BIT_CROSSFADE) != 0u && g_xfade_buf != (uint8_t *)0) {
            uint32_t xbytes = xframes * 4u;
            if (xbytes > XFADE_MAX_BYTES) xbytes = XFADE_MAX_BYTES;
            xfade_capture_start = end_bytes - xbytes;
            xfade_can_capture = 1;
        }
    }
#endif

#ifdef PATCH_B11_DIAG
    uint32_t b11_last_valid = 0u;
#endif
#ifdef PATCH_B12_TIMING
    uint32_t b12_first_frame=1u, b12_first_capture=1u, b12_first_mix=1u;
#endif
    int in_flight = 0;
    int user_interrupted = 0;
    int was_ffrew = 0;
#if defined(PATCH_XFADE2) && defined(PATCH_XFADE2_FAILSAFE)
    uint32_t decode_idle_spins = 0u;
#endif

    /* Keep looping while an in-flight COP frame is still pending so EOF never drops the final frame */
    while (!codec_is_eof(codec) || in_flight) {
        int did_work = 0;
#ifdef PATCH_XFADE2
        if (g_xf2_need_handback && !xf2_fs_hooks_armed() && !in_flight) {
            xf2_handback(engine, (uint8_t *)pcmq);
            g_xf2_track_owner = XF2_OWNER_STOCK;
            g_xf2_decline_reason = XF2_DECLINE_HANDBACK;
            did_work++;
        }
#endif
#ifdef PATCH_HEAP_DIAG10
        heap10_poll(); /* CPU worker: service requests within one decode iteration. */
#endif
#ifdef PATCH_B12_TIMING
        b12_poll(engine);
#endif

        /* 1. Feed COP decoder one frame at a time into persistent 8-slot ring */
        if (!in_flight && !codec_is_eof(codec) &&
            (g_ring_wr - g_ring_rd) < (SCRATCH_SLOTS - 1u) && (g_fifo_len + pcm_bytes) <= FIFO_CAP) {
            uint32_t speed = IRAM_GET_SPEED(engine);
            if (speed != 1000u) {
                was_ffrew = 1;
            } else if (was_ffrew) {
                was_ffrew = 0;
                uint32_t cur_lo = *(const volatile uint32_t *)(engine + 0x2e08u);
                uint32_t cur_hi = *(const volatile uint32_t *)(engine + 0x2e0cu);
                if (cur_hi == 0u) {
                    decoded_bytes = pregap_bytes + cur_lo * bytes_per_sample;
                }
#ifdef PATCH_CROSSFADE
                if (legacy_xfade) {
                    xfade_capturing = 0;
                    g_xfade_len = 0u;
                }
#endif
            }
            if (codec_decode_frame(codec, scratch_slot(g_ring_wr & 7u), speed)) {
                in_flight = 1;
                did_work++;
            }
        }

        /* 2. Check if COP finished decoding the frame; tag its exact valid byte slice */
        if (codec_is_frame_ready(codec)) {
            if (in_flight) {
                uint64_t frame_start = decoded_bytes;
                uint64_t frame_end = decoded_bytes + (uint64_t)pcm_bytes;
                decoded_bytes = frame_end;

                uint64_t valid_start = (frame_start < pregap_bytes) ? pregap_bytes : frame_start;
                uint64_t valid_end = (frame_end > end_bytes) ? end_bytes : frame_end;

#ifdef PATCH_B12_TIMING
                if (b12_first_frame) { b12_first_frame=0; B12_EVENT(8,engine,xfade_mixing,valid_start,end_bytes); }
#endif
                uint32_t slot = g_ring_wr & 7u;
                if (valid_end > valid_start) {
                    g_ring_off[slot] = (uint16_t)(valid_start - frame_start);
                    g_ring_len[slot] = (uint16_t)(valid_end - valid_start);
                } else {
                    g_ring_off[slot] = 0u;
                    g_ring_len[slot] = 0u;
                }
#ifdef PATCH_CROSSFADE
                if (legacy_xfade) {
                    uint8_t rmode = 0u;
                    if (xfade_mixing && g_xfade_pending != 0u) {
                        rmode = 2u;
                    } else if (xfade_can_capture && valid_end > valid_start) {
                        if (!xfade_capturing && (g_last_menu_mask & MENU_BIT_CROSSFADE) != 0u) {
                            /* Lock-free read of 64-bit played sample counter at engine+0x2e08..0x2e0c
                             * (exact counter 0x4001dac0 reads, without acquiring engine+0x2e10 mutex).
                             * hi32 == 0 rejects the 0xffffffffffffffff sentinel; lo32 wraps at ~27 h.
                             */
                            uint32_t cur_lo = *(volatile uint32_t *)(engine + 0x2e08u);
                            uint32_t cur_hi = *(volatile uint32_t *)(engine + 0x2e0cu);
                            if (valid_start >= xfade_capture_start ||
                                (cur_hi == 0u && cur_lo > samplerate &&
                                 cur_lo < entry->samplecount &&
                                 (entry->samplecount - cur_lo) <= xfade_trigger_samples)) {
#ifdef PATCH_B12_TIMING
                                b12_first_capture=1u;
                                g_b12_watch=1u;
                                B12_EVENT(1,engine,(valid_start>=xfade_capture_start ? 1u:0u) |
                                    ((cur_hi==0u && cur_lo>samplerate && cur_lo<entry->samplecount &&
                                      entry->samplecount-cur_lo<=xfade_trigger_samples) ? 2u:0u),valid_start,xfade_capture_start);
#endif
                                xfade_capturing = 1;
                                g_xfade_len = 0u;
                                g_xfade_rd = 0u;
                                g_xfade_total = 0u;
                            }
                        }
                        if (xfade_capturing) {
                            rmode = 1u;
                        }
                    }
                    g_ring_mode[slot] = rmode;
                }
#endif

#ifdef PATCH_B11_DIAG
                if (g_ring_len[slot]) b11_last_valid = g_ring_len[slot];
#endif
#ifdef PATCH_XFADE2
                if (xf2_fs_hooks_armed()) {
                    g_xf2_ring_gain[slot] = (uint16_t)g_xf2_decode_gain;
                    g_xf2_ring_bits[slot] = (uint8_t)g_xf2_decode_bits;
                }
#endif
                g_ring_wr++;
                in_flight = 0;
                did_work++;
            }
        }

        /* 2b. Read completed frames 6 frames behind COP (24 KB = 3x COP write-back cache).
         * Across seamless track boundaries, Track B's first frames evict Track A's tail frames
         * from COP's cache before CPU reads them — eliminating stale-cache boundary clicks!
         */
        if ((g_ring_wr - g_ring_rd) > 6u && (g_fifo_len + pcm_bytes) <= FIFO_CAP) {
#ifdef PATCH_RATE_SWITCH_TEST
            rt_gate(engine,pcmq,pcm_bytes);
#endif
            uint32_t slot = g_ring_rd & 7u;
            /* Read via uncached SDRAM alias (0x10000000): the 6-frame (24 KB = 3x COP cache)
             * ring lag guarantees COP has already evicted this slot to SDRAM, so CPU avoids
             * nuking the shared 8 KB cache 43x/sec (cuts COP active delta from +12.5% to ~0%). */
            const uint8_t *pcm = (const uint8_t *)((uint32_t)scratch_slot(slot) | 0x10000000u);
            uint32_t off = g_ring_off[slot];
            uint32_t len = g_ring_len[slot];
#ifdef PATCH_CROSSFADE
            uint8_t rmode = legacy_xfade ? g_ring_mode[slot] : 0u;
#endif
            g_ring_rd++;

            if (len > 0u) {
#ifdef PATCH_CROSSFADE
                if (legacy_xfade && rmode == 1u && g_xfade_buf != (uint8_t *)0) {
#ifdef PATCH_B12_TIMING
                    if (b12_first_capture) {
                        b12_first_capture=0;
                        /* Last submitted A frame is retained before any B mix commit. */
                        uint32_t irq, masked;
                        __asm__ volatile("mrs %0, cpsr\norr %1, %0, #0x80\nmsr cpsr_c, %1" : "=r"(irq), "=r"(masked) :: "memory");
                        b12_publish(&g_b12_last_play);
                        __asm__ volatile("msr cpsr_c, %0" :: "r"(irq) : "memory");
                        B12_EVENT(2,engine,0,g_xfade_len,0);
                    }
#endif
                    /* Capture Track A tail into SDRAM crossfade buffer */
                    uint32_t space = XFADE_MAX_BYTES - g_xfade_len;
                    uint32_t take = (len < space) ? len : space;
                    if (take > 0u) {
                        fast_memcpy(g_xfade_buf + g_xfade_len, pcm + off, take);
                        g_xfade_len += take;
                        g_xfade_total = g_xfade_len;
                    }
                } else if (rmode == 2u && g_xfade_pending != 0u &&
                           g_xfade_buf != (uint8_t *)0 && g_xfade_rd < g_xfade_total) {
                    /* Equal-power crossfade mix: Track A tail (fading out) + Track B intro (fading in) */
#ifdef PATCH_B12_TIMING
                    if (b12_first_mix) { b12_first_mix=0; B12_EVENT(9,engine,0,g_xfade_total,0); }
#endif
                    uint32_t t0 = PP5020_USEC_TIMER;
                    uint32_t rem = g_xfade_total - g_xfade_rd;
                    uint32_t mix_bytes = (len < rem) ? len : rem;
                    uint32_t mix_frames = mix_bytes >> 2;
                    uint32_t tot_frames = g_xfade_total >> 2;
                    uint32_t rd_frame = g_xfade_rd >> 2;
                    if (tot_frames > 0u && mix_frames > 0u && g_fifo_len + len <= FIFO_CAP) {
                        uint32_t t_q24 = xfade_udiv64_32((uint64_t)rd_frame << 24, tot_frames);
                        uint32_t step_q24 = xfade_udiv64_32(1ull << 24, tot_frames);
                        const int16_t *pa = (const int16_t *)(g_xfade_buf + g_xfade_rd);
                        const int16_t *pb = (const int16_t *)(pcm + off);
                        int16_t *pd = (int16_t *)(g_fifo_buf + g_fifo_len);
                        for (uint32_t fi = 0u; fi < mix_frames; fi++) {
                            uint32_t t_q15 = t_q24 >> 9;
                            int32_t g_in = (int32_t)xfade_sin_q15(t_q15);
                            int32_t g_out = (int32_t)xfade_sin_q15((t_q15 < 32768u) ? (32768u - t_q15) : 0u);
                            int32_t l = ((int32_t)pa[0] * g_out + (int32_t)pb[0] * g_in) >> 15;
                            int32_t r = ((int32_t)pa[1] * g_out + (int32_t)pb[1] * g_in) >> 15;
                            if (l > 32767) l = 32767;
                            else if (l < -32768) l = -32768;
                            if (r > 32767) r = 32767;
                            else if (r < -32768) r = -32768;
                            pd[0] = (int16_t)l;
                            pd[1] = (int16_t)r;
                            pa += 2;
                            pb += 2;
                            pd += 2;
                            t_q24 += step_q24;
                        }
                        g_xfade_rd += mix_bytes;
                        g_fifo_len += mix_bytes;
                        if (len > mix_bytes) {
                            fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off + mix_bytes, len - mix_bytes);
                            g_fifo_len += (len - mix_bytes);
                        }
                    }
                    uint32_t dt = PP5020_USEC_TIMER - t0;
                    if (dt > g_xfade_telem.last_mix_us) g_xfade_telem.last_mix_us = dt;
                    if (g_xfade_rd >= g_xfade_total) {
                        g_xfade_pending = 0u;
                        g_xfade_len = 0u;
                        g_xfade_rd = 0u;
                        g_xfade_total = 0u;
                        xfade_mixing = 0;
                        g_xfade_telem.mixes += 1u;
                    }
                } else
#endif
                if (g_fifo_len == 0u && len == pcm_bytes && flush_direct_to_pcmq(engine, pcm + off, pcm_bytes) > 0) {
                    /* Submitted directly to TPCMQUEUE without intermediate g_fifo_buf copy */
                } else if (g_fifo_len + len <= FIFO_CAP) {
#ifdef PATCH_XFADE2
                    if (xf2_fs_hooks_armed()) {
                        xf2_gain_copy(g_fifo_buf + g_fifo_len, pcm + off, len,
                                      g_xf2_ring_gain[slot], g_xf2_ring_bits[slot]);
                    } else {
                        fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off, len);
                    }
#else
                    fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off, len);
#endif
                    g_fifo_len += len;
                }
            }
            did_work++;
        }

        /* 3. Flush complete DMA-sized chunks from FIFO into TPCMQUEUE */
        if (g_fifo_len >= pcm_bytes) {
            did_work += flush_fifo_to_pcmq(engine, pcm_bytes);
        }

        /* 4. Wake TPCMQUEUE if buffers are pending (mirrors 0x4001ba90) */
        if ((int32_t)(*(uint32_t *)(engine + 0x1958)) > 0) {
            *(uint32_t *)(engine + 0x1958) -= 1u;
            *(uint32_t *)(engine + 0x1954) += 1u;
            if (*(uint32_t *)((uint8_t *)pcmq + 0x18) != 0u) {
                IRAM_PCMQ_WAKE(pcmq);
            }
            did_work++;
        }

        /* 5. Poll AudioEngine message queue (pause, stop, skip, seek) */
        {
            uint8_t msg_prev = engine[0x1314u];
            engine[0x1314u] = 0xffu;
#ifdef PATCH_B11_DIAG
            uint32_t b11_before = b11_index(codec);
            uint64_t b11_decoded_before = decoded_bytes;
#endif
            if (
#ifdef PATCH_XFADE2
                g_xf2_disarming ||
#endif
                IRAM_POLL_MSG(engine, codec) != 0) {
                user_interrupted = 1;
                break;
            }
            uint8_t msg_got = engine[0x1314u];
            if (msg_got == 0xffu) {
                engine[0x1314u] = msg_prev;
            } else if (msg_got == 5u || msg_got == 12u) {
                /* In-place seek (scrub backward/forward, scrub in crossfade/pre-roll, or Prev-restart):
                 * IRAM_POLL_MSG ran codec->seek(target_ms). In playing state the
                 * stock helper at 10dc3c does not stop the output channel.
                 * Resync decoded_bytes to the real AAC frame position, flush stale
                 * pre-seek scratch/FIFO frames, and cancel any in-progress crossfade state.
                 */
#ifdef PATCH_XFADE2
                if (xf2_fs_hooks_armed()) {
                    /* XF2 does not own this track: never flush/stop stock PCMQ or DMA;
                     * only discard any normalization marks for stale pre-seek slots. */
                    xf2_clear_gained_marks();
                }
#endif
                uint32_t target_ms = *(const volatile uint32_t *)(engine + 0x131cu);
                uint32_t target_samples = gapless_udiv64_32((uint64_t)target_ms * (uint64_t)samplerate, 1000u);
                uint64_t ref_bytes = (uint64_t)target_samples * bytes_per_sample;
                uint64_t old_bytes = pregap_bytes + ref_bytes;
                uint32_t seek_frame = (*codec == 0x2398cu) ?
                    *(const volatile uint32_t *)((const uint8_t *)codec + 0x2cd4u) : 0u;
                uint64_t new_bytes = gapless_aac_seek_bytes(target_ms, seek_frame, bytes_per_sample);
                int use_frame = gapless_b11_use_frame(*codec, frame_samples, target_ms,
                                                     ref_bytes, new_bytes, bytes_per_sample);
                decoded_bytes = target_ms == 0u ? 0ull : (use_frame ? new_bytes : old_bytes);
#ifdef PATCH_B11_DIAG
                if (target_ms != 0u && !use_frame) g_b11_ring.fallbacks++;
#endif
#ifdef PATCH_B11_DIAG
                b11_record(msg_got, g_dev_ctl.cur_tid, engine, codec, b11_before, start_ms, samplerate,
                           bytes_per_sample, pregap_bytes, end_bytes, b11_decoded_before,
                           decoded_bytes, b11_last_valid);
                b11_last_valid = 0u;
#endif
                g_fifo_len = 0u;
                g_ring_wr = 0u;
                g_ring_rd = 0u;
                in_flight = 0;
#ifdef PATCH_CROSSFADE
                if (legacy_xfade) {
                    xfade_capturing = 0;
                    xfade_mixing = 0;
                    g_xfade_pending = 0u;
                    g_xfade_len = 0u;
                    g_xfade_rd = 0u;
                    g_xfade_total = 0u;
                }
#endif
            }
        }

        /* 6. Start DMA once >= 2 buffers are queued (mirrors 0x4001bad8) */
        uint8_t state = engine[0x2994];
        if (*(uint32_t *)(engine + 0x1940) == 0u) {
            if ((int32_t)(*(uint32_t *)(engine + 0x1954)) >= 2 && state != 1u && state != 2u) {
                B12_EVENT(12,engine,0,0,0);
#ifdef PATCH_RATE_SWITCH_TEST
                if(rt_phase==4u) rt_event(8,engine,0);
#endif
                IRAM_PCMQ_START(pcmq);
#ifdef PATCH_RATE_SWITCH_TEST
                if(rt_phase==4u) {rt_event(9,engine,0);rt_phase=0u;}
#endif
                *(uint32_t *)(engine + 0x1940) = 1u;
            }
        } else if (*(uint32_t *)(engine + 0x28) != 0u) {
            if ((int32_t)(*(uint32_t *)(engine + 0x1954)) >= 2 && state != 1u && state != 2u) {
                B12_EVENT(13,engine,0,0,0);
                IRAM_PCMQ_RESUME(pcmq);
                *(uint32_t *)(engine + 0x28) = 0u;
            }
        }

#if defined(PATCH_XFADE2) && defined(PATCH_XFADE2_FAILSAFE)
        if (did_work || state == 1u || state == 2u) {
            g_xf2_decode_at = PP5020_USEC_TIMER;
            decode_idle_spins = 0u;
        } else if (xf2_fs_hooks_armed() && ++decode_idle_spins >= XF2_DECODE_WAIT_CAP) {
            xf2_trip(XF_FALLBACK);
        }
#endif
        if (did_work == 0) {
            IRAM_YIELD();
        }
    }

#ifdef PATCH_B11_DIAG
    if (!user_interrupted)
        b11_record(0u, g_dev_ctl.cur_tid, engine, codec, b11_index(codec), start_ms, samplerate,
                   bytes_per_sample, pregap_bytes, end_bytes, decoded_bytes, decoded_bytes, b11_last_valid);
#endif
    if (!user_interrupted) B12_EVENT(4,engine,0,decoded_bytes,end_bytes);
    /* Seamless transition on natural track end when another track follows:
     * Keep the last <=6 frames in g_scratch so Track B's decoder evicts them cleanly
     * from COP's 8 KB write-back cache, and flush any already-packed full DMA frames.
     */
    if (!user_interrupted && STOCK_CHECK_PENDING(engine, 2) == 0) {
        while (g_fifo_len >= pcm_bytes) {
            if (flush_fifo_to_pcmq(engine, pcm_bytes) > 0) {
                while ((int32_t)(*(uint32_t *)(engine + 0x1958)) > 0) {
                    *(uint32_t *)(engine + 0x1958) -= 1u;
                    *(uint32_t *)(engine + 0x1954) += 1u;
                    if (*(uint32_t *)((uint8_t *)pcmq + 0x18) != 0u) {
                        IRAM_PCMQ_WAKE(pcmq);
                    }
                }
            } else {
                break;
            }
        }
        g_seamless_active = 1u;
#ifdef PATCH_CROSSFADE
        if (legacy_xfade) {
            if (!xfade_should_clear_on_eof(user_interrupted, xfade_capturing)) {
                g_xfade_pending = 1u;
                g_xfade_rd = 0u;
                g_xfade_telem.captures += 1u;
                g_xfade_telem.last_len_bytes = g_xfade_len;
            } else {
                /* B03: Short Track B (< 2s) did not capture a new tail; clear any unconsumed Track A tail */
                g_xfade_pending = 0u;
                g_xfade_len = 0u;
                g_xfade_rd = 0u;
                g_xfade_total = 0u;
            }
        }
#endif
    } else {
#ifdef PATCH_CROSSFADE
        if (legacy_xfade) {
            g_xfade_pending = 0u;
            g_xfade_len = 0u;
            g_xfade_rd = 0u;
            g_xfade_total = 0u;
        }
#endif
        /* End of playlist or user interrupt: drain remaining frames on natural end, then reset */
#if defined(PATCH_XFADE2) && defined(PATCH_XFADE2_FAILSAFE)
        uint32_t fallback_spins = 0u;
#endif
        while (!user_interrupted && (g_ring_rd < g_ring_wr || g_fifo_len >= pcm_bytes)) {
#ifdef PATCH_XFADE2
            if (g_xf2_stock_track) break;
#endif
            if (g_ring_rd < g_ring_wr && (g_fifo_len + pcm_bytes) <= FIFO_CAP) {
#ifdef PATCH_XFADE2
                xf2_drain_cache_flush();
                uint32_t slot = g_ring_rd & 7u;
                const uint8_t *pcm = scratch_slot(slot);
                uint32_t off = g_ring_off[slot];
                uint32_t len = g_ring_len[slot];
                g_ring_rd++;
                if (len > 0u && g_fifo_len + len <= FIFO_CAP) {
                    if (xf2_fs_hooks_armed()) {
                        xf2_gain_copy(g_fifo_buf + g_fifo_len, pcm + off, len,
                                      g_xf2_ring_gain[slot], g_xf2_ring_bits[slot]);
                    } else {
                        fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off, len);
                    }
                    g_fifo_len += len;
                }
#else
                pp5020_cache_flush_inv();
                uint32_t slot = g_ring_rd & 7u;
                const uint8_t *pcm = scratch_slot(slot);
                uint32_t off = g_ring_off[slot];
                uint32_t len = g_ring_len[slot];
                g_ring_rd++;
                if (len > 0u && g_fifo_len + len <= FIFO_CAP) {
                    fast_memcpy(g_fifo_buf + g_fifo_len, pcm + off, len);
                    g_fifo_len += len;
                }
#endif
            }
            if (g_fifo_len >= pcm_bytes) {
                if (flush_fifo_to_pcmq(engine, pcm_bytes) > 0) {
                    while ((int32_t)(*(uint32_t *)(engine + 0x1958)) > 0) {
                        *(uint32_t *)(engine + 0x1958) -= 1u;
                        *(uint32_t *)(engine + 0x1954) += 1u;
                        if (*(uint32_t *)((uint8_t *)pcmq + 0x18) != 0u) {
                            IRAM_PCMQ_WAKE(pcmq);
                        }
                    }
                } else {
#if defined(PATCH_XFADE2) && defined(PATCH_XFADE2_FAILSAFE)
                    if (xf2_fs_hooks_armed()) {
                        if (fallback_spins >= XF2_DECODE_WAIT_CAP) {
                            xf2_trip(XF_FIFO);
                        }
                        fallback_spins++;
                    }
#endif
                    if (IRAM_POLL_MSG(engine, codec) != 0) {
                        user_interrupted = 1;
                        break;
                    }
                    IRAM_YIELD();
                }
            }
        }
        g_seamless_active = 0u;
        g_fifo_len = 0u;
        g_ring_wr = 0u;
        g_ring_rd = 0u;
    }
    STOCK_CACHE_FLUSH();

#if defined(PATCH_CROSSFADE) && !defined(PATCH_XFADE2_FAILSAFE)
#undef legacy_xfade
#endif
    codec_close(codec);
}
#endif /* PATCH_GAPLESS */

/* =========================================================================
 * B09: Bound ARC USB reset/disconnect-path spin loops (10 ms + give-up)
 * and optional Step-2 data-path duration instrumentation (unbounded).
 * ========================================================================= */
#define USB_SPIN_RESET_TIMEOUT_US 10000u
#define USB_SPIN_SETUP_TIMEOUT_US 100000u

typedef struct {
    uint32_t magic;              /* 0x55534239 ("USB9") */
    uint32_t reset_calls;        /* 0x110330 calls */
    uint32_t reset_timeouts;     /* 0x110330 loop timeouts */
    uint32_t reset_max_us;       /* 0x110330 max duration */
    uint32_t ep_flush_calls;     /* 0x1168b4 (r2!=0) calls */
    uint32_t ep_flush_timeouts;  /* 0x1168b4 (r2!=0) loop timeouts */
    uint32_t ep_flush_max_us;    /* 0x1168b4 (r2!=0) max duration */
    uint32_t fault_inject_mask;  /* test-only (USB_SPIN_INST): bit0=0x110330, bit1=0x1168b4 */
    /* Step 2 data-path instrumentation (unbounded):
     * 0: 0x14e768 (ENDPTFLUSH), 1: 0x14e778 (ENDPTPRIME), 2: 0x14e794 (ENDPTFLUSH),
     * 3: 0x14efc4 (ENDPTFLUSH), 4: 0x14f010 (ENDPTPRIME), 5: 0x154c24 (ENDPTFLUSH) */
    uint32_t dp_calls[6];
    uint32_t dp_max_us[6];
} usb_spin_telem_t;

volatile usb_spin_telem_t g_usb_spin_telem;

#ifdef PATCH_USB_SPIN_INST
void usb_spin_arm_fault_inject(void) {
    g_usb_spin_telem.magic = 0x55534239u;
    g_usb_spin_telem.fault_inject_mask = 7u;
}
#endif

static inline void usb_spin_record_dp(uint32_t idx, uint32_t dt) {
    g_usb_spin_telem.magic = 0x55534239u;
    g_usb_spin_telem.dp_calls[idx] += 1u;
    if (dt > g_usb_spin_telem.dp_max_us[idx]) {
        g_usb_spin_telem.dp_max_us[idx] = dt;
    }
}

/* Replaces stock 0x110330 (USB Bus Reset full-endpoint flush, 4 spin loops). */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) usb_bus_reset_flush_body(uint8_t *ctrl);
void hook_usb_bus_reset_flush(uint8_t *ctrl) {
    usb_bus_reset_flush_body(ctrl);
}
static void usb_bus_reset_flush_body(uint8_t *ctrl) {
#else
void hook_usb_bus_reset_flush(uint8_t *ctrl) {
#endif
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
#ifdef PATCH_XFADE2
    if (XF2_WATCH_LIVE) {
        volatile uint32_t **r=(volatile uint32_t **)ctrl;
        *r[0x4c/4]=0;
        *r[0x64/4]=*r[0x64/4];
        *r[0x74/4]=*r[0x74/4];
        for (unsigned i=0; i<2; ++i) {
            *r[0x6c/4]=~0u;
            xf2_endpoint(r[0x6c/4],XF_USB_FLUSH);
            if (!*r[0x70/4]) break;
            if (i && XF_USB_POWER) xf2_trip(XF_USB_FLUSH);
        }
        xf2_endpoint(r[0x68/4],XF_USB_PRIME);
        *r[0xa8/4]|=0x40u;
        return;
    }
#endif
    uint32_t elapsed = 0u;
    uint32_t to = 0u;
    g_usb_spin_telem.magic = 0x55534239u;
#ifdef PATCH_USB_SPIN_INST
    if (g_usb_spin_telem.fault_inject_mask & 1u) {
        /* Fault-inject a wedged ENDPTFLUSH register (non-zero forever) */
        volatile uint32_t stuck = 0xffffffffu;
        uint32_t t0 = *timer;
        if (!snappy_usb_wait_zero_bounded(&stuck, timer, USB_SPIN_RESET_TIMEOUT_US, &elapsed)) {
            to = 1u;
        }
        (void)t0;
        g_usb_spin_telem.fault_inject_mask &= ~1u;
        /* Still run the real hardware reset so USB recovers cleanly! */
        uint32_t real_elapsed = 0u;
        to += snappy_usb_bus_reset_flush_bounded(ctrl, timer, USB_SPIN_RESET_TIMEOUT_US, &real_elapsed);
    } else
#endif
    {
        to = snappy_usb_bus_reset_flush_bounded(ctrl, timer, USB_SPIN_RESET_TIMEOUT_US, &elapsed);
    }
    g_usb_spin_telem.reset_calls += 1u;
    g_usb_spin_telem.reset_timeouts += to;
    if (elapsed > g_usb_spin_telem.reset_max_us) {
        g_usb_spin_telem.reset_max_us = elapsed;
    }
}

/* Replaces stock 0x116918..0x116924 (ENDPTFLUSH wait in 0x1168b4 when r2 != 0). */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) usb_ep_flush_wait_body(uint8_t *ctrl);
void hook_usb_ep_flush_wait(uint8_t *ctrl) {
    usb_ep_flush_wait_body(ctrl);
}
static void usb_ep_flush_wait_body(uint8_t *ctrl) {
#else
void hook_usb_ep_flush_wait(uint8_t *ctrl) {
#endif
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
    const volatile uint32_t *reg_flush = *(const volatile uint32_t **)(ctrl + 0x6cu);
    uint32_t elapsed = 0u;
    uint32_t ok = 1u;
#ifdef PATCH_XFADE2
    if (XF2_WATCH_LIVE) {
        xf2_endpoint((volatile uint32_t *)reg_flush,XF_USB_FLUSH);
        return;
    }
#endif
#ifdef PATCH_USB_SPIN_INST
    if (g_usb_spin_telem.fault_inject_mask & 2u) {
        volatile uint32_t stuck = 0xffffffffu;
        ok = snappy_usb_wait_zero_bounded(&stuck, timer, USB_SPIN_RESET_TIMEOUT_US, &elapsed);
        g_usb_spin_telem.fault_inject_mask &= ~2u;
        /* Also wait on real hardware register so endpoint is cleanly flushed */
        (void)snappy_usb_wait_zero_bounded(reg_flush, timer, USB_SPIN_RESET_TIMEOUT_US, (uint32_t *)0);
    } else
#endif
    {
        ok = snappy_usb_wait_zero_bounded(reg_flush, timer, USB_SPIN_RESET_TIMEOUT_US, &elapsed);
    }
    g_usb_spin_telem.ep_flush_calls += 1u;
    if (!ok) {
        g_usb_spin_telem.ep_flush_timeouts += 1u;
    }
    if (elapsed > g_usb_spin_telem.ep_flush_max_us) {
        g_usb_spin_telem.ep_flush_max_us = elapsed;
    }
}

/* Replaces stock 0x154c20 (EP0 SETUP ENDPTFLUSH wait): bounded at 100 ms (100,000x measured max). */
#ifdef PATCH_XFADE2
static void __attribute__((target("thumb"),noinline)) usb_ep0_setup_flush_wait_body(uint8_t *ctrl);
void hook_usb_ep0_setup_flush_wait(uint8_t *ctrl) {
    usb_ep0_setup_flush_wait_body(ctrl);
}
static void usb_ep0_setup_flush_wait_body(uint8_t *ctrl) {
#else
void hook_usb_ep0_setup_flush_wait(uint8_t *ctrl) {
#endif
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
    const volatile uint32_t *reg_flush = *(const volatile uint32_t **)(ctrl + 0x6cu);
    uint32_t elapsed = 0u;
    uint32_t ok = 1u;
#ifdef PATCH_XFADE2
    if (XF2_WATCH_LIVE) {
        xf2_endpoint((volatile uint32_t *)reg_flush,XF_USB_FLUSH);
        return;
    }
#endif
#ifdef PATCH_USB_SPIN_INST
    if (g_usb_spin_telem.fault_inject_mask & 4u) {
        volatile uint32_t stuck = 0xffffffffu;
        ok = snappy_usb_wait_zero_bounded(&stuck, timer, USB_SPIN_SETUP_TIMEOUT_US, &elapsed);
        g_usb_spin_telem.fault_inject_mask &= ~4u;
        (void)snappy_usb_wait_zero_bounded(reg_flush, timer, USB_SPIN_SETUP_TIMEOUT_US, (uint32_t *)0);
    } else
#endif
    {
        ok = snappy_usb_wait_zero_bounded(reg_flush, timer, USB_SPIN_SETUP_TIMEOUT_US, &elapsed);
    }
    g_usb_spin_telem.dp_calls[5] += 1u;
    if (!ok) {
        /* Count 0x154c24 timeouts in dp_calls[4] (unused in production) */
        g_usb_spin_telem.dp_calls[4] += 1u;
    }
    if (elapsed > g_usb_spin_telem.dp_max_us[5]) {
        g_usb_spin_telem.dp_max_us[5] = elapsed;
    }
}

#ifdef PATCH_USB_SPIN_INST
/* Step 2 data-path instrumentation ONLY (100% unbounded, exact stock behavior). */
uint32_t hook_usb_dp_14e764_inst(uint8_t *ctrl) {
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
    volatile uint32_t *reg_flush = *(volatile uint32_t **)(ctrl + 0x6cu);
    const volatile uint32_t *reg_prime = *(const volatile uint32_t **)(ctrl + 0x68u);
    const volatile uint32_t *reg_stat  = *(const volatile uint32_t **)(ctrl + 0x70u);

    uint32_t t0 = *timer;
    while (*reg_flush != 0u) {}
    usb_spin_record_dp(0u, *timer - t0);

    t0 = *timer;
    while (*reg_prime != 0u) {}
    usb_spin_record_dp(1u, *timer - t0);

    uint32_t stat = *reg_stat;
    *reg_flush = stat;

    t0 = *timer;
    while (*reg_flush != 0u) {}
    usb_spin_record_dp(2u, *timer - t0);

    return stat;
}

void hook_usb_dp_14efc4_inst(uint8_t *ctrl) {
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
    const volatile uint32_t *reg_flush = *(const volatile uint32_t **)(ctrl + 0x6cu);
    uint32_t t0 = *timer;
    while (*reg_flush != 0u) {}
    usb_spin_record_dp(3u, *timer - t0);
}

void hook_usb_dp_14f010_inst(uint8_t *ctrl) {
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
    const volatile uint32_t *reg_prime = *(const volatile uint32_t **)(ctrl + 0x68u);
    uint32_t t0 = *timer;
    while (*reg_prime != 0u) {}
    usb_spin_record_dp(4u, *timer - t0);
}

void hook_usb_dp_154c20_inst(uint8_t *ctrl) {
    const volatile uint32_t *timer = (const volatile uint32_t *)0x60005010u;
    const volatile uint32_t *reg_flush = *(const volatile uint32_t **)(ctrl + 0x6cu);
    uint32_t t0 = *timer;
    while (*reg_flush != 0u) {}
    usb_spin_record_dp(5u, *timer - t0);
}
#endif /* PATCH_USB_SPIN_INST */

#if defined(PATCH_OVERLAY_ID) && !defined(PATCH_LIVE_FB)
#error "PATCH_OVERLAY_ID requires PATCH_LIVE_FB"
#endif

#ifdef PATCH_XFADE2
#include "xfade2_firmware.h"
#endif
