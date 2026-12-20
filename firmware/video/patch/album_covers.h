/* Included only in the album_rows build, after the stock browse declarations. */
#include "album_reduce.h"

enum { COVER_SLOTS = 24, COVER_BYTES = 20000, COVER_EVENT = 0x536e4138 };
typedef struct {
    uint32_t lo, hi, art, album;
    /* Candidate rank dies at sort completion. Reuse it for a slot hint. */
    union { uint32_t order; volatile uint32_t slot; };
} cover_row;
typedef struct {
    uint32_t lo, hi, art, db_gen, prefs, source;
    volatile unsigned ready, pinned;
} cover_slot;
typedef struct {
    uint16_t pixels[COVER_SLOTS][COVER_PIXELS];
    uint16_t source[10000];
    cover_slot slot[COVER_SLOTS];
} cover_cache;

static cover_row cover_rows[BROWSE_MAX_ITEMS];
static uint8_t cover_compilation[BROWSE_MAX_ITEMS];
static struct {
    cover_cache *cache;
    uint8_t *db, *list;
    uint32_t *array;
    uint32_t db_gen, prefs, source, count, attempted;
    volatile uint32_t epoch, request, pending;
    int top, reverse;
    uint32_t hits, misses, draw_max, read_last, read_max, filled, failures;
    uint32_t min_free, largest, last_error, logged;
    uint32_t lookup_max, blit_max, copy_max, worst_lookup, worst_blit, worst_copy;
    uint32_t frames, frame_max, buckets[5], probe;
    uint64_t frame_sum;
} covers;

/* Nearest-rank p90 is observation 58 in each non-overlapping batch. */
static void __attribute__((noinline)) album_frame(uint32_t elapsed) {
    covers.frame_sum += elapsed;
    if (elapsed > covers.frame_max) covers.frame_max = elapsed;
    unsigned b = elapsed < 4000 ? 0 : elapsed < 8000 ? 1 :
                 elapsed < 16000 ? 2 : elapsed < 33000 ? 3 : 4;
    ++covers.buckets[b];
    if (++covers.frames != 64) return;
    unsigned rank = 58, p90 = 0;
    while (rank > covers.buckets[p90]) rank -= covers.buckets[p90++];
    TRANSITION(29, 60, covers.frames | (p90 << 8), covers.frame_sum >> 6, covers.frame_max);
    covers.frames = covers.frame_max = 0;
    covers.frame_sum = 0;
    for (unsigned i = 0; i < 5; ++i) covers.buckets[i] = 0;
}
static void cover_init(void) {
    g_alb_split_cnt = 0;
    g_albrows_sort_walk_logged = g_albrows_draw_logged = 0;
    g_alb_sort_walk_filled = g_alb_sort_walk_us = 0;
    for (unsigned i = 0; i < sizeof(covers); ++i)
        ((volatile uint8_t *)&covers)[i] = 0;
}

static uint32_t cover_source(void) {
    uint8_t *app = *(uint8_t *volatile *)0x1081da18u;
    if (!is_sdram_span(app, 32)) return 0;
    uint8_t *sdb = *(uint8_t **)(app + 28);
    return is_sdram_span(sdb, 0xd30) ? *(uint32_t *)(sdb + 0xd2c) : 0;
}

static int cover_current(void) {
    return covers.count && covers.db_gen == g_alb_db_load_gen &&
           covers.prefs == g_alb_prefs_gen && covers.source &&
           covers.source == cover_source();
}

/* Never keep TrackRec or sort scratch pointers. Only better candidates
 * incur the native in-memory DBID -> artwork ID lookup (0x9b0c8). */
static void cover_candidate(uint8_t *sdb, uint32_t index, uint8_t *tr) {
    cover_row *row = &cover_rows[index];
    /* A merged compilation takes precedence over a same-offset performer.
     * Never mix the two candidate sets. Split rows reject compilations upstream. */
    if (tr[0x15] & 2) {
        if (!cover_compilation[index]) {
            cover_compilation[index] = 1;
            row->art = 0;
            g_alb_row_artist[index] = *(uint32_t *)(tr + 0x30);
        }
    } else if (cover_compilation[index]) return;
    uint32_t order = ((uint32_t)*(uint16_t *)(tr + 0x84) << 16) | *(uint16_t *)(tr + 0x80);
    if (row->art && order >= row->order) return;
    uint32_t lo = *(uint32_t *)(tr + 0x108), hi = *(uint32_t *)(tr + 0x10c);
    if (!(lo | hi)) return;
    uint32_t art = STOCK_DB_GET_ARTID(sdb, 0, lo, hi);
    if (art) {
        row->lo = lo;
        row->hi = hi;
        row->order = order;
        row->art = art;
    }
}

static void cover_reset_row(unsigned i, uint32_t album) {
    cover_compilation[i] = 0;
    cover_rows[i].album = album;
    cover_rows[i].art = cover_rows[i].lo = cover_rows[i].hi = cover_rows[i].order = 0;
    g_alb_row_artist[i] = 0;
    g_albrows_ht_idx[i] = i;
}

/* Sample only outside paint. Reject a torn or oversized free list instead
 * of holding IRQs off across a heap traversal. */
static void cover_heap(void) {
    volatile uint32_t *heap = *(volatile uint32_t *volatile *)0x1081da00u;
    if (!is_sdram_span((void *)heap, 132)) return;
    uint32_t avail = heap[0], largest = 0, total = 0, p = heap[32];
    if (!covers.min_free || avail < covers.min_free) covers.min_free = avail;
    for (unsigned n = 0; p && n < 256; ++n) {
        if ((p & 3) || !is_sdram_span((void *)p, 8)) return;
        uint32_t header = *(volatile uint32_t *)p, size = header & 0x3ffffffc;
        if (!(header & 1) || !size || size > avail - total) return;
        total += size;
        if (size > largest) largest = size;
        p = *(volatile uint32_t *)(p + 4);
    }
    if (!p && total == avail && heap[0] == avail) covers.largest = largest;
}

enum { C_ALLOC = 1, C_TASK, C_ID, C_FORMAT, C_META, C_SIZE, C_OPEN,
       C_BOUNDS, C_SEEK, C_READ, C_STALE, C_DEST };
#define COVER_CALL(addr, ret, ...) ((ret (*)(__VA_ARGS__))(addr))

/* Native type-2 lookup. The request owns its filename independently of
 * all DB objects. Destroy every constructed object in reverse order. */
static unsigned cover_metadata(const cover_row *key, uint32_t *req) {
    uint32_t db[3], image[2], ref = 0;
    unsigned err = C_ID;
    COVER_CALL(0x18d098, void, void *, int)(db, 2);
    COVER_CALL(0x18d010, void, void *, void *, uint32_t, uint32_t)(image, db, key->lo, key->hi);
    if (!is_sdram_span((void *)image[0], 40) ||
        !COVER_CALL(0x21be34, int, void *)(image) ||
        ((uint32_t *)image[0])[2] != covers.source ||
        ((uint32_t *)image[0])[4] != key->lo || ((uint32_t *)image[0])[5] != key->hi ||
        COVER_CALL(0x21bd38, uint32_t, void *)(image) != key->art) goto out;
    err = C_FORMAT;
    if (COVER_CALL(0x21bbb4, unsigned, void *, int)(image, 0x404) != 1) goto out;
    COVER_CALL(0x21bd64, void, void *, void *, int, int, int)(&ref, image, 0x404, 0, 0);
    if (!ref) goto out;
    uint32_t *obj = COVER_CALL(0x29e0c8, uint32_t *, void *)(&ref);
    if (!is_sdram_span(obj, 12) || !is_sdram_span((void *)obj[1], 32) ||
        ((uint32_t *)obj[1])[2] != 0x404 || ((uint32_t *)obj[1])[1] != image[0] ||
        COVER_CALL(0x12ca58, unsigned, void *)(obj) != 0) goto out;
    err = C_META;
    if (COVER_CALL(0x12cac4, int, void *, void *, void *, void *)(obj, req, req+2, req+3)
        && req[1] && *(uint8_t *)req[1])
        err = req[3] == COVER_BYTES ? 0 : C_SIZE;
out:
    if (ref) COVER_CALL(0x28b324, void, void *)(&ref);
    COVER_CALL(0x21be48, void, void *)(image);
    COVER_CALL(0x18d0ec, void, void *)(db);
    return err;
}

static unsigned cover_read(const cover_row *key, uint32_t epoch, uint16_t *buf) {
    uint32_t req[14], path[2], file[21], got = 0;
    COVER_CALL(0x20540c, void, void *)(req);
    unsigned err = cover_metadata(key, req);
    if (err) goto done;
    if (epoch != covers.epoch || !cover_current()) { err = C_STALE; goto done; }
    /* All audited F1028 offsets are whole canvas multiples. */
    if (req[2] > 0x7fffffffu ||
        COVER_CALL(0x7d024, unsigned, unsigned, unsigned)(req[2], COVER_BYTES) * COVER_BYTES != req[2]) {
        err = C_BOUNDS;
        goto done;
    }
    COVER_CALL(0x224718, void, void *, void *)(path, req);
    path[0] = 0x676ad4;
    if (!path[1]) {
        COVER_CALL(0x2247bc, void, void *)(path);
        err = C_META;
        goto done;
    }
    COVER_CALL(0x226000, void, void *, void *, int, int, int, int, int)
        (file, path, 1, 0, 1024, 1, 0);
    COVER_CALL(0x2247bc, void, void *)(path);
    if (file[6] == 0xffffffffu || file[7]) err = C_OPEN;
    else if (req[2] > file[8] || file[8] - req[2] < COVER_BYTES) err = C_BOUNDS;
    else if (COVER_CALL(0x2258a4, int, void *, int, uint32_t, int, int)
             (file, 0, req[2], 0, 0)) err = C_SEEK;
    else if (STOCK_ART_READ(file, COVER_BYTES, buf, &got) || got != COVER_BYTES) err = C_READ;
    COVER_CALL(0x2260d4, void, void *)(file);
done:
    COVER_CALL(0x2247bc, void, void *)(req);
    return err;
}

static int cover_match(const cover_slot *s, const cover_row *r) {
    return s->ready && s->lo == r->lo && s->hi == r->hi && s->art == r->art &&
           s->db_gen == covers.db_gen && s->prefs == covers.prefs && s->source == covers.source;
}

static cover_row *cover_at(unsigned i) { return &cover_rows[g_albrows_ht_idx[i]]; }

/* CPU-only single writer. A reader pins before copying. No locks across
 * native calls, pixel loops, or even victim selection. */
static void cover_fill_window(uint32_t request) {
    cover_cache *c = covers.cache;
    uint32_t epoch = covers.epoch, count = covers.count;
    int top = covers.top, reverse = covers.reverse;
    /* Four 54px rows in the 216px viewport, then one leading screen.
     * Keep the remaining slots warm for reversals without more I/O. */
    enum { screen = 4, window = 2 * screen };
    unsigned protected = 0;
    for (int i = 0; i < window; ++i) {
        unsigned idx = top + (reverse ? screen - 1 - i : i);
        if (request != covers.request || !cover_current()) return;
        if (idx >= count) continue;
        for (unsigned j = 0; j < COVER_SLOTS; ++j)
            if (cover_match(&c->slot[j], cover_at(idx))) protected |= 1u << j;
    }
    for (int i = 0; i < window; ++i) {
        unsigned idx = top + (reverse ? screen - 1 - i : i);
        if (request != covers.request || !cover_current()) return;
        if (idx >= count) continue;
        cover_row key = *cover_at(idx);
        if (!key.art) continue;
        int victim = -1;
        for (unsigned j = 0; j < COVER_SLOTS; ++j) {
            cover_slot *s = &c->slot[j];
            if (cover_match(s, &key)) {
                /* A second row can share an already published identity. */
                uint32_t mask = xfade_irq_save();
                if (epoch == covers.epoch && request == covers.request)
                    cover_at(idx)->slot = j;
                xfade_irq_restore(mask);
                victim = -1;
                break;
            }
            if (!(protected & (1u << j)) && !s->pinned && (victim < 0 || !s->ready))
                victim = j;
        }
        if (victim < 0) continue;
        cover_slot *slot = &c->slot[victim];
        uint32_t t = USEC_TIMER;
        unsigned err = cover_read(&key, epoch, c->source);
        covers.read_last = USEC_TIMER - t;
        if (covers.read_last > covers.read_max) covers.read_max = covers.read_last;
        if (err) {
            covers.last_error = err;
            if ((++covers.failures & 31u) == 1)
                TRANSITION(29, 55, err, key.art, covers.failures);
            STOCK_SLEEP_MS(1);
            continue;
        }
        uint32_t mask = xfade_irq_save();
        if (slot->pinned || request != covers.request || !cover_current()) {
            xfade_irq_restore(mask);
            STOCK_SLEEP_MS(1);
            return;
        }
        if (slot->ready) --covers.filled;
        slot->ready = 0;
        xfade_irq_restore(mask);
        album_reduce(c->source, c->pixels[victim]);
        mask = xfade_irq_save();
        if (epoch != covers.epoch || !cover_current()) {
            xfade_irq_restore(mask);
            return;
        }
        slot->lo = key.lo;
        slot->hi = key.hi;
        slot->art = key.art;
        slot->db_gen = covers.db_gen;
        slot->prefs = covers.prefs;
        slot->source = covers.source;
        slot->ready = 1;
        cover_at(idx)->slot = victim;
        ++covers.filled;
        protected |= 1u << victim;
        int notify = i < screen && covers.list && !covers.pending;
        if (notify) covers.pending = epoch;
        xfade_irq_restore(mask);
        if (notify) {
            /* 151af8 stamps word 1 and 151b04 clears word 2. */
            uint32_t ev[7] = { COVER_EVENT, 0, 0, 0, 0, epoch, 0 };
            STOCK_POST_EVENT(ev, 0);
        }
        STOCK_SLEEP_MS(1);
    }
    cover_heap();
    if (request == covers.request && covers.logged && !(covers.logged & 4)) {
        covers.logged |= 4;
        TRANSITION(29, 56, covers.filled, covers.read_last, covers.read_max);
    }
}

static void cover_worker(void) {
    uint32_t seen = 0;
    for (;;) {
        uint32_t request = covers.request;
        if (seen != request && cover_current()) {
            seen = request;
            cover_fill_window(request);
        } else STOCK_SLEEP_MS(50);
    }
}

static void cover_begin(uint8_t *db) {
    covers.count = 0;
    ++covers.request;
    ++covers.epoch;
    covers.pending = 0;
    if (covers.cache) covers.last_error = 0;
    covers.list = 0;
    covers.db = db;
    covers.db_gen = g_alb_db_load_gen;
    covers.prefs = g_alb_prefs_gen;
    covers.source = cover_source();
    covers.logged = 0;
    covers.top = -1;
    covers.reverse = 0;
    g_alb_split_cnt = 0;
    g_albrows_sort_walk_logged = g_albrows_draw_logged = 0;
    g_alb_sort_walk_filled = g_alb_sort_walk_us = 0;
}

static void cover_start(void) {
    if (!g_alb_split_cnt || g_alb_split_cnt > BROWSE_MAX_ITEMS) return;
    covers.array = *(uint32_t **)(covers.db + 0xc60);
    cover_heap();
    if (!covers.attempted) {
        covers.attempted = 1;
        cover_cache *c = COVER_CALL(0x25a974, void *, unsigned)(sizeof(*c));
        if (!c) { covers.last_error = C_ALLOC; return; }
        for (unsigned i = 0; i < COVER_SLOTS; ++i)
            c->slot[i].ready = c->slot[i].pinned = 0;
        covers.cache = c;
        /* Match EventManager (0x151634), level 2 at 0xc6bb0.
         * Sleep after each read attempt so a ready UI can run. */
        if (!STOCK_CREATE_TASK("AlbumArt54", cover_worker, 0, 0x10, 16384, 0, 0)) {
            covers.last_error = C_TASK;
            covers.cache = 0;
            COVER_CALL(0x25a8f4, void, void *)(c);
            return;
        }
        cover_heap();
    }
    if (covers.cache) {
        /* Rebind warm hits before publishing count. Evicted hints are
         * harmless because paint validates the pinned slot's full key. */
        for (unsigned i = 0; i < g_alb_split_cnt; ++i) {
            cover_row *row = cover_at(i);
            unsigned j = covers.filled ? 0 : COVER_SLOTS;
            while (j < COVER_SLOTS && !cover_match(&covers.cache->slot[j], row)) ++j;
            row->slot = j;
        }
        __asm__ volatile("" ::: "memory");
        covers.count = g_alb_split_cnt;
        ++covers.request;
    }
}
#undef COVER_CALL
