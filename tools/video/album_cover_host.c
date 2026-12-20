/* Reuse the host TDAT shims and the firmware's real sort and reducer. */
#include "browse_host.h"
#include "../../firmware/video/patch/album_reduce.h"

unsigned cover_side(void) { return COVER_SIDE; }

void reduce_cover(const uint16_t src[10000], uint16_t dst[COVER_PIXELS]) {
    album_reduce(src, dst);
}

void start_library(void) { reset_mocks(); }

int add_string(int artist, const char *utf16, unsigned bytes) {
    mock_pool_t *pool = artist ? &g_art_pool : &g_alb_pool;
    if (pool->cnt >= MAX_POOL_STRS || bytes > sizeof(pool->ents[0].s)) return -1;
    unsigned off = 0x10000 + 4 * pool->cnt;
    pool_ent_t *ent = &pool->ents[pool->cnt++];
    ent->off = off;
    memcpy(ent->s, utf16, bytes);
    ent->blen = bytes;
    return off;
}

void track(unsigned album, unsigned artist, unsigned comp) {
    add_track(album, artist, artist, comp, 0);
}

int sorted_rows(uint32_t *pairs) {
    unsigned n = g_alb_pool.cnt;
    if (!n || n > BROWSE_MAX_ITEMS) return -1;
    uint32_t *arr = malloc(n * sizeof(*arr));
    if (!arr) return -1;
    for (unsigned i = 0; i < n; i++) arr[i] = g_alb_pool.ents[i].off;
    DB_ALB_ARR_PTR(g_mock_db) = arr;
    *(uint32_t *)(g_mock_db + 0xc6c) = n;
    alb_sort_top_albums_unified(g_mock_db);
    arr = DB_ALB_ARR_PTR(g_mock_db);
    for (unsigned i = 0; i < g_alb_split_cnt; i++) {
        pairs[2*i] = arr[i];
        pairs[2*i+1] = g_alb_split_artist[i];
    }
    free(arr);
    return g_alb_split_cnt;
}
