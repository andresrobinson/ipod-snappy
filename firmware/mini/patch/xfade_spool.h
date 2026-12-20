/* Task 028 dry spool ownership model. No scheduler, cache, DMA or heap calls.
 * The firmware adapter MUST serialize every call on one CPU, publish PCM before
 * commit, and keep peeked PCM pinned until consume/cancel acknowledgment.
 * These functions do not provide inter-core memory barriers or locks.
 * Cursors are frames, modulo 2^32; capacity must be below 2^31.
 */
#ifndef XFADE_SPOOL_H
#define XFADE_SPOOL_H
#include <stdint.h>
#define XF_SPOOL_SPANS 512u
typedef struct {
    uint64_t track, generation, source;
    uint32_t cursor, frames, offset;
} xf_span;
typedef struct {
    xf_span spans[XF_SPOOL_SPANS];
    uint32_t produced, consumed, head, tail, capacity, write_offset;
    uint32_t high_water, low_water;
    uint32_t cancel_requested, cancel_acknowledged;
    uint64_t epoch;
} xf_spool;
typedef struct {
    uint64_t epoch;
    xf_span span;
} xf_write;
static inline int xf_spool_init(xf_spool *q, uint32_t capacity, uint64_t epoch) {
    if (!capacity || capacity>=0x80000000u) return 0;
    q->produced=q->consumed=q->head=q->tail=0;
    q->write_offset=0; q->capacity=capacity; q->high_water=0; q->low_water=capacity;
    q->cancel_requested=q->cancel_acknowledged=0; q->epoch=epoch;
    return 1;
}
static inline uint32_t xf_spool_used(const xf_spool *q) {
    return q->produced-q->consumed;
}
/* A reservation is a proposal, not publication. Only one producer may write;
 * reserve does not mutate q. Splitting at arena wrap keeps copies contiguous.
 * limit is the current source's admitted runway, chosen by the adapter.
 * Descriptor exhaustion/backpressure returns 0 without dropping PCM.
 */
static inline uint32_t xf_spool_reserve(const xf_spool *q, uint64_t track,
        uint64_t generation, uint64_t source, uint32_t wanted,
        uint32_t limit, xf_write *w) {
    uint32_t used=xf_spool_used(q), admitted=0;
    if (q->cancel_requested || q->tail-q->head>=XF_SPOOL_SPANS ||
        used>q->capacity || limit>q->capacity) return 0;
    for (uint32_t i=q->head;i!=q->tail;i++) {
        const xf_span *s=&q->spans[i&(XF_SPOOL_SPANS-1u)];
        if (s->track==track && s->generation==generation) admitted+=s->frames;
    }
    if (admitted>=limit) return 0;
    uint32_t n=q->capacity-used, wrap=q->capacity-q->write_offset;
    if (n>limit-admitted) n=limit-admitted;
    if (n>wrap) n=wrap;
    if (n>wanted) n=wanted;
    w->epoch=q->epoch;
    w->span=(xf_span){track,generation,source,q->produced,n,q->write_offset};
    return n;
}
/* Caller has finished cache publication before this metadata commit.
 * Cancel and stale/duplicate reservations cannot resurrect old-generation PCM.
 */
static inline int xf_spool_commit(xf_spool *q, const xf_write *w) {
    uint32_t n=w->span.frames, used=xf_spool_used(q);
    if (q->cancel_requested || w->epoch!=q->epoch || !n ||
        w->span.cursor!=q->produced || w->span.offset!=q->write_offset || used>q->capacity ||
        n>q->capacity-used || n>q->capacity-q->write_offset ||
        q->tail-q->head>=XF_SPOOL_SPANS) return 0;
    q->spans[q->tail&(XF_SPOOL_SPANS-1u)]=w->span;
    q->produced+=n; q->tail++;
    q->write_offset+=n;
    if (q->write_offset==q->capacity) q->write_offset=0;
    used+=n;
    if (used>q->high_water) q->high_water=used;
    return 1;
}
/* No output is invented on empty/pause/cancel; a 0 result is unavailable input,
 * never a command to submit silence, repeat A, or wait in a DMA callback.
 */
static inline int xf_spool_peek(const xf_spool *q, xf_span *out) {
    if (q->cancel_requested || q->head==q->tail) return 0;
    *out=q->spans[q->head&(XF_SPOOL_SPANS-1u)];
    return 1;
}
static inline int xf_spool_consume(xf_spool *q, uint32_t frames) {
    if (q->cancel_requested || q->head==q->tail || !frames) return 0;
    xf_span *s=&q->spans[q->head&(XF_SPOOL_SPANS-1u)];
    if (frames>s->frames || s->cursor!=q->consumed) return 0;
    s->cursor+=frames; s->source+=frames; s->frames-=frames; s->offset+=frames;
    q->consumed+=frames;
    if (!s->frames) q->head++;
    uint32_t used=xf_spool_used(q);
    if (used<q->low_water) q->low_water=used;
    return 1;
}
static inline void xf_spool_cancel(xf_spool *q) {q->cancel_requested=1;}
/* Only call after producer publication, consumer copies and downstream flush
 * have all acknowledged quiescence. No storage may be reused before this call.
 * Distinct epoch required even when repeating the same track.
 */
static inline int xf_spool_cancel_ack(xf_spool *q, uint64_t next_epoch) {
    if (!q->cancel_requested || next_epoch==q->epoch) return 0;
    q->consumed=q->produced; q->head=q->tail; q->epoch=next_epoch;
    q->cancel_requested=0; q->cancel_acknowledged=1;
    return 1;
}
#endif
