/*
 * iPod Video 5G/5.5G v1.3 (Firmware-13.6.3) modular C/ARM hooks.
 *
 * Patches:
 *   PATCH_HOLDSELECT:
 *     - Keep KEY_SELECT press-and-hold threshold at stock 500 ms on 5G (mini uses 0.7 s).
 *     - Suppress 'kP&H' for KEY_SELECT everywhere (disables On-The-Go add).
 *     - When Now Playing is the active screen, toggle current track rating 5 stars (100) <-> unrated (0).
 *   PATCH_HARNESS:
 *     - Measurement-only A/B timing & feature verification harness (scripted keys + USB SCSI F7 52).
 */

#include <stdint.h>
#include "stock_5g_v13.h"
#ifdef TRANSITION_TRACE
static void xfade_failure_observe(uint32_t reason, uint32_t pcmq, uint32_t site);
#define XFADE_GUARD_FAILURE(reason,pcmq) xfade_failure_observe(reason,pcmq,__LINE__)
#endif
#include "snappy_xfade_guards.h"
#include "snappy_preferences.h"
#include "snappy_np_time.h"
#include "snappy_declick.h"
#ifdef PATCH_MAIN_PLAYLISTS

static int is_sdram_ptr(const void *p);
#ifdef PATCH_MAIN_PLAYLISTS
#include "main_playlists.h"
#endif
#endif
#line 23

#if defined(PATCH_SHUFFLELIKED) && defined(PATCH_HOLDSELECT) && defined(PATCH_LIKED) && defined(PATCH_RADIO) && defined(PATCH_MENU_CLEANUP) && defined(PATCH_HIDE_NONMUSIC)
#define PATCH_GROUP_MENUS
#endif

extern uint32_t __patch_text_start;
extern uint32_t __patch_text_end;
extern uint32_t __patch_init_zero_start;
extern uint32_t __patch_init_zero_end;
extern uint32_t __patch_xfade_zero_start;
extern uint32_t __patch_xfade_zero_end;

#define SNAPPY_INIT_ZERO       __attribute__((section(".bss.init_zero")))
#define SNAPPY_INIT_ZERO_XFADE __attribute__((section(".bss.xfade_init_zero")))

static int ui_is_up(void);
#ifdef PATCH_GROUP_SETTINGS
static void group_preferences_post_dispatch(uint32_t event_tag);
static void group_preferences_init_post_commit(void);
#endif
#if defined(SETTINGS_TRACE) && defined(PATCH_GROUP_SETTINGS)
static void settings_group_snapshot(void);
static uint16_t settings_group_sense(uint32_t page);
#endif

#ifdef TRANSITION_TRACE
static uint32_t g_ui_snapshot_mmv;
static void ui_snapshot_init(void);
static void ui_snapshot_publish(void);
#endif
#include "snappy_incident.h"
#include "snappy_transition_trace.h"

#ifdef SETTINGS_TRACE
/* TEST only: fixed NOLOAD uncached page tail, outside all boot clear ranges.
 * Freeze on exception; retain across Reset until verified next-boot export. */
static uint32_t settings_trace_quiet;
struct settings_trace {
    uint32_t magic, sequence, frozen, kind;
    uint32_t regs[14], spsr;
    uint32_t events[64][6];
    uint32_t caller_sp, caller_lr, build_pc;
    uint32_t stack[64];
};
static volatile struct settings_trace settings_trace
    __attribute__((section(".settings_trace"),used));
static void __attribute__((noinline)) settings_step(uint32_t kind,uint32_t a,uint32_t b,uint32_t c) {
    if (!ui_is_up()) return;
    if(settings_trace_quiet && kind<=3u) return;
    volatile struct settings_trace *t=&settings_trace;
    if(t->magic!=0x53303835u || t->frozen) return;
    uint32_t n=t->sequence;
    volatile uint32_t *e=t->events[n&63u];
    e[0]=n; e[1]=kind; e[2]=a; e[3]=b; e[4]=c;
    e[5]=(uint32_t)__builtin_return_address(0);
    t->sequence=n+1u;
}
void settings_fault_record(const uint32_t *frame,uint32_t kind);
static void settings_trace_arm(void) {
    if (!ui_is_up()) return;
    volatile struct settings_trace *t=&settings_trace;
    if(t->magic==0x53303835u) return;
    t->sequence=0u;t->frozen=0u;t->kind=0u;
    t->caller_sp=0u;t->caller_lr=0u;t->build_pc=(uint32_t)settings_fault_record;
    t->magic=0x53303835u;
}
/* Capture the interrupted SVC/user bank without using its stack. IRQ/FIQ
 * stay masked during the bank switch; restore the exception bank before BX. */
static void __attribute__((naked,noinline,used)) settings_caller_bank(uint32_t *out,uint32_t mode) {
    __asm__ volatile("mrs r2, cpsr\n\t"
                     "and r1, r1, #0x1f\n\t"
                     "cmp r1, #0x10\n\t"
                     "moveq r1, #0x1f\n\t"
                     "cmp r1, #0x13\n\t"
                     "cmpne r1, #0x1f\n\t"
                     "bxne lr\n\t"
                     "bic r3, r2, #0x1f\n\t"
                     "orr r3, r3, r1\n\t"
                     "orr r3, r3, #0xc0\n\t"
                     "msr cpsr_c, r3\n\t"
                     "mov r1, sp\n\t"
                     "str r1, [r0]\n\t"
                     "mov r1, lr\n\t"
                     "str r1, [r0, #4]\n\t"
                     "msr cpsr_c, r2\n\t"
                     "bx lr\n\t");
    (void)out; (void)mode;
}
void __attribute__((used,noinline)) settings_fault_record(const uint32_t *frame,uint32_t kind) {
    if (!ui_is_up()) return;
    volatile struct settings_trace *t=&settings_trace;
    if(t->magic!=0x53303835u || t->frozen) return;
    for(uint32_t i=0u;i<14u;i++) t->regs[i]=frame[i];
    uint32_t ps;__asm__ volatile("mrs %0, spsr":"=r"(ps));
    t->spsr=ps;t->kind=kind;
    t->caller_sp=0u;t->caller_lr=0u;
    t->build_pc=(uint32_t)settings_fault_record;
    for(uint32_t i=0u;i<64u;i++) t->stack[i]=0u;
    t->frozen=1u; /* retain the primary frame even if optional stack capture faults */
    settings_caller_bank((uint32_t *)&t->caller_sp,ps);
    t->build_pc=(uint32_t)settings_fault_record;
    uint32_t sp=t->caller_sp;
    for(uint32_t i=0u;i<64u;i++)
        t->stack[i]=(sp>=0x10000000u && sp<=0x13ffff00u && !(sp&3u))
            ? ((const volatile uint32_t *)sp)[i] : 0u;
    t->frozen=1u;
}
/* Preserve arguments and incoming LR, then tail-call the original handler.
 * Its return flags (including carry) and original exception behavior survive. */
void __attribute__((naked)) hook_settings_fault(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\n\t"
                     "bl settings_fault_record\n\t"
                     "pop {r0-r3,ip,lr}\n\t"
                     "ldr pc, [pc, #-4]\n\t.word 0x00090494\n\t");
}
/* Diagnostic file I/O is compiled only for SETTINGS_TRACE. */
#include "settings_fault_file.h"
#define SETTINGS_STEP(k,a,b,c) settings_step(k,(uint32_t)(a),(uint32_t)(b),(uint32_t)(c))
#else
#define SETTINGS_STEP(k,a,b,c) ((void)0)
#endif

#ifndef SNAPPY_VERSION_STR
#define SNAPPY_VERSION_STR "snappy0.9"
#endif

static struct {
    const uint8_t *np_view_5fce;
    const uint8_t *np_view_63c4;
    void *res_mgr;
    volatile uint32_t tb_icon_state;
    volatile uint8_t hold_sel_consumed;
    volatile uint8_t np_popup_pending;
    volatile uint8_t track_filter;
    volatile uint8_t star_drawn; /* legacy LCD flag; native presence is pixel-derived */
    uint8_t saved_db_valid;
    volatile uint8_t main_menu_reloaded;
#ifdef PATCH_LIVE_FB
    volatile uint8_t np_overlay_off; /* TEST comparison control; former padding */
#endif
    volatile uint8_t np_canvas_ready; /* stock NP full paint completed */
} g SNAPPY_INIT_ZERO;

static failsafe_boot_latch_t SNAPPY_INIT_ZERO g_boot_latch;
#ifdef PATCH_CROSSFADE
static snappy_np_time_t SNAPPY_INIT_ZERO g_np_time;
static void np_time_sync_ui(void);
#endif

#define g_np_view_5fce       (g.np_view_5fce)
#define g_np_view_63c4       (g.np_view_63c4)
#define g_hold_sel_consumed  (g.hold_sel_consumed)
#define g_np_popup_pending   (g.np_popup_pending)
#define g_track_filter       (g.track_filter)
#define g_res_mgr            (g.res_mgr)
#define g_star_drawn         (g.star_drawn)
#define g_tb_icon_state      (g.tb_icon_state)
#define g_saved_db_valid     (g.saved_db_valid)
#ifdef PATCH_LIVE_FB
#define np_overlay_enabled() (g.np_overlay_off == 0u)
#else
#define np_overlay_enabled() 1
#endif

#ifdef PATCH_HOLDSELECT
static uint8_t *g_popup_tr SNAPPY_INIT_ZERO;
static volatile uint8_t SNAPPY_INIT_ZERO g_popup_liked;
static volatile uint8_t SNAPPY_INIT_ZERO g_popup_saved_filter;
static struct {
    uint32_t c34, c88, c8c, c90;
    uint8_t  c38;
} g_saved_db;
static struct {
    uint32_t menu,list,db,generation,entries,count,row,pending,valid,menu_id,mmv;
} g_popup_origin;
static void browse_origin_capture(void *mmv);
static void browse_origin_restore(void);
static void browse_origin_bind_snapshot(void);
static void __attribute__((noinline)) browse_origin_select(void *list,int row) {
    /* Restored DB arrays precede widget range refresh on single-album Back. */
    ((void (*)(void *,int,int))0x002395c8u)(list,(int)g_popup_origin.count,1);
    ((void (*)(void *,int,int))0x0023958cu)(list,row,1);
}
static uint16_t g_filter_u16_pstr[256]; /* [0]=char_len (0..255), [1..len]=UTF-16LE (512 B for 0x9f0c4) */
#ifdef PATCH_ALBUM_ARTIST
static uint16_t g_filter_alb_art_pstr[256]; /* non-compilation eff_artist for Browse Album disambiguation */
#endif
static char g_browse_title[192];
static void clear_db_browse_caches(void);
static int get_setting_vis(uint32_t sid);
static uint32_t g_popup_vtable[72];
static uint32_t g_popup_menu_buf[1u + 5u * 10u];
static const char k_str_popup_title[]   = "Options";
static const char k_str_like[]          = "Like";
static const char k_str_unlike[]        = "Unlike";
static const char k_str_browse_artist[] = "Browse Artist";
static const char k_str_browse_album[]  = "Browse Album";
static const char k_str_hold_select[]   = "Hold Select";
#ifdef PATCH_RADIO
static const char k_str_start_radio[]   = "Start Radio";
static void start_radio_from_tr(uint8_t *seed_tr);
#endif
#endif

#ifdef PATCH_ALBUM_ARTIST
static void alb_sort_top_albums_unified(uint8_t *db);
static void alb_sort_artist_albums_by_year(uint8_t *db);
static void alb_sort_recently_added(uint8_t *db);
void        hook_tr_get_eff_artist(uint8_t *tr, const uint16_t **out_s, uint32_t *out_len);
#endif

#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_HIDE_NONMUSIC)
#define FILTER_NONE           0u
#define FILTER_LIKED          1u
#define FILTER_ARTIST         2u
#define FILTER_ALBUM          3u
#define FILTER_RECENTLY_ADDED 4u

#define TAG_MENU             0x4d656e75u /* 'Menu' */
#define TAG_STR              0x53747220u /* 'Str ' */
#define MENU_ID_MAIN          0x00005e1eu
#define MENU_ID_MUSIC         0x00005f78u
#define MENU_ID_SETTINGS      0x00006016u
#define MENU_ID_SETTINGS_MAIN 0x00006018u
#define POPUP_MENU_VIEW_ID      0x00005f77u
#define CMD_SONGS             0x00004106u
#define CMD_ALBUMS            0x0000415au
#define CMD_COMPILATIONS      0x0000415eu
#define CMD_PODCASTS          0x0000417au
#define CMD_COMPOSERS         0x00004136u
#define CMD_AUDIOBOOKS        0x000040e2u
#define CMD_SHUFFLE_SONGS     0x00003f8au
#define CMD_LIKED             0x00007ffau
#define CMD_RECENTLY_ADDED    0x00007ff8u
#define CMD_SHUFFLE_LIKED     0x00007ff6u
#define CMD_POPUP_LIKE        0x00007ff0u
#define CMD_POPUP_ARTIST      0x00007ff2u
#define CMD_POPUP_ALBUM       0x00007ff4u
#define CMD_POPUP_RADIO       0x00007feau
#define ITEM_PODCASTS_ID      0x00005a07u
/* Stock FindItem(type=3) sign-extends the descriptor's 16-bit string ID.
 * An unsigned 0xff7e misses the row; SetItemVisible then dereferences NULL. */
#define ITEM_COMPOSERS_ID     0xffffff7eu
#define ITEM_AUDIOBOOKS_ID    0x00006440u
#define SETTINGS_COMPILATIONS_W7 0x600060b9u
#define STR_LIKED_ID          0x00007ffbu
#define STR_SHUFFLE_LIKED_ID  0x00007ff9u
#define STR_POPUP_TITLE_ID    0x00007fe0u
#define STR_LIKE_ID           0x00007fe1u
#define STR_UNLIKE_ID         0x00007fe2u
#define STR_BROWSE_ARTIST_ID  0x00007fe3u
#define STR_BROWSE_ALBUM_ID   0x00007fe4u
#define STR_HOLD_SELECT_ID    0x00007fe5u
#define STR_PODCASTS_ID       0x00007fe6u
#define STR_COMPOSERS_ID      0x00007fe7u
#define STR_START_RADIO_ID    0x00007fe9u
#define STR_CROSSFADE_ID      0x00007feau
#define STR_RECENTLY_ADDED_ID 0x00007febu
#define SETTING_SHUFFLE_LIKED 0x00005f7fu /* unused Main Menu slot 3 -> prefs+0xb34 bit 29 (0=On) */
#define SETTING_LIKED         0x00005f90u /* unused Main Menu slot 20 -> prefs+0xb34 bit 30 (0=On) */
#define SETTING_HOLD_SELECT   0x00005f92u /* unused Main Menu slot 22 -> prefs+0xb34 bit 31 (0=On) */
#define SETTING_AUDIOBOOKS    0x00005f97u /* stock Settings > Main Menu > Audiobooks -> prefs+0xb34 bit 18 */
#define SETTING_PODCASTS      0x00005f9au /* enabled setting slot -> prefs+0xb57 bit 0 (0=Off, 1=On) */
#define SETTING_COMPOSERS     0x00005f9bu /* enabled setting slot -> prefs+0xb57 bit 1 (0=Off, 1=On) */
#define SETTING_CROSSFADE     0x00005f9cu /* enabled setting slot -> prefs+0xb57 bits 4..5 (0=Off,1=2s,2=4s,3=6s) */
#define SETTING_RADIO         0x00005f9du /* enabled setting slot -> prefs+0xb57 bit 3 (0=On, 1=Off) */
#define EXTRA_BIT_PODCASTS    0x01u
#define EXTRA_BIT_COMPOSERS   0x02u
#define EXTRA_BIT_RADIO_OFF   0x08u
#define EXTRA_MASK_XFADE      0x30u
#define EXTRA_SHIFT_XFADE     4u
#define EXTRA_BIT_NONMUSIC_MIG 0x80u      /* one-time migration done flag in prefs+0xb57 */
#define NONMUSIC_MAIN_MASK    0x05f73fc0u /* Photos/Videos/Extras/Clock/Games/Contacts/Calendar/Notes/Stopwatch/ScreenLock/Sleep/Backlight/Audiobooks/Podcasts/Compilations */
#define MASK_SHUFFLE_LIKED    0x20000000u
#define MASK_LIKED            0x40000000u
#define MASK_HOLD_SELECT      0x80000000u

#ifdef PATCH_LIKED
static const char k_str_liked[] = "Liked";
#endif
#ifdef PATCH_MENU_CLEANUP
static const char k_str_podcasts[] = "Music: Podcasts";
static const char k_str_composers[] = "Music: Composers";
#endif
#ifdef PATCH_CROSSFADE
static const char k_str_crossfade[] = "Crossfade";
static const char k_str_xfade_2s[]  = "2 s";
static const char k_str_xfade_4s[]  = "4 s";
static const char k_str_xfade_6s[]  = "6 s";
static uint8_t SNAPPY_INIT_ZERO g_xfade_val_override;
#endif
#if defined(PATCH_LIKED) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_HIDE_NONMUSIC)
static uint32_t g_music_menu_buf[1u + 16u * 10u];
#endif
#if defined(PATCH_LIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_RADIO)
static uint32_t g_settings_menu_buf[1u + 32u * 10u];
#endif
#ifdef PATCH_SHUFFLELIKED
static const char k_str_shuffle_liked[] = "Shuffle Liked";
#ifdef PATCH_MAIN_PLAYLISTS
/* clone_menu_insert accepts 34 stock rows, plus Shuffle Liked and Recently Added. */
#define MPL_MAIN_CAP (34u + 2u + MPL_SLOT_COUNT)
static uint32_t g_main_menu_buf[1u + MPL_MAIN_CAP * 10u];
#else
static uint32_t g_main_menu_buf[1u + 36u * 10u];
#endif
#line 323
static uint32_t g_settings_main_buf[1u + 40u * 10u];
#endif
#ifdef PATCH_ALBUM_ARTIST
static const char k_str_recently_added[] = "Recently Added";
#endif
#endif

#ifdef PATCH_NOWPLAYING_STAR
/* Classic 7G-style Now Playing (native stock fonts + original 13x13 grey stars):
 * - 136x136 album art on the left (x=18..153 inside the frame at x=17..154) from 200x200 ithmb (format 8)
 * - Right text column (x=163..310) using stock Pixo StringViews & Type 0x5e9e/0x5e9f (font 0x5e3c):
 *     Title (y=55..76), Artist (y=77..98), Album (y=99..120), 5-star row (y=125..137), N of M (y=144..164)
 * - 5-star row: original 13x13 anti-aliased #565656 five-point star on white
 *     at x=163..239, y=125..137 (pitch 16 px) when Liked (rating==100), blank white otherwise
 * - Title-bar icons: stock Video BMap 0x5ecb (Shuffle), 0x5ec9 (Repeat All), 0x5eca (Repeat One),
 *     21x19 at native 1:1 size, multiply-blended onto the stock title bar next to battery
 */
#define STAR_X0     163u
#define STAR_Y0     125u
#define STAR_W      13u
#define STAR_H      13u
#define STAR_PITCH  16u
#define STAR_ROW_W  (4u * STAR_PITCH + STAR_W) /* 77 px: x=163..239 */

/* Original 13x13 five-point star (2 bits/px: 0=#ffffff, 1=#c8c8c8, 2=#8e8e8e, 3=#565656) */
static const uint16_t k_star_pal[4] = { 0xffffu, 0xce59u, 0x8c71u, 0x52aau };
static const uint8_t k_star_13x13[13][13] = {
    { 0,0,0,0,0,0,2,0,0,0,0,0,0 },
    { 0,0,0,0,0,1,3,1,0,0,0,0,0 },
    { 0,0,0,0,0,2,3,2,0,0,0,0,0 },
    { 0,0,0,0,1,3,3,3,1,0,0,0,0 },
    { 1,2,2,3,3,3,3,3,3,3,2,2,1 },
    { 0,1,3,3,3,3,3,3,3,3,3,1,0 },
    { 0,0,1,3,3,3,3,3,3,3,1,0,0 },
    { 0,0,0,2,3,3,3,3,3,2,0,0,0 },
    { 0,0,0,3,3,3,3,3,3,3,0,0,0 },
    { 0,0,1,3,3,3,1,3,3,3,1,0,0 },
    { 0,0,2,3,3,1,0,1,3,3,2,0,0 },
    { 0,1,3,2,0,0,0,0,0,2,3,1,0 },
    { 0,1,1,0,0,0,0,0,0,0,1,1,0 },
};

#define TB_ICON_X0  238u
#define TB_ICON_Y0  4u
#define TB_ICON_W   47u  /* [238..284] covers both 21 px slots + clean right margin before battery @ 287 */
#define TB_ICON_H   19u
#define TB_SLOT_R_X 262u
#define TB_SLOT_L_X 238u
#define TB_BG_COL_X 235u /* plain title-bar gradient right of centered title text */

#define ART136_MAX  136u

static uint16_t g_art136_buf[ART136_MAX * ART136_MAX];
static const void *g_art136_last_src SNAPPY_INIT_ZERO;
static uint32_t SNAPPY_INIT_ZERO g_art136_last_w;
static uint32_t SNAPPY_INIT_ZERO g_art136_last_h;
static uint32_t SNAPPY_INIT_ZERO g_art136_last_fp;

#ifdef PATCH_LIVE_FB
struct art_diag_t {
    uint32_t calls;
    uint32_t scale_calls;
    uint32_t cache_hits;
    uint32_t last_scale_us;
    uint32_t max_scale_us;
    uint32_t last_setup_us;
    uint32_t last_total_us;
    uint32_t last_src_w;
    uint32_t last_src_h;
    uint32_t last_dst_w;
    uint32_t last_dst_h;
};
struct art_diag_t SNAPPY_INIT_ZERO g_art_diag;
#endif

static uint32_t udiv32(uint32_t n, uint32_t d) {
    if (d == 0u) return 0u;
    uint32_t q = 0u, r = 0u;
    for (int i = 31; i >= 0; i--) {
        r = (r << 1) | ((n >> i) & 1u);
        if (r >= d) {
            r -= d;
            q |= (1u << i);
        }
    }
    return q;
}

/* Decorations never submit LCD work. A stock dirty rectangle owns every
 * displayed pixel; NULL is reserved for pre-dispatch transition cleanup. */
static int overlay_pixel_in_rect(const int32_t *clip, uint32_t x, uint32_t y) {
    return !clip || ((int32_t)y >= clip[0] && (int32_t)x >= clip[1] &&
                     (int32_t)y < clip[2] && (int32_t)x < clip[3]);
}

/* One rasterizer; all destinations are validated native RGB565 GCs. */
static void __attribute__((noinline, noipa)) blit_star(uint16_t *pixels, uint32_t stride, int32_t ox, int32_t oy,
                      int liked, const int32_t *clip, int swapped) {
    for (uint32_t y = STAR_Y0; y < STAR_Y0 + STAR_H; ++y) {
        for (uint32_t x = STAR_X0; x < STAR_X0 + STAR_ROW_W; ++x) {
            if (!overlay_pixel_in_rect(clip, x, y)) continue;
            uint32_t sx = x - STAR_X0;
            uint32_t star = sx / STAR_PITCH;
            uint32_t dx = sx - star * STAR_PITCH;
            uint16_t color = 0xffffu;
            if (liked && star < 5u && dx < STAR_W)
                color = k_star_pal[k_star_13x13[y - STAR_Y0][dx]];
            if (swapped) color = (uint16_t)((color << 8) | (color >> 8));
            pixels[((int32_t)y + oy) * stride + (int32_t)x + ox] = color;
        }
    }
}

static void draw_tb_bmap(uint32_t x0, uint32_t src_addr, const int32_t *clip) {
    const uint16_t *src = (const uint16_t *)src_addr;
    uint16_t *fb = (uint16_t *)LCD_FB_ADDR + TB_ICON_Y0 * LCD_WIDTH;
    for (uint32_t dy = 0u; dy < TB_ICON_H; dy++, fb += LCD_WIDTH) {
        uint16_t bg = fb[TB_BG_COL_X];
        uint32_t br = (bg >> 11) & 31u;
        uint32_t bgc = (bg >> 5) & 63u;
        uint32_t bb = bg & 31u;
        const uint16_t *srow = src + dy * 22u; /* stride 22 px (rb=44) */
        for (uint32_t dx = 0u; dx < 21u; dx++) {
            uint16_t px = srow[dx];
            if (px != 0xffffu && overlay_pixel_in_rect(clip, x0 + dx, TB_ICON_Y0 + dy)) {
                uint32_t sr = (px >> 11) & 31u;
                uint32_t sg = (px >> 5) & 63u;
                uint32_t sb = px & 31u;
                uint32_t or_ = (sr * br + 15u) >> 5;
                uint32_t og_ = (sg * bgc + 31u) >> 6;
                uint32_t ob_ = (sb * bb + 15u) >> 5;
                fb[x0 + dx] = (uint16_t)((or_ << 11) | (og_ << 5) | ob_);
            }
        }
    }
}

static void __attribute__((noinline, noipa)) blit_titlebar_icons(void *a, uint32_t shuf, uint32_t rep, const int32_t *clip) {
    (void)a;
    uint16_t *fb = (uint16_t *)LCD_FB_ADDR + TB_ICON_Y0 * LCD_WIDTH;
    /* Restore exact stock title-bar gradient from x=TB_BG_COL_X on every row */
    for (uint32_t dy = 0u; dy < TB_ICON_H; dy++, fb += LCD_WIDTH) {
        uint16_t bg = fb[TB_BG_COL_X];
        for (uint32_t dx = 0u; dx < TB_ICON_W; dx++)
            if (overlay_pixel_in_rect(clip, TB_ICON_X0 + dx, TB_ICON_Y0 + dy))
                fb[TB_ICON_X0 + dx] = bg;
    }
    if (rep != 0u) {
        uint32_t rep_pix = (rep == 1u) ? STOCK_BMAP_REP_ONE_PIX : STOCK_BMAP_REP_ALL_PIX;
        draw_tb_bmap(TB_SLOT_R_X, rep_pix, clip);
        if (shuf != 0u)
            draw_tb_bmap(TB_SLOT_L_X, STOCK_BMAP_SHUFFLE_PIX, clip);
    } else if (shuf != 0u) {
        draw_tb_bmap(TB_SLOT_R_X, STOCK_BMAP_SHUFFLE_PIX, clip);
    }
    g_tb_icon_state = 0x8000u | ((shuf & 0xffu) << 8) | (rep & 0xffu);
}

/* Patched into NowPlaying artwork blit @ 0x1eb464 (replaces bl 0x205c84).
 * Downscales 200x200 ithmb (format 8) to 136x136 using a fast 2x2 RGB565 box filter
 * into g_art136_buf (cached by source pixel pointer -> 0 us on redraws).
 */
int ui_is_up(void);

int hook_np_art_blit(void *art_obj, void *dst_pixo_bmp) {
    if (!ui_is_up())
        return STOCK_ART_BLIT(art_obj, dst_pixo_bmp);
#ifdef PATCH_LIVE_FB
    uint32_t t0 = USEC_TIMER;
#endif
    uint32_t handle = *(const uint32_t *)((const uint8_t *)art_obj + 4u);
    if (handle == 0u)
        return 0;
    const uint16_t *src_base = (const uint16_t *)STOCK_ART_LOCK(handle);
    if (!src_base)
        return 0;

    uint32_t bmp_desc[10];
    for (uint32_t i = 0u; i < 10u; i++)
        bmp_desc[i] = 0u;
    bmp_desc[0] = (uint32_t)src_base;
    int fmt_id = *(const int16_t *)((const uint8_t *)art_obj + 8u);
    STOCK_ART_FMT_INFO(&bmp_desc[2], fmt_id);

    int32_t src_l = *(const int32_t *)((const uint8_t *)art_obj + 12u);
    int32_t src_t = *(const int32_t *)((const uint8_t *)art_obj + 16u);
    int32_t src_r = *(const int32_t *)((const uint8_t *)art_obj + 20u);
    int32_t src_b = *(const int32_t *)((const uint8_t *)art_obj + 24u);
    uint32_t src_w = (src_r > src_l) ? (uint32_t)(src_r - src_l) : 0u;
    uint32_t src_h = (src_b > src_t) ? (uint32_t)(src_b - src_t) : 0u;
    uint32_t src_stride = bmp_desc[4] >> 1; /* bmp_desc[4] = rowbytes -> pixels per row */

#ifdef PATCH_LIVE_FB
    g_art_diag.calls++;
    g_art_diag.last_src_w = src_w;
    g_art_diag.last_src_h = src_h;
#endif

    if (src_w > 0u && src_h > 0u && (src_w > ART136_MAX || src_h > ART136_MAX)) {
        uint32_t dst_w, dst_h;
        if (src_w >= src_h) {
            dst_w = ART136_MAX;
            dst_h = udiv32(src_h * ART136_MAX + (src_w >> 1), src_w);
            if (dst_h < 1u) dst_h = 1u;
            if (dst_h > ART136_MAX) dst_h = ART136_MAX;
        } else {
            dst_h = ART136_MAX;
            dst_w = udiv32(src_w * ART136_MAX + (src_h >> 1), src_h);
            if (dst_w < 1u) dst_w = 1u;
            if (dst_w > ART136_MAX) dst_w = ART136_MAX;
        }
#ifdef PATCH_LIVE_FB
        g_art_diag.last_dst_w = dst_w;
        g_art_diag.last_dst_h = dst_h;
#endif

        const uint16_t *src_origin = src_base + (uint32_t)src_t * src_stride + (uint32_t)src_l;
        uint32_t fp = ((uint32_t)src_origin[0] << 16) ^
                      (uint32_t)src_origin[(src_h >> 1) * src_stride + (src_w >> 1)] ^
                      ((uint32_t)src_origin[(src_h >> 2) * src_stride + (src_w * 3u >> 2)] << 8) ^
                      (uint32_t)src_origin[(src_h - 1u) * src_stride + (src_w - 1u)];
        if (src_base != g_art136_last_src || src_w != g_art136_last_w ||
            src_h != g_art136_last_h || fp != g_art136_last_fp) {
#ifdef PATCH_LIVE_FB
            uint32_t ts0 = USEC_TIMER;
#endif
            uint32_t step_x = udiv32(src_w << 16, dst_w);
            uint32_t step_y = udiv32(src_h << 16, dst_h);
            uint16_t *dst = g_art136_buf;
            uint32_t acc_y = step_y >> 1;
            for (uint32_t dy = 0u; dy < dst_h; dy++, acc_y += step_y) {
                const uint16_t *r0 = src_origin + (acc_y >> 16) * src_stride;
                uint32_t acc_x = step_x >> 1;
                uint16_t *d = dst;
                uint16_t *dend = dst + dst_w;
                while (d < dend) {
                    *d++ = r0[acc_x >> 16];
                    acc_x += step_x;
                }
                dst = dend;
            }
#ifdef PATCH_LIVE_FB
            uint32_t scale_us = USEC_TIMER - ts0;
            g_art_diag.scale_calls++;
            g_art_diag.last_scale_us = scale_us;
            if (scale_us > g_art_diag.max_scale_us)
                g_art_diag.max_scale_us = scale_us;
#endif
            g_art136_last_src = src_base;
            g_art136_last_w = src_w;
            g_art136_last_h = src_h;
            g_art136_last_fp = fp;
        }
#ifdef PATCH_LIVE_FB
        else {
            g_art_diag.cache_hits++;
        }
#endif

        bmp_desc[0] = (uint32_t)g_art136_buf;
        bmp_desc[2] = dst_w;
        bmp_desc[3] = dst_h;
        bmp_desc[4] = dst_w * 2u; /* rowbytes */
        bmp_desc[6] = 0u;
        bmp_desc[7] = 0u;
    } else {
        bmp_desc[2] = src_w;
        bmp_desc[3] = src_h;
        bmp_desc[6] = (uint32_t)src_t;
        bmp_desc[7] = (uint32_t)src_l;
#ifdef PATCH_LIVE_FB
        g_art_diag.last_dst_w = src_w;
        g_art_diag.last_dst_h = src_h;
#endif
    }

#ifdef PATCH_LIVE_FB
    uint32_t t_setup0 = USEC_TIMER;
#endif
    STOCK_BMP_SETUP(bmp_desc, dst_pixo_bmp);
#ifdef PATCH_LIVE_FB
    uint32_t t_end = USEC_TIMER;
    g_art_diag.last_setup_us = t_end - t_setup0;
    g_art_diag.last_total_us = t_end - t0;
#endif
    return 1;
}

/* Patched into NowPlaying artwork placeholder @ 0x1eb58c (replaces bl 0x13b670).
 * Keeps the 0x63c7 placeholder box at 136x136 while art loads so there is zero layout jump.
 */
void hook_np_art_placeholder(void *dst_pixo_bmp, uint32_t *desc, int a2, int a3) {
    if (!ui_is_up()) {
        STOCK_BMP_PLACEHOLDER(dst_pixo_bmp, desc, a2, a3);
        return;
    }
    if (desc != (uint32_t *)0) {
        uint32_t w = desc[4];
        uint32_t h = desc[5];
        if (w > 0u && w <= 100u && h > 0u && h <= 100u) {
            if (w >= h) {
                desc[4] = ART136_MAX;
                desc[5] = udiv32(h * ART136_MAX + (w >> 1), w);
                if (desc[5] < 1u) desc[5] = 1u;
            } else {
                desc[5] = ART136_MAX;
                desc[4] = udiv32(w * ART136_MAX + (h >> 1), h);
                if (desc[4] < 1u) desc[4] = 1u;
            }
        }
    }
    STOCK_BMP_PLACEHOLDER(dst_pixo_bmp, desc, a2, a3);
}

static uint32_t g_np_view_buf[2][128];
static uint32_t SNAPPY_INIT_ZERO g_np_view_slot;

/* Clone a Now Playing 'View' resource, upgrading Artist (0x63be) and Album (0x63bf)
 * from StaticText (0x1580, 0x5c B) to ScrollingText (0x3180, 0x6c B) with Title's
 * native marquee parameters {0x8c, 5000, 4, 25}. All other views/lists are untouched.
 */
static void *maybe_clone_np_view_marquee(void *res) {
    const uint32_t *src = (const uint32_t *)res;
    uint32_t cnt = src[0];
    if (cnt < 3u || cnt > 6u)
        return res;
    const uint32_t *p = src + 1u;
    int has_target = 0;
    uint32_t total_words = 1u;
    for (uint32_t i = 0u; i < cnt; i++) {
        uint32_t sz = p[0];
        if ((sz & 3u) != 0u || sz < 16u || sz > 256u)
            return res;
        uint32_t nw = sz >> 2;
        if (sz == 0x5cu && p[1] == 0x00001580u && p[2] == 0x53747220u &&
            (p[3] == 0x000063beu || p[3] == 0x000063bfu)) {
            has_target = 1;
            total_words += 1u + nw + 4u;
        } else {
            total_words += 1u + nw;
        }
        p += 1u + nw;
    }
    if (!has_target || total_words > 128u)
        return res;
    uint32_t *dst = g_np_view_buf[g_np_view_slot & 1u];
    g_np_view_slot++;
    dst[0] = cnt;
    uint32_t *out = dst + 1u;
    p = src + 1u;
    for (uint32_t i = 0u; i < cnt; i++) {
        uint32_t sz = p[0];
        uint32_t nw = sz >> 2;
        if (sz == 0x5cu && p[1] == 0x00001580u && p[2] == 0x53747220u &&
            (p[3] == 0x000063beu || p[3] == 0x000063bfu)) {
            *out++ = 0x6cu;
            *out++ = 0x00003180u;
            for (uint32_t k = 2u; k <= nw; k++)
                *out++ = p[k];
            *out++ = 0x0000008cu;
            *out++ = 5000u;
            *out++ = 4u;
            *out++ = 25u;
        } else {
            for (uint32_t k = 0u; k <= nw; k++)
                *out++ = p[k];
        }
        p += 1u + nw;
    }
    return (void *)dst;
}
#endif

#if defined(PATCH_BOOT_GUARD) || defined(PATCH_CROSSFADE) || defined(PATCH_LIVE_FB) || defined(PATCH_HARNESS)
static inline uint32_t xfade_irq_save(void) {
    uint32_t cpsr, tmp;
    __asm__ volatile(
        "mrs %0, cpsr\n\t"
        "orr %1, %0, #0xc0\n\t"
        "msr cpsr_c, %1"
        : "=r"(cpsr), "=r"(tmp)
        :
        : "memory"
    );
    return cpsr;
}

static inline void xfade_irq_restore(uint32_t cpsr) {
    __asm__ volatile("msr cpsr_c, %0" : : "r"(cpsr) : "memory");
}
#endif

static int __attribute__((noinline)) is_sdram_ptr(const void *p) {
    /* Forward-declared at file top for main_playlists.h */
#line 716
    uint32_t a = (uint32_t)p;
    /* PP5022 stock map: cached [0x10000000,0x14000000), uncached
     * [0x14000000,0x18000000). */
    return ((a >> 27) == 2u) && ((a & 3u) == 0u);
}

/* Validate a complete stock object/array without crossing a physical alias. */
static int is_sdram_span(const void *p, uint32_t bytes) {
    uint32_t address = (uint32_t)p;
    if (!is_sdram_ptr(p)) return 0;
    uint32_t end = address < 0x14000000u ? 0x14000000u : 0x18000000u;
    return bytes <= end - address;
}

int __attribute__((noinline, used)) ui_is_up(void) {
    uint32_t ready_addr = STOCK_UI_READY_500_ADDR;
    uint32_t once_addr = FAILSAFE_BOOT_ONCE_LATCH_ADDR;
    /* Stock startup 0x240: CPU=0x55, COP=0xaa. Separate D-caches do not
     * snoop: COP must read the RAM aliases published by CPU at UI commit. */
    if (*(const volatile uint8_t *)0x60000000u == 0xaau) {
        ready_addr |= 0x04000000u;
        once_addr |= 0x04000000u;
    }
    /* Keep the two stock gate addresses explicit for the COP ELF audit. */
    __asm__ volatile ("" : "+r" (ready_addr), "+r" (once_addr));
    return *(const volatile uint32_t *)once_addr == FAILSAFE_BOOT_ONCE_LATCH_MAGIC &&
        *(const volatile uint32_t *)ready_addr == FAILSAFE_UI_READY_WORD;
}

#if defined(PATCH_BOOT_GUARD) || defined(PATCH_CROSSFADE)
#ifdef PATCH_CROSSFADE
extern uint8_t *volatile g_xfade_pdata;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_session_disabled;
static int xfade_bss_ready(void);
static int xfade_boot_enabled(void);
static uint8_t *xfade_resolve_pdata_thread(void);
static void xfade_refresh_cpu_state(void);
#ifdef PATCH_LIVE_FB
static uint16_t xfade_read_join_sense(uint8_t page);
#endif

static uint32_t alloc_clkblk_u32_bridge(void) {
    return (uint32_t)STOCK_ALLOC_CLKBLK();
}

static void __attribute__((noinline)) xfade_try_init_post_dispatch(void) {
    int do_clear_xfade_bss = 0;
    (void)failsafe_xfade_try_init_once_masked_base(
        &g_boot_latch,
        (const volatile uint8_t *)XFADE_UNCACHED_CODEC_STATE_ADDR,
        (const volatile uint32_t *)XFADE_UNCACHED_BUF_SPAN_ADDR,
        (const volatile uint32_t *)XFADE_IRAM_PCMQ_READ_PTR_ADDR,
        (const volatile uint32_t *)0, /* PP5022 has no PP5002 FIQ_CONFIG. */
        *(const volatile uint32_t *)STOCK_RTXC_CLKBLK_FREE_ADDR,
        alloc_clkblk_u32_bridge,
        xfade_irq_save,
        xfade_irq_restore,
        USEC_TIMER,
        (uint8_t *)XFADE_SDRAM_DATA_MIN,
        &__patch_xfade_zero_start,
        &__patch_xfade_zero_end,
        &do_clear_xfade_bss);
}
#endif

#ifdef PATCH_ALBUM_ROWS
static void cover_init(void);
#endif
static void __attribute__((noinline)) ui_try_latch_post_dispatch(void) {
    if (*(const volatile uint32_t *)FAILSAFE_BOOT_ONCE_LATCH_ADDR != 0u)
        return;
    int do_clear_ui_bss = 0;
    uint32_t app_mgr = (uint32_t)STOCK_GET_APP_MGR();
    int committed = failsafe_ui_commit_once_masked_base(
        (failsafe_boot_latch_t *)0,
        *(const volatile uint32_t *)STOCK_UI_READY_500_ADDR,
        *(const volatile uint8_t *)STOCK_LCD_READY_STATE_ADDR == 4u,
        app_mgr,
        (uint32_t)*(void *volatile *)NP_SINGLETON_ADDR,
        xfade_irq_save,
        xfade_irq_restore,
        (uint8_t *)XFADE_SDRAM_DATA_MIN,
        &__patch_init_zero_start,
        &__patch_init_zero_end,
        &do_clear_ui_bss);
    /* Publish both stock gate words to RAM for COP, including the cached
     * ready=500 word. Stock cache clean/invalidate completes synchronously.
     * This is after the bounded mask and only on the first UI commit. */
    if (committed && do_clear_ui_bss) {
#ifdef PATCH_MAIN_PLAYLISTS
        g_mpl_magic = 0u; /* Never reuse bindings across warm boots. */
#endif
#ifdef PATCH_ALBUM_ROWS
        cover_init();
#endif
#ifdef TRANSITION_TRACE
        transition_init();
#endif
        ((void (*)(void))0x00001390u)();
#ifdef PATCH_GROUP_SETTINGS
        group_preferences_init_post_commit();
#endif
#ifdef SETTINGS_TRACE
        settings_trace_boot_init();
#endif
    }
}

/* Hook @ 0x151b08 (replaces bl 0x151890 inside UI EventManager::RunLoop):
 * Pure pass-through to STOCK_DISPATCH_EV(ev) before UI-up; commits UI-up for all
 * non-crossfade Snappy features and runs one-shot crossfade init ONLY AFTER
 * STOCK_DISPATCH_EV returns.
 */
#ifdef PATCH_NOWPLAYING_STAR
static void restore_np_decorations(uint32_t icons);
static void np_canvas_observe_focus(void);
#endif
#ifdef PATCH_ALBUM_ROWS
static int cover_dispatch(uint32_t *ev);
static void cover_begin(uint8_t *db);
static void cover_start(void);
#endif
void hook_ui_dispatch_ev(void *ev) {
#ifdef PATCH_ALBUM_ROWS
    if (ui_is_up() && cover_dispatch(ev)) return;
#endif
#ifdef TRANSITION_TRACE
    if (ui_is_up()) ++transition_trace.depth;
#endif
    TRANSITION(1u,ev,ev?*(uint32_t *)ev:0u,ev?((uint32_t *)ev)[5]:0u,0u);
#ifdef PATCH_NOWPLAYING_STAR
    uint32_t restore_icons = 0u;
    if (ui_is_up()) np_canvas_observe_focus();
    /* Titlebar icons retain their existing cleanup. Native stars travel with
     * their body surface and are never erased by event dispatch. */
    if (ui_is_up() && ev != (void *)0 &&
        *(const uint32_t *)ev != 0x74696d65u /* time: NP text/progress */ &&
        *(const uint32_t *)ev != 0x5765656cu /* Weel: volume/scrub */) {
        restore_icons = g_tb_icon_state;
        if (g_tb_icon_state) {
            blit_titlebar_icons((void *)0, 0u, 0u, 0);
            g_tb_icon_state = 0u;
        }
    }
#endif
    SETTINGS_STEP(1u,ev,ev ? *(uint32_t *)ev : 0u,0u);
    STOCK_DISPATCH_EV(ev);
#ifdef PATCH_HOLDSELECT
    browse_origin_restore();
#endif
    TRANSITION(2u,ev,ev?*(uint32_t *)ev:0u,0u,0u);
#ifdef TRANSITION_TRACE
    if (ui_is_up() && transition_trace.depth) --transition_trace.depth;
    if (ui_is_up()) browse_settled();
#endif
#ifdef PATCH_GROUP_SETTINGS
    group_preferences_post_dispatch(ev ? *(const uint32_t *)ev : 0u);
#endif
    SETTINGS_STEP(2u,ev,0u,0u);
#if defined(SETTINGS_TRACE) && defined(PATCH_GROUP_SETTINGS)
    settings_group_snapshot();
#endif
#ifdef PATCH_NOWPLAYING_STAR
    if (ui_is_up()) np_canvas_observe_focus();
    if (ui_is_up() && restore_icons)
        restore_np_decorations(restore_icons);
#endif
    if (!ui_is_up())
        ui_try_latch_post_dispatch();
#ifdef SETTINGS_TRACE
    settings_trace_save_boot();
    settings_trace_arm();
#endif
#ifdef PATCH_CROSSFADE
    if (ui_is_up()) {
        if (g_boot_latch.xfade_init_state == FAILSAFE_XFADE_INIT_UNTRIED)
            xfade_try_init_post_dispatch();
        if (xfade_bss_ready() && g_xfade_pdata == (uint8_t *)0)
            (void)xfade_resolve_pdata_thread();
        if (xfade_bss_ready())
            xfade_refresh_cpu_state();
        /* Previous can rewind the current record without opening a new
         * decoder generation. Observe stock's completed key action first. */
        if (ev != (void *)0 &&
            (*(const uint32_t *)ev == 0x6b44776eu ||
             *(const uint32_t *)ev == 0x6b557020u) &&
            (((const uint32_t *)ev)[5] >> 16 & 0xffu) == (uint32_t)KEY_PREV)
            g_np_time.track = 0u;
        np_time_sync_ui();
    }
#endif
}
#endif

/* InitApps owns heap row objects, not just commands. Build the replacement
 * first, then move its 0x3953xxxx app rows by string ID (Main is reordered).
 * RemoveItem transfers ownership without destroying the row (0x21838c).
 * This preserves the complete binding/handler/descriptor, including Search
 * only on hardware where stock registered it. Never revisit app+0x30.
 * No refresh/callback occurs until the final object is complete.
 */
static uint32_t app_row_sid(void *row) {
    const uintptr_t *vt = *(const uintptr_t **)row;
    return ((uint32_t (*)(void *))vt[0x54u / 4u])(row);
}

static int reload_menu_preserving_apps(uint8_t *mv, uint16_t id) {
    if (id != MENU_ID_MAIN && id != MENU_ID_MUSIC) {
        STOCK_MENU_RELOAD(mv);
        return 1;
    }
    void *old = *(void **)(mv + 0x144u);
    void *context = *(void **)(mv + 0x14u);
    void *fresh = context ? STOCK_MENU_CREATE_CONTEXT(context, (int16_t)id)
                          : STOCK_MENU_CREATE((int16_t)id);
    /* Stock allocation is fatal on exhaustion; retain the live object if a
     * missing resource nevertheless returns NULL, and retry on next blit. */
    if (!fresh)
        return 0;
    if (old) {
        uint32_t i = 0u;
        while (i < STOCK_MENU_COUNT(old)) {
            uint8_t *row = STOCK_MENU_ITEM(old, i);
            uint32_t cmd = 0u;
            if (*(const uint32_t *)row == 0x0066ec80u)
                cmd = *(const uint32_t *)(*(const uint8_t **)(row + 0x10u) + 8u);
            else if (*(const uint32_t *)row == 0x00677554u)
                cmd = *(const uint32_t *)(row + 0x34u);
            if ((cmd & 0xffff0000u) != 0x39530000u) {
                i++;
                continue;
            }
            uint32_t sid = app_row_sid(row);
            uint32_t j = 0u;
            while (j < STOCK_MENU_COUNT(fresh) &&
                   app_row_sid(STOCK_MENU_ITEM(fresh, j)) != sid)
                j++;
            (void)STOCK_MENU_REMOVE(old, i);
            /* InsertAfter(j-1), then remove the displaced resource row. */
            if (j < STOCK_MENU_COUNT(fresh)) {
                STOCK_MENU_INSERT(fresh, row, (int32_t)j - 1);
                void *displaced = STOCK_MENU_REMOVE(fresh, j + 1u);
                STOCK_MENU_DELETE_ROW(displaced);
            } else {
                STOCK_MENU_APPEND(fresh, row);
            }
        }
    }
    *(void **)(mv + 0x144u) = fresh;
    STOCK_MENU_DELETE(old);
    STOCK_MENU_REFRESH(mv, fresh);
    /* Re-run the stock OnMenuShow script after the datasource sees fresh.
     * Raw Main rows are visible until this script applies current Preferences
     * (including the post-UI nonmusic migration). Keep the busy guard set. */
    if (id == MENU_ID_MAIN)
        STOCK_MENU_ON_SHOW(mv, 0x4d6e7553u);
    return 1;
}

/* Deferred UI-thread reloads. Keep the original byte/layout: low bits are
 * per-menu completion, bit 7 blocks synchronous redraw/dispatch re-entry.
 * Stock ReloadMenu replaces the retained resource, resets the list, updates
 * its attached controller and invalidates it (0x23cc90); this also handles
 * the currently visible menu, without navigating or retaining row pointers.
 */
static uint8_t *get_np_db(void);

#ifdef PATCH_MAIN_PLAYLISTS
static void mpl_main_menu_focus_hook(void);
#endif

static void maybe_reload_main_menu_ui_thread(void) {
    if (!ui_is_up() || (g.main_menu_reloaded & 0x80u) != 0u)
        return;
    static const uint16_t menus[] __attribute__((section(".rodata.menu_reload"))) = {
#if defined(PATCH_SHUFFLELIKED) || defined(PATCH_ALBUM_ARTIST) || defined(PATCH_HIDE_NONMUSIC)
        MENU_ID_MAIN,
#endif
#if defined(PATCH_LIKED) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_HIDE_NONMUSIC)
        MENU_ID_MUSIC,
#endif
#if defined(PATCH_LIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_RADIO)
        MENU_ID_SETTINGS,
#endif
#ifdef PATCH_SHUFFLELIKED
        MENU_ID_SETTINGS_MAIN,
#endif
#ifdef PATCH_HOLDSELECT
        POPUP_MENU_VIEW_ID,
#endif
    };
    const uint32_t count = sizeof(menus) / sizeof(menus[0]);
    if (g.main_menu_reloaded == (1u << count) - 1u)
        return;
    void *mmv = STOCK_GET_MMV();
    if (!is_sdram_ptr(mmv))
        return;
    g.main_menu_reloaded |= 0x80u;
    for (uint32_t i = 0u; i < count; i++) {
        uint32_t bit = 1u << i;
        if ((g.main_menu_reloaded & bit) != 0u)
            continue;
        uint8_t *mv = (uint8_t *)STOCK_MMV_FIND_VIEW(mmv, (int16_t)menus[i]);
        if (is_sdram_ptr(mv) && *(const uint32_t *)mv == STOCK_MENULIST_VT) {
            g.main_menu_reloaded |= bit;
            if (!reload_menu_preserving_apps(mv, menus[i]))
                g.main_menu_reloaded &= (uint8_t)~bit;
        }
    }
    g.main_menu_reloaded &= 0x7fu;
}

static uint8_t *get_np_db(void) {
    uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (!is_sdram_ptr(np))
        return (uint8_t *)0;
    uint8_t *db = *(uint8_t **)(np + 0x1cu);
    return is_sdram_ptr(db) ? db : (uint8_t *)0;
}

#ifdef PATCH_MAIN_PLAYLISTS
static void mpl_update_vmax(void) {
    uint8_t *model = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (is_sdram_ptr(model))
        ((void (*)(void *))0x1ea660u)(model);
}

/* Playlists uses a dedicated list provider, never FilterTrack. Only its
 * VMax counts the hidden master and (nootg) trailing On-The-Go slot. */
uint32_t hook_mpl_count(uint8_t *db) {
    if (ui_is_up() && mpl_prefix_active(db)) {
#ifdef PATCH_NOOTG
        return mpl_map_row(db, 0u) + 2u;
#else
        return mpl_map_row(db, 0u) + 1u;
#endif
    }
    return STOCK_DB_PL_SLOT_COUNT(db);
}

int hook_mpl_title(uint8_t *db, uint32_t index, uint16_t *title) {
    /* The Songs header already has the DB index (tagged at 0x1e8604). */
    if (index & 0x80000000u)
        index &= 0x7fffffffu;
    else if (ui_is_up() && mpl_prefix_active(db)) {
        index = mpl_map_row(db, index);
        if (!index) { title[0] = 0; return -1; }
    }
    return STOCK_DB_PL_TITLE(db, index, title);
}

/* Script method 0x10e consumes a zero-based row. Let stock update the
 * provider, select the DB node, set playlist sort and push Songs. */
int hook_mpl_select(uint8_t *model, uint32_t row) {
    if (ui_is_up()) {
        uint8_t *db = *(uint8_t **)(model + 0x1cu);
        if (mpl_prefix_active(db)) {
            uint32_t index = mpl_map_row(db, row + 1u);
            if (!index) return 0;
            row = index - 1u;
        } else if (db == g_mpl_cache_db && g_mpl_active_slot < MPL_SLOT_COUNT &&
                   g_mpl[g_mpl_active_slot].bind_kind == MPL_BIND_LEAF) {
            row = g_mpl[g_mpl_active_slot].db_index - 1u;
        }
    }
    return ((int (*)(uint8_t *, uint32_t))0x1e7e34u)(model, row);
}
#endif
#line 1033
/* Exact 5G Pixo visibility check (stock View::IsVisible @ 0x255b50, zero TLS dependency):
 * Locate NowPlaying container View (id=0x5fce) by scanning NowPlaying's observer list
 * *(np + 4) for child View 0x63c4 ('Cntl') and walking parent (+0x10) up to id=0x5fce,
 * then check (v->flags & 0x1800) == 0x0800 (which is 0 in menus AND in Disk Mode).
 */
static const uint8_t *get_np_view(const uint8_t *np) {
    const uint8_t *v = g_np_view_5fce;
    if (is_sdram_span(v, 0x24u) && (*(const uint16_t *)(v + 0x1cu) == NP_CONTAINER_VID))
        return v;
    const uint8_t *obs = is_sdram_span(np, 8u) ? *(const uint8_t *const *)(np + 4u) : (const uint8_t *)0;
    if (!is_sdram_span(obs, 12u))
        return (const uint8_t *)0;
    uint32_t cnt = *(const uint32_t *)(obs + 4u);
    const uint8_t *const *arr = *(const uint8_t *const *const *)(obs + 8u);
    if (cnt > 512u || !is_sdram_span(arr, cnt * 4u))
        return (const uint8_t *)0;
    for (uint32_t i = 0; i < cnt; i++) {
        v = arr[i];
        if (is_sdram_span(v, 0x24u) && *(const uint32_t *)(v + 0x18u) == TAG_CNTL &&
            *(const uint16_t *)(v + 0x1cu) == NP_CHILD_CNTL_VID) {
            g_np_view_63c4 = v;
            for (int d = 0; d < 8 && is_sdram_span(v, 0x24u); d++, v = *(const uint8_t *const *)(v + 0x10u)) {
                if (*(const uint16_t *)(v + 0x1cu) == NP_CONTAINER_VID)
                    return (g_np_view_5fce = v);
            }
        }
    }
    return (const uint8_t *)0;
}

static inline int is_view_visible(const uint8_t *v) {
    return (is_sdram_ptr(v) && ((*(const uint32_t *)(v + 0x20u) & 0x1800u) == 0x0800u)) ? 1 : 0;
}

#ifdef PATCH_MAIN_PLAYLISTS
static void mpl_main_menu_focus_hook(void) {
    mpl_lazy_init();
    /* Called from every UI blit (Albums cover rows add many per frame); a
     * stock view-tree search each time cost ~220 ms/frame while scrolling.
     * Main-focus detection only needs ~4 Hz. */
    {
        uint32_t now = USEC_TIMER;
        if ((uint32_t)(now - g_mpl_focus_check_us) < 250000u)
            return;
        g_mpl_focus_check_us = now;
    }
#line 1070
    void *mmv = STOCK_GET_MMV();
    if (!is_sdram_ptr(mmv)) {
        g_mpl_saw_main = 0u;
        return;
    }
    uint8_t *main = (uint8_t *)STOCK_MMV_FIND_VIEW(mmv, (int16_t)MENU_ID_MAIN);
    int on_main = is_sdram_ptr(main) && is_view_visible(main);
    if (!on_main) {
        g_mpl_saw_main = 0u;
        return;
    }
    if (g_mpl_saw_main)
        return;
    g_mpl_saw_main = 1u;
    uint8_t *db = get_np_db();
    uint32_t vis = 0u;
    uint8_t db_ready = 0u;
    if (is_sdram_ptr(db)) {
        db_ready = 1u;
        vis = mpl_refresh_from_db(db);
        g_mpl_refresh_count++;
        g_mpl_last_vis_mask = vis;
    }
#ifdef TRANSITION_TRACE
    {
        uint32_t b = (g_mpl_refresh_count & 0xffffu) | (g_mpl_menu_build_count << 16);
        uint32_t c = (g_mpl_last_scanned & 0xffffu) | (g_mpl_last_rows_added << 16);
        uint32_t d = (g_mpl_last_vis_mask & 0x3fu) | ((uint32_t)g_mpl_last_db_ready << 8) |
                     (g_mpl_last_build_total << 16);
        TRANSITION(30, MPL_TR_SUMMARY, b, c, d);
        TRANSITION(30, MPL_TR_STOCK, g_mpl_last_slot_count, g_mpl_last_titles_ok,
                    g_mpl_last_scanned);
        for (uint32_t q = 0u; q < 3u; q++) TRANSITION(30, 6u, g_mpl_samp[q][0], g_mpl_samp[q][1], g_mpl_samp[q][2]);
        TRANSITION(30, 7u, g_mpl_form_hits, 0u, 0u);
    }
#endif
    if (db_ready && g_mpl_pending_main_reload && vis != 0u) {
        g.main_menu_reloaded = 0u;
        maybe_reload_main_menu_ui_thread();
        if (g_mpl_last_rows_added != 0u)
            g_mpl_pending_main_reload = 0u;
    }
}
#endif

static inline int is_nowplaying_visible(const uint8_t *np) {
    const uint8_t *v = get_np_view(np);
    if (v == (const uint8_t *)0)
        return 0;
    if (!is_view_visible(v))
        return 0;
    /* Visibility can overlap during a menu slide or popup. The stock focus
     * chain identifies the destination that owns the next paint. */
    const uint8_t *mmv = (const uint8_t *)STOCK_GET_MMV();
    const uint8_t *focus = is_sdram_ptr(mmv)
        ? *(const uint8_t *const *)(mmv + 0x24u) : (const uint8_t *)0;
    for (uint32_t depth = 0u; depth < 8u && is_sdram_ptr(focus); depth++) {
        if (focus == v)
            return 1;
        focus = *(const uint8_t *const *)(focus + 0x10u);
    }
    return 0;
}

#ifdef PATCH_NOWPLAYING_STAR
/* The NP container has separate normal (0x63b2) and full-art (0x63b3)
 * body children. 0x63c4 is a scrubber under the normal body, not the art
 * owner: it is hidden in both normal and full-art modes. White art pixels
 * therefore cannot distinguish these modes. Require positive body ownership.
 * The stock generic container stores its child vector at +0x78 (count +4,
 * data +8). Bound the walk and validate direct parents and both identities. */
static uint32_t np_body_ownership(const uint8_t *np) {
    const uint8_t *root = get_np_view(np);
    if (!is_sdram_span(root, 0x84u)) return 0u;
    uint32_t count = *(const uint32_t *)(root + 0x7cu);
    const uint8_t *const *children = *(const uint8_t *const *const *)(root + 0x80u);
    if (count > 8u || !is_sdram_span(children, count * 4u)) return 0u;
    uint32_t state = 0u;
    for (uint32_t i = 0u; i < count; i++) {
        const uint8_t *v = children[i];
        if (!is_sdram_span(v, 0x24u) || *(const uint8_t *const *)(v + 0x10u) != root)
            continue;
        uint16_t id = *(const uint16_t *)(v + 0x1cu);
        if (id == 0x63b2u) {
            if (state & 1u) return 0u;
            state |= 1u | (is_view_visible(v) ? 4u : 0u);
        }
        if (id == 0x63b3u) {
            if (state & 2u) return 0u;
            state |= 2u | (is_view_visible(v) ? 8u : 0u);
        }
    }
    return state;
}

/* The bitmap ABI is the same one consumed by stock GC FillWhite (0x211918)
 * and BitBlt (0x210114): +4 pixels, +8 byte stride, +12 depth,
 * +16 depth shift, +20 format, +24 bounds; GC +44 x and +48 y origin,
 * +52 device clip. Never authorize a private glyph/art bitmap using LCD pixels.
 * Window Update owns a composition transaction even when its Paint virtual
 * bypasses generic Container Paint. Both boundaries use this same painter. */
/* Bind the cached root to this live controller's observer graph. A recycled
 * view with the same resource ID cannot authorize a write by itself. */
/* Bounded UI-thread refusal diagnostics. USB latches published words only. */
#ifdef STAR_PAINT_DIAGNOSTIC
#define STAR_DIAG_WORDS 128u
static uint32_t star_diag[STAR_DIAG_WORDS];
static uint32_t star_diag_cache[STAR_DIAG_WORDS], star_diag_latched[STAR_DIAG_WORDS];
#define STAR_PIXEL_HALVES (77u*13u+640u)
static uint16_t star_pixels_cache[STAR_PIXEL_HALVES], star_pixels_latched[STAR_PIXEL_HALVES];
#define STAR_STAT(x) do {x;} while(0)
#else
#define STAR_STAT(x) do {} while(0)
#endif
static int star_reason(int reason) {
#ifdef STAR_PAINT_DIAGNOSTIC
    if(!ui_is_up()) return -1;
    if ((uint32_t)reason < 32u) star_diag[reason]++;
    star_diag[32]=(uint32_t)reason;
#else
    (void)reason;
#endif
    return -1;
}
static void star_observe(const uint8_t *v, const uint8_t *gc, const int32_t *dirty) {
    #ifdef STAR_PAINT_DIAGNOSTIC
    if(!ui_is_up()) return;
    star_diag[33]=(uint32_t)v;
    const uint8_t *np=*(const uint8_t *volatile *)NP_SINGLETON_ADDR;
    star_diag[34]=(uint32_t)np; star_diag[35]=np_overlay_enabled();
    if(is_sdram_span(v,0x84u)) {
        star_diag[36]=*(const uint32_t *)v;
        star_diag[37]=*(const uint32_t *)(v+0x7cu);
        star_diag[38]=*(const uint32_t *)(v+0x20u);
    }
    if(is_sdram_span(np,0x30u)) {
        const uint8_t *tr=*(const uint8_t *const *)(np+0x2cu);
        star_diag[39]=(uint32_t)tr;
        star_diag[40]=is_sdram_span(tr,0x7bu)?tr[0x7au]:0xffffffffu;
        const uint8_t *obs=*(const uint8_t *const *)(np+4u);
        if(is_sdram_span(obs,12u)) star_diag[41]=*(const uint32_t *)(obs+4u);
    }
    const uint8_t *scrub=g_np_view_63c4;
    for(uint32_t i=0;i<8u;i++) {
        uint32_t *out=&star_diag[42+i*3u];
        out[0]=(uint32_t)scrub;out[1]=out[2]=0;
        if(!is_sdram_span(scrub,0x24u)) break;
        out[1]=*(const uint16_t *)(scrub+0x1cu);out[2]=*(const uint32_t *)(scrub+0x20u);
        scrub=*(const uint8_t *const *)(scrub+0x10u);
    }
    star_diag[66]=(uint32_t)gc;
    if(is_sdram_span(gc,68u)) {
        for(uint32_t i=0;i<6u;i++) star_diag[67+i]=((const uint32_t *)(gc+44u))[i];
        const uint32_t *bm=*(const uint32_t *const *)(gc+28u);
        star_diag[73]=(uint32_t)bm;
        if(is_sdram_span(bm,40u)) for(uint32_t i=0;i<10u;i++) star_diag[74+i]=bm[i];
    }
    if(is_sdram_span(dirty,16u)) for(uint32_t i=0;i<4u;i++) star_diag[84+i]=(uint32_t)dirty[i];
#else
    (void)v;(void)gc;(void)dirty;
#endif
}
#include "snappy_star_timing.h"
static int np_native_owner(const uint8_t *np, const uint8_t *root) {
    if (!is_sdram_span(np, 0x30u) || !is_sdram_span(root, 0x84u) ||
        *(const uint16_t *)(root + 0x1cu) != NP_CONTAINER_VID ||
        !is_view_visible(root) || *(const uint32_t *)(root + 0x7cu) != 2u ||
        np_body_ownership(np) != 7u) return 0;
    const uint8_t *obs = *(const uint8_t *const *)(np + 4u);
    if (!is_sdram_span(obs, 12u)) return 0;
    uint32_t count = *(const uint32_t *)(obs + 4u);
    const uint8_t *const *arr = *(const uint8_t *const *const *)(obs + 8u);
    if (count > 512u || !is_sdram_span(arr, count * 4u)) return 0;
    for (uint32_t i = 0; i < count; ++i) {
        const uint8_t *v = arr[i];
        if (!is_sdram_span(v, 0x24u) || *(const uint32_t *)(v + 0x18u) != TAG_CNTL ||
            *(const uint16_t *)(v + 0x1cu) != NP_CHILD_CNTL_VID) continue;
        if (is_view_visible(v)) return 0;
        /* 63c4 lives inside the inactive 5fe5 rating pane. Its hidden
         * ancestors are expected in normal playback; they do not hide the
         * separate star row. Bind through the unique normal direct child,
         * whose visibility was proved above, rather than requiring this
         * unrelated pane to be visible. Bounded ancestry still fails closed. */
        for (uint32_t d = 0; d < 8u; ++d) {
            v = *(const uint8_t *const *)(v + 0x10u);
            if (!is_sdram_span(v, 0x24u) || v == root) break;
            if (*(const uint16_t *)(v + 0x1cu) == 0x63b2u &&
                *(const uint8_t *const *)(v + 0x10u) == root)
                return is_view_visible(v);
        }
    }
    return 0;
}

static int np_native_rating(uint8_t *v) {
    if (!ui_is_up() || !np_overlay_enabled() || !is_sdram_span(v, 0x84u) ||
        *(const uint16_t *)(v + 0x1cu) != NP_CONTAINER_VID) return -1;
    star_observe(v, 0, 0); STAR_STAT(star_diag[0]++;);
    const uint8_t *np = *(const uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (!is_sdram_span(np, 0x30u)) return star_reason(1);
    /* A new view/bitmap lifetime must not inherit an ID-only cached root.
     * Resolve from this controller only for NP root paints, not every child. */
    g_np_view_5fce = (const uint8_t *)0;
    const uint8_t *root = get_np_view(np);
    STAR_STAT(star_diag[88]=(uint32_t)root;);
    if (v != root) return star_reason(2);
    if (!np_native_owner(np, root)) return star_reason(3);
    const uint8_t *track = *(const uint8_t *const *)(np + 0x2cu);
    if (!is_sdram_span(track, 0x7bu)) return star_reason(4);
    STAR_STAT(star_diag[5]++;);
    return track[0x7au] == 100u;
}

static void np_native_paint(uint8_t *v, const uint8_t *gc,
                            const int32_t *dirty, int liked) {
    if (!ui_is_up() || !is_sdram_span(v,0x84u) || *(const uint16_t *)(v+0x1cu)!=NP_CONTAINER_VID) return;
    star_observe(v,gc,dirty);
    if (liked < 0) return;
    if (!is_sdram_span(gc,68u) || !is_sdram_span(dirty,16u)) {star_reason(6);return;}
    /* Revalidate ownership after traversal, without substituting a later rating. */
    const uint8_t *np = *(const uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (v != get_np_view(np) || !np_native_owner(np, v)) {star_reason(7);return;}
    const uint32_t *bm = *(const uint32_t *const *)(gc + 28u);
    if (!is_sdram_span(bm, 40u) || bm[3] != 16u || bm[4] != 4u || ((uint16_t)bm[5] & ~0x2000u) != 0x565u)
        {star_reason(8);return;}
    const int32_t *bounds = (const int32_t *)(bm + 6);
    uint32_t bytes = bm[2], address = bm[1];
    if (bounds[0] != 0 || bounds[1] != 0 || bounds[2] <= 0 || bounds[2] > 1024 ||
        bounds[3] <= 0 || bounds[3] > 1024 || bytes < (uint32_t)bounds[3] * 2u ||
        bytes > 4096u || (bytes & 1u) || (address & 1u) ||
        address < 0x10000000u || address >= 0x18000000u) {star_reason(9);return;}
    uint32_t end = address < 0x14000000u ? 0x14000000u : 0x18000000u;
    if (bytes * (uint32_t)bounds[2] > end - address) {star_reason(10);return;}
    int32_t ox = *(const int32_t *)(gc + 44u);
    int32_t oy = *(const int32_t *)(gc + 48u);
    if (ox < -1024 || ox > 1024 || oy < -1024 || oy > 1024) {star_reason(11);return;}
    /* Both surface-local margin probes must exist. This excludes small text
     * caches; global focus and slide completion deliberately do not gate paint. */
    int32_t x0 = (int32_t)STAR_X0 - 4 + ox;
    int32_t x1 = (int32_t)(STAR_X0 + STAR_ROW_W) + 4 + ox;
    int32_t y0 = (int32_t)STAR_Y0 + oy;
    int32_t y1 = (int32_t)(STAR_Y0 + STAR_H) - 1 + oy;
    if (x0 < 0 || x1 >= bounds[3] || y0 < 0 || y1 >= bounds[2]) {star_reason(12);return;}
    uint16_t *pixels = (uint16_t *)address;
    uint32_t stride = bytes >> 1;
    if (pixels[y0 * stride + x0] != 0xffffu ||
        pixels[y1 * stride + x1] != 0xffffu) {star_reason(13);return;}
    const int32_t *device = (const int32_t *)(gc + 52u);
    const int32_t *view = (const int32_t *)(v + 0x58u);
    int32_t clip[4];
    for (uint32_t i = 0; i < 4u; ++i) {
        int32_t shift = (i & 1u) ? ox : oy;
        if (device[i] < -2048 || device[i] > 2048) {star_reason(14);return;}
        int32_t edge = device[i] - shift;
        int32_t limit = bounds[i] - shift;
        if (i < 2u) {
            clip[i] = dirty[i] > edge ? dirty[i] : edge;
            if (clip[i] < limit) clip[i] = limit;
            if (clip[i] < view[i]) clip[i] = view[i];
        } else {
            clip[i] = dirty[i] < edge ? dirty[i] : edge;
            if (clip[i] > limit) clip[i] = limit;
            if (clip[i] > view[i]) clip[i] = view[i];
        }
    }
    if (clip[0] >= clip[2] || clip[1] >= clip[3]) {star_reason(15);return;}
#ifdef STAR_TIMING_DIAGNOSTIC
    const uint8_t *timing_track=*(const uint8_t *const *)(np+0x2cu);
    st_reference(pixels,stride,ox,oy,bounds,
                 is_sdram_span(timing_track,0x7bu)?timing_track[0x7au]:255u,
                 (uint32_t)timing_track);
#endif
    STAR_STAT(star_diag[16]++; star_diag[32]=16u;);
    blit_star(pixels, stride, ox, oy, liked, clip, ((uint16_t)bm[5] & 0x2000u) != 0u);
}

/* Window's Paint virtual has returned; no copy/refresh has consumed this
 * transaction yet. UI model mutations are serialized on this same thread. */
static void __attribute__((used)) np_surface_after(uint8_t *v, void *gc, int32_t *dirty) {
    np_native_paint(v, gc, dirty, np_native_rating(v));
}
/* Paint's second argument is the native context, not a GC. Mirror the
 * stock View GC setup (21aad0) on the stack; it binds the owning Window's
 * current bitmap and damage clip, including stock offscreen cache transforms.
 * No paint, dirty request or display submission is performed here. */
static void __attribute__((used)) np_window_after(uint8_t *v, void *context, int32_t *dirty) {
    (void)context;
    int liked=np_native_rating(v);
    if(liked<0) return;
    uint32_t vt=*(const uint32_t *)v;
    if(vt<0x660000u || vt>0x6a0000u-0x60u || (vt&3u) ||
       *(const uint32_t *)(vt+0x5cu)!=0x253318u || !is_sdram_span(v,0x9cu)) {
        star_reason(17);return;
    }
    const uint8_t *window=*(const uint8_t *const *)(v+0x98u);
    if(!is_sdram_span(window,0xc0u)) {star_reason(18);return;}
    const uint8_t *queue=*(const uint8_t *const *)(window+0xa4u);
    if(!is_sdram_span(queue,0x84u) ||
       (*(const uint32_t *)(window+0x20u)&0x7000000u)==0x7000000u) {
        star_reason(19);return;
    }
    /* The non-cache stock branch only reads this bounded bitmap descriptor.
     * Cached-window mode needs separate qualification and fails closed. */
    const uint8_t *bm=*(const uint8_t *const *)(queue+0x80u);
    if(!is_sdram_span(bm,40u)) {star_reason(20);return;}
    uint32_t gc[17];
    for(uint32_t i=0;i<17u;i++) ((volatile uint32_t *)gc)[i]=0u;
    ((void (*)(uint8_t *,void *))0x21aad0u)(v,gc);
    /* The raster uses NP's global logical coordinates; stock View GC origin
     * is relative to this view's top-left. Preserve cache translation only. */
    int32_t left=*(const int32_t *)(v+0x5cu),top=*(const int32_t *)(v+0x58u);
    if(left < -1024 || left>1024 || top < -1024 || top>1024) {star_reason(21);return;}
    ((int32_t *)gc)[11]-=left;((int32_t *)gc)[12]-=top;
    /* Container children leave Window+a8 holding the last child's clip.
     * This completion belongs to the original stock Paint damage, supplied
     * unchanged by the caller; restore that clip in this local GC only.
     * The painter independently intersects view and bitmap bounds. */
    if(!is_sdram_span(dirty,16u)) {star_reason(22);return;}
    int32_t ox=((int32_t *)gc)[11],oy=((int32_t *)gc)[12];
    if(ox < -1024 || ox>1024 || oy < -1024 || oy>1024) {star_reason(23);return;}
    for(uint32_t i=0;i<4u;i++) {
        if(dirty[i] < -1024 || dirty[i]>1024) {star_reason(24);return;}
        ((int32_t *)gc)[13+i]=dirty[i]+((i&1u)?ox:oy);
    }
    np_native_paint(v,(const uint8_t *)gc,dirty,liked);
}
void __attribute__((naked)) hook_np_window_paint(void) {
    __asm__ volatile("push {r0-r12, lr}\n\t"
                     "mov r0, r4\n\t"
                     "ldr r1, [r4, #20]\n\t"
                     "add r2, sp, #140\n\t" /* original sp + 84 */
                     "bl np_window_after\n\t"
                     "pop {r0-r12, lr}\n\t"
                     "ldm r5, {r1, r2, r3, ip}\n\t" /* displaced word */
                     "bx lr\n\t");
}

/* Generic container Paint entry: execute the unchanged stock traversal first.
 * A completed full paint of NP itself is the ownership proof; focus alone is
 * insufficient while the previous menu is still in the framebuffer. */
static void __attribute__((naked)) call_stock_view_paint(void *v, void *gc, int32_t *dirty) {
    __asm__ volatile("push {r4, r5, r6, lr}\n\t"
                     "ldr ip, [pc, #0]\n\t"
                     "bx ip\n\t"
                     ".word 0x0017e7a8\n\t");
    (void)v; (void)gc; (void)dirty;
}

static void np_canvas_observe_focus(void) {
    const uint8_t *np = *(const uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (!is_nowplaying_visible(np)) g.np_canvas_ready = 0u;
#ifdef TRANSITION_TRACE
    const uint8_t *mmv=is_sdram_ptr(np)?(const uint8_t *)STOCK_GET_MMV():(const uint8_t *)0;
    g_ui_snapshot_mmv=(uint32_t)mmv;
    transition_trace.focus=is_sdram_ptr(mmv)?*(const uint32_t *)(mmv+0x24u):0u;
    transition_trace.art_owner=(uint32_t)g_np_view_63c4;
#endif
}

void hook_np_view_paint(uint8_t *v, void *gc, int32_t *dirty) {
    int liked = np_native_rating(v);
#ifdef STAR_PAINT_DIAGNOSTIC
    if (liked >= 0 && is_sdram_span(gc,68u))
        for(uint32_t i=0;i<17u;i++) star_diag[89+i]=((const uint32_t *)gc)[i];
#endif
    call_stock_view_paint(v, gc, dirty);
    if(liked>=0) np_window_after(v,gc,dirty);
    if (!ui_is_up()) return;
    const uint8_t *np = *(const uint8_t *volatile *)NP_SINGLETON_ADDR;
    const uint8_t *ctx = (const uint8_t *)gc;
    const uint8_t *bmp = is_sdram_ptr(ctx)
        ? *(const uint8_t *const *)(ctx + 28u) : (const uint8_t *)0;
    int visible = is_nowplaying_visible(np);
#ifdef TRANSITION_TRACE
    transition_trace.canvas=(uint32_t)bmp;
#endif
    TRANSITION(9u,v,gc,bmp,visible);
    if (v == get_np_view(np)) {
        const int32_t *bounds = (const int32_t *)(v + 0x58u);
        uint8_t probe = 1u | (visible ? 2u : 0u) | (dirty ? 4u : 0u);
        /* The title bar is a separate stock view. NP owns the body below
         * y=24; its full traversal may paint into the slide's offscreen GC. */
        int32_t body_y0 = bounds[0] < 24 ? 24 : bounds[0];
        if (dirty && bounds[2] > body_y0 && bounds[3] > bounds[1] &&
            dirty[0] <= body_y0 && dirty[1] <= bounds[1] &&
            dirty[2] >= bounds[2] && dirty[3] >= bounds[3]) probe |= 8u;
        if (is_sdram_ptr(ctx)) probe |= 16u;
        if (is_sdram_ptr(bmp)) {
            probe |= 32u;
            if (*(const uint32_t *)(bmp + 4u) == LCD_FB_ADDR) probe |= 64u;
        }
        if (is_sdram_ptr(ctx) && *(const int32_t *)(ctx + 44u) == 0 &&
            *(const int32_t *)(ctx + 48u) == 0) probe |= 128u;
        if ((probe & 15u) == 15u) g.np_canvas_ready = 255u;
        else if (g.np_canvas_ready != 255u) g.np_canvas_ready = probe;
    }
    if (!visible) g.np_canvas_ready = 0u;
}

/* MultiMenuView+0x108 is the stock SlideView selected by 0x19dc1c.
 * SlideView+0xb0 stays set until 0x202100 has rendered its destination and
 * restored its visibility. NP's offscreen paint alone cannot own the LCD. */
static int np_canvas_committed(const uint8_t *np) {
    if (!is_nowplaying_visible(np)) return 0;
    const uint8_t *mmv = (const uint8_t *)STOCK_GET_MMV();
    const uint8_t *slide = is_sdram_ptr(mmv)
        ? *(const uint8_t *const *)(mmv + 0x108u) : (const uint8_t *)0;
    return !is_sdram_ptr(slide) || *(const uint8_t *)(slide + 0xb0u) == 0u;
}

/* Existing titlebar icon restoration only. Stars never request a repaint. */
static void restore_np_decorations(uint32_t icons) {
    const uint8_t *np = *(const uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (!np_overlay_enabled() || g.np_canvas_ready != 255u || !np_canvas_committed(np))
        return;
    /* Request the native NP repaint instead of creating another LCD batch.
     * Stock event/timer processing consumes this existing dirty byte. */
    if (icons)
        *(volatile uint8_t *)((uint8_t *)np + 0x518u) = 1u;
}
#endif

#ifdef PATCH_HARNESS

#define LOG_BASE_ADDR   0x107c0000u
#define LOG_MAGIC       0x42414735u /* '5GAB' */
#define LOG_MAX_EVENTS  256u

enum {
    EV_BOOT          = 1,
    EV_SCRIPT_STEP   = 2,
    EV_ART_REQ_MISS  = 3,
    EV_ART_REQ_HIT   = 4,
    EV_DISK_WAIT_IN  = 5,
    EV_DISK_WAIT_OUT = 6,
    EV_ART_READ_IN   = 7,
    EV_ART_READ_OUT  = 8,
    EV_ART_DRAWN     = 9,
    EV_BENCH_DONE    = 10,
    EV_ART_WAKE_IN   = 11,
    EV_ART_WAKE_OUT  = 12,
    EV_AUDIO_START   = 13,
    EV_HOLD_SEL_TRIG = 14,
    EV_RATING_STATE  = 15,
};

typedef struct {
    uint32_t ts_us;
    uint32_t type;
    uint32_t arg0;
    uint32_t arg1;
} bench_event_t;

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t count;
    uint32_t boot_us;
    bench_event_t events[LOG_MAX_EVENTS];
} bench_log_t;

#define BENCH_LOG ((volatile bench_log_t *)LOG_BASE_ADDR)

static uint32_t SNAPPY_INIT_ZERO g_last_miss_tid;
static uint32_t SNAPPY_INIT_ZERO g_awaiting_draw;
static volatile uint32_t SNAPPY_INIT_ZERO g_test_override_cmd;

static void log_ev(uint32_t type, uint32_t arg0, uint32_t arg1) {
    uint32_t cpsr;
    __asm__ volatile("mrs %0, cpsr\n\t"
                     "orr r12, %0, #0x80\n\t"
                     "msr cpsr_c, r12"
                     : "=r"(cpsr) :: "r12", "memory");
    volatile bench_log_t *log = BENCH_LOG;
    if (log->magic == LOG_MAGIC) {
        uint32_t idx = log->count;
        if (idx < LOG_MAX_EVENTS) {
            log->count = idx + 1u;
            log->events[idx].ts_us = USEC_TIMER;
            log->events[idx].type  = type;
            log->events[idx].arg0  = arg0;
            log->events[idx].arg1  = arg1;
        }
    }
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
}

static void tap_key(int key, uint32_t hold_ms, uint32_t after_ms) {
    STOCK_POST_KEY(key, 1, 0);
    STOCK_SLEEP_MS(hold_ms);
    STOCK_POST_KEY(key, 0, 0);
    if (after_ms)
        STOCK_SLEEP_MS(after_ms);
}

static void scroll_wheel(int32_t delta, uint32_t after_ms) {
    uint8_t *w_glob = *(uint8_t **)(0x1081dfc0u + 8u);
    if (w_glob) {
        *(volatile int32_t *)(w_glob + 0x0cu) += delta;
        uint32_t ev[7];
        ev[0] = 0x5765656cu; /* 'Weel' */
        ev[1] = 0u; ev[2] = 0u; ev[3] = 0u;
        ev[4] = 0u; ev[5] = 0u; ev[6] = 0u;
        STOCK_POST_EVENT(ev, 0);
    }
    if (after_ms)
        STOCK_SLEEP_MS(after_ms);
}

#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED)
static volatile uint32_t SNAPPY_INIT_ZERO g_test_ejected;

#ifdef PATCH_LIKED
static void leave_test_song(void) {
    tap_key(KEY_PLAY, 60u, 300u);
    tap_key(KEY_MENU, 60u, 400u);
}
#endif

static void select_test_menu(uint32_t cmd) {
    g_test_override_cmd = cmd;
    tap_key(KEY_SELECT, 60u, 1500u);
    g_test_override_cmd = 0u;
}

#ifdef PATCH_LIKED
static uint8_t *start_test_song(void) {
    tap_key(KEY_SELECT, 60u, 300u);
    for (uint32_t i = 0; i < 80u; i++) {
        uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
        if (is_nowplaying_visible(np)) {
            STOCK_SLEEP_MS(700u);
            return np;
        }
        STOCK_SLEEP_MS(100u);
    }
    return (void *)0;
}
#endif
#endif

static void __attribute__((unused)) bench_task_entry(void) {
    /* Wait 35s after ATAWorkLoopTask so cold boot + USB disconnect + Main Menu are settled */
    STOCK_SLEEP_MS(35000u);
#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED)
    while (!g_test_ejected)
        STOCK_SLEEP_MS(1000u);
    STOCK_SLEEP_MS(2500u);
#endif

    /* Step 1: Verify is_nowplaying_visible == 0 on Main Menu, then Enter Music */
    uint8_t *np_menu = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    log_ev(EV_SCRIPT_STEP, 1u, (uint32_t)is_nowplaying_visible(np_menu));
    /* Snapshot 32x32 star region on Main Menu -> 0x1075c000 */
    {
        const uint16_t *fb = (const uint16_t *)LCD_FB_ADDR;
        uint16_t *dst = (uint16_t *)0x1075c000u;
        for (uint32_t y = 0; y < 32u; y++)
            for (uint32_t x = 0; x < 32u; x++)
                dst[y * 32u + x] = fb[(24u + y) * LCD_WIDTH + (284u + x)];
    }
    tap_key(KEY_SELECT, 60u, 800u);

    /* Step 2: Scroll to Albums and enter */
    log_ev(EV_SCRIPT_STEP, 2u, 0u);
    scroll_wheel(1, 200u);
    scroll_wheel(1, 300u);
    tap_key(KEY_SELECT, 60u, 1000u);

    /* Step 3: Album-list scrolls */
    log_ev(EV_SCRIPT_STEP, 3u, 0u);
    for (uint32_t i = 0; i < 5u; i++) {
        scroll_wheel(1, 250u);
    }
    STOCK_SLEEP_MS(1500u);

#ifdef PATCH_HOLDSELECT
    /* Step 4: Hold-Select on Albums list (verify vis=0, no OTG add, no rating toggle) */
    log_ev(EV_SCRIPT_STEP, 4u, (uint32_t)is_nowplaying_visible(np_menu));
    tap_key(KEY_SELECT, 600u, 600u);
#endif

    /* Step 10: Cold Album Start (Track 1) */
    log_ev(EV_SCRIPT_STEP, 10u, 0u);
    tap_key(KEY_SELECT, 60u, 600u);
    tap_key(KEY_SELECT, 60u, 3000u);

#ifdef PATCH_HOLDSELECT
    /* Step 30: Verify Hold-Select (750 ms) on Now Playing toggles rating 0 <-> 100 */
    uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    int r0 = np ? STOCK_GET_RATING(np + 0x28u) : -1;
    log_ev(EV_RATING_STATE, 0u, (uint32_t)r0);

    log_ev(EV_SCRIPT_STEP, 30u, (uint32_t)is_nowplaying_visible(np));
    /* Snapshot top 56 rows (320x56 RGB565) of Now Playing (rating=100, star ON) -> 0x10752000 */
    {
        const uint16_t *fb = (const uint16_t *)LCD_FB_ADDR;
        uint16_t *dst = (uint16_t *)0x10752000u;
        for (uint32_t i = 0; i < LCD_WIDTH * 56u; i++)
            dst[i] = fb[i];
    }
    tap_key(KEY_SELECT, 600u, 600u); /* 0.60 s hold -> triggers at stock 0.50 s! */
    int r1 = np ? STOCK_GET_RATING(np + 0x28u) : -1;
    log_ev(EV_RATING_STATE, 1u, (uint32_t)r1);
    /* Snapshot 32x32 star region AFTER toggle (rating=0, star OFF) -> 0x1075b000 */
    {
        const uint16_t *fb = (const uint16_t *)LCD_FB_ADDR;
        uint16_t *dst = (uint16_t *)0x1075b000u;
        for (uint32_t y = 0; y < 32u; y++)
            for (uint32_t x = 0; x < 32u; x++)
                dst[y * 32u + x] = fb[(24u + y) * LCD_WIDTH + (284u + x)];
    }

    /* Step 31: Second Hold-Select (600 ms) toggles back to original rating! */
    log_ev(EV_SCRIPT_STEP, 31u, 0u);
    tap_key(KEY_SELECT, 600u, 600u);
    int r2 = np ? STOCK_GET_RATING(np + 0x28u) : -1;
    log_ev(EV_RATING_STATE, 2u, (uint32_t)r2);
#endif

    /* Pause playback, then navigate back to Music > Playlists for visual nootg check */
    tap_key(KEY_PLAY, 60u, 400u);
#ifdef PATCH_NOOTG
    tap_key(KEY_MENU, 60u, 400u); /* -> Track list */
    tap_key(KEY_MENU, 60u, 400u); /* -> Albums */
    tap_key(KEY_MENU, 60u, 400u); /* -> Music */
    scroll_wheel(-2, 300u);       /* -> Playlists (top item) */
    tap_key(KEY_SELECT, 60u, 600u); /* -> Playlists screen! */
#endif
#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED)
    /* Live-update & queue-rebuild verification for Music > Liked and Shuffle Liked
     * (toggles Music > Songs Track 1 via real Hold-Select, then restores it cleanly!) */
    for (int i = 0; i < 4; i++)
        tap_key(KEY_MENU, 60u, 300u);
    {
        uint8_t *np_cur = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
#ifdef PATCH_LIKED
        /* Step 40: Load a Liked playback queue before reading the baseline. */
        select_test_menu(CMD_LIKED);
        np_cur = start_test_song();
        if (!np_cur)
            goto verification_done;
        log_ev(EV_SCRIPT_STEP, 40u, *(const uint32_t *)(np_cur + 0xc0u));
        leave_test_song();
        tap_key(KEY_MENU, 60u, 400u);

        /* Toggle Songs Track 1 only after Now Playing is active. */
        select_test_menu(CMD_SONGS);
        np_cur = start_test_song();
        if (!np_cur)
            goto verification_done;
        int original_rating = STOCK_GET_RATING(np_cur + 0x28u);
        log_ev(EV_RATING_STATE, 40u, (uint32_t)original_rating);
        tap_key(KEY_SELECT, 850u, 600u);
        int toggled_rating = STOCK_GET_RATING(np_cur + 0x28u);
        log_ev(EV_RATING_STATE, 41u, (uint32_t)toggled_rating);
        leave_test_song();
        tap_key(KEY_MENU, 60u, 400u);

        /* Step 41: Read the newly loaded queue, not the last playback count. */
        select_test_menu(CMD_LIKED);
        np_cur = start_test_song();
        if (np_cur) {
            log_ev(EV_SCRIPT_STEP, 41u, *(const uint32_t *)(np_cur + 0xc0u));
            log_ev(EV_RATING_STATE, 42u, (uint32_t)STOCK_GET_RATING(np_cur + 0x28u));
            leave_test_song();
        }
        tap_key(KEY_MENU, 60u, 400u);
        tap_key(KEY_MENU, 60u, 400u);
#endif
#ifdef PATCH_SHUFFLELIKED
        /* Step 42: Trigger Shuffle Liked -> MUST rebuild with cnt1 and play a 5-star track! */
        select_test_menu(CMD_SHUFFLE_LIKED);
        uint32_t shuf_cnt = is_sdram_ptr(np_cur) ? *(const uint32_t *)(np_cur + 0xc0u) : 0u;
        int r_shuf = is_sdram_ptr(np_cur) ? STOCK_GET_RATING(np_cur + 0x28u) : -1;
        log_ev(EV_SCRIPT_STEP, 42u, shuf_cnt);
        log_ev(EV_RATING_STATE, 43u, (uint32_t)r_shuf);
        tap_key(KEY_PLAY, 60u, 300u);
        tap_key(KEY_MENU, 60u, 400u);
#endif
#ifdef PATCH_LIKED
        /* Step 43: Return through Music and restore the original rating. */
        select_test_menu(0x40f6u); /* Music */
        select_test_menu(CMD_SONGS);
        np_cur = start_test_song();
        if (!np_cur)
            goto verification_done;
        for (uint32_t attempt = 0; attempt < 3u; attempt++) {
            if (STOCK_GET_RATING(np_cur + 0x28u) == original_rating)
                break;
            tap_key(KEY_SELECT, 1050u, 700u);
        }
        log_ev(EV_RATING_STATE, 44u, (uint32_t)STOCK_GET_RATING(np_cur + 0x28u));
        leave_test_song();
        tap_key(KEY_MENU, 60u, 400u);
        select_test_menu(CMD_LIKED);
        np_cur = start_test_song();
        if (np_cur) {
            log_ev(EV_SCRIPT_STEP, 43u, *(const uint32_t *)(np_cur + 0xc0u));
            leave_test_song();
        }
        tap_key(KEY_MENU, 60u, 400u);
        tap_key(KEY_MENU, 60u, 400u);
verification_done:
#endif
        /* Step 44: Enter Settings before dispatching its About command. */
        select_test_menu(0x4346u);
        select_test_menu(0x3edeu);
        log_ev(EV_SCRIPT_STEP, 44u, 0u);
    }
#endif
    log_ev(EV_BENCH_DONE, BENCH_LOG->count, 0u);

    for (;;) {
        STOCK_SLEEP_MS(60000u);
    }
}

/* Hook @ 0x1eb340 (bl 0x2052f0): NowPlaying calls ArtworkManager::GetArtwork(fmt=7) */
void *hook_art_req(void *out_ref, void *mgr, uint32_t tid_lo, uint32_t tid_hi,
                   uint32_t fmt, uint32_t unk, uint32_t urgent) {
    void *ret = STOCK_GET_ART(out_ref, mgr, tid_lo, tid_hi, fmt, unk, urgent);
    uint32_t *ctrl = *(uint32_t **)out_ref;
    uint32_t img_ptr = ctrl ? *ctrl : 0u;
    if (img_ptr == 0u) {
        if (!g_awaiting_draw || g_last_miss_tid != tid_lo) {
            g_last_miss_tid = tid_lo;
            g_awaiting_draw = 1u;
            log_ev(EV_ART_REQ_MISS, tid_lo, fmt);
        }
    } else {
        if (g_last_miss_tid != tid_lo) {
            g_last_miss_tid = tid_lo;
            log_ev(EV_ART_REQ_HIT, tid_lo, fmt);
        }
    }
    return ret;
}

/* Hook @ 0x205544 (bl 0x11c9fc): ArtworkLoadTask cold-disk spin-up sleep */
void hook_art_spinwait(uint32_t ms) {
    log_ev(EV_DISK_WAIT_IN, ms, 0u);
    STOCK_SLEEP_MS(ms);
    log_ev(EV_DISK_WAIT_OUT, ms, 0u);
}

/* Hook @ 0x205890 (bl 0x225594): ArtworkLoadTask .ithmb read */
int hook_art_read(void *file, uint32_t len, void *buf, uint32_t *bytes_read) {
    log_ev(EV_ART_READ_IN, len, 0u);
    int r = STOCK_ART_READ(file, len, buf, bytes_read);
    log_ev(EV_ART_READ_OUT, bytes_read ? *bytes_read : 0u, (uint32_t)r);
    return r;
}

/* Hook @ 0x1eb464 (bl 0x205c84): NowPlaying blits loaded artwork to LCD */
int hook_art_drawn(void *art_img, void *view_ctx) {
    int r = STOCK_ART_BLIT(art_img, view_ctx);
    if (g_awaiting_draw) {
        g_awaiting_draw = 0u;
        log_ev(EV_ART_DRAWN, g_last_miss_tid, 0u);
    }
    return r;
}

/* Hook @ 0x2054fc (bl 0x206860): ArtworkLoadTask wakes up and drains request queue */
void hook_art_wake(void *mgr) {
    log_ev(EV_ART_WAKE_IN, 0u, 0u);
    STOCK_ART_DRAIN(mgr);
    log_ev(EV_ART_WAKE_OUT, 0u, 0u);
}

/* Hook @ 0x24ab20 (bl 0x2404dc): AudioEngine starts DMA playback */
void hook_audio_start(void *pcmq) {
    log_ev(EV_AUDIO_START, (uint32_t)pcmq, 0u);
    STOCK_AUDIO_START(pcmq);
}

#endif /* PATCH_HARNESS */

#ifdef PATCH_VREC
/* Test-only internal SDRAM LCD video recorder (strictly excluded from release builds).
 * Captures every post-blit 320x240 RGB565 frame (153,600 B) + µs timestamp into a
 * dynamically allocated SDRAM ring buffer (128/96/64 slots) with ZERO USB traffic while
 * recording. Start/stop via SCSI F7 42 V 1/0 or key chord (KEY_PREV + KEY_NEXT).
 */
#define VREC_MAGIC       0x56524543u /* 'VREC' */
#define VREC_MAX_SLOTS   128u
#define VREC_FRAME_BYTES (LCD_WIDTH * LCD_HEIGHT * 2u) /* 153,600 B */

typedef struct {
    uint32_t ts_us;          /* USEC_TIMER immediately after STOCK_LCD_BLIT returns */
    uint32_t copy_us;        /* SDRAM copy duration (µs) */
    uint32_t blit_us;        /* STOCK_LCD_BLIT duration (µs) */
    uint32_t wheel_first_us; /* first 'Weel' handler entry since prev blit (0 if none) */
    uint32_t wheel_last_us;  /* last 'Weel' handler entry before this blit */
    uint32_t wheel_end_us;   /* last 'Weel' handler exit before this blit */
    uint32_t wheel_us;       /* total µs spent inside 'Weel' handler since prev blit */
    uint32_t wupd_first_us;  /* first 'wUpd' handler entry since prev blit */
    uint32_t paint_first_us; /* first GetRowText entry since prev blit (Paint start) */
    uint32_t row_get_us;     /* GetRowText (DB lookup + UTF-16->UTF-8) µs since prev blit */
    uint32_t utf_us;         /* UTF-16->UTF-8 conversion subset of row_get_us */
    uint32_t glyph_us;       /* 4bpp->RGB565 glyph render µs since prev blit */
    uint32_t fill_us;        /* FillRect copy-mode µs since prev blit */
    uint16_t wheel_cnt;      /* 'Weel' handler calls since prev blit */
    uint16_t row_get_cnt;    /* GetRowText calls since prev blit */
    uint16_t glyph_cnt;      /* glyph blit calls since prev blit */
    uint16_t fill_cnt;       /* FillRect calls since prev blit */
    int16_t  rect[4];        /* [y0, x0, y1, x1] dirty rect passed to LCD_BlitRect */
} vrec_meta_t;               /* 68 bytes/slot */

typedef struct {
    uint32_t row_get_us;
    uint32_t utf_us;
    uint32_t glyph_us;
    uint32_t fill_us;
    uint32_t row_get_cnt;
    uint32_t glyph_cnt;
    uint32_t fill_cnt;
    uint32_t wheel_first_us;
    uint32_t wheel_last_us;
    uint32_t paint_first_us;
    uint32_t wheel_cnt;
    uint32_t wheel_end_us;
    uint32_t wheel_us;
    uint32_t wupd_first_us;
} vrec_prof_acc_t;

vrec_prof_acc_t g_vrec_acc;
uint32_t g_vrec_t0_fill;
uint32_t g_vrec_t0_glyph;

typedef struct {
    uint32_t magic;
    volatile uint32_t active;
    uint32_t capacity;
    uint32_t buf_addr;    /* slot_addr[0] (non-zero once allocated) */
    uint32_t total_blits;
    uint32_t wr_idx;
    uint32_t start_us;
    uint32_t stop_us;
    uint32_t min_copy_us;
    uint32_t max_copy_us;
    uint32_t sum_copy_us;
    uint32_t alloc_fail;
    vrec_meta_t meta[VREC_MAX_SLOTS];
    uint32_t slot_addr[VREC_MAX_SLOTS];
} vrec_state_t;

vrec_state_t SNAPPY_INIT_ZERO g_vrec;
static uint8_t SNAPPY_INIT_ZERO g_vrec_prev_down;
static uint8_t SNAPPY_INIT_ZERO g_vrec_next_down;

static void vrec_start(void) {
    g_vrec.active      = 0u;
    g_vrec.magic       = VREC_MAGIC;
    g_vrec.total_blits = 0u;
    g_vrec.wr_idx      = 0u;
    g_vrec.min_copy_us = 0xffffffffu;
    g_vrec.max_copy_us = 0u;
    g_vrec.sum_copy_us = 0u;
    g_vrec.alloc_fail  = 0u;
    g_vrec.stop_us     = 0u;
    g_vrec_acc.row_get_us  = 0u;
    g_vrec_acc.utf_us      = 0u;
    g_vrec_acc.glyph_us    = 0u;
    g_vrec_acc.fill_us     = 0u;
    g_vrec_acc.row_get_cnt = 0u;
    g_vrec_acc.glyph_cnt   = 0u;
    g_vrec_acc.fill_cnt    = 0u;
    g_vrec_acc.wheel_first_us = 0u;
    g_vrec_acc.wheel_last_us  = 0u;
    g_vrec_acc.wheel_end_us   = 0u;
    g_vrec_acc.wheel_us       = 0u;
    g_vrec_acc.wupd_first_us  = 0u;
    g_vrec_acc.paint_first_us = 0u;
    g_vrec_acc.wheel_cnt      = 0u;
    g_vrec.start_us    = USEC_TIMER;
    g_vrec.active      = 1u;
}

static volatile uint32_t SNAPPY_INIT_ZERO g_vrec_burst_running;
static int32_t g_vrec_burst_delta;
static uint32_t g_vrec_burst_ms;
static uint32_t g_vrec_burst_touch;
static uint32_t g_vrec_burst_count;
volatile int32_t g_vrec_last_top;
volatile int32_t g_vrec_last_sel;
volatile int32_t g_vrec_last_cnt;

static void vrec_stop(void);

static void vrec_wheel_burst_task(void) {
    STOCK_SLEEP_MS(80u); /* let F7 42 V 2 USB SCSI command finish -> ZERO USB traffic during run */
    vrec_start();
    if (g_vrec_burst_touch)
        *(volatile uint32_t *)0x1081d9bcu |= 0x40000000u;
    uint32_t n = g_vrec_burst_count ? g_vrec_burst_count : 30u;
    for (uint32_t i = 0u; i < n; i++) {
        if (g_vrec_burst_touch) {
            *(volatile uint32_t *)0x1081dfc0u = USEC_TIMER;
            volatile uint32_t *vel = (volatile uint32_t *)0x10882394u;
            for (uint32_t k = 0u; k < 16u; k++) vel[k] = 4u;
        }
        *(volatile int32_t *)0x1081d9a8u += g_vrec_burst_delta;
        uint32_t ev[7] = { 0x5765656cu /* 'Weel' */, 0u, 0u, 0u, 0u, 0u, 0u };
        STOCK_POST_EVENT(ev, 0);
        STOCK_SLEEP_MS(g_vrec_burst_ms);
    }
    if (g_vrec_burst_touch) {
        *(volatile uint32_t *)0x1081d9bcu &= ~0x40000000u;
        volatile uint32_t *vel = (volatile uint32_t *)0x10882394u;
        for (uint32_t k = 0u; k < 16u; k++) vel[k] = 0u;
    }
    STOCK_SLEEP_MS(120u);
    vrec_stop();
    g_vrec_burst_running = 0u;
    while (1) STOCK_SLEEP_MS(10000u);
}

#ifndef PATCH_FAST_SCROLL
void hook_vrec_menulist_paint(uint8_t *list, void *gc, int32_t *local_dirty) {
    typedef void (*fn_paint_t)(void *, void *, int32_t *);
    typedef int (*fn_chk_t)(void *);
    typedef int32_t (*fn_sel_t)(void *);
    ((fn_paint_t)0x0023b024u)(list, gc, local_dirty);
    if (is_sdram_ptr(list)) {
        uint8_t *rv = *(uint8_t **)(list + 0xa8u);
        if (is_sdram_ptr(rv)) {
            uint32_t *rvt = *(uint32_t **)rv;
            if (((fn_chk_t)rvt[0x13cu / 4u])(rv))
                g_vrec_last_sel = ((fn_sel_t)rvt[0x138u / 4u])(rv);
            g_vrec_last_cnt = *(const int32_t *)(list + 0xb8u);
        }
    }
}
#endif

int hook_vrec_wheel_ev(void *ev) {
    typedef int (*fn_weel_t)(void *);
    if (!g_vrec.active)
        return ((fn_weel_t)0x0013cfccu)(ev);
    uint32_t t0 = USEC_TIMER;
    if (g_vrec_acc.wheel_first_us == 0u)
        g_vrec_acc.wheel_first_us = t0;
    g_vrec_acc.wheel_last_us = t0;
    g_vrec_acc.wheel_cnt++;
    int r = ((fn_weel_t)0x0013cfccu)(ev);
    uint32_t t1 = USEC_TIMER;
    g_vrec_acc.wheel_end_us = t1;
    g_vrec_acc.wheel_us += t1 - t0;
    return r;
}

int hook_vrec_wupd_ev(void *ev) {
    typedef int (*fn_wupd_t)(void *);
    if (g_vrec.active && g_vrec_acc.wupd_first_us == 0u)
        g_vrec_acc.wupd_first_us = USEC_TIMER;
    return ((fn_wupd_t)0x00202c88u)(ev);
}

uint32_t hook_vrec_get_row_text(void *a0, uint32_t a1, uint32_t a2, uint32_t a3, void *a4) {
    typedef uint32_t (*fn_grt_t)(void *, uint32_t, uint32_t, uint32_t, void *);
    if (!g_vrec.active)
        return ((fn_grt_t)0x001ec614u)(a0, a1, a2, a3, a4);
    uint32_t t0 = USEC_TIMER;
    if (g_vrec_acc.paint_first_us == 0u)
        g_vrec_acc.paint_first_us = t0;
    uint32_t r  = ((fn_grt_t)0x001ec614u)(a0, a1, a2, a3, a4);
    g_vrec_acc.row_get_us += USEC_TIMER - t0;
    g_vrec_acc.row_get_cnt++;
    return r;
}

uint32_t hook_vrec_utf16_to_utf8(void *a0, void *a1, uint32_t a2, uint32_t a3) {
    typedef uint32_t (*fn_u16_t)(void *, void *, uint32_t, uint32_t);
    if (!g_vrec.active)
        return ((fn_u16_t)0x001e99c0u)(a0, a1, a2, a3);
    uint32_t t0 = USEC_TIMER;
    uint32_t r  = ((fn_u16_t)0x001e99c0u)(a0, a1, a2, a3);
    g_vrec_acc.utf_us += USEC_TIMER - t0;
    return r;
}

static void vrec_stop(void) {
    if (g_vrec.active) {
        g_vrec.active  = 0u;
        g_vrec.stop_us = USEC_TIMER;
    }
}

static void __attribute__((noinline)) vrec_copy_frame(void *dst, const void *src) {
    uint32_t blocks = VREC_FRAME_BYTES / 32u; /* 4,800 x 32 B = 153,600 B */
    __asm__ volatile (
        "1:\n\t"
        "ldmia  %1!, {r2, r3, r4, r5, r6, r7, r8, r9}\n\t"
        "stmia  %0!, {r2, r3, r4, r5, r6, r7, r8, r9}\n\t"
        "subs   %2, %2, #1\n\t"
        "bne    1b\n\t"
        : "+r"(dst), "+r"(src), "+r"(blocks)
        :
        : "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "cc", "memory"
    );
}

static void __attribute__((noinline)) vrec_capture_post_blit(const int32_t *rect, uint32_t blit_us) {
    if (!g_vrec.buf_addr) {
        uint32_t n = 0u;
        for (uint32_t i = 0u; i < VREC_MAX_SLOTS; i++) {
            void *p = STOCK_PIXO_NEW(VREC_FRAME_BYTES);
            if (!is_sdram_ptr(p))
                break;
            g_vrec.slot_addr[i] = (uint32_t)p;
            n++;
        }
        if (n == 0u) {
            g_vrec.alloc_fail = 1u;
            g_vrec.active     = 0u;
            return;
        }
        g_vrec.capacity = n;
        g_vrec.buf_addr = g_vrec.slot_addr[0];
    }
    uint32_t slot = g_vrec.wr_idx;
    uint32_t t0   = USEC_TIMER;
    vrec_copy_frame((void *)g_vrec.slot_addr[slot],
                    (const void *)LCD_FB_ADDR);
    uint32_t dt   = USEC_TIMER - t0;

    vrec_meta_t *m = &g_vrec.meta[slot];
    m->ts_us          = t0;
    m->copy_us        = dt;
    m->blit_us        = blit_us;
    m->wheel_first_us = g_vrec_acc.wheel_first_us;
    m->wheel_last_us  = g_vrec_acc.wheel_last_us;
    m->wheel_end_us   = g_vrec_acc.wheel_end_us;
    m->wheel_us       = g_vrec_acc.wheel_us;
    m->wupd_first_us  = g_vrec_acc.wupd_first_us;
    m->paint_first_us = g_vrec_acc.paint_first_us;
    m->row_get_us     = g_vrec_acc.row_get_us;
    m->utf_us         = g_vrec_acc.utf_us;
    m->glyph_us       = g_vrec_acc.glyph_us;
    m->fill_us        = g_vrec_acc.fill_us;
    m->wheel_cnt      = (uint16_t)g_vrec_acc.wheel_cnt;
    m->row_get_cnt    = (uint16_t)g_vrec_acc.row_get_cnt;
    m->glyph_cnt      = (uint16_t)g_vrec_acc.glyph_cnt;
    m->fill_cnt       = (uint16_t)g_vrec_acc.fill_cnt;
    g_vrec_acc.row_get_us     = 0u;
    g_vrec_acc.utf_us         = 0u;
    g_vrec_acc.glyph_us       = 0u;
    g_vrec_acc.fill_us        = 0u;
    g_vrec_acc.row_get_cnt    = 0u;
    g_vrec_acc.glyph_cnt      = 0u;
    g_vrec_acc.fill_cnt       = 0u;
    g_vrec_acc.wheel_first_us = 0u;
    g_vrec_acc.wheel_last_us  = 0u;
    g_vrec_acc.wheel_end_us   = 0u;
    g_vrec_acc.wheel_us       = 0u;
    g_vrec_acc.wupd_first_us  = 0u;
    g_vrec_acc.paint_first_us = 0u;
    g_vrec_acc.wheel_cnt      = 0u;
    if (rect != (const int32_t *)0) {
        m->rect[0] = (int16_t)rect[0];
        m->rect[1] = (int16_t)rect[1];
        m->rect[2] = (int16_t)rect[2];
        m->rect[3] = (int16_t)rect[3];
    } else {
        m->rect[0] = 0; m->rect[1] = 0; m->rect[2] = 240; m->rect[3] = 320;
    }

    if (dt < g_vrec.min_copy_us) g_vrec.min_copy_us = dt;
    if (dt > g_vrec.max_copy_us) g_vrec.max_copy_us = dt;
    g_vrec.sum_copy_us += dt;
    g_vrec.total_blits++;
    slot++;
    if (slot >= g_vrec.capacity)
        slot = 0u;
    g_vrec.wr_idx = slot;
}
#endif /* PATCH_VREC */

#ifdef PATCH_BATPROF
/*
 * Test-only battery-impact profiler (10-min A/B scenarios, zero USB traffic during run).
 * Measures directly from PP5022 hardware registers:
 *   - CPU idle % via CPU_Sleep (0x0A058C -> 0x60007000) exact microsecond timing
 *   - CPU clock-boost time via CLOCK_SOURCE (0x60006020)
 *   - Disk spin-ups & spinning seconds via DEV_EN (0x6000600C, bit 20 DEV_IDE0)
 *   - Backlight-on seconds via PWM0 (0x7000A000, bit 31 enable)
 *   - Decode/DSP (COP) active time via COP_CTL (0x60007004, bit 31 == 0 active)
 */
#define BATPROF_MAGIC 0x42415450u /* 'BATP' */

typedef struct {
    uint32_t magic;
    uint32_t active;
    uint32_t samples;
    uint32_t disk_spinups;
    uint32_t start_us;
    uint32_t stop_us;
    uint64_t total_us;
    uint64_t cpu_idle_us;
    uint64_t boost_us;
    uint64_t disk_us;
    uint64_t bl_us;
    uint64_t cop_active_us;
    uint32_t clk_hist[8];
    uint32_t last_clk_src;
    uint32_t last_pll_ctl;
    uint32_t last_dev_en;
    uint32_t last_pwm0;
    uint32_t last_cop_ctl;
    uint32_t cpu_sleeps;
    uint32_t dev_en_or;
    uint32_t dev_en_and;
} batprof_state_t;

batprof_state_t SNAPPY_INIT_ZERO g_bat;
static volatile uint32_t SNAPPY_INIT_ZERO g_bat_task_started;

void hook_bat_cpu_sleep(void) {
    uint32_t t0 = USEC_TIMER;
    *(volatile uint32_t *)0x60007000u = 0x80000000u;
    __asm__ volatile("nop\n\tnop\n\t" ::: "memory");
    if (g_bat.active == 1u) {
        uint32_t dt = USEC_TIMER - t0;
        g_bat.cpu_idle_us += (uint64_t)dt;
        g_bat.cpu_sleeps++;
    }
}

static void batprof_task(void) {
    uint32_t prev_ts = USEC_TIMER;
    uint32_t prev_disk = 0u;
    while (1) {
        STOCK_SLEEP_MS(10u);
        uint32_t now = USEC_TIMER;
        uint32_t dt = now - prev_ts;
        prev_ts = now;
        if (g_bat.active == 0u) {
            prev_disk = ((*(volatile uint32_t *)0x6000600cu) & 0x02000000u) ? 1u : 0u;
            continue;
        }
        if (g_bat.active == 2u) {
            /* Tail-drain mode: window ended while drive was still spinning; keep
             * counting ONLY disk_us until DEV_EN bit 25 drops low (30 s cap). */
            uint32_t dev_en = *(volatile uint32_t *)0x6000600cu;
            uint32_t disk_on = (dev_en & 0x02000000u) ? 1u : 0u;
            if (disk_on && (now - g_bat.stop_us) < 30000000u) {
                g_bat.disk_us += (uint64_t)dt;
                g_bat.last_dev_en = dev_en;
            } else {
                g_bat.active = 0u;
            }
            prev_disk = disk_on;
            continue;
        }
        uint32_t clk_src = *(volatile uint32_t *)0x60006020u;
        uint32_t pll_ctl = *(volatile uint32_t *)0x60006034u;
        uint32_t dev_en  = *(volatile uint32_t *)0x6000600cu;
        uint32_t gpiob   = *(volatile uint32_t *)0x6000d024u;
        uint32_t cop_ctl = *(volatile uint32_t *)0x60007004u;

        g_bat.samples++;
        g_bat.total_us += (uint64_t)dt;

        uint32_t src_sel = (clk_src >> 28) & 7u;
        g_bat.clk_hist[src_sel]++;
        /* PP5022 clock boost above idle 0x10137777 / 0x8a12500c */
        if (clk_src != 0x10137777u || pll_ctl != 0x8a12500cu)
            g_bat.boost_us += (uint64_t)dt;

        /* PP5022 IDE controller power/clock is DEV_EN bit 25 (0x02000000) */
        uint32_t disk_on = (dev_en & 0x02000000u) ? 1u : 0u;
        if (disk_on) {
            g_bat.disk_us += (uint64_t)dt;
            if (!prev_disk)
                g_bat.disk_spinups++;
        }
        prev_disk = disk_on;

        /* iPod Video 5.5G backlight enable is GPIOB bit 3 (0x08): 0x18=ON, 0x10=OFF */
        if (gpiob & 0x08u)
            g_bat.bl_us += (uint64_t)dt;

        if ((cop_ctl & 0x80000000u) == 0u)
            g_bat.cop_active_us += (uint64_t)dt;

        g_bat.last_clk_src = clk_src;
        g_bat.last_pll_ctl = pll_ctl;
        g_bat.last_dev_en  = dev_en;
        g_bat.last_pwm0    = gpiob;
        g_bat.last_cop_ctl = cop_ctl;
        g_bat.dev_en_or   |= dev_en;
        g_bat.dev_en_and  &= dev_en;
    }
}

static void batprof_start(void) {
    g_bat.active        = 0u;
    g_bat.magic         = BATPROF_MAGIC;
    g_bat.samples       = 0u;
    g_bat.disk_spinups  = 0u;
    g_bat.total_us      = 0u;
    g_bat.cpu_idle_us   = 0u;
    g_bat.boost_us      = 0u;
    g_bat.disk_us       = 0u;
    g_bat.bl_us         = 0u;
    g_bat.cop_active_us = 0u;
    for (uint32_t i = 0u; i < 8u; i++) g_bat.clk_hist[i] = 0u;
    g_bat.cpu_sleeps    = 0u;
    g_bat.dev_en_or     = 0u;
    g_bat.dev_en_and    = 0xffffffffu;
    g_bat.start_us      = USEC_TIMER;
    g_bat.stop_us       = 0u;
    if (!g_bat_task_started) {
        g_bat_task_started = 1u;
        STOCK_CREATE_TASK("batpf", batprof_task, (void *)0, 0x30u, 0x800u, 0u, 0u);
    }
    g_bat.active = 1u;
}

static void batprof_stop(void) {
    if (g_bat.active == 1u) {
        g_bat.stop_us = USEC_TIMER;
        uint32_t disk_on = ((*(volatile uint32_t *)0x6000600cu) & 0x02000000u) ? 1u : 0u;
        g_bat.active = disk_on ? 2u : 0u;
    }
}
#endif /* PATCH_BATPROF */

#ifdef PATCH_ALBUMS_CACHE
static void alb_invalidate_on_usb_eject(void);
#endif
#ifdef PATCH_BOOT_GUARD
/* VID-12: Bounded USB reset endpoint flush (replaces tail-call b 0x220fc0 @ 0x24d268).
 * Stock 0x220fc0 has three unbounded tight spin loops (ENDPTFLUSH / ENDPTSTAT / ENDPTPRIME)
 * in the high-priority USB event thread (0x24cd50); if a USB port reset (URI) lands while
 * the ARC USB DMA controller is wedged, the main ARM7 core spins forever, starving UI and
 * audio refill while COP drains the SDRAM buffer.
 * Bound all three loops to 10 ms (10,000 us; normal flush is < 50 us), then give up the
 * flush and clear URI so 0x24cd50 yields and UI + audio stay alive.
 */
volatile uint32_t SNAPPY_INIT_ZERO g_vid12_timeouts;
volatile uint32_t SNAPPY_INIT_ZERO g_vid12_flushes;
#if defined(PATCH_HARNESS) || defined(PATCH_LIVE_FB)
volatile uint32_t SNAPPY_INIT_ZERO g_vid12_fault_inject;
#endif

void hook_usb_reset_flush(uint8_t *dev) {
    if (!ui_is_up()) {
        ((void (*)(uint8_t *))0x00220fc0u)(dev);
        return;
    }
    /* 0x220fc8..0x220fd8: clear DEVICEADDR (dev+0x24, bits 31..25 = 0) */
    ((void (*)(void *, uint32_t, uint32_t, uint32_t))0x001c2880u)(dev + 0x24u, 31u, 25u, 0u);
    /* 0x220fdc..0x220fe4: clear ENDPTSETUPSTAT (*(dev+0x4c)) */
    volatile uint32_t *setupstat = *(volatile uint32_t **)(dev + 0x4cu);
    *setupstat = *setupstat;
    /* 0x220fe8..0x220ff0: clear ENDPTCOMPLETE (*(dev+0x6c)) */
    volatile uint32_t *complete = *(volatile uint32_t **)(dev + 0x6cu);
    *complete = *complete;

    g_vid12_flushes++;
    uint32_t t0 = USEC_TIMER;
    int timed_out = 0;
    volatile uint32_t *flush_reg = *(volatile uint32_t **)(dev + 0x5cu);
    volatile uint32_t *stat_reg  = *(volatile uint32_t **)(dev + 0x64u);

    do {
        *flush_reg = 0x00070007u;
        while (((uint32_t (*)(void *))0x0019f6b0u)(dev + 0x5cu) == 0u
#if defined(PATCH_HARNESS) || defined(PATCH_LIVE_FB)
               || g_vid12_fault_inject != 0u
#endif
        ) {
            if ((uint32_t)(USEC_TIMER - t0) >= 10000u) {
                timed_out = 1;
                break;
            }
        }
        if (timed_out)
            break;
        if ((uint32_t)(USEC_TIMER - t0) >= 10000u) {
            timed_out = 1;
            break;
        }
    } while (*stat_reg != 0u);

    if (!timed_out) {
        for (;;) {
            uint32_t in_p  = ((uint32_t (*)(void *, uint32_t, uint32_t))0x001c292cu)(dev + 0x54u, 18u, 16u);
            uint32_t out_p = ((uint32_t (*)(void *, uint32_t, uint32_t))0x001c292cu)(dev + 0x54u, 2u, 0u);
            if (in_p == 0u && out_p == 0u)
                break;
            if ((uint32_t)(USEC_TIMER - t0) >= 10000u) {
                timed_out = 1;
                break;
            }
        }
    }

    if (timed_out) {
        g_vid12_timeouts++;
#if defined(PATCH_HARNESS) || defined(PATCH_LIVE_FB)
        g_vid12_fault_inject = 0u; /* one-shot fault injection */
#endif
    }

    /* 0x221054..0x221060: clear URI bit 6 in USBSTS (dev+0x14) */
    ((void (*)(void *, uint32_t))0x001c290cu)(dev + 0x14u, 6u);
}
#endif /* PATCH_BOOT_GUARD */

#if defined(PATCH_BOOT_GUARD) || defined(PATCH_HARNESS) || defined(PATCH_LIVE_FB)
/* Hook @ 0x18424c (bl 0x128938):
 *   - F7 42 R: software Disk Mode reboot (ALWAYS enabled when PATCH_BOOT_GUARD is active,
 *     including clean release images, so users never need the hardware button combo).
 *   - F7 52 / F7 42 K / F7 42 W: SDRAM read & synthetic input (ONLY in harness/live_fb builds).
 */
#ifdef PATCH_LIVE_FB
static volatile uint32_t SNAPPY_INIT_ZERO g_test_seek_ms;
static volatile uint8_t SNAPPY_INIT_ZERO g_test_seek_pending;
#ifdef PATCH_CROSSFADE
static volatile uint8_t g_test_xfade_fallback;
#endif
#endif

#if defined(PATCH_LIVE_FB) || defined(PATCH_HARNESS)
#include "snappy_input.h"
static volatile struct snappy_input_queue g_usb_input;
static volatile uint8_t SNAPPY_INIT_ZERO g_usb_input_ready;
static void usb_input_init(void) {
    if (g_usb_input_ready) return;
    volatile uint32_t *p = (volatile uint32_t *)&g_usb_input;
    for (uint32_t i = 0; i < sizeof(g_usb_input)/4u; ++i) p[i] = 0u;
    g_usb_input_ready = 1u;
}

/* Stock 0x281348 signals exactly this semaphore after hardware publishes
 * input. USB publishes only commands and signals; event construction belongs
 * exclusively to the existing 0x28558c input task. CPU only: IRQ masking is
 * not a cross-core lock. Both hooks refuse consumption/submission on COP. */
static int usb_input_submit(uint32_t kind, uint32_t value, uint32_t down) {
    if (*(const volatile uint8_t *)0x60000000u != 0x55u) return 0;
    if ((kind == 'K' && (down > 1u ||
         (value != KEY_MENU && value != KEY_SELECT && value != KEY_PLAY &&
          value != KEY_NEXT && value != KEY_PREV))) ||
        (kind == 'W' && (int32_t)value == 0)) return 0;
    uint32_t mask = xfade_irq_save();
    usb_input_init();
    int accepted = snappy_input_push(&g_usb_input, kind, value, down, USEC_TIMER);
    xfade_irq_restore(mask);
    if (accepted) ((void (*)(uint32_t))0x000a67b0u)(0x7fu);
    return accepted;
}

static int usb_input_raw_key(uint32_t logical) {
    const volatile uint8_t *map = (const volatile uint8_t *)0x1081dac1u;
    for (uint32_t raw = 0u; raw < 5u; ++raw) {
        uint32_t mapped = raw;
        if (*(const volatile uint8_t *)0x1081dff2u) {
            if (raw == 0u) mapped = 4u;
            else if (raw == 1u) mapped = 2u;
            else if (raw == 2u) mapped = 1u;
            else if (raw == 4u) mapped = 0u;
        }
        if (map[mapped] == logical) return (int)raw;
    }
    return -1;
}

/* At stock 0xc9548, compose the sampled hardware mask without writing the
 * IRQ-owned packet. The stock previous-mask store and physical/synthetic OR
 * preserve a real held button when a synthetic release arrives. */
static uint32_t __attribute__((used,noinline)) input_composite_mask(uint32_t physical) {
    if (!ui_is_up() || *(const volatile uint8_t *)0x60000000u != 0x55u) return physical;
    return physical | (g_usb_input_ready ? g_usb_input.held_mask : 0u);
}
void __attribute__((naked)) hook_input_buttons(void) {
    __asm__ volatile(
        "stmdb sp!, {r0-r3,r12,lr}\n\t"
        "mrs r2, cpsr\n\t"
        "stmdb sp!, {r2,r3}\n\t"
        "ldr r0, [r6, #0x20]\n\t"
        "bl input_composite_mask\n\t"
        "mov r4, r0\n\t"
        "ldmia sp!, {r2,r3}\n\t"
        "msr cpsr_f, r2\n\t"
        "ldmia sp!, {r0-r3,r12,lr}\n\t"
        "bx lr");
}

/* Replaces ONLY the wait call at 0x2855bc; no new task and no UI-loop hook.
 * A timed stock wait is used only while a queued edge or watchdog release is
 * pending. The real hardware poll immediately following this call is intact.
 * Wake timeout units are stock RTOS units, not used to measure press length:
 * all edge spacing/watchdog decisions use the hardware microsecond timer. */
int hook_input_wait(uint32_t signal) {
    if (!ui_is_up() || *(const volatile uint8_t *)0x60000000u != 0x55u)
        return ((int (*)(uint32_t))0x000a6924u)(signal);
    uint32_t init_mask = xfade_irq_save();
    usb_input_init();
    xfade_irq_restore(init_mask);
    int pending = g_usb_input.head != g_usb_input.tail || g_usb_input.held_key;
    int result = pending ? ((int (*)(uint32_t,uint32_t))0x000a697cu)(signal, 10u)
                         : ((int (*)(uint32_t))0x000a6924u)(signal);
    uint32_t now = USEC_TIMER;
    struct snappy_input_command command;
    int have = 0;
    /* Do not start synthetic work while physical keys/touch are active. A
     * synthetic release must still run so a lost host cannot hold a key. */
    volatile uint32_t *hw = (volatile uint32_t *)0x1081d998u;
    int physical_idle = (hw[8] & 0x1fu) == 0u && (hw[9] & 0x40000000u) == 0u;
    uint32_t mask = xfade_irq_save();
    if (g_usb_input.held_key &&
        (uint32_t)(now - g_usb_input.held_since) >= SNAPPY_INPUT_RELEASE_US) {
        command.kind = 'K'; command.value = g_usb_input.held_key; command.down = 0u;
        command.submitted_us = now;
        ++g_usb_input.auto_releases;
        if (g_usb_input.head == g_usb_input.tail) g_usb_input.requested_key = 0u;
        g_usb_input.last_us = now; g_usb_input.clock_valid = 1u; have = 1;
    } else if (g_usb_input.held_key || physical_idle) {
        have = snappy_input_pop(&g_usb_input, now, &command);
    }
    xfade_irq_restore(mask);
    if (!have) return result;
    if (command.kind == 'K') {
        if (command.down && g_usb_input.held_key) return result;
        if (!command.down && g_usb_input.held_key != command.value) return result;
        int raw = usb_input_raw_key(command.value);
        if (raw < 0) return result;
        /* Compose with real hardware at the stock mask load below. The
         * unchanged stock edge detector/dispatcher owns all key events. */
        static const uint8_t bits[5] = {16u, 2u, 4u, 1u, 8u};
        g_usb_input.held_mask = command.down ? bits[raw] : 0u;
        g_usb_input.held_key = command.down ? command.value : 0u;
        g_usb_input.held_since = now;
        g_usb_input.held_submitted = command.submitted_us;
    } else if (!g_usb_input.held_key) {
        /* Exact emitted-wheel tail of 0xdd084..0xdd0a0. Host supplies an
         * already-decoded tick (not an ADC coordinate). Leave touch/velocity
         * flags alone; the stock timer and pending latch coalesce naturally. */
        hw[4] += (uint32_t)(int32_t)(int8_t)command.value;
        hw[3] = 0u;
        ((void (*)(void))0x000cd658u)();
        if (*(volatile uint8_t *)hw == 0u)
            ((void (*)(void))0x000cd6a0u)();
    }
    return result;
}
#endif

#include "snappy_ui_snapshot.h"

#ifdef PATCH_SCREENSHOT
#if !defined(PATCH_LIVE_FB) || !defined(TRANSITION_TRACE)
#error screenshot requires live_fb and transition_trace
#endif
#ifdef STAR_TIMING_DIAGNOSTIC
#error screenshot overlaps the star timing K/Y offsets
#endif
/* With album_rows, .bss uses 195740 of 258048 bytes. A 153600-byte
 * snapshot cannot fit. Read live RGB565 pixels directly (may tear),
 * with only a page latch in RAM and no USB data phase (VID-16). */
static uint16_t screenshot_half(uint32_t off) {
    static uint32_t page;
    if (!ui_is_up()) return 0xffffu;
    if (off >= 0xcf00u && off <= 0xcf12u) {
        page = off - 0xcf00u;
        return (uint16_t)page;
    }
    if (off >= 0xd000u && off < 0xe000u && page <= 18u) {
        uint32_t pixel = page * 4096u + (off - 0xd000u);
        if (pixel < LCD_WIDTH * LCD_HEIGHT)
            return ((const volatile uint16_t *)LCD_FB_ADDR)[pixel];
    }
    return 0xffffu;
}
#endif

void *hook_scsi_exec(void *out_status, void *lun, void *cmd_obj) {
#ifdef PATCH_LIVE_FB
#ifdef TRANSITION_TRACE
    const uint8_t *trace_cdb=((const uint8_t *)cmd_obj)+0x0cu;
    if(trace_cdb[0]==0xf7u && trace_cdb[1]==0x42u && trace_cdb[2]=='K' && trace_cdb[5]=='Y') {
        uint32_t off=((uint32_t)trace_cdb[3]<<8)|trace_cdb[4];
        uint16_t val=0xffffu;
#ifdef STAR_TIMING_DIAGNOSTIC
        if(ui_is_up() && ((off>=0xb300u && off<0xb30cu) || off>=0xc000u)) val=st_half(off);
        else
#endif
#ifdef STAR_PAINT_DIAGNOSTIC
        if(ui_is_up() && off>=0xb200u && off<0xb200u+STAR_DIAG_WORDS*2u) {
            uint32_t h=off-0xb200u;
            if(h==0u) for(uint32_t i=0;i<STAR_DIAG_WORDS;i++) star_diag_latched[i]=star_diag_cache[i];
            val=(uint16_t)(star_diag_latched[h>>1]>>((h&1u)*16u));
        }
        else if(ui_is_up() && off>=0xb400u && off<0xb400u+STAR_PIXEL_HALVES) {
            uint32_t h=off-0xb400u;
            if(h==0u) for(uint32_t i=0;i<STAR_PIXEL_HALVES;i++) star_pixels_latched[i]=star_pixels_cache[i];
            val=star_pixels_latched[h];
        }
        else
#endif
#ifdef PATCH_SCREENSHOT
        if (off >= 0xcf00u && off < 0xe000u) val = screenshot_half(off);
        else
#endif
/* Preserve release XFADE_GUARD_FAILURE site IDs (__LINE__) below. */
#line 2480
        if(off>=0x9000u && off<0xb200u) val=incident_half(off);
        else if(ui_is_up() && off>=0x8200u && off<0x8200u+UI_SNAPSHOT_COMPACT_HALVES)
            val=ui_snapshot_compact_half(off-0x8200u);
        else if(ui_is_up() && off>=0x8000u && off<0x8000u+UI_SNAPSHOT_WORDS*2u)
            val=ui_snapshot_half(off-0x8000u);
        else if(ui_is_up() && g_ui_snapshot_cache_ready && off>=0x8300u && off<0x8320u) {
            uint32_t half=off-0x8300u;
            val=(uint16_t)(((const volatile uint32_t *)g_ui_callback_state)[half>>1]>>((half&1u)*16u));
        }
        else if(off<sizeof(transition_trace)/2u) val=((const volatile uint16_t *)&transition_trace)[off];
        uint16_t status=(uint16_t)(2u|(5u<<8));
        ((uint16_t *)out_status)[0]=status;((uint16_t *)out_status)[1]=val;
        *(uint16_t *)((uint8_t *)lun+0x5cu)=status;
        *(uint16_t *)((uint8_t *)lun+0x5eu)=val;
        return out_status;
    }
#endif
    /* K / X pages use stock persisted sense only (VID-16); no SEND_IN,
     * allocation, keys, playback control, or crossfade-state mutation. */
#ifdef PATCH_CROSSFADE
    const uint8_t *diag_cdb = ((const uint8_t *)cmd_obj) + 0x0cu;
    if (ui_is_up() && diag_cdb[0] == 0xf7u && diag_cdb[1] == 0x42u &&
        diag_cdb[2] == 'K' && diag_cdb[5] == 'X') {
        uint8_t asc = 0xffu, ascq = 0xffu;
        if (diag_cdb[3] == 0u) {
            asc = 0xa0u | (g_boot_latch.xfade_init_state & 3u) |
                4u | ((g_boot_latch.xfade_disabled != 0u) ? 8u : 0u);
            ascq = g_boot_latch.abort_reason;
        } else if (diag_cdb[3] == 1u) {
            /* The existing UI/audio initialization owns pointer resolution.
             * A diagnostic read must never enter the stock Settings registry
             * or the mutating migration resolver from the SCSI task. */
            const uint8_t *pdata = xfade_bss_ready() ? g_xfade_pdata : (const uint8_t *)0;
            asc = 0xb0u;
            if (xfade_guard_sdram_span_ok((uint32_t)pdata, XFADE_PDATA_MIN_EXTENT, 3u))
                ascq = *(const volatile uint8_t *)(pdata + 0xb57u);
        }
#if defined(SETTINGS_TRACE) && defined(PATCH_GROUP_SETTINGS)
        if(diag_cdb[3]>=18u) {
            uint16_t v=settings_group_sense(diag_cdb[3]);
            asc=(uint8_t)(v>>8); ascq=(uint8_t)v;
        }
#endif
        if (diag_cdb[3] == 17u) { asc = 0xd1u; ascq = g.np_canvas_ready; }
        if ((diag_cdb[3] >= 2u && diag_cdb[3] <= 7u) || diag_cdb[3] == 16u) {
            uint16_t payload = xfade_read_join_sense(diag_cdb[3]);
            asc = (uint8_t)(payload >> 8); ascq = (uint8_t)payload;
        }
        /* UI time provenance, zero-data TEST sense pages. Read-only and
         * bounded like the existing join pages; no framebuffer transport. */
        if (diag_cdb[3] >= 8u && diag_cdb[3] <= 15u) {
            uint8_t page = diag_cdb[3] - 8u;
            uint32_t value = 0xffffffffu;
            const uint8_t *np = *(const uint8_t *volatile *)NP_SINGLETON_ADDR;
            if (xfade_guard_sdram_span_ok((uint32_t)np, 0x520u, 3u)) {
                if (page < 4u) {
                    if (page < 2u) {
                        value = g_np_time.position;
                    } else {
                        const uint8_t *tr = *(const uint8_t **)(np + 0x2cu);
                        if (xfade_guard_sdram_span_ok((uint32_t)tr, 0x5cu, 3u))
                            value = *(const volatile uint32_t *)(tr + 0x58u);
                    }
                } else {
                    const uint8_t *player = *(const uint8_t **)(np + 0x1cu);
                    const uint8_t *holder = xfade_guard_sdram_span_ok((uint32_t)player, 0xca4u, 3u)
                        ? *(const uint8_t **)(player + 0xca0u) : (const uint8_t *)0;
                    const uint8_t *engine = xfade_guard_sdram_span_ok((uint32_t)holder, 8u, 3u)
                        ? *(const uint8_t **)(holder + 4u) : (const uint8_t *)0;
                    if (xfade_guard_sdram_span_ok((uint32_t)engine, XFADE_ENGINE_MIN_EXTENT, 3u))
                        value = *(const volatile uint32_t *)(engine + ((page < 6u) ? 0x2778u : 0x2998u));
                }
            }
            uint16_t payload = (uint16_t)(value >> ((page & 1u) * 16u));
            asc = (uint8_t)(payload >> 8); ascq = (uint8_t)payload;
        }
        uint16_t s0 = (uint16_t)(2u | (5u << 8));
        uint16_t s1 = (uint16_t)(((uint16_t)asc << 8) | ascq);
        ((uint16_t *)out_status)[0] = s0;
        ((uint16_t *)out_status)[1] = s1;
        *(uint16_t *)((uint8_t *)lun + 0x5cu) = s0;
        *(uint16_t *)((uint8_t *)lun + 0x5eu) = s1;
        return out_status;
    }
#endif
    /* Pre-UI diagnostic uses stock REQUEST SENSE, never a patch data-IN buffer.
     * Only stock-initialized RAM is read before the masked init-zero clear. */
    if (!ui_is_up()) {
        const uint8_t *pre_cdb = ((const uint8_t *)cmd_obj) + 0x0cu;
        if (pre_cdb[0] == 0xF7u && pre_cdb[1] == 0x42u && pre_cdb[2] == 'K') {
            uint32_t lv = *(const volatile uint32_t *)FAILSAFE_BOOT_ONCE_LATCH_ADDR;
            uint8_t asc = (lv == 0u) ? 0x90u
                : (lv == FAILSAFE_BOOT_ONCE_LATCH_INFLIGHT) ? 0x91u
                : (lv == FAILSAFE_BOOT_ONCE_LATCH_ABORTED) ? 0x92u
                : (lv == FAILSAFE_BOOT_ONCE_LATCH_MAGIC) ? 0x93u : 0x9fu;
            uint8_t ascq =
                ((*(const volatile uint32_t *)STOCK_UI_READY_500_ADDR == FAILSAFE_UI_READY_WORD) ? 0x01u : 0u) |
                ((*(const volatile uint8_t *)STOCK_LCD_FIRST_BLIT_ADDR != 0u) ? 0x02u : 0u) |
                ((*(const volatile uint8_t *)STOCK_LCD_READY_STATE_ADDR == 4u) ? 0x04u : 0u) |
                (xfade_guard_sdram_span_ok((uint32_t)STOCK_GET_APP_MGR(), 4u, 3u) ? 0x08u : 0u) |
                (xfade_guard_sdram_span_ok((uint32_t)*(void *volatile *)NP_SINGLETON_ADDR, 0x30u, 3u) ? 0x10u : 0u) |
                ((*(const volatile uint32_t *)KEY_DOWN_TABLE_ADDR != 0u) ? 0x20u : 0u);
            uint16_t s0 = (uint16_t)(2u | (5u << 8));
            uint16_t s1 = (uint16_t)(((uint16_t)asc << 8) | ascq);
            ((uint16_t *)out_status)[0] = s0;
            ((uint16_t *)out_status)[1] = s1;
            *(uint16_t *)((uint8_t *)lun + 0x5cu) = s0;
            *(uint16_t *)((uint8_t *)lun + 0x5eu) = s1;
            return out_status;
        }
    }
#endif
    if (!ui_is_up())
        return STOCK_SCSI_EXEC(out_status, lun, cmd_obj);
    uint8_t *cdb = ((uint8_t *)cmd_obj) + 0x0c;
    if (cdb[0] == 0xF7u) {
        if (cdb[1] == 0x42u && cdb[2] == 'R') {
            STOCK_SET_BOOT_MODE(1u);
            STOCK_REBOOT();
        }
#if defined(PATCH_HARNESS) || defined(PATCH_LIVE_FB)
        if (cdb[1] == 0x52u) {
            uint32_t addr = ((uint32_t)cdb[2] << 24) | ((uint32_t)cdb[3] << 16) |
                            ((uint32_t)cdb[4] << 8)  |  (uint32_t)cdb[5];
            uint32_t len  = ((uint32_t)cdb[6] << 8)  |  (uint32_t)cdb[7];
            uint32_t end  = addr + len;
            /* SDRAM cached/uncached 64 MiB aliases (no crossing), IRAM, known MMIO. */
            int safe = (end >= addr) && (
                (addr >= 0x10000000u && end <= 0x14000000u) ||
                (addr >= 0x14000000u && end <= 0x18000000u) ||
                (addr >= 0x40000000u && end <= 0x40020000u) ||
                (addr >= 0x60000000u && end <= 0x60010000u)
            );
            if (!safe) {
                *(uint32_t *)out_status = 1u;
                return out_status;
            }
            void *ptr = (void *)addr;
            STOCK_SCSI_SEND_IN(cmd_obj, len, &ptr);
            goto ok;
        }
#ifdef PATCH_BOOT_GUARD
        if (cdb[1] == 0x42u && cdb[2] == 'F') {
            /* Test-only VID-12 one-shot fault injection: force ENDPTFLUSH loop to time out on next URI */
            g_vid12_fault_inject = (cdb[3] != 0u) ? 1u : 0u;
            goto ok;
        }
#endif
#ifdef PATCH_LIVE_FB
        if (cdb[1] == 0x42u && cdb[2] == 'O') {
            /* Zero-data TEST control for matched overlay-on/off camera runs. */
            g.np_overlay_off = cdb[3] ? 1u : 0u;
            goto ok;
        }
#ifdef PATCH_CROSSFADE
        if (cdb[1] == 0x42u && cdb[2] == 'J' && cdb[3] == 0x11u) {
            /* One-shot TEST fallback request. The PCM owner consumes it;
             * USB never touches descriptors, samples or player state. */
            g_test_xfade_fallback = cdb[4] == 1u ? 1u : 0u;
            goto ok;
        }
#endif
        if (cdb[1] == 0x42u && cdb[2] == 'S') {
            /* Test-only VID-05 setup seek: invoke stock Player::SeekMs(np->player, pos_ms) on UI thread */
            g_test_seek_ms = ((uint32_t)cdb[3] << 24) | ((uint32_t)cdb[4] << 16) |
                             ((uint32_t)cdb[5] << 8)  |  (uint32_t)cdb[6];
            g_test_seek_pending = 1u;
            goto ok;
        }
        if (cdb[1] == 0x42u && cdb[2] == 'M') {
            /* Test-only VID-08 Shuffle/Repeat RAM setter (never touches Settings UI or disk Preferences):
             * cdb[3] = shuffle (0=Off, 1=Songs, 2=Albums), cdb[4] = repeat (0=Off, 1=All, 2=One). */
            uint8_t shuf = cdb[3];
            uint8_t rep  = cdb[4];
            uint8_t *s = (uint8_t *)STOCK_GET_SETTINGS();
            if (is_sdram_ptr(s)) {
                if (shuf <= 2u) s[SETTINGS_SHUFFLE_OFF] = shuf;
                if (rep <= 2u)  s[SETTINGS_REPEAT_OFF]  = rep;
            }
            uint8_t *pdata = is_sdram_ptr(s) ? *(uint8_t **)(s + 0xca0u) : (uint8_t *)0;
            if (is_sdram_ptr(pdata)) {
                if (shuf <= 2u) {
                    pdata[0x20u] = (shuf != 0u) ? 1u : 0u;
                    pdata[0x92u] = (shuf == 2u) ? 1u : 0u;
                }
                if (rep <= 2u) {
                    /* pdata+0x1c encoding: 0=Off, 1=One, 2=All (0x9e96c maps 1->2, 2->1) */
                    *(volatile uint32_t *)(pdata + 0x1cu) = (rep == 1u) ? 2u : (rep == 2u ? 1u : 0u);
                }
            }
            void *qmgr = ((void *(*)(void))0x00196418u)();
            if (is_sdram_ptr(qmgr)) {
                uint8_t *plst = *(uint8_t **)((uint8_t *)qmgr + 4u);
                if (is_sdram_ptr(plst) && rep <= 2u) {
                    *(volatile uint16_t *)(plst + 0xe4u) = (uint16_t)rep;
                }
            }
            goto ok;
        }
#endif
        if (cdb[1] == 0x42u && (cdb[2] == 'K' || cdb[2] == 'W')) {
#ifdef PATCH_INPUT_LEGACY_CONTROL
            /* Diagnostic A/B image only; never selectable in release builds. */
            if (cdb[9] == 0xa5u) goto legacy_usb_input;
#endif
            if (cdb[9] != 0u || (cdb[2] == 'W' && (cdb[4] || cdb[5]))) {
                *(uint32_t *)out_status = 1u;
                return out_status;
            }
            uint32_t value = cdb[2] == 'W' ? (uint32_t)(int32_t)(int8_t)cdb[3] : cdb[3];
            if (!usb_input_submit(cdb[2], value, cdb[4])) {
                *(uint32_t *)out_status = 1u;
                return out_status;
            }
            goto ok;
        }
#ifdef PATCH_INPUT_LEGACY_CONTROL
        legacy_usb_input:
        if (cdb[1] == 0x42u && cdb[2] == 'K') {
#if defined(PATCH_HOLDSELECT) || defined(PATCH_NOOTG)
            void hook_hw_key(int keycode, int is_down, int is_isr);
            hook_hw_key((int)cdb[3], (int)cdb[4], 0);
#else
            STOCK_POST_KEY((int)cdb[3], (int)cdb[4], 0);
#endif
            goto ok;
        }
        if (cdb[1] == 0x42u && cdb[2] == 'W') {
            if (cdb[5] == 1u)
                *(volatile uint32_t *)0x1081d9bcu |= 0x40000000u;
            else if (cdb[5] == 2u)
                *(volatile uint32_t *)0x1081d9bcu &= ~0x40000000u;
            if (cdb[4] != 0u) {
                *(volatile uint32_t *)0x1081dfc0u = USEC_TIMER;
                volatile uint32_t *vel = (volatile uint32_t *)0x10882394u;
                for (uint32_t k = 0u; k < 16u; k++) vel[k] = (uint32_t)cdb[4];
            }
            *(volatile int32_t *)0x1081d9a8u += (int8_t)cdb[3];
            uint32_t ev[7] = { 0x5765656cu /* 'Weel' */, 0u, 0u, 0u, 0u, 0u, 0u };
            STOCK_POST_EVENT(ev, 0);
            goto ok;
        }
#endif
#ifdef PATCH_VREC
        if (cdb[1] == 0x42u && cdb[2] == 'V') {
            if (cdb[3] == 1u) {
                vrec_start();
            } else if (cdb[3] == 2u && !g_vrec_burst_running) {
                g_vrec_burst_delta = (cdb[4] != 0u) ? (int8_t)cdb[4] : 8;
                g_vrec_burst_ms    = (cdb[5] != 0u) ? (uint32_t)cdb[5] : 16u;
                g_vrec_burst_touch = (cdb[6] != 0u) ? 1u : 0u;
                g_vrec_burst_count = (cdb[7] != 0u) ? (uint32_t)cdb[7] : 30u;
                g_vrec_burst_running = 1u;
                STOCK_CREATE_TASK("vrecw", vrec_wheel_burst_task, (void *)0, 0x30u, 0x800u, 0u, 0u);
#ifdef PATCH_FAST_SCROLL
            } else if (cdb[3] == 3u) {
                /* Test-only: force full stock repaint of current list (cdb[4]: 0=re-enable, 1=disable dscroll) */
                extern void dscroll_force_full_repaint(uint32_t disable_flag);
                dscroll_force_full_repaint(cdb[4]);
#endif
            } else {
                vrec_stop();
            }
            goto ok;
        }
#endif
#ifdef PATCH_BATPROF
        if (cdb[1] == 0x42u && cdb[2] == 'B') {
            if (cdb[3] == 1u)
                batprof_start();
            else
                batprof_stop();
            goto ok;
        }
#endif
        if (0) {
        ok:
            *(uint32_t *)out_status = 0u;
            return out_status;
        }
#endif /* PATCH_HARNESS || PATCH_LIVE_FB */
    }
#ifdef PATCH_ALBUMS_CACHE
    /* Any USB mass-storage eject (SCSI START STOP UNIT, LoEj=1 Start=0) ends a
     * host sync/disk session: unconditionally invalidate Albums & Artists caches. */
    if (cdb[0] == 0x1bu && (cdb[4] & 3u) == 2u) {
        alb_invalidate_on_usb_eject();
    }
#endif
#if defined(PATCH_HARNESS) && (defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED))
    if (cdb[0] == 0x1bu && (cdb[4] & 3u) == 2u)
        g_test_ejected = 1u;
#endif
    return STOCK_SCSI_EXEC(out_status, lun, cmd_obj);
}
#endif /* PATCH_BOOT_GUARD || PATCH_HARNESS || PATCH_LIVE_FB */

#if defined(PATCH_HOLDSELECT) || defined(PATCH_NOOTG)

/* Hold notifications can be delayed beyond release, or arrive during a newer
 * short press. A consumed latch belongs to the current physical/input-task
 * press, never to a timer message from an earlier press. */
static volatile uint32_t SNAPPY_INIT_ZERO g_select_down_us;
static volatile uint8_t SNAPPY_INIT_ZERO g_select_down;
static int select_hold_is_current(void) {
    /* Stock owns the nominal 500 ms threshold; tolerate its tick phase. */
    return g_select_down && (uint32_t)(USEC_TIMER-g_select_down_us)>=400000u;
}

/* Album-row TEST image: four bounded words in the existing committed UI ring.
 * 27: producer notice, age, down/consumed, decision (0 reject,1 accept,2 duplicate).
 * 28: popup TrackRec/controller/app and stage (0 invalid,1 enter,2 push,3 allocation refusal).
 * 29: DB/row/count/entries; 30: SongList view/model/DB/row. */
#ifdef SELECT_HOLD_DIAGNOSTIC
#define SELECT_RECORD(k,a,b,c,d) TRANSITION(k,a,b,c,d)
#else
#define SELECT_RECORD(k,a,b,c,d) ((void)0)
#endif

/* Hook @ 0x1ac04c (replaces bl 0x151890 inside key-hold timer task) */
void hook_hold_post_event(void *ev) {
    if (ui_is_up() && ev != (void *)0) {
        uint32_t *w = (uint32_t *)ev;
        uint32_t ev_type = w[0];
        uint32_t keycode = (w[5] >> 16) & 0xffu;
        if ((ev_type == EV_KEY_PRESS_HOLD || ev_type == EV_KEY_AUTOREPEAT) &&
            keycode == (uint32_t)KEY_SELECT) {
            if (!select_hold_is_current()) {
                SELECT_RECORD(27u,ev_type,USEC_TIMER-g_select_down_us,
                              g_select_down|(g_hold_sel_consumed<<8),0u);
                /* The stock timer producer can set this byte before calling
                 * us (1ac008). It cannot belong to an unconsumed new tap. */
                if (g_select_down && !g_hold_sel_consumed)
                    *(volatile uint8_t *)(KEY_SUPP_TABLE_ADDR + (uint32_t)KEY_SELECT) = 0u;
                return;
            }
#ifdef PATCH_HOLDSELECT
            if (get_setting_vis(SETTING_HOLD_SELECT)) {
                if (g_hold_sel_consumed)
                {
                    SELECT_RECORD(27u,ev_type,USEC_TIMER-g_select_down_us,
                                  g_select_down|(g_hold_sel_consumed<<8),2u);
                    return;
                }
                SELECT_RECORD(27u,ev_type,USEC_TIMER-g_select_down_us,
                              g_select_down|(g_hold_sel_consumed<<8),1u);
                g_hold_sel_consumed = 1u;
                *(volatile uint8_t *)(KEY_SUPP_TABLE_ADDR + (uint32_t)KEY_SELECT) = 1u;
                uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
                if (is_nowplaying_visible(np)) {
                    SELECT_RECORD(31u,np,g_ui_snapshot_mmv,g_np_view_5fce,1u);
                    g_np_popup_pending = 1u;
                    return;
                }
                SELECT_RECORD(31u,np,g_ui_snapshot_mmv,g_np_view_5fce,0u);
                /* Promote 'kAut' -> 'kP&H' at 500 ms so SongListView::OnEvent (ev->type==6)
                 * fires hook_songlist_hold_select and stops the autorepeat timer.
                 */
                w[0] = EV_KEY_PRESS_HOLD;
            }
#ifdef PATCH_NOOTG
            else if (ev_type == EV_KEY_PRESS_HOLD) {
                g_hold_sel_consumed = 1u;
                return;
            }
#endif
#else
            if (ev_type == EV_KEY_PRESS_HOLD) {
                g_hold_sel_consumed = 1u;
                return;
            }
#endif
        }
    }
    STOCK_DISPATCH_EV(ev);
    SELECT_RECORD(31u,ev,0u,0u,4u);
}

/* Hook @ 0x0adb08 (replaces bl 0x1ac198 PostKeyEvent in hardware key dispatcher) */
void hook_hw_key(int keycode, int is_down, int is_isr) {
    TRANSITION(10u,keycode,is_down,is_isr,0u);
    if (!ui_is_up()) {
        STOCK_POST_KEY(keycode, is_down, is_isr);
        return;
    }
#ifdef PATCH_VREC
    if (keycode == KEY_PREV) {
        g_vrec_prev_down = is_down ? 1u : 0u;
        if (is_down && g_vrec_next_down) {
            if (g_vrec.active) vrec_stop(); else vrec_start();
            *(volatile uint8_t *)(KEY_SUPP_TABLE_ADDR + (uint32_t)KEY_PREV) = 1u;
            return;
        }
    } else if (keycode == KEY_NEXT) {
        g_vrec_next_down = is_down ? 1u : 0u;
        if (is_down && g_vrec_prev_down) {
            if (g_vrec.active) vrec_stop(); else vrec_start();
            *(volatile uint8_t *)(KEY_SUPP_TABLE_ADDR + (uint32_t)KEY_NEXT) = 1u;
            return;
        }
    }
#endif
    if (keycode == KEY_SELECT) {
        if (is_down) {
            g_select_down_us = USEC_TIMER;
            g_select_down = 1u;
            g_hold_sel_consumed = 0u;
        } else {
#ifdef PATCH_HOLDSELECT
            /* The producer can run after key-up. Complete an eligible press
             * here before PostKeyEvent decides whether to emit a short
             * release. Queue the hold for the UI task, never dispatch UI
             * handlers from the input task. The producer's later notice is
             * stale and cannot consume a newer short tap. */
            if (g_select_down && !g_hold_sel_consumed &&
                (uint32_t)(USEC_TIMER-g_select_down_us)>=500000u &&
                get_setting_vis(SETTING_HOLD_SELECT)) {
                uint32_t hold_ev[6]={EV_KEY_PRESS_HOLD,0u,0u,0u,0u,
                                    (uint32_t)KEY_SELECT<<16};
                g_hold_sel_consumed=1u;
                SELECT_RECORD(27u,EV_KEY_PRESS_HOLD,USEC_TIMER-g_select_down_us,
                              g_select_down|(g_hold_sel_consumed<<8),3u);
                /* Now Playing opens Options through its deferred flag; stock's
                 * own NP hold handler must not see this press. */
                if (is_nowplaying_visible(*(uint8_t *volatile *)NP_SINGLETON_ADDR))
                    g_np_popup_pending=1u;
                else
                    STOCK_POST_EVENT(hold_ev,is_isr);
            }
#endif
            g_select_down = 0u;
            if (g_hold_sel_consumed)
                *(volatile uint8_t *)(KEY_SUPP_TABLE_ADDR + (uint32_t)KEY_SELECT) = 1u;
        }
    }
    STOCK_POST_KEY(keycode, is_down, is_isr);
}

#endif /* PATCH_HOLDSELECT || PATCH_NOOTG */

#ifdef PATCH_HOLDSELECT

static void free_saved_db_snapshot(void) {
    if (!g_saved_db_valid)
        return;
    if (g_saved_db.c88) STOCK_DB_FREE((void *)g_saved_db.c88);
    if (g_saved_db.c8c) STOCK_DB_FREE((void *)g_saved_db.c8c);
    g_saved_db_valid = 0u;
}

static void snapshot_db_cur_if_needed(void) {
    uint8_t *db = get_np_db();
    if (!db)
        return;
    uint32_t *p = (uint32_t *)(db + 0xc88u);
    if (p[0] && !g_saved_db_valid) {
        g_saved_db.c34 = *(uint32_t *)(db + 0xc34u);
        g_saved_db.c38 = *(uint8_t *)(db + 0xc38u);
        g_saved_db.c88 = p[0]; g_saved_db.c8c = p[1]; g_saved_db.c90 = p[2];
        p[0] = p[1] = p[2] = 0u;
        g_saved_db_valid = 1u;
    } else {
        STOCK_DB_CLR_CUR(db);
    }
    *(uint32_t *)(db + 0xc34u) = 3u; /* stock album disc/track sort order */
    *(uint8_t *)(db + 0xc38u)  = 0u;
}

static void restore_db_cur_if_saved(void) {
    uint8_t *db = g_saved_db_valid ? get_np_db() : (uint8_t *)0;
    if (!db)
        return;
    STOCK_DB_CLR_CUR(db);
    uint32_t *p = (uint32_t *)(db + 0xc88u);
    *(uint32_t *)(db + 0xc34u) = g_saved_db.c34;
    *(uint8_t *)(db + 0xc38u)  = g_saved_db.c38;
    p[0] = g_saved_db.c88; p[1] = g_saved_db.c8c; p[2] = g_saved_db.c90;
    g_saved_db_valid = 0u;
}

static void set_browse_filter_from_tr(const uint8_t *tr, int is_album) {
    g_filter_u16_pstr[0] = 0u;
#ifdef PATCH_ALBUM_ARTIST
    g_filter_alb_art_pstr[0] = 0u;
#endif
    g_browse_title[0] = '\0';
    if (!is_sdram_ptr(tr))
        return;
#ifdef PATCH_ALBUM_ARTIST
    if (!is_album) {
        uint8_t *tdat = *(uint8_t *const *)tr;
        if (is_sdram_ptr(tdat)) {
            ((void (*)(void *))0x000a7200u)(tdat); /* TDAT_LOCK */
            const uint16_t *p = (const uint16_t *)0;
            uint32_t plen = 0u;
            hook_tr_get_eff_artist((uint8_t *)tr, &p, &plen);
            incident_extract_raw((uint8_t *)tr);
#ifdef TRANSITION_TRACE
            g_browse_key_ptr=(uint32_t)p;g_browse_key_len=plen;
#endif
            if (plen > 255u) plen = 255u;
            /* StringPool UTF-16 data may be 2 mod 4; object alignment is inapplicable. */
            if (plen > 0u && xfade_guard_sdram_span_ok((uint32_t)p, plen * 2u, 1u)) {
                g_filter_u16_pstr[0] = (uint16_t)plen;
                for (uint32_t i = 0u; i < plen; i++)
                    g_filter_u16_pstr[1u + i] = p[i];
            }
            ((void (*)(void *))0x000b9f20u)(tdat); /* TDAT_UNLOCK */
        }
    } else {
        STOCK_TR_COPY_ALBUM(tr, g_filter_u16_pstr);
        if ((*(const uint8_t *)(tr + 0x15u) & 2u) == 0u) {
            uint8_t *tdat = *(uint8_t *const *)tr;
            if (is_sdram_ptr(tdat)) {
                ((void (*)(void *))0x000a7200u)(tdat); /* TDAT_LOCK */
                const uint16_t *p = (const uint16_t *)0;
                uint32_t plen = 0u;
                hook_tr_get_eff_artist((uint8_t *)tr, &p, &plen);
            incident_extract_raw((uint8_t *)tr);
#ifdef TRANSITION_TRACE
            g_browse_key_ptr=(uint32_t)p;g_browse_key_len=plen;
#endif
                if (plen > 255u) plen = 255u;
                if (plen > 0u && xfade_guard_sdram_span_ok((uint32_t)p, plen * 2u, 1u)) {
                    g_filter_alb_art_pstr[0] = (uint16_t)plen;
                    for (uint32_t i = 0u; i < plen; i++)
                        g_filter_alb_art_pstr[1u + i] = p[i];
                }
                ((void (*)(void *))0x000b9f20u)(tdat); /* TDAT_UNLOCK */
            }
        }
    }
#else
    (is_album ? STOCK_TR_COPY_ALBUM : STOCK_TR_COPY_ARTIST)(tr, g_filter_u16_pstr);
#endif
    uint32_t n = g_filter_u16_pstr[0];
    if (n > 255u) n = 255u;
    char *o = g_browse_title, *end = g_browse_title + sizeof(g_browse_title) - 4u;
    for (uint32_t i = 0u; i < n && o < end; i++) {
        uint16_t ch = g_filter_u16_pstr[1u + i];
        if (ch < 0x80u) {
            *o++ = (char)ch;
        } else {
            if (ch >= 0x800u) {
                *o++ = (char)(0xe0u | (ch >> 12));
                *o++ = (char)(0x80u | ((ch >> 6) & 0x3fu));
            } else {
                *o++ = (char)(0xc0u | (ch >> 6));
            }
            *o++ = (char)(0x80u | (ch & 0x3fu));
        }
    }
    *o = '\0';
}

static uint8_t *get_popup_mv_cv(void *mmv, uint8_t **out_cv) {
    *out_cv = (uint8_t *)0;
    uint8_t *mv = is_sdram_ptr(mmv) ? (uint8_t *)STOCK_MMV_FIND_VIEW(mmv, (int16_t)POPUP_MENU_VIEW_ID) : (uint8_t *)0;
    if (!is_sdram_ptr(mv))
        return (uint8_t *)0;
    uint8_t *sv = *(uint8_t **)(mv + 0x10u);
    uint8_t *cv = is_sdram_ptr(sv) ? *(uint8_t **)(sv + 0x10u) : (uint8_t *)0;
    if (is_sdram_ptr(cv)) *out_cv = cv;
    return mv;
}

/* Wrapper for MenuScreen::Show (vtable +0xf0): promote *(mmv+0x24) 0x5f77 -> 0x5f73 + focus. */
static int hook_popup_show(uint8_t *ctrl, int arg) {
    browse_incident(7u,(uint32_t)ctrl,arg,g_track_filter!=g_popup_saved_filter,0u);
    if (g_track_filter != g_popup_saved_filter) {
        g_track_filter = g_popup_saved_filter;
        g_popup_origin.pending=g_popup_origin.valid;
        g_browse_title[0] = '\0';
        restore_db_cur_if_saved();
        clear_db_browse_caches();
    }
    int r = ((int (*)(uint8_t *, int))STOCK_MENU_SHOW)(ctrl, arg);
    void *mmv = STOCK_GET_MMV();
    uint8_t *cv = (uint8_t *)0;
    uint8_t *mv = get_popup_mv_cv(mmv, &cv);
    if (mv) {
        if (*(void **)((uint8_t *)mmv + 0x24u) == (void *)mv && cv)
            *(void **)((uint8_t *)mmv + 0x24u) = (void *)cv;
        (*(void (***)(void *, void *))mmv)[MMV_VT_SET_FOCUS](mmv, (void *)mv);
    }
    browse_incident(8u,(uint32_t)ctrl,arg,r,0u);
    return r;
}

static void open_popup_menu(uint8_t *tr) {
    SELECT_RECORD(28u,tr,0u,0u,is_sdram_ptr(tr)?1u:0u);
    if (!is_sdram_ptr(tr))
        return;
    browse_origin_capture(STOCK_GET_MMV());
    free_saved_db_snapshot();
    g_popup_tr = tr;
    g_popup_liked = (*(const int8_t *)(tr + 0x7au) == 100) ? 1u : 0u;
    g_popup_saved_filter = g_track_filter;
    if (select_hold_is_current()) g_hold_sel_consumed = 1u;
    {
        const uint32_t *src = (const uint32_t *)STOCK_MENU_SCR_VT;
        for (uint32_t i = 0u; i < 72u; i++)
            g_popup_vtable[i] = src[i];
        g_popup_vtable[0x30u / 4u] = STOCK_MENU_ON_EVENT;
        g_popup_vtable[0xf0u / 4u] = (uint32_t)hook_popup_show;
        g_popup_vtable[0xf4u / 4u] = STOCK_MENU_HIDE;
    }

    void *mmv = STOCK_GET_MMV();
    uint8_t *cv_pre = (uint8_t *)0;
    uint8_t *mv_pre = get_popup_mv_cv(mmv, &cv_pre);
    if (mv_pre) {
        STOCK_MENU_SET_VIS(STR_LIKE_ID, POPUP_MENU_VIEW_ID, 1u - g_popup_liked);
        STOCK_MENU_SET_VIS(STR_UNLIKE_ID, POPUP_MENU_VIEW_ID, g_popup_liked);
        void *cur = *(void **)((uint8_t *)mmv + 0x24u);
        if (cur == (void *)mv_pre || (cv_pre && cur == (void *)cv_pre)) {
            void *alt = STOCK_MMV_FIND_VIEW(mmv, (int16_t)NP_CONTAINER_VID);
            if (is_sdram_ptr(alt))
                *(void **)((uint8_t *)mmv + 0x24u) = alt;
        }
    }
    uint8_t *ctrl = (uint8_t *)STOCK_PIXO_NEW(0x84u);
    void *app_mgr = STOCK_GET_APP_MGR();
    if (is_sdram_ptr(ctrl) && is_sdram_ptr(app_mgr)) {
        STOCK_MENU_SCR_CTOR(ctrl);
        *(uint32_t *)(ctrl + 0x00u) = (uint32_t)g_popup_vtable;
        *(uint16_t *)(ctrl + 0x78u) = (uint16_t)STR_POPUP_TITLE_ID;
        *(uint16_t *)(ctrl + 0x7cu) = (uint16_t)POPUP_MENU_VIEW_ID;
        STOCK_PUSH_SCREEN(app_mgr, ctrl);
        SELECT_RECORD(28u,tr,ctrl,app_mgr,2u);
        uint8_t *mv = get_popup_mv_cv(mmv, &cv_pre);
        if (mv)
            (*(void (***)(void *, int, int))mv)[MV_VT_SELECT_ROW](mv, 0, 1);
    } else { SELECT_RECORD(28u,tr,ctrl,app_mgr,3u); }
}

#ifdef PATCH_ALBUMS_CACHE
static uint32_t SNAPPY_INIT_ZERO g_alb_liked_gen;
static uint32_t SNAPPY_INIT_ZERO g_alb_db_load_gen;
static uint32_t SNAPPY_INIT_ZERO g_alb_prefs_gen;
static uint8_t SNAPPY_INIT_ZERO g_alb_stamp_valid;
static struct {
    uint32_t db_ptr;
    uint32_t pl_ptr;
    uint32_t tdat_ptr;
    uint32_t db_load_gen;
    uint32_t liked_gen;
    uint32_t prefs_gen;
    uint32_t prefs_sig;
    uint32_t c60_ptr;
} g_alb_stamp;
#endif

static void toggle_track_rating(uint8_t *tr) {
    if (!is_sdram_ptr(tr))
        return;
#ifdef PATCH_ALBUMS_CACHE
    g_alb_liked_gen++;
    g_alb_stamp_valid = 0u;
#endif
    int cur = *(const int8_t *)(tr + 0x7au);
    int next = (cur == 100) ? 0 : 100;
    *(int8_t *)(tr + 0x7au) = (int8_t)next;
    void *owner = *(void **)(tr + 0x00u);
    if (is_sdram_ptr(owner)) {
        STOCK_DB_MARK_DIRTY(owner, 1);
        uint32_t arg[2] = { 0u, 2u };
        STOCK_DB_NOTIFY((uint8_t *)owner + 0x48u, 0x6d747269u /* 'mtri' */, tr, arg, 0);
    }
    uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (is_sdram_ptr(np) && *(uint8_t **)(np + 0x2cu) == tr) {
        *(volatile uint8_t *)(np + 0x518u) = 1u;
/* The NP dirty notification above owns the repaint. Popup dismissal
         * can make NP visible before its canvas replaces the popup. */
    }
}

static void open_popup_for_db_row(uint8_t *db, int item_idx) {
    if (!is_sdram_ptr(db) || item_idx < 0)
        return;
    uint32_t count = *(uint32_t *)(db + 0xc90u);
    uint8_t **entries = *(uint8_t ***)(db + 0xc88u);
    if (!count || !is_sdram_ptr(entries)) {
        count = *(uint32_t *)(db + 0xc5cu);
        entries = *(uint8_t ***)(db + 0xc58u);
    }
    if ((uint32_t)item_idx < count && is_sdram_ptr(entries))
        open_popup_menu(STOCK_GET_TRACK_REC(entries[item_idx]));
    SELECT_RECORD(29u,db,item_idx,count,entries);
}

/* Hook @ 0x104f30, the only caller of stock DuplicateTrackRec (0xb6770), used
 * when a queued entry's playlist seems to belong to another library. If the
 * track already lives in the destination library, stock would append a second
 * copy of it: Play Counts then gets one row more than iTunesDB has tracks, and
 * the next boot rejects the whole file, dropping unsynced Likes and plays. */
void *hook_queue_track(void *tr, void *lib) {
    if (is_sdram_ptr(tr) && *(void **)tr == lib) {
        SELECT_RECORD(30u,tr,lib,*(uint32_t *)((uint8_t *)lib+0x1cu),0x515545u);
        return tr;
    }
    return ((void *(*)(void *, void *))0x000b6770u)(tr, lib);
}

/* Patched into UI-thread 'kP&H' dispatch table @ 0x2a9bc8 (replaces 0x0013d4f8).
 * Handles 500 ms Hold-Select on Music > Songs / Liked (NavScreen 0x66dbf0, cmd 0x4252),
 * replacing stock On-The-Go hold; delegates all other 'kP&H' events to stock 0x13d4f8.
 */
int hook_kph_ui_handler(void *raw_ev) {
    if (ui_is_up() && get_setting_vis(SETTING_HOLD_SELECT) &&
        ((*(const uint32_t *)((const uint8_t *)raw_ev + 20u) >> 16) & 0xffu) == (uint32_t)KEY_SELECT) {
        void *nav = STOCK_GET_NAV();
        uint8_t *top = is_sdram_ptr(nav) ? *(uint8_t **)((uint8_t *)nav + 0x04u) : (uint8_t *)0;
        SELECT_RECORD(31u,top,is_sdram_ptr(top)?*(uint32_t *)top:0u,
                      is_sdram_ptr(top)?*(uint32_t *)(top+0x24u):0u,5u);
#ifdef SELECT_HOLD_DIAGNOSTIC
        uint8_t *observed_db=get_np_db();
        SELECT_RECORD(31u,observed_db,observed_db?*(uint32_t *)(observed_db+0xc34u):0u,
                      observed_db?*(uint32_t *)(observed_db+0xc90u):0u,6u);
#endif
        uint32_t cmd=is_sdram_ptr(top)?*(const uint32_t *)(top+0x24u):0u;
        if (is_sdram_ptr(top) && *(const uint32_t *)top == NAV_SCREEN_VT &&
            (cmd==NAV_CMD_SONGS || cmd==0x4112u)) {
            void *mmv = STOCK_GET_MMV();
            uint8_t *db = get_np_db();
            uint32_t sort=db?*(const uint32_t *)(db+0xc34u):0u;
            if (is_sdram_ptr(mmv) && db &&
                (sort==4u || (cmd==0x4112u && (sort==3u || sort==1u || sort==5u)))) {
                /* 0x4112 is every filtered Songs list. Its DB sort is 3
                 * (disc/track), 1 (artist route), 5 (playlist) or 4; row < current
                 * view count is enforced below. */
                int row = (*(int (***)(void *))mmv)[MMV_VT_GET_SEL_ROW](mmv);
                open_popup_for_db_row(db, row);
                return 1;
            }
        }
    }
    return STOCK_KPH_HANDLER(raw_ev);
}

/* Patched into SongListView vtable +0x124 (0x00671544, replaces 0x001f17d8) */
int hook_songlist_hold_select(uint8_t *view, int item_idx) {
    if (!ui_is_up())
        return ((int (*)(uint8_t *, int))0x001f17d8u)(view, item_idx);
    if (is_sdram_ptr(view) && item_idx >= 0 &&
        get_setting_vis(SETTING_HOLD_SELECT)) {
        uint8_t *model = *(uint8_t **)(view + 0x84u);
        uint8_t *db = is_sdram_ptr(model) ? *(uint8_t **)model : (uint8_t *)0;
        SELECT_RECORD(30u,view,model,db,item_idx);
        open_popup_for_db_row(is_sdram_ptr(db) ? db : get_np_db(), item_idx);
    }
    return 1;
}

/* Patched into AlbumListView (+0x124 @ 0x671ce4) and SearchResultsView (+0x124 @ 0x670d68) */
int hook_nop_hold_select(uint8_t *view, int item_idx) {
    (void)view; (void)item_idx;
    if (ui_is_up())
        g_hold_sel_consumed = 1u;
    return 1;
}

/* Patched into NowPlaying vtable slot +0x30 (0x00670f84, replaces 0x001eeb54) */
#ifdef TRANSITION_TRACE
int hook_transition_np_key(uint8_t *np,uint32_t *key) {
    if (!ui_is_up()) return ((int (*)(uint8_t *,uint32_t *))0x001eccdcu)(np,key);
    g_stall_command=key?key[1]:0u;
    TRANSITION(18u,np,key?key[1]:0u,is_view_visible(g_np_view_63c4),np[0x434u]);
    int rc=((int (*)(uint8_t *,uint32_t *))0x001eccdcu)(np,key);
    stall_incident(0u,2u,(uint32_t)np,rc);
    TRANSITION(19u,np,rc,is_view_visible(g_np_view_63c4),np[0x434u]);
    return rc;
}
#endif

int hook_nowplaying_event(uint8_t *np, void *event) {
    if (!ui_is_up())
        return STOCK_NP_HANDLE_EV(np, event);
#ifdef TRANSITION_TRACE
    ui_callback_enter(1u,(uint32_t)np,(uint32_t)event);
#endif
#ifdef PATCH_LIVE_FB
    if (g_test_seek_pending) {
        uint32_t ms = g_test_seek_ms;
        g_test_seek_pending = 0u;
#ifdef PATCH_CROSSFADE
        g_np_time.track = 0u;
#endif
        void *player = *(void **)(np + 0x1cu);
        if (is_sdram_ptr(player)) {
            ((void (*)(void *, uint32_t))0x000b3030u)(player, ms);
        }
    }
#endif
    if (g_np_popup_pending) {
        g_np_popup_pending = 0u;
        if (is_nowplaying_visible(np)) {
            SELECT_RECORD(31u,np,g_ui_snapshot_mmv,g_np_view_5fce,2u);
            uint8_t *tr = *(uint8_t **)(np + 0x2cu);
            open_popup_menu(tr);
        } else { SELECT_RECORD(31u,np,g_ui_snapshot_mmv,g_np_view_5fce,3u); }
    }
    TRANSITION(16u,np,event?((uint32_t *)event)[1]:0u,
        (np_body_ownership(np) << 1) | is_view_visible(g_np_view_63c4),
        event?((uint32_t *)event)[2]:0u);
#ifdef TRANSITION_TRACE
    ui_callback_stage(1u,2u);
#endif
    int result=STOCK_NP_HANDLE_EV(np,event);
    TRANSITION(17u,np,result,
        (np_body_ownership(np) << 1) | is_view_visible(g_np_view_63c4),
        event?((uint32_t *)event)[1]:0u);
#ifdef TRANSITION_TRACE
    ui_callback_stage(1u,3u);
    ui_snapshot_publish();
    ui_callback_return(1u);
#endif
    return result;
}

#endif /* PATCH_HOLDSELECT */

#ifdef PATCH_NOWPLAYING_STAR

/* Patched into LCD_BlitRect callback pointer @ 0x0017ef8c (replaces 0x0017ef98) */
#ifdef PATCH_FAST_SCROLL
static void dscroll_on_lcd_blit(const int32_t *rect);
#endif

/* Root push paints Main inside InitApps, before stock publishes ready=500.
 * Let that dispatch finish, retaining the previous LCD image. Only inspect
 * stock-owned objects here; no patch BSS or early feature initialization. */
static int stock_main_waiting_for_ui(void) {
    if (*(const volatile uint32_t *)STOCK_UI_READY_500_ADDR != 0u ||
        *(const volatile uint8_t *)STOCK_LCD_READY_STATE_ADDR != 4u)
        return 0;
    void *mmv = STOCK_GET_MMV();
    if (!is_sdram_ptr(mmv))
        return 0;
    uint8_t *main = STOCK_MMV_FIND_VIEW(mmv, (int16_t)MENU_ID_MAIN);
    return is_sdram_ptr(main) && *(const uint32_t *)main == STOCK_MENULIST_VT &&
        is_view_visible(main);
}

void hook_lcd_blit(void *a, int32_t *rect, int c) {
#if defined(PATCH_BOOT_GUARD) || defined(PATCH_CROSSFADE)
    if (!ui_is_up() && c == 0 &&
        *(const volatile uint32_t *)STOCK_UI_READY_500_ADDR == FAILSAFE_UI_READY_WORD) {
        /* ready=500 is published after InitApps/root push returns. Commit
         * through the unchanged safety checks before flushing that Main. */
        ui_try_latch_post_dispatch();
#ifdef PATCH_CROSSFADE
        if (ui_is_up()) {
            if (g_boot_latch.xfade_init_state == FAILSAFE_XFADE_INIT_UNTRIED)
                xfade_try_init_post_dispatch();
            if (xfade_bss_ready()) {
                (void)xfade_resolve_pdata_thread();
                xfade_refresh_cpu_state();
            }
        }
#endif
    }
#endif
    if (!ui_is_up()) {
        if (c == 0 && stock_main_waiting_for_ui())
            return;
        STOCK_LCD_BLIT(a, rect, c);
#if defined(PATCH_BOOT_GUARD) || defined(PATCH_CROSSFADE)
        if (c == 0) {
            ui_try_latch_post_dispatch();
            if (ui_is_up()) {
#ifdef PATCH_CROSSFADE
                if (g_boot_latch.xfade_init_state == FAILSAFE_XFADE_INIT_UNTRIED)
                    xfade_try_init_post_dispatch();
                if (xfade_bss_ready()) {
                    (void)xfade_resolve_pdata_thread();
                    xfade_refresh_cpu_state();
                }
#endif
                maybe_reload_main_menu_ui_thread();
            }
        }
#endif
        return;
    }
#ifdef TRANSITION_TRACE
    ui_callback_enter(0u,(uint32_t)a,(uint32_t)rect);
#endif
    /* Apply retained menu preferences before the first committed UI blit. */
    maybe_reload_main_menu_ui_thread();
#ifdef PATCH_MAIN_PLAYLISTS
    mpl_main_menu_focus_hook();
#endif
    if (rect != (int32_t *)0 && c == 0 && np_overlay_enabled()) {
        uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
        np_canvas_observe_focus();
        if (g.np_canvas_ready == 255u && np_canvas_committed(np)) {
            /* 2. Shuffle & Repeat icons in the title bar next to battery (live unwrapped DB state) */
            uint8_t *db = get_np_db();
            uint8_t *sdb = is_sdram_ptr(db) ? STOCK_DB_UNWRAP(db) : (uint8_t *)0;
            uint8_t *pdata = is_sdram_ptr(sdb) ? *(uint8_t **)(sdb + 0xca0u) : (uint8_t *)0;
            uint32_t shuf = is_sdram_ptr(pdata) ? STOCK_GET_SHUFFLE(sdb) : 0u;
            uint32_t rep  = is_sdram_ptr(pdata) ? STOCK_GET_REPEAT(sdb)  : 0u;
            if (rect[0] < (int32_t)(TB_ICON_Y0 + TB_ICON_H) && rect[2] > (int32_t)TB_ICON_Y0 &&
                rect[1] < (int32_t)(TB_ICON_X0 + TB_ICON_W) && rect[3] > (int32_t)TB_ICON_X0) {
                blit_titlebar_icons(a, shuf, rep, rect);
            }
        } else {
            g_star_drawn = 0u;
            if (g_tb_icon_state != 0u) {
                /* The destination paint owns these pixels during a slide. */
                g_tb_icon_state = 0u;
            }
        }
    }
#ifdef PATCH_FAST_SCROLL
    if (rect != (int32_t *)0 && c == 0)
        dscroll_on_lcd_blit(rect);
#endif
#ifdef STAR_TIMING_DIAGNOSTIC
    /* Stock 17ef98 returns without submitting for c!=0 or empty damage. */
    if(c==0 && is_sdram_span(rect,16u) && rect[0]<rect[2] && rect[1]<rect[3])
        st_submit(rect,c);
#endif
#ifdef PATCH_VREC
    uint32_t vrec_bt0 = USEC_TIMER;
    STOCK_LCD_BLIT(a, rect, c);
    uint32_t vrec_bdt = USEC_TIMER - vrec_bt0;
    if (c == 0 && g_vrec.active)
        vrec_capture_post_blit(rect, vrec_bdt);
#else
#ifdef TRANSITION_TRACE
    ui_callback_stage(0u,2u);
#endif
    STOCK_LCD_BLIT(a, rect, c);
#endif
#ifdef TRANSITION_TRACE
    ui_callback_stage(0u,3u);
#endif
    maybe_reload_main_menu_ui_thread();
#ifdef TRANSITION_TRACE
    ui_callback_stage(0u,4u);
    if (rect != (int32_t *)0 && c == 0) ui_snapshot_publish();
    ui_callback_return(0u);
#endif
}

#endif /* PATCH_NOWPLAYING_STAR */

#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_HIDE_NONMUSIC)

static void clear_db_browse_caches(void) {
#ifdef PATCH_ALBUMS_CACHE
    g_alb_stamp_valid = 0u;
#endif
    uint8_t *db = get_np_db();
    if (!db)
        return;
    static const fn_db_void_t k_clr[5] = {
        STOCK_DB_CLR_ARTIST, STOCK_DB_CLR_ALBUM, STOCK_DB_CLR_SONG,
        STOCK_DB_CLR_TRACK, STOCK_DB_INVAL_FLT
    };
    for (uint32_t i = 0u; i < 5u; i++)
        k_clr[i](db);
}

static int __attribute__((naked)) call_stock_get_main_menu_vis(uint8_t *mgr, uint32_t item_id) {
    __asm__ volatile(
        "push {r4, r5, r6, lr}\n\t"
        "ldr ip, [pc, #0]\n\t"
        "bx ip\n\t"
        ".word 0x00193474\n\t"
    );
    (void)mgr; (void)item_id;
}

static void __attribute__((naked)) call_stock_set_main_menu_vis(uint8_t *mgr, uint32_t item_id, int on) {
    __asm__ volatile(
        "push {r4, r5, r6, r7, r8, lr}\n\t"
        "ldr ip, [pc, #0]\n\t"
        "bx ip\n\t"
        ".word 0x00193520\n\t"
    );
    (void)mgr; (void)item_id; (void)on;
}

static uint32_t __attribute__((noinline)) setting_id_to_mask(uint32_t item_id) {
    if (item_id == SETTING_SHUFFLE_LIKED) return MASK_SHUFFLE_LIKED;
    if (item_id == SETTING_LIKED) return MASK_LIKED;
    if (item_id == SETTING_HOLD_SELECT) return MASK_HOLD_SELECT;
    return 0u;
}

static uint8_t __attribute__((noinline)) setting_id_to_extra_bit(uint32_t item_id) {
#ifdef PATCH_MENU_CLEANUP
    if (item_id == SETTING_PODCASTS) return EXTRA_BIT_PODCASTS;
    if (item_id == SETTING_COMPOSERS) return EXTRA_BIT_COMPOSERS;
#endif
#ifdef PATCH_RADIO
    if (item_id == SETTING_RADIO) return EXTRA_BIT_RADIO_OFF;
#endif
    (void)item_id;
    return 0u;
}

#ifdef PATCH_HIDE_NONMUSIC
static void __attribute__((noinline)) ensure_nonmusic_migrated(uint8_t *mgr) {
    uint8_t *prefs = is_sdram_ptr(mgr) ? *(uint8_t **)(mgr + 0x98u) : (uint8_t *)0;
    uint8_t *pdata = is_sdram_ptr(prefs) ? *(uint8_t **)(prefs + 0xca0u) : (uint8_t *)0;
    if (!is_sdram_ptr(pdata) || (pdata[0xb57u] & EXTRA_BIT_NONMUSIC_MIG) != 0u)
        return;
    uint32_t cur = STOCK_GET_MAIN_MASK(prefs);
    pdata[0xb57u] |= EXTRA_BIT_NONMUSIC_MIG;
    STOCK_SET_MAIN_MASK(prefs, cur & ~NONMUSIC_MAIN_MASK);
    ((void (*)(void *))0x000a983cu)(pdata); /* PrefsData::MarkDirty (even if mask unchanged) */
}
#endif

/* Hook @ 0x193470 (b hook_get_main_menu_vis):
 *   bits 29/30/31 in prefs+0xb34 are inverted (0=On default: Shuffle Liked, Liked, Hold Select)
 *   bits 0..1 in unused persisted byte prefs+0xb57 are non-inverted (0=Off default: Podcasts, Composers)
 */
int hook_get_main_menu_vis(uint8_t *mgr, uint32_t item_id) {
#ifdef PATCH_MAIN_PLAYLISTS
    if (item_id >= MPL_STR_FIRST && item_id < MPL_STR_FIRST + MPL_SLOT_COUNT)
        return 1; /* Only bound rows are emitted. No Preferences bit. */
#endif
#line 3503
    if (!ui_is_up())
        return call_stock_get_main_menu_vis(mgr, item_id);
    {
#ifdef PATCH_HIDE_NONMUSIC
        ensure_nonmusic_migrated(mgr);
#endif
#ifdef PATCH_CROSSFADE
        if (xfade_bss_ready()) {
            uint8_t *prefs = *(uint8_t **)(mgr + 0x98u);
            uint8_t *pdata = is_sdram_ptr(prefs) ? *(uint8_t **)(prefs + 0xca0u) : (uint8_t *)0;
            if (is_sdram_ptr(pdata)) {
                extern uint8_t *volatile g_xfade_pdata;
                g_xfade_pdata = pdata;
            }
        }
        if (item_id == SETTING_CROSSFADE) {
            if (!xfade_boot_enabled()) {
                g_xfade_val_override = 0u;
                return 0;
            }
            uint8_t *prefs = *(uint8_t **)(mgr + 0x98u);
            uint8_t *pdata = is_sdram_ptr(prefs) ? *(uint8_t **)(prefs + 0xca0u) : (uint8_t *)0;
            uint8_t mode = (uint8_t)xfade_guard_mode_from_pdata((uint32_t)pdata);
            g_xfade_val_override = mode;
            return (mode != 0u) ? 1 : 0;
        }
        /* Clear any unconsumed Crossfade value override before another setting is queried */
        g_xfade_val_override = 0u;
#endif
        uint8_t ebit = setting_id_to_extra_bit(item_id);
        if (ebit != 0u) {
            uint8_t *prefs = *(uint8_t **)(mgr + 0x98u);
            uint8_t *pdata = is_sdram_ptr(prefs) ? *(uint8_t **)(prefs + 0xca0u) : (uint8_t *)0;
            int set = (is_sdram_ptr(pdata) && ((pdata[0xb57u] & ebit) != 0u)) ? 1 : 0;
#ifdef PATCH_RADIO
            if (item_id == SETTING_RADIO) return set ? 0 : 1; /* inverted: 0=On default */
#endif
            return set;
        }
        uint32_t bit = setting_id_to_mask(item_id);
        if (bit != 0u) {
            void *prefs = *(void **)(mgr + 0x98u);
            return ((STOCK_GET_MAIN_MASK(prefs) & bit) == 0u) ? 1 : 0;
        }
    }
    return call_stock_get_main_menu_vis(mgr, item_id);
}

static int __attribute__((noinline)) get_setting_vis(uint32_t sid) {
    uint8_t *smgr = (uint8_t *)STOCK_GET_SETTINGS();
    if (is_sdram_ptr(smgr))
        return hook_get_main_menu_vis(smgr, sid);
#ifdef PATCH_RADIO
    if (sid == SETTING_RADIO) return 1;
#endif
    return setting_id_to_extra_bit(sid) ? 0 : 1;
}

/* Hook @ 0x19351c (b hook_set_main_menu_vis): persist Snappy settings in Preferences + live update */
void hook_set_main_menu_vis(uint8_t *mgr, uint32_t item_id, int on) {
    if (!ui_is_up()) {
        call_stock_set_main_menu_vis(mgr, item_id, on);
        return;
    }
    {
#ifdef PATCH_HIDE_NONMUSIC
        ensure_nonmusic_migrated(mgr);
#endif
#ifdef PATCH_CROSSFADE
        if (item_id == SETTING_CROSSFADE) {
            if (!xfade_boot_enabled())
                return;
            uint8_t *prefs = *(uint8_t **)(mgr + 0x98u);
            uint8_t *pdata = is_sdram_ptr(prefs) ? *(uint8_t **)(prefs + 0xca0u) : (uint8_t *)0;
            if (xfade_guard_sdram_span_ok((uint32_t)pdata, XFADE_PDATA_MIN_EXTENT, 3u)) {
                extern uint8_t *volatile g_xfade_pdata;
                g_xfade_pdata = pdata;
                uint8_t cur_byte = pdata[0xb57u];
                uint8_t mode = (uint8_t)(((cur_byte >> EXTRA_SHIFT_XFADE) + 1u) & 3u);
                pdata[0xb57u] = (uint8_t)((cur_byte & ~EXTRA_MASK_XFADE) | (mode << EXTRA_SHIFT_XFADE));
                ((void (*)(void *))0x000a983cu)(pdata); /* PrefsData::MarkDirty */
            }
            return;
        }
#endif
        uint8_t ebit = setting_id_to_extra_bit(item_id);
        if (ebit != 0u) {
            uint8_t *prefs = *(uint8_t **)(mgr + 0x98u);
            uint8_t *pdata = is_sdram_ptr(prefs) ? *(uint8_t **)(prefs + 0xca0u) : (uint8_t *)0;
            int bit_val = on ? 1 : 0;
#ifdef PATCH_RADIO
            if (item_id == SETTING_RADIO) bit_val = on ? 0 : 1; /* inverted: 0=On */
#endif
            if (is_sdram_ptr(pdata)) {
                uint8_t cur = pdata[0xb57u];
                uint8_t nxt = bit_val ? (uint8_t)(cur | ebit) : (uint8_t)(cur & ~ebit);
                if (nxt != cur) {
                    pdata[0xb57u] = nxt;
                    ((void (*)(void *))0x000a983cu)(pdata); /* PrefsData::MarkDirty */
                }
            }
#ifdef PATCH_MENU_CLEANUP
            if (item_id == SETTING_PODCASTS || item_id == SETTING_COMPOSERS) {
                uint32_t sid = (item_id == SETTING_PODCASTS) ? ITEM_PODCASTS_ID : ITEM_COMPOSERS_ID;
                STOCK_MENU_SET_VIS(sid, MENU_ID_MUSIC, on ? 1u : 0u);
            }
#endif
            return;
        }
        uint32_t bit = setting_id_to_mask(item_id);
        if (bit != 0u) {
            void *prefs = *(void **)(mgr + 0x98u);
            uint32_t mask = STOCK_GET_MAIN_MASK(prefs);
            STOCK_SET_MAIN_MASK(prefs, on ? (mask & ~bit) : (mask | bit));
            uint32_t sid = 0u, mid = 0u;
#ifdef PATCH_LIKED
            if (item_id == SETTING_LIKED) { sid = STR_LIKED_ID; mid = MENU_ID_MUSIC; }
#endif
#ifdef PATCH_SHUFFLELIKED
            if (item_id == SETTING_SHUFFLE_LIKED) { sid = STR_SHUFFLE_LIKED_ID; mid = MENU_ID_MAIN; }
#endif
            if (sid) STOCK_MENU_SET_VIS(sid, mid, on ? 1u : 0u);
            return;
        }
    }
    call_stock_set_main_menu_vis(mgr, item_id, on);
#ifdef PATCH_HIDE_NONMUSIC
    if (item_id == SETTING_AUDIOBOOKS)
        STOCK_MENU_SET_VIS(ITEM_AUDIOBOOKS_ID, MENU_ID_MUSIC, on ? 1u : 0u);
#endif
}

static void *__attribute__((naked)) call_stock_get_resource(void *mgr, uint32_t tag, uint32_t id) {
    __asm__ volatile(
        "push {r3, r4, r5, r6, r7, lr}\n\t"
        "ldr ip, [pc, #0]\n\t"
        "bx ip\n\t"
        ".word 0x0021f258\n\t"
    );
    (void)mgr; (void)tag; (void)id;
}

static void __attribute__((noinline)) fill_menu_entry(
    uint32_t *e, uint32_t flags, uint32_t w2, uint32_t cmd, uint32_t w5, uint32_t str_id, uint32_t w7) {
    e[0] = 0x24u; e[1] = flags; e[2] = w2; e[3] = cmd; e[4] = 0u;
    e[5] = w5; e[6] = str_id; e[7] = w7; e[8] = str_id; e[9] = 0u;
}

struct menu_ins_desc {
    uint8_t max_cnt, match_idx, w5, pad;
    uint16_t w2, cmd;
    uint16_t str[6], w7[6];
    uint32_t match_val, skip_val;
};

static void *__attribute__((noinline)) clone_menu_insert(
    const void *res, uint32_t *dst, const struct menu_ins_desc *d, uint32_t flags) {
    const uint32_t *src = (const uint32_t *)res;
    uint32_t cnt = src[0];
    if (cnt == 0u || cnt > d->max_cnt)
        return (void *)res;
    uint32_t out_i = 0u, inserted = 0u;
    for (uint32_t i = 0u; i < cnt; i++) {
        const uint32_t *se = src + 1u + i * 10u;
        if (d->skip_val != 0u && se[d->match_idx] == d->skip_val)
            continue;
        uint32_t *de = dst + 1u + out_i * 10u;
        for (uint32_t k = 0u; k < 10u; k++) de[k] = se[k];
        out_i++;
        if (!inserted && se[d->match_idx] == d->match_val) {
            for (uint32_t j = 0u; j < 6u; j++) {
                if (d->str[j])
                    fill_menu_entry(dst + 1u + out_i++ * 10u, flags, d->w2, d->cmd, d->w5, d->str[j],
                                    d->w7[j] ? (0x60000000u | d->w7[j]) : 0x7a010000u);
            }
            inserted = 1u;
        }
    }
    dst[0] = out_i;
    return (void *)dst;
}

static int __attribute__((noinline)) streq_c(const char *a, const char *b) {
    while (*a == *b) {
        if (*a++ == '\0') return 1;
        b++;
    }
    return 0;
}

#ifdef PATCH_GROUP_MENUS
/* Reuse Settings > Main Menu's stock screen/controller and all original
 * property IDs/commands. Only resources move; no setting writer changes. */
static int menus_music_switch(uint32_t property) {
    uint32_t sid = property & 0xffffu;
    return (property >> 16) == 0x6000u &&
        (sid == SETTING_LIKED || sid == SETTING_HOLD_SELECT ||
         sid == SETTING_RADIO || sid == SETTING_PODCASTS || sid == SETTING_COMPOSERS);
}

static void consolidate_menus_resource(void *mgr, uint32_t id, uint32_t *menu) {
    (void)mgr; /* No reset handler moves: stock Main and global resets differ. */
    if (id == MENU_ID_SETTINGS) {
        uint32_t n = 0u;
        for (uint32_t i = 0u; i < menu[0]; i++) {
            uint32_t *entry = menu + 1u + i * 10u;
            if (menus_music_switch(entry[7])) continue;
            for (uint32_t k = 0u; k < 10u; k++) menu[1u + n * 10u + k] = entry[k];
            n++;
        }
        menu[0] = n;
    } else if (id == MENU_ID_SETTINGS_MAIN) {
        static const uint16_t hidden[] = {
            0x5f99u, /* Videos */ 0x5f87u, /* Photos */ 0x5f88u, /* Photo Import */
            0x5f95u, /* Extras */ 0x5f84u, /* Clock */ 0x5f85u, /* Stopwatch */
            0x5f86u, /* Screen Lock */ 0x5f8du, /* Contacts */ 0x5f8eu, /* Calendar */
            0x5f91u, /* Notes */ 0x5f89u, /* Voice Memos */ 0x5f8au /* Games */
        };
        for (uint32_t i = 0u; i < menu[0]; i++) {
            uint32_t *entry = menu + 1u + i * 10u;
            for (uint32_t j = 0u; j < sizeof(hidden) / sizeof(hidden[0]); j++)
                if (entry[7] == (0x60000000u | hidden[j])) entry[1] |= 1u;
        }
        /* Keep descriptor IDs intact: stock signed FindItem and setting
         * providers depend on them. Move only the final reset descriptor. */
        uint32_t reset[10];
        uint32_t n = menu[0];
        for (uint32_t k = 0u; k < 10u; k++) reset[k] = menu[1u+(n-1u)*10u+k];
        n--;
        static const uint16_t music[][2] = {
            { STR_LIKED_ID, SETTING_LIKED },
            { STR_PODCASTS_ID, SETTING_PODCASTS },
            { STR_COMPOSERS_ID, SETTING_COMPOSERS },
            { STR_HOLD_SELECT_ID, SETTING_HOLD_SELECT },
            { STR_START_RADIO_ID, SETTING_RADIO }
        };
        for (uint32_t i = 0u; i < sizeof(music) / sizeof(music[0]); i++) {
            fill_menu_entry(menu + 1u + n++ * 10u, 0x22u, 0x3eb2u, 0x4382u,
                            0u, music[i][0], 0x60000000u | music[i][1]);
        }
        for (uint32_t k = 0u; k < 10u; k++) menu[1u+n*10u+k] = reset[k];
        menu[0] = n+1u;
    }
}
#endif

#ifdef PATCH_GROUP_SETTINGS
static uint8_t g_settings_session_seen;
#ifdef SETTINGS_TRACE
static uint32_t g_settings_save_state[6];
static uint32_t g_settings_focus_state[3];
#endif

/* Initialize outside the bounded masked clear, after UI commit. */
static void __attribute__((noinline)) group_preferences_init_post_commit(void) {
    if(!ui_is_up()) return;
    g_settings_session_seen=0u;
#ifdef SETTINGS_TRACE
    for(uint32_t k=0u;k<6u;k++) g_settings_save_state[k]=0u;
    for(uint32_t k=0u;k<3u;k++) g_settings_focus_state[k]=0u;
#endif
}

/* Native R is immediate. Commit accepted Settings key actions after stock
 * dispatch, outside IRQ/FIQ masks. Also retry on focused Main; an animated
 * slide need not deliver another event after it changes focus. */
static void __attribute__((noinline)) group_preferences_post_dispatch(uint32_t event_tag) {
    if(!ui_is_up()) return;
    uint32_t cpsr;
    __asm__ volatile("mrs %0, cpsr" : "=r"(cpsr));
#ifdef SETTINGS_TRACE
    g_settings_save_state[0]=cpsr;
#endif
    if(cpsr & 0xc0u) return;
    uint8_t *mmv=STOCK_GET_MMV();
#ifdef TRANSITION_TRACE
    g_ui_snapshot_mmv=(uint32_t)mmv;
#endif
    uint8_t *focus=is_sdram_ptr(mmv) ? *(uint8_t **)(mmv+0x28u) : (void *)0;
#ifdef SETTINGS_TRACE
    if(is_sdram_ptr(focus)) {
        g_settings_focus_state[0]=*(uint32_t *)focus;
        g_settings_focus_state[1]=*(uint16_t *)(focus+0x1cu);
        g_settings_focus_state[2]=*(uint32_t *)(focus+0x20u);
    }
#endif
    uint32_t id=0u;
    for(uint32_t depth=0u;depth<8u && is_sdram_ptr(focus);depth++) {
        id=*(uint16_t *)(focus+0x1cu);
        if(id==MENU_ID_MAIN || id==MENU_ID_SETTINGS || id==MENU_ID_SETTINGS_MAIN ||
           (id>=0x7fd0u && id<=0x7fd2u)) break;
        focus=*(uint8_t **)(focus+0x10u);
    }
    if(id==MENU_ID_SETTINGS || id==MENU_ID_SETTINGS_MAIN ||
       (id>=0x7fd0u && id<=0x7fd2u)) g_settings_session_seen=1u;
#ifdef SETTINGS_TRACE
    g_settings_save_state[1]=id;
    g_settings_save_state[2]=g_settings_session_seen;
#endif
    int main_focused=id==MENU_ID_MAIN && is_sdram_ptr(focus) && is_view_visible(focus);
    if(!g_settings_session_seen || (!main_focused && event_tag!=0x6b557020u)) return;
    uint8_t *smgr=STOCK_GET_SETTINGS();
    uint8_t *prefs=is_sdram_ptr(smgr) ? *(uint8_t **)(smgr+0x98u) : (void *)0;
    uint8_t *pdata=is_sdram_ptr(prefs) ? *(uint8_t **)(prefs+0xca0u) : (void *)0;
    if(!is_sdram_ptr(pdata) || (uint32_t)pdata>0x14000000u-0xb76u) return;
#ifdef SETTINGS_TRACE
    g_settings_save_state[3]=pdata[0xb74u];
#endif
    if(pdata[0xb74u]) {
        ((void (*)(void *))0x000bbf1cu)(pdata);
#ifdef SETTINGS_TRACE
        g_settings_save_state[4]++;
        g_settings_save_state[5]=pdata[0xb74u];
#endif
    }
    if(main_focused && !pdata[0xb74u]) g_settings_session_seen=0u;
}

/* Three independent stock MenuScreen/MenuView instances; descriptors retain
 * their stock commands, property IDs and value resources byte for byte. */
#define GROUP_VIEW_FIRST 0x7fd0u
#define GROUP_TITLE_FIRST 0x7fd3u
#define GROUP_CMD_FIRST 0x7fd6u
static uint32_t g_group_menu[3][1u + 8u * 10u];
/* Settings' complete serialized MenuView: 108-byte header, child count,
 * 4-byte child length and one 96-byte scrollbar child. */
#define GROUP_VIEW_WORDS 53u
/* Explicit MenuController (0x2b00), rather than Music's inherited owner (-1).
 * A newly created standalone view must not inherit the active Nav owner. */
#define GROUP_VIEW_TEMPLATE ((const uint32_t *)0x004ef7bcu)
/* Direct View resources are ListWidget trees (0x1780), distinct from the
 * MenuView (0x1800) entries consumed by the MMV master registry. */
static uint32_t g_group_view[3][25u];
static uint32_t g_group_registry[1u+3u*(1u+GROUP_VIEW_WORDS)+24u];
static uint32_t g_group_vtable[72];
static uint8_t *g_group_live_view[3];
static int group_screen_event(void *raw, void *event) {
    uint8_t *ctrl=raw;
    if(event && ((uint32_t *)event)[1]==7u &&
       ((((uint32_t *)event)[4]>>16)&0xffu)==0x6fu) {
        uint32_t id=*(uint16_t *)(ctrl+0x7cu);
        if(id>=GROUP_VIEW_FIRST && id<GROUP_VIEW_FIRST+3u) {
            uint8_t *view=g_group_live_view[id-GROUP_VIEW_FIRST];
            if(is_sdram_ptr(view)) {
                /* Stock MenuView forwards the selected descriptor command. */
                (*(void (***)(void *,uint32_t))view)[0x194u/4u](view,0x4d6e7543u);
                return 1;
            }
        }
    }
    return ((int (*)(void *,void *))STOCK_MENU_ON_EVENT)(raw,event);
}

#ifdef SETTINGS_TRACE
static uint8_t *trace_group_nodes[4];
static uint32_t trace_group_words[4][18];
static uint8_t *trace_group_mmv;
static uint32_t trace_group_navigation[4];
static uint32_t trace_group_native_screen[12];
/* TEST-only fixed snapshot pages, never an address-based memory reader. */
static uint16_t settings_group_sense(uint32_t page) {
    if(page==184u) return 0x8820u;
    uint32_t value;
    if(page>=186u && page<=191u) {
        value=g_settings_focus_state[(page-186u)/2u];
    } else if(page>=244u && page<=255u) {
        value=g_settings_save_state[(page-244u)/2u];
    } else if(page>=18u && page<32u) {
        value=g_group_menu[0][2u+((page-18u)/2u)*10u];
    } else if(page>=232u && page<244u) {
        uint32_t index=(page-232u)/2u;
        value=index<2u ? g_group_menu[1][2u+index*10u]
            : g_group_menu[2][2u+(index-2u)*10u];
    } else if(page>=208u && page<232u) {
        value=trace_group_native_screen[(page-208u)/2u];
    } else if(page>=192u && page<200u) {
        uint32_t k=(page-192u)/2u;
        static const uint32_t noff[]={0u,0x24u,0x28u,0x108u};
        value=is_sdram_ptr(trace_group_mmv)
            ? (k ? *(uint32_t *)(trace_group_mmv+noff[k]) : (uint32_t)trace_group_mmv) : 0u;
    } else if(page>=200u && page<206u) {
        value=((const volatile uint32_t *)&settings_trace)[(page-200u)/2u];
    } else if(page>=32u && page<176u) {
        uint32_t index=(page-32u)/2u;
        uint32_t node=0u;
        while(index>=18u) { index-=18u; node++; }
        static const uint32_t off[]={0u,0x10u,0x14u,0x20u,0x58u,0x5cu,0x60u,0x64u,0x88u,0x8cu,0x90u,0x94u,0xa4u,0xa8u,0xb4u,0xb8u,0xc8u,0x144u};
        const uint8_t *p=trace_group_nodes[node];
        value=(is_sdram_ptr(p) && (uint32_t)p<=0x13fff000u && (node<2u || index<12u))
            ? *(const uint32_t *)(p+off[index]) : 0u;
    } else if(page>=176u && page<184u) {
        value=(uint32_t)trace_group_nodes[(page-176u)/2u];
    } else return 0xffffu;
    return (uint16_t)(value >> ((page&1u)*16u));
}
static void settings_group_snapshot(void) {
    if(!ui_is_up()) return;
    if(is_sdram_ptr(trace_group_mmv)) {
        trace_group_navigation[0]=(uint32_t)trace_group_mmv;
        trace_group_navigation[1]=*(uint32_t *)(trace_group_mmv+0x24u);
        trace_group_navigation[2]=*(uint32_t *)(trace_group_mmv+0x28u);
        trace_group_navigation[3]=*(uint32_t *)(trace_group_mmv+0x108u);
    }
    static const uint32_t offsets[]={0u,0x10u,0x14u,0x20u,0x58u,0x5cu,0x60u,0x64u,0x88u,0x8cu,0x90u,0x94u,0xa4u,0xa8u,0xb4u,0xb8u,0xc8u,0x144u};
    for(uint32_t n=0;n<4u;n++) {
        uint8_t *p=trace_group_nodes[n];
        if(!is_sdram_ptr(p)) continue;
        /* Only MenuViews have the trailing model fields. */
        uint32_t count=n>=2u ? 12u : 18u;
        for(uint32_t k=0;k<count;k++) {
            uint32_t v=*(uint32_t *)(p+offsets[k]);
            if(v!=trace_group_words[n][k]) {
                trace_group_words[n][k]=v;
                SETTINGS_STEP(40u+n,p,offsets[k],v);
            }
        }
    }
}
#endif


/* Settings' stock startup script still addresses moved rows in view 0x6016
 * (notably Volume Limit, 0x6050). Its visibility method assumes the row
 * exists. Carry those decisions into the destination descriptor/view. */
void hook_group_row_visibility(void *mmv, void *parent, uint32_t view_id,
                               uint32_t key, uint32_t selector, uint32_t visible) {
    typedef void (*visibility_fn)(void *,void *,uint32_t,uint32_t,uint32_t,uint32_t);
    if (ui_is_up() && view_id == MENU_ID_SETTINGS && selector == 3u) {
        for (uint32_t group=0u;group<3u;group++) {
            for (uint32_t row=0u;row<g_group_menu[group][0];row++) {
                uint32_t *entry=g_group_menu[group]+1u+row*10u;
                if ((int32_t)(int16_t)entry[6] != (int32_t)key) continue;
                if (visible) entry[1] &= ~1u;
                else entry[1] |= 1u;
                view_id=GROUP_VIEW_FIRST+group;
                uint8_t *tree=*(uint8_t **)((uint8_t *)mmv+0x18u);
                if (!is_sdram_ptr(tree)) return;
                typedef void *(*find_fn)(void *,uint32_t,uint32_t);
                find_fn find=(find_fn)(*(uint32_t **)tree)[0xd4u/4u];
                if (!find(tree,0x2a2a2a2au,view_id)) return;
                ((visibility_fn)0x0019f058u)(mmv,parent,view_id,key,selector,visible);
                return;
            }
        }
    }
    ((visibility_fn)0x0019f058u)(mmv,parent,view_id,key,selector,visible);
}

static void __attribute__((noinline)) copy_group_row(
    uint32_t *dst,const uint32_t *stock,uint32_t row) {
    const uint32_t *src=stock+1u+row*10u;
    for(uint32_t k=0u;k<10u;k++) dst[k]=src[k];
}

static void group_settings_resource(const uint32_t *stock,uint32_t *root) {
    /* Firmware-13.6.3 immutable stock row indices, checked against the full
     * descriptors by the ARM suite. No stored property or handler changes. */
    static const uint8_t rows[3][7] = {
        {2u,3u,0xffu,11u,8u,4u,7u},
        {5u,6u,0xffu,0xffu,0xffu,0xffu,0xffu},
        {13u,15u,12u,16u,0xffu,0xffu,0xffu}
    };
    static const uint8_t counts[3]={7u,2u,4u};
    SETTINGS_STEP(10u,stock,root,stock ? stock[0] : 0u);
    if (!stock || stock[0]!=18u) return;
    for(uint32_t g=0u;g<3u;g++) {
        for(uint32_t i=0u;i<7u;i++) {
            uint32_t *e=g_group_menu[g]+1u+i*10u;
            uint32_t row=rows[g][i];
            if(row==0xffu) {
                if(g==0u && i==2u)
                    fill_menu_entry(e,0x22u,0x3eb2u,0x4382u,0u,
                                    STR_CROSSFADE_ID,0x60000000u|SETTING_CROSSFADE);
            } else copy_group_row(e,stock,row);
        }
        g_group_menu[g][0]=counts[g];
    }
    /* About's bitmap-owner reference (handler 8, bitmap 0x5ecc) uses
     * the native submenu chevron. Zero suppresses the indicator. */
    copy_group_row(root+1u,stock,0u);
    fill_menu_entry(root+11u,0x22u,0x3eb2u,GROUP_CMD_FIRST,0u,GROUP_TITLE_FIRST,stock[8]);
    fill_menu_entry(root+21u,0x22u,0x3eb2u,GROUP_CMD_FIRST+1u,0u,GROUP_TITLE_FIRST+1u,stock[8]);
    copy_group_row(root+31u,stock,1u);
    fill_menu_entry(root+41u,0x22u,0x3eb2u,GROUP_CMD_FIRST+2u,0u,GROUP_TITLE_FIRST+2u,stock[8]);
    copy_group_row(root+51u,stock,17u);
    root[0]=6u;
    SETTINGS_STEP(11u,root,root[0],g_group_menu);
}

/* The property callback at 0x6a0334 is invoked by the stock confirmed
 * Reset Main Menu action. Keep that confirmation and the global reset scope.
 * Only the five Music menu flags join the stock Main Menu reset. */
void hook_reset_menus(uint8_t *mgr) {
    if (!ui_is_up()) {
        ((void (*)(void *))0x00190a4cu)(mgr);
        return;
    }
    void *prefs=*(void **)(mgr+0x98u);
    STOCK_SET_MAIN_MASK(prefs,0x0e180201u & ~NONMUSIC_MAIN_MASK);
    uint8_t *pdata=is_sdram_ptr(prefs)?*(uint8_t **)((uint8_t *)prefs+0xca0u):(void *)0;
    if (is_sdram_ptr(pdata)) {
        pdata[0xb57u] &= (uint8_t)~(EXTRA_BIT_PODCASTS|EXTRA_BIT_COMPOSERS|EXTRA_BIT_RADIO_OFF);
        ((void (*)(void *))0x000a983cu)(pdata);
    }
    g.main_menu_reloaded=0u;
}

static void open_settings_group(uint32_t group) {
    SETTINGS_STEP(20u,group,STOCK_MENU_SCR_VT,0u);
    void *mmv=STOCK_GET_MMV();
    uint8_t *settings=is_sdram_ptr(mmv)
        ? STOCK_MMV_FIND_VIEW(mmv,(int16_t)MENU_ID_SETTINGS) : (void *)0;
    uint8_t *parent=is_sdram_ptr(settings) ? *(uint8_t **)(settings+0x10u) : (void *)0;
    typedef void *(*find_widget_fn)(void *,uint32_t,uint32_t);
    extern void *hook_get_resource(void *,uint32_t,uint32_t);
    /* Slide siblings must share the native SlideView ancestor. A group
     * under Settings' ScrollView is a descendant of the outgoing scene. */
    for(uint32_t depth=0u;depth<32u && is_sdram_ptr(parent);depth++) {
        if(((void *(*)(void *,uint32_t))0x00222dd0u)(parent,0x2f00u)) break;
        parent=*(uint8_t **)(parent+0x10u);
    }
    if (!is_sdram_ptr(parent) ||
        !((void *(*)(void *,uint32_t))0x00222dd0u)(parent,0x2f00u)) return;
    find_widget_fn find=(find_widget_fn)(*(uint32_t **)parent)[0xd4u/4u];
    uint8_t *mv=find(parent,0x2a2a2a2au,GROUP_VIEW_FIRST+group);
    if (!is_sdram_ptr(mv)) {
        const uint32_t *registry=hook_get_resource(g_res_mgr,0x56696577u,0x5e16u);
        if (!registry || registry[0]!=4u) return;
        const uint32_t *resource=registry+2u+group*(GROUP_VIEW_WORDS+1u);
        /* Layout resolves parent-relative bounds during construction. A
         * detached fallback view cannot safely be attached after Init. */
        void *old_context=STOCK_GET_WIDGET_CONTEXT();
        STOCK_SET_WIDGET_CONTEXT(*(void **)((uint8_t *)mmv+0x18u));
        mv=STOCK_CREATE_WIDGET(*(void **)(settings+0x14u),parent,
                                        resource,(void *)0x001d2310u,0u);
        STOCK_SET_WIDGET_CONTEXT(old_context);
        if (!is_sdram_ptr(mv)) return;
        (*(void (***)(void *))mv)[0x90u/4u](mv);
    }
#ifdef SETTINGS_TRACE
    uint8_t *smgr=STOCK_GET_APP_MGR();
    uint8_t *stack=is_sdram_ptr(smgr) ? *(uint8_t **)(smgr+0xe0u) : (void *)0;
    uint8_t *native=is_sdram_ptr(stack)
        ? (*(void *(***)(void *))stack)[0x14u/4u](stack) : (void *)0;
    if(is_sdram_ptr(native)) {
        const uint32_t *vt=*(const uint32_t **)native;
        trace_group_native_screen[0]=(uint32_t)native;
        trace_group_native_screen[1]=(uint32_t)vt;
        if((uint32_t)vt>=0x00660000u && (uint32_t)vt<0x006a0000u) {
            static const uint8_t slots[]={0x30u/4u,0xf0u/4u,0xf4u/4u,0x110u/4u,0x114u/4u,0x118u/4u,0x11cu/4u,0x120u/4u,0x124u/4u,0x128u/4u};
            for(uint32_t j=0;j<10u;j++) trace_group_native_screen[j+2u]=vt[slots[j]];
        }
    }
    trace_group_mmv=mmv;
    settings_trace_quiet=1u;
    trace_group_nodes[0]=settings;
    trace_group_nodes[1]=mv;
    trace_group_nodes[2]=*(uint8_t **)(mv+0xa8u);
    trace_group_nodes[3]=parent;
    settings_group_snapshot();
#endif
    SETTINGS_STEP(27u,settings,parent,mv);
    SETTINGS_STEP(28u,mv,*(void **)(mv+0x10u),0u);
    const uint32_t *src=(const uint32_t *)STOCK_MENU_SCR_VT;
    for(uint32_t k=0u;k<72u;k++) g_group_vtable[k]=src[k];
    g_group_vtable[0x30u/4u]=(uint32_t)group_screen_event;
    uint8_t *ctrl=(uint8_t *)STOCK_PIXO_NEW(0x84u);
    void *mgr=STOCK_GET_APP_MGR();
    if(!is_sdram_ptr(ctrl)||!is_sdram_ptr(mgr)) return;
    SETTINGS_STEP(21u,ctrl,mgr,0u);
    STOCK_MENU_SCR_CTOR(ctrl);
    SETTINGS_STEP(22u,ctrl,*(uint32_t *)ctrl,0u);
    *(uint32_t *)ctrl=(uint32_t)g_group_vtable;
    *(uint16_t *)(ctrl+0x78u)=(uint16_t)(GROUP_TITLE_FIRST+group);
    *(uint16_t *)(ctrl+0x7cu)=(uint16_t)(GROUP_VIEW_FIRST+group);
    SETTINGS_STEP(23u,ctrl,*(uint32_t *)ctrl,group);
    g_group_live_view[group]=mv;
    STOCK_PUSH_SCREEN(mgr,ctrl);
    SETTINGS_STEP(24u,ctrl,0u,0u);
    mv=g_group_live_view[group];
    SETTINGS_STEP(25u,mmv,mv,0u);
    if(is_sdram_ptr(mv)) {
        (*(void (***)(void *,int,int))mv)[MV_VT_SELECT_ROW](mv,0,1);
        (*(void (***)(void *,void *))mmv)[MMV_VT_SET_FOCUS](mmv,mv);
    }
}
#endif

/* Hook @ 0x21f254 (b hook_get_resource): inject 'Liked' / 'Shuffle Liked' / 'Hold Select' menus & strings */
void *hook_get_resource(void *mgr, uint32_t tag, uint32_t id) {
    if (!ui_is_up())
        return call_stock_get_resource(mgr, tag, id);
#ifdef SETTINGS_TRACE
    if (tag == TAG_MENU && id == MENU_ID_SETTINGS) settings_trace_arm();
    if(tag!=TAG_STR) SETTINGS_STEP(3u,tag,id,mgr);
#endif
    if (mgr != (void *)0)
        g_res_mgr = mgr;
    else
        mgr = g_res_mgr;
#ifdef PATCH_GROUP_SETTINGS
    /* MMV creates missing views by scanning the master View list, rather
     * than requesting a resource with the missing view's ID. Register the
     * three complete serialized trees there as well as serving direct IDs. */
    if (tag == 0x56696577u && id == 0x5e16u) {
        const uint32_t *registry=call_stock_get_resource(mgr,tag,id);
        const uint32_t *view=GROUP_VIEW_TEMPLATE;
        if (!registry || !view || registry[0]!=1u || registry[1]!=92u)
            return (void *)registry;
        uint32_t *out=g_group_registry;
        *out++=4u;
        for (uint32_t group=0u;group<3u;group++) {
            *out++=GROUP_VIEW_WORDS*4u;
            for (uint32_t k=0u;k<GROUP_VIEW_WORDS;k++)
                *out++=k==2u ? GROUP_VIEW_FIRST+group : k==3u ? 0x2b00u : view[k];
        }
        for (uint32_t k=1u;k<25u;k++) *out++=registry[k];
        SETTINGS_STEP(26u,g_group_registry,g_group_registry[0],view);
        return g_group_registry;
    }
    if (tag == TAG_STR && (id & 0xffffu) == 0xff46u) return (void *)"Reset Menus";
    if (tag == TAG_STR && (id & 0xffffu) == 0xff64u) return (void *)"Reset Settings";
    if (tag == TAG_STR && id >= GROUP_TITLE_FIRST && id < GROUP_TITLE_FIRST+3u) {
        static const char *const names[]={"Playback","Display","General"};
        return (void *)names[id-GROUP_TITLE_FIRST];
    }
    if (id >= GROUP_VIEW_FIRST && id < GROUP_VIEW_FIRST+3u) {
        uint32_t g=id-GROUP_VIEW_FIRST;
        if (tag == TAG_MENU) return g_group_menu[g];
        if (tag == 0x56696577u) {
            const uint32_t *view=call_stock_get_resource(mgr,tag,MENU_ID_SETTINGS);
            if (!view || view[0]!=1u || view[1]!=92u || view[2]!=0x1780u)
                return (void *)0;
            for (uint32_t k=0u;k<25u;k++) g_group_view[g][k]=view[k];
            /* The inner ID resolves its own row-label/arrow View resource.
             * Each outer group owns a separate instance of that stock tree. */
            return g_group_view[g];
        }
    }
#endif
    if (tag == TAG_STR) {
#ifdef PATCH_MAIN_PLAYLISTS
        /* Script 0x102c uses constant 0xe1 (Str -18) for the title.
         * Main and Music have separate Playlists row resources. */
        if ((id & 0xffffu) == 0xffeeu && mpl_prefix_active(get_np_db()))
            return (void *)g_mpl[g_mpl_active_slot].label;
        if (id >= MPL_STR_FIRST && id < MPL_STR_FIRST + MPL_SLOT_COUNT) {
            uint32_t slot = id - MPL_STR_FIRST;
            mpl_lazy_init();
            if (slot < MPL_SLOT_COUNT && mpl_slot_visible(slot) && g_mpl[slot].label[0] != '\0')
                return (void *)g_mpl[slot].label;
        }
#endif
#line 4187
        static const struct { uint16_t id; const char *s; } k_str_tab[] = {
#ifdef PATCH_LIKED
            { STR_LIKED_ID, k_str_liked },
#endif
#ifdef PATCH_SHUFFLELIKED
            { STR_SHUFFLE_LIKED_ID, k_str_shuffle_liked },
#endif
#ifdef PATCH_HOLDSELECT
            { STR_POPUP_TITLE_ID, k_str_popup_title },
            { STR_LIKE_ID, k_str_like },
            { STR_UNLIKE_ID, k_str_unlike },
            { STR_BROWSE_ARTIST_ID, k_str_browse_artist },
            { STR_BROWSE_ALBUM_ID, k_str_browse_album },
            { STR_HOLD_SELECT_ID, k_str_hold_select },
#ifdef PATCH_RADIO
            { STR_START_RADIO_ID, k_str_start_radio },
#endif
#endif
#ifdef PATCH_MENU_CLEANUP
            { STR_PODCASTS_ID, k_str_podcasts },
            { STR_COMPOSERS_ID, k_str_composers },
#endif
#ifdef PATCH_CROSSFADE
            { STR_CROSSFADE_ID, k_str_crossfade },
#endif
#ifdef PATCH_ALBUM_ARTIST
            { STR_RECENTLY_ADDED_ID, k_str_recently_added },
#endif
        };
        for (uint32_t i = 0u; i < (uint32_t)(sizeof(k_str_tab) / sizeof(k_str_tab[0])); i++) {
            if (id == (uint32_t)k_str_tab[i].id)
                return (void *)k_str_tab[i].s;
        }
    }
#ifdef PATCH_HOLDSELECT
    if (tag == TAG_MENU && id == POPUP_MENU_VIEW_ID) {
        static const uint16_t k_pop[5][2] = {
            { CMD_POPUP_LIKE, STR_LIKE_ID },
            { CMD_POPUP_LIKE, STR_UNLIKE_ID },
            { CMD_POPUP_ARTIST, STR_BROWSE_ARTIST_ID },
            { CMD_POPUP_ALBUM, STR_BROWSE_ALBUM_ID },
            { CMD_POPUP_RADIO, STR_START_RADIO_ID },
        };
        uint32_t n_pop = 4u;
#ifdef PATCH_RADIO
        if (get_setting_vis(SETTING_RADIO))
            n_pop = 5u;
#endif
        g_popup_menu_buf[0] = n_pop;
        for (uint32_t i = 0u; i < n_pop; i++) {
            uint32_t fl = (i == 0u) ? (g_popup_liked ? 0x21u : 0x20u)
                        : (i == 1u) ? (g_popup_liked ? 0x20u : 0x21u)
                        : (i == 4u) ? 0x20u : 0x24u;
            fill_menu_entry(g_popup_menu_buf + 1u + i * 10u, fl, 0x3eb2u,
                            k_pop[i][0], 0u, k_pop[i][1], 0x7a010000u);
        }
        return (void *)g_popup_menu_buf;
    }
#endif
    if (mgr == (void *)0)
        return (void *)0;
    void *res = call_stock_get_resource(mgr, tag, id);
#ifdef PATCH_GROUP_MENUS
    if (res != (void *)0 && tag == TAG_STR && streq_c((const char *)res, "Main Menu"))
        return (void *)"Menus";
#endif
#ifdef PATCH_CROSSFADE
    if (res != (void *)0 && tag == TAG_STR && g_xfade_val_override != 0u) {
        uint8_t m = g_xfade_val_override;
        g_xfade_val_override = 0u;
        if (streq_c((const char *)res, "On")) {
            if (m == 1u) return (void *)k_str_xfade_2s;
            if (m == 2u) return (void *)k_str_xfade_4s;
            return (void *)k_str_xfade_6s;
        }
    }
#endif
#ifdef PATCH_HOLDSELECT
    if (res != (void *)0 && tag == TAG_STR &&
        (g_track_filter == FILTER_ARTIST || g_track_filter == FILTER_ALBUM) &&
        g_browse_title[0] != '\0') {
        const char *s = (const char *)res;
        if ((g_track_filter == FILTER_ARTIST && streq_c(s, "Albums")) ||
            (g_track_filter == FILTER_ALBUM && streq_c(s, "Songs")))
            return (void *)g_browse_title;
    }
#endif
#ifdef PATCH_NOWPLAYING_STAR
    if (res != (void *)0 && tag == 0x56696577u /* 'View' */)
        return maybe_clone_np_view_marquee(res);
#endif
    if (res == (void *)0 || tag != TAG_MENU)
        return res;

    static const struct {
        uint16_t menu_id, vis_sid;
        uint8_t fl_on, fl_off;
        uint32_t *dst;
        struct menu_ins_desc d;
    } k_menus[] = {
#if defined(PATCH_LIKED) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_HIDE_NONMUSIC)
        { MENU_ID_MUSIC,
#ifdef PATCH_LIKED
          SETTING_LIKED,
#else
          0u,
#endif
          0x24u, 0x25u, g_music_menu_buf,
          { 14u, 3u, 0u, 0u, 0x3eb2u, CMD_LIKED,
            {
#ifdef PATCH_LIKED
              STR_LIKED_ID,
#else
              0u,
#endif
              0u, 0u, 0u, 0u, 0u
            },
            { 0u, 0u, 0u, 0u, 0u, 0u },
            CMD_SONGS,
            0u
          } },
#endif
#if defined(PATCH_LIKED) || defined(PATCH_HOLDSELECT) || defined(PATCH_MENU_CLEANUP) || defined(PATCH_RADIO)
        { MENU_ID_SETTINGS, 0u, 0x22u, 0x22u, g_settings_menu_buf,
          { 26u, 7u, 0u, 0u, 0x3eb2u, 0x4382u,
            {
#ifdef PATCH_LIKED
              STR_LIKED_ID,
#else
              0u,
#endif
#ifdef PATCH_HOLDSELECT
              STR_HOLD_SELECT_ID,
#else
              0u,
#endif
#if defined(PATCH_HOLDSELECT) && defined(PATCH_RADIO)
              STR_START_RADIO_ID,
#else
              0u,
#endif
#ifdef PATCH_MENU_CLEANUP
              STR_PODCASTS_ID,
              STR_COMPOSERS_ID,
#else
              0u, 0u,
#endif
#ifdef PATCH_CROSSFADE
              STR_CROSSFADE_ID
#else
              0u
#endif
            },
            {
#ifdef PATCH_LIKED
              SETTING_LIKED,
#else
              0u,
#endif
#ifdef PATCH_HOLDSELECT
              SETTING_HOLD_SELECT,
#else
              0u,
#endif
#if defined(PATCH_HOLDSELECT) && defined(PATCH_RADIO)
              SETTING_RADIO,
#else
              0u,
#endif
#ifdef PATCH_MENU_CLEANUP
              SETTING_PODCASTS,
              SETTING_COMPOSERS,
#else
              0u, 0u,
#endif
#ifdef PATCH_CROSSFADE
              SETTING_CROSSFADE
#else
              0u
#endif
            },
            0x60006088u,
#ifdef PATCH_MENU_CLEANUP
            SETTINGS_COMPILATIONS_W7
#else
            0u
#endif
          } },
#endif
#ifdef PATCH_SHUFFLELIKED
        { MENU_ID_MAIN, SETTING_SHUFFLE_LIKED, 0x20u, 0x21u, g_main_menu_buf,
          { 34u, 3u, 2u, 0u, 0x3eaeu, CMD_SHUFFLE_LIKED,
            { STR_SHUFFLE_LIKED_ID, 0u, 0u, 0u, 0u, 0u }, { 0u, 0u, 0u, 0u, 0u, 0u }, CMD_SHUFFLE_SONGS, 0u } },
        { MENU_ID_SETTINGS_MAIN, 0u, 0x22u, 0x22u, g_settings_main_buf,
          { 30u, 7u, 0u, 0u, 0x3eb2u, 0x4382u,
            { STR_SHUFFLE_LIKED_ID, 0u, 0u, 0u, 0u, 0u }, { SETTING_SHUFFLE_LIKED, 0u, 0u, 0u, 0u, 0u }, 0x60005f9eu, 0u } },
#endif
    };
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(k_menus) / sizeof(k_menus[0])); i++) {
        if (id == (uint32_t)k_menus[i].menu_id) {
            uint32_t fl = (k_menus[i].vis_sid == 0u || get_setting_vis(k_menus[i].vis_sid))
                          ? k_menus[i].fl_on : k_menus[i].fl_off;
            void *out = clone_menu_insert(res, k_menus[i].dst, &k_menus[i].d, fl);
#ifdef PATCH_ALBUM_ARTIST
            if (id == MENU_ID_MAIN && out == (void *)g_main_menu_buf) {
                uint32_t cnt = g_main_menu_buf[0];
                if (cnt > 0u && cnt < 36u) {
                    /* Append Recently Added (always visible, '>' chevron matching Albums/Music: fl=0x22, w2=0x3eae, w5=2, w7=0x00085ecc) */
                    fill_menu_entry(g_main_menu_buf + 1u + cnt * 10u,
                                    0x22u, 0x3eaeu, CMD_RECENTLY_ADDED, 2u,
                                    STR_RECENTLY_ADDED_ID, 0x00085eccu);
                    cnt++;
#ifdef PATCH_MAIN_PLAYLISTS
                    {
                        /* Main script 0xf9c looks up IDs, not ordinal positions.
                         * Seed the same hidden bit before the fresh menu is
                         * published, even if OnMenuShow is deferred. Leave
                         * unmapped rows (Settings, Now Playing, etc.) alone. */
                        for (uint32_t j = 0; j < cnt; j++) {
                            uint32_t *e = g_main_menu_buf + 1u + j * 10u;
                            uint32_t sid = e[6] & 0xffffu; /* GetID 0x254288 */
                            if (((uint32_t (*)(uint32_t))0x105a04u)(sid) && !get_setting_vis(sid))
                                e[1] |= 1u;
                        }
                        mpl_lazy_init();
                        uint32_t mpl_before = cnt;
                        uint8_t *mpl_db = get_np_db();
                        uint8_t mpl_db_ready = is_sdram_ptr(mpl_db) ? 1u : 0u;
                        uint32_t mpl_vis = mpl_db_ready ? mpl_refresh_from_db(mpl_db) : 0u;
                        for (uint32_t m = 0u; m < MPL_SLOT_COUNT && cnt < MPL_MAIN_CAP; m++) {
                            if (!(mpl_vis & (1u << m)))
                                continue;
                            fill_menu_entry(g_main_menu_buf + 1u + cnt * 10u,
                                            0x22u, 0x3eaeu, MPL_CMD_FIRST + m, 2u,
                                            MPL_STR_FIRST + m, 0x00085eccu);
                            cnt++;
                        }
                        uint32_t mpl_added = cnt - mpl_before;
                        mpl_note_menu_build(cnt, mpl_vis, mpl_added, mpl_db_ready);
#ifdef TRANSITION_TRACE
                        TRANSITION(30, MPL_TR_MENU, mpl_added, mpl_vis, cnt);
#endif
                    }
#endif
#line 4399
                    g_main_menu_buf[0] = cnt;
                    /* Reorder Main Menu to match mini:
                     *   Music (0x40f6), Shuffle Liked (0x7ff6), Recently Added (0x7ff8),
                     *   generated playlists (main_playlists), Shuffle Songs (0x3f8a),
                     *   remaining items (Albums, etc.), Settings (0x4346), Now Playing (0x425a). */
#line 4404
#ifdef PATCH_MAIN_PLAYLISTS
                    static uint32_t s_tmp_menu[MPL_MAIN_CAP * 10u];
#else
                    static uint32_t s_tmp_menu[36u * 10u];
#endif
#line 4405
#ifdef PATCH_MAIN_PLAYLISTS
                    static const uint16_t k_head_prefix[3] = {
                        0x40f6u, CMD_SHUFFLE_LIKED, CMD_RECENTLY_ADDED
#else
#line 4405
                    static const uint16_t k_head_cmds[4] = {
                        0x40f6u, CMD_SHUFFLE_LIKED, CMD_RECENTLY_ADDED, CMD_SHUFFLE_SONGS
#endif
#line 4407
                    };
                    static const uint16_t k_tail_cmds[2] = { 0x4346u, 0x425au };
                    uint32_t out_n = 0u;
#ifdef PATCH_MAIN_PLAYLISTS
                    for (uint32_t h = 0u; h < 3u; h++) {
#else
#line 4410
                    /* 1. Head items in exact order */
                    for (uint32_t h = 0u; h < 4u; h++) {
#endif
#line 4412
                        for (uint32_t j = 0u; j < cnt; j++) {
                            const uint32_t *se = g_main_menu_buf + 1u + j * 10u;
#ifdef PATCH_MAIN_PLAYLISTS
                            if (se[3] == (uint32_t)k_head_prefix[h]) {
#else
#line 4414
                            if (se[3] == (uint32_t)k_head_cmds[h]) {
#endif
#line 4415
                                for (uint32_t k = 0u; k < 10u; k++)
                                    s_tmp_menu[out_n * 10u + k] = se[k];
                                out_n++;
                                break;
                            }
                        }
                    }
#ifdef PATCH_MAIN_PLAYLISTS
#ifdef PATCH_MAIN_PLAYLISTS
                    for (uint32_t m = 0u; m < MPL_SLOT_COUNT; m++) {
                        uint32_t want = MPL_CMD_FIRST + m;
                        for (uint32_t j = 0u; j < cnt; j++) {
                            const uint32_t *se = g_main_menu_buf + 1u + j * 10u;
                            if (se[3] == want) {
                                for (uint32_t k = 0u; k < 10u; k++)
                                    s_tmp_menu[out_n * 10u + k] = se[k];
                                out_n++;
                                break;
                            }
                        }
                    }
#endif
                    for (uint32_t j = 0u; j < cnt; j++) {
                        const uint32_t *se = g_main_menu_buf + 1u + j * 10u;
                        if (se[3] == CMD_SHUFFLE_SONGS) {
                            for (uint32_t k = 0u; k < 10u; k++)
                                s_tmp_menu[out_n * 10u + k] = se[k];
                            out_n++;
                            break;
                        }
                    }
                    /* Middle items (everything not in head or tail) */
#else
#line 4422
                    /* 2. Middle items (everything not in head or tail) */
#endif
#line 4423
                    for (uint32_t j = 0u; j < cnt; j++) {
                        const uint32_t *se = g_main_menu_buf + 1u + j * 10u;
                        uint32_t c = se[3];
                        if (c == 0x40f6u || c == CMD_SHUFFLE_LIKED || c == CMD_RECENTLY_ADDED ||
                            c == CMD_SHUFFLE_SONGS || c == 0x4346u || c == 0x425au)
                            continue;
#ifdef PATCH_MAIN_PLAYLISTS
                        if (c >= MPL_CMD_FIRST && c < MPL_CMD_FIRST + MPL_SLOT_COUNT)
                            continue;
#endif
#line 4429
                        for (uint32_t k = 0u; k < 10u; k++)
                            s_tmp_menu[out_n * 10u + k] = se[k];
                        out_n++;
                    }
                    /* 3. Tail items: Settings, then Now Playing */
                    for (uint32_t t = 0u; t < 2u; t++) {
                        for (uint32_t j = 0u; j < cnt; j++) {
                            const uint32_t *se = g_main_menu_buf + 1u + j * 10u;
                            if (se[3] == (uint32_t)k_tail_cmds[t]) {
                                for (uint32_t k = 0u; k < 10u; k++)
                                    s_tmp_menu[out_n * 10u + k] = se[k];
                                out_n++;
                                break;
                            }
                        }
                    }
                    if (out_n == cnt) {
                        for (uint32_t k = 0u; k < cnt * 10u; k++)
                            g_main_menu_buf[1u + k] = s_tmp_menu[k];
                    }
                }
            }
#endif
#if defined(PATCH_MENU_CLEANUP) || defined(PATCH_HIDE_NONMUSIC)
            if (id == MENU_ID_MUSIC && out == (void *)g_music_menu_buf) {
                uint32_t cnt = g_music_menu_buf[0];
                for (uint32_t j = 0u; j < cnt; j++) {
                    uint32_t *e = g_music_menu_buf + 1u + j * 10u;
#ifdef PATCH_MENU_CLEANUP
                    if (e[3] == CMD_COMPILATIONS)
                        e[1] = 0x25u; /* permanently hidden */
                    else if (e[3] == CMD_PODCASTS)
                        e[1] = get_setting_vis(SETTING_PODCASTS) ? 0x24u : 0x25u;
                    else if (e[3] == CMD_COMPOSERS)
                        e[1] = get_setting_vis(SETTING_COMPOSERS) ? 0x24u : 0x25u;
#endif
#ifdef PATCH_HIDE_NONMUSIC
                    if (e[3] == CMD_AUDIOBOOKS)
                        e[1] = get_setting_vis(SETTING_AUDIOBOOKS) ? 0x20u : 0x21u;
#endif
                }
            }
#endif
#ifdef PATCH_GROUP_MENUS
            if ((id == MENU_ID_SETTINGS && out == (void *)g_settings_menu_buf) ||
                (id == MENU_ID_SETTINGS_MAIN && out == (void *)g_settings_main_buf))
                consolidate_menus_resource(mgr, id, (uint32_t *)out);
#ifdef PATCH_GROUP_SETTINGS
            if (id == MENU_ID_SETTINGS && out == (void *)g_settings_menu_buf)
                group_settings_resource((const uint32_t *)res,(uint32_t *)out);
#endif
#endif
            return out;
        }
    }
    return res;
}

static int __attribute__((noinline)) dispatch_rewritten_cmd(
    uint32_t *ev, uint32_t *ed, void *arg, uint32_t new_cmd, uint32_t orig_cmd) {
    ev[3] = new_cmd;
    if (is_sdram_ptr(ed)) ed[2] = new_cmd;
    browse_incident(3u,(uint32_t)arg,ev[3],is_sdram_ptr(ed)?ed[2]:0u,orig_cmd);
    int r = STOCK_DISPATCH_CMD(ev, arg);
    browse_incident(4u,(uint32_t)arg,r,new_cmd,orig_cmd);
    if (is_sdram_ptr(ed)) ed[2] = orig_cmd;
    return r;
}

/* Hook @ 0x22d608 (replaces b 0x13d524 in menu command dispatcher) */
int hook_dispatch_cmd(void *cmd_ev, void *arg) {
    if (!ui_is_up())
        return STOCK_DISPATCH_CMD(cmd_ev, arg);
    maybe_reload_main_menu_ui_thread();
    if (is_sdram_ptr(cmd_ev)) {
        uint32_t *ev = (uint32_t *)cmd_ev;
        if (ev[2] == 0x4d6e7543u /* 'MnuC' */) {
            uint32_t cmd = ev[3];
#ifdef PATCH_MAIN_PLAYLISTS
            mpl_lazy_init();
            /* VMax is cached on the provider. Restore it before leaving a
             * group, including a direct switch to ordinary Playlists. */
            if (cmd != NAV_CMD_PL_SELECT && g_mpl_active_slot < MPL_SLOT_COUNT) {
                int was_prefix = mpl_prefix_active(get_np_db());
                g_mpl_active_slot = MPL_SLOT_COUNT;
                if (was_prefix)
                    mpl_update_vmax();
            }
#endif
#line 4507
#ifdef PATCH_GROUP_SETTINGS
            if (cmd >= GROUP_CMD_FIRST && cmd < GROUP_CMD_FIRST+3u) {
                open_settings_group(cmd-GROUP_CMD_FIRST);
                return 1;
            }
#endif
            uint32_t *ed = (uint32_t *)0;
            if (is_sdram_ptr((void *)ev[5])) {
                ed = *(uint32_t **)((uint8_t *)ev[5] + 0x10u);
            }
#ifdef PATCH_HARNESS
            if (g_test_override_cmd != 0u) {
                cmd = g_test_override_cmd;
                ev[3] = cmd;
            }
            log_ev(EV_SCRIPT_STEP, 99u, cmd);
#endif
#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED)
            if (
#ifdef PATCH_LIKED
                cmd == CMD_LIKED
#else
                0
#endif
                ||
#ifdef PATCH_SHUFFLELIKED
                cmd == CMD_SHUFFLE_LIKED
#else
                0
#endif
            ) {
                g_track_filter = FILTER_LIKED;
                clear_db_browse_caches();
                return dispatch_rewritten_cmd(ev, ed, arg,
                    (cmd == CMD_LIKED) ? CMD_SONGS : CMD_SHUFFLE_SONGS, cmd);
            }
#ifdef PATCH_ALBUM_ARTIST
            if (cmd == CMD_RECENTLY_ADDED) {
                g_track_filter = FILTER_RECENTLY_ADDED;
                clear_db_browse_caches();
                return dispatch_rewritten_cmd(ev, ed, arg, CMD_ALBUMS, CMD_RECENTLY_ADDED);
            }
#endif
#ifdef PATCH_MAIN_PLAYLISTS
            if (cmd >= MPL_CMD_FIRST && cmd < MPL_CMD_FIRST + MPL_SLOT_COUNT) {
                uint32_t slot = cmd - MPL_CMD_FIRST;
                if (!mpl_slot_visible(slot))
                    return 1;
                uint8_t *db = get_np_db();
                if (!is_sdram_ptr(db))
                    return 1;
#ifdef TRANSITION_TRACE
                TRANSITION(30, MPL_TR_DISPATCH, slot, (uint32_t)g_mpl[slot].bind_kind, cmd);
#endif
                g_track_filter = FILTER_NONE;
#ifdef PATCH_HOLDSELECT
                g_browse_title[0] = '\0';
                free_saved_db_snapshot();
#endif
                clear_db_browse_caches();
                uint32_t nav = mpl_nav_for_slot(db, slot);
                if (nav == 0u)
                    return 1;
                if (mpl_prefix_active(db))
                    mpl_update_vmax();
                int result = dispatch_rewritten_cmd(ev, ed, arg, nav, cmd);
                if (nav == NAV_CMD_PL_SELECT)
                    g_mpl_active_slot = MPL_SLOT_COUNT;
                return result;
            }
#endif
#line 4550
#endif
#ifdef PATCH_HOLDSELECT
            if (cmd == CMD_POPUP_LIKE) {
                toggle_track_rating(g_popup_tr);
                void *nav = STOCK_GET_NAV();
                if (is_sdram_ptr(nav))
                    STOCK_NAV_POP(nav);
                return 1;
            }
#ifdef PATCH_RADIO
            if (cmd == CMD_POPUP_RADIO && is_sdram_ptr(g_popup_tr)) {
                start_radio_from_tr(g_popup_tr);
                return 1;
            }
#endif
            if ((cmd == CMD_POPUP_ARTIST || cmd == CMD_POPUP_ALBUM) && is_sdram_ptr(g_popup_tr)) {
                int is_album = (cmd == CMD_POPUP_ALBUM);
#ifdef TRANSITION_TRACE
                ++g_browse_request;g_browse_active=1u;
#endif
                browse_incident(1u,(uint32_t)g_popup_tr,(uint32_t)arg,cmd,0u);
                set_browse_filter_from_tr(g_popup_tr, is_album);
                browse_incident(2u,(uint32_t)g_popup_tr,0u,cmd,g_filter_u16_pstr[0]);
                if (g_filter_u16_pstr[0] == 0u)
                    return 1;
                g_track_filter = is_album ? FILTER_ALBUM : FILTER_ARTIST;
                snapshot_db_cur_if_needed();
                browse_origin_bind_snapshot();
                clear_db_browse_caches();
                /* Dispatch CMD_ALBUMS for both: for FILTER_ALBUM (1 album), stock
                 * auto-skips to that album's songs in disc/track order with the album title.
                 */
                return dispatch_rewritten_cmd(ev, ed, arg, CMD_ALBUMS, cmd);
            }
#endif
            if (g_track_filter != FILTER_NONE) {
                g_track_filter = FILTER_NONE;
#ifdef PATCH_HOLDSELECT
                g_browse_title[0] = '\0';
                free_saved_db_snapshot();
#endif
                clear_db_browse_caches();
            }
        }
    }
    return STOCK_DISPATCH_CMD(cmd_ev, arg);
}

#ifdef PATCH_ALBUM_ARTIST
#define BROWSE_MAX_ITEMS 2048u
#define BROWSE_HT_SIZE   4096u
#define BROWSE_HT_MASK   4095u
static uint32_t g_alb_split_artist[BROWSE_MAX_ITEMS]; /* eff_artist pool off per Albums/RecAdded row (0xffffffff = none) */
#ifdef PATCH_ALBUM_ROWS
static uint32_t g_alb_split_cnt; /* initialized by cover_init at UI commit */
#else
static uint32_t SNAPPY_INIT_ZERO g_alb_split_cnt;
#endif
#ifdef PATCH_ALBUM_ROWS
static uint32_t g_alb_row_artist[BROWSE_MAX_ITEMS]; /* display-row album-artist pool off (0 = none) */
static uint32_t g_albrows_ht_off[BROWSE_HT_SIZE];  /* Albums-sort alb_off -> row (test-only) */
static uint16_t g_albrows_ht_idx[BROWSE_HT_SIZE]; /* final row -> record, then hash links */
static uint32_t g_alb_sort_walk_us;     /* plain .bss: written only by the sort path */
static uint32_t g_alb_sort_walk_filled;
#endif
#line 4558 /* keep release __LINE__ site IDs after the test-only block */
#endif

#ifdef PATCH_LIKED
/* Vtable hook @ 0x673494 (ResMgr::SetAlias, vtable 0x673428 + 0x6c, orig 0x002070f0):
 * Intercept ONLY header slot key == 0x5fbc (never menu rows):
 *   - Music > Liked (FILTER_LIKED) maps Songs header (-25 / 0x63a1) -> STR_LIKED_ID ("Liked")
 *   - Recently Added (FILTER_RECENTLY_ADDED) maps Albums header (-27 / 0x63a2) -> STR_RECENTLY_ADDED_ID
 * Persists across Now Playing -> Menu back and never leaks onto Music menu rows or Songs/Albums. */
void hook_res_alias_set(void *mgr, uint32_t tag, uint32_t key, int32_t str_id, void *bundle) {
    if (ui_is_up() && key == 0x5fbcu) {
        if (g_track_filter == FILTER_LIKED && (str_id == -25 || str_id == 0x63a1))
            str_id = (int32_t)STR_LIKED_ID;
#ifdef PATCH_ALBUM_ARTIST
        else if (g_track_filter == FILTER_RECENTLY_ADDED && (str_id == -27 || str_id == 0x63a2))
            str_id = (int32_t)STR_RECENTLY_ADDED_ID;
#endif
    }
    ((void (*)(void *, uint32_t, uint32_t, int32_t, void *))0x002070f0u)(mgr, tag, key, str_id, bundle);
}
#endif

/* Hook @ 5 FilterTrack call sites (0x92c28, 0x93994, 0xcc8c4, 0xd0b20, 0xe4644) */
int hook_filter_track(void *db, uint8_t *entry, void *arg2) {
    if (!ui_is_up())
        return STOCK_FILTER_TRACK(db, entry, arg2);
    int keep = STOCK_FILTER_TRACK(db, entry, arg2);
#ifdef TRANSITION_TRACE
    if(g_query_active) { ++g_query_candidates;if(!keep) ++g_query_stock_rejects; }
#endif
    if (keep && g_track_filter != FILTER_NONE && is_sdram_ptr(entry)) {
        uint8_t *tr = STOCK_GET_TRACK_REC(entry);
        if (!is_sdram_ptr(tr))
            return 0;
        if (g_track_filter == FILTER_LIKED) {
            if (*(const uint8_t *)(tr + 0x7au) != 100u)
                return 0;
        }
#ifdef PATCH_HOLDSELECT
        else if (g_track_filter == FILTER_ARTIST || g_track_filter == FILTER_ALBUM) {
            const uint16_t *p = (const uint16_t *)0;
            uint32_t n = 0u;
            if (g_track_filter == FILTER_ARTIST)
#ifdef PATCH_ALBUM_ARTIST
                hook_tr_get_eff_artist(tr, &p, &n);
#else
                STOCK_TR_GET_ARTIST(tr, &p, &n);
#endif
            else
                STOCK_TR_GET_ALBUM(tr, &p, &n);
            if (n == 0u || (((uint32_t)p >> 27) != 2u) ||
                STOCK_U16_CMP(0, p, n, &g_filter_u16_pstr[1], (uint32_t)g_filter_u16_pstr[0]) != 0)
                {
#ifdef TRANSITION_TRACE
                    if(g_query_active) ++g_query_key_rejects;
#endif
                    return 0;
                }
#ifdef PATCH_ALBUM_ARTIST
            if (g_track_filter == FILTER_ALBUM && g_filter_alb_art_pstr[0] != 0u) {
                if ((*(const uint8_t *)(tr + 0x15u) & 2u) != 0u)
                    return 0;
                const uint16_t *ap = (const uint16_t *)0;
                uint32_t an = 0u;
                hook_tr_get_eff_artist(tr, &ap, &an);
                if (an == 0u || an > 0x7fffffffu ||
                    !xfade_guard_sdram_span_ok((uint32_t)ap, an * 2u, 1u) ||
                    STOCK_U16_CMP(0, ap, an, &g_filter_alb_art_pstr[1], (uint32_t)g_filter_alb_art_pstr[0]) != 0)
                    return 0;
            }
#endif
        }
#endif
    }
#ifdef PATCH_ALBUM_ARTIST
    /* Disambiguate split same-named non-compilation albums (e.g. Inner Wave 'III' vs Miike Snow 'iii')
     * when browsing from top-level Albums or Recently Added (Artist filter empty, Album filter active).
     * Stock DB::SetAlbumFilter (0x0b25a8) stores the exact 0-based selected row index at db+0x18. */
    if (keep && g_alb_split_cnt != 0u && is_sdram_ptr(db) && is_sdram_ptr(entry)) {
        const uint8_t *db8 = (const uint8_t *)db;
        if (*(const uint16_t *)(db8 + 0x228u) == 0u && *(const uint16_t *)(db8 + 0x628u) != 0u) {
            int32_t aidx = *(const int32_t *)(db8 + 0x18u);
            if (aidx >= 0 && (uint32_t)aidx < g_alb_split_cnt) {
                uint32_t want_art = g_alb_split_artist[(uint32_t)aidx];
                if (want_art != 0xffffffffu) {
                    uint8_t *tr = STOCK_GET_TRACK_REC(entry);
                    if (!is_sdram_ptr(tr) || (*(const uint8_t *)(tr + 0x15u) & 2u) != 0u) {
                        entry[0x1cu] = 2u;
                        return 0;
                    }
                    uint8_t *tdat = *(uint8_t *const *)tr;
                    const uint16_t *ws = (const uint16_t *)0;
                    uint32_t wblen = 0u;
                    const uint16_t *ts = (const uint16_t *)0;
                    uint32_t tlen = 0u;
                    ((void (*)(void *, uint32_t, const uint16_t **, uint32_t *))0x0009efe0u)(
                        tdat + 0xe0u, want_art, &ws, &wblen);
                    hook_tr_get_eff_artist(tr, &ts, &tlen);
                    if (wblen == 0u || tlen == 0u || !is_sdram_ptr(ws) || !is_sdram_ptr(ts) ||
                        STOCK_U16_CMP(0, ts, tlen, ws, wblen >> 1) != 0) {
                        entry[0x1cu] = 2u;
                        return 0;
                    }
                }
            }
        }
    }
#endif
    return MPL_FILTER_RET(keep, entry);
}

#endif /* PATCH_LIKED || PATCH_SHUFFLELIKED */

#ifdef PATCH_FAST_BLIT
/* Fast 8-word LDMIA/STMIA aligned scanline copy for Pixo BitBlt @ 0x11db68.
 * Inputs: r5 = dst, r6 = src, sl = word_count + 1 (copies sl - 1 32-bit words).
 * Outputs: r5 += 4*(sl-1), r6 += 4*(sl-1). Preserves r4, r7, r8, r9, sl, fp.
 */
void __attribute__((naked)) hook_fast_bitblt_row(void) {
    __asm__ volatile(
        "push  {lr}\n\t"
        "bl    ui_is_up\n\t"
        "pop   {lr}\n\t"
        "cmp   r0, #0\n\t"
        "bne   0f\n\t"
        "mov   r0, #1\n\t"
        "4:\n\t"
        "cmp   r0, sl\n\t"
        "ldrlt r1, [r6], #4\n\t"
        "addlt r0, r0, #1\n\t"
        "strlt r1, [r5], #4\n\t"
        "blt   4b\n\t"
        "bx    lr\n\t"
        "0:\n\t"
        "subs  r12, sl, #1\n\t"
        "bxle  lr\n\t"
        "cmp   r12, #8\n\t"
        "blt   2f\n\t"
        "push  {r4, r7, r8, r9}\n\t"
        "1:\n\t"
        "ldmia r6!, {r0, r1, r2, r3, r4, r7, r8, r9}\n\t"
        "stmia r5!, {r0, r1, r2, r3, r4, r7, r8, r9}\n\t"
        "subs  r12, r12, #8\n\t"
        "cmp   r12, #8\n\t"
        "bge   1b\n\t"
        "pop   {r4, r7, r8, r9}\n\t"
        "2:\n\t"
        "cmp   r12, #0\n\t"
        "bxle  lr\n\t"
        "3:\n\t"
        "ldr   r0, [r6], #4\n\t"
        "subs  r12, r12, #1\n\t"
        "str   r0, [r5], #4\n\t"
        "bgt   3b\n\t"
        "bx    lr\n\t"
    );
}
#endif /* PATCH_FAST_BLIT */

#if defined(PATCH_LOUDNESS) || defined(PATCH_CROSSFADE)
static uint16_t g_loud_tmp_str[256];
static uint16_t g_alb_pair_a[256];
static uint16_t g_alb_pair_b[256];

static int pstr_eq(const uint16_t *a, const uint16_t *b) {
    if (a[0] == 0u || a[0] != b[0])
        return 0;
    return STOCK_U16_CMP(0, &a[1], (uint32_t)a[0], &b[1], (uint32_t)b[0]) == 0;
}

static int pstr_eq_allow_both_empty(const uint16_t *a, const uint16_t *b) {
    if (a[0] == 0u && b[0] == 0u)
        return 1;
    return pstr_eq(a, b);
}

static int tr_copy_album_artist_raw(const uint8_t *tr, uint16_t *pstr_out) {
    pstr_out[0] = 0u;
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u))
        return -1;
    uint8_t *tdat = *(uint8_t *const *)tr;
    if (!xfade_guard_sdram_span_ok((uint32_t)tdat, XFADE_TDAT_MIN_EXTENT, 3u))
        return -1;
    uint32_t aa_off = *(const uint32_t *)(tr + 0x30u);
    if (!xfade_guard_pool_lookup_ok((uint32_t)(tdat + 0xe0u), aa_off))
        return -1;
    if (aa_off != 0u) {
        ((void (*)(void *, uint32_t, uint16_t *))0x0009f0c4u)(tdat + 0xe0u, aa_off, pstr_out);
        if (pstr_out[0] != 0u)
            return 1;
    }
    return 0;
}

static int tr_copy_artist_checked(const uint8_t *tr, uint16_t *pstr_out) {
    pstr_out[0] = 0u;
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u))
        return 0;
    uint8_t *tdat = *(uint8_t *const *)tr;
    if (!xfade_guard_sdram_span_ok((uint32_t)tdat, XFADE_TDAT_MIN_EXTENT, 3u))
        return 0;
    uint32_t art_off = *(const uint32_t *)(tr + 0x2cu);
    if (!xfade_guard_pool_lookup_ok((uint32_t)(tdat + 0xe0u), art_off))
        return 0;
    if (art_off != 0u)
        STOCK_TR_COPY_ARTIST(tr, pstr_out);
    return 1;
}

static int tr_copy_album_checked(const uint8_t *tr, uint16_t *pstr_out) {
    pstr_out[0] = 0u;
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u))
        return 0;
    uint8_t *tdat = *(uint8_t *const *)tr;
    if (!xfade_guard_sdram_span_ok((uint32_t)tdat, XFADE_TDAT_MIN_EXTENT, 3u))
        return 0;
    uint32_t alb_off = *(const uint32_t *)(tr + 0x34u);
    if (!xfade_guard_pool_lookup_ok((uint32_t)(tdat + 0x138u), alb_off))
        return 0;
    if (alb_off != 0u)
        STOCK_TR_COPY_ALBUM(tr, pstr_out);
    return 1;
}

static int tr_copy_eff_artist_checked(const uint8_t *tr, uint16_t *pstr_out) {
    int aa_rc = tr_copy_album_artist_raw(tr, pstr_out);
    if (aa_rc < 0)
        return 0;
    if (aa_rc > 0)
        return 1;
    return tr_copy_artist_checked(tr, pstr_out);
}

static int same_album_tuple(const uint16_t *alb_a, const uint16_t *eff_art_a, uint32_t comp_a,
                            const uint16_t *alb_b, const uint16_t *eff_art_b, uint32_t comp_b) {
    int alb_eq = pstr_eq(alb_a, alb_b);
    int eff_eq = pstr_eq_allow_both_empty(eff_art_a, eff_art_b);
    return xfade_guard_album_id_eq(alb_eq, comp_a, comp_b, eff_eq);
}

static int is_consec_album_pair(const uint8_t *tr_a, const uint8_t *tr_b, const uint16_t *alb) {
    if (!xfade_guard_tr_meta_ok((uint32_t)tr_a) ||
        !xfade_guard_tr_meta_ok((uint32_t)tr_b) || !alb || alb[0] == 0u)
        return 0;
    uint16_t tn_a     = *(const uint16_t *)(tr_a + 0x80u);
    uint16_t tot_tn_a = *(const uint16_t *)(tr_a + 0x82u);
    uint16_t cd_a     = *(const uint16_t *)(tr_a + 0x84u);
    uint16_t tn_b     = *(const uint16_t *)(tr_b + 0x80u);
    uint16_t cd_b     = *(const uint16_t *)(tr_b + 0x84u);
    if (!xfade_guard_consec_track_disc(tn_a, tot_tn_a, cd_a, tn_b, cd_b))
        return 0;
    if (!tr_copy_album_checked(tr_a, g_loud_tmp_str) || !pstr_eq(g_loud_tmp_str, alb))
        return 0;
    if (!tr_copy_album_checked(tr_b, g_loud_tmp_str))
        return 0;
    uint32_t comp_a = ((*(const uint8_t *)(tr_a + 0x15u)) >> 1) & 1u;
    uint32_t comp_b = ((*(const uint8_t *)(tr_b + 0x15u)) >> 1) & 1u;
    if (!tr_copy_eff_artist_checked(tr_a, g_alb_pair_a) ||
        !tr_copy_eff_artist_checked(tr_b, g_alb_pair_b))
        return 0;
    return same_album_tuple(alb, g_alb_pair_a, comp_a, g_loud_tmp_str, g_alb_pair_b, comp_b);
}
#endif /* PATCH_LOUDNESS || PATCH_CROSSFADE */

#ifdef PATCH_LOUDNESS
/* Automatic Loudness: duration-weighted power-domain album average when playing in album order,
 * per-track mhit.soundcheck otherwise (gated by stock Settings > Sound Check On/Off @ prefs+0xb1e).
 */
typedef struct {
    uint32_t mode;         /* 0=off, 1=track, 2=album */
    uint32_t track_sc;
    uint32_t album_sc;
    uint32_t chosen_sc;
    uint32_t album_tracks;
    uint32_t q_idx;
    uint32_t q_cnt;
    uint32_t scan_us;
} loud_diag_t;

volatile loud_diag_t g_loud_diag; /* exported symbol for F7 52 live telemetry */

static uint8_t SNAPPY_INIT_ZERO g_loud_cache_valid;
static struct {
    uint32_t is_comp;
    uint32_t album_tracks;
    uint16_t sc_album;
    uint16_t alb[256];
    uint16_t art[256];
} g_loud_cache;

static uint16_t g_loud_cur_alb[256];
static uint16_t g_loud_cur_art[256];

/* Pure-ARM 64/64 -> 32 unsigned division (avoids libgcc __aeabi_uldivmod Thumb calls). */
static uint32_t udiv64_to_u32(uint64_t num, uint64_t den) {
    if (den == 0u)
        return 0u;
    uint64_t q = 0u, r = 0u;
    for (int i = 63; i >= 0; i--) {
        r = (r << 1) | ((num >> i) & 1u);
        if (r >= den) {
            r -= den;
            q |= (1ull << i);
        }
    }
    return (q > 0xffffffffull) ? 0xffffffffu : (uint32_t)q;
}

static int is_playing_album_order(const uint8_t *prefs, const uint8_t *tr, const uint16_t *alb) {
    /* Exact stock Preferences::GetShuffle (0x09edb0):
     * pdata[0x20] == 0 -> Off (0); else pdata[0x92] == 0 -> Songs (1), else Albums (2). */
    uint32_t shuf = 0u;
    if (is_sdram_ptr(prefs) && prefs[0x20u] != 0u)
        shuf = (prefs[0x92u] == 0u) ? 1u : 2u;
    g_loud_diag.q_idx = shuf;
    g_loud_diag.q_cnt = 0u;
    if (alb[0] == 0u || shuf == 1u) /* Shuffle = Songs -> always Track mode */
        return 0;
    if (shuf == 2u)                 /* Shuffle = Albums -> always Album mode */
        return 1;
    uint8_t *db = get_np_db();
    if (!db)
        return 0;
    uint32_t q_cnt = *(const uint32_t *)(db + 0xc90u);
    uint8_t **entries = *(uint8_t ***)(db + 0xc88u);
    g_loud_diag.q_cnt = q_cnt;
    if (q_cnt <= 1u || q_cnt > 100000u || !is_sdram_ptr(entries))
        return 0;
    uint32_t cur_i = q_cnt;
    for (uint32_t i = 0u; i < q_cnt; i++) {
        uint8_t *e = entries[i];
        if (is_sdram_ptr(e) && *(uint8_t **)(e + 0x20u) == tr) {
            cur_i = i;
            break;
        }
    }
    if (cur_i >= q_cnt)
        return 0;
    g_loud_diag.q_idx = cur_i;
    if (cur_i + 1u < q_cnt) {
        uint8_t *en = entries[cur_i + 1u];
        uint8_t *tn = is_sdram_ptr(en) ? *(uint8_t **)(en + 0x20u) : (uint8_t *)0;
        if (is_sdram_ptr(tn) && is_consec_album_pair(tr, tn, alb))
            return 1;
    }
    if (cur_i > 0u) {
        uint8_t *ep = entries[cur_i - 1u];
        uint8_t *tp = is_sdram_ptr(ep) ? *(uint8_t **)(ep + 0x20u) : (uint8_t *)0;
        if (is_sdram_ptr(tp) && is_consec_album_pair(tp, tr, alb))
            return 1;
    }
    return 0;
}

static uint16_t compute_album_sc(const uint8_t *tr, uint16_t fallback_sc) {
    if (!xfade_guard_tr_meta_ok((uint32_t)tr))
        return fallback_sc;
    uint32_t is_comp = ((*(const uint8_t *)(tr + 0x15u)) >> 1) & 1u;
    if (!tr_copy_eff_artist_checked(tr, g_loud_cur_art))
        return fallback_sc;
    if (g_loud_cache_valid &&
        same_album_tuple(g_loud_cache.alb, g_loud_cache.art, g_loud_cache.is_comp,
                         g_loud_cur_alb, g_loud_cur_art, is_comp)) {
        g_loud_diag.album_tracks = g_loud_cache.album_tracks;
        g_loud_diag.scan_us = 0u;
        return g_loud_cache.sc_album;
    }
    uint32_t t0 = USEC_TIMER;
    uint8_t *db = get_np_db();
    if (!db)
        return fallback_sc;
    /* Prefer active browse/album list (db+0xc88/0xc90, O(album_tracks)); fall back to master DB (db+0xc58/0xc5c). */
    uint32_t cnt = *(const uint32_t *)(db + 0xc90u);
    uint8_t **entries = *(uint8_t ***)(db + 0xc88u);
    if (cnt == 0u || !is_sdram_ptr(entries)) {
        cnt = *(const uint32_t *)(db + 0xc5cu);
        if (cnt == 0u)
            cnt = STOCK_DB_TRACK_CNT(db);
        entries = *(uint8_t ***)(db + 0xc58u);
    }
    if (cnt == 0u || cnt > 100000u || !xfade_guard_sdram_span_ok((uint32_t)entries, cnt * 4u, 3u))
        return fallback_sc;

    uint64_t sum_num = 0u, sum_den = 0u;
    uint32_t matched = 0u;
    for (uint32_t i = 0u; i < cnt; i++) {
        uint8_t *e = entries[i];
        if (!xfade_guard_sdram_span_ok((uint32_t)e, XFADE_QITEM_MIN_EXTENT, 3u))
            continue;
        uint8_t *t = *(uint8_t **)(e + 0x20u);
        if (!xfade_guard_tr_meta_ok((uint32_t)t))
            continue;
        uint16_t sc = *(const uint16_t *)(t + 0x7eu);
        if (sc == 0u || sc == 0xffffu)
            continue;
        if (!tr_copy_album_checked(t, g_loud_tmp_str) ||
            !tr_copy_eff_artist_checked(t, g_alb_pair_a))
            continue;
        uint32_t t_comp = ((*(const uint8_t *)(t + 0x15u)) >> 1) & 1u;
        if (!same_album_tuple(g_loud_tmp_str, g_alb_pair_a, t_comp,
                              g_loud_cur_alb, g_loud_cur_art, is_comp))
            continue;
        uint32_t dur = *(const uint32_t *)(t + 0x58u);
        if (dur == 0u)
            dur = 1u;
        sum_num += (uint64_t)dur * (uint64_t)sc;
        sum_den += (uint64_t)dur;
        matched++;
    }
    g_loud_diag.scan_us = USEC_TIMER - t0;
    g_loud_diag.album_tracks = matched;
    if (sum_den == 0u)
        return fallback_sc;
    uint32_t avg = udiv64_to_u32(sum_num + (sum_den >> 1), sum_den);
    if (avg < 1u) avg = 1u;
    if (avg > 65534u) avg = 65534u;
    /* Populate 1-album cache */
    uint32_t alen = g_loud_cur_alb[0];
    if (alen > 255u) alen = 255u;
    for (uint32_t i = 0u; i <= alen; i++) g_loud_cache.alb[i] = g_loud_cur_alb[i];
    uint32_t rlen = g_loud_cur_art[0];
    if (rlen > 255u) rlen = 255u;
    for (uint32_t i = 0u; i <= rlen; i++) g_loud_cache.art[i] = g_loud_cur_art[i];
    g_loud_cache.is_comp = is_comp;
    g_loud_cache.album_tracks = matched;
    g_loud_cache.sc_album = (uint16_t)avg;
    g_loud_cache_valid = 1u;
    return (uint16_t)avg;
}

#ifdef PATCH_RING_PROBE
static void ring_probe_on_track_change(void);
#endif
#ifdef PATCH_CROSSFADE
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_ever_configured;
static int xfade_is_active(void);
static void xfade_on_track_open(uint8_t *player, void *tply);
#endif

static int __attribute__((naked)) call_stock_update_soundcheck(uint8_t *player, void *tply) {
    __asm__ volatile(
        "push {r4, r5, r6, lr}\n\t"
        "ldr  ip, [pc, #0]\n\t"
        "bx   ip\n\t"
        ".word 0x0010f42c\n\t"
    );
    (void)player; (void)tply;
}

/* Hook @ 0x10f428 (b hook_update_soundcheck, replaces stock Player::UpdateSoundCheck) */
int hook_update_soundcheck(uint8_t *player, void *tply) {
    if (!ui_is_up())
        return call_stock_update_soundcheck(player, tply);
#ifdef PATCH_RING_PROBE
    ring_probe_on_track_change();
#endif
#ifdef PATCH_CROSSFADE
    if (xfade_bss_ready()) {
        uint8_t *p = is_sdram_ptr(player) ? *(uint8_t **)player : (uint8_t *)0;
        if (xfade_guard_sdram_span_ok((uint32_t)p, XFADE_PDATA_MIN_EXTENT, 3u))
            g_xfade_pdata = p;
        else if (g_xfade_pdata == (uint8_t *)0)
            (void)xfade_resolve_pdata_thread();
        xfade_refresh_cpu_state();
        if (xfade_boot_enabled())
            xfade_on_track_open(player, tply);
    }
#endif
    if (!tply) {
        tply = STOCK_PLAYER_GET_TPLY(player);
        if (!tply)
            return 0;
    }
    if (!STOCK_TPLY_IS_VALID(tply))
        return 0;
    uint8_t *prefs = *(uint8_t **)player;
    if (!is_sdram_ptr(prefs) || *(const uint8_t *)(prefs + 0xb1eu) == 0u) {
        g_loud_diag.mode = 0u;
        STOCK_RESET_SC(tply);
        return 0;
    }
    uint8_t *cur_item = *(uint8_t **)(player + 0x2a4u);
    uint8_t *tr = xfade_guard_sdram_span_ok((uint32_t)cur_item, XFADE_QITEM_MIN_EXTENT, 3u)
                ? *(uint8_t **)(cur_item + 0x20u) : (uint8_t *)0;
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u))
        return 0;
    uint16_t track_sc = *(const uint16_t *)(tr + 0x7eu);
    uint16_t chosen_sc = track_sc;
    {
        g_loud_diag.track_sc = track_sc;
        if (tr_copy_album_checked(tr, g_loud_cur_alb) &&
            is_playing_album_order(prefs, tr, g_loud_cur_alb)) {
            chosen_sc = compute_album_sc(tr, track_sc);
            g_loud_diag.mode = 2u;
            g_loud_diag.album_sc = chosen_sc;
        } else {
            g_loud_diag.mode = 1u;
            g_loud_diag.album_sc = 0u;
        }
        g_loud_diag.chosen_sc = chosen_sc;
    }
    STOCK_APPLY_SC(tply, chosen_sc);
    *(uint16_t *)(player + 0x230u) = chosen_sc;
    return 0;
}
#endif /* PATCH_LOUDNESS */

#if defined(PATCH_HOLDSELECT) && defined(PATCH_RADIO)
/* Start Radio: build an on-device curated, artist-spaced 50-track station directly
 * from the live in-RAM TrackRecord linked list (tdat = *(sdb + 0xcf8), head = *(tdat + 0x20)).
 */
#define RADIO_STATION_LEN 50u
#define RADIO_POOL_MAX    200u
#define RADIO_GC_MAX      64u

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

volatile radio_diag_t g_radio_diag; /* exported symbol for F7 52 telemetry */

typedef struct {
    uint8_t *tr;
    uint8_t *entry;
    uint32_t artist_id;
    uint32_t album_id;
    uint32_t genre_id;
    int32_t  score;
    uint8_t  used;
    uint8_t  pad[3];
} radio_cand_t;

static struct {
    uint16_t pstr[256];
    uint32_t gc_id[RADIO_GC_MAX];
    uint16_t gc_fam[RADIO_GC_MAX];
    uint32_t gc_cnt;
    radio_cand_t pool[RADIO_POOL_MAX];
    uint8_t *out_tr[RADIO_STATION_LEN];
    uint32_t out_art[RADIO_STATION_LEN];
    uint32_t out_alb[RADIO_STATION_LEN];
    uint32_t out_gen[RADIO_STATION_LEN];
} g_rw;

static int radio_has_sub_ci(const uint16_t *s, uint32_t len, const char *needle) {
    uint32_t nlen = 0u;
    while (needle[nlen]) nlen++;
    if (nlen == 0u || len < nlen) return 0;
    for (uint32_t i = 0u; i + nlen <= len; i++) {
        uint32_t j = 0u;
        for (; j < nlen; j++) {
            uint16_t c = s[i + j];
            if (c >= 'A' && c <= 'Z') c = (uint16_t)(c + 32u);
            if (c != (uint16_t)(uint8_t)needle[j]) break;
        }
        if (j == nlen) return 1;
    }
    return 0;
}

static uint16_t classify_genre_pstr(const uint16_t *pstr) {
    uint32_t len = pstr[0];
    if (len == 0u || len > 255u) return 0u;
    const uint16_t *s = pstr + 1;
    if (radio_has_sub_ci(s, len, "rock") || radio_has_sub_ci(s, len, "alt") ||
        radio_has_sub_ci(s, len, "indie") || radio_has_sub_ci(s, len, "punk") ||
        radio_has_sub_ci(s, len, "grunge") || radio_has_sub_ci(s, len, "garage") ||
        radio_has_sub_ci(s, len, "post")) return 1u;
    if (radio_has_sub_ci(s, len, "metal") || radio_has_sub_ci(s, len, "hardcore")) return 2u;
    if (radio_has_sub_ci(s, len, "elec") || radio_has_sub_ci(s, len, "dance") ||
        radio_has_sub_ci(s, len, "house") || radio_has_sub_ci(s, len, "techno") ||
        radio_has_sub_ci(s, len, "synth") || radio_has_sub_ci(s, len, "ambient") ||
        radio_has_sub_ci(s, len, "edm") || radio_has_sub_ci(s, len, "trance")) return 3u;
    if (radio_has_sub_ci(s, len, "hip") || radio_has_sub_ci(s, len, "rap") ||
        radio_has_sub_ci(s, len, "trap")) return 4u;
    if (radio_has_sub_ci(s, len, "r&b") || radio_has_sub_ci(s, len, "soul") ||
        radio_has_sub_ci(s, len, "funk") || radio_has_sub_ci(s, len, "motown")) return 5u;
    if (radio_has_sub_ci(s, len, "pop") || radio_has_sub_ci(s, len, "disco")) return 6u;
    if (radio_has_sub_ci(s, len, "jazz") || radio_has_sub_ci(s, len, "blues") ||
        radio_has_sub_ci(s, len, "swing")) return 7u;
    if (radio_has_sub_ci(s, len, "folk") || radio_has_sub_ci(s, len, "country") ||
        radio_has_sub_ci(s, len, "americana") || radio_has_sub_ci(s, len, "singer")) return 8u;
    if (radio_has_sub_ci(s, len, "class") || radio_has_sub_ci(s, len, "soundtrack") ||
        radio_has_sub_ci(s, len, "score") || radio_has_sub_ci(s, len, "orchestr")) return 9u;
    if (radio_has_sub_ci(s, len, "reggae") || radio_has_sub_ci(s, len, "ska") ||
        radio_has_sub_ci(s, len, "dub") || radio_has_sub_ci(s, len, "latin")) return 10u;
    return 0u;
}

static uint16_t get_genre_family_cached(const uint8_t *tr, uint32_t genre_id) {
    if (genre_id == 0u) return 0u;
    for (uint32_t i = 0u; i < g_rw.gc_cnt; i++) {
        if (g_rw.gc_id[i] == genre_id)
            return g_rw.gc_fam[i];
    }
    g_rw.pstr[0] = 0u;
    STOCK_TR_COPY_GENRE(tr, g_rw.pstr);
    uint16_t fam = classify_genre_pstr(g_rw.pstr);
    if (g_rw.gc_cnt < RADIO_GC_MAX) {
        g_rw.gc_id[g_rw.gc_cnt] = genre_id;
        g_rw.gc_fam[g_rw.gc_cnt] = fam;
        g_rw.gc_cnt++;
    }
    return fam;
}

/* A track's live entry whose playlist belongs to the new queue's library. */
static uint8_t *radio_live_entry(const uint8_t *tr, const uint8_t *queue) {
    uint32_t lib = *(const uint32_t *)(queue + 0x0cu);
    uint8_t *e = *(uint8_t *const *)(tr + 0x24u);
    for (uint32_t n = 0u; n < 256u && is_sdram_ptr(e); n++) {
        const uint8_t *owner = *(const uint8_t *const *)e;
        if (is_sdram_ptr(owner) && owner != queue &&
            *(const uint8_t *const *)(e + 0x20u) == tr &&
            *(const uint32_t *)(owner + 0x0cu) == lib)
            return e;
        e = *(uint8_t **)(e + 0x28u);
    }
    return (uint8_t *)0;
}

static void __attribute__((noinline)) start_radio_from_tr(uint8_t *seed_tr) {
    uint32_t t0 = USEC_TIMER;
    g_radio_diag.magic = 0x52414431u;
    g_radio_diag.total_scanned = 0u;
    g_radio_diag.eligible = 0u;
    g_radio_diag.queue_len = 0u;
    g_radio_diag.uniq_artists = 0u;
    g_radio_diag.b2b_artists = 0u;
    g_radio_diag.same_genre = 0u;
    g_radio_diag.elapsed_us = 0u;
    g_radio_diag.status = 1u;

    uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    uint8_t *db = get_np_db();
    if (!is_sdram_ptr(np) || !is_sdram_ptr(db) || !is_sdram_ptr(seed_tr))
        return;

    uint8_t *sdb = STOCK_DB_UNWRAP(db);
    if (!is_sdram_ptr(sdb)) {
        g_radio_diag.status = 2u;
        return;
    }
    uint8_t *tdat = *(uint8_t **)(sdb + 0xcf8u);
    if (!is_sdram_ptr(tdat)) {
        g_radio_diag.status = 2u;
        return;
    }
    uint8_t *head = *(uint8_t **)(tdat + 0x20u);
    if (!is_sdram_ptr(head)) {
        g_radio_diag.status = 2u;
        return;
    }
    uint8_t *seed_entry = *(uint8_t **)(seed_tr + 0x24u);
    if (!is_sdram_ptr(seed_entry) || !is_sdram_ptr(*(void **)seed_entry)) {
        g_radio_diag.status = 3u;
        return;
    }

    g_rw.gc_cnt = 0u;
    uint32_t seed_art = *(const uint32_t *)(seed_tr + 0x2cu);
    uint32_t seed_alb = *(const uint32_t *)(seed_tr + 0x34u);
    uint32_t seed_gen = *(const uint32_t *)(seed_tr + 0x40u);
    uint16_t seed_yr  = *(const uint16_t *)(seed_tr + 0x76u);
    uint16_t seed_gf  = get_genre_family_cached(seed_tr, seed_gen);

    uint32_t rng = t0 ^ ((uint32_t)seed_tr * 0x9e3779b1u) ^ 0xa5a55a5au;
    if (rng == 0u) rng = 1u;

    uint32_t scanned = 0u;
    uint32_t eligible = 0u;
    uint32_t pool_cnt = 0u;
    uint32_t min_idx = 0u;
    int32_t  min_score = 0x7fffffff;

    for (uint8_t *tr = head; is_sdram_ptr(tr) && scanned < 100000u; tr = *(uint8_t **)(tr + 0x04u)) {
        scanned++;
        if (tr == seed_tr)
            continue;
        /* Eligibility: music only, non-podcast, not skip-when-shuffling (tr+0x8b bits 0..1), duration > 0 */
        if ((*(const uint8_t *)(tr + 0x8bu) & 0x03u) != 0u)
            continue;
        uint16_t mtype = *(const uint16_t *)(tr + 0xb6u);
        if (mtype != 0u && (mtype & 1u) == 0u)
            continue;
        if (*(const uint32_t *)(tr + 0x58u) == 0u)
            continue;
        uint8_t *entry = *(uint8_t **)(tr + 0x24u);
        if (!is_sdram_ptr(entry) || !is_sdram_ptr(*(void **)entry))
            continue;

        eligible++;
        uint32_t art = *(const uint32_t *)(tr + 0x2cu);
        uint32_t alb = *(const uint32_t *)(tr + 0x34u);
        uint32_t gen = *(const uint32_t *)(tr + 0x40u);
        uint16_t yr  = *(const uint16_t *)(tr + 0x76u);
        uint8_t  rat = *(const uint8_t  *)(tr + 0x7au);
        uint32_t pc  = *(const uint32_t *)(tr + 0x8cu);
        uint32_t sc  = *(const uint32_t *)(tr + 0x9cu);

        int32_t score = 0;
        if (seed_gen != 0u && gen == seed_gen) {
            score += 120;
        } else if (seed_gf != 0u && gen != 0u) {
            if (get_genre_family_cached(tr, gen) == seed_gf)
                score += 80;
        }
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
            radio_cand_t *c = &g_rw.pool[pool_cnt];
            c->tr = tr; c->entry = entry;
            c->artist_id = art; c->album_id = alb; c->genre_id = gen;
            c->score = score; c->used = 0u;
            if (score < min_score) {
                min_score = score;
                min_idx = pool_cnt;
            }
            pool_cnt++;
        } else if (score > min_score) {
            radio_cand_t *c = &g_rw.pool[min_idx];
            c->tr = tr; c->entry = entry;
            c->artist_id = art; c->album_id = alb; c->genre_id = gen;
            c->score = score; c->used = 0u;
            min_score = 0x7fffffff;
            for (uint32_t j = 0u; j < RADIO_POOL_MAX; j++) {
                if (g_rw.pool[j].score < min_score) {
                    min_score = g_rw.pool[j].score;
                    min_idx = j;
                }
            }
        }
    }

    g_radio_diag.total_scanned = scanned;
    g_radio_diag.eligible = eligible;

    /* Greedy artist-spaced selection: slot 0 = seed_tr, slots 1..49 from pool */
    uint32_t out_cnt = 1u;
    g_rw.out_tr[0] = seed_tr;
    g_rw.out_art[0] = seed_art;
    g_rw.out_alb[0] = seed_alb;
    g_rw.out_gen[0] = seed_gen;

    uint32_t prev_art = seed_art;
    for (uint32_t slot = 1u; slot < RADIO_STATION_LEN && slot <= pool_cnt; slot++) {
        int32_t best_score = -0x7fffffff;
        int32_t best_idx = -1;
        /* Pass 0: no back-to-back artist, artist <= 2, album <= 2
         * Pass 1: no back-to-back artist only
         * Pass 2: any unused candidate
         */
        for (uint32_t pass = 0u; pass < 3u && best_idx < 0; pass++) {
            for (uint32_t j = 0u; j < pool_cnt; j++) {
                radio_cand_t *c = &g_rw.pool[j];
                if (c->used) continue;
                if (pass < 2u && prev_art != 0u && c->artist_id == prev_art)
                    continue;
                if (pass == 0u) {
                    uint32_t ac = 0u, bc = 0u;
                    for (uint32_t k = 0u; k < out_cnt; k++) {
                        if (c->artist_id != 0u && g_rw.out_art[k] == c->artist_id) ac++;
                        if (c->album_id != 0u && g_rw.out_alb[k] == c->album_id) bc++;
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
        radio_cand_t *chosen = &g_rw.pool[(uint32_t)best_idx];
        chosen->used = 1u;
        g_rw.out_tr[out_cnt] = chosen->tr;
        g_rw.out_art[out_cnt] = chosen->artist_id;
        g_rw.out_alb[out_cnt] = chosen->album_id;
        g_rw.out_gen[out_cnt] = chosen->genre_id;
        prev_art = chosen->artist_id;
        out_cnt++;
    }

    /* Install new PlayQueue into TrackMgr */
    uint8_t *tmgr = (uint8_t *)STOCK_GET_TRACK_MGR();
    uint8_t *pwrap = *(uint8_t **)(sdb + 0xca0u);
    uint8_t *player = is_sdram_ptr(pwrap) ? *(uint8_t **)(pwrap + 4u) : (uint8_t *)0;
    if (!is_sdram_ptr(tmgr) || !is_sdram_ptr(player)) {
        g_radio_diag.status = 4u;
        return;
    }

    int was_np = is_nowplaying_visible(np);
    STOCK_TMGR_CLEAR(tmgr);
    STOCK_MUTEX_LOCK(tmgr + 0x1cu);
    void *new_q = (void *)0;
    int qerr = STOCK_TMGR_NEW_Q(tmgr, sdb, &new_q);
    if (qerr != 0 || !is_sdram_ptr(new_q)) {
        STOCK_MUTEX_UNLOCK(tmgr + 0x1cu);
        g_radio_diag.status = 5u;
        return;
    }
    uint32_t appended = 0u;
    for (uint32_t i = 0u; i < out_cnt; i++) {
        /* tr+0x24 was the newest entry during selection, often one owned by
         * the queue STOCK_TMGR_CLEAR just freed. Resolve it again now. */
        uint8_t *e = radio_live_entry(g_rw.out_tr[i], (const uint8_t *)new_q);
        if (!e) continue;
        STOCK_PQ_APPEND(e, new_q, 0, 0);
        appended++;
    }
    *(void **)(tmgr + 0x04u) = new_q;
    *(uint8_t *)(tmgr + 0x18u) = 1u;
    STOCK_PQ_SET_SHUF(new_q, 0, 0);
    *(uint32_t *)(tmgr + 0x14u) = 0u;
    STOCK_MUTEX_UNLOCK(tmgr + 0x1cu);

    void *first_e = STOCK_TMGR_GET_ENTRY(tmgr, 0u);
    if (is_sdram_ptr(first_e)) {
        STOCK_PLAYER_BIND(player, first_e);
        STOCK_PLAYER_PLAY(player, first_e, 0x101u);
    }

    /* Compute diagnostics */
    uint32_t uniq = 0u, b2b = 0u, sg = 0u;
    for (uint32_t i = 0u; i < out_cnt; i++) {
        if (i > 0u && g_rw.out_art[i] != 0u && g_rw.out_art[i] == g_rw.out_art[i - 1u])
            b2b++;
        if (seed_gen != 0u && g_rw.out_gen[i] == seed_gen)
            sg++;
        int seen = 0;
        for (uint32_t k = 0u; k < i; k++) {
            if (g_rw.out_art[k] == g_rw.out_art[i]) { seen = 1; break; }
        }
        if (!seen) uniq++;
    }
    g_radio_diag.queue_len = appended;
    g_radio_diag.uniq_artists = uniq;
    g_radio_diag.b2b_artists = b2b;
    g_radio_diag.same_genre = sg;
    g_radio_diag.elapsed_us = USEC_TIMER - t0;
    g_radio_diag.status = 0u;

    /* Pop Options menu and refresh/slide to Now Playing */
    void *nav = STOCK_GET_NAV();
    if (is_sdram_ptr(nav))
        STOCK_NAV_POP(nav);
    if (was_np) {
        STOCK_NP_REFRESH(np);
    } else {
        void *target = *(void *volatile *)STOCK_NP_SLIDE_TARGET;
        if (is_sdram_ptr(target))
            STOCK_SLIDE_TO_NP(target, 0, 0);
    }
}
#endif /* PATCH_HOLDSELECT && PATCH_RADIO */

#ifdef PATCH_RING_PROBE
typedef struct {
    uint32_t magic;
    uint32_t chunk_cnt;
    uint32_t last_out_bytes;
    uint32_t track_changes;
    uint32_t sc_to_first_pcm_us;   /* wall time: UpdateSoundCheck -> first PCM chunk */
    uint32_t first_64_fill_us;     /* wall time: first 64 chunks after track start (unthrottled ring fill) */
    uint32_t max_inter_chunk_us;   /* max gap between consecutive TPCMQUEUE calls */
    uint32_t last_join_gap_us;     /* inter-chunk gap across natural track change */
    uint32_t last_sc_us;
    uint32_t last_chunk_us;
    uint32_t track_chunk_idx;
    uint32_t track_start_us;
    uint32_t prev_engine_pos;
    uint32_t seek_events;
} ring_diag_t;

volatile ring_diag_t SNAPPY_INIT_ZERO g_ring_diag;

static void ring_probe_on_track_change(void) {
    g_ring_diag.track_changes++;
    g_ring_diag.last_sc_us = USEC_TIMER;
    g_ring_diag.track_chunk_idx = 0u;
}

/* Passive measurement-only hook @ 0x23fd48 (replaces bl 0x24ab48 in TPCMQUEUE): crossfade Off */
int hook_ring_probe_pcm(void *engine, void *fmt, void *pcm_buf, uint32_t max_bytes) {
    if (!ui_is_up())
        return ((int (*)(void *, void *, void *, uint32_t))0x0024ab48u)(engine, fmt, pcm_buf, max_bytes);
    uint32_t t_pre = USEC_TIMER;
    int out_bytes = ((int (*)(void *, void *, void *, uint32_t))0x0024ab48u)(engine, fmt, pcm_buf, max_bytes);
    uint32_t t_post = USEC_TIMER;
    {
        g_ring_diag.magic = 0x52494e47u; /* 'RING' */
        g_ring_diag.chunk_cnt++;
        g_ring_diag.last_out_bytes = (uint32_t)out_bytes;
        if (g_ring_diag.last_chunk_us != 0u) {
            uint32_t dt = t_post - g_ring_diag.last_chunk_us;
            if (dt > g_ring_diag.max_inter_chunk_us && dt < 10000000u)
                g_ring_diag.max_inter_chunk_us = dt;
        }
        g_ring_diag.last_chunk_us = t_post;
        if (is_sdram_ptr(engine)) {
            uint32_t pos = *(const uint32_t *)((const uint8_t *)engine + 0x2de8u);
            if (g_ring_diag.prev_engine_pos != 0u) {
                uint32_t diff = (pos > g_ring_diag.prev_engine_pos)
                              ? (pos - g_ring_diag.prev_engine_pos)
                              : (g_ring_diag.prev_engine_pos - pos);
                if (diff > 16384u)
                    g_ring_diag.seek_events++;
            }
            g_ring_diag.prev_engine_pos = pos;
        }
        if (g_ring_diag.track_chunk_idx == 0u) {
            g_ring_diag.track_start_us = t_pre;
            if (g_ring_diag.last_sc_us != 0u) {
                g_ring_diag.sc_to_first_pcm_us = t_post - g_ring_diag.last_sc_us;
                g_ring_diag.last_join_gap_us = t_post - g_ring_diag.last_sc_us;
            }
        }
        g_ring_diag.track_chunk_idx++;
        if (g_ring_diag.track_chunk_idx == 64u) {
            g_ring_diag.first_64_fill_us = t_post - g_ring_diag.track_start_us;
        }
    }
    return out_bytes;
}
#endif /* PATCH_RING_PROBE */

#ifdef PATCH_CROSSFADE
#define XFADE_MAX_BYTES   XFADE_MAX_TAIL_BYTES
#define XFADE_IDLE        XFADE_STATE_IDLE
#define XFADE_CAPTURING   XFADE_STATE_CAPTURING
#define XFADE_MIXING      XFADE_STATE_MIXING
#define XFADE_FLUSHING    XFADE_STATE_FLUSHING
#define PCMQ_BIG_BYTES    0x00140000u /* 1,310,720 B = 64 * 20,480 B non-overlapping slots */
#define XFADE_SW_SLOT_TAG 0x40000000u /* software-captured slot bit in [slot+0x14] */



typedef struct {
    uint32_t gen;
    uint8_t *tr;
    uint8_t *expected_b_tr;
    uint32_t dur_ms;
    uint32_t samplecount;     /* exact decoded valid samples from mhit+0xbc (tr+0xf8) if >0 */
    uint32_t pregap;          /* encoder pregap samples from mhit+0xb8 (tr+0xec) */
    uint32_t b_dur_ms;        /* predicted Track B duration (ms) */
    uint32_t b_samplecount;   /* predicted Track B exact valid samples (tr+0xf8) if >0 */
    uint32_t rem_slots;       /* unacquired state-8 slots latched at Audio EOF */
    uint32_t rem_bytes;       /* sum of [slot+8] valid_bytes latched at Audio EOF */
    uint8_t  sec;             /* 0, 2, 4, 6 */
    uint8_t  next_ok;         /* 1 if Track A -> Track B should crossfade */
    uint8_t  eof_latched;     /* 1 once Audio finished decoding this track */
    uint8_t  eoq;             /* 1 if second 0x24a9f0 fired (no next track in queue) */
    uint8_t  boundary_ramp;   /* Off: unrelated natural join needs a short de-click */
    uint8_t  pad[3];
} xfade_trk_meta_t;

volatile xfade_diag_t g_xfade_diag SNAPPY_INIT_ZERO_XFADE;
#ifdef PATCH_LIVE_FB
#define XFADE_SKIP(code) (g_xfade_diag.last_skip_code = (code))
#define XFADE_ATTEMPT() (g_xfade_diag.join_attempts++)
static uint16_t xfade_read_join_sense(uint8_t page) {
    if (!xfade_bss_ready()) return 0xc0ffu;
    return xfade_join_sense_page(page, &g_xfade_diag, g_xfade_session_disabled);
}
static void xfade_record_mix_done(void);
#else
#define XFADE_SKIP(code) ((void)0)
#define XFADE_ATTEMPT() ((void)0)
#define xfade_record_mix_done() ((void)0)
#endif

uint8_t *volatile g_xfade_pdata SNAPPY_INIT_ZERO_XFADE;
uint8_t *volatile g_xfade_cur_tr SNAPPY_INIT_ZERO_XFADE;

static uint8_t *g_pcmq_big_raw SNAPPY_INIT_ZERO_XFADE;
static uint32_t g_pcmq_stock_buf SNAPPY_INIT_ZERO_XFADE;
static uint8_t  SNAPPY_INIT_ZERO_XFADE g_pcmq_big_ok;
static uint8_t  SNAPPY_INIT_ZERO_XFADE g_xfade_session_disabled;
static uint8_t  SNAPPY_INIT_ZERO_XFADE g_xfade_ever_configured;
static xfade_stream_t SNAPPY_INIT_ZERO_XFADE g_xfade_stream;
#ifdef PATCH_LIVE_FB
static void xfade_record_mix_done(void) {
    /* Mixer resets its cursors on completion; called only after a valid mix. */
    if (g_xfade_stream.state == XFADE_IDLE) {
        g_xfade_diag.mixes_done++;
        XFADE_SKIP(1u);
    }
}
#endif
static xfade_trk_meta_t g_xfade_trk[4] __attribute__((section(".bss.cop_shared")));

static volatile uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_track_gen;
static uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_play_gen;
static uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_play_pos_smp;
static uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_prev_pos;
static uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_cap_gen;
static uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_cap_t0;
static uint32_t g_xfade_active_frames; /* CPU PCM owner; pauses consume no budget. */
static uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_cur_in_frames;
static uint32_t SNAPPY_INIT_ZERO_XFADE g_declick_remaining;
static volatile uint32_t SNAPPY_INIT_ZERO_XFADE g_xfade_disabled_gen;

static volatile uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_allow_cross_codec;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_cur_slot_valid;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_mode1_passthrough;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_suppress_dma;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_cur_is_first_b;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_cur_after_a_eof;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_cur_tail_pumped;
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_eoq_draining;
static uint16_t g_xfade_alb[256];

static uint32_t tr_read_samplecount_u32(const uint8_t *tr) {
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u))
        return 0u;
    uint32_t lo = *(const uint32_t *)(tr + 0xf8u);
    uint32_t hi = *(const uint32_t *)(tr + 0xfcu);
    return (hi == 0u) ? lo : 0xffffffffu;
}

static uint8_t *xfade_resolve_pdata_thread(void) {
    uint8_t *pdata = g_xfade_pdata;
    if (xfade_guard_sdram_span_ok((uint32_t)pdata, XFADE_PDATA_MIN_EXTENT, 3u))
        goto prefs_ready;
    uint8_t *smgr = (uint8_t *)STOCK_GET_SETTINGS();
    if (!xfade_guard_sdram_span_ok((uint32_t)smgr, 0x9cu, 3u))
        return (uint8_t *)0;
    uint8_t *prefs = *(uint8_t **)(smgr + 0x98u);
    if (!xfade_guard_sdram_span_ok((uint32_t)prefs, 0xca4u, 3u))
        return (uint8_t *)0;
    pdata = *(uint8_t **)(prefs + 0xca0u);
    if (!xfade_guard_sdram_span_ok((uint32_t)pdata, XFADE_PDATA_MIN_EXTENT, 3u))
        return (uint8_t *)0;
prefs_ready:;
    uint8_t migrated = snappy_crossfade_migrate(pdata[0xb57u]);
    if (migrated != pdata[0xb57u]) {
        pdata[0xb57u] = migrated;
        ((void (*)(void *))0x000a983cu)(pdata); /* PrefsData::MarkDirty */
    }
    g_xfade_pdata = pdata;
    return pdata;
}

static int __attribute__((noinline)) xfade_bss_ready(void) {
    if (!ui_is_up())
        return 0;
    return (g_boot_latch.bss_cleared != 0u) ? 1 : 0;
}

static int __attribute__((noinline)) xfade_boot_enabled(void) {
    if (!ui_is_up())
        return 0;
    /* CPU validates the CLKBLK cookie before publishing mode. COP reads only
     * uncached commit fields; UNTRIED/INFLIGHT/ABORTED always select stock. */
    return g_boot_latch.bss_cleared != 0u &&
        g_boot_latch.xfade_disabled == 0u &&
        g_boot_latch.xfade_init_state == FAILSAFE_XFADE_INIT_COMMITTED;
}

static int __attribute__((noinline)) xfade_is_active_post_commit(void) {
    if (!xfade_boot_enabled())
        return 0;
    uint32_t mode = g_xfade_diag.mode;
    return xfade_guard_runtime_enabled(1, mode, g_xfade_session_disabled);
}

static int __attribute__((noinline)) xfade_is_active(void) {
    if (!ui_is_up())
        return 0;
    return xfade_is_active_post_commit();
}

static uint32_t get_crossfade_mode(void) {
    uint8_t *pdata = xfade_resolve_pdata_thread();
    return xfade_guard_mode_from_pdata((uint32_t)pdata);
}

static uint32_t __attribute__((noinline)) call_stock_np_position(uint8_t *np) {
    if (np[0x4f6u])
        return *(const uint32_t *)(np + 0x4f8u);
    return STOCK_PLAYER_POSITION(*(void **)(np + 0x1cu));
}

static uint32_t np_position_ui(uint8_t *np, uint32_t stock) {
    if (!xfade_is_active()) {
        g_np_time.track = 0u;
        g_np_time.position = stock;
        return stock;
    }
    const uint8_t *tr = *(const uint8_t **)(np + 0x2cu);
    const uint8_t *player = *(const uint8_t **)(np + 0x1cu);
    const uint8_t *holder = xfade_guard_sdram_span_ok((uint32_t)player, 0xca4u, 3u)
        ? *(const uint8_t **)(player + 0xca0u) : (const uint8_t *)0;
    const uint8_t *state = xfade_guard_sdram_span_ok((uint32_t)holder, 8u, 3u)
        ? *(const uint8_t **)(holder + 4u) : (const uint8_t *)0;
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, 0x5cu, 3u) ||
        !xfade_guard_sdram_span_ok((uint32_t)state, 0x2a00u, 3u)) {
        g_np_time.track = 0u;
        return stock;
    }
    uint32_t gen = g_xfade_play_gen;
    const xfade_trk_meta_t *current = &g_xfade_trk[gen & 3u];
    const xfade_trk_meta_t *previous = &g_xfade_trk[(gen - 1u) & 3u];
    int repeated_record = gen > 1u && current->gen == gen &&
        previous->gen == gen - 1u && current->tr == tr && previous->tr == tr;
    snappy_np_time_note_generation(&g_np_time, gen, repeated_record);
    /* Same state selection as stock Player::GetState (0x9ba00), without
     * calling its update routine or touching the decoder/DMA counters. */
    uint32_t play_state = *(const uint32_t *)(state +
        (state[0x29f0u] ? 0x29f4u : 0x2768u));
    uint32_t phase = g_xfade_stream.state;
    return snappy_np_time_step(&g_np_time, (uint32_t)tr,
        *(const uint32_t *)(tr + 0x58u), stock, USEC_TIMER,
        play_state == 1u, phase == XFADE_CAPTURING || phase == XFADE_MIXING,
        np[0x4f6u] != 0u);
}

/* NP owns these getters. The stock player position remains unchanged for
 * audio, queue advancement, other views and all pre-UI callers. */
uint32_t hook_np_position(uint8_t *np) {
    if (!ui_is_up())
        return call_stock_np_position(np);
    return np_position_ui(np, call_stock_np_position(np));
}

uint32_t hook_np_play_position(uint8_t *np) {
    if (!ui_is_up())
        return STOCK_PLAYER_POSITION(*(void **)(np + 0x1cu));
    uint32_t stock = STOCK_PLAYER_POSITION(*(void **)(np + 0x1cu));
    return np_position_ui(np, stock);
}

/* Keep pause/resume timestamps current while a menu or artwork covers NP.
 * The getter itself is just stock reads plus the bounded UI clock. */
static void np_time_sync_ui(void) {
    if (g_np_time.track == 0u)
        return;
    uint8_t *np = *(uint8_t *volatile *)NP_SINGLETON_ADDR;
    if (!xfade_guard_sdram_span_ok((uint32_t)np, 0x30u, 3u))
        return;
    uint8_t *player = *(uint8_t **)(np + 0x1cu);
    if (!xfade_guard_sdram_span_ok((uint32_t)player, 0xca4u, 3u))
        return;
    uint8_t *holder = *(uint8_t **)(player + 0xca0u);
    if (!xfade_guard_sdram_span_ok((uint32_t)holder, 8u, 3u))
        return;
    uint8_t *state = *(uint8_t **)(holder + 4u);
    if (!xfade_guard_sdram_span_ok((uint32_t)state, 0x2a00u, 3u))
        return;
    (void)np_position_ui(np, STOCK_PLAYER_POSITION(player));
}

/* UI thread retains the existing cookie validation and publishes the existing
 * mode word through the uncached alias; no COP Settings/CLKBLK traversal. */
static void xfade_refresh_cpu_state(void) {
    if (failsafe_xfade_boot_enabled_base(
            *(const volatile uint32_t *)STOCK_UI_READY_500_ADDR,
            &g_boot_latch, (const uint8_t *)XFADE_SDRAM_DATA_MIN))
        g_xfade_diag.mode = get_crossfade_mode();
}

static inline void xfade_restore_cross_codec_flag(void) {
    uint8_t *fb = (uint8_t *)0x14937338u;
    if (fb[0u] == 1u && fb[1u] == 3u)
        fb[1u] = 2u;
    g_xfade_allow_cross_codec = 0u;
}

static inline void xfade_abort_now(void) {
    g_declick_remaining = 0u;
    if (g_xfade_stream.state != XFADE_IDLE || g_xfade_stream.ring_filled != 0u) {
        xfade_stream_reset(&g_xfade_stream);
        g_xfade_diag.state = XFADE_IDLE;
        g_xfade_diag.aborts++;
    }
    g_xfade_suppress_dma = 0u;
    g_xfade_cur_tail_pumped = 0u;
    g_xfade_eoq_draining = 0u;
    xfade_restore_cross_codec_flag();
}

#ifdef TRANSITION_TRACE
/* Only on validation failure: no allocation, I/O, stock calls or unsafe reads.
 * Preserve the first snapshot for each reason; later hits only increment count.
 * Runs before the validating caller releases its IRQ/FIQ exclusion. */
static void __attribute__((noinline)) xfade_failure_observe(uint32_t reason,
        uint32_t pcmq, uint32_t site) {
    if (!ui_is_up() || transition_trace.magic!=TRANSITION_MAGIC || reason>=32u) return;
    uint32_t ps,tmp;
    __asm__ volatile("mrs %0,cpsr\n\torr %1,%0,#0xc0\n\tmsr cpsr_c,%1"
                     : "=r"(ps),"=r"(tmp) :: "memory");
    if (pcmq) transition_trace.last_pcmq=pcmq;
    else pcmq=transition_trace.last_pcmq;
    uint32_t core=(*(volatile uint8_t *)0x60000000u==0xaau)?1u:0u;
    volatile uint32_t *w=transition_trace.failures[core*32u+reason];
    if (w[0]) { ++w[0]; __asm__ volatile("msr cpsr_c,%0"::"r"(ps):"memory"); return; }
    w[1]=site; w[2]=(uint32_t)__builtin_return_address(0); w[3]=USEC_TIMER;
    w[4]=pcmq;
    if (xfade_guard_sdram_span_ok(pcmq,XFADE_PCMQ_EXTENT,3u)) {
        const volatile uint32_t *q=(const volatile uint32_t *)pcmq;
        w[5]=q[7]; w[6]=q[13]; w[7]=q[1]; w[8]=q[4]; w[9]=q[12];
        if (w[7]<64u && xfade_guard_sdram_span_ok(w[9],64u*28u,3u)) {
            const volatile uint32_t *slot=(const volatile uint32_t *)(w[9]+w[7]*28u);
            for(uint32_t j=0;j<7u;j++) w[10+j]=slot[j];
        }
    }
    w[17]=g_xfade_track_gen; w[18]=g_xfade_play_gen;
    xfade_trk_meta_t *m=&g_xfade_trk[g_xfade_play_gen&3u];
    w[19]=((uint32_t)m->eof_latched<<16)|((uint32_t)m->next_ok<<8)|m->eoq;
    w[20]=g_xfade_stream.ring_filled; w[21]=g_xfade_stream.state;
    w[22]=g_xfade_disabled_gen; w[23]=transition_trace.eof_gen;
    __asm__ volatile("" ::: "memory"); w[0]=1u;
    __asm__ volatile("msr cpsr_c,%0"::"r"(ps):"memory");
}
#endif

static void xfade_fallback_flush(uint32_t reason) {
    uint32_t cpsr = xfade_irq_save();
    XFADE_SKIP(reason);
    /* Retain the FIFO: deleting banked A audio can leave the stock consumer
     * with neither DMA nor an EOF to advance it. Flush through normal slots,
     * and let the existing EOF tail pump drain the final buffered bytes. */
    xfade_stream_begin_flush(&g_xfade_stream);
    g_xfade_diag.state = g_xfade_stream.state;
    g_xfade_suppress_dma = 0u;
    g_xfade_cur_tail_pumped = 0u;
    xfade_restore_cross_codec_flag();
    uint32_t pgen = (g_xfade_play_gen != 0u) ? g_xfade_play_gen : g_xfade_track_gen;
    if (pgen != 0u) {
        g_xfade_disabled_gen = pgen;
        g_xfade_trk[pgen & 3u].next_ok = 0u;
    }
    g_xfade_diag.next_ok = 0u;
    xfade_irq_restore(cpsr);
}

/* Same nonblocking event publication as stock slot retirement 0x732998.
 * b1 wakes the decoder waiting for PCMQueue space. Thread callers release
 * their short IRQ exclusion before this call; ISR callers match stock DMA. */
static void xfade_notify_pcm_space(void) {
    ((void (*)(uint32_t))0x000a6028u)(0xb1u);
}

static void xfade_reclaim_fail_safe(void *pcmq) {
    uint32_t cpsr = xfade_irq_save();
    g_xfade_diag.reclaim_fails++;
    xfade_irq_restore(cpsr);
    xfade_fallback_flush(18u);
    /* Flushing alone cannot release a damaged software-only head. Return our
     * token with bounded per-slot exclusion; never clear a native owner. */
    uint32_t berr = 0u;
    (void)xfade_guard_release_sw_owned((uint32_t)pcmq, xfade_irq_save,
        xfade_irq_restore, &berr, xfade_notify_pcm_space);
    if (berr) g_xfade_diag.bounds_errors += berr;
}

static inline int xfade_reclaim_sw_thread(void *pcmq) {
#ifdef TRANSITION_TRACE
    transition_trace.last_pcmq=(uint32_t)pcmq;
#endif
    uint32_t berr = 0u;
    int ok = xfade_guard_reclaim_sw_bounded((uint32_t)pcmq, xfade_irq_save, xfade_irq_restore, &berr, xfade_notify_pcm_space);
    if (berr != 0u)
        g_xfade_diag.bounds_errors += berr;
    return ok;
}

static inline int xfade_reclaim_sw_isr(void *pcmq) {
#ifdef TRANSITION_TRACE
    transition_trace.last_pcmq=(uint32_t)pcmq;
#endif
    uint32_t berr = 0u;
    int ok = xfade_guard_reclaim_sw_bounded((uint32_t)pcmq,
                                            (xfade_lock_fn_t)0, (xfade_unlock_fn_t)0, &berr, xfade_notify_pcm_space);
    if (berr != 0u)
        g_xfade_diag.bounds_errors += berr;
    return ok;
}

/* Hook @ 0x23f918 inside TPCMQueue::Init (replaces bl 0x1c713c):
 * Strictly inert wrapper around stock PCMQueue::Init (0x1c713c): performs zero heap
 * allocations and touches zero globals before UI-up. Dedicated 1.25 MB PCMQueue buffer
 * is allocated lazily on track configure only after xfade_is_active() becomes true.
 */
int hook_pcmq_init(uint8_t *pcmq, uint32_t sz1, uint32_t sz2) {
    return ((int (*)(uint8_t *, uint32_t, uint32_t))0x001c713cu)(pcmq, sz1, sz2);
}

/* Hook @ 0x1c6e28 inside PCMQueue::Configure (replaces lsl r1, r7, #4):
 * Uses exact stock 16 slots before UI-up or when Crossfade is Off/disabled, and 64
 * non-overlapping 20,480 B slots when xfade_is_active() && mode != 0 && g_pcmq_big_ok.
 */
uint32_t hook_pcmq_set_slots(uint32_t buf_size, uint32_t chunk_size, uint8_t *pcmq) {
    if (!ui_is_up() || !xfade_bss_ready()) {
        *(uint32_t *)(pcmq + 0x1cu) = 16u;
        *(uint32_t *)(pcmq + 0x28u) = chunk_size << 4;
        return buf_size >> 4;
    }
    int active = xfade_is_active();
    if (!active && g_xfade_ever_configured == 0u) {
        *(uint32_t *)(pcmq + 0x1cu) = 16u;
        *(uint32_t *)(pcmq + 0x28u) = chunk_size << 4;
        return buf_size >> 4;
    }
    uint32_t mode = active ? g_xfade_diag.mode : 0u;
    uint32_t slots = 16u;
    uint32_t total_bytes = 0u;
    uint32_t stride = xfade_guard_calc_slots(active, mode, g_pcmq_big_ok,
                                             buf_size, chunk_size, &slots, &total_bytes);
    uint32_t use_64 = (slots == 64u) ? 1u : 0u;
    if (active && mode && !use_64) XFADE_SKIP(12u);
    *(uint32_t *)(pcmq + 0x1cu) = slots;
    *(uint32_t *)(pcmq + 0x28u) = total_bytes;
    if (active || g_xfade_ever_configured != 0u) {
        g_xfade_ever_configured = 1u;
        uint32_t cpsr = xfade_irq_save();
        uint32_t gen = g_xfade_track_gen;
        if (g_xfade_stream.state != XFADE_IDLE && gen > g_xfade_play_gen)
            do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
        xfade_stream_reset(&g_xfade_stream);
        g_xfade_suppress_dma = 0u;
        g_xfade_cur_tail_pumped = 0u;
        g_xfade_eoq_draining = 0u;
        xfade_restore_cross_codec_flag();
        g_xfade_play_gen = gen;
        g_xfade_play_pos_smp = 0u;
        g_xfade_prev_pos = 0u;
        xfade_trk_meta_t *m = &g_xfade_trk[gen & 3u];
        if (gen != 0u && m->gen == gen) {
            m->rem_slots = 0u;
            m->rem_bytes = 0u;
            m->eof_latched = 0u;
            m->eoq = 0u;
            if (use_64 != 0u && m->expected_b_tr != (uint8_t *)0 &&
                (g_xfade_disabled_gen == 0u || gen != g_xfade_disabled_gen)) {
                m->next_ok = 1u;
                g_xfade_diag.next_ok = 1u;
            } else {
                m->next_ok = 0u;
                g_xfade_diag.next_ok = 0u;
            }
        }
        xfade_irq_restore(cpsr);
        if (!active && g_pcmq_big_ok == 0u)
            g_xfade_ever_configured = 0u;
        g_xfade_diag.magic = 0x58464144u; /* 'XFAD' */
        g_xfade_diag.mode = mode;
        g_xfade_diag.active_slots = slots;
        g_xfade_diag.state = XFADE_IDLE;
    }
    return stride;
}

/* Hook @ 0x1d6030 inside I2S completion callback (replaces bl 0x8454c):
 * Reclaims the completed hardware DMA slot and immediately frees any contiguous
 * software-captured tail slots (XFADE_SW_SLOT_TAG) behind it in strict FIFO order.
 */
int hook_xfade_dma_reclaim(void *pcmq, uint32_t mask, uint32_t mode) {
    int rc = ((int (*)(void *, uint32_t, uint32_t))0x0008454cu)(pcmq, mask, mode);
    TRANSITION(13u,pcmq,mask,mode,rc);
    if ((xfade_is_active() || (xfade_bss_ready() && g_pcmq_big_ok != 0u)) &&
        g_pcmq_big_ok != 0u && mode == 1u && is_sdram_ptr(pcmq)) {
        if (!xfade_reclaim_sw_isr(pcmq)) {
            XFADE_GUARD_FAILURE(24u,(uint32_t)pcmq); xfade_reclaim_fail_safe(pcmq);
            }
    }
    return rc;
}

/* Hook @ 0x24a9fc inside Audio::OnTrackDecodeEnd (replaces bl 0x24b440):
 * Latches the exact count and byte total of unacquired Track A slots still in PCMQueue
 * right before 0x24b544 resets *(engine+0x2de8) = 0, and detects true EOQ on a 2nd call.
 */
void hook_xfade_audio_eof(void *engine, uint32_t new_state) {
    TRANSITION(24u,engine,new_state,0u,0u);
    ((void (*)(void *, uint32_t))0x0024b440u)(engine, new_state);
    if (!xfade_boot_enabled())
        return;
    if (!xfade_guard_sdram_span_ok((uint32_t)engine, XFADE_ENGINE_MIN_EXTENT, 3u)) {
        if (engine != (void *)0)
            do { XFADE_GUARD_FAILURE(10u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
        return;
    }
    uint32_t cpsr = xfade_irq_save();
    uint32_t gen = g_xfade_track_gen;
    uint8_t *tpcmq = *(uint8_t **)((uint8_t *)engine + 0x2e5cu);
    int tpcmq_ok = xfade_guard_sdram_span_ok((uint32_t)tpcmq, XFADE_TPCMQUEUE_MIN_EXTENT, 3u);
    xfade_trk_meta_t *m = &g_xfade_trk[gen & 3u];
    if (gen != 0u && m->gen == gen) {
        if (!m->eof_latched) {
            uint32_t rem_slots = 0u;
            uint32_t rem_bytes = 0u;
            int desc_ok = 0;
            if (tpcmq_ok) {
                uint8_t *pcmq = *(uint8_t **)(tpcmq + 0x5cu);
                uint32_t sbase_addr = 0u, nslots = 0u, idx = 0u;
                if (xfade_guard_pcmq_desc_ok((uint32_t)pcmq, &sbase_addr, &nslots, &idx)) {
                    desc_ok = 1;
                    const uint8_t *sbase = (const uint8_t *)sbase_addr;
                    if (sbase[idx * 28u + 16u] == 5u) {
                        idx++;
                        if (idx >= nslots) idx = 0u;
                    }
                    for (uint32_t k = 0u; k < nslots; k++) {
                        const uint8_t *sl = sbase + idx * 28u;
                        if (sl[16u] != 8u)
                            break;
                        rem_slots++;
                        rem_bytes += *(const uint32_t *)(sl + 8u);
                        idx++;
                        if (idx >= nslots) idx = 0u;
                    }
                }
            }
            if (!desc_ok && (m->next_ok != 0u || g_xfade_stream.state != XFADE_IDLE)) {
                do { XFADE_GUARD_FAILURE(11u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
                m->next_ok = 0u;
                g_xfade_diag.next_ok = 0u;
                g_xfade_disabled_gen = gen;
            }
            m->rem_slots = rem_slots;
            m->rem_bytes = rem_bytes;
            m->eof_latched = 1u;
#ifdef TRANSITION_TRACE
            transition_trace.eof_gen=gen;
            if(g_xfade_stream.ring_filled && !rem_slots) transition_trace.pending_gen=gen;
#endif
            TRANSITION(22u,engine,gen,rem_slots,g_xfade_stream.ring_filled);
            g_xfade_allow_cross_codec =
                (desc_ok && (m->next_ok != 0u || g_xfade_stream.state != XFADE_IDLE)) ? 1u : 0u;
        } else {
            /* Second 0x24a9f0 on same gen: OpenNextTrack returned 0 (true EOQ) */
            m->eoq = 1u;
            xfade_restore_cross_codec_flag();
        }
    }
    stall_incident(1u,3u,(uint32_t)engine,((uint32_t)m->next_ok<<16)|((uint32_t)m->eof_latched<<8)|m->eoq);
    TRANSITION(25u,engine,gen,m->rem_slots,((uint32_t)m->next_ok<<16)|((uint32_t)m->eof_latched<<8)|m->eoq);
    xfade_irq_restore(cpsr);
}

/* Hook @ 0x24a280 inside Audio::PlayWithCodec (replaces bl 0x177e88):
 * Uses stock's built-in flag_base[1] == 3 seamless cross-codec state on eligible
 * crossfade joins so MP3 <-> AAC <-> ALAC transitions never call 0x2400a0 StopAndDrain
 * (+306.7 ms stall) or wipe PCMQueue when sample rates match (verified by stock @ 0x24a328).
 */
int hook_xfade_cross_codec(uint8_t *flag_base) {
    if (xfade_is_active() && g_xfade_allow_cross_codec != 0u &&
        (flag_base == (uint8_t *)0x14937338u || is_sdram_ptr(flag_base)) &&
        flag_base[0u] == 1u && flag_base[1u] == 2u) {
        flag_base[1u] = 3u;
        return 0;
    }
    return ((int (*)(uint8_t *))0x00177e88u)(flag_base);
}

/* Hook @ 0x24a774 (BL) & 0x24b530 (B) (wraps 0x23eefc TPCMQueue::SetFormatAndChunk):
 * Lazily installs (or restores stock 256 KB) PCMQueue buffer on idle reconfigure only
 * after UI-up & boot-counter arming, then restores flag_base[1] from 3 -> 2.
 */
int hook_xfade_set_chunk(uint8_t *tpcmq, uint32_t chunk_bytes) {
    if (!ui_is_up() || !xfade_bss_ready())
        return ((int (*)(uint8_t *, uint32_t))0x0023eefcu)(tpcmq, chunk_bytes);
    int active = xfade_is_active();
    if (!active && g_xfade_ever_configured == 0u)
        return ((int (*)(uint8_t *, uint32_t))0x0023eefcu)(tpcmq, chunk_bytes);
    if (xfade_guard_sdram_span_ok((uint32_t)tpcmq, XFADE_TPCMQUEUE_MIN_EXTENT, 3u)) {
        uint8_t *pcmq = *(uint8_t **)(tpcmq + 0x5cu);
        if (xfade_guard_sdram_span_ok((uint32_t)pcmq, XFADE_PCMQ_EXTENT, 3u)) {
            uint32_t mode = active ? g_xfade_diag.mode : 0u;
            int want_big = (active && mode != 0u) ? 1 : 0;
            uint8_t pcmq_st = pcmq[0x24u];
            uint8_t reconfig = *(const volatile uint8_t *)0x14937339u;
            uint32_t alloc_err = g_xfade_diag.alloc_errors;
            if (want_big && pcmq_st == 3u && reconfig == 1u &&
                g_pcmq_big_raw == (uint8_t *)0 && g_xfade_diag.alloc_event == 0u)
                g_xfade_diag.alloc_event = 1u;
            int ok = xfade_guard_pcmq_sync_config((uint32_t)pcmq, pcmq_st, reconfig, want_big,
                                                  (uint32_t)g_pcmq_big_raw, &g_pcmq_stock_buf,
                                                  &g_pcmq_big_ok, &g_xfade_session_disabled,
                                                  &alloc_err);
            if (!ok && want_big && pcmq_st == 3u && reconfig == 1u) {
                if (g_xfade_session_disabled && g_xfade_diag.alloc_event == 0u)
                    g_xfade_diag.alloc_event = 2u;
                g_pcmq_big_raw = (uint8_t *)0;
            }
            do { g_xfade_diag.alloc_errors = alloc_err; if (g_xfade_session_disabled) XFADE_SKIP(19u); } while (0);
        }
    }
    int rc = ((int (*)(uint8_t *, uint32_t))0x0023eefcu)(tpcmq, chunk_bytes);
    if (active || g_xfade_allow_cross_codec != 0u)
        xfade_restore_cross_codec_flag();
    return rc;
}

/* Only stock natural advance at 0x0ac228 enters this scope. Menu picks and
 * manual Next share the eventual non-NULL tply, so it is not provenance.
 * CPU playlist dispatch is synchronous; failed B -> C stays in this scope. */
static uint8_t SNAPPY_INIT_ZERO_XFADE g_xfade_natural_open;
int hook_xfade_natural_next(uint8_t *player, uint32_t flags) {
    if (!ui_is_up() || !xfade_bss_ready())
        return ((int (*)(uint8_t *, uint32_t))0x000ac4c4u)(player, flags);
    TRANSITION(20u,player,g_xfade_track_gen,g_xfade_play_gen,g_xfade_stream.ring_filled);
    g_xfade_natural_open = 1u;
    int rc = ((int (*)(uint8_t *, uint32_t))0x000ac4c4u)(player, flags);
    g_xfade_natural_open = 0u;
    TRANSITION(21u,player,rc,g_xfade_track_gen,g_xfade_stream.ring_filled);
    return rc;
}

static void xfade_on_track_open(uint8_t *player, void *tply) {
    uint32_t prev_gen = g_xfade_track_gen;
    if (prev_gen == 0u) {
        for (uint32_t i = 0u; i < 4u; i++)
            g_xfade_trk[i].gen = 0u;
    }
    uint32_t new_gen = prev_gen + 1u;
    g_xfade_diag.magic = 0x58464144u;
    g_xfade_diag.track_gen = new_gen;

    int player_ok = xfade_guard_sdram_span_ok((uint32_t)player, 0x2a8u, 3u);
    if (player_ok) {
        uint8_t *p = *(uint8_t **)player;
        if (xfade_guard_sdram_span_ok((uint32_t)p, 0xb58u, 3u))
            g_xfade_pdata = p;
    }
    uint32_t mode = (g_xfade_session_disabled == 0u && g_boot_latch.xfade_disabled == 0u) ? get_crossfade_mode() : 0u;
    uint32_t sec = mode * 2u; /* 0, 2, 4, 6 */
    g_xfade_diag.mode = mode;

    uint8_t *cur_item_raw = player_ok ? *(uint8_t **)(player + 0x2a4u) : (uint8_t *)0;
    int cur_item_ok = xfade_guard_sdram_span_ok((uint32_t)cur_item_raw, XFADE_QITEM_MIN_EXTENT, 3u);
    uint8_t *cur_item_pre = cur_item_ok ? cur_item_raw : (uint8_t *)0;
    uint8_t *tr_raw = cur_item_ok ? *(uint8_t **)(cur_item_pre + 0x20u) : (uint8_t *)0;
    int tr_pre_ok = xfade_guard_tr_meta_ok((uint32_t)tr_raw);
    uint8_t *tr_pre = tr_pre_ok ? tr_raw : (uint8_t *)0;
    int open_bounds_bad = ((player != (uint8_t *)0 && !player_ok) ||
                           (cur_item_raw != (uint8_t *)0 && !cur_item_ok) ||
                           (tr_raw != (uint8_t *)0 && !tr_pre_ok)) ? 1 : 0;
    if (open_bounds_bad && mode != 0u)
        do { XFADE_GUARD_FAILURE(12u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);

    /* A manual open always retires the old bank, even when it selects the
     * expected B and stock Stop short-circuits after decode EOF. */
    (void)tply;
    const xfade_trk_meta_t *prev_m = &g_xfade_trk[prev_gen & 3u];
    int natural_b = 0;
    if (g_xfade_natural_open != 0u && prev_gen != 0u && prev_m->gen == prev_gen && tr_raw != prev_m->tr) {
        natural_b = 1;
        if (tr_pre == (uint8_t *)0 ||
            (prev_m->expected_b_tr != (uint8_t *)0 && tr_pre != prev_m->expected_b_tr)) {
            uint32_t fcpsr = xfade_irq_save();
            if (g_xfade_stream.state == XFADE_CAPTURING) {
                XFADE_SKIP(17u);
                xfade_stream_begin_flush(&g_xfade_stream);
                g_xfade_diag.runway_errors++;
                g_xfade_diag.state = g_xfade_stream.state;
            }
            xfade_restore_cross_codec_flag();
            xfade_irq_restore(fcpsr);
        }
    } else {
        xfade_abort_now();
    }

    g_xfade_cur_tr = tr_pre;
    uint8_t boundary_ramp = 0u;
    if (mode == 0u && natural_b && tr_pre != (uint8_t *)0 &&
        prev_m->tr != (uint8_t *)0 && tr_copy_album_checked(prev_m->tr, g_xfade_alb) &&
        !is_consec_album_pair(prev_m->tr, tr_pre, g_xfade_alb))
        boundary_ramp = 1u;
    uint32_t dur_ms = (tr_pre != (uint8_t *)0) ? *(const uint32_t *)(tr_pre + 0x58u) : 0u;
    g_xfade_diag.cur_dur_ms = dur_ms;
    g_xfade_diag.cur_tid = (cur_item_pre != (uint8_t *)0) ? *(const uint32_t *)(cur_item_pre + 0x10u) : 0u;
    g_xfade_diag.cur_pos_ms = 0u;
    {
        void *qmgr_t = ((void *(*)(void))0x00196418u)();
        if (xfade_guard_sdram_span_ok((uint32_t)qmgr_t, 8u, 3u)) {
            uint8_t *plst_t = *(uint8_t **)((uint8_t *)qmgr_t + 4u);
            if (xfade_guard_sdram_span_ok((uint32_t)plst_t, 0xe8u, 3u))
                g_xfade_diag.repeat_mode = *(const uint16_t *)(plst_t + 0xe4u);
        }
        uint8_t *pdata_t = g_xfade_pdata;
        if (xfade_guard_sdram_span_ok((uint32_t)pdata_t, 0xb58u, 3u)) {
            uint32_t shuf_t = 0u;
            if (pdata_t[0x20u] != 0u)
                shuf_t = (pdata_t[0x92u] == 0u) ? 1u : 2u;
            g_xfade_diag.shuffle_mode = shuf_t;
        }
    }

    uint32_t a_sc = tr_read_samplecount_u32(tr_pre);
    uint32_t a_pregap = (tr_pre != (uint8_t *)0) ? *(const uint32_t *)(tr_pre + 0xecu) : 0u;
    xfade_trk_meta_t *m = &g_xfade_trk[new_gen & 3u];
    uint32_t cpsr = xfade_irq_save();
    m->tr = tr_pre;
    m->expected_b_tr = (uint8_t *)0;
    m->dur_ms = dur_ms;
    m->samplecount = a_sc;
    m->pregap = a_pregap;
    m->b_dur_ms = 0u;
    m->b_samplecount = 0u;
    m->rem_slots = 0u;
    m->rem_bytes = 0u;
    m->sec = (uint8_t)sec;
    m->next_ok = 0u;
    m->eof_latched = 0u;
    m->eoq = 0u;
    m->boundary_ramp = boundary_ramp;
    m->gen = new_gen;
    g_xfade_track_gen = new_gen;
    if (!natural_b || g_xfade_play_gen == 0u) {
        g_xfade_play_gen = new_gen;
        g_xfade_play_pos_smp = 0u;
        g_xfade_prev_pos = 0u;
    }
    xfade_irq_restore(cpsr);

    if (mode == 0u || !xfade_is_active() || !player_ok) {
        XFADE_SKIP(!player_ok ? 10u : (g_xfade_session_disabled || g_boot_latch.xfade_disabled) ? 3u : 2u);
        if (g_xfade_stream.state != XFADE_IDLE || g_xfade_stream.ring_filled != 0u)
            xfade_abort_now();
        g_xfade_diag.state = XFADE_IDLE;
        g_xfade_diag.next_ok = 0u;
        return;
    }
    if (g_pcmq_big_raw == (uint8_t *)0) {
        uint8_t *big_alloc = (uint8_t *)STOCK_PIXO_NEW(PCMQ_BIG_BYTES + 16u);
        uint32_t alloc_err = g_xfade_diag.alloc_errors;
        if (!xfade_guard_stream_alloc_ok((uint32_t)big_alloc, PCMQ_BIG_BYTES + 16u,
                                         &g_xfade_session_disabled, &alloc_err)) {
            if (g_xfade_diag.alloc_event == 0u)
                g_xfade_diag.alloc_event = big_alloc == (uint8_t *)0 ? 3u : 4u;
            do { g_xfade_diag.alloc_errors = alloc_err; if (g_xfade_session_disabled) XFADE_SKIP(19u); } while (0);
            m->sec = 0u;
            xfade_abort_now();
            g_xfade_diag.mode = 0u;
            g_xfade_diag.state = XFADE_IDLE;
            g_xfade_diag.next_ok = 0u;
            return;
        }
        /* Stock cache clean/invalidate (0x1390) completes before handing the
         * allocation to COP/CPU through its uncached SDRAM alias. */
        ((void (*)(void))0x00001390u)();
        g_pcmq_big_raw = (uint8_t *)((uint32_t)big_alloc | 0x04000000u);
    }
    if (g_xfade_stream.buf == (uint8_t *)0) {
        uint8_t *alloc = (uint8_t *)STOCK_PIXO_NEW(XFADE_MAX_BYTES + XFADE_SCRATCH_BYTES);
        uint32_t alloc_err = g_xfade_diag.alloc_errors;
        if (!xfade_guard_stream_alloc_ok((uint32_t)alloc, XFADE_MAX_BYTES + XFADE_SCRATCH_BYTES,
                                         &g_xfade_session_disabled, &alloc_err)) {
            if (g_xfade_diag.alloc_event == 0u)
                g_xfade_diag.alloc_event = alloc == (uint8_t *)0 ? 5u : 6u;
            do { g_xfade_diag.alloc_errors = alloc_err; if (g_xfade_session_disabled) XFADE_SKIP(19u); } while (0);
            m->sec = 0u;
            xfade_abort_now();
            g_xfade_diag.mode = 0u;
            g_xfade_diag.state = XFADE_IDLE;
            g_xfade_diag.next_ok = 0u;
            return;
        }
        g_xfade_stream.buf = alloc;
        g_xfade_stream.scratch = alloc + XFADE_MAX_BYTES;
    }
    if (tr_pre == (uint8_t *)0 || (dur_ms == 0u && a_sc < 2u)) {
        XFADE_SKIP(tr_pre == (uint8_t *)0 ? 10u : 9u);
        if (natural_b) {
            uint32_t fcpsr = xfade_irq_save();
            if (g_xfade_stream.state == XFADE_CAPTURING) {
                xfade_stream_begin_flush(&g_xfade_stream);
                g_xfade_diag.runway_errors++;
                g_xfade_diag.state = g_xfade_stream.state;
            }
            xfade_restore_cross_codec_flag();
            xfade_irq_restore(fcpsr);
        }
        g_xfade_diag.next_ok = 0u;
        return;
    }

    XFADE_SKIP(5u); /* overwritten by the precise exclusion below */
    uint8_t next_ok = 0u;
    uint8_t *exp_b = (uint8_t *)0;
    uint32_t b_dur = 0u;
    uint32_t b_sc = 0u;
    void *qmgr = ((void *(*)(void))0x00196418u)();
    if (qmgr != (void *)0 && !xfade_guard_sdram_span_ok((uint32_t)qmgr, 8u, 3u)) {
        do { XFADE_GUARD_FAILURE(13u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
    } else if (qmgr != (void *)0 && cur_item_pre != (uint8_t *)0) {
        uint8_t *plst = *(uint8_t **)((uint8_t *)qmgr + 4u);
        int plst_ok = xfade_guard_sdram_span_ok((uint32_t)plst, 0xe8u, 3u);
        if (plst != (uint8_t *)0 && !plst_ok) {
            do { XFADE_GUARD_FAILURE(14u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
        } else if (!plst_ok || *(const uint16_t *)(plst + 0xe4u) != 2u) {
            /* Repeat One (plst+0xe4 == 2) and same-track joins stay excluded (user exemption) */
            uint32_t cur_id = *(const uint32_t *)(cur_item_pre + 0x10u);
            uint8_t *next_item = (uint8_t *)((void *(*)(void *, uint32_t, uint32_t))0x001968c0u)(qmgr, cur_id, 0u);
            if (next_item != (uint8_t *)0 &&
                !xfade_guard_sdram_span_ok((uint32_t)next_item, XFADE_QITEM_MIN_EXTENT, 3u)) {
                do { XFADE_GUARD_FAILURE(15u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
            } else if (next_item != (uint8_t *)0) {
                uint8_t *tn_raw = *(uint8_t **)(next_item + 0x20u);
                if (tn_raw == tr_pre) XFADE_SKIP(6u);
                if (tn_raw != (uint8_t *)0 && tn_raw != tr_pre) {
                    if (!xfade_guard_tr_meta_ok((uint32_t)tn_raw)) {
                        /* Corrupt Track B / metadata pool extent: skip crossfade & count, never dereference */
                        do { XFADE_GUARD_FAILURE(16u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
                    } else {
                        uint32_t sr_f_a = *(const uint32_t *)(tr_pre + 0x70u);
                        uint32_t sr_f_b = *(const uint32_t *)(tn_raw + 0x70u);
                        int sr_match = (sr_f_a == 0u || sr_f_b == 0u || sr_f_a == sr_f_b);
                        if (!sr_match) {
                            /* Rate mismatch: keep stock join untouched and count it */
                            do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
                        } else if (!tr_copy_album_checked(tr_pre, g_xfade_alb)) {
                            do { XFADE_GUARD_FAILURE(17u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
                        } else {
                            b_dur = *(const uint32_t *)(tn_raw + 0x58u);
                            b_sc = tr_read_samplecount_u32(tn_raw);
                            XFADE_SKIP(is_consec_album_pair(tr_pre, tn_raw, g_xfade_alb) ? 7u : 9u);
                            if (!is_consec_album_pair(tr_pre, tn_raw, g_xfade_alb) &&
                                (b_dur > 0u || b_sc >= 2u)) {
                                if (!xfade_guard_native_length_ok(dur_ms, a_sc, sr_f_a) ||
                                    !xfade_guard_native_length_ok(b_dur, b_sc, sr_f_b)) {
                                    XFADE_SKIP(20u);
                                } else {
                                    next_ok = 1u;
                                    XFADE_SKIP(0u);
                                    exp_b = tn_raw;
                                }
                            }
                        }
                    }
                }
            }
        }
    }
#ifdef PATCH_LIVE_FB
    if (g_xfade_diag.repeat_mode == 2u) XFADE_SKIP(4u);
#endif
    m->expected_b_tr = exp_b;
    m->b_dur_ms = b_dur;
    m->b_samplecount = b_sc;
    m->next_ok = next_ok;
    g_xfade_diag.next_ok = next_ok;
}

/* Player's native gapless command follows UpdateSoundCheck on the same CPU
 * open path. Correct only the parameter value, with all five arguments bound
 * to the current TrackRec; neither TrackRec nor persistent user data is written.
 */
int hook_native_gapless_count(uint32_t count, uint32_t postgap, uint32_t pregap,
                              uint32_t tail_bytes, uint32_t native_mode) {
    if (ui_is_up() && xfade_bss_ready() && xfade_boot_enabled()) {
        uint8_t *tr = g_xfade_cur_tr;
        uint32_t gen = g_xfade_track_gen;
        const xfade_trk_meta_t *m = &g_xfade_trk[gen & 3u];
        if (gen && m->gen == gen && m->tr == tr &&
            xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u) &&
            count == m->samplecount && pregap == m->pregap &&
            postgap == *(const uint32_t *)(tr + 0xf0u) &&
            tail_bytes == *(const uint32_t *)(tr + 0x100u) &&
            *(const uint32_t *)(tr + 0x104u) == 0u &&
            native_mode == *(const uint32_t *)(tr + 0xe8u)) {
            uint32_t rate = *(const uint32_t *)(tr + 0x70u);
            uint32_t corrected = xfade_guard_native_aac_count(m->dur_ms, count, rate,
                                                             pregap, postgap, tail_bytes);
            if (corrected != count) {
                TRANSITION(26u,count,corrected,m->dur_ms,rate);
                count = corrected;
            }
        }
    }
    return STOCK_NATIVE_GAPLESS(count, postgap, pregap, tail_bytes, native_mode);
}

/* Atomically self-drain one <=4,096 B chunk of Track A's buffered tail into PCMQueue
 * when Track A has reached Audio EOF (rem_slots == 0) and no Track B slot is ready yet
 * (covering both stalled B opens beyond runway AND true EOQ / unreadable B).
 * Uses our own bounded xfade_guard_pump_tail_slot helper (ZERO stock callees under IRQ mask).
 */
static int xfade_try_pump_tail_slot(uint8_t *tpcmq) {
    if (g_xfade_stream.ring_filled == 0u)
        return 0;
    if (!xfade_guard_sdram_span_ok((uint32_t)tpcmq, XFADE_TPCMQUEUE_MIN_EXTENT, 3u)) {
        if (tpcmq != (uint8_t *)0)
            do { XFADE_GUARD_FAILURE(18u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
        return 0;
    }
    uint8_t *pcmq = *(uint8_t **)(tpcmq + 0x5cu);
    uint32_t cpsr = xfade_irq_save();
    const xfade_trk_meta_t *pm = &g_xfade_trk[g_xfade_play_gen & 3u];
    int a_eof = (g_xfade_play_gen != 0u && pm->gen == g_xfade_play_gen && pm->eof_latched != 0u) ? 1 : 0;
    uint32_t rem_slots = a_eof ? pm->rem_slots : 1u;
    int eoq = (a_eof && pm->eoq != 0u) ? 1 : 0;
    int eoq_drain = g_xfade_eoq_draining ? 1 : 0;
    int rshort = 0;
    uint32_t berr = 0u;
    int pumped = xfade_guard_pump_tail_slot((uint32_t)pcmq, &g_xfade_stream, 4096u,
                                            a_eof, rem_slots, eoq, &eoq_drain, &rshort, &berr);
    if (berr != 0u)
        g_xfade_diag.bounds_errors += berr;
    if (pumped) {
        g_xfade_eoq_draining = (uint8_t)eoq_drain;
        if (rshort) {
            g_xfade_diag.runway_errors++;
            XFADE_SKIP(16u);
        }
        g_xfade_diag.state = g_xfade_stream.state;
        if (g_xfade_stream.ring_filled == 0u)
            xfade_restore_cross_codec_flag();
    }
    xfade_irq_restore(cpsr);
    TRANSITION(23u,tpcmq,pumped,g_xfade_play_gen,g_xfade_stream.ring_filled);
    return pumped;
}

static int xfade_query_pcmq_runway(const void *engine, const xfade_trk_meta_t *pm,
                                   int *out_more_a, int *out_b_ready) {
    *out_more_a = 0;
    *out_b_ready = 0;
    if (!xfade_guard_sdram_span_ok((uint32_t)engine, XFADE_ENGINE_MIN_EXTENT, 3u))
        return 0;
    const uint8_t *tpcmq = *(const uint8_t *const *)((const uint8_t *)engine + 0x2e5cu);
    if (!xfade_guard_sdram_span_ok((uint32_t)tpcmq, XFADE_TPCMQUEUE_MIN_EXTENT, 3u))
        return 0;
    const uint8_t *pcmq = *(const uint8_t *const *)(tpcmq + 0x5cu);
    uint32_t sbase_addr = 0u, nslots = 0u, idx4 = 0u;
    if (!xfade_guard_pcmq_desc_ok((uint32_t)pcmq, &sbase_addr, &nslots, &idx4))
        return 0;
    const uint8_t *sbase = (const uint8_t *)sbase_addr;
    uint32_t next_idx = idx4 + 1u;
    if (next_idx >= nslots) next_idx = 0u;
    int dma_runway = xfade_hw_dma_slots(sbase, nslots) > XFADE_HW_DMA_FLOOR_SLOTS;
    if (sbase[next_idx * 28u + 16u] == 8u || dma_runway)
        *out_more_a = 1;
    *out_b_ready = dma_runway; /* post-EOF safety runway; not a B ownership claim */
    if (pm != (const xfade_trk_meta_t *)0 && pm->eof_latched != 0u &&
        g_xfade_track_gen > g_xfade_play_gen && pm->rem_slots < nslots) {
        uint32_t b_idx = next_idx + pm->rem_slots;
        if (b_idx >= nslots) b_idx -= nslots;
        if (sbase[b_idx * 28u + 16u] == 8u)
            *out_b_ready = 1;
    }
    return 1;
}

/* Hook @ 0x23fd1c inside TPCMQUEUE (replaces bl 0x8459c):
 * Guards against empty-queue wakeups (stock ignored 0x8459c return code != 0)
 * and tracks exact per-slot Track A -> Track B sample-0 boundaries.
 */
static void xfade_note_acquired_slot(uint32_t nb) {
    uint32_t cpsr = xfade_irq_save();
    uint32_t latest_gen = g_xfade_track_gen;
    if (g_xfade_play_gen == 0u || g_xfade_play_gen > latest_gen || (latest_gen - g_xfade_play_gen) > 3u) {
        g_xfade_play_gen = latest_gen;
        g_xfade_play_pos_smp = 0u;
    }
    xfade_trk_meta_t *pm = &g_xfade_trk[g_xfade_play_gen & 3u];
    if (g_xfade_play_gen != 0u && pm->gen == g_xfade_play_gen && pm->eof_latched != 0u) {
        if (pm->rem_slots > 0u) {
            pm->rem_slots--;
            pm->rem_bytes = (pm->rem_bytes >= nb) ? (pm->rem_bytes - nb) : 0u;
            g_xfade_cur_after_a_eof = 1u;
        } else if (g_xfade_play_gen < latest_gen) {
            g_xfade_play_gen++;
            pm = &g_xfade_trk[g_xfade_play_gen & 3u];
            /* Skip any unreadable 0-slot intermediate track (e.g. failed B -> valid C) */
            while (g_xfade_play_gen < latest_gen && g_xfade_play_gen != 0u &&
                   pm->gen == g_xfade_play_gen &&
                   pm->eof_latched != 0u && pm->rem_slots == 0u) {
                g_xfade_play_gen++;
                pm = &g_xfade_trk[g_xfade_play_gen & 3u];
            }
            g_xfade_play_pos_smp = 0u;
            g_xfade_cur_is_first_b = 1u;
            g_xfade_eoq_draining = 0u;
        }
    }
    xfade_irq_restore(cpsr);
}

int hook_xfade_acquire_slot(uint8_t *tpcmq, void **out_buf, uint32_t *out_max_bytes) {
    TRANSITION(3u,tpcmq,0u,0u,0u);
    if (!ui_is_up() || !xfade_bss_ready() ||
        (!xfade_is_active() && g_xfade_ever_configured == 0u && !xfade_boot_enabled()))
        return ((int (*)(uint8_t *, void **, uint32_t *))0x0008459cu)(tpcmq, out_buf, out_max_bytes);
    g_xfade_mode1_passthrough = 0u;
    g_xfade_suppress_dma = 0u;
    g_xfade_cur_is_first_b = 0u;
    g_xfade_cur_after_a_eof = 0u;
    g_xfade_cur_tail_pumped = 0u;

    int draining_tail = (g_pcmq_big_ok != 0u &&
                         (g_xfade_stream.state != XFADE_IDLE ||
                          g_xfade_stream.ring_filled > 0u ||
                          g_xfade_eoq_draining != 0u)) ? 1 : 0;
    if ((!xfade_is_active() && !draining_tail) || g_pcmq_big_ok == 0u || !is_sdram_ptr(tpcmq)) {
        int rc = ((int (*)(uint8_t *, void **, uint32_t *))0x0008459cu)(tpcmq, out_buf, out_max_bytes);
        g_xfade_cur_slot_valid = 1u;
        g_xfade_mode1_passthrough = 1u;
        if (rc == 0 && is_sdram_ptr(tpcmq) && tpcmq[0x65u] == 0u)
            xfade_note_acquired_slot(*out_max_bytes);
        return rc;
    }
    if (tpcmq[0x65u] != 0u) {
        int rc = ((int (*)(uint8_t *, void **, uint32_t *))0x0008459cu)(tpcmq, out_buf, out_max_bytes);
        g_xfade_cur_slot_valid = 1u;
        g_xfade_mode1_passthrough = 1u;
        return rc;
    }

    int rc = ((int (*)(uint8_t *, void **, uint32_t *))0x0008459cu)(tpcmq, out_buf, out_max_bytes);
    if (rc != 0) {
        if (xfade_try_pump_tail_slot(tpcmq)) {
            rc = ((int (*)(uint8_t *, void **, uint32_t *))0x0008459cu)(tpcmq, out_buf, out_max_bytes);
            if (rc == 0) {
                g_xfade_cur_slot_valid = 1u;
                g_xfade_cur_tail_pumped = 1u;
                return 0;
            }
        }
        *out_buf = (void *)0;
        *out_max_bytes = 0u;
        g_xfade_cur_slot_valid = 0u;
        return rc;
    }

    g_xfade_cur_slot_valid = 1u;

    xfade_note_acquired_slot(*out_max_bytes);
    return 0;
}

static void declick_off_boundary(void *fmt, void *pcm, uint32_t capacity, int bytes) {
    if (!xfade_boot_enabled() || g_xfade_diag.mode != 0u ||
        g_xfade_stream.state != XFADE_IDLE)
        return;
    uint32_t gen = g_xfade_play_gen;
    const xfade_trk_meta_t *m = &g_xfade_trk[gen & 3u];
    if (gen == 0u || m->gen != gen || m->sec != 0u)
        return;
    if (g_xfade_cur_is_first_b) {
        g_declick_remaining = (g_xfade_cur_is_first_b && m->boundary_ramp)
            ? SNAPPY_DECLICK_FRAMES : 0u;
    }
    if (bytes <= 0 || (uint32_t)bytes > capacity ||
        !xfade_guard_sdram_span_ok((uint32_t)fmt, 0x10u, 3u) ||
        !xfade_guard_sdram_span_ok((uint32_t)pcm, (uint32_t)bytes, 3u))
        return;
    const uint8_t *f = fmt;
    if (!xfade_guard_fmt_ok(*(const uint32_t *)(f + 4u), f[0xcu], f[0xdu]))
        return;
    const xfade_trk_meta_t *next = &g_xfade_trk[(gen + 1u) & 3u];
    int ramp_out = m->eof_latched && gen < g_xfade_track_gen &&
        next->gen == gen + 1u && next->sec == 0u && next->boundary_ramp;
#ifdef PATCH_LIVE_FB
    if (g_declick_remaining == SNAPPY_DECLICK_FRAMES)
        ++g_xfade_diag.declick_ramps;
    if (ramp_out && (m->rem_bytes >> 2) < SNAPPY_DECLICK_FRAMES &&
        (m->rem_bytes >> 2) + ((uint32_t)bytes >> 2) >= SNAPPY_DECLICK_FRAMES)
        ++g_xfade_diag.declick_ramps;
#endif
    snappy_declick(pcm, (uint32_t)bytes >> 2, &g_declick_remaining,
        ramp_out, m->rem_bytes >> 2);
}

/* Hook @ 0x23fd48 inside TPCMQUEUE (replaces bl 0x24ab48):
 * Non-blocking per-slot sliding-window Track A tail capture and equal-power Track B mix.
 */
int hook_xfade_pcm(void *engine, void *fmt, void *pcm_buf, uint32_t max_bytes) {
    if (!ui_is_up() || !xfade_bss_ready() ||
        (!xfade_is_active() && g_xfade_ever_configured == 0u && !xfade_boot_enabled()))
        return ((int (*)(void *, void *, void *, uint32_t))0x0024ab48u)(engine, fmt, pcm_buf, max_bytes);
    if (!g_xfade_cur_slot_valid) {
        g_xfade_cur_in_frames = 0u;
        if (!xfade_is_active())
            return ((int (*)(void *, void *, void *, uint32_t))0x0024ab48u)(engine, fmt, pcm_buf, max_bytes);
        return 0;
    }
    if (g_xfade_mode1_passthrough || pcm_buf == (void *)0 || max_bytes == 0u) {
        int r = ((int (*)(void *, void *, void *, uint32_t))0x0024ab48u)(engine, fmt, pcm_buf, max_bytes);
        g_xfade_cur_in_frames = (r > 0) ? ((uint32_t)r >> 2) : 0u;
        declick_off_boundary(fmt, pcm_buf, max_bytes, r);
        return r;
    }

    int out_bytes = ((int (*)(void *, void *, void *, uint32_t))0x0024ab48u)(engine, fmt, pcm_buf, max_bytes);
    g_xfade_cur_in_frames = (out_bytes > 0) ? ((uint32_t)out_bytes >> 2) : 0u;
    if (!xfade_is_active() &&
        g_xfade_stream.state == XFADE_IDLE &&
        g_xfade_stream.ring_filled == 0u &&
        g_xfade_eoq_draining == 0u)
        return out_bytes;
    if (out_bytes <= 0 ||
        !xfade_guard_sdram_span_ok((uint32_t)fmt, 0x10u, 3u) ||
        !xfade_guard_sdram_span_ok((uint32_t)engine, XFADE_ENGINE_MIN_EXTENT, 3u)) {
        if (out_bytes <= 0)
            xfade_abort_now();
        else if (fmt != (void *)0 || engine != (void *)0)
            do { XFADE_GUARD_FAILURE(19u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
        return out_bytes;
    }

    uint32_t sr   = *(const uint32_t *)((const uint8_t *)fmt + 0x04u);
    uint8_t  ch   = *((const uint8_t *)fmt + 0x0cu);
    uint8_t  bits = *((const uint8_t *)fmt + 0x0du);
    uint32_t eng_pos = *(const uint32_t *)((const uint8_t *)engine + 0x2de8u);
    uint32_t pos = (g_xfade_cur_after_a_eof || g_xfade_cur_tail_pumped) ? g_xfade_play_pos_smp : eng_pos;
    g_xfade_play_pos_smp = pos + ((uint32_t)out_bytes >> 2);

    g_xfade_diag.cur_sr = sr;
    if (sr > 0u) {
        uint32_t secs_t = xfade_guard_udiv32(pos, sr);
        uint32_t rem_t  = pos - secs_t * sr;
        g_xfade_diag.cur_pos_ms = secs_t * 1000u + xfade_guard_udiv32(rem_t * 1000u, sr);
    }

    if (g_xfade_cur_tail_pumped != 0u || g_xfade_eoq_draining != 0u)
        return out_bytes;

    xfade_trk_meta_t *pm = &g_xfade_trk[g_xfade_play_gen & 3u];
    int pm_valid = (g_xfade_play_gen != 0u && pm->gen == g_xfade_play_gen) ? 1 : 0;
    uint8_t cur_sec = pm_valid ? pm->sec : 0u;
    if (cur_sec == 0u && g_xfade_stream.state == XFADE_IDLE) {
        g_xfade_prev_pos = pos;
        return out_bytes;
    }
    /* Bounded worker-side escape; no UI work, polling or waiting. A
     * suspended decoder is woken by the slot retirement notification above.
     * A capture/mix exceeding 30 s of PCM work drains FIFO through stock DMA.
     * Count PCM, not wall time: even a long user pause must keep its mix.
     * Normal joins finish well inside this budget; sample/mix math is untouched. */
    if (g_xfade_stream.state == XFADE_CAPTURING || g_xfade_stream.state == XFADE_MIXING) {
        g_xfade_active_frames += (uint32_t)out_bytes >> 2;
        if (sr != 0u && g_xfade_active_frames > sr * 30u)
            xfade_fallback_flush(21u);
    }
#ifdef PATCH_LIVE_FB
    if (g_test_xfade_fallback && g_xfade_stream.state != XFADE_IDLE) {
        g_test_xfade_fallback = 0u;
        uint8_t *tq = *(uint8_t **)((uint8_t *)engine + 0x2e5cu);
        void *fq = xfade_guard_sdram_span_ok((uint32_t)tq, XFADE_TPCMQUEUE_MIN_EXTENT, 3u)
            ? *(void **)(tq + 0x5cu) : (void *)0;
        xfade_reclaim_fail_safe(fq);
    }
#endif
    g_xfade_diag.state = g_xfade_stream.state;

    if (g_xfade_stream.state == XFADE_CAPTURING) {
        /* Exact Track B chunk 0 transition -> latch captured Track A tail and start mixing */
        if (g_xfade_cur_is_first_b != 0u || g_xfade_play_gen != g_xfade_cap_gen) {
            g_xfade_diag.capture_us = USEC_TIMER - g_xfade_cap_t0;
            g_xfade_prev_pos = pos;
            if (g_xfade_play_gen == (g_xfade_cap_gen + 1u)) {
                int mrc = xfade_stream_begin_mix_b(&g_xfade_stream, (int16_t *)pcm_buf,
                                                   (uint32_t)out_bytes, sr, ch, bits);
                if (mrc == 1) {
                    g_xfade_diag.captured_bytes = g_xfade_stream.mix_total;
                    g_xfade_diag.captures++;
                    g_xfade_diag.mixes++;
                    xfade_record_mix_done();
                    g_xfade_diag.state = g_xfade_stream.state;
                    return out_bytes;
                }
                if (mrc == 2 || mrc == 3) {
                    if (mrc == 2)
                        g_xfade_diag.runway_errors++;
                    g_xfade_diag.state = g_xfade_stream.state;
                    return out_bytes;
                }
            }
            if (sr != g_xfade_stream.cap_sr || ch != g_xfade_stream.cap_ch ||
                bits != g_xfade_stream.cap_bits)
                do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
            xfade_abort_now();
            g_xfade_diag.state = XFADE_IDLE;
            return out_bytes;
        }

        /* Still in Track A: abort on format change or scrub/FF/RW position jump */
        if (sr != g_xfade_stream.cap_sr || ch != g_xfade_stream.cap_ch || bits != g_xfade_stream.cap_bits) {
            do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
            xfade_abort_now();
            g_xfade_prev_pos = pos;
            return out_bytes;
        }
        if (!g_xfade_cur_after_a_eof && g_xfade_prev_pos != 0u) {
            uint32_t diff = (pos > g_xfade_prev_pos) ? (pos - g_xfade_prev_pos) : (g_xfade_prev_pos - pos);
            if (diff > 16384u) {
                XFADE_SKIP(13u);
                xfade_abort_now();
                g_xfade_prev_pos = pos;
                return out_bytes;
            }
        }
        g_xfade_prev_pos = pos;
        int more_a = 0, b_ready = 0;
        if (!xfade_query_pcmq_runway(engine, pm_valid ? pm : (const xfade_trk_meta_t *)0,
                                     &more_a, &b_ready)) {
            do { XFADE_GUARD_FAILURE(20u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
            g_xfade_disabled_gen = g_xfade_play_gen;
            if (pm_valid)
                pm->next_ok = 0u;
            g_xfade_diag.next_ok = 0u;
            xfade_restore_cross_codec_flag();
            xfade_stream_begin_flush(&g_xfade_stream);
            uint32_t femit = xfade_stream_flush_chunk(&g_xfade_stream, (uint8_t *)pcm_buf, (uint32_t)out_bytes);
            g_xfade_diag.state = g_xfade_stream.state;
            g_xfade_suppress_dma = 0u;
            return (int)femit;
        }
        int a_eof = (pm_valid && pm->eof_latched != 0u) ? 1 : 0;
        uint32_t rem_a_b = a_eof ? (pm->rem_bytes + (uint32_t)out_bytes) : 0u;
        int sup = 0, rshort = 0;
        uint32_t emit = xfade_stream_feed_a_chunk_ex(&g_xfade_stream, (uint8_t *)pcm_buf,
                                                     (uint32_t)out_bytes, a_eof, rem_a_b,
                                                     b_ready, more_a, &sup, &rshort);
        if (rshort) {
            g_xfade_diag.runway_errors++;
            XFADE_SKIP(a_eof ? 15u : 14u);
        }
        g_xfade_diag.state = g_xfade_stream.state;
        g_xfade_suppress_dma = (uint8_t)sup;
        if (pm_valid && pm->eoq != 0u && pm->rem_slots == 0u &&
            g_xfade_stream.ring_filled > 0u) {
            g_xfade_eoq_draining = 1u;
            g_xfade_stream.state = XFADE_IDLE;
        }
        return (int)emit;
    }

    if (g_xfade_stream.state == XFADE_MIXING) {
        if (sr != g_xfade_stream.cap_sr || ch != g_xfade_stream.cap_ch || bits != g_xfade_stream.cap_bits ||
            g_xfade_play_gen != (g_xfade_cap_gen + 1u)) {
            if (sr != g_xfade_stream.cap_sr || ch != g_xfade_stream.cap_ch ||
                bits != g_xfade_stream.cap_bits)
                do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
            xfade_abort_now();
            g_xfade_prev_pos = pos;
            return out_bytes;
        }
        if (!g_xfade_cur_is_first_b && g_xfade_prev_pos != 0u) {
            uint32_t diff = (pos > g_xfade_prev_pos) ? (pos - g_xfade_prev_pos) : (g_xfade_prev_pos - pos);
            if (diff > 16384u) {
                XFADE_SKIP(13u);
                xfade_abort_now();
                g_xfade_prev_pos = pos;
                return out_bytes;
            }
        }
        g_xfade_prev_pos = pos;
        xfade_stream_mix_b_chunk(&g_xfade_stream, (int16_t *)pcm_buf, (uint32_t)out_bytes);
        xfade_record_mix_done();
        g_xfade_diag.state = g_xfade_stream.state;
        return out_bytes;
    }

    if (g_xfade_stream.state == XFADE_FLUSHING) {
        if (sr != g_xfade_stream.cap_sr || ch != g_xfade_stream.cap_ch || bits != g_xfade_stream.cap_bits) {
            do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
            xfade_abort_now();
            g_xfade_prev_pos = pos;
            return out_bytes;
        }
        if (!g_xfade_cur_is_first_b && !g_xfade_cur_after_a_eof && g_xfade_prev_pos != 0u) {
            uint32_t diff = (pos > g_xfade_prev_pos) ? (pos - g_xfade_prev_pos) : (g_xfade_prev_pos - pos);
            if (diff > 16384u) {
                XFADE_SKIP(13u);
                xfade_abort_now();
                g_xfade_prev_pos = pos;
                return out_bytes;
            }
        }
        if (g_xfade_play_gen <= g_xfade_cap_gen) {
            g_xfade_prev_pos = pos;
            uint32_t emit = xfade_stream_flush_chunk(&g_xfade_stream, (uint8_t *)pcm_buf, (uint32_t)out_bytes);
            if (pm_valid && pm->eoq != 0u && pm->rem_slots == 0u &&
                g_xfade_stream.ring_filled > 0u) {
                g_xfade_eoq_draining = 1u;
                g_xfade_stream.state = XFADE_IDLE;
            }
            g_xfade_diag.state = g_xfade_stream.state;
            return (int)emit;
        }
        /* Now inside Track B+: allow next join trigger check below; else continue 1:1 FIFO */
    }

    /* XFADE_IDLE (or XFADE_FLUSHING on Track B+): detect scrub jumps; re-arm if before fade window */
    int jumping = 0;
    if (!g_xfade_cur_is_first_b && !g_xfade_cur_after_a_eof && g_xfade_prev_pos != 0u) {
        uint32_t diff = (pos > g_xfade_prev_pos) ? (pos - g_xfade_prev_pos) : (g_xfade_prev_pos - pos);
        if (diff > 16384u)
            jumping = 1;
    }
    g_xfade_prev_pos = pos;

    if (!jumping && pm_valid && cur_sec > 0u &&
        g_xfade_session_disabled == 0u && g_boot_latch.xfade_disabled == 0u &&
        (g_xfade_disabled_gen == 0u || g_xfade_play_gen != g_xfade_disabled_gen) &&
        g_xfade_stream.buf != (uint8_t *)0 &&
        g_xfade_diag.active_slots >= 64u) {
        if (!xfade_guard_fmt_ok(sr, ch, bits)) {
            if (pm->next_ok != 0u) {
                pm->next_ok = 0u;
                g_xfade_diag.next_ok = 0u;
                g_xfade_allow_cross_codec = 0u;
                g_xfade_disabled_gen = g_xfade_play_gen;
                do { g_xfade_diag.fmt_mismatches++; XFADE_SKIP(8u); } while (0);
            }
            if (g_xfade_stream.state == XFADE_FLUSHING)
                xfade_abort_now();
            return out_bytes;
        }
        /* Recheck with the real PCM rate before any new banking. Ineligible
         * metadata affects only this join; return stock PCM and drain any
         * preceding join's FIFO through the existing path below. */
        if (!xfade_guard_length_metadata_ok(pm->dur_ms, pm->samplecount, sr) ||
            !xfade_guard_length_metadata_ok(pm->b_dur_ms, pm->b_samplecount, sr)) {
            pm->next_ok = 0u;
            g_xfade_diag.next_ok = 0u;
            g_xfade_disabled_gen = g_xfade_play_gen;
            xfade_restore_cross_codec_flag();
            XFADE_SKIP(20u);
            if (g_xfade_stream.state == XFADE_FLUSHING) {
                uint32_t emit = xfade_stream_flush_chunk(&g_xfade_stream, (uint8_t *)pcm_buf,
                                                         (uint32_t)out_bytes);
                g_xfade_diag.state = g_xfade_stream.state;
                return (int)emit;
            }
            return out_bytes;
        }
        uint32_t len_a_smp = (pm->samplecount != 0u) ? pm->samplecount
                           : xfade_guard_dur_to_samples(pm->dur_ms, sr);
        uint32_t len_b_smp = (pm->b_samplecount != 0u) ? pm->b_samplecount
                           : xfade_guard_dur_to_samples(pm->b_dur_ms, sr);
        int was_clamped = 0;
        uint32_t xf_smp = xfade_guard_calc_fade_frames(len_a_smp, len_b_smp, cur_sec, sr, &was_clamped);
        if (xf_smp > 0u &&
            (g_xfade_stream.state != XFADE_FLUSHING || g_xfade_stream.ring_filled <= xf_smp * 4u)) {
            uint32_t tot_end_pos = pm->pregap + len_a_smp;
            uint32_t pre_smp = xfade_guard_pre_stage_frames(xf_smp, sr);
            uint32_t win_smp = xf_smp + pre_smp;
            uint32_t trig_pos = (tot_end_pos > win_smp) ? (tot_end_pos - win_smp) : 0u;
            if (pm->next_ok == 0u && pm->expected_b_tr != (uint8_t *)0 && pos < trig_pos) {
                pm->next_ok = 1u;
                g_xfade_diag.next_ok = 1u;
            }
            int trig = 0;
            if (pm->next_ok != 0u) {
                if (pm->eof_latched != 0u) {
                    uint32_t rem_total_b = pm->rem_bytes + (uint32_t)out_bytes;
                    if (rem_total_b <= win_smp * 4u && rem_total_b >= 4u)
                        trig = 1;
                } else if (pos >= trig_pos) {
                    trig = 1;
                }
            }
            if (trig) {
                XFADE_ATTEMPT();
                pm->next_ok = 0u;
                g_xfade_diag.next_ok = 0u;
                int more_a = 0, b_ready = 0;
                if (!xfade_query_pcmq_runway(engine, pm, &more_a, &b_ready)) {
                    do { XFADE_GUARD_FAILURE(21u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
                    g_xfade_disabled_gen = g_xfade_play_gen;
                    xfade_restore_cross_codec_flag();
                    return out_bytes;
                }
                if (was_clamped)
                    g_xfade_diag.clamped_fades++;
                g_xfade_cap_gen = g_xfade_play_gen;
                g_xfade_cap_t0 = USEC_TIMER;
                g_xfade_active_frames = (uint32_t)out_bytes >> 2;
                xfade_stream_begin_capture(&g_xfade_stream, xf_smp * 4u, sr, ch, bits);
                g_xfade_diag.state = XFADE_CAPTURING;
                int a_eof = (pm->eof_latched != 0u) ? 1 : 0;
                uint32_t rem_a_b = a_eof ? (pm->rem_bytes + (uint32_t)out_bytes) : 0u;
                int sup = 0, rshort = 0;
                uint32_t emit = xfade_stream_feed_a_chunk_ex(&g_xfade_stream, (uint8_t *)pcm_buf,
                                                             (uint32_t)out_bytes, a_eof, rem_a_b,
                                                             b_ready, more_a, &sup, &rshort);
                if (rshort) {
                    g_xfade_diag.runway_errors++;
                    XFADE_SKIP(a_eof ? 15u : 14u);
                }
                g_xfade_diag.state = g_xfade_stream.state;
                g_xfade_suppress_dma = (uint8_t)sup;
                return (int)emit;
            }
        }
    }
    if (g_xfade_stream.state == XFADE_FLUSHING) {
        uint32_t emit = xfade_stream_flush_chunk(&g_xfade_stream, (uint8_t *)pcm_buf, (uint32_t)out_bytes);
        if (pm_valid && pm->eoq != 0u && pm->rem_slots == 0u &&
            g_xfade_stream.ring_filled > 0u) {
            g_xfade_eoq_draining = 1u;
            g_xfade_stream.state = XFADE_IDLE;
        }
        g_xfade_diag.state = g_xfade_stream.state;
        return (int)emit;
    }
    return out_bytes;
}

/* Hook @ 0x23fdc0 inside TPCMQUEUE (replaces bl 0x23f444 SubmitToDMA):
 * Suppresses DMA submission on pure-capture Track A tail slots while retiring the
 * PCMQueue slot via stock 0x8454c / 0x1c6e88 with XFADE_SW_SLOT_TAG.
 */
int hook_xfade_submit_dma(uint8_t *tpcmq, uint32_t flags, uint32_t out_bytes) {
    if (!ui_is_up() || !xfade_bss_ready() || (!xfade_is_active() && g_xfade_ever_configured == 0u))
        return ((int (*)(uint8_t *, uint32_t, uint32_t))0x0023f444u)(tpcmq, flags, out_bytes);
    if (!g_xfade_cur_slot_valid)
        return 0;
    if (g_xfade_mode1_passthrough || !is_sdram_ptr(tpcmq)) {
        g_xfade_suppress_dma = 0u;
        return ((int (*)(uint8_t *, uint32_t, uint32_t))0x0023f444u)(tpcmq, flags, out_bytes);
    }

    uint8_t *pcmq = *(uint8_t **)(tpcmq + 0x5cu);
    if (g_xfade_suppress_dma != 0u) {
        g_xfade_suppress_dma = 0u;
        if (is_sdram_ptr(pcmq)) {
            ((int (*)(void *, uint32_t, uint32_t))0x0008454cu)(pcmq, 0x80000000u, 0u);
            void *slot_out = (void *)0;
            ((int (*)(void *, void **, uint32_t, uint32_t))0x001c6e88u)(
                pcmq, &slot_out, XFADE_SW_SLOT_TAG, 1u);
            if (!xfade_reclaim_sw_thread(pcmq)) {
                XFADE_GUARD_FAILURE(25u,(uint32_t)pcmq); xfade_reclaim_fail_safe(pcmq);
                }
        }
        return 0;
    }

    if (is_sdram_ptr(pcmq)) {
        if (!xfade_reclaim_sw_thread(pcmq)) {
            XFADE_GUARD_FAILURE(26u,(uint32_t)pcmq); xfade_reclaim_fail_safe(pcmq);
            }
    }
    int rc = ((int (*)(uint8_t *, uint32_t, uint32_t))0x0023f444u)(tpcmq, flags, out_bytes);
    if (is_sdram_ptr(pcmq)) {
        if (!xfade_reclaim_sw_thread(pcmq)) {
            XFADE_GUARD_FAILURE(27u,(uint32_t)pcmq); xfade_reclaim_fail_safe(pcmq);
            }
    }
    return rc;
}

/* Hook @ 0x23fdf4 inside TPCMQUEUE (replaces bl 0x249a08, with 0x23fdfc NOP'd):
 * Advances AudioEngine sample position once per consumed chunk (using exact decoded
 * slot frames, and skipping post-EOF Track A drain slots after 0x24b544 zeroed Track B's
 * counter), and keeps tpcmq[0xc8]=1 whenever another state-8 slot is ready in PCMQueue
 * so hardware I2S DMA (232.2 ms) stays 100% topped up instead of starving between wakes.
 */
void hook_xfade_advance(void *engine, uint32_t nominal_frames) {
    TRANSITION(4u,engine,nominal_frames,0u,0u);
    int engine_ok = xfade_guard_sdram_span_ok((uint32_t)engine, XFADE_ENGINE_MIN_EXTENT, 3u);
    uint8_t *tpcmq = engine_ok ? *(uint8_t **)((uint8_t *)engine + 0x2e5cu) : (uint8_t *)0;
    int tpcmq_ok = xfade_guard_sdram_span_ok((uint32_t)tpcmq, XFADE_TPCMQUEUE_MIN_EXTENT, 3u);
    if (!ui_is_up() || !xfade_bss_ready() || (!xfade_is_active() && g_xfade_ever_configured == 0u)) {
        ((void (*)(void *, uint32_t))0x00249a08u)(engine, nominal_frames);
        if (tpcmq_ok)
            tpcmq[0xc8u] = 0u;
        return;
    }
    if (g_xfade_mode1_passthrough) {
        g_xfade_mode1_passthrough = 0u;
        g_xfade_cur_slot_valid = 0u;
        g_xfade_cur_tail_pumped = 0u;
        ((void (*)(void *, uint32_t))0x00249a08u)(engine, nominal_frames);
        if (tpcmq_ok)
            tpcmq[0xc8u] = 0u;
        return;
    }
    uint8_t had_valid = g_xfade_cur_slot_valid;
    uint8_t was_tail_pumped = g_xfade_cur_tail_pumped;
    g_xfade_cur_slot_valid = 0u;
    g_xfade_cur_tail_pumped = 0u;
    if (had_valid) {
        if (!g_xfade_cur_after_a_eof && !was_tail_pumped && !g_xfade_eoq_draining) {
            uint32_t adv = (g_xfade_cur_in_frames != 0u) ? g_xfade_cur_in_frames : nominal_frames;
            ((void (*)(void *, uint32_t))0x00249a08u)(engine, adv);
        }
    }
    uint8_t more = 0u;
    if (tpcmq_ok && tpcmq[0x65u] == 0u) {
        uint8_t *pcmq = *(uint8_t **)(tpcmq + 0x5cu);
        uint32_t sbase_addr = 0u, nslots = 0u, idx4 = 0u;
        if (xfade_guard_pcmq_desc_ok((uint32_t)pcmq, &sbase_addr, &nslots, &idx4)) {
            const uint8_t *sbase = (const uint8_t *)sbase_addr;
            if (sbase[idx4 * 28u + 16u] == 8u)
                more = 1u;
            if (more == 0u && had_valid != 0u && g_xfade_stream.ring_filled > 0u) {
                uint32_t cpsr = xfade_irq_save();
                const xfade_trk_meta_t *pm = &g_xfade_trk[g_xfade_play_gen & 3u];
                int tail_ready = (g_xfade_eoq_draining != 0u ||
                                  (g_xfade_play_gen != 0u && pm->gen == g_xfade_play_gen &&
                                   pm->eof_latched != 0u && pm->rem_slots == 0u));
                if (tail_ready) {
                    uint32_t idx0 = *(const volatile uint32_t *)(pcmq + 0x00u);
                    uint32_t idx5 = *(const volatile uint32_t *)(pcmq + 0x14u);
                    if (idx0 == idx5)
                        more = 1u;
                }
                xfade_irq_restore(cpsr);
            }
        } else if (pcmq != (uint8_t *)0 &&
                   (g_xfade_disabled_gen == 0u || g_xfade_play_gen != g_xfade_disabled_gen)) {
            do { XFADE_GUARD_FAILURE(22u,0u); g_xfade_diag.bounds_errors += 1u; XFADE_SKIP(11u); } while (0);
            g_xfade_disabled_gen = g_xfade_play_gen;
        }
    }
    if (g_xfade_eoq_draining != 0u && g_xfade_stream.ring_filled == 0u && more == 0u) {
        g_xfade_eoq_draining = 0u;
        xfade_stream_reset(&g_xfade_stream);
        g_xfade_diag.state = XFADE_IDLE;
    }
#ifdef TRANSITION_TRACE
    if (g_xfade_stream.ring_filled) transition_trace.pending_gen=g_xfade_play_gen;
    else transition_trace.pending_gen=0u;
    transition_trace.retire_gen=g_xfade_play_gen;
#endif
    TRANSITION(5u,tpcmq,more,g_xfade_play_gen,g_xfade_stream.ring_filled);
    if (tpcmq_ok)
        tpcmq[0xc8u] = more;
}
#ifdef TRANSITION_TRACE
int hook_transition_pcmq_wait(void *wait) {
    incident_wait((uint32_t)wait,0u,0u);
    TRANSITION(11u,wait,0u,0u,0u);
    int rc=((int (*)(void *))0x002353b0u)(wait);
    incident_wait((uint32_t)wait,1u,rc);
    if(ui_is_up() && xfade_bss_ready()) {
        transition_trace.wake_gen=g_xfade_play_gen;
        TRANSITION(12u,wait,rc,g_xfade_play_gen,g_xfade_stream.ring_filled);
    }
    return rc;
}
#endif
#endif /* PATCH_CROSSFADE */

/* About is queried before UI commitment. Use only bounded stack storage and
 * ROM constants here; preserve the historical "1.3 Snappy X.Y.Z Video" format.
 * The stock caller supplies a 100-byte C-string buffer. Never modify it. */
void hook_about_version(char *cstr, void *pstr_out, uint32_t max_len) {
    char text[100];
    const char *suffix = " " SNAPPY_VERSION_STR;
    uint32_t n = 0u;
    while (n < sizeof(text) - 1u && cstr[n] != '\0') {
        text[n] = cstr[n];
        n++;
    }
    text[n] = '\0';
    uint32_t i = 0u;
    if (n >= sizeof(" " SNAPPY_VERSION_STR) - 1u) {
        while (i < sizeof(" " SNAPPY_VERSION_STR) - 1u &&
               text[n - (sizeof(" " SNAPPY_VERSION_STR) - 1u) + i] == suffix[i]) i++;
    }
    if (i != sizeof(" " SNAPPY_VERSION_STR) - 1u && n + sizeof(" " SNAPPY_VERSION_STR) <= sizeof(text)) {
        for (i = 0u; i < sizeof(" " SNAPPY_VERSION_STR); i++) text[n + i] = suffix[i];
    }
    STOCK_CSTR_TO_PSTR(text, pstr_out, max_len);
}

#ifdef PATCH_BOOT_GUARD
/* Hook @ 0x0002dc (replaces bl 0x000330 in Reset): pure pass-through to stock 0x000330. */
void hook_boot_guard_early(void) {
    ((void (*)(void))0x00000330u)();
}

/* Hook @ 0x289e94 (replaces bl 0x277128 in CPU IRQ handler): pure pass-through to stock. */
void *hook_irq_dispatch(uint32_t *frame) {
    return STOCK_IRQ_DISP(frame);
}
#endif /* PATCH_BOOT_GUARD */

#ifdef PATCH_FAST_QUEUE
#define STOCK_FQ_LOCK    ((uint32_t (*)(void *))0x000a7200)
#define STOCK_FQ_UNLOCK  ((uint32_t (*)(void *))0x000b9f20)
#define STOCK_FQ_CLEAR48 ((void (*)(void *))0x001137c4)

static uint8_t SNAPPY_INIT_ZERO g_fq_active;
static void   *g_fq_cleared_pl SNAPPY_INIT_ZERO;

uint32_t hook_fq_enter(void *tdat) {
    if (ui_is_up()) {
        g_fq_active = 1u;
        g_fq_cleared_pl = (void *)0;
    }
    return STOCK_FQ_LOCK(tdat);
}

uint32_t hook_fq_exit(void *tdat) {
    if (ui_is_up()) {
        g_fq_active = 0u;
        g_fq_cleared_pl = (void *)0;
    }
    return STOCK_FQ_UNLOCK(tdat);
}

void hook_fq_clear48(void *pl) {
    if (ui_is_up() && g_fq_active) {
        if (pl == g_fq_cleared_pl) {
            return;
        }
        STOCK_FQ_CLEAR48(pl);
        g_fq_cleared_pl = pl;
        return;
    }
    STOCK_FQ_CLEAR48(pl);
}
#endif /* PATCH_FAST_QUEUE */
#ifdef PATCH_ALBUMS_CACHE
#define STOCK_DB_QUERY_CAT ((int (*)(void *, uint32_t, uint32_t, uint32_t))0x000d080cu)
#define STOCK_DB_LOAD_ITDB ((int (*)(void *))0x000e4578u)

static uint32_t alb_read_prefs_sig(uint8_t *sdb) {
    if (!is_sdram_ptr(sdb))
        return 0u;
    uint8_t *pdata = *(uint8_t **)(sdb + 0xca0u);
    if (!is_sdram_ptr(pdata))
        return 0u;
    /* Capture Compilations (0xb50), main/music menu mask (0xb0c), and extra flags (0xb57) */
    uint32_t sig = (uint32_t)pdata[0xb50u] | ((uint32_t)pdata[0xb57u] << 8);
    sig ^= *(const uint32_t *)(pdata + 0xb0cu);
    return sig;
}

static int alb_is_unfiltered_all(uint8_t *db) {
    return is_sdram_ptr(db) &&
           *(const int32_t *)(db + 0x0cu) == -1 &&
           *(const int32_t *)(db + 0x10u) == -1 &&
           *(const int32_t *)(db + 0x14u) == -1 &&
           *(const uint16_t *)(db + 0x028u) == 0u &&
           *(const uint16_t *)(db + 0x228u) == 0u &&
           *(const uint16_t *)(db + 0x628u) == 0u &&
           *(const uint8_t *)(db + 0xc95u) == 0u
#if defined(PATCH_LIKED) || defined(PATCH_SHUFFLELIKED) || defined(PATCH_HOLDSELECT)
           && g_track_filter == FILTER_NONE
#endif
           ;
}

/* Hook @ 0x09df14 (bl 0xe4578): bump monotonic DB load-generation counter on every DB load/parse */
static void alb_invalidate_on_usb_eject(void) {
    g_alb_db_load_gen++;
    g_alb_stamp_valid = 0u;
#ifdef PATCH_CROSSFADE
    if (xfade_bss_ready())
        g_xfade_pdata = (uint8_t *)0;
#endif
}

int hook_alb_db_load(void *sdb) {
    if (ui_is_up()) {
        g_alb_db_load_gen++;
        g_alb_stamp_valid = 0u;
    }
#ifdef PATCH_MAIN_PLAYLISTS
    int r = STOCK_DB_LOAD_ITDB(sdb);
    if (ui_is_up()) {
        uint8_t *db = get_np_db();
        if (is_sdram_ptr(db)) {
            mpl_bump_db_load_gen();
            {
                uint32_t mpl_vis = mpl_refresh_from_db(db);
                g_mpl_refresh_count++;
                g_mpl_last_vis_mask = mpl_vis;
#ifdef TRANSITION_TRACE
                TRANSITION(30, MPL_TR_REFRESH, (uint32_t)db, g_mpl_last_scanned, mpl_vis);
                TRANSITION(30, MPL_TR_STOCK, g_mpl_last_slot_count, g_mpl_last_titles_ok,
                            g_mpl_last_scanned);
                for (uint32_t q = 0u; q < 3u; q++)
                    TRANSITION(30, 6u, g_mpl_samp[q][0], g_mpl_samp[q][1], g_mpl_samp[q][2]);
                TRANSITION(30, 7u, g_mpl_form_hits, 0u, 0u);
#endif
                if (mpl_vis != 0u)
                    g.main_menu_reloaded = 0u;
            }
        }
    }
    return r;
#else
#line 7198
    return STOCK_DB_LOAD_ITDB(sdb);
#endif
#line 7199
}

/* Hook @ 0x0b50bc (bl 0xa3450 in DB close/reset): bump DB load-generation & clear as stock */
void hook_alb_db_close_clr(uint8_t *db) {
    if (ui_is_up()) {
        g_alb_db_load_gen++;
        g_alb_stamp_valid = 0u;
    }
    STOCK_DB_CLR_TRACK(db);
}

/* Hook @ 0x1670f0 (bl 0xa3450 in Prefs/Menu/Compilations/Sort change): bump prefs-gen & clear as stock */
void hook_alb_prefs_clr(uint8_t *db) {
    if (ui_is_up()) {
        g_alb_prefs_gen++;
        g_alb_stamp_valid = 0u;
#ifdef PATCH_CROSSFADE
        if (xfade_bss_ready())
            g_xfade_pdata = (uint8_t *)0;
#endif
    }
    STOCK_DB_CLR_TRACK(db);
}

/* Hook @ 0x09deb0 (bl 0xd080c in DB::GetAlbumCount): stamp All-Albums cache when built */
int hook_9deb0_albums_query(uint8_t *db, uint32_t a1, uint32_t a2, uint32_t a3) {
    if (!ui_is_up())
        return STOCK_DB_QUERY_CAT(db, a1, a2, a3);
#ifdef TRANSITION_TRACE
    g_query_active=g_browse_active;g_query_candidates=0u;g_query_stock_rejects=0u;
    g_query_key_rejects=0u;g_query_first_reject=0u;
#endif
    browse_incident(5u,(uint32_t)db,a1,a2,a3);
    int was_empty = (is_sdram_ptr(db) && *(const uint32_t *)(db + 0xc60u) == 0u);
    int r = STOCK_DB_QUERY_CAT(db, a1, a2, a3);
    uint32_t stock_count=is_sdram_span(db,0xc70u)?*(const uint32_t *)(db+0xc6cu):0u;
    (void)stock_count;
#ifdef TRANSITION_TRACE
    g_query_active=0u;
#endif
#ifdef PATCH_ALBUM_ARTIST
    if (r == 0 && was_empty) {
#ifdef PATCH_ALBUM_ROWS
        cover_begin(db);
#endif
        int is_artist_view = (*(const uint16_t *)(db + 0x228u) != 0u)
#ifdef PATCH_HOLDSELECT
            || (g_track_filter == FILTER_ARTIST)
#endif
            ;
        if (g_track_filter == FILTER_RECENTLY_ADDED)
            alb_sort_recently_added(db);
        else if (is_artist_view)
            alb_sort_artist_albums_by_year(db);
        else
            alb_sort_top_albums_unified(db);
#ifdef PATCH_ALBUM_ROWS
        cover_start();
#endif
    }
#else
    (void)was_empty;
#endif
    if (r == 0 && alb_is_unfiltered_all(db)) {
        uint32_t c60 = *(const uint32_t *)(db + 0xc60u);
        uint8_t *sdb = STOCK_DB_UNWRAP(db);
        if (c60 != 0u && is_sdram_ptr(sdb)) {
            g_alb_stamp.db_ptr      = (uint32_t)db;
            g_alb_stamp.pl_ptr      = *(const uint32_t *)(db + 0x04u);
            g_alb_stamp.tdat_ptr    = *(const uint32_t *)(sdb + 0xcf8u);
            g_alb_stamp.db_load_gen = g_alb_db_load_gen;
            g_alb_stamp.liked_gen   = g_alb_liked_gen;
            g_alb_stamp.prefs_gen   = g_alb_prefs_gen;
            g_alb_stamp.prefs_sig   = alb_read_prefs_sig(sdb);
            g_alb_stamp.c60_ptr     = c60;
            g_alb_stamp_valid       = 1u;
        }
    }
    browse_incident(6u,(uint32_t)db,r,a2,stock_count);
    return r;
}

/* Hook @ 0x091574 (bl 0xa3450 in DB::SelectPlaylist):
 * Only preserve db+0xc60/0xc6c when EVERY stamp field matches (db, playlist, tdat,
 * monotonic db_load_gen, liked_gen, prefs_gen, prefs_sig, c60 ptr, and unfiltered -1/-1/-1/0).
 * On ANY mismatch, clear as stock via 0xa3450 and invalidate stamp.
 */
void hook_91574_clr_albums(uint8_t *db) {
    if (!ui_is_up()) {
        STOCK_DB_CLR_TRACK(db);
        return;
    }
    if (g_alb_stamp_valid && alb_is_unfiltered_all(db)) {
        uint32_t c60 = *(const uint32_t *)(db + 0xc60u);
        uint8_t *sdb = STOCK_DB_UNWRAP(db);
        if (c60 != 0u && is_sdram_ptr(sdb) &&
            (uint32_t)db == g_alb_stamp.db_ptr &&
            *(const uint32_t *)(db + 0x04u) == g_alb_stamp.pl_ptr &&
            *(const uint32_t *)(sdb + 0xcf8u) == g_alb_stamp.tdat_ptr &&
            g_alb_db_load_gen == g_alb_stamp.db_load_gen &&
            g_alb_liked_gen == g_alb_stamp.liked_gen &&
            g_alb_prefs_gen == g_alb_stamp.prefs_gen &&
            alb_read_prefs_sig(sdb) == g_alb_stamp.prefs_sig &&
            c60 == g_alb_stamp.c60_ptr) {
            *(int32_t *)(db + 0x18u) = -1;
            *(uint16_t *)(db + 0x628u) = 0u;
            return;
        }
    }
    g_alb_stamp_valid = 0u;
    STOCK_DB_CLR_TRACK(db); /* 0xa3450: real DB_CLR_ALBUMS */
}
#endif /* PATCH_ALBUMS_CACHE */
#ifdef PATCH_COLLATION
/*
 * Fast-path replacement for 0x092454 (sole caller: 0x091c50), which in stock
 * wraps 0x0b7ce8 -> 0x123880 -> 0x2542b0(0x108d33f8, ch, 1) >> 16.
 *
 * Bit-for-bit identical to stock primary-weight collation:
 *   - coll_tbl_obj @ 0x108d33f8: tbl = [0], tbl_len = [4] (signed int32)
 *   - w(ch) = (ch < tbl_len) ? (tbl[ch] >> 16) : ch
 *   - zero weights are ignorable (skipped)
 *   - identical adjacent code units (ch1 == ch2) cancel out identically
 *     whether ignorable or non-ignorable, avoiding table loads on shared prefixes.
 */
int __attribute__((naked)) hook_coll_cmp_092454(
    const uint16_t *s1 __attribute__((unused)),
    uint32_t len1 __attribute__((unused)),
    const uint16_t *s2 __attribute__((unused)),
    uint32_t len2 __attribute__((unused))) {
    __asm__ volatile(
        "push   {r0, r1, r2, r3, lr}\n\t"
        "bl     ui_is_up\n\t"
        "cmp    r0, #0\n\t"
        "pop    {r0, r1, r2, r3, lr}\n\t"
        "bne    0f\n\t"
        "push   {r4, r5, lr}\n\t"
        "ldr    pc, =0x00092458\n\t"
        "0:\n\t"
        "push   {r4, r5, r6, r7}\n\t"
        "ldr    r4, =0x108d33f8\n\t"
        "add    r1, r0, r1, lsl #1\n\t"
        "add    r3, r2, r3, lsl #1\n\t"
        "ldmia  r4, {r4, r5}\n\t"

        "1:\n\t"
        "cmp    r0, r1\n\t"
        "bhs    5f\n\t"
        "cmp    r2, r3\n\t"
        "bhs    6f\n\t"
        "ldrh   r6, [r0], #2\n\t"
        "ldrh   r7, [r2], #2\n\t"
        "cmp    r6, r7\n\t"
        "beq    1b\n\t"

        "cmp    r6, r5\n\t"
        "ldrlt  r6, [r4, r6, lsl #2]\n\t"
        "lsrlt  r6, r6, #16\n\t"
        "cmp    r6, #0\n\t"
        "subeq  r2, r2, #2\n\t"
        "beq    2f\n\t"

        "cmp    r7, r5\n\t"
        "ldrlt  r7, [r4, r7, lsl #2]\n\t"
        "lsrlt  r7, r7, #16\n\t"
        "cmp    r7, #0\n\t"
        "beq    3f\n\t"

        "cmp    r6, r7\n\t"
        "beq    1b\n\t"
        "mvnlo  r0, #0\n\t"
        "movhi  r0, #1\n\t"
        "pop    {r4, r5, r6, r7}\n\t"
        "bx     lr\n\t"

        "2:\n\t"
        "cmp    r0, r1\n\t"
        "bhs    5f\n\t"
        "ldrh   r6, [r0], #2\n\t"
        "cmp    r6, r5\n\t"
        "ldrlt  r6, [r4, r6, lsl #2]\n\t"
        "lsrlt  r6, r6, #16\n\t"
        "cmp    r6, #0\n\t"
        "beq    2b\n\t"

        "3:\n\t"
        "cmp    r2, r3\n\t"
        "bhs    4f\n\t"
        "ldrh   r7, [r2], #2\n\t"
        "cmp    r7, r5\n\t"
        "ldrlt  r7, [r4, r7, lsl #2]\n\t"
        "lsrlt  r7, r7, #16\n\t"
        "cmp    r7, #0\n\t"
        "beq    3b\n\t"

        "cmp    r6, r7\n\t"
        "beq    1b\n\t"
        "mvnlo  r0, #0\n\t"
        "movhi  r0, #1\n\t"
        "pop    {r4, r5, r6, r7}\n\t"
        "bx     lr\n\t"

        "4:\n\t"
        "mov    r0, #1\n\t"
        "pop    {r4, r5, r6, r7}\n\t"
        "bx     lr\n\t"

        "5:\n\t"
        "cmp    r2, r3\n\t"
        "bhs    7f\n\t"
        "ldrh   r7, [r2], #2\n\t"
        "cmp    r7, r5\n\t"
        "ldrlt  r7, [r4, r7, lsl #2]\n\t"
        "lsrlt  r7, r7, #16\n\t"
        "cmp    r7, #0\n\t"
        "beq    5b\n\t"
        "mvn    r0, #0\n\t"
        "pop    {r4, r5, r6, r7}\n\t"
        "bx     lr\n\t"

        "6:\n\t"
        "cmp    r0, r1\n\t"
        "bhs    7f\n\t"
        "ldrh   r6, [r0], #2\n\t"
        "cmp    r6, r5\n\t"
        "ldrlt  r6, [r4, r6, lsl #2]\n\t"
        "lsrlt  r6, r6, #16\n\t"
        "cmp    r6, #0\n\t"
        "beq    6b\n\t"
        "mov    r0, #1\n\t"
        "pop    {r4, r5, r6, r7}\n\t"
        "bx     lr\n\t"

        "7:\n\t"
        "mov    r0, #0\n\t"
        "pop    {r4, r5, r6, r7}\n\t"
        "bx     lr\n\t"
        ".ltorg\n\t"
    );
}
#endif /* PATCH_COLLATION */
#ifdef PATCH_FAST_SCROLL
static uint8_t SNAPPY_INIT_ZERO g_dscroll_valid;
static uint8_t SNAPPY_INIT_ZERO g_dscroll_clip_active;
static uint8_t __attribute__((used)) SNAPPY_INIT_ZERO g_dscroll_suppress_fill;
static uint8_t SNAPPY_INIT_ZERO g_dscroll_disable;
#endif

#ifdef PATCH_FAST_DRAW
/*
 * Fast FillRect copy mode (0/4) hooked at 0x121268 (inside 0x1210a0).
 * Live regs at 0x121268:
 *   r0 = fill word (byte-swapped), r4 = row ptr (4B-aligned), r5 = row count,
 *   r6 = left mask, r7 = right mask, r8 = span words (>= 1), sl = stride adj.
 * Stack frame pushed at 0x1210a0: {r3, r4, r5, r6, r7, r8, r9, sl, fp, lr}.
 */
void __attribute__((naked)) hook_fast_fillrect_copy(void) {
    __asm__ volatile(
        "push   {r0, lr}\n\t"
        "bl     ui_is_up\n\t"
        "cmp    r0, #0\n\t"
        "pop    {r0, lr}\n\t"
        "bne    4f\n\t"
        "cmp    r5, #0\n\t"
        "ldrne  pc, =0x00121220\n\t"
        "pop    {r3, r4, r5, r6, r7, r8, r9, sl, fp, pc}\n\t"
        "4:\n\t"
        "cmp    r5, #0\n\t"
        "popeq  {r3, r4, r5, r6, r7, r8, r9, sl, fp, pc}\n\t"
#ifdef PATCH_FAST_SCROLL
        "ldr    r2, =g_dscroll_suppress_fill\n\t"
        "ldrb   r3, [r2]\n\t"               /* suppress_fill (one-shot, 216-line list erase only) */
        "cmp    r3, #0\n\t"
        "beq    0f\n\t"
        "cmp    r5, #216\n\t"
        "bne    0f\n\t"
        "mov    r3, #0\n\t"
        "strb   r3, [r2]\n\t"
        "pop    {r3, r4, r5, r6, r7, r8, r9, sl, fp, pc}\n\t"
        "0:\n\t"
#endif
#ifdef PATCH_VREC
        "ldr    r2, =0x60005010\n\t"
        "ldr    r2, [r2]\n\t"
        "ldr    r3, =g_vrec_t0_fill\n\t"
        "str    r2, [r3]\n\t"
#endif
        "and    r9, r0, r6\n\t"             /* left_val  = r0 & left_mask  */
        "and    fp, r0, r7\n\t"             /* right_val = r0 & right_mask */
        "mov    r2, r0\n\t"
        "mov    r3, r0\n\t"
        "mov    ip, r0\n\t"
        "sub    r8, r8, #1\n\t"             /* r8 = middle full-word count */

        "1:\n\t"
        "ldr    lr, [r4]\n\t"
        "bic    lr, lr, r6\n\t"
        "orr    lr, lr, r9\n\t"
        "str    lr, [r4]\n\t"
        "add    r1, r4, #4\n\t"

        "mov    lr, r8\n\t"
        "cmp    lr, #8\n\t"
        "blt    3f\n\t"
        "2:\n\t"
        "stmia  r1!, {r0, r2, r3, ip}\n\t"
        "stmia  r1!, {r0, r2, r3, ip}\n\t"
        "sub    lr, lr, #8\n\t"
        "cmp    lr, #8\n\t"
        "bge    2b\n\t"
        "3:\n\t"
        "cmp    lr, #4\n\t"
        "stmgeia r1!, {r0, r2, r3, ip}\n\t"
        "subge  lr, lr, #4\n\t"
        "cmp    lr, #2\n\t"
        "stmgeia r1!, {r0, r2}\n\t"
        "subge  lr, lr, #2\n\t"
        "cmp    lr, #1\n\t"
        "strge  r0, [r1], #4\n\t"

        "ldr    lr, [r1]\n\t"
        "bic    lr, lr, r7\n\t"
        "orr    lr, lr, fp\n\t"
        "str    lr, [r1]\n\t"
        "add    r4, r1, sl\n\t"
        "subs   r5, r5, #1\n\t"
        "bne    1b\n\t"
#ifdef PATCH_VREC
        "ldr    r0, =0x60005010\n\t"
        "ldr    r0, [r0]\n\t"
        "ldr    r1, =g_vrec_t0_fill\n\t"
        "ldr    r1, [r1]\n\t"
        "sub    r0, r0, r1\n\t"
        "ldr    r1, =g_vrec_acc\n\t"
        "ldr    r2, [r1, #12]\n\t"          /* fill_us */
        "add    r2, r2, r0\n\t"
        "str    r2, [r1, #12]\n\t"
        "ldr    r2, [r1, #24]\n\t"          /* fill_cnt */
        "add    r2, r2, #1\n\t"
        "str    r2, [r1, #24]\n\t"
#endif
        "pop    {r3, r4, r5, r6, r7, r8, r9, sl, fp, pc}\n\t"
        ".ltorg\n\t"
    );
}

/*
 * Fast 4bpp->RGB565 glyph blit OR mode (1) hooked at 0x109b24 (inside 0x109758).
 * Live regs: r1 = pal[16], r4 = dst, r5 = height, r6 = src, sl = width, fp = src_stride.
 * Stack: [sp, #24] = init_shift (4 or 0), [sp, #32] = dst_row_pad.
 * Epilogue: add sp, sp, #36; pop {r4..fp, pc}.
 */
void __attribute__((naked)) hook_fast_glyph_or(void) {
    __asm__ volatile(
        "push   {r1, lr}\n\t"
        "bl     ui_is_up\n\t"
        "cmp    r0, #0\n\t"
        "pop    {r1, lr}\n\t"
        "bne    5f\n\t"
        "cmp    r5, #0\n\t"
        "ldrgt  pc, =0x00109a28\n\t"
        "ldr    pc, =0x00109924\n\t"
        "5:\n\t"
        "cmp    r5, #0\n\t"
        "ble    9f\n\t"
        "cmp    sl, #0\n\t"
        "ble    9f\n\t"
#ifdef PATCH_VREC
        "ldr    r0, =0x60005010\n\t"
        "ldr    r0, [r0]\n\t"
        "ldr    r2, =g_vrec_t0_glyph\n\t"
        "str    r0, [r2]\n\t"
#endif
        "ldrh   r9, [r1]\n\t"               /* r9 == 0 iff pal[0] == 0x0000 (no-op for OR) */

        "1:\n\t"
        "ldrb   r0, [r6]\n\t"
        "ldr    r3, [sp, #24]\n\t"
        "add    r2, r6, #1\n\t"
        "mov    ip, sl\n\t"
        "tst    r4, #3\n\t"
        "beq    2f\n\t"
        /* Misaligned leading pixel */
        "lsr    r7, r0, r3\n\t"
        "and    r7, r7, #15\n\t"
        "add    r7, r1, r7, lsl #1\n\t"
        "ldrh   r7, [r7]\n\t"
        "ldrh   lr, [r4]\n\t"
        "cmp    r3, #0\n\t"
        "moveq  r3, #4\n\t"
        "orr    lr, lr, r7\n\t"
        "strh   lr, [r4], #2\n\t"
        "ldreqb r0, [r2], #1\n\t"
        "movne  r3, #0\n\t"
        "sub    ip, ip, #1\n\t"

        "2:\n\t"
        "cmp    ip, #1\n\t"
        "bls    6f\n\t"
        "cmp    r3, #0\n\t"
        "beq    4f\n\t"

        /* Even nibble alignment (r3 == 4): 1 src byte = 2 dst pixels */
        "3:\n\t"
        "orrs   lr, r0, r9\n\t"             /* skip if byte == 0 && pal[0] == 0x0000 */
        "addeq  r4, r4, #4\n\t"
        "beq    31f\n\t"
        "lsr    r7, r0, #4\n\t"
        "and    r8, r0, #15\n\t"
        "add    r7, r1, r7, lsl #1\n\t"
        "add    r8, r1, r8, lsl #1\n\t"
        "ldrh   r7, [r7]\n\t"
        "ldrh   r8, [r8]\n\t"
        "ldr    lr, [r4]\n\t"
        "orr    r7, r7, r8, lsl #16\n\t"
        "orr    lr, lr, r7\n\t"
        "str    lr, [r4], #4\n\t"
        "31:\n\t"
        "subs   ip, ip, #2\n\t"
        "ldrneb r0, [r2], #1\n\t"
        "cmp    ip, #1\n\t"
        "bhi    3b\n\t"
        "b      6f\n\t"

        /* Odd nibble alignment (r3 == 0): low(r0), then high(*r2++) */
        "4:\n\t"
        "and    r7, r0, #15\n\t"
        "ldrb   r0, [r2], #1\n\t"
        "lsr    r8, r0, #4\n\t"
        "add    r7, r1, r7, lsl #1\n\t"
        "add    r8, r1, r8, lsl #1\n\t"
        "ldrh   r7, [r7]\n\t"
        "ldrh   r8, [r8]\n\t"
        "ldr    lr, [r4]\n\t"
        "orr    r7, r7, r8, lsl #16\n\t"
        "orr    lr, lr, r7\n\t"
        "str    lr, [r4], #4\n\t"
        "sub    ip, ip, #2\n\t"
        "cmp    ip, #1\n\t"
        "bhi    4b\n\t"

        /* Trailing 1 pixel if ip == 1 */
        "6:\n\t"
        "cmp    ip, #0\n\t"
        "beq    7f\n\t"
        "lsr    r0, r0, r3\n\t"
        "and    r0, r0, #15\n\t"
        "add    r0, r1, r0, lsl #1\n\t"
        "ldrh   r0, [r0]\n\t"
        "ldrh   r2, [r4]\n\t"
        "orr    r0, r2, r0\n\t"
        "strh   r0, [r4], #2\n\t"

        "7:\n\t"
        "ldr    r3, [sp, #32]\n\t"
        "add    r6, r6, fp\n\t"
        "subs   r5, r5, #1\n\t"
        "add    r4, r4, r3\n\t"
        "bgt    1b\n\t"
#ifdef PATCH_VREC
        "ldr    r0, =0x60005010\n\t"
        "ldr    r0, [r0]\n\t"
        "ldr    r2, =g_vrec_t0_glyph\n\t"
        "ldr    r2, [r2]\n\t"
        "sub    r0, r0, r2\n\t"
        "ldr    r2, =g_vrec_acc\n\t"
        "ldr    r3, [r2, #8]\n\t"           /* glyph_us */
        "add    r3, r3, r0\n\t"
        "str    r3, [r2, #8]\n\t"
        "ldr    r3, [r2, #20]\n\t"          /* glyph_cnt */
        "add    r3, r3, #1\n\t"
        "str    r3, [r2, #20]\n\t"
#endif

        "9:\n\t"
        "add    sp, sp, #36\n\t"
        "pop    {r4, r5, r6, r7, r8, r9, sl, fp, pc}\n\t"
        ".ltorg\n\t"
    );
}

/*
 * Fast 4bpp->RGB565 glyph blit AND mode (2) hooked at 0x109c2c (inside 0x109758).
 * Live regs: r1 = pal[16], r4 = dst, r5 = height, r6 = src, sl = width, fp = src_stride.
 */
void __attribute__((naked)) hook_fast_glyph_and(void) {
    __asm__ volatile(
        "push   {r1, lr}\n\t"
        "bl     ui_is_up\n\t"
        "cmp    r0, #0\n\t"
        "pop    {r1, lr}\n\t"
        "bne    5f\n\t"
        "cmp    r5, #0\n\t"
        "ldrgt  pc, =0x00109b30\n\t"
        "ldr    pc, =0x00109924\n\t"
        "5:\n\t"
        "cmp    r5, #0\n\t"
        "ble    9f\n\t"
        "cmp    sl, #0\n\t"
        "ble    9f\n\t"
#ifdef PATCH_VREC
        "ldr    r0, =0x60005010\n\t"
        "ldr    r0, [r0]\n\t"
        "ldr    r2, =g_vrec_t0_glyph\n\t"
        "str    r0, [r2]\n\t"
#endif
        "ldrh   r9, [r1]\n\t"
        "add    r9, r9, #1\n\t"
        "cmp    r9, #0x10000\n\t"
        "moveq  r9, #0\n\t"                 /* r9 == 0 iff pal[0] == 0xFFFF (no-op for AND) */
        "movne  r9, #1\n\t"

        "1:\n\t"
        "ldrb   r0, [r6]\n\t"
        "ldr    r3, [sp, #24]\n\t"
        "add    r2, r6, #1\n\t"
        "mov    ip, sl\n\t"
        "tst    r4, #3\n\t"
        "beq    2f\n\t"
        /* Misaligned leading pixel */
        "lsr    r7, r0, r3\n\t"
        "and    r7, r7, #15\n\t"
        "add    r7, r1, r7, lsl #1\n\t"
        "ldrh   r7, [r7]\n\t"
        "ldrh   lr, [r4]\n\t"
        "cmp    r3, #0\n\t"
        "moveq  r3, #4\n\t"
        "and    lr, lr, r7\n\t"
        "strh   lr, [r4], #2\n\t"
        "ldreqb r0, [r2], #1\n\t"
        "movne  r3, #0\n\t"
        "sub    ip, ip, #1\n\t"

        "2:\n\t"
        "cmp    ip, #1\n\t"
        "bls    6f\n\t"
        "cmp    r3, #0\n\t"
        "beq    4f\n\t"

        /* Even nibble alignment (r3 == 4): 1 src byte = 2 dst pixels */
        "3:\n\t"
        "orrs   lr, r0, r9\n\t"             /* skip if byte == 0 && pal[0] == 0xFFFF */
        "addeq  r4, r4, #4\n\t"
        "beq    31f\n\t"
        "lsr    r7, r0, #4\n\t"
        "and    r8, r0, #15\n\t"
        "add    r7, r1, r7, lsl #1\n\t"
        "add    r8, r1, r8, lsl #1\n\t"
        "ldrh   r7, [r7]\n\t"
        "ldrh   r8, [r8]\n\t"
        "ldr    lr, [r4]\n\t"
        "orr    r7, r7, r8, lsl #16\n\t"
        "and    lr, lr, r7\n\t"
        "str    lr, [r4], #4\n\t"
        "31:\n\t"
        "subs   ip, ip, #2\n\t"
        "ldrneb r0, [r2], #1\n\t"
        "cmp    ip, #1\n\t"
        "bhi    3b\n\t"
        "b      6f\n\t"

        /* Odd nibble alignment (r3 == 0): low(r0), then high(*r2++) */
        "4:\n\t"
        "and    r7, r0, #15\n\t"
        "ldrb   r0, [r2], #1\n\t"
        "lsr    r8, r0, #4\n\t"
        "add    r7, r1, r7, lsl #1\n\t"
        "add    r8, r1, r8, lsl #1\n\t"
        "ldrh   r7, [r7]\n\t"
        "ldrh   r8, [r8]\n\t"
        "ldr    lr, [r4]\n\t"
        "orr    r7, r7, r8, lsl #16\n\t"
        "and    lr, lr, r7\n\t"
        "str    lr, [r4], #4\n\t"
        "sub    ip, ip, #2\n\t"
        "cmp    ip, #1\n\t"
        "bhi    4b\n\t"

        /* Trailing 1 pixel if ip == 1 */
        "6:\n\t"
        "cmp    ip, #0\n\t"
        "beq    7f\n\t"
        "lsr    r0, r0, r3\n\t"
        "and    r0, r0, #15\n\t"
        "add    r0, r1, r0, lsl #1\n\t"
        "ldrh   r0, [r0]\n\t"
        "ldrh   r2, [r4]\n\t"
        "and    r0, r2, r0\n\t"
        "strh   r0, [r4], #2\n\t"

        "7:\n\t"
        "ldr    r3, [sp, #32]\n\t"
        "add    r6, r6, fp\n\t"
        "subs   r5, r5, #1\n\t"
        "add    r4, r4, r3\n\t"
        "bgt    1b\n\t"
#ifdef PATCH_VREC
        "ldr    r0, =0x60005010\n\t"
        "ldr    r0, [r0]\n\t"
        "ldr    r2, =g_vrec_t0_glyph\n\t"
        "ldr    r2, [r2]\n\t"
        "sub    r0, r0, r2\n\t"
        "ldr    r2, =g_vrec_acc\n\t"
        "ldr    r3, [r2, #8]\n\t"           /* glyph_us */
        "add    r3, r3, r0\n\t"
        "str    r3, [r2, #8]\n\t"
        "ldr    r3, [r2, #20]\n\t"          /* glyph_cnt */
        "add    r3, r3, #1\n\t"
        "str    r3, [r2, #20]\n\t"
#endif

        "9:\n\t"
        "add    sp, sp, #36\n\t"
        "pop    {r4, r5, r6, r7, r8, r9, sl, fp, pc}\n\t"
        ".ltorg\n\t"
    );
}
#endif /* PATCH_FAST_DRAW */

#ifdef PATCH_FAST_SCROLL
/*
 * QuickNav redundant hide-broadcast guard (vtable slots 0x66B6B0, 0x66B7F0 -> 0x17F6A4).
 *
 * On every 'Weel' event in PixoMenuList::OnWheel (0x239D50), stock unconditionally
 * calls 0x23ADCC -> ds->SetQuickNavOverlay(0, "") even when not in alphabet-jump mode.
 * Stock 0x17F6A4 unconditionally broadcasts 4 NotifyChanged events ('VVis', 'Str ',
 * 'BMap', 'BMap') costing ~14-17 ms/tick and causing event-queue runaway on spins.
 *
 * When visible == 0 and the overlay is already hidden (ds[+0x20] == 0 and
 * ds[+0x2c] == 0), return immediately. Showing the overlay (visible != 0) or
 * hiding an active overlay (1 -> 0 transition) runs stock 0x17F6A4 untouched.
 */
void hook_quicknav_set(uint8_t *ds, uint32_t visible, void *str) {
    typedef void (*fn_qn_set_t)(void *, uint32_t, void *);
    if (ui_is_up() && visible == 0u && ds[0x20u] == 0u && *(uint16_t *)(ds + 0x2cu) == 0u)
        return;
    ((fn_qn_set_t)0x0017f6a4u)(ds, visible, str);
}

/*
 * Delta-row list scroll shift (0.6.2 Part 2).
 *
 * When a PixoMenuList scrolls by 1..7 rows (up or down), stock Window::Update
 * (0x141E8C) erases the entire 216x309 list viewport white (~6.5 ms) and
 * PixoMenuList::Paint (0x23B024) re-renders all 9 rows (~35-60 ms).
 *
 * Instead, when the previous framebuffer in LCD_FB_ADDR (0x10885DB0) is a
 * verified clean paint of the same list with QuickNav hidden:
 *   1. Shift the (9 - |d|) unchanged rows in LCD_FB_ADDR with 8-word LDMIA/STMIA (~1.4 ms).
 *   2. White-fill ONLY the contiguous dirty row band (newly exposed rows +
 *      old highlight row + new highlight row; typically 2 rows = ~1.4 ms).
 *   3. Clip PixoMenuList::Paint to that dirty band (~8-11 ms for 2 rows).
 *   4. Let EndUpdate/LCD_BlitRect DMA the full dirty rect in one tear-free blit.
 *
 * Strict fallbacks to stock full repaint on:
 *   - First paint / different list / different row_count / different viewport rect
 *   - Non-list blit overlapping y=24..240, x=0..x1 since previous paint
 *   - QuickNav alphabet overlay active (ds[+0x20] != 0 || ds[+0x2c] != 0)
 *   - Wrap/fixed mode (list[+0xc8] & 1), non-24px row height, sub-row offset
 *   - Within-window highlight move / marquee tick (d == 0) or fast spin/wrap (|d| >= 8)
 *   - Non-contiguous dirty band > 7 rows, or offscreen GC (fb != LCD_FB_ADDR)
 */
typedef struct {
    uint8_t *list;
    int32_t  top_row;
    int32_t  sel_row;
    int32_t  row_count;
    int32_t  row_h;
    int32_t  rect[4];       /* [y0, x0, y1, x1] screen coords */
    int32_t  band_y0;
    int32_t  band_y1;
    uint32_t painted_flag;  /* set in hook_menulist_paint, consumed in dscroll_on_lcd_blit */
    uint32_t hits;
    uint32_t fallbacks;
} dscroll_state_t;

dscroll_state_t SNAPPY_INIT_ZERO g_dscroll;

static void dscroll_on_lcd_blit(const int32_t *rect) {
    g_dscroll_suppress_fill = 0u;
    g_dscroll_clip_active   = 0u;
    if (!g_dscroll_valid)
        return;
    /* Ignore titlebar (y1 <= 24) and scrollbar (x0 >= list_x1) blits */
    if (rect[2] <= g_dscroll.rect[0] || rect[0] >= g_dscroll.rect[2] ||
        rect[1] >= g_dscroll.rect[3] || rect[3] <= g_dscroll.rect[1])
        return;
    if (g_dscroll.painted_flag) {
        g_dscroll.painted_flag = 0u;
    } else {
        /* Something other than PixoMenuList::Paint blitted into the list area */
        g_dscroll_valid = 0u;
        g_dscroll.list  = (uint8_t *)0;
    }
}

static int dscroll_read_list_info(uint8_t *list, int32_t *out_top, int32_t *out_sel,
                                  int32_t *out_cnt, int32_t *out_rh, int32_t *out_vp_top) {
    typedef int (*fn_chk_t)(void *);
    typedef int32_t (*fn_sel_t)(void *);
    if (!is_sdram_ptr(list))
        return 0;
    uint32_t flags = *(const uint32_t *)(list + 0x20u);
    if ((flags & 0x1800u) != 0x800u)
        return 0;
    uint32_t lflags = *(const uint32_t *)(list + 0xc8u);
    if (lflags & 1u)
        return 0;
    uint8_t *ds = *(uint8_t **)(list + 0xa4u);
    if (!is_sdram_ptr(ds))
        return 0;
    if (ds[0x20u] != 0u || *(const uint16_t *)(ds + 0x2cu) != 0u)
        return 0; /* QuickNav overlay active */
    uint8_t *rv = *(uint8_t **)(list + 0xa8u);
    if (!is_sdram_ptr(rv))
        return 0;
    int32_t r0_top = *(const int32_t *)(rv + 0x58u);
    int32_t r0_bot = *(const int32_t *)(rv + 0x60u);
    int32_t rh = r0_bot - r0_top;
    if (rh != 24)
        return 0;
    int32_t vp_top = *(const int32_t *)(list + 0x88u);
    int32_t vp_bot = *(const int32_t *)(list + 0x90u);
    if ((vp_bot - vp_top) != 216)
        return 0;
    int32_t scroll_y = vp_top - r0_top;
    if (scroll_y < 0)
        return 0;
    /* Exact /24 without libgcc __aeabi_idivmod: 2^35 / 24 = 0x55555555.55... -> (u*0xAAAAAAAB)>>36?
     * Check: (24 * 0xAAAAAAABull) >> 36 = 0x1000000008 >> 36 = 1! Exact for all uint32_t < 2^31. */
    uint32_t q = (uint32_t)(((uint64_t)(uint32_t)scroll_y * 0xAAAAAAABull) >> 36);
    if (q * 24u != (uint32_t)scroll_y)
        return 0;
    int32_t min_idx = *(const int32_t *)(list + 0xb4u);
    int32_t cnt = *(const int32_t *)(list + 0xb8u);
    if (cnt <= 0)
        return 0;
    int32_t top_row = min_idx + (int32_t)q;
    int32_t sel_row = -1;
    uint32_t *rvt = *(uint32_t **)rv;
    if (((fn_chk_t)rvt[0x13cu / 4u])(rv))
        sel_row = ((fn_sel_t)rvt[0x138u / 4u])(rv);
    *out_top    = top_row;
    *out_sel    = sel_row;
    *out_cnt    = cnt;
    *out_rh     = rh;
    *out_vp_top = vp_top;
    return 1;
}

static void __attribute__((noinline)) dscroll_copy_scanline(uint16_t *dst, const uint16_t *src, uint32_t w_px) {
    /* 309 px = 618 B -> 19 * 32 B (608 B) + 5 halfwords (10 B)
     * 320 px = 640 B -> 20 * 32 B (640 B) + 0 halfwords */
    uint32_t blocks = w_px >> 4; /* 16 px = 32 B per iteration */
    if (blocks) {
        __asm__ volatile (
            "1:\n\t"
            "ldmia  %1!, {r3, r4, r5, r6, r7, r8, r9, ip}\n\t"
            "stmia  %0!, {r3, r4, r5, r6, r7, r8, r9, ip}\n\t"
            "subs   %2, %2, #1\n\t"
            "bne    1b\n\t"
            : "+r"(dst), "+r"(src), "+r"(blocks)
            :
            : "r3", "r4", "r5", "r6", "r7", "r8", "r9", "ip", "cc", "memory"
        );
    }
    uint32_t rem = w_px & 15u;
    while (rem--)
        *dst++ = *src++;
}

static void dscroll_shift_rows(int32_t y0, int32_t w_px, int32_t shift_px, int32_t n_lines) {
    uint16_t *fb = (uint16_t *)LCD_FB_ADDR;
    if (shift_px > 0) {
        /* Scroll DOWN: move [y0 + shift_px .. y0 + shift_px + n_lines) UP to [y0 ..) */
        for (int32_t i = 0; i < n_lines; i++) {
            uint16_t *dst = fb + (uint32_t)(y0 + i) * LCD_WIDTH;
            const uint16_t *src = fb + (uint32_t)(y0 + shift_px + i) * LCD_WIDTH;
            dscroll_copy_scanline(dst, src, (uint32_t)w_px);
        }
    } else {
        /* Scroll UP: move [y0 .. y0 + n_lines) DOWN to [y0 + (-shift_px) ..) bottom-to-top */
        int32_t s = -shift_px;
        for (int32_t i = n_lines - 1; i >= 0; i--) {
            uint16_t *dst = fb + (uint32_t)(y0 + s + i) * LCD_WIDTH;
            const uint16_t *src = fb + (uint32_t)(y0 + i) * LCD_WIDTH;
            dscroll_copy_scanline(dst, src, (uint32_t)w_px);
        }
    }
}

static void __attribute__((noinline)) dscroll_fill_white_fb(int32_t y0, int32_t y1, int32_t w_px) {
    uint16_t *fb = (uint16_t *)LCD_FB_ADDR;
    for (int32_t y = y0; y < y1; y++) {
        uint16_t *dst = fb + (uint32_t)y * LCD_WIDTH;
        uint32_t blocks = (uint32_t)w_px >> 4;
        if (blocks) {
            __asm__ volatile (
                "mvn    r3, #0\n\t"
                "mov    r4, r3\n\t"
                "mov    r5, r3\n\t"
                "mov    r6, r3\n\t"
                "mov    r7, r3\n\t"
                "mov    r8, r3\n\t"
                "mov    r9, r3\n\t"
                "mov    ip, r3\n\t"
                "1:\n\t"
                "stmia  %0!, {r3, r4, r5, r6, r7, r8, r9, ip}\n\t"
                "subs   %1, %1, #1\n\t"
                "bne    1b\n\t"
                : "+r"(dst), "+r"(blocks)
                :
                : "r3", "r4", "r5", "r6", "r7", "r8", "r9", "ip", "cc", "memory"
            );
        }
        uint32_t rem = (uint32_t)w_px & 15u;
        while (rem--)
            *dst++ = 0xffffu;
    }
}

/* Hook @ 0x141F04 (bl 0x211918 inside Window::Update, GC::FillWhite) */
void hook_update_fillwhite(uint8_t *gc, int32_t *dirty_rect) {
    typedef void (*fn_fw_t)(void *, int32_t *);
    if (!ui_is_up()) {
        ((fn_fw_t)0x00211918u)(gc, dirty_rect);
        return;
    }
    g_dscroll_clip_active   = 0u;
    g_dscroll_suppress_fill = 0u;
    if (!g_dscroll_disable && g_dscroll_valid && g_dscroll.list != (uint8_t *)0 &&
        dirty_rect != (int32_t *)0) {
        /* Verify direct screen framebuffer (LCD_FB_ADDR) and zero GC origin */
        uint8_t *fb_obj = *(uint8_t **)(gc + 28u);
        uint32_t fb_pix = is_sdram_ptr(fb_obj) ? *(uint32_t *)(fb_obj + 4u) : 0u;
        int32_t gc_oy   = *(const int32_t *)(gc + 44u);
        int32_t gc_ox   = *(const int32_t *)(gc + 48u);
        if (fb_pix == LCD_FB_ADDR && gc_ox == 0 && gc_oy == 0 &&
            dirty_rect[0] == 24 && dirty_rect[1] == 0 && dirty_rect[2] == 240 &&
            dirty_rect[3] == g_dscroll.rect[3] &&
            (dirty_rect[3] == 309 || dirty_rect[3] == 320)) {
            int32_t new_top, new_sel, new_cnt, new_rh, vp_top;
            if (dscroll_read_list_info(g_dscroll.list, &new_top, &new_sel,
                                       &new_cnt, &new_rh, &vp_top) &&
                new_cnt == g_dscroll.row_count && new_rh == 24) {
                int32_t d = new_top - g_dscroll.top_row;
                int32_t ad = (d < 0) ? -d : d;
                if (ad >= 1 && ad <= 7) {
                    /* Determine which visual slots v in [0..8] must be repainted */
                    int32_t v_min = 9, v_max = -1;
                    for (int32_t v = 0; v < 9; v++) {
                        int32_t row_idx = new_top + v;
                        int32_t old_v   = v + d;
                        if (old_v < 0 || old_v > 8 ||
                            row_idx == g_dscroll.sel_row ||
                            row_idx == new_sel) {
                            if (v < v_min) v_min = v;
                            if (v > v_max) v_max = v;
                        }
                    }
                    if (v_min <= v_max && (v_max - v_min + 1) <= 7) {
                        int32_t band_y0 = 24 + v_min * 24;
                        int32_t band_y1 = 24 + (v_max + 1) * 24;
                        dscroll_shift_rows(24, dirty_rect[3], d * 24, (9 - ad) * 24);
                        dscroll_fill_white_fb(band_y0, band_y1, dirty_rect[3]);
                        /* Mark full list viewport dirty in PixoSurface via 0-height? No, EndUpdate
                         * already has dirty_rect [24,0,240,x1] queued on PixoSurface from Window::Update,
                         * OR if we need PixoSurface to blit [24,0,240,x1], PixoMenuList::Paint only
                         * marks [band_y0..band_y1]. Register [24,0,240,x1] once via 0x19bae0?
                         * Actually verify: in p2 run, f0 blitted [24,0,240,309] AND f1 blitted [192,0,240,309],
                         * because 0x211918 added [192,0,240,309] on top of [24,0,240,309]! */
                        g_dscroll.band_y0       = band_y0;
                        g_dscroll.band_y1       = band_y1;
                        g_dscroll_clip_active   = 1u;
                        g_dscroll_suppress_fill = 1u;
                        g_dscroll.hits++;
                        return;
                    }
                }
            }
        }
    }
    g_dscroll.fallbacks++;
    ((fn_fw_t)0x00211918u)(gc, dirty_rect);
}

#ifdef PATCH_ALBUM_ROWS
void albrows_on_paint(uint8_t *list);
static int albrows_is_albums(uint8_t *list);
static void album_frame(uint32_t elapsed);
#endif
/* Hook @ vtable +0x6c (0x6671E8, 0x6772FC, 0x677624 -> 0x23B024 PixoMenuList::Paint) */
void hook_menulist_paint(uint8_t *list, void *gc, int32_t *local_dirty) {
#ifdef PATCH_ALBUM_ROWS
    if (ui_is_up()) albrows_on_paint(list);
#endif
    typedef void (*fn_paint_t)(void *, void *, int32_t *);
    if (!ui_is_up()) {
        ((fn_paint_t)0x0023b024u)(list, gc, local_dirty);
        return;
    }
    int32_t new_top, new_sel, new_cnt, new_rh, vp_top;
    int ok = dscroll_read_list_info(list, &new_top, &new_sel, &new_cnt, &new_rh, &vp_top);
    g_dscroll_suppress_fill = 0u;

#ifdef PATCH_ALBUM_ROWS
    int timed = albrows_is_albums(list);
    uint32_t start = timed ? USEC_TIMER : 0;
#endif
    if (g_dscroll_clip_active && list == g_dscroll.list && ok && local_dirty != (int32_t *)0) {
        int32_t clipped[4];
        clipped[0] = vp_top + (g_dscroll.band_y0 - 24);
        clipped[1] = local_dirty[1];
        clipped[2] = vp_top + (g_dscroll.band_y1 - 24);
        clipped[3] = local_dirty[3];
        g_dscroll_clip_active = 0u;
        ((fn_paint_t)0x0023b024u)(list, gc, clipped);
    } else {
        g_dscroll_clip_active = 0u;
        ((fn_paint_t)0x0023b024u)(list, gc, local_dirty);
    }

#ifdef PATCH_ALBUM_ROWS
    if (timed) album_frame(USEC_TIMER - start);
#endif
    if (ok && local_dirty != (int32_t *)0) {
        int32_t list_w = *(const int32_t *)(list + 0x94u) - *(const int32_t *)(list + 0x8cu);
        if (list_w == 309 || list_w == 320) {
            g_dscroll.list      = list;
            g_dscroll.top_row   = new_top;
            g_dscroll.sel_row   = new_sel;
            g_dscroll.row_count = new_cnt;
#ifdef PATCH_VREC
            g_vrec_last_top     = new_top;
            g_vrec_last_sel     = new_sel;
            g_vrec_last_cnt     = new_cnt;
#endif
            g_dscroll.row_h     = new_rh;
            g_dscroll.rect[0]   = 24;
            g_dscroll.rect[1]   = 0;
            g_dscroll.rect[2]   = 240;
            g_dscroll.rect[3]   = list_w;
            g_dscroll_valid     = 1u;
            g_dscroll.painted_flag = 1u;
            return;
        }
    }
    g_dscroll_valid = 0u;
}

#ifdef PATCH_VREC
void dscroll_force_full_repaint(uint32_t disable_flag) {
    /* Safe from USB thread: only updates flags (never calls UI View::Invalidate off-thread). */
    g_dscroll_valid   = 0u;
    g_dscroll.list    = (uint8_t *)0;
    g_dscroll_disable = (uint8_t)(disable_flag ? 1u : 0u);
}
#endif
#endif /* PATCH_FAST_SCROLL */

#ifdef PATCH_ALBUM_ARTIST
typedef void     (*fn_pool_get_t)(void *pool, uint32_t off, const uint16_t **out_s, uint32_t *out_blen);
typedef void    *(*fn_db_get_pl_t)(void *db);
typedef void     (*fn_tdat_void_t)(void *tdat);
typedef uint8_t *(*fn_pl_get_at_t)(void *pl, uint32_t sort_idx, uint32_t arg2, uint32_t idx);
typedef uint32_t (*fn_db_get_artid_t)(void *sdb, uint32_t r1_pad, uint32_t lo, uint32_t hi);
typedef void    *(*fn_stock_malloc_t)(uint32_t bytes);
typedef int      (*fn_alb_sel_t)(void *view, int32_t row_idx, uint32_t arg2);
typedef int      (*fn_alb_play_t)(void *view, int32_t row_idx);

#define STOCK_POOL_GET     ((fn_pool_get_t)0x0009efe0u)
#define STOCK_DB_GET_PL    ((fn_db_get_pl_t)0x0009bb98u)
#define STOCK_TDAT_LOCK    ((fn_tdat_void_t)0x000a7200u)
#define STOCK_TDAT_UNLOCK  ((fn_tdat_void_t)0x000b9f20u)
#define STOCK_PL_GET_AT    ((fn_pl_get_at_t)0x0009c8e4u)
#define STOCK_DB_GET_ARTID ((fn_db_get_artid_t)0x0009b0c8u)
#define STOCK_DB_MALLOC    ((fn_stock_malloc_t)0x000a8178u)
#define STOCK_ALB_SELECT   ((fn_alb_sel_t)0x001f8894u)
#define STOCK_ALB_PLAY     ((fn_alb_play_t)0x001f8a20u)

/* Hook @ 0x0d7ea0 (mhod type 22): intern Album Artist into track+0x30 / pool+0xe0 */
void __attribute__((naked)) hook_mhod22_parse(void) {
    __asm__ volatile(
        "push   {lr}\n\t"
        "bl     ui_is_up\n\t"
        "pop    {lr}\n\t"
        "cmp    r0, #0\n\t"
        "ldreq  pc, =0x000d81ec\n\t"
        "mov    r3, #1\n\t"
        "add    r2, r4, #48\n\t"            /* &track->album_artist_off (+0x30) */
        "stmia  sp, {r2, r3}\n\t"
        "add    r3, r6, #224\n\t"           /* &tdat->pool_artist (+0xe0) */
        "mov    r2, r5\n\t"                 /* mhod type 22 */
        "mov    r1, #1\n\t"
        "mov    r0, r9\n\t"                 /* stream */
        "ldr    ip, =0x0010db84\n\t"
        "mov    lr, pc\n\t"
        "bx     ip\n\t"
        "mov    r5, r0\n\t"
        "ldr    pc, =0x000d821c\n\t"
        ".ltorg\n\t"
    );
}

/* Hook @ 0x114354 (DB_FilterTrack Artist filter): return MHOD 22 if present, else MHOD 4 */
void hook_tr_get_eff_artist(uint8_t *tr, const uint16_t **out_s, uint32_t *out_len) {
    if (!ui_is_up()) {
        STOCK_TR_GET_ARTIST(tr, out_s, out_len);
        return;
    }
    if (out_s)
        *out_s = (const uint16_t *)0;
    if (out_len)
        *out_len = 0u;
    if (!xfade_guard_sdram_span_ok((uint32_t)tr, XFADE_TR_EXTENT, 3u))
        return;
    uint8_t *tdat = *(uint8_t *const *)tr;
    if (!xfade_guard_sdram_span_ok((uint32_t)tdat, XFADE_TDAT_MIN_EXTENT, 3u))
        return;
    uint32_t off = *(const uint32_t *)(tr + 0x30u);
    if (off == 0u)
        off = *(const uint32_t *)(tr + 0x2cu);
    if (!xfade_guard_pool_lookup_ok((uint32_t)(tdat + 0xe0u), off))
        return;
    uint32_t blen = 0u;
    STOCK_POOL_GET(tdat + 0xe0u, off, out_s, &blen);
    if (out_len)
        *out_len = blen >> 1;
}

#ifdef PATCH_ALBUM_ROWS
static uint32_t g_albrows_draw_logged;
static uint32_t g_albrows_sort_walk_logged; /* reset in alb_fill_row_artists_at_sort (plain .bss) */
#endif

#ifdef PATCH_ALBUM_ROWS
#include "album_covers.h"
#endif
#include "snappy_browse.h"
#endif /* PATCH_ALBUM_ARTIST */

/* Common boot hook @ 0x186b84 (bl 0x11c808, ATAWorkLoopTask): pure stock pass-through pre-UI. */
void *hook_boot_init(const char *name, void (*entry)(void), void *arg,
                     uint32_t prio, uint32_t stack_sz, uint32_t has_q, uint32_t q_len) {
    return STOCK_CREATE_TASK(name, entry, arg, prio, stack_sz, has_q, q_len);
}

#include "snappy_incident_impl.h"

#include "snappy_browse_origin.h"

#ifdef PATCH_ALBUM_ROWS
/*
 * Albums list, classic-style tall rows (task 096 phase 2, step 1: geometry only).
 * Hook @ vtable 0x677290 +0xf4 (slot 0x677384 -> 0x239aac, list template binding).
 * Stock binds normal/selected row templates at list+0xa8/+0xac; list extent
 * (0x23ac20) and row layout derive the row height from the normal template rect
 * (+0x58 top, +0x60 bottom). Only the album browser list (ID 0x6382 under
 * 0xfec0 -> 0x5fa4 -> 0x5e15) gets 54 px templates; other lists of the same
 * class (Songs 0x6381, Artists 0x6385, Genres 0x6386, Playlists 0x6387) are left alone.
 */
#define ALBROWS_H COVER_SIDE
#define ALBROWS_TEXT_X (COVER_SIDE + 11)

static uint32_t view_id16(const uint8_t *v) { return *(const uint32_t *)(v + 0x1cu) & 0xffffu; }

static int albrows_is_albums(uint8_t *list) {
    /* Snappy's album browser (Albums, Artist>Albums, Recently Added; menu 0x6382), proved on device 2026-12-18. */
    static const uint16_t chain[4] = {0x6382u, 0xfec0u, 0x5fa4u, 0x5e15u};
    uint8_t *v = list;
    for (uint32_t i = 0; i < 4u; i++) {
        if (!is_sdram_ptr(v) || view_id16(v) != chain[i]) return 0;
        v = *(uint8_t **)(v + 0x10u);
    }
    return *(const uint32_t *)list == 0x00677290u;
}

/* View base ctor 0x21af84 copies the descriptor's four 12-byte layout constraints
 * (+0x18..+0x47) to object +0x28; the fixed row height (descriptor +0x34 kind
 * 0x80000008, +0x38 value 24) therefore lives at object +0x44/+0x48. Layout
 * re-derives the rect from it, so both must change. */
static uint8_t *albrows_sv_child(uint8_t *tmpl);
static int albrows_set_h(uint8_t *tmpl) {
    if (!is_sdram_ptr(tmpl) || *(const uint32_t *)tmpl != 0x0066b4dcu) return 0;
    if (*(const uint32_t *)(tmpl + 0x44u) != 0x80000008u) return 0;
    int32_t *fixed = (int32_t *)(tmpl + 0x48u);
    if (*fixed != 24 && *fixed != ALBROWS_H) return 0;
    *fixed = ALBROWS_H;
    uint8_t *sv = albrows_sv_child(tmpl);
    if (sv && view_id16(sv) == 0x6421u) {
        /* Left constraint and live rect. Keep the native right inset. */
        *(int32_t *)(sv + 0x3c) = ALBROWS_TEXT_X;
        *(int32_t *)(sv + 0x5c) = *(int32_t *)(tmpl + 0x5c) + ALBROWS_TEXT_X;
    }
    int32_t *r = (int32_t *)(tmpl + 0x58u);
    if (r[2] - r[0] == 24) r[2] = r[0] + ALBROWS_H;
    return 1;
}

/* The Albums list is built with the boot scene; apply the geometry at its first UI-thread paint. */
void albrows_on_paint(uint8_t *list) {
    if (!is_sdram_ptr(list) || *(const uint32_t *)list != 0x00677290u) return;
    uint8_t *n = *(uint8_t **)(list + 0xa8u);
    if (!is_sdram_ptr(n) || *(const uint32_t *)n != 0x0066b4dcu) return;
    int32_t h = *(const int32_t *)(n + 0x60u) - *(const int32_t *)(n + 0x58u);
    int match = albrows_is_albums(list);
    if (h == 24) {
        uint8_t *p1 = *(uint8_t **)(list + 0x10u);
        uint8_t *p2 = is_sdram_ptr(p1) ? *(uint8_t **)(p1 + 0x10u) : (uint8_t *)0;
        uint8_t *p3 = is_sdram_ptr(p2) ? *(uint8_t **)(p2 + 0x10u) : (uint8_t *)0;
        TRANSITION(28u, (uint32_t)list,
                   view_id16(list) | ((is_sdram_ptr(p1) ? view_id16(p1) : 0xffffu) << 16),
                   (is_sdram_ptr(p2) ? view_id16(p2) : 0xffffu) | ((is_sdram_ptr(p3) ? view_id16(p3) : 0xffffu) << 16),
                   (uint32_t)match);
    }
    if (!match || h != 24) return;
    /* Loop guard: if the constraint is already 54 but layout still reports 24,
     * the model is wrong; never retry (a retry per paint hung albrows4). */
    if (*(const int32_t *)(n + 0x48u) == ALBROWS_H) return;
    if (!albrows_set_h(n)) return;
    albrows_set_h(*(uint8_t **)(list + 0xacu));
    STOCK_LIST_EXTENT(list);
}

uint32_t hook_albums_bind(uint8_t *list, uint32_t a1, uint32_t a2, uint32_t a3) {
    typedef uint32_t (*fn_bind_t)(void *, uint32_t, uint32_t, uint32_t);
    uint32_t r = ((fn_bind_t)0x00239aacu)(list, a1, a2, a3);
    {
        uint8_t *p1 = is_sdram_ptr(list) ? *(uint8_t **)(list + 0x10u) : (uint8_t *)0;
        uint8_t *p2 = is_sdram_ptr(p1) ? *(uint8_t **)(p1 + 0x10u) : (uint8_t *)0;
        uint8_t *p3 = is_sdram_ptr(p2) ? *(uint8_t **)(p2 + 0x10u) : (uint8_t *)0;
        uint8_t *t = is_sdram_ptr(list) ? *(uint8_t **)(list + 0xa8u) : (uint8_t *)0;
        TRANSITION(28u, (uint32_t)list,
                   (is_sdram_ptr(list) ? view_id16(list) : 0xffffu) | ((is_sdram_ptr(p1) ? view_id16(p1) : 0xffffu) << 16),
                   (is_sdram_ptr(p2) ? view_id16(p2) : 0xffffu) | ((is_sdram_ptr(p3) ? view_id16(p3) : 0xffffu) << 16),
                   is_sdram_ptr(t) ? (*(const uint32_t *)t ^ (uint32_t)((*(const int32_t *)(t + 0x60u) - *(const int32_t *)(t + 0x58u)) << 24)) : 0u);
    }
    if (albrows_is_albums(list)) {
        (void)albrows_set_h(*(uint8_t **)(list + 0xa8u));
        (void)albrows_set_h(*(uint8_t **)(list + 0xacu));
    }
    return r;
}

/* Always enter at 0x17e7a4. With PATCH_NOWPLAYING_STAR that word is a branch
 * to hook_np_view_paint, which supplies the displaced push {r4,r5,r6,lr}.
 * Calling 0x17e7a8 directly skips the push and the stock epilogue pops a
 * stack frame that was never pushed. */
#define STOCK_TMPL_PAINT1780 ((void (*)(void *, void *, int32_t *))0x0017e7a4u)
#define ALBROWS_TITLE_RISE 9
#define ALBROWS_ARTIST_DY  7
#define ALBROWS_VT_SV         0x00677920u /* StringView 0x1580; +0x6c 0x21a9a8 +0xf4 0x244924 (osos) */
#define ALBROWS_VT_SV_SCROLL  0x0066e37cu /* Scrolling StringView 0x3180; +0x70 0x2448b4 */
#define STOCK_FIND_FONT ((void (*)(uint32_t *, const char *, unsigned, unsigned))0x00221f64u)
#define STOCK_SET_FONT ((void (*)(void *, const uint32_t *))0x00211774u)
#define STOCK_DRAW_STRING ((void (*)(void *, void *, const int32_t *, const char *, \
    unsigned, int, int, const uint32_t *, unsigned, unsigned, void *, void *))0x002438bcu)
#define ALBROWS_CSTR_SZ    0x300u
#ifndef TR_NEXT_PTR
#define TR_NEXT_PTR(tr)     (*(uint8_t *const *)((tr) + 4u))
#endif
#ifndef DB_ALB_ARR_PTR
#define DB_ALB_ARR_PTR(db)  (*(uint32_t **)((db) + 0xc60u))
#endif

#define ALBROWS_ARTIST_CAP   1024u
#define ALBROWS_VT_PROPBIND  0x0066b628u /* L0 row bind: +0x5c 0x17f49c → 0x169f40(child+0x18,…,row+0x14) */
#define ALBROWS_VT_GETROW    0x00670f54u /* L1 provider: +0x74 0x1ec614 answers 0x6421 via 9ca50(db+0xc60) */

static int albrows_browse_db_ok(uint8_t *db) {
    uint8_t *sdb;
    uint8_t tag;
    if (!is_sdram_ptr(db))
        return 0;
    sdb = STOCK_DB_UNWRAP(db);
    if (!is_sdram_ptr(sdb))
        return 0;
    tag = sdb[0];
    return tag == 1u || tag == 2u;
}

/* Title 0x6421: L0(*(sv+0x14)) forwards through 0x169f40 to L1 at +0x18 (class 0x670f54). */
static uint8_t *albrows_rowtext_provider(uint8_t *sv, uint32_t *row_out) {
    uint8_t *l0 = is_sdram_ptr(sv) ? *(uint8_t **)(sv + 0x14u) : (uint8_t *)0;
    uint8_t *prov = (uint8_t *)0;
    uint32_t row = 0u;
    if (!is_sdram_ptr(l0))
        return (uint8_t *)0;
    row = *(const uint32_t *)(l0 + 0x14u);
    prov = *(uint8_t **)(l0 + 0x18u);
    if (!is_sdram_ptr(prov) || *(const uint32_t *)prov != ALBROWS_VT_GETROW) {
        prov = (uint8_t *)0;
        for (uint8_t *p = l0; is_sdram_ptr(p); p = *(uint8_t **)(p + 0x10u)) {
            if (*(const uint32_t *)p == ALBROWS_VT_GETROW) {
                prov = p;
                break;
            }
        }
    }
    if (row_out)
        *row_out = row;
    return prov;
}

static uint8_t *albrows_resolve_browse_db(uint8_t *prov) {
    uint8_t *db = (uint8_t *)0;
    if (is_sdram_ptr(prov))
        db = *(uint8_t **)(prov + 0x1cu);
    if (albrows_browse_db_ok(db))
        return db;
#ifdef PATCH_ALBUMS_CACHE
    if (g_alb_stamp_valid && albrows_browse_db_ok((uint8_t *)g_alb_stamp.db_ptr))
        return (uint8_t *)g_alb_stamp.db_ptr;
#endif
    return (uint8_t *)0;
}

static uint32_t albrows_row_count(uint8_t *db) {
    uint32_t cnt = 0u;
    if (!albrows_browse_db_ok(db))
        return 0u;
    cnt = *(const uint32_t *)(db + 0xc6cu);
#ifdef PATCH_ALBUM_ARTIST
    if ((cnt == 0u || cnt > ALBROWS_ARTIST_CAP) && g_alb_split_cnt != 0u &&
        g_alb_split_cnt <= ALBROWS_ARTIST_CAP)
        cnt = g_alb_split_cnt;
#endif
    return cnt;
}

static char g_albrows_art_cstr[ALBROWS_CSTR_SZ];
static uint16_t g_albrows_art_u16[256];

/* GC+0x11 is byte aligned. */
static inline uint32_t albrows_ink(const uint8_t *gc) {
    return gc[17] | ((uint32_t)gc[18] << 8) | ((uint32_t)gc[19] << 16) |
           ((uint32_t)gc[20] << 24);
}


/* Match the query's artist test even on cache hits. The album filter
 * (+0x628) can still be set on Back and does not identify the parent. */
static unsigned __attribute__((used,noinline)) albrows_hide_all(uint8_t *db) {
    if (!ui_is_up() || !is_sdram_ptr(db) || db[0xc95u]) return 0;
    unsigned filter = g_track_filter;
    if (filter == FILTER_RECENTLY_ADDED) return 1;
    /* Preserve stock behavior for genre, artist and composer sublists. */
    return filter == FILTER_NONE && !*(uint16_t *)(db + 0x28u) &&
           !*(uint16_t *)(db + 0x228u) && !*(uint16_t *)(db + 0x428u);
}

/* 1e90e0: r0 is the real count, r1 the previous visible count. Stock
 * publishes model+0xc4 and notifies the list only when that count changes. */
void __attribute__((naked)) hook_albrows_count(void) {
    __asm__ volatile(
        "push {r0,r1,r2,lr}\n"
        "ldr r0,[r4,#0x1c]\n"
        "bl albrows_hide_all\n"
        "cmp r0,#0\n"
        "pop {r0,r1,r2,lr}\n"
        "addeq r0,r0,#1\n"
        "bx lr");
}

/* Property 0x6421 only. Bias r6 before both the All and QuickNav tests.
 * Stock then subtracts one for both title lookups. Replay cmp r8,r0. */
void __attribute__((naked)) hook_albrows_title(void) {
    __asm__ volatile(
        "push {r0,r1,r2,lr}\n"
        "ldr r0,[r5,#0x1c]\n"
        "bl albrows_hide_all\n"
        "add r6,r6,r0\n"
        "pop {r0,r1,r2,lr}\n"
        "cmp r8,r0\n"
        "bx lr");
}

/* 1e8e20 already saved the visible row at model+0x3f8. Change only
 * the local r5 consumed by the All branch and SetAlbumFilter(row-1).
 * The list and its saved selection/viewport stay in visible coordinates. */
void __attribute__((naked)) hook_albrows_select(void) {
    __asm__ volatile(
        "push {r0,lr}\n"
        "bl albrows_hide_all\n"
        "add r5,r5,r0\n"
        "pop {r0,lr}\n"
        "cmp r5,#0\n"
        "bx lr");
}

static uint32_t albrows_sort_row_index(uint8_t *db, uint32_t list_row) {
    /* Artist > All underflows to UINT32_MAX, outside both metadata arrays. */
    return list_row + albrows_hide_all(db) - 1u;
}

static const char *albrows_row_artist_cstr(uint8_t *db, uint32_t list_row, uint32_t *sort_idx_out) {
    if (!ui_is_up() || !is_sdram_ptr(db))
        return (const char *)0;
    uint32_t idx = albrows_sort_row_index(db, list_row);
    if (sort_idx_out)
        *sort_idx_out = idx;
    if (idx >= g_alb_split_cnt)
        return (const char *)0;
    uint32_t pool_off = g_alb_row_artist[g_albrows_ht_idx[idx]];
    if (pool_off == 0u)
        return (const char *)0;
    uint8_t *sdb = STOCK_DB_UNWRAP(db);
    uint8_t *tdat = is_sdram_ptr(sdb) ? *(uint8_t **)(sdb + 0xcf8u) : (uint8_t *)0;
    if (!is_sdram_ptr(tdat))
        return (const char *)0;
    g_albrows_art_u16[0] = 0u;
    ((void (*)(void *, uint32_t, uint16_t *))0x0009f0c4u)(tdat + 0xe0u, pool_off, g_albrows_art_u16);
    g_albrows_art_cstr[0] = 0u;
    if (g_albrows_art_u16[0] == 0u)
        return (const char *)0;
    if (STOCK_PSTR_TO_CSTR(g_albrows_art_u16, g_albrows_art_cstr, ALBROWS_CSTR_SZ, 0u) == 0u ||
        g_albrows_art_cstr[0] == 0)
        return (const char *)0;
    return g_albrows_art_cstr;
}

static uint8_t *albrows_find_list(uint8_t *tmpl) {
    uint8_t *v = tmpl;
    for (uint32_t d = 0u; d < 12u; d++) {
        if (!is_sdram_ptr(v))
            return (uint8_t *)0;
        if (*(const uint32_t *)v == 0x00677290u && albrows_is_albums(v))
            return v;
        v = *(uint8_t **)(v + 0x10u);
    }
    return (uint8_t *)0;
}

static int albrows_sv_match(uint8_t *child) {
    if (!is_sdram_ptr(child))
        return 0;
    uint32_t vt = *(const uint32_t *)child;
    return vt == ALBROWS_VT_SV || vt == ALBROWS_VT_SV_SCROLL;
}

static uint8_t *albrows_sv_child(uint8_t *tmpl) {
    uint32_t it[2];
    uint8_t *child = (uint8_t *)0;
    STOCK_VIEW_IT_INIT(it, tmpl + 0x78u);
    while (STOCK_VIEW_IT_NEXT(it, (void **)&child)) {
        if (albrows_sv_match(child))
            return child;
    }
    STOCK_VIEW_IT_END(it);
    STOCK_VIEW_IT_INIT(it, tmpl + 0x78u);
    while (STOCK_VIEW_IT_NEXT(it, (void **)&child)) {
        if (!is_sdram_ptr(child))
            continue;
        uint32_t it2[2];
        uint8_t *grand = (uint8_t *)0;
        STOCK_VIEW_IT_INIT(it2, child + 0x78u);
        while (STOCK_VIEW_IT_NEXT(it2, (void **)&grand)) {
            if (albrows_sv_match(grand))
                return grand;
        }
        STOCK_VIEW_IT_END(it2);
    }
    STOCK_VIEW_IT_END(it);
    return (uint8_t *)0;
}

#define ALB_WHY(n) TRANSITION(29, (n), (uint32_t)tmpl, 0, 0)
#include "album_cover_paint.h"

static void albrows_paint_artist_line(uint8_t *tmpl, void *gc, int32_t *dirty) {
    if (*(const int32_t *)(tmpl + 0x48u) != ALBROWS_H)
        return;

    uint8_t *list = albrows_find_list(tmpl);
    if (!list) { ALB_WHY(2); return; }
    uint8_t *sv = albrows_sv_child(tmpl);
    if (!sv) { ALB_WHY(7); return; }
    uint16_t sv_id = *(const uint16_t *)(sv + 0x1cu);
    if (sv_id != 0x6421u) { TRANSITION(29, 12, (uint32_t)sv_id, (uint32_t)sv, 0); return; }
    (void)list;
    uint32_t row = 0u;
    uint8_t *prov = albrows_rowtext_provider(sv, &row);
    if (!is_sdram_ptr(prov)) { ALB_WHY(11); return; }
    uint8_t *db = albrows_resolve_browse_db(prov);
    if (!is_sdram_ptr(db)) { ALB_WHY(11); return; }
    if (db == *(uint8_t **)(prov + 0x1c))
        cover_paint(list, tmpl, db, row, dirty);

    if (!g_albrows_sort_walk_logged) {
        g_albrows_sort_walk_logged = 1u;
        TRANSITION(29, 22u, prov, db, albrows_row_count(db));
        TRANSITION(29, 24u, g_alb_sort_walk_us, g_alb_sort_walk_filled, g_alb_split_cnt);
    }
    uint32_t sort_idx = 0xffffffffu;
    const char *artist_str = albrows_row_artist_cstr(db, row, &sort_idx);
    if (!artist_str) return;
    (void)gc; /* 0x244924 uses the inline GC, r1 there is the C string. */
    uint32_t view_flags = *(uint32_t *)(sv + 0x20u);
    if ((view_flags & 0x1800u) != 0x800u || !is_sdram_span(dirty, 16u))
        return;
    int32_t *rect = (int32_t *)(sv + 0x58u);
    int32_t clip[4];
    for (unsigned i = 0; i < 4; ++i) {
        int32_t edge = rect[i] + ((i & 1u) ? 0 : ALBROWS_ARTIST_DY);
        clip[i] = (i < 2 ? edge > dirty[i] : edge < dirty[i]) ? edge : dirty[i];
    }
    if (clip[0] >= clip[2] || clip[1] >= clip[3])
        return;

    /* 0x21ac60 writes the intersection into the +0x5c owner's clip. Save
     * precisely that state and use a private 68-byte GC for the text run. */
    uint32_t *vt = *(uint32_t **)sv;
    uint8_t *owner = ((uint8_t *(*)(void *))vt[0x5c/4])(sv);
    int32_t *owner_clip = (int32_t *)(owner + 0xa8u);
    int32_t saved_clip[4];
    uint32_t run[17], font[2];
    for (unsigned i = 0; i < 17; ++i)
        run[i] = ((uint32_t *)(sv + 0x74u))[i];
    unsigned selected = tmpl == *(uint8_t **)(list + 0xacu);
    uint32_t ink = selected ? 0xffffffffu : 0xff6d6d6du;
    unsigned bit = 1u << selected;
    unsigned log = !(g_albrows_draw_logged & bit);
    unsigned why = selected ? 43u : 40u;
    if (log) {
        g_albrows_draw_logged |= bit;
        TRANSITION(29, why, *(uint32_t *)(sv + 0xc8u), run[8], albrows_ink(sv + 0x74u));
        TRANSITION(29, why + 1u, vt[0xf4/4], view_flags, *(uint32_t *)(sv + 0xc0u));
    }
    /* Osaka 12 has 9px caps and 7px lowercase. Keep Espy as fallback. */
    STOCK_FIND_FONT(font, "Osaka", 12u, 0u);
    if (!font[0]) STOCK_FIND_FONT(font, "Espy Sans", 10u, 0u);
    if (font[0])
        STOCK_SET_FONT(run, font);
    for (unsigned i = 0; i < 4; ++i) {
        saved_clip[i] = owner_clip[i];
        owner_clip[i] = clip[i];
    }
    rect[0] += ALBROWS_ARTIST_DY;
    rect[2] += ALBROWS_ARTIST_DY;

    /* 0x200 bypasses selection substitution, 8 selects foreground mode
     * 33, 4 keeps end truncation. No title line cache or marquee bitmap. */
    STOCK_DRAW_STRING(sv, run, clip, artist_str, sv[0xb9u], (int8_t)sv[0xbau],
                      (int8_t)sv[0xbbu], &ink, 0x20cu, 0u, 0, 0);
    rect[0] -= ALBROWS_ARTIST_DY;
    rect[2] -= ALBROWS_ARTIST_DY;
    for (unsigned i = 0; i < 4; ++i)
        owner_clip[i] = saved_clip[i];
    if (log)
        TRANSITION(29, why + 2u, run[8], albrows_ink((uint8_t *)run),
                   ((view_flags & 0x08000000u) ? 0x2113c000u : 0x210e6000u) |
                   (run[4] & 0xffu));
}

void hook_albrows_row_paint(void *tmpl, void *gc, int32_t *dirty) {
    uint8_t *title_dy = 0;
    uint8_t saved_dy = 0;
    if (ui_is_up() && is_sdram_span(tmpl, 0x68) &&
        *(int32_t *)((uint8_t *)tmpl + 0x48) == ALBROWS_H && albrows_find_list(tmpl)) {
        uint8_t *sv = albrows_sv_child(tmpl);
        if (sv && view_id16(sv) == 0x6421) {
            *(int32_t *)(sv + 0x5c) = *(int32_t *)((uint8_t *)tmpl + 0x5c) + ALBROWS_TEXT_X;
            /* Install before native measurement, truncation and marquee setup. */
            uint32_t font[2];
            STOCK_FIND_FONT(font, "Podium Sans", 18u, 1u);
            if (font[0]) STOCK_SET_FONT(sv + 0x74u, font);
            /* 0x244924 passes this signed offset to 0x2438bc, which
             * subtracts it from the baseline. Leave the clip intact. */
            title_dy = sv + 0xbbu;
            saved_dy = *title_dy;
            *title_dy = saved_dy + ALBROWS_TITLE_RISE;
        }
    }
    STOCK_TMPL_PAINT1780(tmpl, gc, dirty);
    if (title_dy) *title_dy = saved_dy;
    if (ui_is_up()) albrows_paint_artist_line((uint8_t *)tmpl, gc, dirty);
}
#endif /* PATCH_ALBUM_ROWS */
