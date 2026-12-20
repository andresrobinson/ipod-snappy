#include <stdint.h>

/* Classic 7G v2.0.4 (osos_decrypted.bin) verified addresses */
#define USEC_TIMER           (*(volatile uint32_t *)0x3C7000B4u)
#define DB_MGR_SINGLETON     (*(uint8_t *volatile *)0x089CA674u)

/* Shared ARM-mode interworking bridges @ 0x0BF80B2C (0..4 args) and 0x0BF80B4C (5..8 args)
 * for ALL RetailOS calls from Thumb (enforced by build-time Thumb interworking gate). */
#define OS_CALL0(fn)             (((uint32_t (*)(uint32_t))0x0BF80B2Cu)(fn))
#define OS_CALL1(fn,a)           (((uint32_t (*)(uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a)))
#define OS_CALL2(fn,a,b)         (((uint32_t (*)(uint32_t,uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a),(uint32_t)(b)))
#define OS_CALL3(fn,a,b,c)       (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B2Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c)))
#define OS_CALL5(fn,a,b,c,d,e)   (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B4Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d),(uint32_t)(e)))
#define OS_CALL6(fn,a,b,c,d,e,f) (((uint32_t (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x0BF80B4Cu)((fn),(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d),(uint32_t)(e),(uint32_t)(f)))

#define FN_GET_PREFS_MGR()       ((uint8_t *)OS_CALL0(0x0816724Cu))
#define FN_PREFS_GET_BOOL(pm,k)  OS_CALL2(0x08167844u, (pm), (k))
#define FN_ALLOC(sz)             ((uint8_t *)OS_CALL1(0x0829FEFCu, (sz)))
#define FN_FREE(p)               ((void)OS_CALL1(0x0829FE4Cu, (p)))
#define FN_GP_CTOR(a,b,c,d,e,f)  ((uint8_t *)OS_CALL6(0x08164110u, (a), (b), (c), (d), (e), (f)))
#define FN_GP_DTOR(p)            ((void)OS_CALL1(0x08164178u, (p)))
#define FN_CREATE_PL(a,b,c,d,e)  ((int)OS_CALL5(0x08053494u, (a), (b), (c), (d), (e)))
#define FN_SET_PL_NAME(a,b)      ((void)OS_CALL2(0x0805C39Cu, (a), (b)))
#define FN_ATTACH_PL(a,b)        ((int)OS_CALL2(0x08050D5Cu, (a), (b)))
#define FN_PLREF_INIT(a,b,c)     ((void *)OS_CALL3(0x08279210u, (a), (b), (c)))
#define FN_PLREF_ASSIGN(a,b)     ((void)OS_CALL2(0x082792B4u, (a), (b)))
#define FN_PLREF_DTOR(a)         ((void)OS_CALL1(0x082792B0u, (a)))
#define FN_PL_APPEND_TR(a,b,c)   ((int)OS_CALL3(0x0803115Cu, (a), (b), (c)))

#define RADIO_PREF_KEY       0x00008241u /* remapped to unused bit 13; 0=On (default), 1=Off */
#define RADIO_STATION_LEN    50u
#define RADIO_POOL_MAX       200u

typedef struct {
    uint32_t magic;
    uint32_t total_scanned;
    uint32_t eligible;
    uint32_t queue_len;
    uint32_t uniq_artists;
    uint32_t b2b_artists;
    uint32_t same_genre;
    uint32_t elapsed_us;
    uint32_t status;
} radio_diag_t;

typedef struct {
    uint8_t *tr;
    uint32_t artist_id;
    uint32_t album_id;
    uint32_t genre_id;
    int32_t  score;
    uint8_t  used;
    uint8_t  pad[3];
} radio_cand_t;

typedef struct {
    radio_cand_t pool[RADIO_POOL_MAX];
    uint8_t *out_tr[RADIO_STATION_LEN];
    uint32_t out_art[RADIO_STATION_LEN];
    uint32_t out_alb[RADIO_STATION_LEN];
    uint32_t out_gen[RADIO_STATION_LEN];
    uint16_t pl_name[32];
} radio_work_t;

#define RADIO_DIAG ((volatile radio_diag_t *)0x0BF80040u)
#define RADIO_WORK_ADDR 0x0BF90100u  /* 6 KB scratch in 0x0BF90100..0x0BF9FFFF (disjoint from ext_payload & AA_DIAG) */
#define RADIO_WORK ((radio_work_t *)RADIO_WORK_ADDR)

static inline int is_sdram_ptr(const void *p) {
    uint32_t a = (uint32_t)p;
    return (a - 0x08000000u) < 0x04000000u;
}

uint32_t radio_is_enabled(void);
uint32_t radio_can_start(uint8_t *genius_mgr, uint8_t *track_obj);
uint32_t radio_start_genius(uint8_t *genius_mgr, uint8_t *track_obj);

/* Fixed entry vector at 0x0BF814B0 */
__attribute__((naked, target("arm"), section(".text.entry")))
void radio_entry_vector(void) {
    __asm__ volatile(
        "b radio_can_start\n"
        "b radio_start_genius\n"
        "b radio_is_enabled\n"
    );
}

uint32_t radio_is_enabled(void) {
    uint8_t *pm = FN_GET_PREFS_MGR();
    if (!is_sdram_ptr(pm))
        return 1u;
    /* prefs_get_bool_hook inverts pkey 0x8241 (bit 13): 0 on disk -> 1 (On), 1 on disk -> 0 (Off) */
    return FN_PREFS_GET_BOOL(pm, RADIO_PREF_KEY) != 0u ? 1u : 0u;
}

uint32_t radio_can_start(uint8_t *genius_mgr, uint8_t *track_obj) {
    (void)genius_mgr;
    if (!radio_is_enabled())
        return 0u;
    if (!is_sdram_ptr(track_obj))
        return 0u;
    uint8_t *tr = *(uint8_t **)(track_obj + 8u);
    if (!is_sdram_ptr(tr))
        return 0u;
    return 1u;
}

uint32_t radio_start_genius(uint8_t *genius_mgr, uint8_t *track_obj) {
    uint32_t t0 = USEC_TIMER;
    volatile radio_diag_t *diag = RADIO_DIAG;
    diag->magic = 0x52414431u;
    diag->total_scanned = 0u;
    diag->eligible = 0u;
    diag->queue_len = 0u;
    diag->uniq_artists = 0u;
    diag->b2b_artists = 0u;
    diag->same_genre = 0u;
    diag->elapsed_us = 0u;
    diag->status = 1u;

    if (!is_sdram_ptr(genius_mgr) || !is_sdram_ptr(track_obj))
        return 2u;

    /* Free previous pending GeniusPlaylist if present */
    uint8_t *old_gp = *(uint8_t **)(genius_mgr + 0x2Cu);
    if (is_sdram_ptr(old_gp)) {
        FN_GP_DTOR(old_gp);
        FN_FREE(old_gp);
        *(uint8_t **)(genius_mgr + 0x2Cu) = (uint8_t *)0;
    }

    uint8_t *seed_tr = *(uint8_t **)(track_obj + 8u);
    if (!is_sdram_ptr(seed_tr)) {
        diag->status = 2u;
        return 2u;
    }

    uint8_t *db_mgr = DB_MGR_SINGLETON;
    if (!is_sdram_ptr(db_mgr)) {
        diag->status = 3u;
        return 2u;
    }
    uint8_t *sdb = *(uint8_t **)(db_mgr + 0x30u);
    if (!is_sdram_ptr(sdb)) {
        diag->status = 3u;
        return 2u;
    }
    uint8_t *tdat = *(uint8_t **)(sdb + 0xF60u);
    if (!is_sdram_ptr(tdat)) {
        diag->status = 3u;
        return 2u;
    }
    uint8_t *head = *(uint8_t **)(tdat + 0x28u);
    if (!is_sdram_ptr(head)) {
        diag->status = 3u;
        return 2u;
    }

    radio_work_t *rw = RADIO_WORK;
    uint32_t seed_art = *(const uint32_t *)(seed_tr + 0x2Cu);
    uint32_t seed_alb = *(const uint32_t *)(seed_tr + 0x34u);
    uint32_t seed_gen = *(const uint32_t *)(seed_tr + 0x40u);
    uint16_t seed_yr  = *(const uint16_t *)(seed_tr + 0x78u);
    uint32_t pid_lo   = *(const uint32_t *)(seed_tr + 0x118u);
    uint32_t pid_hi   = *(const uint32_t *)(seed_tr + 0x11Cu);

    uint32_t rng = t0 ^ ((uint32_t)seed_tr * 0x9E3779B1u) ^ 0xA5A55A5Au;
    if (rng == 0u) rng = 1u;

    uint32_t scanned = 0u;
    uint32_t eligible = 0u;
    uint32_t pool_cnt = 0u;
    uint32_t min_idx = 0u;
    int32_t  min_score = 0x7FFFFFFF;

    for (uint8_t *tr = head; is_sdram_ptr(tr) && scanned < 100000u; tr = *(uint8_t **)(tr + 4u)) {
        scanned++;
        if (tr == seed_tr)
            continue;
        /* Skip when shuffling (tr+0x14 bit 2), podcast (tr+0x8F bit 0), audiobook/video (tr+0xBC) */
        if ((*(const uint8_t *)(tr + 0x14u) & 0x04u) != 0u)
            continue;
        if ((*(const uint8_t *)(tr + 0x8Fu) & 0x01u) != 0u)
            continue;
        if ((*(const uint32_t *)(tr + 0xBCu) & 0x00200008u) != 0u)
            continue;
        if (*(const uint32_t *)(tr + 0x5Cu) == 0u)
            continue;

        eligible++;
        uint32_t art = *(const uint32_t *)(tr + 0x2Cu);
        uint32_t alb = *(const uint32_t *)(tr + 0x34u);
        uint32_t gen = *(const uint32_t *)(tr + 0x40u);
        uint16_t yr  = *(const uint16_t *)(tr + 0x78u);
        uint8_t  rat = *(const uint8_t  *)(tr + 0x7Eu);
        uint32_t pc  = *(const uint32_t *)(tr + 0x90u);
        uint32_t sc  = *(const uint32_t *)(tr + 0xA0u);

        int32_t score = 0;
        if (seed_gen != 0u && gen == seed_gen)
            score += 120;
        if (seed_yr >= 1900u && yr >= 1900u) {
            uint32_t dy = (yr > seed_yr) ? (uint32_t)(yr - seed_yr) : (uint32_t)(seed_yr - yr);
            if (dy <= 3u) score += 35;
            else if (dy <= 8u) score += 20;
            else if (dy <= 15u) score += 10;
        }
        if (rat == 100u) score += 30;
        else if (rat >= 60u) score += 15;
        if (pc > 0u) score += (pc > 5u) ? 20 : (int32_t)(pc * 4u);
        if (sc > 0u) score -= (sc > 3u) ? 30 : (int32_t)(sc * 10u);
        if (seed_art != 0u && art == seed_art) score -= 40;

        /* xorshift32 jitter [0..47] */
        rng ^= rng << 13;
        rng ^= rng >> 17;
        rng ^= rng << 5;
        score += (int32_t)(rng & 31u) + (int32_t)((rng >> 5) & 15u);

        if (pool_cnt < RADIO_POOL_MAX) {
            radio_cand_t *c = &rw->pool[pool_cnt];
            c->tr = tr;
            c->artist_id = art;
            c->album_id = alb;
            c->genre_id = gen;
            c->score = score;
            c->used = 0u;
            if (score < min_score) {
                min_score = score;
                min_idx = pool_cnt;
            }
            pool_cnt++;
        } else if (score > min_score) {
            radio_cand_t *c = &rw->pool[min_idx];
            c->tr = tr;
            c->artist_id = art;
            c->album_id = alb;
            c->genre_id = gen;
            c->score = score;
            c->used = 0u;
            min_score = 0x7FFFFFFF;
            for (uint32_t j = 0u; j < RADIO_POOL_MAX; j++) {
                if (rw->pool[j].score < min_score) {
                    min_score = rw->pool[j].score;
                    min_idx = j;
                }
            }
        }
    }

    diag->total_scanned = scanned;
    diag->eligible = eligible;

    /* Greedy artist-spaced selection: slot 0 = seed_tr, slots 1..49 from pool */
    uint32_t out_cnt = 1u;
    rw->out_tr[0]  = seed_tr;
    rw->out_art[0] = seed_art;
    rw->out_alb[0] = seed_alb;
    rw->out_gen[0] = seed_gen;

    uint32_t prev_art = seed_art;
    for (uint32_t slot = 1u; slot < RADIO_STATION_LEN && slot <= pool_cnt; slot++) {
        int32_t best_score = -0x7FFFFFFF;
        int32_t best_idx = -1;
        for (uint32_t pass = 0u; pass < 3u && best_idx < 0; pass++) {
            for (uint32_t j = 0u; j < pool_cnt; j++) {
                radio_cand_t *c = &rw->pool[j];
                if (c->used) continue;
                if (pass < 2u && prev_art != 0u && c->artist_id == prev_art)
                    continue;
                if (pass == 0u) {
                    uint32_t ac = 0u, bc = 0u;
                    for (uint32_t k = 0u; k < out_cnt; k++) {
                        if (c->artist_id != 0u && rw->out_art[k] == c->artist_id) ac++;
                        if (c->album_id != 0u && rw->out_alb[k] == c->album_id) bc++;
                    }
                    if (ac >= 2u || bc >= 2u) continue;
                }
                if (c->score > best_score) {
                    best_score = c->score;
                    best_idx = (int32_t)j;
                }
            }
        }
        if (best_idx < 0) break;
        radio_cand_t *chosen = &rw->pool[(uint32_t)best_idx];
        chosen->used = 1u;
        rw->out_tr[out_cnt]  = chosen->tr;
        rw->out_art[out_cnt] = chosen->artist_id;
        rw->out_alb[out_cnt] = chosen->album_id;
        rw->out_gen[out_cnt] = chosen->genre_id;
        prev_art = chosen->artist_id;
        out_cnt++;
    }

    /* Allocate GeniusPlaylist object (0x50 bytes) */
    uint8_t *gp = FN_ALLOC(0x50u);
    if (!is_sdram_ptr(gp)) {
        diag->status = 4u;
        return 2u;
    }
    FN_GP_CTOR(gp, 0u, pid_lo, pid_hi, out_cnt, 1u);

    /* Create in-RAM Playlist */
    void *new_pl = (void *)0;
    if (FN_CREATE_PL(tdat, 0x66696C65u, 0u, 0u, &new_pl) != 0 || !is_sdram_ptr(new_pl)) {
        FN_GP_DTOR(gp);
        FN_FREE(gp);
        diag->status = 5u;
        return 2u;
    }
    for (uint32_t i = 0u; i < 32u; i++)
        rw->pl_name[i] = 0u;
    FN_SET_PL_NAME(new_pl, rw->pl_name);
    if (FN_ATTACH_PL((uint8_t *)new_pl + 0x48u, sdb + 0xF04u) != 0) {
        FN_GP_DTOR(gp);
        FN_FREE(gp);
        diag->status = 6u;
        return 2u;
    }
    *((uint8_t *)new_pl + 0x18Cu) |= 0x80u;
    *(uint32_t *)((uint8_t *)new_pl + 0x218u) = *(const uint32_t *)(seed_tr + 0x110u);
    *(uint32_t *)((uint8_t *)new_pl + 0x21Cu) = *(const uint32_t *)(seed_tr + 0x114u);

    /* Wrap new_pl into gp + 0x14 (PlaylistRef) */
    uint32_t tmp_ref[8];
    for (uint32_t i = 0u; i < 8u; i++) tmp_ref[i] = 0u;
    FN_PLREF_INIT(tmp_ref, new_pl, 0u);
    FN_PLREF_ASSIGN(gp + 0x14u, tmp_ref);
    FN_PLREF_DTOR(tmp_ref);

    /* Append all selected TrackRecords */
    uint32_t appended = 0u;
    for (uint32_t i = 0u; i < out_cnt; i++) {
        FN_PL_APPEND_TR(new_pl, rw->out_tr[i], 0u);
        appended++;
    }

    /* Mark complete and install into genius_mgr + 0x2C */
    *(uint32_t *)(gp + 0x08u) = appended;
    *(uint32_t *)(gp + 0x0Cu) = 1u;
    *(uint8_t  *)(gp + 0x10u) = 1u;
    *(uint8_t **)(genius_mgr + 0x2Cu) = gp;

    /* Compute diagnostics */
    uint32_t uniq = 0u, b2b = 0u, sg = 0u;
    for (uint32_t i = 0u; i < out_cnt; i++) {
        if (i > 0u && rw->out_art[i] != 0u && rw->out_art[i] == rw->out_art[i - 1u])
            b2b++;
        if (seed_gen != 0u && rw->out_gen[i] == seed_gen)
            sg++;
        int seen = 0;
        for (uint32_t k = 0u; k < i; k++) {
            if (rw->out_art[k] == rw->out_art[i]) { seen = 1; break; }
        }
        if (!seen) uniq++;
    }
    diag->queue_len = appended;
    diag->uniq_artists = uniq;
    diag->b2b_artists = b2b;
    diag->same_genre = sg;
    diag->elapsed_us = USEC_TIMER - t0;
    diag->status = 0u;
    return 0u;
}
