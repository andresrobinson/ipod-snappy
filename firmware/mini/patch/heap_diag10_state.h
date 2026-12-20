/* Caller serializes CPU task/interrupt access; storage must be uncached.
 * COP never accesses this state. Busy includes the whole publication interval. */
typedef struct { uint32_t pending, busy, padding[6]; } heap10_state_t;
static int heap10_enqueue(volatile heap10_state_t *s, uint32_t tag) {
    if (s->pending || s->busy) return 0;
    s->pending=tag;
    return 1;
}
static uint32_t heap10_claim(volatile heap10_state_t *s) {
    if (s->busy || !s->pending) return 0;
    uint32_t tag=s->pending;
    s->busy=1;
    s->pending=0;
    return tag;
}
static void heap10_complete(volatile heap10_state_t *s) { s->busy=0; }
