/* Settings laid out like the Video: About, Playback, Display, Menus, General,
 * Reset Settings. Crossfade is Off, 2, 4 or 6 s.
 *
 * The four groups share the stock Settings > Main Menu screen (command 0x1b72,
 * Menu 0x278f). Its own scripts keep the slide direction, the key bindings and
 * the row to return to. Only the rows and the title follow the open group. */
#ifndef XFADE2_MENUS_H
#define XFADE2_MENUS_H

#define CMD_GROUP_FIRST    0x7fc0u /* Playback, Display, Menus, General */
#define STR_GROUP_FIRST    0x7fc4u
#define STR_XFADE_2S       0x7fc8u
#define STR_XFADE_4S       0x7fc9u
#define STR_XFADE_6S       0x7fcau
#define STR_VALUE_OFF      0x27a2u
#define SET_SUBMENU        0x25aeu
#define CMD_SETTING        0x1f5eu

typedef struct { uint16_t cmd, arg, str, set; } menu_row_t;
/* arg: main menu = row flags, settings = value label, list = shortcut id. */
enum { MENU_KIND_MAIN, MENU_KIND_SETTINGS, MENU_KIND_LIST };

/* One stock 10-word descriptor. Stock numbers the first nine rows 0x0307 up. */
static void __attribute__((target("thumb"),noinline)) menu_add(
        uint32_t *menu, const menu_row_t *r, uint32_t kind) {
    uint32_t n = menu[0]++;
    uint32_t *p = menu + 1u + n * 10u;
    uint32_t flags = 0x24u, id = r->arg, value = 0u;
    if (kind == MENU_KIND_MAIN) {
        flags = r->arg;
        id = 0u;
        if (flags == 0x26u) id = n ? 0x0303u + n : 0x0307u; /* Music, then row 5 on */
    } else if (kind == MENU_KIND_SETTINGS) {
        flags = n < 9u ? 0x26u : 0x22u;
        id = n < 9u ? 0x0307u + n : 0u;
        value = r->arg;
    }
    p[0] = 0x24u; p[1] = flags;
    p[2] = kind == MENU_KIND_MAIN ? 0x1b3eu : 0x1b42u;
    p[3] = r->cmd; p[4] = value; p[5] = (id << 16) | r->str; p[6] = r->set;
    p[7] = !r->set ? 0x5001u : r->set == SET_SUBMENU ? 8u : 0x2780u;
    p[8] = r->str; p[9] = 0u;
}
static const uint32_t * __attribute__((target("thumb"),noinline)) menu_build(
        uint32_t *menu, const menu_row_t *r, uint32_t n, uint32_t kind) {
    menu[0] = 0u;
    while (n--) menu_add(menu, r++, kind);
    return menu;
}

static const menu_row_t k_rows_main[] = {
    { 0x1e0eu, 0x26u, 0x25f3u, SET_SUBMENU },                 /* Music */
    { CMD_SHUFFLE_LIKED, 0x20u, STR_SHUFFLE_LIKED_ID, 0u },
    { CMD_RECENTLY_ADDED, 0x22u, STR_RECENTLY_ADDED_ID, SET_SUBMENU },
    { 0x1c06u, 0x20u, 0x260bu, 0u },                          /* Shuffle Songs */
    { 0x1edau, 0x20u, 0x2602u, 0u },                          /* Backlight */
    { 0x1dcau, 0x26u, 0x2605u, SET_SUBMENU },
    { 0x1e96u, 0x26u, 0x25f1u, SET_SUBMENU },
    { 0x1e56u, 0x26u, 0x25f5u, SET_SUBMENU },
    { 0x1e16u, 0x26u, 0x25f2u, SET_SUBMENU },
    { 0x1e72u, 0x26u, 0x260cu, SET_SUBMENU },
    { 0x1eb2u, 0x26u, 0x25f6u, SET_SUBMENU },
    { 0x1e3au, 0x26u, 0x25f7u, SET_SUBMENU },
    { 0x1dfau, 0x26u, 0x2606u, SET_SUBMENU },
    { 0x1c76u, 0x22u, 0x2604u, SET_SUBMENU },
    { 0x224eu, 0x22u, 0x25f8u, SET_SUBMENU },
    { 0x20eeu, 0x22u, 0x25fcu, SET_SUBMENU },
    { 0x2132u, 0x22u, 0x25fdu, SET_SUBMENU },
    { 0x2132u, 0x22u, 0x25feu, SET_SUBMENU },
    { 0x21f2u, 0x22u, 0x2600u, SET_SUBMENU },
    { 0x1c7eu, 0x22u, 0x25fbu, SET_SUBMENU },
    { 0x1ef2u, 0x20u, 0x2603u, 0u },                          /* Sleep */
    { 0x1f1au, 0x22u, 0xffbfu, SET_SUBMENU },                 /* Settings */
    { 0x1d22u, 0x22u, 0x25f0u, SET_SUBMENU },                 /* Now Playing */
};
static const menu_row_t k_rows_settings[] = {
    { 0x1b6au, 0u, 0xffafu, SET_SUBMENU },                    /* About */
    { CMD_GROUP_FIRST,      0u, STR_GROUP_FIRST,      SET_SUBMENU },
    { CMD_GROUP_FIRST + 1u, 0u, STR_GROUP_FIRST + 1u, SET_SUBMENU },
    { CMD_GROUP_FIRST + 2u, 0u, STR_GROUP_FIRST + 2u, SET_SUBMENU },
    { CMD_GROUP_FIRST + 3u, 0u, STR_GROUP_FIRST + 3u, SET_SUBMENU },
    { 0x1f9au, 0xff98u, 0xff99u, 0x2838u },                   /* Reset Settings */
};
/* All four groups in screen order; k_group_start marks where each begins. */
static const menu_row_t k_rows_groups[] = {
    /* Playback */
    { CMD_SETTING, 0u, 0xffadu, 0x27b5u },                    /* Shuffle */
    { CMD_SETTING, 0u, 0xffacu, 0x27b9u },                    /* Repeat */
    { CMD_SETTING, 0u, STR_CROSSFADE_LABEL_ID, STR_CROSSFADE_SET_ID },
    { CMD_SETTING, 0u, 0xff9fu, 0x283eu },                    /* Sound Check */
    { 0x1f9eu, 0u, 0x27beu, 0x27bdu },                        /* EQ */
    { 0x1f6eu, 0xffa3u, 0xffdeu, 0x27abu },                   /* Audiobooks */
    /* Display */
    { 0x1f6au, 0xffaau, 0xffabu, 0x27a3u },                   /* Backlight Timer */
    { 0x1feau, 0u, 0xff9eu, 0x27b3u },                        /* Contrast */
    { CMD_SETTING, 0u, STR_FASTSLIDE_LABEL_ID, STR_FASTSLIDE_SET_ID },
    /* Menus: the Main Menu rows, then the Music menu and Options rows */
    { CMD_SETTING, 0u, 0xff95u, 0x25f3u },
    { CMD_SETTING, 0u, 0xff94u, 0x2605u },
    { CMD_SETTING, 0u, 0xff93u, 0x25f1u },
    { CMD_SETTING, 0u, 0xff92u, 0x25f5u },
    { CMD_SETTING, 0u, 0xff91u, 0x25f2u },
    { CMD_SETTING, 0u, 0xff90u, 0x260cu },
    { CMD_SETTING, 0u, 0xff8fu, 0x25f6u },
    { CMD_SETTING, 0u, 0xff8eu, 0x25f7u },
    { CMD_SETTING, 0u, 0xff8du, 0x2606u },
    { CMD_SETTING, 0u, 0xff8cu, 0x2604u },
    { CMD_SETTING, 0u, 0xff8bu, 0x25f8u },
    { CMD_SETTING, 0u, 0xff8au, 0x25fcu },
    { CMD_SETTING, 0u, 0xff89u, 0x25fdu },
    { CMD_SETTING, 0u, 0xff88u, 0x2600u },
    { CMD_SETTING, 0u, 0xff87u, 0x25fbu },
    { CMD_SETTING, 0u, 0xff86u, 0x260bu },                    /* Shuffle Songs */
    { CMD_SETTING, 0u, STR_SHUFFLE_LIKED_SET, STR_SHUFFLE_LIKED_ID },
    { CMD_SETTING, 0u, STR_RECENTLY_ADDED_SET, STR_RECENTLY_ADDED_ID },
    { CMD_SETTING, 0u, 0xff85u, 0x2602u },                    /* Backlight */
    { CMD_SETTING, 0u, 0xff84u, 0x2603u },                    /* Sleep */
    { CMD_SETTING, 0u, STR_PODCASTS_LABEL_ID, STR_PODCASTS_SET_ID },
    { CMD_SETTING, 0u, STR_COMPOSERS_LABEL_ID, STR_COMPOSERS_SET_ID },
    { CMD_SETTING, 0u, STR_AUDIOBOOKS_LABEL_ID, STR_AUDIOBOOKS_SET_ID },
    { CMD_SETTING, 0u, STR_HOLD_POPUP_LABEL_ID, STR_HOLD_POPUP_SET_ID },
    { CMD_SETTING, 0u, STR_RADIO_LABEL_ID, STR_RADIO_SET_ID },
    { 0x200eu, 0xff82u, 0xff83u, 0x2839u },                   /* Reset Menus */
    /* General */
    { 0x1f2au, 0u, 0xff9cu, 0x2835u },                        /* Date & Time */
    { 0x1fc2u, 0u, 0xffd8u, 0x27c0u },                        /* Language */
    { CMD_SETTING, 0u, 0xff9du, 0x27e0u },                    /* Clicker */
    { 0x1f32u, 0u, 0xff9bu, 0x2836u },                        /* Contacts */
    { 0x1b62u, 0u, 0xff9au, SET_SUBMENU },                    /* Legal */
};
static const uint8_t k_group_start[5] = { 0u, 6u, 9u, 35u, 40u };
typedef char xf2_group_rows_check[sizeof k_rows_groups / sizeof k_rows_groups[0] == 40u ? 1 : -1];
static const menu_row_t k_rows_music[] = {
    { 0x1dcau, 0x0307u, 0xffbeu, 0u },                        /* Playlists */
    { 0x1e9au, 0x0308u, 0xffbdu, 0u },                        /* Artists */
    { 0x1e5eu, 0x0309u, 0xffbcu, 0u },                        /* Albums */
    { CMD_LIKED, 0x0310u, STR_LIKED_ID, 0u },
    { 0x1e16u, 0x030au, 0xffbbu, 0u },                        /* Songs */
    { 0x1e76u, 0x030bu, 0xffbau, 0u },                        /* Podcasts, optional */
    { 0x1eb6u, 0x030cu, 0xffb9u, 0u },                        /* Genres */
    { 0x1e42u, 0x030du, 0xffb8u, 0u },                        /* Composers, optional */
    { 0x1dfau, 0x030eu, 0xffb7u, 0u },                        /* Audiobooks, optional */
};
static const menu_row_t k_rows_popup[] = {
    { CMD_POPUP_LIKE,   0x0307u, STR_POPUP_LIKE_ID,   0u },
    { CMD_POPUP_ARTIST, 0x0308u, STR_POPUP_ARTIST_ID, 0u },
    { CMD_POPUP_ALBUM,  0x0309u, STR_POPUP_ALBUM_ID,  0u },
    { CMD_POPUP_RADIO,  0x030au, STR_POPUP_RADIO_ID,  0u },
};
/* A live view can keep pointing at its resource, so each menu has its own. */
static uint32_t g_menu_main[1u + 23u * 10u];
static uint32_t g_menu_settings[1u + 6u * 10u];
static uint32_t g_menu_group[1u + 26u * 10u];
static uint32_t g_menu_popup[1u + 4u * 10u];
static uint32_t g_settings_group;

static const uint32_t * __attribute__((target("thumb"),noinline)) build_music_menu(void) {
    uint32_t m = g_last_menu_mask;
    g_music_menu_dyn[0] = 0u;
    for (uint32_t i = 0u; i < 9u; i++) {
        if ((i == 5u && !(m & MENU_BIT_PODCASTS)) || (i == 7u && !(m & MENU_BIT_COMPOSERS)) ||
            (i == 8u && !(m & MENU_BIT_AUDIOBOOKS))) continue;
        menu_add(g_music_menu_dyn, &k_rows_music[i], MENU_KIND_LIST);
    }
    return g_music_menu_dyn;
}
static const void * __attribute__((target("thumb"),noinline)) menu_resource(uint32_t id) {
    if (id == 0x25eeu) return build_music_menu();
    if (id == 0x2512u) return menu_build(g_menu_main, k_rows_main, 23u, MENU_KIND_MAIN);
    if (id == 0x278du) return menu_build(g_menu_settings, k_rows_settings, 6u, MENU_KIND_SETTINGS);
    if (id == 0x278fu) {
        uint32_t first = k_group_start[g_settings_group];
        return menu_build(g_menu_group, k_rows_groups + first,
                          k_group_start[g_settings_group + 1u] - first, MENU_KIND_SETTINGS);
    }
    if (id == MENU_HOLD_POPUP)
        return menu_build(g_menu_popup, k_rows_popup,
                          (g_last_menu_mask & MENU_BIT_RADIO) ? 4u : 3u, MENU_KIND_LIST);
    return (const void *)0;
}

static const struct { uint16_t id; char s[16]; } k_menu_strings[] = {
    { STR_GROUP_FIRST,         "Playback" },
    { STR_GROUP_FIRST + 1u,    "Display" },
    { STR_GROUP_FIRST + 2u,    "Menus" },
    { STR_GROUP_FIRST + 3u,    "General" },
    { STR_XFADE_2S,            "2 s" },
    { STR_XFADE_4S,            "4 s" },
    { STR_XFADE_6S,            "6 s" },
    { STR_CROSSFADE_LABEL_ID,  "Crossfade" },
    { STR_FASTSLIDE_LABEL_ID,  "Fast Slide" },
    { STR_PODCASTS_LABEL_ID,   "Music:Podcasts" },
    { STR_COMPOSERS_LABEL_ID,  "Music:Composers" },
    { STR_AUDIOBOOKS_LABEL_ID, "Music:Audiobks" },
    { STR_HOLD_POPUP_LABEL_ID, "Hold Select" },
    { STR_RADIO_LABEL_ID,      "Start Radio" },
    { STR_POPUP_RADIO_ID,      "Start Radio" },
    { STR_POPUP_ARTIST_ID,     "Browse Artist" },
    { STR_POPUP_ALBUM_ID,      "Browse Album" },
    { STR_POPUP_TITLE_ID,      "Options" },
    { 0xff83u,                 "Reset Menus" },
    { 0xff99u,                 "Reset Settings" },
};
static const char * __attribute__((target("thumb"),noinline)) menu_string(uint32_t id) {
    id &= 0xffffu;
    if (id == 0xfffbu) id = STR_GROUP_FIRST + g_settings_group; /* title, stock "Main Menu" */
    for (uint32_t i = 0u; i < sizeof k_menu_strings / sizeof k_menu_strings[0]; i++)
        if (k_menu_strings[i].id == id) return k_menu_strings[i].s;
    return (const char *)0;
}

/* Bits 26 and 14 of the menu word: 00 = 4 s (also after a reset), 01 = 2 s (the
 * old "On"), 10 = 6 s, 11 = Off. Stock never uses either bit. */
#define XFADE_BIT_LO MENU_BIT_CROSSFADE
#define XFADE_BIT_HI (1u << 14)
static uint32_t __attribute__((target("thumb"),noinline)) xf2_fade_mode(void) {
    uint32_t m = g_last_menu_mask;
    return ((m >> 26) & 1u) | ((m >> 13) & 2u);
}
uint32_t __attribute__((used,target("thumb"),noinline)) xf2_fade_label(void) {
    uint32_t sec = xf2_fade_sec();
    return sec ? STR_XFADE_2S - 1u + sec / 2u : STR_VALUE_OFF;
}
uint32_t hook_get_menu_mask(void *prefs);
void hook_set_menu_mask(void *prefs, uint32_t mask);
static void __attribute__((target("thumb"),noinline)) xf2_fade_step_body(uint8_t *settings) {
    void *prefs = *(void **)(settings + 0x58u);
    uint32_t m = hook_get_menu_mask(prefs);
    /* Off, 2, 4, 6 s, Off: mode 3, 1, 0, 2. */
    uint32_t next = (0x1302u >> (4u * xf2_fade_mode())) & 3u;
    m &= ~(XFADE_BIT_LO | XFADE_BIT_HI);
    if (next & 1u) m |= XFADE_BIT_LO;
    if (next & 2u) m |= XFADE_BIT_HI;
    g_xf2_auto_off = 0u; /* a deliberate change also ends a lockout */
    XF_BOOT_FAULT = 0u;
    hook_set_menu_mask(prefs, m);
}
void __attribute__((used)) xf2_fade_step(uint8_t *settings) { xf2_fade_step_body(settings); }

/* Stock Reset Main Menu (0xb8078) rewrites the whole word. Keep the settings
 * that no longer live on that screen: Crossfade and Fast Slide. */
void hook_reset_menus(void *prefs, uint32_t mask) {
    uint32_t keep = XFADE_BIT_LO | XFADE_BIT_HI | MENU_BIT_FASTSLIDE;
    mask |= ((uint32_t (*)(void *))0x0006d2f0)(prefs) & keep;
    ((void (*)(void *, uint32_t))0x000c4358)(prefs, mask);
}

/* Value of a setting row. Our On/Off rows share stock's Main Menu handler. */
int __attribute__((used,target("thumb"),noinline)) xf2_is_toggle(uint32_t id) {
    static const uint16_t ids[] = {
        STR_SHUFFLE_LIKED_ID, STR_RECENTLY_ADDED_ID, STR_HOLD_POPUP_SET_ID, STR_RADIO_SET_ID,
        STR_PODCASTS_SET_ID, STR_COMPOSERS_SET_ID, STR_AUDIOBOOKS_SET_ID, STR_FASTSLIDE_SET_ID };
    if (id == STR_CROSSFADE_SET_ID) return 2;
    for (uint32_t i = 0u; i < sizeof ids / sizeof ids[0]; i++)
        if (ids[i] == id) return 1;
    return 0;
}
__attribute__((naked)) void hook_setting_val_ext(void) {
    __asm__ volatile(
        "push {r0-r3,ip,lr}\nmov r0,r2\nbl xf2_is_toggle\nmov ip,r0\n"
        "cmp ip,#2\nbne 1f\nbl xf2_fade_label\nmov fp,r0\nmov ip,#2\n"
        "1: str ip,[sp,#16]\npop {r0-r3,ip,lr}\n"
        "cmp ip,#1\nldrlt pc,=0x700f8\nldreq pc,=0x7099c\n"
        /* Stock's two reply forms: a label id, or its text. */
        "cmp r1,r0\nldreq pc,=0x70440\ncmp r1,r3\nldreq pc,=0x709dc\nldr pc,=0x70a28\n.ltorg\n");
}
__attribute__((naked)) void hook_setting_click_ext(void) {
    __asm__ volatile(
        "push {r0-r3,ip,lr}\nbl xf2_is_toggle\nstr r0,[sp,#16]\npop {r0-r3,ip,lr}\n"
        "cmp ip,#1\nldrlt pc,=0xc53ac\nldreq pc,=0xc5e40\n"
        "mov r0,r4\nbl xf2_fade_step\nldr pc,=0xc5eac\n.ltorg\n");
}
#endif
