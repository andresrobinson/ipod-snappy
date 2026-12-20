/* Host database shims for the firmware album sorter. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define HOST_TEST 1
#define BROWSE_MAX_ITEMS 2048u
#define BROWSE_HT_SIZE   4096u
#define BROWSE_HT_MASK   4095u
#define FILTER_NONE      0u

/* Minimal host test harness shims matching stock 5G v1.3 struct layouts */
static inline int ui_is_up(void) { return 1; }
static inline int is_sdram_ptr(const void *p) { return p != NULL; }

static uint32_t g_alb_split_artist[BROWSE_MAX_ITEMS];
static uint32_t g_alb_split_cnt;

/* Mock string pools (album pool @ tdat+0x138, artist pool @ tdat+0xe0) */
#define MAX_POOL_STRS 24000u
typedef struct {
    uint32_t off;
    uint16_t s[256]; /* Also holds real UTF-16 titles in the cover checker. */
    uint32_t blen; /* byte length */
} pool_ent_t;

typedef struct {
    pool_ent_t ents[MAX_POOL_STRS];
    uint32_t   cnt;
} mock_pool_t;

static mock_pool_t g_art_pool;
static mock_pool_t g_alb_pool;

static uint32_t pool_add(mock_pool_t *p, uint32_t off, const char *ascii) {
    uint32_t idx = p->cnt++;
    assert(idx < MAX_POOL_STRS);
    p->ents[idx].off = off;
    uint32_t n = (uint32_t)strlen(ascii);
    assert(n < 32u);
    for (uint32_t i = 0; i < n; i++)
        p->ents[idx].s[i] = (uint16_t)(unsigned char)ascii[i];
    p->ents[idx].blen = n * 2u;
    return off;
}

/* Mock tdat/db/playlist objects using exact byte offsets read by snappy_browse.h */
static uint8_t g_mock_tdat[0x200];
static uint8_t g_mock_sdb[0xe00];
static uint8_t g_mock_db[0xe00];
static uint8_t g_mock_pl[0x100];
static uint8_t g_mock_root[0x80];

typedef struct {
    uint8_t raw[0x80];
} mock_tr_t;

typedef struct {
    uint8_t raw[0x28];
} mock_entry_t;

static mock_tr_t    g_tracks[24000];
static mock_entry_t g_entries[24000];
static uint32_t     g_num_tracks;

/* Stock fallback oracle */
static int      g_stock_fallback_called;
static uint32_t g_stock_expected_cnt;
static uint32_t g_stock_expected_offs[12000];

static void mock_pool_get(void *pool_ptr, uint32_t off, const uint16_t **out_s, uint32_t *out_blen) {
    mock_pool_t *p = (pool_ptr == (void *)(g_mock_tdat + 0xe0u)) ? &g_art_pool : &g_alb_pool;
    /* Direct O(1) lookup for synthetic offsets 0x10000 + idx*4, else linear scan */
    if (off >= 0x10000u && ((off - 0x10000u) & 3u) == 0u) {
        uint32_t idx = (off - 0x10000u) >> 2;
        if (idx < p->cnt && p->ents[idx].off == off) {
            *out_s = p->ents[idx].s;
            *out_blen = p->ents[idx].blen;
            return;
        }
    }
    for (uint32_t i = 0; i < p->cnt; i++) {
        if (p->ents[i].off == off) {
            *out_s = p->ents[i].s;
            *out_blen = p->ents[i].blen;
            return;
        }
    }
    *out_s = NULL;
    *out_blen = 0u;
}

static int mock_u16_cmp(int mode, const uint16_t *a, uint32_t na, const uint16_t *b, uint32_t nb) {
    (void)mode;
    uint32_t mn = (na < nb) ? na : nb;
    for (uint32_t i = 0; i < mn; i++) {
        uint16_t ca = a[i], cb = b[i];
        if (ca >= 'A' && ca <= 'Z') ca += 32;
        if (cb >= 'A' && cb <= 'Z') cb += 32;
        if (ca != cb) return (ca < cb) ? -1 : 1;
    }
    return (na < nb) ? -1 : (na > nb) ? 1 : 0;
}

static uint8_t *mock_db_unwrap(void *db) { (void)db; return g_mock_sdb; }
static uint8_t *mock_db_get_pl(void *db) { (void)db; return g_mock_pl; }
static void     mock_tdat_void(void *tdat) { (void)tdat; }
static uint8_t *mock_pl_get_at(void *pl, uint32_t sidx, uint32_t a2, uint32_t idx) {
    (void)pl; (void)sidx; (void)a2;
    return (idx < g_num_tracks) ? g_entries[idx].raw : NULL;
}
static uint8_t *mock_get_track_rec(uint8_t *entry) {
    return *(uint8_t **)(entry + 0x00u);
}
static int hook_filter_track(void *db, uint8_t *entry, void *arg2) {
    (void)db; (void)entry; (void)arg2;
    return 1;
}
static int mock_stock_db_query_cat(uint8_t *db, uint32_t a1, uint32_t a2, uint32_t a3) {
    (void)a1; (void)a2; (void)a3;
    g_stock_fallback_called++;
    uint32_t *arr = (uint32_t *)malloc(g_stock_expected_cnt * sizeof(uint32_t));
    assert(arr != NULL);
    memcpy(arr, g_stock_expected_offs, g_stock_expected_cnt * sizeof(uint32_t));
    *(uint32_t **)(db + 0xc48u) = arr;
    *(uint32_t **)(db + 0xc58u) = NULL;
    *(uint32_t *)(db + 0xc50u)  = g_stock_expected_cnt;
    return 0;
}

#define STOCK_POOL_GET      mock_pool_get
#define STOCK_U16_CMP       mock_u16_cmp
#define STOCK_DB_UNWRAP     mock_db_unwrap
#define STOCK_DB_GET_PL     mock_db_get_pl
#define STOCK_TDAT_LOCK     mock_tdat_void
#define STOCK_TDAT_UNLOCK   mock_tdat_void
#define STOCK_PL_GET_AT     mock_pl_get_at
#define STOCK_GET_TRACK_REC mock_get_track_rec
#define STOCK_DB_QUERY_CAT  mock_stock_db_query_cat
#define STOCK_DB_MALLOC     malloc
#define STOCK_DB_FREE       free

/* Compile the REAL firmware browse/split/dedup/collation code verbatim! */
#include "../../firmware/video/patch/snappy_browse.h"

static void reset_mocks(void) {
    memset(g_mock_tdat, 0, sizeof(g_mock_tdat));
    memset(g_mock_sdb, 0, sizeof(g_mock_sdb));
    memset(g_mock_db, 0, sizeof(g_mock_db));
    memset(g_mock_pl, 0, sizeof(g_mock_pl));
    memset(g_mock_root, 0, sizeof(g_mock_root));
    g_art_pool.cnt = 0;
    g_alb_pool.cnt = 0;
    g_num_tracks = 0;
    g_stock_fallback_called = 0;
    g_alb_split_cnt = 0;
    *(uint8_t **)(g_mock_sdb + 0xcf8u) = g_mock_tdat;
    *(uint8_t **)(g_mock_pl + 0x28u)   = g_mock_root;
}

static void add_track(uint32_t alb_off, uint32_t art_off, uint32_t aa_off, uint8_t is_comp, uint32_t time_added) {
    uint32_t idx = g_num_tracks++;
    assert(idx < 24000u);
    uint8_t *tr = g_tracks[idx].raw;
    memset(tr, 0, sizeof(mock_tr_t));
    *(uint8_t **)(tr + 0x00u) = g_mock_tdat;
    if (idx > 0)
        *(uint8_t **)(g_tracks[idx - 1].raw + 0x08u) = tr;
    else
        *(uint8_t **)(g_mock_tdat + 0x20u) = tr;
    *(uint8_t *)(tr + 0x15u)  = is_comp ? 0x02u : 0x00u;
    *(uint32_t *)(tr + 0x2cu) = art_off;
    *(uint32_t *)(tr + 0x30u) = aa_off;
    *(uint32_t *)(tr + 0x34u) = alb_off;
    *(uint32_t *)(tr + 0x54u) = time_added;
    *(uint8_t **)(g_entries[idx].raw + 0x00u) = tr;
    *(uint16_t *)(g_mock_root + 0x32u) = (uint16_t)g_num_tracks;
}
