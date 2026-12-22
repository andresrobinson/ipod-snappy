/* Task 026: host-only transition policy. No allocation, IO, firmware or scheduler deps.
 * Caller owns/pins cache-published PCM before gate and until cancellation ack.
 * A coordinates are native trimmed frames; B coordinates are output frames.
 * Set enabled from the retained boot result; rate must be 44100 or 48000.
 * Positions use trimmed sample clocks, never codec packet counters.
 * Mixed-rate joins retain stock behavior; no firmware SRC or new rate switch. */
#ifndef XFADE_LOGIC_H
#define XFADE_LOGIC_H
#include <stdint.h>
#if defined(XF_HOST_SRC_REFERENCE) && defined(__arm__)
#error Historical_SRC_reference_is_host_only
#endif
/* Task 033: native 44.1 kHz arena contract, stereo PCM16.
 * Partition sizes include padding and are multiples of 32 bytes.
 * Historical SRC experiments require an explicit HOST-ONLY opt-in. */
#if defined(PATCH_XFADE2) || defined(XF_HOST_DEVICE_SIZES)
/* Keep the fade plus 3 s of a song ahead (2 s for the longest fade), so the
 * next song can open before the fade starts. The ring adds 0.6 s for it. */
#define XF_A_RUNWAY_FRAMES (44100u * (XF_CFG_FADE_SEC >= 6u ? 8u : XF_CFG_FADE_SEC + 3u))
#define XF_A_PARTITION_BYTES 1411200u /* 8 s */
#define XF_B_PARTITION_BYTES 105856u
#define XF_SCRATCH_BYTES 0u
#else
#define XF_A_RUNWAY_FRAMES 194784u
#endif
#ifndef XF_A_PARTITION_BYTES
#define XF_B_HEAD_FRAMES 97020u /* exactly 2.2 s; partition has 4 spare frames */
#define XF_A_PARTITION_BYTES 779136u
#define XF_B_PARTITION_BYTES 388096u
#define XF_SCRATCH_BYTES 32768u
#endif
#define XF_ARENA_BYTES (XF_A_PARTITION_BYTES + XF_B_PARTITION_BYTES + XF_SCRATCH_BYTES)
#define XF_HEAP_RESERVE 294936u
#define XF_ALLOC_OVERHEAD 32u /* stock header 4 + worst base alignment loss 28 */
#define XF_BOOT_MIN_LARGEST (XF_ARENA_BYTES + XF_HEAP_RESERVE + XF_ALLOC_OVERHEAD)
/* One boot allocation, AFTER freeing/omitting old 384000-byte tail.
 * Persist result for session/menu; no heap checks at song boundaries. */
static inline int xf_boot_enabled(uint32_t largest, int allocation_ok) {
    return allocation_ok && largest >= XF_BOOT_MIN_LARGEST;
}
/* Adapter must also check the actual retained allocation's resulting free list.
 * Preallocation subtraction cannot prove placement of later stock allocations. */
static inline int xf_boot_post_enabled(uint32_t largest, int measurement_ok) {
    return measurement_ok && largest >= XF_HEAP_RESERVE;
}
typedef struct { uint64_t a, b, generation, order; uint32_t rate, repeat; } xf_token;
typedef enum { XF_PENDING, XF_EMERGENCY, XF_FADE, XF_DONE, XF_CANCELLED } xf_state;
typedef enum { XF_DRY_A, XF_MIX, XF_B, XF_END, XF_PAUSED, XF_FLUSH } xf_kind;
typedef struct {
    xf_token token;
    uint64_t a_end, a_pos, b_pos;
    uint32_t n, phase, b_rate;
    xf_state state;
    int paused;
    uint64_t emergency_errors; /* saturating; caller aggregates into session telemetry */
    int enabled;
} xf_transition;
typedef struct {
    xf_token actual;
    uint64_t a_reserved, b_reserved, b_end;
    int published, healthy, format_ok, trim_ok, successor; /* format_ok validates b_rate too */
} xf_ready;
typedef struct { xf_kind kind; uint64_t a, b; uint32_t phase; } xf_output;
static inline int xf_match(xf_token a, xf_token b) {
    return a.a==b.a && a.b==b.b && a.generation==b.generation &&
        a.order==b.order && a.rate==b.rate && a.repeat==b.repeat;
}
static inline xf_transition xf_begin(xf_token t, uint64_t frames) {
    xf_transition x = {0}; x.token=t; x.a_end=frames; x.n=2u*t.rate;
    x.b_rate=t.rate; x.state=XF_PENDING; x.enabled=1; return x;
}
/* Explicit native B rate; mismatch cannot commit in firmware policy. */
static inline xf_transition xf_begin_rates(xf_token t, uint64_t frames, uint32_t b_rate) {
    xf_transition x=xf_begin(t,frames); x.b_rate=b_rate; return x;
}
static inline int xf_rate_valid(uint32_t rate) {return rate==44100 || rate==48000;}
/* Reservations/end are native source frames. Historical reference adds a halo. */
static inline uint64_t xf_b_required(const xf_transition *x) {
#ifdef XF_HOST_SRC_REFERENCE
    return 5ull*x->b_rate/2u
        + (x->b_rate!=x->token.rate?64u:0u)
#else
    return 11ull*x->b_rate/5u
#endif
        ;
}
/* Repeat: 0 Off, 1 All, 2 One; IDs may match, cycle generation must match. */
static inline int xf_can_commit(const xf_transition *x, const xf_ready *r) {
    return xf_rate_valid(x->token.rate) && xf_rate_valid(x->b_rate) &&
#ifndef XF_HOST_SRC_REFERENCE
        x->token.rate==x->b_rate &&
#endif
        x->enabled && x->a_end>=2ull*x->n && r->b_end>=4ull*x->b_rate &&
        r->successor && r->format_ok && r->trim_ok &&
        r->published && r->healthy &&
        xf_match(x->token,r->actual) && r->a_reserved>=x->n &&
        r->b_reserved>=xf_b_required(x);
}
/* Called immediately before submission, not from played/wall-clock counters.
 * No WAIT or invented PCM output: after A, B is the normal Off source.
 * Caller supplies available normal PCM; unreadable B follows stock error policy. */
static inline xf_output xf_next(xf_transition *x, const xf_ready *r) {
    xf_output o={XF_END,0,0,0};
    if(x->state==XF_CANCELLED) {o.kind=XF_FLUSH; return o;}
    if(x->paused) {o.kind=XF_PAUSED; return o;}
    if(x->state==XF_DONE) return o;
    if(x->state==XF_PENDING && (x->a_end<x->n || x->a_pos>=x->a_end-x->n)) {
        x->state=xf_can_commit(x,r)?XF_FADE:XF_EMERGENCY;
        /* Short tracks, session Off, and playlist end are stock joins.
         * Every other failed automatic commit is a feature-failing ERROR. */
        if(x->state==XF_EMERGENCY && x->enabled &&
           x->a_end>=2ull*x->n && r->b_end>=4ull*x->b_rate && r->successor &&
#ifndef XF_HOST_SRC_REFERENCE
           x->token.rate==x->b_rate &&
#endif
           x->emergency_errors!=UINT64_MAX) ++x->emergency_errors;
    }
    if(x->a_pos<x->a_end) {
        o.a=x->a_pos++;
        if(x->state==XF_FADE) {
            o.kind=XF_MIX; o.b=x->b_pos++; o.phase=x->phase++;
        } else o.kind=XF_DRY_A;
    } else if(x->state==XF_FADE || r->successor) {
        if(!xf_rate_valid(x->b_rate)) {x->state=XF_DONE; return o;}
        uint32_t rate=x->state==XF_FADE?x->token.rate:x->b_rate;
        uint64_t end=(r->b_end/x->b_rate)*rate +
            ((r->b_end%x->b_rate)*rate+x->b_rate-1u)/x->b_rate;
        if(x->b_pos>=end) x->state=XF_DONE;
        else {o.kind=XF_B; o.b=x->b_pos++;}
    }
    else {x->state=XF_DONE;}
    return o;
}
static inline void xf_pause(xf_transition *x,int paused) {x->paused=paused;}
/* Skip/scrub: caller flushes downstream and acknowledges ownership before reuse. */
static inline void xf_cancel(xf_transition *x) {x->state=XF_CANCELLED;}
/* Valid half-open slice of packet [start,start+count), avoiding addition overflow. */
static inline uint32_t xf_slice(uint64_t start,uint32_t count,uint64_t begin,
                                uint64_t end,uint32_t *offset) {
    uint64_t skip=begin>start?begin-start:0, left;
    *offset=0;
    if(end<=start || skip>=count) return 0;
    left=end-start; if(left>count) left=count;
    if(left<=skip) return 0;
    *offset=(uint32_t)skip; return (uint32_t)(left-skip);
}
/* Modular occupancy only for live distances <= capacity < 2^31. */
static inline int xf_occupancy(uint32_t produced,uint32_t consumed,uint32_t cap,
                                uint32_t *used) {
    *used=produced-consumed; return cap<0x80000000u && *used<=cap;
}
static const uint16_t xf_lut[65]={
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
static uint32_t __attribute__((target("thumb"),noinline)) xf_sine(uint32_t t) {
#else
static inline uint32_t xf_sine(uint32_t t) {
#endif
    uint32_t i,f; if(t>=32768u) return 32767u;
    i=t>>9; f=t&511u; return xf_lut[i]+((xf_lut[i+1]-xf_lut[i])*f>>9);
}
#include "xfade_mix.h"
#ifdef XF_HOST_SRC_REFERENCE
/* Historical host reference only; excluded from the firmware-facing policy.
 * Option (b): only committed mixed-rate B uses SRC, through B EOF. The output
 * clock remains A's rate, including after fade end; no mid-stream clock switch.
 * Next track starts native after B drains (stock rate-change gap is possible).
 * Chaining another fade out of converted B is outside this pair model: drain B
 * before beginning another pair, never reinterpret its output cursor as native.
 */
typedef struct { uint64_t index; uint32_t fraction; } xf_coordinate;
static inline xf_coordinate xf_source(uint64_t output, uint32_t input_rate,
                                      uint32_t output_rate) {
    xf_coordinate c;
    c.index=(output/output_rate)*input_rate;
    uint64_t rem=(output%output_rate)*(uint64_t)input_rate;
    c.index+=rem/output_rate; c.fraction=(uint32_t)(rem%output_rate);
    return c;
}
static inline int xf_uses_src(const xf_transition *x) {
    return x->state==XF_FADE && x->b_rate!=x->token.rate;
}
static inline uint32_t xf_b_output_rate(const xf_transition *x) {
    return xf_uses_src(x)?x->token.rate:x->b_rate;
}
#include "xfade_filter.h"
/* Caller pins [index-63,index+64], interleaved or planar via stride (1 or 2).
 * Trim before filtering. At physical media edges extend the nearest endpoint;
 * retain full left history and 64-frame lookahead across packet/fade boundaries.
 * This kernel has no hidden phase, allocation, float, or division in the MAC loop.
 * Native PCM bypasses the kernel entirely (including non-fade/emergency joins).
 */
static inline int16_t xf_resample(const int16_t *window, unsigned stride,
                                 uint32_t fraction, uint32_t input_rate) {
    const int32_t *h=input_rate==44100?xf_filter_44100[fraction/300u]:
                                                   xf_filter_48000[fraction/300u];
    int64_t v=0;
    for(unsigned k=0;k<128;k++) v+=(int64_t)window[k*stride]*h[k];
    v=v>=0?(v+(1ll<<29))/(1ll<<30):-((-v+(1ll<<29))/(1ll<<30));
    if(v>32767) v=32767;
    if(v< -32768) v= -32768;
    return (int16_t)v;
}
/* Render B: the native branch does not read window or the coefficient bank. */
static inline int16_t xf_b_pcm(const xf_transition *x, int16_t native,
                              const int16_t *window, unsigned stride,
                              xf_coordinate c) {
    return xf_uses_src(x)?xf_resample(window,stride,c.fraction,x->b_rate):native;
}
#else
static inline int xf_uses_src(const xf_transition *x) {(void)x; return 0;}
static inline uint32_t xf_b_output_rate(const xf_transition *x) {return x->b_rate;}
#endif
#include "xfade_spool.h"
/* Signed decoded PCM normalization, mono calls this once and duplicates it.
 * 24-bit input is signed/unpacked; nearest rounding, count clipped channels. */
static inline int16_t xf_pcm24(int32_t sample, uint64_t *clips) {
    int64_t v=sample;
    v=v>=0?(v+128)/256:-((-v+128)/256);
    if(v>32767 || v< -32768) {
        if(*clips!=UINT64_MAX) ++*clips;
        v=v>32767?32767:-32768;
    }
    return (int16_t)v;
}
#endif
