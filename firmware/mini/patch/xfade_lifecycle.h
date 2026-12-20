/* TASK036 host contract, NOT an installed firmware adapter.
 * Serialize all calls. boundary/cancel must share the DMA submission fence;
 * only controller code may resolve accounting and replay owned messages.
 * No borrowed pointers, DB calls, task creation, or synchronization here. */
#ifndef XFADE_LIFECYCLE_H
#define XFADE_LIFECYCLE_H
#include <stdint.h>
#include <stddef.h>

#define XF_PRESENT_BYTES 1024u
#define XF_PRESENT_MESSAGES 8u
#define XF_PSLP 0x706c7370u
#define XF_WALP 0x706c6177u
typedef struct {
    uint32_t tag, size;
    uint8_t bytes[XF_PRESENT_BYTES];
} xf_owned_event;
typedef struct {
    uint64_t epoch, track, db_generation;
    unsigned prepared, intercepted, boundary, cancelled, committed;
    unsigned immediate, count, replay;
    uint32_t presentation_fallbacks;
    xf_owned_event events[XF_PRESENT_MESSAGES];
} xf_lifecycle;

static inline void xf_life_prepare(xf_lifecycle *x, uint64_t epoch,
                                   uint64_t track, uint64_t generation) {
    *x=(xf_lifecycle){0};
    x->epoch=epoch; x->track=track; x->db_generation=generation;
    x->prepared=1;
}
/* Payload must already be flattened and validated by an adapter that knows
 * its schema. Copying raw stock event bytes is NOT deep ownership. Unknown
 * schema, oversized event, or exhaustion switches this epoch to immediate
 * publication. Caller must drain previously held events FIRST, in order. */
static inline int xf_life_hold(xf_lifecycle *x, uint64_t epoch,
        uint32_t tag, const void *owned, size_t size, int schema_proven) {
    if (!x->prepared || epoch!=x->epoch || x->cancelled) return 0;
    if (x->immediate || !schema_proven || !owned || size>XF_PRESENT_BYTES ||
        x->count==XF_PRESENT_MESSAGES || (tag!=XF_PSLP && tag!=XF_WALP)) {
        x->immediate=1;
        if (x->presentation_fallbacks!=UINT32_MAX) x->presentation_fallbacks++;
        return 0;
    }
    xf_owned_event *e=&x->events[x->count++];
    e->tag=tag; e->size=(uint32_t)size;
    for (size_t i=0;i<size;i++) e->bytes[i]=((const uint8_t *)owned)[i];
    return 1;
}
/* Worker calls only at actual first-B submission under cancellation fence. */
static inline int xf_life_boundary(xf_lifecycle *x, uint64_t epoch) {
    if (!x->prepared || epoch!=x->epoch || x->cancelled) return 0;
    x->boundary=1; return 1;
}
/* 1 means suppress matching a22fc operation; 0 means original stock call. */
static inline int xf_life_account(xf_lifecycle *x, uint64_t epoch,
                                  uint64_t track, uint64_t generation) {
    if (!x->prepared || epoch!=x->epoch || track!=x->track ||
        generation!=x->db_generation || x->cancelled) return 0;
    x->intercepted=1; return 1;
}
/* Controller task only. Return 1 authorizes precisely one stock 47f0c call.
 * Adapter must resolve AND pin the stable track in this DB generation first.
 * Unresolved retention is a preparation failure, never a borrowed DB pointer. */
static inline int xf_life_commit(xf_lifecycle *x, uint64_t generation) {
    if (!x->prepared || x->cancelled || x->committed || !x->boundary ||
        !x->intercepted || generation!=x->db_generation) return 0;
    x->committed=1; return 1;
}
/* A submitted boundary wins over a subsequently fenced command, even if
 * controller replay has not run yet. Pause before boundary requires rebuild. */
static inline int xf_life_cancel(xf_lifecycle *x, uint64_t epoch) {
    if (!x->prepared || epoch!=x->epoch || x->boundary) return 0;
    x->cancelled=1; x->count=x->replay=0; return 1;
}
static inline const xf_owned_event *xf_life_replay(xf_lifecycle *x) {
    if (x->cancelled || (!x->boundary && !x->immediate) || x->replay==x->count)
        return NULL;
    return &x->events[x->replay++];
}
#endif
