#include <stdint.h>

/*
 * Classic 7G v2.0.4/v2.0.5 Album-Artist Browse + Artist->Albums by Year + Unified Collation
 *
 * Keeps TrackRecord (0x120 bytes) and tr+0x2C (track artist) 100% untouched.
 * Side tables live in reserved high DRAM (0x0BF90000..0x0BFEFFFF, excluded
 * from RetailOS heap by HEAP_LIMIT_VA) and are cleared on every ReadTrackList:
 *   0x0BF90000..0x0BF900FF : aa_diag_t
 *   0x0BFA0000..0x0BFDFFFF : aa_track_ht[32768]  (256 KB: tr_ptr -> aa_id)
 *   0x0BFE0000..0x0BFE3FFF : aa_artist_ht[2048]  ( 16 KB: aa_id  -> disp_aa_id)
 *   0x0BFE4000..0x0BFE7FFF : aa_album_ht[2048]   ( 16 KB: alb_id -> min_nonzero_year)
 *
 * Per direct user decisions (2026-12-04):
 * 1. Top-level Artists = distinct albumartist (MHOD 22), fallback to track artist if empty.
 *    Ignore sort_* tags (MHOD 28 is NOT parsed).
 * 2. Artist -> Albums ordered by year (oldest first; ties & missing years by album name).
 * 3. Unified collation on Artists, Albums, Songs:
 *    - case-insensitive, Latin accents fold to base letter (Ö -> O)
 *    - leading punctuation/symbols ignored ('(III)' -> I, '† (Anniv...)' -> A; '†' alone -> after Z)
 *    - leading 'The ' skipped as stock
 *    - Japanese & other non-Latin scripts in one block after Z, in stock order within it.
 */

#define AA_DIAG_ADDR       0x0BF90000u
#define AA_TRACK_HT_ADDR   0x0BFA0000u  /* 32768 * 8 B = 256 KB */
#define AA_ARTIST_HT_ADDR  0x0BFE0000u  /*  2048 * 8 B =  16 KB */
#define AA_ALBUM_HT_ADDR   0x0BFE4000u  /*  2048 * 8 B =  16 KB */
#define AA_RECENT_HT_ADDR  0x0BFE8000u  /*  2048 * 16 B = 32 KB (0x0BFE8000..0x0BFEFFFF) */
#define RECENT_ACTIVE_ADDR 0x0BF800F8u  /* Shared flag set by push_screen_hook for Recently Added */
#define RECENT_TOP_N       15u

#define AA_TRACK_HT_SIZE   32768u
#define AA_TRACK_HT_MASK   (AA_TRACK_HT_SIZE - 1u)
#define AA_ARTIST_HT_SIZE  2048u
#define AA_ARTIST_HT_MASK  (AA_ARTIST_HT_SIZE - 1u)
#define AA_ALBUM_HT_SIZE   2048u
#define AA_ALBUM_HT_MASK   (AA_ALBUM_HT_SIZE - 1u)
#define AA_RECENT_HT_SIZE  2048u
#define AA_RECENT_HT_MASK  (AA_RECENT_HT_SIZE - 1u)

#define AA_MAGIC           0x41414233u  /* 'AAB3' */

/* RetailOS 2.0.4/2.0.5 verified functions */
/* Shared ARM-mode interworking bridges @ 0x0BF80B2C (0..4 args) and 0x0BF80B4C (5..8 args)
 * for ALL RetailOS calls from Thumb (enforced by build-time Thumb interworking gate). */
#define OS_CALL1(fn,a)           (((uint32_t (*)(uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a)))
#define OS_CALL2(fn,a,b)         (((uint32_t (*)(uint32_t,uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a),(uint32_t)(b)))
#define OS_CALL3(fn,a,b,c)       (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c)))
#define OS_CALL4(fn,a,b,c,d)     (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d)))
#define OS_CALL5(fn,a,b,c,d,e)   (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B4Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d),(uint32_t)(e)))

#define FN_POOL_GET_PTRLEN(a,b,c,d)      ((int)OS_CALL4(0x080934F8u, (a), (b), (c), (d)))
#define FN_POOL_GET_PTRLEN_LOCK(a,b,c,d) ((int)OS_CALL4(0x080CBF78u, (a), (b), (c), (d)))
#define FN_POOL_GET_COPY(a,b,c)          ((void)OS_CALL3(0x080B29E4u, (a), (b), (c)))
#define FN_POOL_LOCK(a)                  ((void)OS_CALL1(0x08083294u, (a)))
#define FN_POOL_UNLOCK(a)                ((void)OS_CALL1(0x0809486Cu, (a)))
#define FN_POOL_INTERN(a,b,c)            ((void)OS_CALL3(0x080B3944u, (a), (b), (c)))
#define FN_STRIP_ARTICLE(a,b,c,d)        ((void)OS_CALL4(0x08039A70u, (a), (b), (c), (d)))
#define FN_GET_DISP_ART(a,b,c)           ((int)OS_CALL3(0x0804A9F0u, (a), (b), (c)))
#define FN_GET_ART_PTRLEN(a,b,c)         ((int)OS_CALL3(0x0804A854u, (a), (b), (c)))
#define FN_TRACKOBJ_GETART(a,b)          ((void)OS_CALL2(0x08298F3Cu, (a), (b)))
#define FN_STR_SET_UTF16(a,b,c)          ((void)OS_CALL3(0x0826B6D0u, (a), (b), (c)))
#define FN_STOCK_COLLATE(a,b,c,d,e)      ((int)OS_CALL5(0x0803A574u, (a), (b), (c), (d), (e)))
#define FN_BUILD_CAT_LIST(a,b,c,d,e)     ((int)OS_CALL5(0x08081FECu, (a), (b), (c), (d), (e)))
#define FN_MALLOC(sz)                    ((void *)OS_CALL1(0x080522FCu, (sz)))
#define FN_ALB_VEC_PUSH(a,b)             ((void)OS_CALL2(0x083D6FCCu, (a), (b)))
#define FN_ART_VEC_INSERT_AUX(a,b,c)     ((void)OS_CALL3(0x083D5248u, (a), (b), (c)))
#define DB_MGR_SINGLETON        (*(uint8_t *volatile *)0x089CA674u)

#define CAT_CACHE_ADDR          0x0BF68000u  /* 96 KB reserved DRAM (0x0BF68000..0x0BF7FFFF, above 31 KB PC profiler) */
#define CAT_MAX_ALBUMS          800u
#define CAT_MAX_RECENT          16u
#define CAT_MAX_ARTISTS         440u

typedef struct {
    uint32_t magic;            /* +0x00: 'AAB3' */
    uint32_t reload_count;     /* +0x04 */
    uint32_t mhit_count;       /* +0x08 */
    uint32_t mhod22_seen;      /* +0x0C */
    uint32_t mhod22_nonempty;  /* +0x10 */
    uint32_t track_ht_used;    /* +0x14 */
    uint32_t track_ht_overflow;/* +0x18 */
    uint32_t artist_ht_used;   /* +0x1C */
    uint32_t artist_ht_overflow;/* +0x20 */
    uint32_t disp_aa_created;  /* +0x24 */
    uint32_t cur_aa_id;        /* +0x28: transient per-mhit MHOD 22 ID */
    uint32_t album_ht_used;    /* +0x2C */
    uint32_t artist_alb_sorts; /* +0x30 */
    uint32_t recent_ht_used;   /* +0x34 */
    uint32_t recent_alb_sorts; /* +0x38 */
} aa_diag_t;

typedef struct {
    uint32_t tr_ptr;
    uint32_t aa_id;
} aa_track_slot_t;

typedef struct {
    uint32_t aa_id;
    uint32_t disp_aa_id;
} aa_artist_slot_t;

typedef struct {
    uint32_t alb_id;
    uint32_t min_year;         /* 0 = unset/missing, else smallest non-zero year */
} aa_album_slot_t;

typedef struct {
    uint32_t alb_id;           /* 0 = empty slot */
    uint32_t akey;             /* 0 if compilation, else eff_aa_id */
    uint32_t max_time_added;   /* max TrackRecord+0x58 across tracks in album */
    uint32_t pad;
} aa_recent_slot_t;

typedef struct {
    uint32_t w[6];             /* 24-byte AlbumEntry (w[0] = album_id) */
} album_entry_t;

typedef struct {
    uint16_t len;
    uint16_t chars[256];
} utf16_buf_t;

#define AA_DIAG       ((volatile aa_diag_t *)AA_DIAG_ADDR)
#define AA_TRACK_HT   ((aa_track_slot_t *)AA_TRACK_HT_ADDR)
#define AA_ARTIST_HT  ((aa_artist_slot_t *)AA_ARTIST_HT_ADDR)
#define AA_ALBUM_HT   ((aa_album_slot_t *)AA_ALBUM_HT_ADDR)
#define AA_RECENT_HT  ((aa_recent_slot_t *)AA_RECENT_HT_ADDR)

static inline int is_sdram_ptr(const void *p) {
    uint32_t a = (uint32_t)p;
    return (a - 0x08000000u) < 0x04000000u;
}

static inline uint32_t hash_ptr(uint32_t v) {
    return ((v >> 4) * 2654435761u) >> 17;
}

static inline uint32_t hash_id(uint32_t v) {
    return (v * 2654435761u) >> 21;
}

/* Forward declarations for entry vector */
void     wrap_rtl_start(void);
void     wrap_mhit_start(void);
void     wrap_mhod22(void);
void     wrap_mhit_done(void);
void     wrap_skip_mhod52(void);
void     wrap_skip_mhod53(void);
int      aa_sort_ptrlen(const uint8_t *tr, const uint16_t **out_ptr, uint32_t *out_len);
int      aa_eff_ptrlen(const uint8_t *tr, const uint16_t **out_ptr, uint32_t *out_len);
void     wrap_eff_r8_r1(void);
void     wrap_eff_r4_r0(void);
void     wrap_eff_r4_r1(void);
void     wrap_disp_r4_r0(void);
void     aa_trackobj_get_aa(void *track_obj, void *out_str);
int      aa_collate_4arg(const uint16_t *p1, uint32_t l1, const uint16_t *p2, uint32_t l2);
int      aa_collate_5arg(uint32_t flags, const uint16_t *p1, uint32_t l1, const uint16_t *p2, uint32_t l2);
int      aa_build_albums_hook(uint8_t *query, uint32_t a1, uint32_t cat, uint32_t a3, void *cb);

void     aa_reset_tables(void);
void     aa_on_mhit_done(uint8_t *tr, uint8_t *tdat);
uint32_t aa_get_eff_id(const uint8_t *tr);
uint32_t aa_get_disp_id(const uint8_t *tr);
void     cf_calc_window_hook(void *policy);

/* Fixed entry vector at 0x0BF83000 (16 targets) */
__attribute__((naked, target("arm"), section(".text.entry")))
void aa_entry_vector(void) {
    __asm__ volatile(
        "b wrap_rtl_start\n"       /* +0x00 (0x0BF83000) */
        "b wrap_mhit_start\n"      /* +0x04 (0x0BF83004) */
        "b wrap_mhod22\n"          /* +0x08 (0x0BF83008) */
        "b wrap_mhit_done\n"       /* +0x0C (0x0BF8300C) */
        "b wrap_skip_mhod52\n"     /* +0x10 (0x0BF83010) */
        "b wrap_skip_mhod53\n"     /* +0x14 (0x0BF83014) */
        "b aa_sort_ptrlen\n"       /* +0x18 (0x0BF83018) */
        "b aa_eff_ptrlen\n"        /* +0x1C (0x0BF8301C) */
        "b wrap_eff_r8_r1\n"       /* +0x20 (0x0BF83020) */
        "b wrap_eff_r4_r0\n"       /* +0x24 (0x0BF83024) */
        "b wrap_eff_r4_r1\n"       /* +0x28 (0x0BF83028) */
        "b wrap_disp_r4_r0\n"      /* +0x2C (0x0BF8302C) */
        "b aa_trackobj_get_aa\n"   /* +0x30 (0x0BF83030) */
        "b aa_collate_4arg\n"      /* +0x34 (0x0BF83034) */
        "b aa_collate_5arg\n"      /* +0x38 (0x0BF82CD8) */
        "b aa_build_albums_hook\n" /* +0x3C (0x0BF82CDC) */
        "b ui_reorder_main_menu\n" /* +0x40 (0x0BF82CE0) */
        "b ui_switch_layout_hook\n"/* +0x44 (0x0BF82CE4) */
        "b aa_build_artists_hook\n"/* +0x48 (0x0BF82CE8) */
        "b cf_calc_window_hook\n"  /* +0x4C (0x0BF82CEC) */
    );
}

__attribute__((naked, target("arm")))
void wrap_rtl_start(void) {
    __asm__ volatile(
        "push {r0, r1, r2, r3, ip, lr}\n"
        "bl aa_reset_tables\n"
        "pop {r0, r1, r2, r3, ip, lr}\n"
        "ldr pc, =0x080979CC\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_mhit_start(void) {
    __asm__ volatile(
        "ldr ip, =0x0BF90028\n"
        "mov r2, #0\n"
        "str r2, [ip, #0]\n"
        "ldr pc, =0x08068F64\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_mhod22(void) {
    __asm__ volatile(
        "ldr ip, =0x0BF9000C\n"
        "ldr r1, [ip]\n"
        "add r1, r1, #1\n"
        "str r1, [ip]\n"
        "ldr r1, =0x0BF90028\n"
        "mov r2, #1\n"
        "mov r3, #1\n"
        "stm sp, {r1, r2, r3}\n"
        "add r3, r6, #0x118\n"
        "mov r2, sl\n"
        "mov r1, #1\n"
        "mov r0, r7\n"
        "ldr ip, =0x080CDE3C\n"
        "blx ip\n"
        "ldr pc, =0x0808B084\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_mhit_done(void) {
    __asm__ volatile(
        "push {r1, r2, r3, r4, ip, lr}\n"
        "mov r0, r4\n"
        "mov r1, r6\n"
        "bl aa_on_mhit_done\n"
        "pop {r1, r2, r3, r4, ip, lr}\n"
        "ldr r0, [r4, #0xBC]\n"
        "bx lr\n"
    );
}

/* Skip pre-sorted MHOD 52 for Title(5), Album(6), Artist(7) so unified collation applies to all three */
__attribute__((naked, target("arm")))
void wrap_skip_mhod52(void) {
    __asm__ volatile(
        "cmp r7, #5\n"
        "cmpne r7, #6\n"
        "cmpne r7, #7\n"
        "moveq r7, #0\n"
        "cmp r7, #0\n"
        "bx lr\n"
    );
}

/* Skip MHOD 53 jump table for Title(5), Album(6), Artist(7) (falls back cleanly to live names) */
__attribute__((naked, target("arm")))
void wrap_skip_mhod53(void) {
    __asm__ volatile(
        "push {r4, r5, ip, lr}\n"
        "mov r4, r1\n"
        "ldr ip, =0x080CBA70\n"
        "blx ip\n"
        "mov r5, r0\n"
        "cmp r5, #5\n"
        "cmpne r5, #6\n"
        "cmpne r5, #7\n"
        "bne 1f\n"
        "cmp r4, #0\n"
        "movne r0, r4\n"
        "ldrne ip, =0x08052198\n"
        "blxne ip\n"
        "mov r0, r5\n"
        "mov r1, #0\n"
        "pop {r4, r5, ip, pc}\n"
        "1:\n"
        "mov r0, r5\n"
        "mov r1, r4\n"
        "pop {r4, r5, ip, pc}\n"
        ".ltorg\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_eff_r8_r1(void) {
    __asm__ volatile(
        "push {r0, r2, r3, ip, lr}\n"
        "mrs r2, cpsr\n"
        "push {r2}\n"
        "mov r0, r8\n"
        "bl aa_get_eff_id\n"
        "mov r1, r0\n"
        "pop {r2}\n"
        "msr cpsr_f, r2\n"
        "pop {r0, r2, r3, ip, pc}\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_eff_r4_r0(void) {
    __asm__ volatile(
        "push {r1, r2, r3, ip, lr}\n"
        "mrs r2, cpsr\n"
        "push {r2}\n"
        "mov r0, r4\n"
        "bl aa_get_eff_id\n"
        "pop {r2}\n"
        "msr cpsr_f, r2\n"
        "pop {r1, r2, r3, ip, pc}\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_eff_r4_r1(void) {
    __asm__ volatile(
        "push {r0, r2, r3, ip, lr}\n"
        "mrs r2, cpsr\n"
        "push {r2}\n"
        "mov r0, r4\n"
        "bl aa_get_eff_id\n"
        "mov r1, r0\n"
        "pop {r2}\n"
        "msr cpsr_f, r2\n"
        "pop {r0, r2, r3, ip, pc}\n"
    );
}

__attribute__((naked, target("arm")))
void wrap_disp_r4_r0(void) {
    __asm__ volatile(
        "push {r1, r2, r3, ip, lr}\n"
        "mrs r2, cpsr\n"
        "push {r2}\n"
        "mov r0, r4\n"
        "bl aa_get_disp_id\n"
        "pop {r2}\n"
        "msr cpsr_f, r2\n"
        "pop {r1, r2, r3, ip, pc}\n"
    );
}

static void zero_words(uint32_t *p, uint32_t count) {
    for (uint32_t i = 0; i < count; i++)
        p[i] = 0u;
}

typedef struct {
    uint32_t valid;
    uint32_t reload_gen;
    uint32_t q_hash_lo;
    uint32_t q_hash_hi;
    uint32_t count;
    uint32_t pad;
    album_entry_t entries[CAT_MAX_ALBUMS];
} cat_alb_slot_t;

typedef struct {
    uint32_t valid;
    uint32_t reload_gen;
    uint32_t q_hash_lo;
    uint32_t q_hash_hi;
    uint32_t count;
    uint32_t pad;
    album_entry_t entries[CAT_MAX_RECENT];
} cat_rec_slot_t;

typedef struct {
    uint32_t valid;
    uint32_t reload_gen;
    uint32_t q_hash_lo;
    uint32_t q_hash_hi;
    uint32_t count;
    uint32_t pad;
    uint32_t ids[CAT_MAX_ARTISTS];
    uint32_t w0[CAT_MAX_ARTISTS];
    uint32_t w1[CAT_MAX_ARTISTS];
    uint8_t  sub40[CAT_MAX_ARTISTS][40];
} cat_art_slot_t;

typedef struct {
    cat_alb_slot_t alb[3];  /* 3-slot hash-keyed cache: Albums (sort=0) + Cover Flow (2 queries) */
    uint32_t       alb_rr;  /* round-robin victim index 0..2 */
    cat_rec_slot_t rec;     /* Recently Added (top 15) */
    cat_art_slot_t art;     /* Music > Artists */
} cat_cache_t;

_Static_assert(sizeof(cat_cache_t) <= 0x18000u, "cat_cache_t exceeds 96 KB (0x0BF68000..0x0BF7FFFF)");

#define CAT_CACHE ((cat_cache_t *)CAT_CACHE_ADDR)

static void hash_query_cfg(const uint8_t *q, uint32_t cat, uint32_t extra, uint32_t *out_lo, uint32_t *out_hi) {
    uint32_t h1 = 0x811C9DC5u ^ cat;
    uint32_t h2 = 0x9E3779B9u ^ extra;
    const uint32_t *w = (const uint32_t *)q;
    for (uint32_t i = 0u; i < (0xE3Cu / 4u); i++) {
        uint32_t v = w[i];
        h1 = (h1 ^ v) * 0x01000193u;
        h2 = ((h2 << 5) | (h2 >> 27)) ^ (v + i);
    }
    *out_lo = h1;
    *out_hi = h2;
}

static int cat_alb_restore(uint8_t *query, const album_entry_t *entries, uint32_t count) {
    uint32_t *id_arr = (uint32_t *)FN_MALLOC(count * 4u);
    if (!is_sdram_ptr(id_arr))
        return -1;
    for (uint32_t i = 0u; i < count; i++) {
        id_arr[i] = entries[i].w[0];
        FN_ALB_VEC_PUSH(query + 0xEB0u, &entries[i]);
    }
    *(uint32_t **)(query + 0xE7Cu) = id_arr;
    *(uint32_t *)(query + 0xE80u) = 0u;
    *(uint32_t *)(query + 0xE84u) = 0u;
    *(uint32_t *)(query + 0xE88u) = count;
    return 0;
}

static int query_is_unfiltered(const uint8_t *q) {
    /* All 7 inline UTF-16 string filters (0x02C..0xC2C, stride 0x200) must be empty */
    for (uint32_t off = 0x02Cu; off <= 0xC2Cu; off += 0x200u)
        if (*(const uint16_t *)(q + off) != 0u) return 0;
    /* Do not cache when Music > Liked filter is active */
    if (*(const volatile uint32_t *)0x0BF800E8u != 0u) return 0;
    return 1;
}

void aa_reset_tables(void) {
    volatile aa_diag_t *d = AA_DIAG;
    uint32_t reloads = (d->magic == AA_MAGIC) ? (d->reload_count + 1u) : 1u;
#ifdef ENABLE_CAT_CACHE
    CAT_CACHE->alb[0].valid = 0u;
    CAT_CACHE->alb[1].valid = 0u;
    CAT_CACHE->alb[2].valid = 0u;
    CAT_CACHE->alb_rr = 0u;
    CAT_CACHE->rec.valid = 0u;
    CAT_CACHE->art.valid = 0u;
#endif
    d->magic = AA_MAGIC;
    d->reload_count = reloads;
    d->mhit_count = 0u;
    d->mhod22_seen = 0u;
    d->mhod22_nonempty = 0u;
    d->track_ht_used = 0u;
    d->track_ht_overflow = 0u;
    d->artist_ht_used = 0u;
    d->artist_ht_overflow = 0u;
    d->disp_aa_created = 0u;
    d->cur_aa_id = 0u;
    d->album_ht_used = 0u;
    d->artist_alb_sorts = 0u;
    d->recent_ht_used = 0u;
    d->recent_alb_sorts = 0u;

    zero_words((uint32_t *)AA_TRACK_HT_ADDR, (AA_TRACK_HT_SIZE * sizeof(aa_track_slot_t)) / 4u);
    zero_words((uint32_t *)AA_ARTIST_HT_ADDR, (AA_ARTIST_HT_SIZE * sizeof(aa_artist_slot_t)) / 4u);
    zero_words((uint32_t *)AA_ALBUM_HT_ADDR, (AA_ALBUM_HT_SIZE * sizeof(aa_album_slot_t)) / 4u);
    zero_words((uint32_t *)AA_RECENT_HT_ADDR, (AA_RECENT_HT_SIZE * sizeof(aa_recent_slot_t)) / 4u);
}

static uint32_t track_ht_get(const uint8_t *tr) {
    if (AA_DIAG->magic != AA_MAGIC)
        return 0u;
    uint32_t key = (uint32_t)tr;
    if (key == 0u)
        return 0u;
    aa_track_slot_t *ht = AA_TRACK_HT;
    uint32_t idx = hash_ptr(key) & AA_TRACK_HT_MASK;
    for (uint32_t probe = 0; probe < 256u; probe++) {
        uint32_t k = ht[idx].tr_ptr;
        if (k == key)
            return ht[idx].aa_id;
        if (k == 0u)
            return 0u;
        idx = (idx + 1u) & AA_TRACK_HT_MASK;
    }
    return 0u;
}

static void track_ht_put(const uint8_t *tr, uint32_t aa_id) {
    uint32_t key = (uint32_t)tr;
    if (key == 0u || aa_id == 0u)
        return;
    aa_track_slot_t *ht = AA_TRACK_HT;
    uint32_t idx = hash_ptr(key) & AA_TRACK_HT_MASK;
    for (uint32_t probe = 0; probe < 256u; probe++) {
        uint32_t k = ht[idx].tr_ptr;
        if (k == 0u) {
            ht[idx].tr_ptr = key;
            ht[idx].aa_id = aa_id;
            AA_DIAG->track_ht_used++;
            return;
        }
        if (k == key) {
            ht[idx].aa_id = aa_id;
            return;
        }
        idx = (idx + 1u) & AA_TRACK_HT_MASK;
    }
    AA_DIAG->track_ht_overflow++;
}

static aa_artist_slot_t *artist_ht_find(uint32_t aa_id) {
    if (AA_DIAG->magic != AA_MAGIC || aa_id == 0u)
        return (aa_artist_slot_t *)0;
    aa_artist_slot_t *ht = AA_ARTIST_HT;
    uint32_t idx = hash_id(aa_id) & AA_ARTIST_HT_MASK;
    for (uint32_t probe = 0; probe < 128u; probe++) {
        uint32_t k = ht[idx].aa_id;
        if (k == aa_id)
            return &ht[idx];
        if (k == 0u)
            return (aa_artist_slot_t *)0;
        idx = (idx + 1u) & AA_ARTIST_HT_MASK;
    }
    return (aa_artist_slot_t *)0;
}

static void album_ht_record_year(uint32_t alb_id, uint16_t yr) {
    if (alb_id == 0u || yr == 0u)
        return;
    aa_album_slot_t *ht = AA_ALBUM_HT;
    uint32_t idx = hash_id(alb_id) & AA_ALBUM_HT_MASK;
    for (uint32_t probe = 0; probe < 128u; probe++) {
        uint32_t k = ht[idx].alb_id;
        if (k == alb_id) {
            if (yr < ht[idx].min_year)
                ht[idx].min_year = yr;
            return;
        }
        if (k == 0u) {
            ht[idx].alb_id = alb_id;
            ht[idx].min_year = yr;
            AA_DIAG->album_ht_used++;
            return;
        }
        idx = (idx + 1u) & AA_ALBUM_HT_MASK;
    }
}

static uint32_t album_ht_get_year(uint32_t alb_id) {
    if (AA_DIAG->magic != AA_MAGIC || alb_id == 0u)
        return 0xFFFFu;
    aa_album_slot_t *ht = AA_ALBUM_HT;
    uint32_t idx = hash_id(alb_id) & AA_ALBUM_HT_MASK;
    for (uint32_t probe = 0; probe < 128u; probe++) {
        uint32_t k = ht[idx].alb_id;
        if (k == alb_id)
            return ht[idx].min_year ? ht[idx].min_year : 0xFFFFu;
        if (k == 0u)
            return 0xFFFFu;
        idx = (idx + 1u) & AA_ALBUM_HT_MASK;
    }
    return 0xFFFFu;
}

static inline uint32_t hash_recent(uint32_t alb_id, uint32_t akey) {
    return ((alb_id ^ (akey * 0x9E3779B1u)) * 2654435761u) >> 21;
}

static void recent_ht_record(uint32_t alb_id, uint32_t akey, uint32_t time_added) {
    if (alb_id == 0u)
        return;
    aa_recent_slot_t *ht = AA_RECENT_HT;
    uint32_t idx = hash_recent(alb_id, akey) & AA_RECENT_HT_MASK;
    for (uint32_t probe = 0; probe < 128u; probe++) {
        uint32_t k = ht[idx].alb_id;
        if (k == alb_id && ht[idx].akey == akey) {
            if (time_added > ht[idx].max_time_added)
                ht[idx].max_time_added = time_added;
            return;
        }
        if (k == 0u) {
            ht[idx].alb_id = alb_id;
            ht[idx].akey = akey;
            ht[idx].max_time_added = time_added;
            AA_DIAG->recent_ht_used++;
            return;
        }
        idx = (idx + 1u) & AA_RECENT_HT_MASK;
    }
}

static uint32_t recent_ht_get(uint32_t alb_id, uint32_t akey) {
    if (AA_DIAG->magic != AA_MAGIC || alb_id == 0u)
        return 0u;
    aa_recent_slot_t *ht = AA_RECENT_HT;
    uint32_t idx = hash_recent(alb_id, akey) & AA_RECENT_HT_MASK;
    for (uint32_t probe = 0; probe < 128u; probe++) {
        uint32_t k = ht[idx].alb_id;
        if (k == alb_id && ht[idx].akey == akey)
            return ht[idx].max_time_added;
        if (k == 0u)
            return 0u;
        idx = (idx + 1u) & AA_RECENT_HT_MASK;
    }
    return 0u;
}

static uint32_t check_nonempty_str_id(uint8_t *tdat, uint32_t id) {
    if (id == 0u)
        return 0u;
    const uint16_t *ptr = (const uint16_t *)0;
    uint32_t bytes = 0u;
    FN_POOL_GET_PTRLEN_LOCK(tdat + 0x118u, id, &ptr, &bytes);
    if (!ptr || bytes < 2u)
        return 0u;
    return id;
}

static uint32_t make_disp_aa_id(uint8_t *tdat, uint32_t aa_id) {
    utf16_buf_t out_buf;
    out_buf.len = 0u;
    void *pool118 = tdat + 0x118u;
    void *sdb = *(void **)(tdat + 8u);
    if (!is_sdram_ptr(sdb))
        return 0u;

    FN_POOL_LOCK(pool118);
    const uint16_t *ptr = (const uint16_t *)0;
    uint32_t bytes = 0u;
    FN_POOL_GET_PTRLEN(pool118, aa_id, &ptr, &bytes);
    if (ptr && bytes >= 2u) {
        FN_STRIP_ARTICLE(sdb, ptr, bytes >> 1, &out_buf);
    }
    FN_POOL_UNLOCK(pool118);

    if (out_buf.len == 0u)
        return 0u;

    uint32_t disp_id = 0u;
    FN_POOL_INTERN(tdat + 0x170u, &out_buf, &disp_id);
    if (disp_id != 0u)
        AA_DIAG->disp_aa_created++;
    return disp_id;
}

static void artist_ht_ensure(uint8_t *tdat, uint32_t eff_id, uint32_t aa_id, const uint8_t *tr) {
    if (eff_id == 0u)
        return;
    aa_artist_slot_t *ht = AA_ARTIST_HT;
    uint32_t idx = hash_id(eff_id) & AA_ARTIST_HT_MASK;
    for (uint32_t probe = 0; probe < 128u; probe++) {
        uint32_t k = ht[idx].aa_id;
        if (k == eff_id)
            return;
        if (k == 0u) {
            ht[idx].aa_id = eff_id;
            if (aa_id != 0u && aa_id != *(const uint32_t *)(tr + 0x2Cu)) {
                ht[idx].disp_aa_id = make_disp_aa_id(tdat, aa_id);
            } else {
                ht[idx].disp_aa_id = *(const uint32_t *)(tr + 0x30u);
            }
            AA_DIAG->artist_ht_used++;
            return;
        }
        idx = (idx + 1u) & AA_ARTIST_HT_MASK;
    }
    AA_DIAG->artist_ht_overflow++;
}

void aa_on_mhit_done(uint8_t *tr, uint8_t *tdat) {
    volatile aa_diag_t *d = AA_DIAG;
    uint32_t raw_aa = d->cur_aa_id;
    d->cur_aa_id = 0u;
    d->mhit_count++;

    if (!is_sdram_ptr(tr) || !is_sdram_ptr(tdat))
        return;

    uint32_t aa_id = check_nonempty_str_id(tdat, raw_aa);
    if (aa_id != 0u)
        d->mhod22_nonempty++;

    uint32_t tr_art_id = *(const uint32_t *)(tr + 0x2Cu);
    uint32_t eff_id = aa_id ? aa_id : tr_art_id;

    if (aa_id != 0u && aa_id != tr_art_id) {
        track_ht_put(tr, aa_id);
    }

    artist_ht_ensure(tdat, eff_id, aa_id, tr);

    /* Record min non-zero year per album_id for Artist -> Albums chronological order (year is u16 at tr+0x7A) */
    uint32_t alb_id = *(const uint32_t *)(tr + 0x34u);
    uint16_t yr = *(const uint16_t *)(tr + 0x7Au);
    album_ht_record_year(alb_id, yr);

    /* Record max time_added (tr+0x58) per (alb_id, is_comp ? 0 : eff_id) for Main Menu > Recently Added */
    if ((*(const uint32_t *)(tr + 0xBCu) & 1u) != 0u && alb_id != 0u) {
        uint32_t is_comp = (*(const uint8_t *)(tr + 0x15u) >> 1) & 1u;
        uint32_t time_added = *(const uint32_t *)(tr + 0x58u);
        recent_ht_record(alb_id, is_comp ? 0u : eff_id, time_added);
    }
}

uint32_t aa_get_eff_id(const uint8_t *tr) {
    if (!is_sdram_ptr(tr))
        return 0u;
    uint32_t aa_id = track_ht_get(tr);
    return aa_id ? aa_id : *(const uint32_t *)(tr + 0x2Cu);
}

uint32_t aa_get_disp_id(const uint8_t *tr) {
    if (!is_sdram_ptr(tr))
        return 0u;
    uint32_t aa_id = track_ht_get(tr);
    if (aa_id == 0u)
        return *(const uint32_t *)(tr + 0x30u);
    aa_artist_slot_t *ent = artist_ht_find(aa_id);
    return ent ? ent->disp_aa_id : 0u;
}

int aa_eff_ptrlen(const uint8_t *tr, const uint16_t **out_ptr, uint32_t *out_len) {
    if (!is_sdram_ptr(tr)) {
        return FN_GET_ART_PTRLEN(tr, out_ptr, out_len);
    }
    uint32_t eff_id = aa_get_eff_id(tr);
    uint8_t *tdat = *(uint8_t *const *)tr;
    int rc = FN_POOL_GET_PTRLEN(tdat + 0x118u, eff_id, out_ptr, out_len);
    if (out_len)
        *out_len >>= 1;
    return rc;
}

int aa_sort_ptrlen(const uint8_t *tr, const uint16_t **out_ptr, uint32_t *out_len) {
    if (!is_sdram_ptr(tr)) {
        return FN_GET_DISP_ART(tr, out_ptr, out_len);
    }
    uint32_t eff_id = aa_get_eff_id(tr);
    uint8_t *tdat = *(uint8_t *const *)tr;
    aa_artist_slot_t *ent = artist_ht_find(eff_id);
    if (ent && ent->disp_aa_id != 0u) {
        uint8_t *sdb = *(uint8_t **)(tdat + 8u);
        if (is_sdram_ptr(sdb) && *(const uint8_t *)(sdb + 0xB0Fu) != 0u) {
            int rc = FN_POOL_GET_PTRLEN(tdat + 0x170u, ent->disp_aa_id, out_ptr, out_len);
            if (out_len)
                *out_len >>= 1;
            return rc;
        }
    }
    int rc = FN_POOL_GET_PTRLEN(tdat + 0x118u, eff_id, out_ptr, out_len);
    if (out_len)
        *out_len >>= 1;
    return rc;
}

void aa_trackobj_get_aa(void *track_obj, void *out_str) {
    if (!is_sdram_ptr(track_obj)) {
        FN_TRACKOBJ_GETART(track_obj, out_str);
        return;
    }
    uint32_t *vtable = *(uint32_t **)track_obj;
    if (!is_sdram_ptr(vtable) || OS_CALL1(vtable[2], track_obj) == 0u) {
        FN_TRACKOBJ_GETART(track_obj, out_str);
        return;
    }
    uint8_t *tr = *(uint8_t **)((uint8_t *)track_obj + 8u);
    if (!is_sdram_ptr(tr)) {
        FN_TRACKOBJ_GETART(track_obj, out_str);
        return;
    }
    uint32_t eff_id = aa_get_eff_id(tr);
    if (eff_id == 0u) {
        FN_TRACKOBJ_GETART(track_obj, out_str);
        return;
    }
    uint8_t *tdat = *(uint8_t *const *)tr;
    utf16_buf_t buf;
    buf.len = 0u;
    FN_POOL_GET_COPY(tdat + 0x118u, eff_id, &buf);
    FN_STR_SET_UTF16(out_str, buf.chars, buf.len);
}

/* =========================================================================
 * Unified Collation Spec (Artists, Albums, Songs)
 * ========================================================================= */

/* Latin-1 Supplement (0x00C0..0x00FF) base-letter fold table (0 = punctuation/symbol) */
static const uint8_t LATIN1_FOLD[64] = {
    'a','a','a','a','a','a','a','c','e','e','e','e','i','i','i','i', /* C0..CF */
    'd','n','o','o','o','o','o', 0 ,'o','u','u','u','u','y','t','s', /* D0..DF */
    'a','a','a','a','a','a','a','c','e','e','e','e','i','i','i','i', /* E0..EF */
    'd','n','o','o','o','o','o', 0 ,'o','u','u','u','u','y','t','y'  /* F0..FF */
};

static inline uint16_t fold_ch(uint16_t c) {
    if (c >= 'A' && c <= 'Z')
        return (uint16_t)(c + 32u);
    if (c >= 0x00C0u && c <= 0x00FFu) {
        uint8_t f = LATIN1_FOLD[c - 0x00C0u];
        return f ? (uint16_t)f : c;
    }
    return c;
}

static inline int is_latin_alnum(uint16_t f) {
    return (f >= 'a' && f <= 'z') || (f >= '0' && f <= '9');
}

static inline int is_punct_or_sym(uint16_t c) {
    if (c <= 0x002Fu) return 1;
    if (c >= 0x003Au && c <= 0x0040u) return 1;
    if (c >= 0x005Bu && c <= 0x0060u) return 1;
    if (c >= 0x007Bu && c <= 0x00BFu) return 1;
    if (c == 0x00D7u || c == 0x00F7u) return 1;
    if (c >= 0x2000u && c <= 0x27BFu) return 1; /* punctuation, quotes, dagger U+2020, symbols, ZWSP */
    if (c >= 0x3000u && c <= 0x303Fu) return 1; /* CJK punctuation */
    if (c >= 0xFE00u && c <= 0xFEFFu) return 1; /* variation selectors, BOM */
    return 0;
}

/* Advance past leading "The " (case-insensitive) and leading punctuation/symbols */
static uint32_t collate_start(const uint16_t *p, uint32_t len) {
    uint32_t i = 0u;
    /* Skip leading "The " if followed by non-empty remainder */
    if (len > 4u &&
        (p[0] == 'T' || p[0] == 't') &&
        (p[1] == 'H' || p[1] == 'h') &&
        (p[2] == 'E' || p[2] == 'e') &&
        p[3] == ' ') {
        i = 4u;
    }
    while (i < len && is_punct_or_sym(p[i]))
        i++;
    /* Also catch quoted/parenthesized "The " like '"The ...' */
    if (i > 0u && i + 4u < len &&
        (p[i] == 'T' || p[i] == 't') &&
        (p[i + 1u] == 'H' || p[i + 1u] == 'h') &&
        (p[i + 2u] == 'E' || p[i + 2u] == 'e') &&
        p[i + 3u] == ' ') {
        i += 4u;
        while (i < len && is_punct_or_sym(p[i]))
            i++;
    }
    return i;
}

int aa_collate_4arg(const uint16_t *p1, uint32_t l1, const uint16_t *p2, uint32_t l2) {
    if (!p1) l1 = 0u;
    if (!p2) l2 = 0u;

    uint32_t s1 = collate_start(p1, l1);
    uint32_t s2 = collate_start(p2, l2);

    /* Block 0: starts with Latin letter or digit; Block 1: non-Latin or symbol-only (after Z) */
    int b1 = (s1 < l1 && is_latin_alnum(fold_ch(p1[s1]))) ? 0 : 1;
    int b2 = (s2 < l2 && is_latin_alnum(fold_ch(p2[s2]))) ? 0 : 1;
    if (b1 != b2)
        return (b1 < b2) ? -1 : 1;

    if (b1 == 1) {
        /* Non-Latin / symbol-only block: stock order within block */
        int r = FN_STOCK_COLLATE(0u, p1, l1, p2, l2);
        if (r != 0)
            return r;
    } else {
        /* Block 0: case-insensitive, accent-folded comparison */
        uint32_t i1 = s1, i2 = s2;
        while (i1 < l1 && i2 < l2) {
            uint16_t c1 = p1[i1];
            uint16_t c2 = p2[i2];
            if (c1 == 0x200Bu) { i1++; continue; }
            if (c2 == 0x200Bu) { i2++; continue; }
            uint16_t f1 = fold_ch(c1);
            uint16_t f2 = fold_ch(c2);
            if (f1 != f2)
                return (f1 < f2) ? -1 : 1;
            i1++;
            i2++;
        }
        while (i1 < l1 && p1[i1] == 0x200Bu) i1++;
        while (i2 < l2 && p2[i2] == 0x200Bu) i2++;
        if (i1 < l1) return 1;
        if (i2 < l2) return -1;
    }

    /* Deterministic tie-breaker for folded-equal strings (e.g. 'III' vs 'iii' vs '(III)') */
    uint32_t m = (l1 < l2) ? l1 : l2;
    for (uint32_t i = 0; i < m; i++) {
        if (p1[i] != p2[i])
            return (p1[i] < p2[i]) ? -1 : 1;
    }
    if (l1 != l2)
        return (l1 < l2) ? -1 : 1;
    return 0;
}

int aa_collate_5arg(uint32_t flags, const uint16_t *p1, uint32_t l1, const uint16_t *p2, uint32_t l2) {
    (void)flags;
    return aa_collate_4arg(p1, l1, p2, l2);
}

/* =========================================================================
 * Artist -> Albums Chronological Sort (oldest first, ties & missing by name)
 * ========================================================================= */

static int cmp_album_entry_by_year(uint8_t *pool1c8, uint32_t id1, uint32_t id2) {
    uint32_t y1 = album_ht_get_year(id1);
    uint32_t y2 = album_ht_get_year(id2);
    if (y1 != y2)
        return (y1 < y2) ? -1 : 1;

    const uint16_t *p1 = (const uint16_t *)0, *p2 = (const uint16_t *)0;
    uint32_t b1 = 0u, b2 = 0u;
    FN_POOL_GET_PTRLEN(pool1c8, id1, &p1, &b1);
    FN_POOL_GET_PTRLEN(pool1c8, id2, &p2, &b2);
    return aa_collate_4arg(p1, b1 >> 1, p2, b2 >> 1);
}

static int cmp_album_entry_by_recent(uint8_t *pool1c8, const album_entry_t *e1, const album_entry_t *e2) {
    uint32_t k1 = (e1->w[5] & 1u) ? 0u : e1->w[1];
    uint32_t k2 = (e2->w[5] & 1u) ? 0u : e2->w[1];
    uint32_t t1 = recent_ht_get(e1->w[0], k1);
    uint32_t t2 = recent_ht_get(e2->w[0], k2);
    if (t1 != t2)
        return (t1 > t2) ? -1 : 1; /* newest first */

    const uint16_t *p1 = (const uint16_t *)0, *p2 = (const uint16_t *)0;
    uint32_t b1 = 0u, b2 = 0u;
    FN_POOL_GET_PTRLEN(pool1c8, e1->w[0], &p1, &b1);
    FN_POOL_GET_PTRLEN(pool1c8, e2->w[0], &p2, &b2);
    return aa_collate_4arg(p1, b1 >> 1, p2, b2 >> 1);
}

int aa_build_albums_hook(uint8_t *query, uint32_t a1, uint32_t cat, uint32_t a3, void *cb) {
    int was_built = (is_sdram_ptr(query) && *(const uint32_t *)(query + 0xE7Cu) != 0u);
    uint32_t recent_active = *(const volatile uint32_t *)RECENT_ACTIVE_ADDR;

    /* Fast path: warm BuildCategoryList cache for unfiltered Albums / Cover Flow / Recently Added */
#ifdef ENABLE_CAT_CACHE
    uint32_t qlo = 0u, qhi = 0u, gen = AA_DIAG->reload_count;
    int can_cache = (!was_built && is_sdram_ptr(query) && cat == 2u && query_is_unfiltered(query));
    if (can_cache) {
        uint32_t sort_art = *(const uint32_t *)(query + 0xE38u) & 1u;
        hash_query_cfg(query, cat, (recent_active ? 2u : 0u) | sort_art, &qlo, &qhi);
        if (recent_active != 0u) {
            cat_rec_slot_t *s = &CAT_CACHE->rec;
            if (s->valid && s->reload_gen == gen && s->q_hash_lo == qlo && s->q_hash_hi == qhi && s->count > 0u) {
                if (cat_alb_restore(query, s->entries, s->count) == 0)
                    return 0;
            }
        } else {
            for (uint32_t k = 0u; k < 3u; k++) {
                cat_alb_slot_t *s = &CAT_CACHE->alb[k];
                if (s->valid && s->reload_gen == gen && s->q_hash_lo == qlo && s->q_hash_hi == qhi && s->count > 0u) {
                    if (cat_alb_restore(query, s->entries, s->count) == 0)
                        return 0;
                }
            }
        }
    }
#endif

    int ret = FN_BUILD_CAT_LIST(query, a1, cat, a3, cb);
    if (ret != 0 || was_built || !is_sdram_ptr(query))
        return ret;

    int has_artist_filter = (*(const uint16_t *)(query + 0x22Cu) != 0u);

    album_entry_t *beg = *(album_entry_t **)(query + 0xEB0u);
    album_entry_t *end = *(album_entry_t **)(query + 0xEB4u);
    if (!is_sdram_ptr(beg) || !is_sdram_ptr(end) || end <= beg)
        return ret;

    uint32_t n = (uint32_t)(end - beg);
    if (recent_active != 0u && !has_artist_filter) {
        if (n > 4096u)
            return ret;
        uint8_t *db_mgr = DB_MGR_SINGLETON;
        if (!is_sdram_ptr(db_mgr))
            return ret;
        uint8_t *sdb = *(uint8_t **)(db_mgr + 0x30u);
        if (!is_sdram_ptr(sdb))
            return ret;
        uint8_t *tdat = *(uint8_t **)(sdb + 0xF60u);
        if (!is_sdram_ptr(tdat))
            return ret;

        uint32_t k = (n < RECENT_TOP_N) ? n : RECENT_TOP_N;
        uint8_t *pool1c8 = tdat + 0x1C8u;
        FN_POOL_LOCK(pool1c8);
        /* Partial selection sort: top k albums newest-first, ties by album name */
        for (uint32_t i = 0u; i < k; i++) {
            uint32_t best = i;
            for (uint32_t j = i + 1u; j < n; j++) {
                if (cmp_album_entry_by_recent(pool1c8, &beg[j], &beg[best]) < 0)
                    best = j;
            }
            if (best != i) {
                album_entry_t tmp = beg[i];
                beg[i] = beg[best];
                beg[best] = tmp;
            }
        }
        FN_POOL_UNLOCK(pool1c8);

        /* Truncate POD AlbumEntry vector to k and sync parallel id_arr */
        *(album_entry_t **)(query + 0xEB4u) = beg + k;
        uint32_t *id_arr = *(uint32_t **)(query + 0xE7Cu);
        if (is_sdram_ptr(id_arr)) {
            for (uint32_t i = 0u; i < k; i++)
                id_arr[i] = beg[i].w[0];
        }
        *(uint32_t *)(query + 0xE88u) = k;
        AA_DIAG->recent_alb_sorts++;

        /* Populate Recently Added cache slot */
#ifdef ENABLE_CAT_CACHE
        if (can_cache && *(const uint32_t *)(query + 0xE80u) == 0u && k <= CAT_MAX_RECENT) {
            cat_rec_slot_t *s = &CAT_CACHE->rec;
            s->valid = 0u;
            for (uint32_t i = 0u; i < k; i++) s->entries[i] = beg[i];
            s->count = k;
            s->q_hash_lo = qlo;
            s->q_hash_hi = qhi;
            s->reload_gen = gen;
            s->valid = 1u;
        }
#endif
        return ret;
    }

    /* Populate unfiltered Albums / Cover Flow cache slot */
    if (!has_artist_filter) {
#ifdef ENABLE_CAT_CACHE
        if (can_cache && *(const uint32_t *)(query + 0xE80u) == 0u && n <= CAT_MAX_ALBUMS) {
            uint32_t slot = 3u;
            for (uint32_t k = 0u; k < 3u; k++) {
                cat_alb_slot_t *c = &CAT_CACHE->alb[k];
                if (!c->valid || c->reload_gen != gen || (c->q_hash_lo == qlo && c->q_hash_hi == qhi)) {
                    slot = k;
                    break;
                }
            }
            if (slot >= 3u) {
                slot = CAT_CACHE->alb_rr;
                if (slot >= 3u) slot = 0u;
                CAT_CACHE->alb_rr = (slot == 2u) ? 0u : (slot + 1u);
            }
            cat_alb_slot_t *s = &CAT_CACHE->alb[slot];
            s->valid = 0u;
            for (uint32_t i = 0u; i < n; i++) s->entries[i] = beg[i];
            s->count = n;
            s->q_hash_lo = qlo;
            s->q_hash_hi = qhi;
            s->reload_gen = gen;
            s->valid = 1u;
        }
#endif
        return ret;
    }

    if (n <= 1u || n > 512u)
        return ret;

    uint8_t *db_mgr = DB_MGR_SINGLETON;
    if (!is_sdram_ptr(db_mgr))
        return ret;
    uint8_t *sdb = *(uint8_t **)(db_mgr + 0x30u);
    if (!is_sdram_ptr(sdb))
        return ret;
    uint8_t *tdat = *(uint8_t **)(sdb + 0xF60u);
    if (!is_sdram_ptr(tdat))
        return ret;

    uint8_t *pool1c8 = tdat + 0x1C8u;
    FN_POOL_LOCK(pool1c8);
    /* Stable insertion sort (n is typically 2..15) */
    for (uint32_t i = 1u; i < n; i++) {
        album_entry_t key = beg[i];
        uint32_t j = i;
        while (j > 0u && cmp_album_entry_by_year(pool1c8, key.w[0], beg[j - 1u].w[0]) < 0) {
            beg[j] = beg[j - 1u];
            j--;
        }
        beg[j] = key;
    }
    FN_POOL_UNLOCK(pool1c8);

    /* Keep parallel query+0xE7C album_id array in sync */
    uint32_t *id_arr = *(uint32_t **)(query + 0xE7Cu);
    uint32_t id_cnt = *(const uint32_t *)(query + 0xE88u);
    if (is_sdram_ptr(id_arr) && id_cnt == n) {
        for (uint32_t i = 0u; i < n; i++)
            id_arr[i] = beg[i].w[0];
    }
    AA_DIAG->artist_alb_sorts++;
    return ret;
}

/* Warm BuildCategoryList cache for Music > Artists (hooked at 0x08048FE0, cat == 4) */
int aa_build_artists_hook(uint8_t *query, uint32_t a1, uint32_t cat, uint32_t a3, void *cb) {
#ifndef ENABLE_CAT_CACHE
    return FN_BUILD_CAT_LIST(query, a1, cat, a3, cb);
#else
    int was_built = (is_sdram_ptr(query) && *(const uint32_t *)(query + 0xE4Cu) != 0u);
    uint32_t qlo = 0u, qhi = 0u, gen = AA_DIAG->reload_count;
    int can_cache = (!was_built && is_sdram_ptr(query) && cat == 4u && query_is_unfiltered(query));
    if (can_cache) {
        hash_query_cfg(query, cat, 0u, &qlo, &qhi);
        cat_art_slot_t *s = &CAT_CACHE->art;
        if (*(const uint32_t *)(query + 0xE64u) == 0u && s->valid && s->reload_gen == gen && s->q_hash_lo == qlo && s->q_hash_hi == qhi && s->count > 0u) {
            uint32_t *id_arr = (uint32_t *)FN_MALLOC(s->count * 4u);
            uint32_t *vec_buf = is_sdram_ptr(id_arr) ? (uint32_t *)FN_MALLOC(s->count * 20u) : (uint32_t *)0;
            if (is_sdram_ptr(id_arr) && is_sdram_ptr(vec_buf)) {
                for (uint32_t i = 0u; i < s->count; i++) {
                    id_arr[i] = s->ids[i];
                    uint32_t *sub = (uint32_t *)FN_MALLOC(40u);
                    if (is_sdram_ptr(sub)) {
                        const uint32_t *src40 = (const uint32_t *)s->sub40[i];
                        for (uint32_t k = 0u; k < 10u; k++) sub[k] = src40[k];
                    }
                    uint32_t *e = vec_buf + i * 5u;
                    e[0] = s->w0[i];
                    e[1] = s->w1[i];
                    e[2] = (uint32_t)sub;
                    e[3] = 0u;
                    e[4] = 0u;
                }
                uint8_t *vec_end = (uint8_t *)vec_buf + s->count * 20u;
                *(uint32_t **)(query + 0xE64u) = vec_buf;
                *(uint8_t **)(query + 0xE68u) = vec_end;
                *(uint8_t **)(query + 0xE6Cu) = vec_end;
                *(uint32_t **)(query + 0xE4Cu) = id_arr;
                *(uint32_t *)(query + 0xE50u) = 0u;
                *(uint32_t *)(query + 0xE54u) = s->count;
                return 0;
            }
        }
    }

    int ret = FN_BUILD_CAT_LIST(query, a1, cat, a3, cb);
    if (ret != 0 || !can_cache)
        return ret;

    if (*(const uint32_t *)(query + 0xE50u) == 0u) {
        uint32_t *id_arr = *(uint32_t **)(query + 0xE4Cu);
        uint32_t n = *(const uint32_t *)(query + 0xE54u);
        uint32_t *beg = *(uint32_t **)(query + 0xE64u);
        uint32_t *end = *(uint32_t **)(query + 0xE68u);
        uint32_t vn = (is_sdram_ptr(beg) && is_sdram_ptr(end) && end > beg)
                      ? ((((uint32_t)((uint8_t *)end - (uint8_t *)beg) >> 2) * 0xCCCDu) >> 18) : 0u;
        if (is_sdram_ptr(id_arr) && n > 0u && n == vn && n <= CAT_MAX_ARTISTS) {
            cat_art_slot_t *s = &CAT_CACHE->art;
            s->valid = 0u;
            for (uint32_t i = 0u; i < n; i++) {
                const uint32_t *e = beg + i * 5u;
                s->ids[i] = id_arr[i];
                s->w0[i] = e[0];
                s->w1[i] = e[1];
                const uint32_t *sub = (const uint32_t *)e[2];
                uint32_t *dst40 = (uint32_t *)s->sub40[i];
                for (uint32_t k = 0u; k < 10u; k++) dst40[k] = is_sdram_ptr(sub) ? sub[k] : 0u;
            }
            s->count = n;
            s->q_hash_lo = qlo;
            s->q_hash_hi = qhi;
            s->reload_gen = gen;
            s->valid = 1u;
        }
    }
    return ret;
#endif
}

/* Reorder CROS Main Menu table @ 0x08746018 (40 x 0xA0) once at early boot into Mini order:
 *   [0] Music (stock), [1] Shuffle Liked, [2] Recently Added, [3] Shuffle Songs,
 *   [4..35] old [1..32] (Cover Flow..Voice Memos), [36] Settings, [37..39] stock.
 * Preserves +0x2C (slot tag 0x029A0000|slot) sequentially in every slot. */
__attribute__((noinline, target("arm")))
static void aa_arm_cache_sync(void) {
    __asm__ volatile(
        "push {lr}\n"
#ifdef DIAG4
        "ldr r0, =0x0BF84820\n"
        "blx r0\n"
#endif
        "ldr r0, =0x0BF81350\n" /* ext_dcache_clean_bounded (0x10000 -> ext_swrcon_reboot) */
        "blx r0\n"
        "mov r0, #0\n"
        "mcr p15, 0, r0, c7, c10, 4\n"
        "mcr p15, 0, r0, c7, c5, 0\n"
#ifdef DIAG4
        "ldr r0, =0x0BF84824\n"
        "blx r0\n"
#endif
        "pop {pc}\n"
        ::: "r0", "cc", "memory"
    );
}

__attribute__((used)) static void ui_reorder_main_menu_c(void) {
    volatile uint32_t *done = (volatile uint32_t *)0x0BF800FCu;
    if (*done)
        return;
    *done = 1u;
    uint8_t *base = (uint8_t *)0x08746018u;
    for (int i = 32; i >= 1; i--) {
        uint32_t *src = (uint32_t *)(base + (uint32_t)i * 0xA0u);
        uint32_t *dst = (uint32_t *)(base + (uint32_t)(i + 3) * 0xA0u);
        dst[0x00u / 4u] = src[0x00u / 4u];
        dst[0x30u / 4u] = src[0x30u / 4u];
        dst[0x34u / 4u] = src[0x34u / 4u];
        dst[0x38u / 4u] = src[0x38u / 4u];
    }
    /* [1] Shuffle Liked (type=2 no chevron, vis=0 -> Prefs 0x8248 On) */
    uint32_t *e1 = (uint32_t *)(base + 1u * 0xA0u);
    e1[0] = 0x0DAD075Eu; e1[0x0C] = 2u; e1[0x0D] = 0x029ABE00u; e1[0x0E] = 0x0387u;
    /* [2] Recently Added (type=5 chevron, vis=1 always On) */
    uint32_t *e2 = (uint32_t *)(base + 2u * 0xA0u);
    e2[0] = 0x0DAD075Du; e2[0x0C] = 5u; e2[0x0D] = 0x029ABE01u; e2[0x0E] = 0x0386u;
    /* [3] Shuffle Songs (type=2 no chevron, vis=1 default On) */
    uint32_t *e3 = (uint32_t *)(base + 3u * 0xA0u);
    e3[0] = 0x0DAD0760u; e3[0x0C] = 2u; e3[0x0D] = 0x029ABE01u; e3[0x0E] = 0x0389u;
    /* [36] Settings (type=5 chevron, vis=1 default On) */
    uint32_t *e36 = (uint32_t *)(base + 36u * 0xA0u);
    e36[0] = 0x0DAD075Fu; e36[0x0C] = 5u; e36[0x0D] = 0x029ABE01u; e36[0x0E] = 0x0388u;

#ifdef ENABLE_DCACHE_FAST
    /* Step (c): In-place ARM926 D-cache clean fast-path @ 0x08039D70 (12 words; >=16 KB jumps to bounded ext_dcache_clean_bounded @ 0x0BF81350) */
    static const uint32_t dcf[12] = {
        0xE3510901u, 0x2A000006u, 0xE0801001u, 0xE3C0001Fu,
        0xE1500001u, 0x212FFF1Eu, 0xEE070F3Au, 0xE2800020u,
        0xEAFFFFFAu, 0xE51FF004u, 0x0BF81350u, 0xE12FFF1Eu,
    };
    const uint32_t *src_dc = dcf;
    __asm__ volatile("" : "+r"(src_dc));
    volatile uint32_t *dst_dc = (volatile uint32_t *)0x08039D70u;
    if (dst_dc[0] == 0xE92D4070u) {
        for (uint32_t i = 0u; i < 12u; i++) dst_dc[i] = src_dc[i];
    }
#endif
#ifndef ART_BOOST_MASK
#define ART_BOOST_MASK 0
#endif
#if (ART_BOOST_MASK != 0) || defined(ENABLE_CAT_CACHE) || defined(ENABLE_NP_MARQUEE) || 1
    static const uint32_t word_patches[][3] = {
        { 0x08108FCCu, 0xE92D4038u, 0xE12FFF1Eu }, /* No On-The-Go: LoadOTG -> bx lr */
        { 0x08108924u, 0xEBFD2491u, 0xE1A00000u }, /* No On-The-Go: skip CreateOTG_Wrapper */
        { 0x081695B4u, 0xE59D9028u, 0xE3A09000u }, /* No Genius row in Music > Playlists */
#ifdef ENABLE_NP_MARQUEE
        { 0x08823400u, 0x00000001u, 0x00000005u }, /* NowPlaying Artist marquee enable */
        { 0x08823494u, 0x00000001u, 0x00000005u }, /* NowPlaying Album marquee enable */
#endif
#if (ART_BOOST_MASK & 1)
        { 0x0813FE34u, 0xE3A03000u, 0xE3A03018u }, /* 1a: iMAImageCacheThread RTXC 126->51 */
#endif
#if (ART_BOOST_MASK & 2)
        { 0x081E6550u, 0xE3A00E19u, 0xE3A00D0Au }, /* 1b: ImageCache window 400->640 */
#endif
#if (ART_BOOST_MASK & 4)
        { 0x081C2020u, 0x00000BB8u, 0x00000078u }, /* 1c: Cover Flow init budget 3000->120 */
        { 0x081C1694u, 0xE3A06096u, 0xE3A06014u }, /* 1c: Cover Flow debounce 150->20ms */
        { 0x081C16ACu, 0x03A06F4Bu, 0x03A0601Eu }, /* 1c: Cover Flow debounce 300->30ms */
#endif
#if (ART_BOOST_MASK & 8)
        { 0x080F5928u, 0xE3A000F0u, 0xE3A00005u }, /* Legacy diagnostic: Albums memory-weight divisor 240->5 */
        { 0x08169664u, 0xE3A000F0u, 0xE3A00005u }, /* Legacy diagnostic: second Albums configuration */
#endif
#ifdef ENABLE_CAT_CACHE
        { 0x08048FE0u, 0xEB00E401u, 0xEB0E7CC0u }, /* DBQuery::BuildArtistsList -> tramp_aa_build_artists */
#endif
#ifdef ENABLE_CF_DIR_PREFETCH
        { 0x0821073Cu, 0xE92D4010u, 0xEA075EEBu }, /* ImageCachePolicy::CalcWindow_Mode0 -> tramp_cf_calc_window */
#endif
    };
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(word_patches) / sizeof(word_patches[0])); i++) {
        volatile uint32_t *p = (volatile uint32_t *)word_patches[i][0];
        if (*p == word_patches[i][1])
            *p = word_patches[i][2];
    }
#endif
#if defined(ENABLE_DCACHE_FAST) || (ART_BOOST_MASK != 0) || defined(ENABLE_CAT_CACHE) || 1
#ifdef ENABLE_NP_ART_FAST
    /* Private guard storage in reserved extension tail, outside immutable code. */
    volatile uint32_t *task114_state=(volatile uint32_t *)0x0BF85F00u;
    static const uint32_t task114_sweep_hooks[][4] = {
        {0x0813FF8Cu,0xE92D41FCu,0xE3520000u,0x0BF84B00u},
    };
    for (uint32_t k=0; k<sizeof(task114_sweep_hooks)/sizeof(task114_sweep_hooks[0]); ++k) {
        volatile uint32_t *p=(volatile uint32_t *)task114_sweep_hooks[k][0];
        if (p[0]==task114_sweep_hooks[k][1] && p[1]==task114_sweep_hooks[k][2]) {
            for (uint32_t i=0;i<4;i++) task114_state[i]=0u;
            p[0]=0xE51FF004u; p[1]=task114_sweep_hooks[k][3];
        }
    }
#endif
    aa_arm_cache_sync();
#endif
}

__attribute__((naked, target("arm")))
void ui_reorder_main_menu(void) {
    __asm__ volatile(
        "push {r0, r1, r2, r3, ip, lr}\n"
        "bl ui_reorder_main_menu_c\n"
        "pop {r0, r1, r2, r3, ip, pc}\n"
    );
}

/* Fix right-pane previews for hijacked menu items (hooked at 0x08129708):
 *   "MainMenus_Main_Screen_Radio"    (Shuffle Liked)  -> return 0x0DAD078D (Shuffle icon)
 *   "MainMenus_Main_Screen_Speakers" (Recently Added) -> HandleMusicHilited (Showcase art), skip layout
 *   "MainMenus_Music_Screen_Radio"   (Music > Liked)  -> HandleMusicHilited (Showcase art), skip layout
 * Returns: 0 = call stock 0x082855A4; 1 = skip SwitchLayout (jump 0x0812976C); else layout ID -> 0x0812970C */
__attribute__((used)) static uint32_t ui_switch_layout_c(const uint32_t *std_str) {
#ifdef ENABLE_XFADE_DEFAULT
    /* UI layout selection happens after Preferences exists. Retry if the
     * manager was not ready; get_mode only dirties an untagged setting. */
    OS_CALL1(0x0BF82020u, 0u);
#endif
    const char *s = std_str ? *(const char *const *)std_str : (const char *)0;
    if (!is_sdram_ptr(s) && ((uint32_t)s - 0x08000000u) >= 0x01000000u)
        return 0u;
    if (s[0] != 'M' || s[9] != '_' || s[10] != 'M')
        return 0u;
    if (s[11] == 'a') {
        /* MainMenus_Main_Screen_* (Radio -> Shuffle Liked, Speakers -> Recently Added) */
        if (s[22] == 'R' || (s[22] == 'S' && s[23] == 'p')) {
            uint32_t ctrl = *(volatile uint32_t *)0x0BF800E0u;
            if (ctrl)
                OS_CALL1(0x08223288u, ctrl); /* HandleMusicHilited */
            return 1u;
        }
    } else if (s[11] == 'u' && s[23] == 'R') {
        /* MainMenus_Music_Screen_Radio -> Music > Liked */
        uint32_t ctrl = *(volatile uint32_t *)0x0BF800E0u;
        if (ctrl)
            OS_CALL1(0x08223288u, ctrl); /* HandleMusicHilited */
        return 1u;
    }
    return 0u;
}

__attribute__((naked, target("arm")))
void ui_switch_layout_hook(void) {
    __asm__ volatile(
        "push {r0, r1, r2, r3}\n"
        "bl ui_switch_layout_c\n"
        "cmp r0, #0\n"
        "beq 1f\n"
        "cmp r0, #1\n"
        "beq 2f\n"
        "add sp, sp, #16\n"         /* r0 = override layout ID (0x0DAD078D) */
        "ldr pc, =0x0812970C\n"
        "1:\n"
        "pop {r0, r1, r2, r3}\n"
        "ldr ip, =0x082855A4\n"
        "blx ip\n"
        "ldr pc, =0x0812970C\n"
        "2:\n"
        "add sp, sp, #16\n"
        "ldr pc, =0x0812976C\n"
        ".ltorg\n"
    );
}

/* === Snappy 0.7.1: Direction-aware Cover Flow prefetch (CalcWindow_Mode0 @ 0x0821073C) ===
 * For Cover Flow only (policy_mode == 0 && window_size <= 5; Albums uses W=7),
 * biases the window in scroll direction ([policy + 0x1C]: 1=fwd, 0=bwd) while keeping
 * total window size W identical to stock (zero extra disk reads). */
__attribute__((naked, target("arm"))) static void stock_calc_window_mode0(void *policy) {
    __asm__ volatile(
        "push {r4, lr}\n"
        "ldr pc, =0x08210740\n"
    );
}

void cf_calc_window_hook(void *policy) {
#ifdef ENABLE_CF_DIR_PREFETCH
    uint8_t *p = (uint8_t *)policy;
    uint8_t mode = p[0x24];
    int32_t w = *(int32_t *)(p + 0x20);
    if (mode == 0u && w >= 2 && w <= 5) {
        uint8_t *cache = *(uint8_t **)(p + 0x04);
        int32_t center = (int32_t)OS_CALL1(0x081E547Cu, cache);
        int32_t min_i = *(int32_t *)(cache + 0x38);
        int32_t max_i = *(int32_t *)(cache + 0x3C);
        uint8_t dir = p[0x1C]; /* 1 = forward/increasing, 0 = backward/decreasing */
        int32_t lo, hi;
        if (dir != 0u) {
            lo = center - 1;
            if (lo < min_i) lo = min_i;
            hi = lo + (w - 1);
            if (hi > max_i) { hi = max_i; lo = hi - (w - 1); if (lo < min_i) lo = min_i; }
        } else {
            hi = center + 1;
            if (hi > max_i) hi = max_i;
            lo = hi - (w - 1);
            if (lo < min_i) lo = min_i;
            hi = lo + (w - 1);
            if (hi > max_i) hi = max_i;
        }
        *(int32_t *)(cache + 0x40) = hi;
        *(int32_t *)(cache + 0x44) = lo;
        return;
    }
#endif
    stock_calc_window_mode0(policy);
}
