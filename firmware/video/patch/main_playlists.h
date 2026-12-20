/* Main-menu generated playlist rows (PATCH_MAIN_PLAYLISTS). */
#ifndef MAIN_PLAYLISTS_H
#define MAIN_PLAYLISTS_H

#ifdef PATCH_MAIN_PLAYLISTS

#define MPL_SLOT_COUNT 6u

#define MPL_CMD_FIRST   0x00007fc0u
#define MPL_STR_FIRST   0x00007fc8u

#define NAV_CMD_PLAYLISTS 0x000040b2u /* Music > Playlists (view 0x6387) */
#define NAV_CMD_PL_SELECT 0x000040bau /* script 0x102e, Playlists Select */

/* TRANSITION_TRACE kind 30 — main-playlist lane (reason in a). */
#define MPL_TR_REFRESH 1u
#define MPL_TR_MENU    2u
#define MPL_TR_DISPATCH 3u
#define MPL_TR_SUMMARY 4u
#define MPL_TR_STOCK   5u

#define MPL_BIND_NONE    0u
#define MPL_BIND_LEAF    1u
#define MPL_BIND_FOLDER  2u
#define MPL_BIND_PREFIX  3u

#define MPL_SDB_PL_TABLE_OFF 0xcfcu
#define MPL_PL_FOLDER_F 0x20u
#define MPL_TITLE_WORDS 256u /* 0x9f0c4 caps the payload at 510 bytes. */

static const char *const k_mpl_want_utf8[MPL_SLOT_COUNT] = {
    "On Repeat",
    "Repeat Rewind",
    "Top Songs",
    "Time Capsule",
    "Daily Mixes",
    "Deep Cuts",
};

static const char *const k_mpl_prefix_utf8[MPL_SLOT_COUNT] = {
    "", "", "Top Songs ", "", "Mix: ", "",
};

struct mpl_slot {
    uint32_t  db_index;
    uint8_t   bind_kind;
    char      label[48];
};

static struct mpl_slot g_mpl[MPL_SLOT_COUNT];
static uint16_t g_mpl_want_pstr[MPL_SLOT_COUNT][33];
static uint16_t g_mpl_prefix_pstr[MPL_SLOT_COUNT][33];
static uint32_t g_mpl_active_slot;
static uint32_t g_mpl_last_scanned;
static uint32_t g_mpl_last_slot_count;
static uint32_t g_mpl_last_titles_ok;
static uint32_t g_mpl_refresh_count;
static uint32_t g_mpl_menu_build_count;
static uint32_t g_mpl_last_rows_added;
static uint32_t g_mpl_last_build_total;
static uint32_t g_mpl_last_vis_mask;
static uint8_t  g_mpl_last_db_ready;

/* Own DB-load generation (main_playlists.h is included before g_alb_db_load_gen). */
static uint32_t g_mpl_db_load_gen;
static uint8_t *g_mpl_cache_db;
static uint32_t g_mpl_cache_db_gen;
static uint32_t g_mpl_cache_vis;
static uint8_t  g_mpl_pending_main_reload;
static uint8_t  g_mpl_saw_main;
static uint32_t g_mpl_focus_check_us; /* last focus check (USEC_TIMER); throttles the per-blit hook */


static uint32_t g_mpl_form_hits;
static uint32_t g_mpl_samp[3][3];

static void mpl_lazy_init(void);

static void mpl_bump_db_load_gen(void) {
    mpl_lazy_init();
    g_mpl_db_load_gen++;
    g_mpl_cache_db = (uint8_t *)0;
    g_mpl_pending_main_reload = 1u;
}

static void mpl_note_menu_build(uint32_t total_rows, uint32_t vis_mask,
                                uint32_t mpl_rows_added, uint8_t db_ready) {
    g_mpl_menu_build_count++;
    g_mpl_last_build_total = total_rows;
    g_mpl_last_vis_mask = vis_mask;
    g_mpl_last_rows_added = mpl_rows_added;
    g_mpl_last_db_ready = db_ready;
}

/* Rebuild the six short names on each cache miss. */
static void mpl_build_want_pstr(void) {
    for (uint32_t i = 0u; i < MPL_SLOT_COUNT; i++) {
        uint32_t n = 0u;
        for (const char *s = k_mpl_want_utf8[i]; *s && n < 32u; s++) {
            g_mpl_want_pstr[i][1u + n] = (uint16_t)(uint8_t)*s;
            n++;
        }
        g_mpl_want_pstr[i][0] = (uint16_t)n;
        n = 0u;
        for (const char *s = k_mpl_prefix_utf8[i]; *s && n < 32u; s++) {
            g_mpl_prefix_pstr[i][1u + n] = (uint16_t)(uint8_t)*s;
            n++;
        }
        g_mpl_prefix_pstr[i][0] = (uint16_t)n;
    }
}

/* Invalidate the marker just after UI commit. An intervening
 * firmware can reuse the slots as UI snapshots while leaving the magic,
 * DB pointer and generation intact. The stock loader can also run before
 * UI commit, so a post-commit DB-load notification is not guaranteed. */
#define MPL_MAGIC 0x4d504c31u
static uint32_t g_mpl_magic;
static void mpl_lazy_init(void) {
    volatile uint8_t *z;
    uint32_t k;
    if (g_mpl_magic == MPL_MAGIC)
        return;
#define MPL_ZERO(v) do { z = (volatile uint8_t *)&(v); for (k = 0u; k < sizeof(v); k++) z[k] = 0u; } while (0)
    MPL_ZERO(g_mpl); MPL_ZERO(g_mpl_saw_main); MPL_ZERO(g_mpl_focus_check_us);
    MPL_ZERO(g_mpl_db_load_gen); MPL_ZERO(g_mpl_pending_main_reload);
    MPL_ZERO(g_mpl_last_scanned); MPL_ZERO(g_mpl_last_slot_count); MPL_ZERO(g_mpl_last_titles_ok);
    MPL_ZERO(g_mpl_refresh_count); MPL_ZERO(g_mpl_menu_build_count); MPL_ZERO(g_mpl_last_rows_added);
    MPL_ZERO(g_mpl_last_build_total); MPL_ZERO(g_mpl_last_vis_mask); MPL_ZERO(g_mpl_last_db_ready);
    MPL_ZERO(g_mpl_cache_db); MPL_ZERO(g_mpl_cache_db_gen); MPL_ZERO(g_mpl_cache_vis);
    MPL_ZERO(g_mpl_form_hits); MPL_ZERO(g_mpl_samp);
#undef MPL_ZERO
    g_mpl_active_slot = MPL_SLOT_COUNT;
    g_mpl_cache_db_gen = 0xffffffffu; /* never equals a live gen on first use */
    g_mpl_magic = MPL_MAGIC;
}

static const uint32_t *mpl_pl_tab_words(uint8_t *sdb) {
    uint32_t tab_ptr;
    if (!is_sdram_ptr(sdb))
        return (const uint32_t *)0;
    tab_ptr = *(const uint32_t *)(sdb + MPL_SDB_PL_TABLE_OFF);
    return is_sdram_ptr((const void *)(uintptr_t)tab_ptr)
               ? (const uint32_t *)(uintptr_t)tab_ptr
               : (const uint32_t *)0;
}

static int mpl_u16_eq_pstr(const uint16_t *pstr, const uint16_t *want, uint32_t want_len) {
    uint32_t n;
    n = (uint32_t)pstr[0];
    return n != 0u && n == want_len && STOCK_U16_CMP(0, &pstr[1], n, want, want_len) == 0;
}

static int mpl_u16_prefix_pstr(const uint16_t *pstr, const uint16_t *pre) {
    uint32_t plen;
    uint32_t n;
    plen = (uint32_t)pre[0];
    n = (uint32_t)pstr[0];
    if (plen == 0u || n < plen)
        return 0;
    return STOCK_U16_CMP(0, &pstr[1], plen, &pre[1], plen) == 0;
}

static int mpl_u16_exact_pstr(const uint16_t *pstr, uint32_t slot) {
    if (slot >= MPL_SLOT_COUNT)
        return 0;
    if (mpl_u16_eq_pstr(pstr, &g_mpl_want_pstr[slot][1], (uint32_t)g_mpl_want_pstr[slot][0])) {
        g_mpl_form_hits |= 1u << 2u;
        return 1;
    }
    return 0;
}

static int mpl_node_is_folder(uint8_t *node) {
    if (!is_sdram_ptr(node))
        return 0;
    return (*(const uint8_t *)(node + 0xedu) & MPL_PL_FOLDER_F) != 0u;
}

static int mpl_slot_visible(uint32_t slot) {
    return slot < MPL_SLOT_COUNT && g_mpl[slot].bind_kind != MPL_BIND_NONE;
}

#ifndef HOST_TEST
static void mpl_copy_label(uint32_t slot, const uint16_t *pstr) {
    if (pstr[0] != 0u)
        STOCK_PSTR_TO_CSTR(pstr, g_mpl[slot].label, sizeof(g_mpl[slot].label), 0u);
    else
        g_mpl[slot].label[0] = '\0';
}

static void mpl_bind_leaf(uint32_t slot, uint32_t index, const uint16_t *pstr) {
    g_mpl[slot].db_index = index;
    g_mpl[slot].bind_kind = MPL_BIND_LEAF;
    mpl_copy_label(slot, pstr);
}

static void mpl_bind_folder(uint32_t slot, uint32_t index, const uint16_t *pstr) {
    g_mpl[slot].db_index = index;
    g_mpl[slot].bind_kind = MPL_BIND_FOLDER;
    mpl_copy_label(slot, pstr);
}

static void mpl_bind_prefix(uint32_t slot) {
    g_mpl[slot].db_index = 0u;
    g_mpl[slot].bind_kind = MPL_BIND_PREFIX;
    const char *f = k_mpl_want_utf8[slot];
    uint32_t k = 0u;
    while (f[k] != '\0' && k + 1u < sizeof(g_mpl[slot].label)) {
        g_mpl[slot].label[k] = f[k];
        k++;
    }
    g_mpl[slot].label[k] = '\0';
}

static uint32_t mpl_refresh_from_db(uint8_t *db) {
    uint8_t *sdb;
    const uint32_t *tab;
    uint16_t pstr[MPL_TITLE_WORDS];
    uint32_t slots;
    uint32_t scanned = 0u;
    uint32_t vis_mask = 0u;
    uint32_t sample_n = 0u;
    uint32_t prefix_hits[MPL_SLOT_COUNT];
    uint32_t i;
    uint32_t s;

    mpl_lazy_init();
    if (is_sdram_ptr(db) && db == g_mpl_cache_db && g_mpl_cache_db_gen == g_mpl_db_load_gen)
        return g_mpl_cache_vis;

    mpl_build_want_pstr();
    g_mpl_active_slot = MPL_SLOT_COUNT;
    for (i = 0u; i < MPL_SLOT_COUNT; i++) {
        g_mpl[i].db_index = 0u;
        g_mpl[i].bind_kind = MPL_BIND_NONE;
        g_mpl[i].label[0] = '\0';
    }
    g_mpl_form_hits = 0u;
    for (i = 0u; i < MPL_SLOT_COUNT; i++)
        prefix_hits[i] = 0u;
    if (!is_sdram_ptr(db))
        return 0u;
    sdb = STOCK_DB_UNWRAP(db);
    if (!is_sdram_ptr(sdb))
        return 0u;
    tab = mpl_pl_tab_words(sdb);
    if (!tab)
        return 0u;
    slots = STOCK_DB_PL_SLOT_COUNT(db);
    g_mpl_last_slot_count = slots;
    g_mpl_last_titles_ok = 0u;
    for (i = 0u; i < 3u; i++)
        g_mpl_samp[i][0] = g_mpl_samp[i][1] = g_mpl_samp[i][2] = 0u;

    /* GetRowText 0x1ec900 (Str / 0x6425) skips the master at index zero.
     * Call its UTF-16 getter before the UI converts to a display string. */
    for (i = 1u; i < slots; i++) {
        uint8_t *node = (uint8_t *)(uintptr_t)tab[i];
        if (!is_sdram_ptr(node))
            continue;
        scanned++;
        pstr[1] = pstr[2] = pstr[3] = pstr[4] = 0u;
        if (STOCK_DB_PL_TITLE(db, i, pstr) != 0 || !pstr[0])
            continue;
        g_mpl_last_titles_ok++;
        if (sample_n < 3u) {
            g_mpl_samp[sample_n][0] = (uint32_t)pstr[0];
            g_mpl_samp[sample_n][1] = (uint32_t)pstr[1] | ((uint32_t)pstr[2] << 16);
            g_mpl_samp[sample_n][2] = (uint32_t)pstr[3] | ((uint32_t)pstr[4] << 16);
            sample_n++;
        }
        for (s = 0u; s < MPL_SLOT_COUNT; s++) {
            if (g_mpl[s].bind_kind != MPL_BIND_NONE)
                continue;
            if (mpl_u16_exact_pstr(pstr, s)) {
                if (mpl_node_is_folder(node))
                    mpl_bind_folder(s, i, pstr);
                else
                    mpl_bind_leaf(s, i, pstr);
            } else if (g_mpl_prefix_pstr[s][0] != 0u && mpl_u16_prefix_pstr(pstr, g_mpl_prefix_pstr[s])) {
                g_mpl_form_hits |= 1u << 2u;
                prefix_hits[s]++;
            }
        }
    }
    for (s = 0u; s < MPL_SLOT_COUNT; s++) {
        if (g_mpl[s].bind_kind == MPL_BIND_NONE && prefix_hits[s] != 0u)
            mpl_bind_prefix(s);
        if (mpl_slot_visible(s)) {
            vis_mask |= 1u << s;
            if (g_mpl[s].label[0] == '\0') {
                const char *f = k_mpl_want_utf8[s];
                uint32_t k = 0u;
                while (f[k] != '\0' && k + 1u < sizeof(g_mpl[s].label)) {
                    g_mpl[s].label[k] = f[k];
                    k++;
                }
                g_mpl[s].label[k] = '\0';
            }
        }
    }
    g_mpl_last_scanned = scanned;
    g_mpl_cache_db = db;
    g_mpl_cache_db_gen = g_mpl_db_load_gen;
    g_mpl_cache_vis = vis_mask;
    return vis_mask;
}

static int mpl_prefix_active(uint8_t *db) {
    mpl_lazy_init();
    return db && db == g_mpl_cache_db && g_mpl_active_slot < MPL_SLOT_COUNT &&
           g_mpl[g_mpl_active_slot].bind_kind == MPL_BIND_PREFIX;
}

/* Zero requests a count. Otherwise map a one-based visible row to the
 * one-based DB slot, preserving the stock order and master slot. */
static uint32_t mpl_map_row(uint8_t *db, uint32_t wanted) {
    uint16_t title[MPL_TITLE_WORDS];
    uint32_t n = 0u, slots = STOCK_DB_PL_SLOT_COUNT(db);
    for (uint32_t i = 1u; i < slots; i++) {
        if (STOCK_DB_PL_TITLE(db, i, title) == 0 &&
            mpl_u16_prefix_pstr(title, g_mpl_prefix_pstr[g_mpl_active_slot]) &&
            ++n == wanted)
            return i;
    }
    return wanted ? 0u : n;
}

static uint32_t mpl_nav_for_slot(uint8_t *db, uint32_t slot) {
    if (!mpl_slot_visible(slot) || db != g_mpl_cache_db)
        return 0u;
    g_mpl_active_slot = slot;
    if (g_mpl[slot].bind_kind == MPL_BIND_LEAF)
        return NAV_CMD_PL_SELECT;
    if (g_mpl[slot].bind_kind == MPL_BIND_FOLDER &&
        STOCK_DB_SEL_PL(db, g_mpl[slot].db_index, 0x1081d9d8u) != 0)
        return 0u;
    return NAV_CMD_PLAYLISTS;
}
#endif /* !HOST_TEST */

#endif /* PATCH_MAIN_PLAYLISTS */
#endif /* MAIN_PLAYLISTS_H */
