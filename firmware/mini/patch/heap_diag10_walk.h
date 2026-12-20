/* Shared by firmware and host tests. Caller owns heap lock throughout. */
#ifndef HEAP_DIAG10_WALK_H
#define HEAP_DIAG10_WALK_H
#include <stdint.h>
#define HEAP10_CAP 128u
#define HEAP10_BUDGET_US 250u
typedef struct { uint32_t largest, blocks, sum, error, elapsed; } heap10_walk_t;
typedef uint32_t (*heap10_read_t)(uint32_t);
typedef uint32_t (*heap10_clock_t)(void);
static heap10_walk_t heap10_walk(uint32_t p, uint32_t sentinel,
                                uint32_t low, uint32_t high,
                                heap10_read_t read32, heap10_clock_t clock_us) {
    heap10_walk_t r = {0,0,0,0,0};
    uint32_t start = clock_us();
    while (p && p != sentinel) {
        if (r.blocks >= HEAP10_CAP) { r.error=1u; break; }
        if ((uint32_t)(clock_us()-start) >= HEAP10_BUDGET_US) { r.error=2u; break; }
        if ((p & 3u) || p < low || high < 8u || p > high-8u) { r.error=3u; break; }
        uint32_t size = read32(p) & 0x3ffffffcu;
        if (size < 12u || size > high-p) { r.error=4u; break; }
        if (size-4u > r.largest) r.largest=size-4u;
        r.sum += size; ++r.blocks;
        p=read32(p+4u);
    }
    r.elapsed=clock_us()-start;
    /* Partial walks must never be mistaken for usable headroom. */
    if (r.error) r.largest=0u;
    return r;
}
#endif
