/* Task 029 Mini-only telemetry. 1 = retain stock lazy tail, 2 = omit tail everywhere.
 * All list reads are under the stock lock; allocator hook already owns it.
 * F7 55 tag snapshots and resets the interval allocation witnesses. F7 52 reads.
 */
#if !defined(PATCH_LIVE_FB) || !defined(PATCH_CROSSFADE)
#error heap9_requires_live_fb_and_crossfade
#endif
#if PATCH_HEAP_DIAG9 != 1 && PATCH_HEAP_DIAG9 != 2
#error invalid_heap9_variant
#endif
typedef struct {
    uint32_t seq, tag, usec, total, largest, blocks, sum, error;
    uint32_t max_request, allocations, failures, min_after_alloc;
} heap9_event_t;
volatile struct {
    uint32_t magic, version, variant, total;
    heap9_event_t events[32];
} g_heap9;
static uint32_t heap9_max, heap9_count, heap9_fail, heap9_min;
static void heap9_walk(uint32_t *largest, uint32_t *blocks, uint32_t *sum, uint32_t *error) {
    uint32_t p = *(volatile uint32_t *)0x103cdc5cu;
    *largest = *blocks = *sum = *error = 0u;
    while (p != 0u && p != 0x103cdc58u) {
        if ((p & 3u) || p < 0x10000000u || p >= 0x12000000u || *blocks >= 65536u) {
            *error = 1u; break;
        }
        uint32_t size = *(volatile uint32_t *)p & 0x3ffffffcu;
        if (size < 12u || size > 0x12000000u-p) { *error = 2u; break; }
        if (size-4u > *largest) *largest = size-4u;
        *sum += size; ++*blocks;
        p = *(volatile uint32_t *)(p+4u);
    }
}
static void heap9_sample(uint32_t tag) {
    ((void (*)(void))0xd1308u)();
    uint32_t n = g_heap9.total + 1u;
    volatile heap9_event_t *e = &g_heap9.events[(n-1u)&31u];
    uint32_t largest, blocks, sum, error;
    heap9_walk(&largest,&blocks,&sum,&error);
    e->seq=0u; e->tag=tag; e->usec=*(volatile uint32_t *)0x60005010u;
    e->total=*(volatile uint32_t *)0x103ca028u;
    e->largest=largest; e->blocks=blocks; e->sum=sum; e->error=error;
    e->max_request=heap9_max; e->allocations=heap9_count;
    e->failures=heap9_fail; e->min_after_alloc=heap9_count ? heap9_min : largest;
    heap9_max=heap9_count=heap9_fail=0u; heap9_min=0xffffffffu;
    e->seq=n; g_heap9.magic=0x48445039u; g_heap9.version=1u;
    g_heap9.variant=PATCH_HEAP_DIAG9; g_heap9.total=n;
    ((void (*)(void))0xd135cu)();
    STOCK_CACHE_FLUSH();
}
/* Preserve displaced prologue and continue the unchanged stock implementation. */
__attribute__((naked,noinline)) static void *heap9_original(uint32_t size __attribute__((unused))) {
    __asm__ volatile("push {r4,r5,lr}\n\tldr pc, =0xd1220\n\t.ltorg\n\t");
}
void *hook_heap9_alloc(uint32_t size) {
    void *result = heap9_original(size);
    if (g_boot_inited == 0xCAFEBABEu) {
        uint32_t largest, blocks, sum, error;
        heap9_walk(&largest,&blocks,&sum,&error);
        if (size > heap9_max) heap9_max=size;
        if (!heap9_count || largest < heap9_min) heap9_min=largest;
        ++heap9_count;
        if (!result || error) ++heap9_fail;
    }
    return result;
}
