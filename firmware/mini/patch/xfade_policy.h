/* Shared producer and renderer policy. */
#ifndef XFADE_POLICY_H
#define XFADE_POLICY_H
#include <stdint.h>
#ifndef XF_CFG_FADE_SEC /* the firmware reads Settings > Playback > Crossfade */
#define XF_CFG_FADE_SEC 2u
#endif
enum { XF_COV_FADED=1, XF_COV_GAPLESS_ALBUM_ORDER=2, XF_COV_SHORT_LT_500MS=3,
       XF_COV_FORMAT_MISMATCH=4, XF_COV_OTHER=5 };
static inline uint32_t xf_ms_frames(uint32_t rate,uint32_t ms){return (rate*ms+999u)/1000u;}
static inline uint32_t xf_fade_frames(uint32_t rate,uint32_t a_end,uint32_t b_end){
    uint32_t f=XF_CFG_FADE_SEC*rate,floor=xf_ms_frames(rate,250u);
    if(a_end/2u<f)f=a_end/2u;
    if(b_end/2u<f)f=b_end/2u;
    return f<floor?floor:f;}
static inline int xf_album_gapless_join(uint16_t cs,uint16_t ns,uint16_t cd,uint16_t nd,uint16_t ct,uint16_t nt){
    if(!cs||cs!=ns||cd!=nd)return 0;
    return ct>0u&&ct+1u==nt;}
static inline int xf_format_known(uint32_t rate,uint32_t channels) {
    return rate && channels;
}
static inline int xf_decoder_format_match(uint32_t ar,uint32_t ac,uint32_t br,uint32_t bc){
    if(!xf_format_known(ar,ac)||!xf_format_known(br,bc))return -1;
    return (ar==br&&ac==bc)?1:0;}
static inline int xf_cov_invariant_ok(uint32_t seen,uint32_t f,uint32_t g,uint32_t s,uint32_t m,uint32_t o){
    return seen==f+g+s+m+o;}
static inline uint32_t xf_b_ready_frames(void){return 1024u;}
static inline uint32_t xf_runway_frames(uint32_t rate){return rate*(XF_CFG_FADE_SEC+3u);}
/* First eight words are the XF2S coverage payload. Tickets are issued
 * by the track hook, independently of decoder admission or worker progress. */
typedef struct {
    uint32_t seen, buckets[5], fault, reason;
} xf_coverage;
typedef struct {
    uint32_t live, ticket, rate, channels, short_track, album;
} xf_history;
static inline uint32_t xf_total(volatile xf_coverage *c) {
    return c->buckets[0]+c->buckets[1]+c->buckets[2]+c->buckets[3]+c->buckets[4];
}
static inline void xf_change(volatile xf_coverage *c,xf_history *h,int on) {
    if(h->ticket)c->fault++; /* previous event never reached admission */
    h->ticket=on && h->live ? ++c->seen : 0;
    h->live=on;
}
static inline void xf_close(volatile xf_coverage *c,xf_history *h) {
    if(xf_total(c)!=c->seen && h->live)c->fault++;
    *h=(xf_history){0};
}
/* The stock queue updates the empty flag before the callback asks
 * whether to stop. A fence never stops another engine or a queued slot. */
static inline int xf_dma_stop(uintptr_t fence,uintptr_t engine,uint32_t empty) {
    return fence && fence==engine && empty;
}
#ifdef PATCH_XFADE2
static inline __attribute__((target("thumb"))) void xf_credit(volatile xf_coverage *c,uint32_t ticket,uint32_t bucket) {
#else
static inline void xf_credit(volatile xf_coverage *c,uint32_t ticket,uint32_t bucket) {
#endif
    if(bucket==XF_COV_OTHER)c->reason=1; /* B rendered without required overlap */
    c->buckets[bucket-1u]++;
    if(xf_total(c)!=ticket || ticket>c->seen)c->fault++;
}
#endif
