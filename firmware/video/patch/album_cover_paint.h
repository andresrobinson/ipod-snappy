/* The boot-scene list survives Back. Only UI dispatch touches the view
 * on completion. The worker never retains a view in a queued event. */
static int __attribute__((noinline)) cover_dispatch(uint32_t *ev) {
    if (!ev || ev[0] != COVER_EVENT) return 0;
    uint32_t epoch = covers.pending;
    if (!epoch || ev[5] != epoch) return 1;
    covers.pending = 0;
    uint8_t *list = covers.list;
    if (epoch && epoch == covers.epoch && cover_current() && albrows_is_albums(list) &&
        is_view_visible(list))
        ((void (*)(void *))0x21ac04)(list);
    return 1;
}

/* ARM7 requires aligned word accesses. Peel a leading halfword for
 * the destination, then use bursts when both sides are word aligned. */
typedef uint32_t cover_word __attribute__((may_alias));
static inline void cover_line(uint16_t *dst, const uint16_t *src, unsigned n) {
    if (n == COVER_SIDE && !((uintptr_t)src & 3)) {
        if (!((uintptr_t)dst & 2)) {
            __asm__ volatile(
                ".rept 3\n\t"
                "ldmia %0!, {r2-r9}\n\t"
                "stmia %1!, {r2-r9}\n\t"
                ".endr"
                : "+&r"(src), "+&r"(dst) :
                : "r2","r3","r4","r5","r6","r7","r8","r9","memory");
            __asm__ volatile("ldmia %0, {r2-r4}\n\tstmia %1, {r2-r4}"
                             : : "r"(src), "r"(dst) : "r2","r3","r4","memory");
        } else {
            /* Odd screen x. Carry the high pixel across aligned loads.
             * The two edge stores stay inside the 54-pixel span. */
            const cover_word *in = (const cover_word *)src;
            uint32_t carry = *in++;
            *dst++ = (uint16_t)carry;
            cover_word *out = (cover_word *)dst;
            for (unsigned i = 0; i < 6; ++i) {
                uint32_t a = in[0], b = in[1], c = in[2], d = in[3];
                out[0] = (carry >> 16) | (a << 16);
                out[1] = (a >> 16) | (b << 16);
                out[2] = (b >> 16) | (c << 16);
                out[3] = (c >> 16) | (d << 16);
                carry = d;
                in += 4;
                out += 4;
            }
            for (unsigned i = 0; i < 2; ++i) {
                uint32_t next = *in++;
                *out++ = (carry >> 16) | (next << 16);
                carry = next;
            }
            dst[52] = carry >> 16;
        }
        return;
    }
    if ((uintptr_t)dst & 2) {
        *dst++ = *src++;
        --n;
    }
    if (!((uintptr_t)src & 2)) {
        while (n >= 2) {
            *(cover_word *)dst = *(const cover_word *)src;
            dst += 2;
            src += 2;
            n -= 2;
        }
    } else {
        while (n >= 2) {
            *(cover_word *)dst = src[0] | ((uint32_t)src[1] << 16);
            dst += 2;
            src += 2;
            n -= 2;
        }
    }
    if (n) *dst = *src;
}

static uint32_t __attribute__((noinline)) cover_copy(const uint32_t *bm, const int32_t *area,
                                                      int x, int y, const uint16_t *src) {
    uint32_t start = USEC_TIMER;
    for (int32_t j = area[0]; j < area[2]; ++j) {
        uint16_t *dst = (uint16_t *)bm[1] + (j+y)*(bm[2] >> 1) + (x+area[1]);
        cover_line(dst, src + (j*COVER_SIDE + area[1]), area[3]-area[1]);
    }
    return USEC_TIMER - start;
}

static uint32_t cover_copy_us;
static int __attribute__((noinline)) cover_draw(uint8_t *tmpl, const int32_t *dirty, const uint16_t *src, int divider) {
    cover_copy_us = 0;
    if (!is_sdram_span(dirty, 16)) return 0;
    const int32_t *rect = (int32_t *)(tmpl + 0x58);
    int32_t top = rect[0], left = rect[1];
    if (top < -1024 || top > 1024 || left < -1024 || left > 1024) return 0;
    /* Last child leaves its own clip. Bind the current row damage to a
     * private View GC, then immediately restore the Window clip. */
    uint32_t *vt = *(uint32_t **)tmpl;
    uint8_t *owner = ((uint8_t *(*)(void *))vt[0x5c/4])(tmpl);
    if (!is_sdram_span(owner, 0xc0)) return 0;
    if ((*(uint32_t *)(owner + 0x20) & 0x07000000) != 0x07000000 &&
        !is_sdram_span(*(void **)(owner + 0xa4), 0x84)) return 0;
    int32_t *clip = (int32_t *)(owner + 0xa8), saved[4], gc[17];
    for (unsigned i = 0; i < 17; ++i) ((volatile int32_t *)gc)[i] = 0;
    for (unsigned i = 0; i < 4; ++i) saved[i] = clip[i];
    ((void (*)(void *, const void *))0x21ac60)(tmpl, dirty);
    ((void (*)(void *, void *))0x21aad0)(tmpl, gc);
    for (unsigned i = 0; i < 4; ++i) clip[i] = saved[i];
    uint32_t *bm = (uint32_t *)gc[7];
    if (!is_sdram_span(bm, 40) || bm[3] != 16 || bm[4] != 4 ||
        ((uint16_t)bm[5] & ~0x2000u) != 0x565 || bm[6] || bm[7] ||
        !bm[8] || bm[8] > 1024 || !bm[9] || bm[9] > 1024 ||
        bm[2] < bm[9]*2 || bm[2] > 4096 || ((bm[1] | bm[2]) & 1) ||
        !is_sdram_span((void *)bm[1], bm[2]*bm[8])) return 0;
    int32_t x = gc[11], y = gc[12];
    if (x < -2048 || x > 2048 || y < -2048 || y > 2048) return 0;
    int32_t area[4] = {0, 0, COVER_SIDE, 320};
    for (unsigned i = 0; i < 4; ++i) {
        int32_t origin = (i & 1) ? x : y, pos = (i & 1) ? left : top;
        int32_t bound = bm[6+i];
        if (gc[13+i] < -4096 || gc[13+i] > 4096) return 0;
        int32_t edge = gc[13+i] - origin;
        if ((i < 2) ? edge > area[i] : edge < area[i]) area[i] = edge;
        edge = bound - origin;
        if ((i < 2) ? edge > area[i] : edge < area[i]) area[i] = edge;
        int32_t limit = (i < 2 ? dirty[i] > rect[i] : dirty[i] < rect[i]) ? dirty[i] : rect[i];
        if (limit < -2048 || limit > 2048) return 0;
        edge = limit - pos;
        if ((i < 2) ? edge > area[i] : edge < area[i]) area[i] = edge;
    }
    if (area[3] <= area[1] || area[2] <= area[0]) return 1;
    /* Force the same runtime branch after native GC setup and clipping
     * in both test images, even when the build selects no pixel writes. */
    static const volatile unsigned draw = ALBUM_COVERS_DRAW;
    if (!draw) return 1;
    /* Classic paints the rule behind artwork. Stay inside the native
     * row (including its right inset, excluding the scrollbar). */
    if (divider && area[2] == COVER_SIDE) {
        uint16_t *line = (uint16_t *)bm[1] + (y+COVER_SIDE-1)*(bm[2] >> 1) + (x+area[1]);
        for (int i = area[1]; i < area[3]; ++i) *line++ = 0xdefb;
    }
    if (!src || area[1] >= COVER_SIDE) return 1;
    if (area[3] > COVER_SIDE) area[3] = COVER_SIDE;
    /* Once per boot, time one actual full copy without IRQ/FIQ. No GC,
     * trace, task call or cache lock in this interval. */
    int probe = !covers.probe && covers.hits >= 64 &&
                area[3]-area[1] == COVER_SIDE && area[2]-area[0] == COVER_SIDE;
    if (probe) {
        uint32_t mask = xfade_irq_save();
        uint32_t elapsed = cover_copy(bm, area, x, y, src);
        xfade_irq_restore(mask);
        covers.probe = 1;
        cover_copy_us = elapsed;
    } else {
        cover_copy_us = cover_copy(bm, area, x, y, src);
    }
    return 1;
}

static void cover_report(void) {
    unsigned n = covers.hits + covers.misses;
    if (!(covers.logged & 1)) {
        covers.logged |= 1;
        TRANSITION(29, 50, covers.cache, sizeof(cover_cache), covers.source);
    } else if ((n & 63) != 0 && (!covers.last_error || (covers.logged & 2))) return;
    if (covers.last_error) {
        covers.logged |= 2;
        TRANSITION(29, 53, covers.last_error, covers.failures, covers.epoch);
    }
    TRANSITION(29, 51, covers.min_free, covers.largest, covers.filled);
    TRANSITION(29, 52, covers.misses, covers.read_last, covers.read_max);
    TRANSITION(29, 54, covers.draw_max, covers.hits, covers.request);
    TRANSITION(29, 58, covers.lookup_max, covers.blit_max, covers.copy_max);
    TRANSITION(29, 59, covers.worst_lookup, covers.worst_blit, covers.worst_copy);
}

static void __attribute__((noinline)) cover_paint(uint8_t *list, uint8_t *tmpl, uint8_t *db, unsigned row, int32_t *dirty) {
    int divider = tmpl != *(uint8_t **)(list + 0xac) &&
                  *(int32_t *)(tmpl + 0x60) < *(int32_t *)(list + 0x90);
    unsigned idx = albrows_sort_row_index(db, row);
    if (idx == 0xffffffffu) {
        if (divider) cover_draw(tmpl, dirty, 0, divider);
        return;
    }
    uint32_t t = USEC_TIMER;
    if (!cover_current() || db != covers.db || idx >= covers.count ||
        covers.array != DB_ALB_ARR_PTR(db) || covers.array[idx] != cover_at(idx)->album) {
        if (divider) cover_draw(tmpl, dirty, 0, divider);
        if (!covers.last_error) covers.last_error = C_STALE;
        ++covers.misses;
        cover_report();
        return;
    }
    int delta = *(int32_t *)(tmpl + 0x58) - *(int32_t *)(list + 0x88);
    int top = (int)idx;
    if (delta >= COVER_SIDE) {
        unsigned rows = (unsigned)delta / COVER_SIDE;
        top = rows > idx ? -1 : top - (int)rows;
    }
    if (covers.list != list || covers.top != top) {
        covers.list = list;
        covers.reverse = top < covers.top;
        covers.top = top;
        ++covers.request;
    }
    cover_row *key = cover_at(idx);
    cover_cache *cache = covers.cache;
    unsigned j = key->slot;
    cover_slot *pinned = 0;
    int hit = 0;
    if (!key->art) covers.last_error = C_ID;
    else if (j < COVER_SLOTS) {
        /* One UI reader on the worker's CPU. The writer checks pinned
         * and clears ready atomically before touching pixels. Pin first,
         * then validate, so a preemption after reading j is safe. */
        pinned = &cache->slot[j];
        pinned->pinned = 1;
        __asm__ volatile("" ::: "memory");
        hit = cover_match(pinned, key) && cover_current();
    }
    uint32_t mid = USEC_TIMER;
    if ((hit || divider) && !cover_draw(tmpl, dirty, hit ? cache->pixels[j] : 0, divider))
        covers.last_error = C_DEST;
    __asm__ volatile("" ::: "memory");
    if (pinned) pinned->pinned = 0;
    uint32_t end = USEC_TIMER;
    uint32_t lookup = mid - t, blit = end - mid, copy = hit ? cover_copy_us : 0;
    if (covers.probe == 1) {
        covers.probe = 2;
        TRANSITION(29, 61, copy, covers.copy_max, blit);
    }
    if (lookup > covers.lookup_max) covers.lookup_max = lookup;
    if (blit > covers.blit_max) covers.blit_max = blit;
    if (copy > covers.copy_max) covers.copy_max = copy;
    if (end - t > covers.draw_max) {
        covers.draw_max = end - t;
        covers.worst_lookup = lookup;
        covers.worst_blit = blit;
        covers.worst_copy = copy;
    }
    if (!hit) ++covers.misses;
    else {
        ++covers.hits;
        if (!(covers.logged & 8)) {
            covers.logged |= 8;
            TRANSITION(29, 57, covers.draw_max, covers.filled, covers.misses);
        }
    }
    cover_report();
}
