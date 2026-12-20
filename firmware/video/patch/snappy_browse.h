/* Shared browse/dedup/split/collation implementation compiled directly by both
 * patch/snappy.c (ARM7TDMI firmware) and tools/test_host_10k.c (host gcc tests).
 */
#ifndef SNAPPY_BROWSE_H
#define SNAPPY_BROWSE_H

#ifndef HOST_TEST
#define TR_NEXT_PTR(tr)      (*(uint8_t *const *)((tr) + 4u))
#define DB_ART_ARR_PTR(db)   (*(uint32_t **)((db) + 0xc48u))
#define DB_ART_AUX_PTR(db)   (*(uint32_t **)((db) + 0xc4cu))
#define DB_ALB_ARR_PTR(db)   (*(uint32_t **)((db) + 0xc60u))
#define DB_ALB_QIDX_PTR(db)  (*(uint32_t *const *)((db) + 0xc64u))
#define DB_ALB_ART_PTR(db)   (*(uint32_t **)((db) + 0xc68u))
#else
/* 64-bit host test: avoid 8-byte pointer overlap on 4-byte-spaced ARM32 struct fields */
#define TR_NEXT_PTR(tr)      (*(uint8_t *const *)((tr) + 8u))
#define DB_ART_ARR_PTR(db)   (*(uint32_t **)((db) + 0xc48u))
#define DB_ART_AUX_PTR(db)   (*(uint32_t **)((db) + 0xc58u))
#define DB_ALB_ARR_PTR(db)   (*(uint32_t **)((db) + 0xc60u))
#define DB_ALB_QIDX_PTR(db)  (*(uint32_t *const *)((db) + 0xc70u))
#define DB_ALB_ART_PTR(db)   (*(uint32_t **)((db) + 0xc78u))
#endif

/* Unified Snappy collation:
 * - Case-insensitive; Latin-1 (0xC0..0xFF) & Latin Extended-A (0x100..0x17F) accents fold to base letter (Ö -> o).
 * - Leading punctuation/symbols skipped ('(III)' under I, '† (Anniversary Edition)' under A, pure symbol after Z).
 * - Leading 'The ' skipped as stock (after leading punctuation skip).
 * - Order: Latin A..Z < digits 0..9 < non-Latin scripts (Japanese/CJK/etc. in one block after Z, raw UTF-16 order) < pure-symbol.
 */
static uint8_t coll_fold_latin(uint16_t c) {
    if (c >= 'A' && c <= 'Z') return (uint8_t)(c + 32u);
    if (c >= 'a' && c <= 'z') return (uint8_t)c;
    if (c >= 0x00c0u && c <= 0x00ffu) {
        static const uint8_t k_lat1[64] = {
            'a','a','a','a','a','a','a','c','e','e','e','e','i','i','i','i',
            'd','n','o','o','o','o','o', 0 ,'o','u','u','u','u','y','t','s',
            'a','a','a','a','a','a','a','c','e','e','e','e','i','i','i','i',
            'd','n','o','o','o','o','o', 0 ,'o','u','u','u','u','y','t','y'
        };
        return k_lat1[c - 0x00c0u];
    }
    if (c >= 0x0100u && c <= 0x017fu) {
        static const uint8_t k_lata[128] = {
            'a','a','a','a','a','a','c','c','c','c','c','c','c','c','d','d',
            'd','d','e','e','e','e','e','e','e','e','e','e','g','g','g','g',
            'g','g','g','g','h','h','h','h','i','i','i','i','i','i','i','i',
            'i','i','i','i','j','j','k','k','k','l','l','l','l','l','l','l',
            'l','l','l','n','n','n','n','n','n','n','n','n','o','o','o','o',
            'o','o','o','o','r','r','r','r','r','r','s','s','s','s','s','s',
            's','s','t','t','t','t','t','t','u','u','u','u','u','u','u','u',
            'u','u','u','u','w','w','y','y','y','z','z','z','z','z','z','s'
        };
        return k_lata[c - 0x0100u];
    }
    return 0u;
}

static int coll_is_alnum_or_script(uint16_t c) {
    if (coll_fold_latin(c) != 0u) return 1;
    if (c >= '0' && c <= '9') return 1;
    if (c < 0x0180u) return 0;
    if (c >= 0x2000u && c <= 0x2bffu) return 0; /* Unicode punctuation/symbols (†, ’, •, ™) */
    if (c >= 0x3000u && c <= 0x303fu) return 0; /* CJK symbols/punctuation */
    if (c >= 0xfe00u && c <= 0xfe6fu) return 0;
    if ((c >= 0xff00u && c <= 0xff0fu) || (c >= 0xff1au && c <= 0xff20u) ||
        (c >= 0xff3bu && c <= 0xff40u) || (c >= 0xff5bu && c <= 0xff65u)) return 0;
    return 1;
}

static void coll_skip_prefix(const uint16_t *s, uint32_t len,
                             const uint16_t **os, uint32_t *olen) {
    while (len > 0u && !coll_is_alnum_or_script(*s)) {
        s++;
        len--;
    }
    if (len > 4u && coll_fold_latin(s[0]) == 't' && coll_fold_latin(s[1]) == 'h' &&
        coll_fold_latin(s[2]) == 'e' && s[3] == ' ') {
        s += 4;
        len -= 4u;
        while (len > 0u && !coll_is_alnum_or_script(*s)) {
            s++;
            len--;
        }
    }
    *os = s;
    *olen = len;
}

static uint32_t coll_char_weight(uint16_t c) {
    uint8_t lat = coll_fold_latin(c);
    if (lat != 0u) return 0x0100u + (uint32_t)lat;
    if (c >= '0' && c <= '9') return 0x0200u + (uint32_t)c;
    if (c < 0x0080u) return (uint32_t)c; /* internal space/punctuation */
    if (!coll_is_alnum_or_script(c)) return 0x0020u; /* internal Unicode punct/space */
    return 0x10000u + (uint32_t)c; /* non-Latin scripts in one block after Z, stock UTF-16 order */
}

static int coll_cmp_unified(const uint16_t *s1, uint32_t n1,
                            const uint16_t *s2, uint32_t n2) {
    const uint16_t *p1, *p2;
    uint32_t l1, l2;
    coll_skip_prefix(s1, n1, &p1, &l1);
    coll_skip_prefix(s2, n2, &p2, &l2);
    if (l1 == 0u || l2 == 0u) {
        if (l1 != 0u) return -1; /* non-empty sorts before pure-symbol */
        if (l2 != 0u) return 1;
        /* Both pure-symbol: compare raw UTF-16 */
        uint32_t mn = (n1 < n2) ? n1 : n2;
        for (uint32_t i = 0u; i < mn; i++) {
            if (s1[i] != s2[i]) return (s1[i] < s2[i]) ? -1 : 1;
        }
        return (n1 < n2) ? -1 : (n1 > n2) ? 1 : 0;
    }
    uint32_t mn = (l1 < l2) ? l1 : l2;
    for (uint32_t i = 0u; i < mn; i++) {
        uint32_t w1 = coll_char_weight(p1[i]);
        uint32_t w2 = coll_char_weight(p2[i]);
        if (w1 != w2) return (w1 < w2) ? -1 : 1;
    }
    if (l1 != l2) return (l1 < l2) ? -1 : 1;
    return 0;
}

typedef struct {
    uint32_t        aa_off;
    const uint16_t *aa_s;
    uint32_t        aa_len;
} art_item_t;

typedef struct {
    uint32_t        alb_off;
    uint32_t        art_id;
    const uint16_t *alb_s;
    uint32_t        alb_len;
    int32_t         split_idx;
    uint32_t        year;
} alb_sort_item_t;

static union {
    art_item_t      art[BROWSE_MAX_ITEMS];
    alb_sort_item_t alb[BROWSE_MAX_ITEMS];
} g_sort_scratch;

static union {
    int16_t art_ht[BROWSE_HT_SIZE];
    struct {
        uint32_t off[BROWSE_HT_SIZE];
        uint16_t idx[BROWSE_HT_SIZE];
    } rec;
} g_browse_ht;

/* Expand exact-case same-named non-compilation albums (same alb_off, multiple distinct
 * effective album_artists) into separate items[] rows while keeping compilations merged.
 * Returns 1 on success (out_total <= BROWSE_MAX_ITEMS), or 0 if expansion would exceed
 * BROWSE_MAX_ITEMS (caller falls back cleanly to stock without truncation). */
static int alb_expand_exact_collisions(uint8_t *tdat, alb_sort_item_t *items,
                                       uint32_t cnt, uint32_t *out_total) {
    static uint32_t first_art[BROWSE_MAX_ITEMS];
    static uint8_t  is_comp[BROWSE_MAX_ITEMS];
    uint16_t extra_orig[256];
    uint32_t extra_art[256];
    uint32_t n_extra = 0u;

    for (uint32_t i = 0u; i < BROWSE_HT_SIZE; i++)
        g_browse_ht.rec.off[i] = 0u;
    for (uint32_t i = 0u; i < cnt; i++) {
        first_art[i] = 0u;
        is_comp[i]   = 0u;
        uint32_t aoff = items[i].alb_off;
        if (aoff == 0u)
            continue;
        uint32_t h = (aoff * 2654435761u) >> 20;
        for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
            uint32_t slot = (h + probe) & BROWSE_HT_MASK;
            if (g_browse_ht.rec.off[slot] == 0u || g_browse_ht.rec.off[slot] == aoff) {
                g_browse_ht.rec.off[slot] = aoff;
                g_browse_ht.rec.idx[slot] = (uint16_t)i;
                break;
            }
        }
    }

    uint8_t *tr = *(uint8_t *const *)(tdat + 0x20u);
    uint32_t guard = 65536u;
    while (is_sdram_ptr(tr) && guard--) {
        uint32_t aoff = *(const uint32_t *)(tr + 0x34u);
        if (aoff != 0u) {
            uint32_t h = (aoff * 2654435761u) >> 20;
            uint32_t idx = BROWSE_MAX_ITEMS;
            for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
                uint32_t slot = (h + probe) & BROWSE_HT_MASK;
                uint32_t key = g_browse_ht.rec.off[slot];
                if (key == 0u)
                    break;
                if (key == aoff) {
                    idx = (uint32_t)g_browse_ht.rec.idx[slot];
                    break;
                }
            }
            if (idx < cnt) {
                if ((*(const uint8_t *)(tr + 0x15u) & 2u) != 0u) {
                    is_comp[idx] = 1u;
                } else if (!is_comp[idx]) {
                    uint32_t ao = *(const uint32_t *)(tr + 0x30u);
                    if (ao == 0u)
                        ao = *(const uint32_t *)(tr + 0x2cu);
                    if (ao != 0u) {
                        if (first_art[idx] == 0u) {
                            first_art[idx] = ao;
                        } else if (ao != first_art[idx]) {
                            const uint16_t *as = (const uint16_t *)0;
                            const uint16_t *fs = (const uint16_t *)0;
                            uint32_t ablen = 0u, fblen = 0u;
                            STOCK_POOL_GET(tdat + 0xe0u, ao, &as, &ablen);
                            STOCK_POOL_GET(tdat + 0xe0u, first_art[idx], &fs, &fblen);
                            if (ablen > 0u && fblen > 0u &&
                                STOCK_U16_CMP(0, as, ablen >> 1, fs, fblen >> 1) != 0) {
                                int seen = 0;
                                for (uint32_t e = 0u; e < n_extra; e++) {
                                    if (extra_orig[e] != (uint16_t)idx)
                                        continue;
                                    if (extra_art[e] == ao) {
                                        seen = 1;
                                        break;
                                    }
                                    const uint16_t *es = (const uint16_t *)0;
                                    uint32_t eblen = 0u;
                                    STOCK_POOL_GET(tdat + 0xe0u, extra_art[e], &es, &eblen);
                                    if (eblen > 0u &&
                                        STOCK_U16_CMP(0, as, ablen >> 1, es, eblen >> 1) == 0) {
                                        seen = 1;
                                        break;
                                    }
                                }
                                if (!seen && n_extra < 256u) {
                                    extra_orig[n_extra] = (uint16_t)idx;
                                    extra_art[n_extra]  = ao;
                                    n_extra++;
                                }
                            }
                        }
                    }
                }
            }
        }
        tr = TR_NEXT_PTR(tr);
    }

    uint32_t total = cnt;
    for (uint32_t e = 0u; e < n_extra; e++) {
        uint32_t idx = (uint32_t)extra_orig[e];
        if (is_comp[idx])
            continue;
        if (total >= BROWSE_MAX_ITEMS)
            return 0; /* above cap: caller falls back cleanly to stock */
        items[idx].split_idx = (int32_t)first_art[idx];
        items[total] = items[idx];
        items[total].split_idx = (int32_t)extra_art[e];
        total++;
    }
    *out_total = total;
    return 1;
}

/* Sort Artist -> Albums by year (oldest first; ties & missing year == 0 by unified album collation). */
static void alb_sort_artist_albums_by_year(uint8_t *db) {
    g_alb_split_cnt = 0u;
    if (!is_sdram_ptr(db))
        return;
    uint32_t *arr = DB_ALB_ARR_PTR(db);
    uint32_t *art_arr = DB_ALB_ART_PTR(db);
    uint32_t cnt = *(const uint32_t *)(db + 0xc6cu);
#ifdef PATCH_ALBUM_ROWS
    if (!is_sdram_ptr(arr) || !cnt || cnt > BROWSE_MAX_ITEMS)
#else
    if (!is_sdram_ptr(arr) || cnt <= 1u || cnt > BROWSE_MAX_ITEMS)
#endif
        return;
    uint8_t *sdb = STOCK_DB_UNWRAP(db);
    uint8_t *pl  = STOCK_DB_GET_PL(db);
    if (!is_sdram_ptr(sdb) || !is_sdram_ptr(pl))
        return;
    uint8_t *tdat = *(uint8_t *const *)(sdb + 0xcf8u);
    uint8_t *root = *(uint8_t *const *)(pl + 0x28u);
    if (!is_sdram_ptr(tdat) || !is_sdram_ptr(root))
        return;
    uint32_t total = (uint32_t)*(const uint16_t *)(root + 0x32u) +
                     (uint32_t)*(const uint16_t *)(root + 0x30u);
    if (total == 0u)
        return;

    alb_sort_item_t *items = g_sort_scratch.alb;
    STOCK_TDAT_LOCK(tdat);
#ifdef PATCH_ALBUM_ROWS
    uint32_t started = USEC_TIMER;
#endif
    for (uint32_t i = 0u; i < cnt; i++) {
        const uint16_t *s = (const uint16_t *)0;
        uint32_t blen = 0u;
        STOCK_POOL_GET(tdat + 0x138u, arr[i], &s, &blen);
        items[i].alb_off   = arr[i];
        items[i].art_id    = is_sdram_ptr(art_arr) ? art_arr[i] : 0u;
        items[i].alb_s     = s;
        items[i].alb_len   = blen >> 1;
#ifdef PATCH_ALBUM_ROWS
        cover_reset_row(i, arr[i]);
        items[i].split_idx = i; /* carry the filtered record through year sort */
        g_alb_split_artist[i] = 0xffffffffu;
#else
        items[i].split_idx = -1;
#endif
        items[i].year      = 0u;
    }

    for (uint32_t fp = 0u; fp < total; fp++) {
        uint8_t *entry = STOCK_PL_GET_AT(pl, 6u, 0u, fp);
        if (!is_sdram_ptr(entry) || !hook_filter_track(db, entry, (void *)0))
            continue;
        uint8_t *tr = STOCK_GET_TRACK_REC(entry);
        if (!is_sdram_ptr(tr))
            continue;
        uint16_t yr = *(const uint16_t *)(tr + 0x76u);
#ifndef PATCH_ALBUM_ROWS
        if (yr == 0u) continue;
#endif
        uint32_t tr_alb_off = *(const uint32_t *)(tr + 0x34u);
        int matched = -1;
        for (uint32_t i = 0u; i < cnt; i++) {
            if (items[i].alb_off == tr_alb_off) {
                matched = (int)i;
                break;
            }
        }
#ifdef PATCH_ALBUM_ROWS
        if (matched >= 0) {
            uint32_t eff = *(uint32_t *)(tr + 0x30);
            if (!eff && !(tr[0x15] & 2)) eff = *(uint32_t *)(tr + 0x2c);
            if (!g_alb_row_artist[matched]) g_alb_row_artist[matched] = eff;
            cover_candidate(sdb, matched, tr);
        }
        if (!yr) continue;
#endif
        if (matched < 0) {
            const uint16_t *ts = (const uint16_t *)0;
            uint32_t tblen = 0u;
            STOCK_POOL_GET(tdat + 0x138u, tr_alb_off, &ts, &tblen);
            uint32_t tlen = tblen >> 1;
            for (uint32_t i = 0u; i < cnt; i++) {
                if (STOCK_U16_CMP(0, ts, tlen, items[i].alb_s, items[i].alb_len) == 0) {
                    matched = (int)i;
                    break;
                }
            }
        }
        if (matched >= 0) {
            uint16_t cur = items[matched].year;
            if (cur == 0u || yr < cur)
                items[matched].year = yr;
        }
    }

    for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
        for (uint32_t i = gap; i < cnt; i++) {
            alb_sort_item_t tmp = items[i];
            uint32_t ty = (tmp.year == 0u) ? 0xffffu : (uint32_t)tmp.year;
            uint32_t j = i;
            while (j >= gap) {
                alb_sort_item_t *prev = &items[j - gap];
                uint32_t py = (prev->year == 0u) ? 0xffffu : (uint32_t)prev->year;
                int cmp = (py != ty) ? ((py < ty) ? -1 : 1)
                                     : coll_cmp_unified(prev->alb_s, prev->alb_len, tmp.alb_s, tmp.alb_len);
                if (cmp <= 0)
                    break;
                items[j] = *prev;
                j -= gap;
            }
            items[j] = tmp;
        }
    }

    for (uint32_t i = 0u; i < cnt; i++) {
#ifdef PATCH_ALBUM_ROWS
        g_albrows_ht_idx[i] = items[i].split_idx;
        if (g_alb_row_artist[items[i].split_idx]) ++g_alb_sort_walk_filled;
#endif
        arr[i] = items[i].alb_off;
        if (is_sdram_ptr(art_arr))
            art_arr[i] = items[i].art_id;
    }
    uint32_t *qidx = DB_ALB_QIDX_PTR(db);
    if (is_sdram_ptr(qidx))
        qidx[0] = 0u;
#ifdef PATCH_ALBUM_ROWS
    g_alb_split_cnt = cnt;
    g_alb_sort_walk_us = USEC_TIMER - started;
#endif
    STOCK_TDAT_UNLOCK(tdat);
}

/* Resolve adjacent case-insensitive duplicate album names in items[0..cnt-1] (already
 * sorted by coll_cmp_unified(alb_s)). Keeps compilations merged into one row, keeps
 * distinct non-compilation (album_ci, eff_artist_ci) pairs as separate rows sorted by
 * eff_artist collation, and records each split row's eff_artist pool offset in split_idx
 * (-1 for non-split rows). Optionally populates hash_off/hash_idx (2048 slots) mapping
 * every original alb_off -> output row index. */
static uint32_t alb_resolve_splits(uint8_t *tdat, alb_sort_item_t *items, uint32_t cnt,
                                   uint32_t *hash_off, uint16_t *hash_idx) {
    uint16_t dup_idx[64];
    uint32_t dup_off[64];
    uint32_t dup_art[64];
    uint8_t  dup_comp[64];
    uint32_t ndup = 0u;

    for (uint32_t i = 0u; i < cnt; ) {
        uint32_t j = i + 1u;
        while (j < cnt &&
               STOCK_U16_CMP(0, items[i].alb_s, items[i].alb_len,
                             items[j].alb_s, items[j].alb_len) == 0)
            j++;
        if (j - i > 1u) {
            for (uint32_t k = i; k < j && ndup < 64u; k++) {
                dup_idx[ndup]  = (uint16_t)k;
                dup_off[ndup]  = items[k].alb_off;
                dup_art[ndup]  = 0u;
                dup_comp[ndup] = 0u;
                ndup++;
            }
        }
        i = j;
    }

    if (ndup > 0u) {
        uint8_t *tr = *(uint8_t *const *)(tdat + 0x20u);
        uint32_t guard = 65536u;
        while (is_sdram_ptr(tr) && guard--) {
            uint32_t aoff = *(const uint32_t *)(tr + 0x34u);
            for (uint32_t d = 0u; d < ndup; d++) {
                if (dup_off[d] == aoff) {
                    if ((*(const uint8_t *)(tr + 0x15u) & 2u) != 0u) {
                        dup_comp[d] = 1u;
                    } else if (dup_art[d] == 0u) {
                        uint32_t ao = *(const uint32_t *)(tr + 0x30u);
                        if (ao == 0u)
                            ao = *(const uint32_t *)(tr + 0x2cu);
                        dup_art[d] = ao;
                    }
                    break;
                }
            }
            tr = TR_NEXT_PTR(tr);
        }
    }

    if (hash_off) {
        for (uint32_t i = 0u; i < BROWSE_HT_SIZE; i++)
            hash_off[i] = 0u;
    }

    uint32_t out_cnt = 0u;
    for (uint32_t i = 0u; i < cnt; ) {
        uint32_t j = i + 1u;
        while (j < cnt &&
               STOCK_U16_CMP(0, items[i].alb_s, items[i].alb_len,
                             items[j].alb_s, items[j].alb_len) == 0)
            j++;

        if (j - i == 1u) {
            uint32_t orig_off = items[i].alb_off;
            uint32_t target_idx = out_cnt;
            if (out_cnt != i)
                items[out_cnt] = items[i];
            items[out_cnt].split_idx = -1;
            out_cnt++;
            if (hash_off && orig_off != 0u) {
                uint32_t h = (orig_off * 2654435761u) >> 20;
                for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
                    uint32_t slot = (h + probe) & BROWSE_HT_MASK;
                    if (hash_off[slot] == 0u || hash_off[slot] == orig_off) {
                        hash_off[slot] = orig_off;
                        hash_idx[slot] = (uint16_t)target_idx;
                        break;
                    }
                }
            }
        } else {
            int any_comp = 0;
            uint32_t g_art[16];
            const uint16_t *g_as[16];
            uint32_t g_al[16];
            uint32_t glen = j - i;
            if (glen > 16u) glen = 16u;
            for (uint32_t m = 0u; m < glen; m++) {
                g_art[m] = (items[i + m].split_idx >= 0) ? (uint32_t)items[i + m].split_idx : 0u;
                g_as[m] = (const uint16_t *)0; g_al[m] = 0u;
                for (uint32_t d = 0u; d < ndup; d++) {
                    if (dup_idx[d] == (uint16_t)(i + m)) {
                        if (dup_comp[d]) any_comp = 1;
                        if (g_art[m] == 0u)
                            g_art[m] = dup_art[d];
                        break;
                    }
                }
                if (g_art[m] != 0u) {
                    uint32_t blen = 0u;
                    STOCK_POOL_GET(tdat + 0xe0u, g_art[m], &g_as[m], &blen);
                    g_al[m] = blen >> 1;
                }
            }

            if (any_comp) {
                uint32_t target_idx = out_cnt;
                if (out_cnt != i)
                    items[out_cnt] = items[i];
                items[out_cnt].split_idx = -1;
                out_cnt++;
                if (hash_off) {
                    for (uint32_t k = i; k < j; k++) {
                        uint32_t orig_off = items[k].alb_off;
                        if (orig_off == 0u) continue;
                        uint32_t h = (orig_off * 2654435761u) >> 20;
                        for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
                            uint32_t slot = (h + probe) & BROWSE_HT_MASK;
                            if (hash_off[slot] == 0u || hash_off[slot] == orig_off) {
                                hash_off[slot] = orig_off;
                                hash_idx[slot] = (uint16_t)target_idx;
                                break;
                            }
                        }
                    }
                }
            } else {
                alb_sort_item_t kept[16];
                const uint16_t *kept_as[16];
                uint32_t kept_al[16];
                uint32_t map_to[16];
                uint32_t nkept = 0u;
                for (uint32_t m = 0u; m < glen; m++) {
                    int found = -1;
                    for (uint32_t u = 0u; u < nkept; u++) {
                        if (g_al[m] == 0u || kept_al[u] == 0u ||
                            STOCK_U16_CMP(0, g_as[m], g_al[m], kept_as[u], kept_al[u]) == 0) {
                            found = (int)u;
                            break;
                        }
                    }
                    if (found >= 0) {
                        map_to[m] = (uint32_t)found;
                    } else {
                        kept[nkept] = items[i + m];
                        kept[nkept].split_idx = (g_art[m] != 0u) ? (int32_t)g_art[m] : -1;
                        kept_as[nkept] = g_as[m];
                        kept_al[nkept] = g_al[m];
                        map_to[m] = nkept;
                        nkept++;
                    }
                }
                uint32_t perm[16];
                for (uint32_t u = 0u; u < nkept; u++) perm[u] = u;
                for (uint32_t u = 1u; u < nkept; u++) {
                    alb_sort_item_t tk = kept[u];
                    const uint16_t *tas = kept_as[u];
                    uint32_t tal = kept_al[u];
                    uint32_t tp = perm[u];
                    uint32_t v = u;
                    while (v > 0u && coll_cmp_unified(kept_as[v - 1u], kept_al[v - 1u], tas, tal) > 0) {
                        kept[v] = kept[v - 1u];
                        kept_as[v] = kept_as[v - 1u];
                        kept_al[v] = kept_al[v - 1u];
                        perm[v] = perm[v - 1u];
                        v--;
                    }
                    kept[v] = tk; kept_as[v] = tas; kept_al[v] = tal; perm[v] = tp;
                }
                uint32_t inv_perm[16];
                for (uint32_t u = 0u; u < nkept; u++) inv_perm[perm[u]] = u;

                uint32_t orig_offs[16];
                for (uint32_t m = 0u; m < glen; m++) orig_offs[m] = items[i + m].alb_off;
                uint32_t base_out = out_cnt;
                for (uint32_t u = 0u; u < nkept; u++) {
                    items[out_cnt] = kept[u];
                    if (nkept == 1u)
                        items[out_cnt].split_idx = -1;
                    out_cnt++;
                }
                if (hash_off) {
                    for (uint32_t m = 0u; m < glen; m++) {
                        uint32_t orig_off = orig_offs[m];
                        if (orig_off == 0u) continue;
                        uint32_t target_idx = base_out + inv_perm[map_to[m]];
                        uint32_t h = (orig_off * 2654435761u) >> 20;
                        for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
                            uint32_t slot = (h + probe) & BROWSE_HT_MASK;
                            if (hash_off[slot] == 0u || hash_off[slot] == orig_off) {
                                hash_off[slot] = orig_off;
                                hash_idx[slot] = (uint16_t)target_idx;
                                break;
                            }
                        }
                    }
                }
            }
        }
        i = j;
    }
    return out_cnt;
}

#ifdef PATCH_ALBUM_ROWS
#ifndef USEC_TIMER
#define USEC_TIMER (*(volatile uint32_t *)0x60005010u)
#endif
/* Rebuild from final order. Recently Added has already reordered and
 * truncated the old hash. Chain all splits sharing an album offset. */
static void alb_fill_row_artists_at_sort(uint8_t *sdb, uint8_t *tdat,
                                         const uint32_t *arr, uint32_t count) {
    uint32_t t0 = USEC_TIMER;
    for (unsigned i = 0; i < BROWSE_HT_SIZE; ++i) g_albrows_ht_off[i] = 0;
    for (unsigned i = 0; i < count; ++i) {
        cover_reset_row(i, arr[i]);
        if (g_alb_split_artist[i] != 0xffffffffu) g_alb_row_artist[i] = g_alb_split_artist[i];
        unsigned h = (arr[i] * 2654435761u) >> 20;
        g_albrows_ht_idx[BROWSE_MAX_ITEMS + i] = g_albrows_ht_off[h];
        g_albrows_ht_off[h] = i + 1;
    }
    uint8_t *tr = *(uint8_t **)(tdat + 0x20);
    for (unsigned guard = 65536; is_sdram_span(tr, 0x110) && guard; --guard, tr = TR_NEXT_PTR(tr)) {
        uint32_t album = *(uint32_t *)(tr + 0x34);
        if (!album) continue;
        unsigned h = (album * 2654435761u) >> 20;
        for (unsigned link = g_albrows_ht_off[h]; link; link = g_albrows_ht_idx[BROWSE_MAX_ITEMS + link - 1]) {
            unsigned i = link - 1;
            if (arr[i] != album) continue;
            unsigned comp = tr[0x15] & 2;
            uint32_t eff = *(uint32_t *)(tr + 0x30);
            if (!comp && !eff) eff = *(uint32_t *)(tr + 0x2c);
            uint32_t split = g_alb_split_artist[i];
            if (split != 0xffffffffu) {
                if (comp || !eff) continue;
                if (split != eff) {
                    const uint16_t *a, *b;
                    uint32_t na = 0, nb = 0;
                    STOCK_POOL_GET(tdat + 0xe0, split, &a, &na);
                    STOCK_POOL_GET(tdat + 0xe0, eff, &b, &nb);
                    if (!na || !nb || STOCK_U16_CMP(0, a, na >> 1, b, nb >> 1)) continue;
                }
            }
            if (!g_alb_row_artist[i]) g_alb_row_artist[i] = eff;
            cover_candidate(sdb, i, tr);
            break;
        }
    }
    g_alb_sort_walk_us = USEC_TIMER - t0;
    for (unsigned i = 0; i < count; ++i)
        if (g_alb_row_artist[i]) ++g_alb_sort_walk_filled;
}
#endif /* PATCH_ALBUM_ROWS */

/* Sort top-level Albums in RAM using unified collation; split same-named non-compilation
 * albums (both exact-case and case-differing) by effective album_artist while keeping
 * compilations merged. Falls back cleanly to stock if count exceeds BROWSE_MAX_ITEMS. */
static void alb_sort_top_albums_unified(uint8_t *db) {
    g_alb_split_cnt = 0u;
    if (!is_sdram_ptr(db) || *(const uint16_t *)(db + 0x228u) != 0u)
        return;
    uint32_t *arr = DB_ALB_ARR_PTR(db);
    uint32_t *art_arr = DB_ALB_ART_PTR(db);
    uint32_t cnt = *(const uint32_t *)(db + 0xc6cu);
#ifdef PATCH_ALBUM_ROWS
    if (!is_sdram_ptr(arr) || !cnt || cnt > BROWSE_MAX_ITEMS)
#else
    if (!is_sdram_ptr(arr) || cnt <= 1u || cnt > BROWSE_MAX_ITEMS)
#endif
        return;
    uint8_t *sdb = STOCK_DB_UNWRAP(db);
    if (!is_sdram_ptr(sdb))
        return;
    uint8_t *tdat = *(uint8_t *const *)(sdb + 0xcf8u);
    if (!is_sdram_ptr(tdat))
        return;

    alb_sort_item_t *items = g_sort_scratch.alb;
    STOCK_TDAT_LOCK(tdat);
    for (uint32_t i = 0u; i < cnt; i++) {
        const uint16_t *s = (const uint16_t *)0;
        uint32_t blen = 0u;
        STOCK_POOL_GET(tdat + 0x138u, arr[i], &s, &blen);
        items[i].alb_off   = arr[i];
        items[i].art_id    = is_sdram_ptr(art_arr) ? art_arr[i] : 0u;
        items[i].alb_s     = s;
        items[i].alb_len   = blen >> 1;
        items[i].split_idx = -1;
        items[i].year      = 0u;
    }
    uint32_t work_cnt = cnt;
    if (!alb_expand_exact_collisions(tdat, items, cnt, &work_cnt)) {
        STOCK_TDAT_UNLOCK(tdat);
        return; /* above cap: keep stock array untouched */
    }
    for (uint32_t gap = work_cnt >> 1; gap > 0u; gap >>= 1) {
        for (uint32_t i = gap; i < work_cnt; i++) {
            alb_sort_item_t tmp = items[i];
            uint32_t j = i;
            while (j >= gap && coll_cmp_unified(items[j - gap].alb_s, items[j - gap].alb_len,
                                                tmp.alb_s, tmp.alb_len) > 0) {
                items[j] = items[j - gap];
                j -= gap;
            }
            items[j] = tmp;
        }
    }
    uint32_t out_cnt = alb_resolve_splits(tdat, items, work_cnt, (uint32_t *)0, (uint16_t *)0);
    if (out_cnt > cnt) {
        uint32_t *new_arr = (uint32_t *)STOCK_DB_MALLOC(out_cnt * 4u);
        uint32_t *new_art = is_sdram_ptr(art_arr) ? (uint32_t *)STOCK_DB_MALLOC(out_cnt * 4u) : (uint32_t *)0;
        if (!new_arr || (is_sdram_ptr(art_arr) && !new_art)) {
            if (new_arr) STOCK_DB_FREE(new_arr);
            if (new_art) STOCK_DB_FREE(new_art);
            STOCK_TDAT_UNLOCK(tdat);
            return;
        }
        STOCK_DB_FREE(arr);
        if (is_sdram_ptr(art_arr))
            STOCK_DB_FREE(art_arr);
        arr = new_arr;
        art_arr = new_art;
        DB_ALB_ARR_PTR(db) = arr;
        DB_ALB_ART_PTR(db) = art_arr;
    }
    for (uint32_t i = 0u; i < out_cnt; i++) {
        arr[i] = items[i].alb_off;
        if (is_sdram_ptr(art_arr))
            art_arr[i] = items[i].art_id;
        g_alb_split_artist[i] = (items[i].split_idx >= 0) ? (uint32_t)items[i].split_idx : 0xffffffffu;
    }
    g_alb_split_cnt = out_cnt;
#ifdef PATCH_ALBUM_ROWS
    alb_fill_row_artists_at_sort(sdb, tdat, arr, out_cnt);
#endif
    *(uint32_t *)(db + 0xc6cu) = out_cnt;
    uint32_t *qidx = DB_ALB_QIDX_PTR(db);
    if (is_sdram_ptr(qidx))
        qidx[0] = 0u;
    STOCK_TDAT_UNLOCK(tdat);
}

/* Build Recently Added (top 15 newest albums, newest first by max track mhit.time_added
 * at tr+0x54, compilations included, ties broken by unified collation).
 * Groups albums identically to alb_sort_top_albums_unified; falls back cleanly above cap. */
static void alb_sort_recently_added(uint8_t *db) {
    if (!is_sdram_ptr(db))
        return;
    uint32_t *arr = DB_ALB_ARR_PTR(db);
    uint32_t *art_arr = DB_ALB_ART_PTR(db);
    uint32_t cnt = *(const uint32_t *)(db + 0xc6cu);
    if (!is_sdram_ptr(arr) || cnt == 0u || cnt > BROWSE_MAX_ITEMS)
        return;
    uint8_t *sdb = STOCK_DB_UNWRAP(db);
    if (!is_sdram_ptr(sdb))
        return;
    uint8_t *tdat = *(uint8_t *const *)(sdb + 0xcf8u);
    if (!is_sdram_ptr(tdat))
        return;

    alb_sort_item_t *items = g_sort_scratch.alb;
    STOCK_TDAT_LOCK(tdat);
    for (uint32_t i = 0u; i < cnt; i++) {
        const uint16_t *s = (const uint16_t *)0;
        uint32_t blen = 0u;
        STOCK_POOL_GET(tdat + 0x138u, arr[i], &s, &blen);
        items[i].alb_off   = arr[i];
        items[i].art_id    = is_sdram_ptr(art_arr) ? art_arr[i] : 0u;
        items[i].alb_s     = s;
        items[i].alb_len   = blen >> 1;
        items[i].split_idx = -1;
        items[i].year      = 0u; /* reused as max_ts (uint32_t Mac HFS+ timestamp) */
    }
    uint32_t work_cnt = cnt;
    if (!alb_expand_exact_collisions(tdat, items, cnt, &work_cnt)) {
        STOCK_TDAT_UNLOCK(tdat);
        return; /* above cap: keep stock array untouched */
    }
    for (uint32_t gap = work_cnt >> 1; gap > 0u; gap >>= 1) {
        for (uint32_t i = gap; i < work_cnt; i++) {
            alb_sort_item_t tmp = items[i];
            uint32_t j = i;
            while (j >= gap && coll_cmp_unified(items[j - gap].alb_s, items[j - gap].alb_len,
                                                tmp.alb_s, tmp.alb_len) > 0) {
                items[j] = items[j - gap];
                j -= gap;
            }
            items[j] = tmp;
        }
    }
    uint32_t out_cnt = alb_resolve_splits(tdat, items, work_cnt, g_browse_ht.rec.off, g_browse_ht.rec.idx);
    for (uint32_t i = 0u; i < out_cnt; i++)
        items[i].year = 0u;

    /* Walk tdat+0x20 doubly-linked track list once (includes compilations!) to compute max time_added */
    uint8_t *tr = *(uint8_t *const *)(tdat + 0x20u);
    uint32_t guard = 65536u;
    while (is_sdram_ptr(tr) && guard--) {
        uint32_t aoff = *(const uint32_t *)(tr + 0x34u);
        if (aoff != 0u) {
            uint32_t ts = *(const uint32_t *)(tr + 0x54u); /* mhit+0x68 time_added -> tr+0x54 */
            if (ts != 0u) {
                uint32_t h = (aoff * 2654435761u) >> 20;
                for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
                    uint32_t slot = (h + probe) & BROWSE_HT_MASK;
                    uint32_t key = g_browse_ht.rec.off[slot];
                    if (key == 0u)
                        break;
                    if (key == aoff) {
                        uint32_t idx = (uint32_t)g_browse_ht.rec.idx[slot];
                        if (idx < out_cnt) {
                            if (items[idx].split_idx < 0) {
                                if (ts > items[idx].year)
                                    items[idx].year = ts;
                            } else {
                                /* Split album: match track's effective artist to the exact split row */
                                uint32_t tao = *(const uint32_t *)(tr + 0x30u);
                                if (tao == 0u) tao = *(const uint32_t *)(tr + 0x2cu);
                                const uint16_t *ts_a = (const uint16_t *)0;
                                uint32_t t_blen = 0u;
                                if (tao != 0u)
                                    STOCK_POOL_GET(tdat + 0xe0u, tao, &ts_a, &t_blen);
                                uint32_t lo = idx;
                                while (lo > 0u && items[lo - 1u].split_idx >= 0 &&
                                       STOCK_U16_CMP(0, items[lo - 1u].alb_s, items[lo - 1u].alb_len,
                                                     items[idx].alb_s, items[idx].alb_len) == 0)
                                    lo--;
                                for (uint32_t r = lo; r < out_cnt && items[r].split_idx >= 0; r++) {
                                    if (r > lo && STOCK_U16_CMP(0, items[r].alb_s, items[r].alb_len,
                                                                items[idx].alb_s, items[idx].alb_len) != 0)
                                        break;
                                    const uint16_t *rs_a = (const uint16_t *)0;
                                    uint32_t r_blen = 0u;
                                    STOCK_POOL_GET(tdat + 0xe0u, (uint32_t)items[r].split_idx, &rs_a, &r_blen);
                                    if (t_blen > 0u && r_blen > 0u &&
                                        STOCK_U16_CMP(0, ts_a, t_blen >> 1, rs_a, r_blen >> 1) == 0) {
                                        if (ts > items[r].year)
                                            items[r].year = ts;
                                        break;
                                    }
                                }
                            }
                        }
                        break;
                    }
                }
            }
        }
        tr = TR_NEXT_PTR(tr);
    }

    /* Sort by max_ts descending (newest first), ties by unified collation ascending */
    for (uint32_t gap = out_cnt >> 1; gap > 0u; gap >>= 1) {
        for (uint32_t i = gap; i < out_cnt; i++) {
            alb_sort_item_t tmp = items[i];
            uint32_t j = i;
            while (j >= gap) {
                const alb_sort_item_t *a = &items[j - gap];
                int cmp;
                if (a->year != tmp.year)
                    cmp = (a->year < tmp.year) ? 1 : -1;
                else
                    cmp = coll_cmp_unified(a->alb_s, a->alb_len, tmp.alb_s, tmp.alb_len);
                if (cmp <= 0)
                    break;
                items[j] = *a;
                j -= gap;
            }
            items[j] = tmp;
        }
    }

    uint32_t final_cnt = (out_cnt > 15u) ? 15u : out_cnt;
    if (final_cnt > cnt) {
        uint32_t *new_arr = (uint32_t *)STOCK_DB_MALLOC(final_cnt * 4u);
        uint32_t *new_art = is_sdram_ptr(art_arr) ? (uint32_t *)STOCK_DB_MALLOC(final_cnt * 4u) : (uint32_t *)0;
        if (!new_arr || (is_sdram_ptr(art_arr) && !new_art)) {
            if (new_arr) STOCK_DB_FREE(new_arr);
            if (new_art) STOCK_DB_FREE(new_art);
            STOCK_TDAT_UNLOCK(tdat);
            return;
        }
        STOCK_DB_FREE(arr);
        if (is_sdram_ptr(art_arr))
            STOCK_DB_FREE(art_arr);
        arr = new_arr;
        art_arr = new_art;
        DB_ALB_ARR_PTR(db) = arr;
        DB_ALB_ART_PTR(db) = art_arr;
    }
    for (uint32_t i = 0u; i < final_cnt; i++) {
        arr[i] = items[i].alb_off;
        if (is_sdram_ptr(art_arr))
            art_arr[i] = items[i].art_id;
        g_alb_split_artist[i] = (items[i].split_idx >= 0) ? (uint32_t)items[i].split_idx : 0xffffffffu;
    }
    g_alb_split_cnt = final_cnt;
#ifdef PATCH_ALBUM_ROWS
    alb_fill_row_artists_at_sort(sdb, tdat, arr, final_cnt);
#endif
    *(uint32_t *)(db + 0xc6cu) = final_cnt;
    uint32_t *qidx = DB_ALB_QIDX_PTR(db);
    if (is_sdram_ptr(qidx))
        qidx[0] = 0u;
    STOCK_TDAT_UNLOCK(tdat);
}

typedef struct {
    uint8_t *db;
    uint8_t *pl;
    uint32_t total;
    uint32_t db_gen;
    uint32_t prefs_gen;
    uint32_t prefs_sig;
    uint32_t cnt;
    uint32_t offs[BROWSE_MAX_ITEMS];
} art_cache_t;

static art_cache_t g_art_cache;
#ifdef PATCH_ALBUMS_CACHE
#ifdef HOST_TEST
#define SNAPPY_BROWSE_INIT_ZERO
#else
#define SNAPPY_BROWSE_INIT_ZERO __attribute__((section(".bss.init_zero")))
#endif
static uint8_t SNAPPY_BROWSE_INIT_ZERO g_art_cache_valid;
#endif

static inline uint32_t art_hash_u16_ci(const uint16_t *s, uint32_t len) {
    uint32_t h = 2166136261u;
    for (uint32_t i = 0u; i < len; i++) {
        uint32_t c = s[i];
        if (c >= 'A' && c <= 'Z')
            c += 32u;
        h ^= c;
        h *= 16777619u;
    }
    return h;
}

#ifdef PATCH_LIVE_FB
typedef struct {
    uint32_t calls;
    uint32_t total_us;
    uint32_t pl_get_us;
    uint32_t filter_us;
    uint32_t pool_us;
    uint32_t cmp_us;
    uint32_t sort_us;
    uint32_t total_tracks;
    uint32_t out_cnt;
    uint32_t cache_hits;
} art_prof_t;
art_prof_t SNAPPY_BROWSE_INIT_ZERO g_art_prof;
#endif

/* Build Artists list from distinct album_artist (MHOD 22 -> fallback MHOD 4),
 * excluding compilations as stock, sorted by displayed name using unified collation.
 * Uses O(1) case-insensitive string-content hashing on cold builds and caches the
 * unfiltered sorted offset table in .bss (invalidated on DB load/close/prefs change). */
int hook_9ded4_artists_query(uint8_t *db, uint32_t a1, uint32_t a2, uint32_t a3) {
    if (!ui_is_up() || !is_sdram_ptr(db))
        return STOCK_DB_QUERY_CAT(db, a1, a2, a3);
    if (DB_ART_ARR_PTR(db) != (uint32_t *)0)
        return 0;
#ifdef PATCH_LIVE_FB
    uint32_t t_entry = USEC_TIMER;
    g_art_prof.calls++;
#endif
    uint8_t *sdb = STOCK_DB_UNWRAP(db);
    uint8_t *pl  = STOCK_DB_GET_PL(db);
    if (!is_sdram_ptr(sdb) || !is_sdram_ptr(pl))
        return STOCK_DB_QUERY_CAT(db, a1, a2, a3);
    uint8_t *tdat = *(uint8_t *const *)(sdb + 0xcf8u);
    uint8_t *root = *(uint8_t *const *)(pl + 0x28u);
    if (!is_sdram_ptr(tdat) || !is_sdram_ptr(root))
        return STOCK_DB_QUERY_CAT(db, a1, a2, a3);
    uint32_t total = (uint32_t)*(const uint16_t *)(root + 0x32u) +
                     (uint32_t)*(const uint16_t *)(root + 0x30u);
    if (total == 0u)
        return 0;

#ifdef PATCH_ALBUMS_CACHE
    int can_cache = alb_is_unfiltered_all(db);
    uint32_t p_sig = can_cache ? alb_read_prefs_sig(sdb) : 0u;
    if (can_cache && g_art_cache_valid != 0u &&
        g_art_cache.db == db && g_art_cache.pl == pl && g_art_cache.total == total &&
        g_art_cache.db_gen == g_alb_db_load_gen &&
        g_art_cache.prefs_gen == g_alb_prefs_gen &&
        g_art_cache.prefs_sig == p_sig &&
        g_art_cache.cnt > 0u && g_art_cache.cnt <= BROWSE_MAX_ITEMS) {
        uint32_t cnt = g_art_cache.cnt;
        uint32_t *arr = (uint32_t *)STOCK_DB_MALLOC(cnt * 4u);
        if (!arr)
            return -108;
        for (uint32_t i = 0u; i < cnt; i++)
            arr[i] = g_art_cache.offs[i];
        DB_ART_ARR_PTR(db) = arr;
        DB_ART_AUX_PTR(db) = (uint32_t *)0;
        *(uint32_t *)(db + 0xc50u)  = cnt;
#ifdef PATCH_LIVE_FB
        g_art_prof.cache_hits++;
        g_art_prof.total_us = USEC_TIMER - t_entry;
        g_art_prof.out_cnt = cnt;
#endif
        return 0;
    }
#endif

#ifdef PATCH_LIVE_FB
    g_art_prof.pl_get_us = 0u;
    g_art_prof.filter_us = 0u;
    g_art_prof.pool_us = 0u;
    g_art_prof.cmp_us = 0u;
    g_art_prof.sort_us = 0u;
#endif
    uint32_t *arr = (uint32_t *)STOCK_DB_MALLOC(total * 4u);
    if (!arr)
        return -108;

    for (uint32_t i = 0u; i < BROWSE_HT_SIZE; i++)
        g_browse_ht.art_ht[i] = -1;

    art_item_t *items = g_sort_scratch.art;
    STOCK_TDAT_LOCK(tdat);
    uint32_t cnt = 0u;
    uint32_t last_aa_off = 0u;
    const uint16_t *last_aa_s = (const uint16_t *)0;
    uint32_t last_aa_len = 0u;
    for (uint32_t fp = 0u; fp < total; fp++) {
#ifdef PATCH_LIVE_FB
        uint32_t t0 = USEC_TIMER;
#endif
        uint8_t *entry = STOCK_PL_GET_AT(pl, 7u, 0u, fp);
#ifdef PATCH_LIVE_FB
        g_art_prof.pl_get_us += USEC_TIMER - t0;
#endif
        if (!is_sdram_ptr(entry))
            continue;
        uint8_t *tr = STOCK_GET_TRACK_REC(entry);
        if (!is_sdram_ptr(tr))
            continue;
        /* Compilations stay excluded from root Artists (same as stock/menu_cleanup) */
        if ((*(const uint8_t *)(tr + 0x15u) & 2u) != 0u)
            continue;
        uint32_t aa_off = *(const uint32_t *)(tr + 0x30u);
        if (aa_off == 0u)
            aa_off = *(const uint32_t *)(tr + 0x2cu);
        if (aa_off == 0u || aa_off == last_aa_off)
            continue;

#ifdef PATCH_LIVE_FB
        uint32_t tp0 = USEC_TIMER;
#endif
        const uint16_t *aa_s = (const uint16_t *)0;
        uint32_t aa_blen = 0u;
        STOCK_POOL_GET(tdat + 0xe0u, aa_off, &aa_s, &aa_blen);
#ifdef PATCH_LIVE_FB
        g_art_prof.pool_us += USEC_TIMER - tp0;
#endif
        uint32_t aa_len = aa_blen >> 1;
        if (aa_len == 0u)
            continue;

        /* Fast consecutive-track duplicate check (sort_idx=7 groups tracks by artist) */
        if (aa_len == last_aa_len && last_aa_s != (const uint16_t *)0 &&
            STOCK_U16_CMP(0, last_aa_s, last_aa_len, aa_s, aa_len) == 0)
            continue;

        /* O(1) hash lookup by case-insensitive string content */
#ifdef PATCH_LIVE_FB
        uint32_t tc0 = USEC_TIMER;
#endif
        uint32_t h = art_hash_u16_ci(aa_s, aa_len) & BROWSE_HT_MASK;
        uint32_t dup = 0u;
        uint32_t ins_slot = BROWSE_HT_SIZE;
        for (uint32_t probe = 0u; probe < BROWSE_HT_SIZE; probe++) {
            uint32_t slot = (h + probe) & BROWSE_HT_MASK;
            int32_t idx = g_browse_ht.art_ht[slot];
            if (idx < 0) {
                ins_slot = slot;
                break;
            }
            if (items[idx].aa_len == aa_len &&
                STOCK_U16_CMP(0, items[idx].aa_s, items[idx].aa_len, aa_s, aa_len) == 0) {
                dup = 1u;
                last_aa_off = aa_off;
                last_aa_s   = items[idx].aa_s;
                last_aa_len = aa_len;
                break;
            }
        }
#ifdef PATCH_LIVE_FB
        g_art_prof.cmp_us += USEC_TIMER - tc0;
#endif
        if (dup)
            continue;

#ifdef PATCH_LIVE_FB
        uint32_t tf0 = USEC_TIMER;
#endif
        int pass = hook_filter_track(db, entry, (void *)0);
#ifdef PATCH_LIVE_FB
        g_art_prof.filter_us += USEC_TIMER - tf0;
#endif
        if (!pass)
            continue;
        if (cnt >= BROWSE_MAX_ITEMS) {
            /* Above cap: fall back cleanly to stock query (never truncate silently). */
            STOCK_TDAT_UNLOCK(tdat);
            STOCK_DB_FREE(arr);
            return STOCK_DB_QUERY_CAT(db, a1, a2, a3);
        }

        uint32_t new_idx = cnt++;
        art_item_t *it = &items[new_idx];
        it->aa_off = aa_off;
        it->aa_s   = aa_s;
        it->aa_len = aa_len;
        if (ins_slot < BROWSE_HT_SIZE)
            g_browse_ht.art_ht[ins_slot] = (int16_t)new_idx;
        last_aa_off = aa_off;
        last_aa_s   = aa_s;
        last_aa_len = aa_len;
    }

    /* Shell sort items[0..cnt-1] by displayed name using unified collation */
#ifdef PATCH_LIVE_FB
    uint32_t ts0 = USEC_TIMER;
#endif
    for (uint32_t gap = cnt >> 1; gap > 0u; gap >>= 1) {
        for (uint32_t i = gap; i < cnt; i++) {
            art_item_t tmp = items[i];
            uint32_t j = i;
            while (j >= gap && coll_cmp_unified(items[j - gap].aa_s, items[j - gap].aa_len,
                                                tmp.aa_s, tmp.aa_len) > 0) {
                items[j] = items[j - gap];
                j -= gap;
            }
            items[j] = tmp;
        }
    }
#ifdef PATCH_LIVE_FB
    g_art_prof.sort_us = USEC_TIMER - ts0;
#endif

    for (uint32_t i = 0u; i < cnt; i++)
        arr[i] = items[i].aa_off;
    STOCK_TDAT_UNLOCK(tdat);

    DB_ART_ARR_PTR(db) = arr;
    DB_ART_AUX_PTR(db) = (uint32_t *)0;
    *(uint32_t *)(db + 0xc50u)  = cnt;
#ifdef PATCH_ALBUMS_CACHE
    if (can_cache && cnt > 0u && cnt <= BROWSE_MAX_ITEMS) {
        for (uint32_t i = 0u; i < cnt; i++)
            g_art_cache.offs[i] = arr[i];
        g_art_cache.db        = db;
        g_art_cache.pl        = pl;
        g_art_cache.total     = total;
        g_art_cache.db_gen    = g_alb_db_load_gen;
        g_art_cache.prefs_gen = g_alb_prefs_gen;
        g_art_cache.prefs_sig = p_sig;
        g_art_cache.cnt       = cnt;
        g_art_cache_valid     = 1u;
    }
#endif
#ifdef PATCH_LIVE_FB
    g_art_prof.total_us = USEC_TIMER - t_entry;
    g_art_prof.total_tracks = total;
    g_art_prof.out_cnt = cnt;
#endif
    return 0;
}


#endif /* SNAPPY_BROWSE_H */
