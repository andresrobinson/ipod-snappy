/* Mini test image only. USB enqueues; TimerEventManager performs bounded walk.
 * No per-allocation walk, allocation, cache flush, or nested lock acquisition. */
#if !defined(PATCH_LIVE_FB) || !defined(PATCH_CROSSFADE)
#error heap10_requires_live_fb_and_crossfade
#endif
#if PATCH_HEAP_DIAG10 != 1 && PATCH_HEAP_DIAG10 != 2
#error invalid_heap10_variant
#endif
#include "heap_diag10_walk.h"
typedef struct {
    uint32_t seq, tag, usec, total, largest, blocks, sum, error, elapsed;
    uint32_t max_request, allocations, failures;
} heap10_event_t;
volatile struct {
    uint32_t magic, version, variant, total, dropped, cap, budget;
    heap10_event_t events[32];
    uint32_t padding; /* whole cache lines: no cached neighbor can overwrite */
} g_heap10 __attribute__((aligned(32)));
#define HEAP10 (*(volatile __typeof__(g_heap10) *)((uint32_t)&g_heap10 | 0x10000000u))
#include "heap_diag10_state.h"
static heap10_state_t heap10_state __attribute__((aligned(32)));
#define HEAP10_STATE ((volatile heap10_state_t *)((uint32_t)&heap10_state | 0x10000000u))
static uint32_t heap10_enter(void) {
    uint32_t irq, masked;
    __asm__ volatile("mrs %0, cpsr\norr %1, %0, #0xc0\nmsr cpsr_c, %1" : "=r"(irq), "=r"(masked) :: "memory");
    return irq;
}
static void heap10_leave(uint32_t irq) {
    __asm__ volatile("msr cpsr_c, %0" :: "r"(irq) : "memory");
}
static uint32_t heap10_stats[8] __attribute__((aligned(32)));
#define HEAP10_STATS ((volatile uint32_t *)((uint32_t)heap10_stats | 0x10000000u))
#define heap10_max HEAP10_STATS[0]
#define heap10_count HEAP10_STATS[1]
#define heap10_fail HEAP10_STATS[2]
static uint32_t heap10_read(uint32_t p) { return *(volatile uint32_t *)p; }
static uint32_t heap10_clock(void) { return heap10_read(0x60005010u); }
static void heap10_request(uint32_t tag) {
    if (!tag || tag > 11u) return;
    uint32_t irq=heap10_enter();
    if (!heap10_enqueue(HEAP10_STATE, tag)) ++HEAP10.dropped;
    heap10_leave(irq);
}
static void heap10_poll(void) {
    if (g_boot_inited != 0xCAFEBABEu) return;
    uint32_t irq=heap10_enter();
    uint32_t tag=heap10_claim(HEAP10_STATE);
    heap10_leave(irq);
    if (!tag) return;
    heap10_event_t e;
    ((void (*)(void))0xd1308u)();
    heap10_walk_t w=heap10_walk(heap10_read(0x103cdc5cu),0x103cdc58u,
                              0x10000000u,0x12000000u,heap10_read,heap10_clock);
    e.total=heap10_read(0x103ca028u);
    e.max_request=heap10_max; e.allocations=heap10_count; e.failures=heap10_fail;
    heap10_max=heap10_count=heap10_fail=0u;
    ((void (*)(void))0xd135cu)();
    e.seq=0u; e.tag=tag; e.usec=heap10_clock(); e.largest=w.largest;
    e.blocks=w.blocks; e.sum=w.sum; e.error=w.error; e.elapsed=w.elapsed;
    if (!e.error && e.sum != e.total) { e.error=5u; e.largest=0u; }
    uint32_t n=HEAP10.total+1u;
    HEAP10.events[(n-1u)&31u]=e;
    HEAP10.events[(n-1u)&31u].seq=n;
    HEAP10.magic=0x48445041u; HEAP10.version=1u;
    HEAP10.variant=PATCH_HEAP_DIAG10; HEAP10.cap=HEAP10_CAP;
    HEAP10.budget=HEAP10_BUDGET_US; HEAP10.total=n;
    /* All control/results use uncached SDRAM; never flush a stale cached alias.
     * Busy remains latched across lock waits and preemption until publication. */
    irq=heap10_enter();
    heap10_complete(HEAP10_STATE);
    heap10_leave(irq);
}
/* Existing TimerEventManager: original dispatch returns before telemetry.
 * 0xd204c originally BL 0xd2060; runs outside SCSI and allocator contexts. */
void hook_heap10_worker(uint32_t event) {
    ((void (*)(uint32_t))0xd2060u)(event);
    heap10_poll();
}
__attribute__((naked,noinline)) static void *heap10_original(uint32_t size __attribute__((unused))) {
    __asm__ volatile("push {r4,r5,lr}\n\tldr pc, =0xd1220\n\t.ltorg\n\t");
}
void *hook_heap10_alloc(uint32_t size) {
    void *result=heap10_original(size);
    if (g_boot_inited==0xCAFEBABEu) {
        if (size>heap10_max) heap10_max=size;
        ++heap10_count; if (!result) ++heap10_fail;
    }
    return result;
}
