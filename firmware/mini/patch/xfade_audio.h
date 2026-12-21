/* TASK037 serialized CPU audio state. No firmware addresses or scheduling.
 * Caller serializes all operations, and may cancel only after the worker's
 * acquire/pack/commit transaction and downstream flush have quiesced.
 * A/B partitions are admission limits in one retained circular PCM arena;
 * B's consumed fade prefix remains pinned until A is fully reclaimed.
 */
#ifndef XFADE_AUDIO_H
#define XFADE_AUDIO_H
#include "xfade_logic.h"
#include "xfade_gain.h"
#include "xfade_policy.h"
#define XF_HOLD_MAX (8u*XF_AUDIO_BLOCK)
#define XF_AUDIO_CAP ((XF_A_PARTITION_BYTES+XF_B_PARTITION_BYTES)/4u)
#define XF_AUDIO_BLOCK 1024u
#define XF_FADE_SEC 2u

typedef struct {
    /* Producer-owned cache line (never dirtied by consumer during playback). */
    uint32_t id, base, published, end, rate, gain, eof, successor;
    /* Infrequently mutated metadata on its own cache line. */
    uint32_t eligible __attribute__((aligned(32)));
    uint32_t fade_frames, ticket, bucket;
    /* Consumer-owned cache line (never dirtied by producer during playback). */
    uint32_t consumed __attribute__((aligned(32)));
    uint32_t decided, fading, held, mix_t, mix_rem;
} __attribute__((aligned(32))) xf_audio_source;
typedef struct {
    xf_audio_source sources[2];
    /* Producer-owned cache line. */
    uint32_t writer __attribute__((aligned(32)));
    uint32_t write_offset, epoch, cancelled, readiness_seq;
    int32_t margin;
    volatile xf_coverage *coverage;
    /* Consumer-owned cache line. */
    uint32_t reader __attribute__((aligned(32)));
    uint32_t read_offset, started, paused, low_water, emergencies, joins, mixed, starved;
    /* Shared saturation counter on its own cache line. */
    uint64_t saturations __attribute__((aligned(32)));
    /* Atomic seek/reset generation seqlock (odd = reset/init in progress, even = stable).
     * Never zeroed by xf_audio_init so cross-core observers always detect transitions. */
    uint32_t gen __attribute__((aligned(32)));
} __attribute__((aligned(32))) xf_audio;
#ifdef PATCH_XFADE2
#define XF_AUDIO_THUMB __attribute__((target("thumb")))
#define XF_AUDIO_NOINLINE __attribute__((target("thumb"),noinline,noclone))
#else
#define XF_AUDIO_THUMB
#define XF_AUDIO_NOINLINE
#endif
#define XF_B_READY_FRAMES(rate) XF_AUDIO_BLOCK
static inline XF_AUDIO_THUMB void xf_audio_bind_fade(xf_audio_source *a, uint32_t b_end) {
    a->fade_frames=xf_fade_frames(a->rate,a->end,b_end);
}
/* Producer snapshot survives retirement, setup drains and controller events. */
static inline XF_AUDIO_THUMB void xf_audio_attach(xf_audio *s,volatile xf_coverage *c,xf_history *h,
                                   uint32_t channels,int album) {
    xf_audio_source *b=&s->sources[(s->writer-1u)&1u];
    uint32_t tiny=b->end<b->rate/2u;
    s->coverage=c;
    b->ticket=h->ticket;
    h->ticket=0;
    int match=xf_decoder_format_match(h->rate,h->channels,b->rate,channels);
    b->bucket=match==0?XF_COV_FORMAT_MISMATCH:
        tiny||h->short_track?XF_COV_SHORT_LT_500MS:
        h->album?XF_COV_GAPLESS_ALBUM_ORDER:XF_COV_OTHER;
    if(s->writer-s->reader==2u) {
        xf_audio_source *a=&s->sources[s->reader&1u];
        if(b->bucket!=XF_COV_OTHER)a->eligible=0;
        xf_audio_bind_fade(a,b->end);
    }
    h->rate=b->rate;h->channels=channels;h->short_track=tiny;h->album=album;
}
static inline XF_AUDIO_THUMB void xf_audio_heard(xf_audio *s,xf_audio_source *b,uint32_t bucket) {
    if(b->ticket) {
        xf_credit(s->coverage,b->ticket,bucket);
        b->ticket=0;
    }
}
typedef struct {
    uint32_t check_id, side, published, consumed, used, gen1, gen2, end, writer, reader;
} xf_audio_account_detail;
static inline XF_AUDIO_THUMB uint32_t xf_audio_account_check(const xf_audio *s, xf_audio_account_detail *out) {
    const volatile xf_audio *vs = s;
    uint32_t g1 = vs->gen;
    if (g1 & 1u) return 0u;
    __asm__ volatile("" ::: "memory");
    uint32_t writer = vs->writer;
    uint32_t reader = vs->reader;
    uint32_t active = writer - reader;
    uint32_t a_pub = 0, a_con = 0, a_end = 0, a_elig = 0, a_dec = 0;
    uint32_t b_pub = 0, b_con = 0, b_end = 0;
    if (active <= 2u && active > 0u) {
        const volatile xf_audio_source *a = &vs->sources[reader & 1u];
        a_pub = a->published; a_con = a->consumed; a_end = a->end;
        a_elig = a->eligible; a_dec = a->decided;
        if (active > 1u) {
            const volatile xf_audio_source *b = &vs->sources[(reader + 1u) & 1u];
            b_pub = b->published; b_con = b->consumed; b_end = b->end;
        }
    }
    __asm__ volatile("" ::: "memory");
    uint32_t g2 = vs->gen;
    if (g2 != g1) return 0u;
    uint32_t cid = 0u, fail_side = 0u;
    uint32_t u = (active > 0u && active <= 2u) ? (a_pub - a_con) : 0u;
    if (active > 2u) {
        cid = 1u; fail_side = 2u;
    } else if (active > 0u) {
        if (a_con > a_pub) { cid = 2u; fail_side = 0u; }
        else if (a_pub > a_end) { cid = 3u; fail_side = 0u; }
        else if (active > 1u) {
            if (b_con > b_pub) { cid = 4u; fail_side = 1u; }
            else if (b_pub > b_end) { cid = 5u; fail_side = 1u; }
            else {
                u += b_pub;
                if (u > XF_AUDIO_CAP) { cid = 6u; fail_side = 2u; }
            }
        } else if (u > XF_AUDIO_CAP) {
            cid = 6u; fail_side = 0u;
        }
    }
    if (cid && out) {
        uint32_t act_c = active > 3u ? 3u : active;
        out->check_id = cid;
        out->side = (fail_side & 3u) | (act_c << 2) | ((reader & 1u) << 4) |
            ((writer & 1u) << 5) | ((a_elig != 0u) << 6) | ((a_dec != 0u) << 7);
        out->published = (fail_side == 1u) ? b_pub : a_pub;
        out->consumed = (fail_side == 1u) ? b_con : a_con;
        out->used = u;
        out->gen1 = g1;
        out->gen2 = g2;
        out->end = (fail_side == 1u) ? b_end : a_end;
        out->writer = writer;
        out->reader = reader;
    }
    return cid;
}
static inline XF_AUDIO_THUMB int xf_audio_account_ok(const xf_audio *s) {
    return xf_audio_account_check(s, 0) == 0u;
}
static inline XF_AUDIO_THUMB uint32_t xf_audio_used(const xf_audio *s) {
    uint32_t active=s->writer-s->reader;
    if(!active)return 0u;
    const xf_audio_source *a=&s->sources[s->reader&1u];
    uint32_t u=a->published-a->consumed;
    if(active>1u)u+=s->sources[(s->reader+1u)&1u].published;
    return u;
}
static inline XF_AUDIO_THUMB void xf_audio_init(xf_audio *s, uint32_t epoch) {
    /* Atomic generation switch: publish an odd generation tagged with epoch
     * before zeroing, preserve gen across the zero pass, then publish even. */
    volatile uint32_t *gp = (volatile uint32_t *)&s->gen;
    uint32_t base = epoch << 16;
    *gp = base | 1u;
    __asm__ volatile("" ::: "memory");
    s->cancelled=1;
    s->writer=0;s->reader=0;
    __asm__ volatile("" ::: "memory");
    __builtin_memset(s, 0, __builtin_offsetof(xf_audio, gen));
    s->epoch=epoch;s->low_water=XF_AUDIO_CAP;
    __asm__ volatile("" ::: "memory");
    *gp = base | 2u;
}
static inline xf_audio_source *xf_audio_current(xf_audio *s) {
    return &s->sources[s->reader&1u];
}
static inline uint32_t xf_audio_index(uint32_t base, uint32_t position) {
    return (uint32_t)(((uint64_t)base+position)%XF_AUDIO_CAP);
}
/* A begins at source coordinate zero; seek starts a new epoch with a new end. */
static inline XF_AUDIO_THUMB int xf_audio_begin(xf_audio *s, uint32_t end, uint32_t rate,
                                uint16_t gain, int eligible, int successor) {
    if (s->cancelled || s->writer-s->reader>=2u || !end || !xf_rate_valid(rate) || gain>32768u) return 0;
    volatile uint32_t *gp = (volatile uint32_t *)&s->gen;
    uint32_t odd = (*gp + 1u) | 1u;
    *gp = odd;
    __asm__ volatile("" ::: "memory");
    uint32_t next_id=s->writer+1u;
    xf_audio_source *a=&s->sources[s->writer&1u];
    *a=(xf_audio_source){0};a->id=next_id;a->base=s->write_offset;
    a->end=end;a->rate=rate;a->gain=gain;a->eligible=eligible && end>=rate/2u;a->successor=successor!=0;
    xf_audio_bind_fade(a,end);
    __asm__ volatile("" ::: "memory");
    s->writer=next_id;
    __asm__ volatile("" ::: "memory");
    *gp = odd + 1u;
    return 1;
}
static inline XF_AUDIO_THUMB uint32_t xf_audio_room(const xf_audio *s) {
    if (s->cancelled || s->writer==s->reader) return 0;
    const xf_audio_source *a=&s->sources[(s->writer-1u)&1u];
    uint32_t used=xf_audio_used(s);
    if(used>XF_AUDIO_CAP || a->published>a->end) return 0;
    /* Let B fill all free space, including space freed during the mix. */
    uint32_t n=XF_AUDIO_CAP-used, limit=a->rate==44100u?XF_A_RUNWAY_FRAMES:XF_AUDIO_CAP-XF_AUDIO_BLOCK;
    if(a->published-a->consumed>=limit)return 0;
    if(n>limit-(a->published-a->consumed))n=limit-(a->published-a->consumed);
    if(n>a->end-a->published)n=a->end-a->published;
    return n;
}
/* Software SC is applied exactly once, including sample 0, before publication.
 * Entire input is atomic at the call boundary: 0 means retry without advancing.
 * Copies may wrap, but publication is last; no invented padding samples. */
/* Normalize packed signed LE codec PCM before applying source Q15 gain. */
static inline XF_AUDIO_THUMB int16_t xf_audio_pcm(const uint8_t *p,uint32_t bits,uint64_t *clips) {
    if(bits==8u)return (int16_t)((int8_t)*p*256);
    uint32_t raw=(uint32_t)p[0]|((uint32_t)p[1]<<8);
    if(bits==16u)return (int16_t)raw;
    raw|=(uint32_t)p[2]<<16;
    if(bits==32u)raw|=(uint32_t)p[3]<<24;
    else if(raw&0x800000u)raw|=0xff000000u;
    int64_t v=(int32_t)raw;
    int negative=v<0;
    if(negative)v=-v;
    uint32_t shift=bits-16u;
    v=(v+(1u<<(shift-1u)))>>shift;
    if(negative)v=-v;
    if(v>32767 || v< -32768) {
        if(*clips!=UINT64_MAX)(*clips)++;
        v=v>32767?32767:-32768;
    }
    return (int16_t)v;
}
static inline XF_AUDIO_THUMB int xf_audio_publish_format(xf_audio *s, int16_t *arena,
                                  const void *input, uint32_t frames,uint32_t channels,uint32_t bits) {
    assert(channels==1u || channels==2u);
    assert(bits==8u || bits==16u || bits==24u || bits==32u);
    if (!frames || frames>xf_audio_room(s)) return 0;
    const uint8_t *pcm=input;uint32_t width=bits/8u;
    xf_audio_source *a=&s->sources[(s->writer-1u)&1u];
    /* *s is uncached on the mini. Read per-chunk constants once. */
    uint32_t p=s->write_offset;uint16_t gain=(uint16_t)a->gain;
    for(uint32_t i=0;i<frames;i++) {
        arena[2u*p]=xf_sc_sample(xf_audio_pcm(pcm+channels*i*width,bits,&s->saturations),gain);
        arena[2u*p+1u]=xf_sc_sample(xf_audio_pcm(pcm+(channels*i+channels-1u)*width,bits,&s->saturations),gain);
        if(++p==XF_AUDIO_CAP)p=0;
    }
    s->write_offset=p;a->published+=frames;
    if(a->id>1u && a->published>=XF_B_READY_FRAMES(a->rate) && s->readiness_seq!=a->id) {
        const xf_audio_source *previous=&s->sources[(s->writer-2u)&1u];
        int64_t remaining=s->writer-s->reader==2u?
            (int64_t)previous->end-previous->consumed-2u*previous->rate:
            -(int64_t)(2u*previous->rate+a->consumed);
        s->margin=remaining>INT32_MAX?INT32_MAX:(remaining<INT32_MIN?INT32_MIN:(int32_t)remaining);s->readiness_seq=a->id;
    }
    return 1;
}
static inline int xf_audio_publish_channels(xf_audio *s,int16_t *arena,const int16_t *pcm,uint32_t frames,uint32_t channels) {
    return xf_audio_publish_format(s,arena,pcm,frames,channels,16u);
}
static inline int xf_audio_publish(xf_audio *s,int16_t *arena,const int16_t *pcm,uint32_t frames) {
    return xf_audio_publish_format(s,arena,pcm,frames,2u,16u);
}
static inline int xf_audio_eof(xf_audio *s) {
    if(s->cancelled || !s->writer)return 0;
    xf_audio_source *a=&s->sources[(s->writer-1u)&1u];
    /* A truncated decoder is never advertised as the declared complete tail. */
    a->eof=1;
    int complete=a->published==a->end;
    /* Stock gives up on some files a few silent frames early. Up to one
     * second short may still fade, over what is left. */
    if(!complete) {
        if(a->end-a->published>a->rate || a->published-a->consumed<a->rate/4u)a->eligible=0;
        a->end=a->published;
    }
    return complete;
}
static inline XF_AUDIO_THUMB void xf_audio_advance(xf_audio *s) {
    while(s->reader<s->writer) {
        xf_audio_source *a=xf_audio_current(s);
        if(a->consumed!=a->end)break;
        s->reader++;s->joins++;
        if(s->reader<s->writer) {
            xf_audio_source *b=xf_audio_current(s);
            /* Reclaim the B prefix read ahead during the fade only now. */
            s->read_offset=xf_audio_index(b->base,b->consumed);
        }
    }
}
/* Late B shortens the fade. At 250 ms left, hold A until B's first block is ready.
 * commit=0 is a pure read-only availability probe (never mutates *s and never
 * copies aligned(32) xf_audio onto the stack, avoiding GCC's 8-byte SP
 * assumption overflowing saved callee registers on 4-byte-aligned OSOS stacks). */
static XF_AUDIO_NOINLINE uint32_t xf_audio_probe(xf_audio *s, uint32_t wanted, int commit) {
    if(s->cancelled || s->paused || !wanted)return 0;
    uint32_t reader=s->reader;
    if(commit) {
        xf_audio_advance(s);
        reader=s->reader;
    } else {
        while(reader<s->writer && s->sources[reader&1u].consumed==s->sources[reader&1u].end)
            reader++;
    }
    if(reader==s->writer)return 0;
    xf_audio_source *a=&s->sources[reader&1u];
    if(!s->started) {
        /* Start with two DMA blocks. The full runway remains the producer limit. */
        if(a->published<2u*XF_AUDIO_BLOCK && !a->eof)return 0;
        /* If the whole first song fits, do not launch DMA with a short
         * runway. The producer can open B without reclaiming any of A. */
        if(a->eligible && a->eof && (s->writer-reader<2u ||
           s->sources[(reader+1u)&1u].published<XF_AUDIO_BLOCK))return 0;
        if(commit)s->started=1;
    }
    if(a->consumed>=a->published)return 0;
    uint32_t n=a->published-a->consumed;
    uint32_t fading=a->fading;
    if(a->eligible && !a->decided) {
        const xf_audio_source *b=&s->sources[(reader+1u)&1u];
        uint32_t left=a->end-a->consumed;
        int late=!a->eof || s->writer-reader!=2u || b->published<XF_AUDIO_BLOCK;
        /* Late B: keep playing A. The fade gets what is left, at least 250 ms. */
        uint32_t fade=late?a->rate/4u:a->fade_frames;
        if(left>fade) {
            if(n>left-fade)n=left-fade;
        } else {
            if(late) {
                /* Pin A. Only replay a finite, published slice, even before B
                 * exists. No slot reservation after the budget runs out. */
                uint32_t room=XF_HOLD_MAX-a->held;
                if(n<=a->held)return 0;
                n-=a->held;
                if(n>room)n=room;
            } else {
                fading=b->rate==a->rate;
                if(commit){a->fade_frames=left;a->decided=1;a->fading=fading;}
            }
        }
    }
    if(fading) {
        const xf_audio_source *b=&s->sources[(reader+1u)&1u];
        if(b->consumed>=b->published)return 0;
        if(n>b->published-b->consumed)n=b->published-b->consumed;
    }
    if(n>wanted)n=wanted;
    return n;
}
static inline XF_AUDIO_THUMB uint32_t xf_audio_ready(xf_audio *s, uint32_t wanted) {
    return xf_audio_probe(s,wanted,1);
}
/* Credit probe must not decide a late join before a DMA slot is available. */
static inline XF_AUDIO_THUMB uint32_t xf_audio_available(const xf_audio *s,uint32_t wanted) {
    return xf_audio_probe((xf_audio *)s,wanted,0);
}
static inline uint32_t xf_audio_render(xf_audio *s, const int16_t *arena,
                                      int16_t *out, uint32_t wanted) {
    uint32_t n=xf_audio_ready(s,wanted);
    if(!n)return 0;
    xf_audio_source *a=xf_audio_current(s), *b=&s->sources[(s->reader+1u)&1u];
    int hold=a->eligible && !a->decided && a->end-a->consumed<=a->rate/4u;
    uint32_t pa=xf_audio_index(a->base,a->consumed+(hold?a->held:0)),pb=0;
    uint32_t lo=a->mix_rem,hi=a->mix_t;
    /* *s is uncached on the mini. Read per-chunk constants once. */
    uint32_t fading=a->fading,span=a->fade_frames-1u;
    if(fading) {
        pb=xf_audio_index(b->base,b->consumed);
    }
    uint32_t both=0;
    for(uint32_t i=0;i<n;i++) {
        uint32_t ga=0,gb=0,t=0;
        if(fading){
            /* Exact floor(i * 32768 / (fade_frames-1)), at most three
             * subtractions per sample for the 250 ms minimum. */
            t=hi;
            lo+=32768u;
            while(lo>=span){lo-=span;hi++;}
            ga=xf_sine(32768u-t);gb=xf_sine(t);both|=ga && gb;
        }
        for(uint32_t ch=0;ch<2u;ch++) {
            int16_t v=arena[2u*pa+ch];
            if(fading)v=xf_mix_coeff(v,arena[2u*pb+ch],ga,gb,&s->saturations);
            out[2u*i+ch]=v;
        }
        if(++pa==XF_AUDIO_CAP)pa=0;
        if(fading) {
            if(++pb==XF_AUDIO_CAP)pb=0;
        }
    }
    xf_audio_heard(s,a,a->bucket);
    if(hold) {
        a->held+=n;
        if(a->held==XF_HOLD_MAX)s->starved=2;
        return n;
    }
    s->starved=0;
    if(both)xf_audio_heard(s,b,XF_COV_FADED);
    a->consumed+=n;s->read_offset=pa;
    if(fading){
        b->consumed+=n;s->mixed+=n;a->mix_rem=lo;a->mix_t=hi;
        if(b->consumed==b->published && a->consumed<a->end)s->starved=1;
    }
    uint32_t used=xf_audio_used(s);
    if(used<s->low_water)s->low_water=used;
    return n;
}
static inline void xf_audio_pause(xf_audio *s,int paused) {s->paused=paused!=0;}
/* Fence inputs first. Storage stays pinned until downstream/worker ack. */
static inline void xf_audio_cancel(xf_audio *s) {
    volatile uint32_t *gp = (volatile uint32_t *)&s->gen;
    *gp = (*gp + 1u) | 1u;
    __asm__ volatile("" ::: "memory");
    s->cancelled=1;
}
static inline int xf_audio_cancel_ack(xf_audio *s,uint32_t epoch,int worker_idle,int downstream_flushed) {
    if(!s->cancelled || epoch==s->epoch || !worker_idle || !downstream_flushed)return 0;
    xf_audio_init(s,epoch);return 1;
}
/* Pool-slot normalization marks: <=32 stock slots may be outstanding. */
typedef struct {uintptr_t pcm[32];uint32_t next;} xf_audio_marks;
static inline void xf_audio_mark(xf_audio_marks *m,uintptr_t pcm) {m->pcm[m->next++&31u]=pcm;}
static inline int xf_audio_take_mark(xf_audio_marks *m,uintptr_t pcm) {
    for(uint32_t i=0;i<32u;i++)if(m->pcm[i]==pcm && pcm){m->pcm[i]=0;return 1;}
    return 0;
}
/* Hardware headroom is a drained-session policy, never a per-track handover.
 * Bit 0 = software audio path, bit 1 = software SC with +12 hardware. */
static inline uint32_t xf_audio_session(uint32_t previous,int enabled,int requested,int sc,int drained) {
    if(!drained)return previous;
    return enabled && requested?(sc?3u:1u):0u;
}
/* Controller publishes owned selected gains by the same normalized path key
 * used for trim metadata. The producer copies a gain before its first sample;
 * later controller publications cannot modify a retained source's coefficient. */
typedef struct {uint32_t key,gain;} xf_gain_binding;
typedef struct {xf_gain_binding slots[8];uint32_t next;} xf_gain_bindings;
static inline void xf_gain_bind(xf_gain_bindings *m,uint32_t key,uint32_t gain) {
    uint32_t i;
    for(i=0;i<8u;i++)if(m->slots[i].key==key)break;
    if(i==8u)i=m->next++&7u;
    m->slots[i]=(xf_gain_binding){key,gain};
}
static inline int xf_gain_find(const xf_gain_bindings *m,uint32_t key,uint32_t *gain) {
    for(uint32_t i=0;i<8u;i++)if(m->slots[i].key==key && key){*gain=m->slots[i].gain;return 1;}
    return 0;
}
#endif
