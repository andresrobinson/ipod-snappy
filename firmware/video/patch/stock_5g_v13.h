/*
 * Verified stock iPod Video 5G/5.5G v1.3 (Firmware-13.6.3) addresses,
 * MMIO registers, function signatures, and UI/DB constants.
 *
 * Shared by patch/snappy.c and all test/measurement harnesses so stock
 * addresses are never hand-retyped.
 */
#ifndef STOCK_5G_V13_H
#define STOCK_5G_V13_H

#include <stdint.h>

/* ---------------- PP5022 Hardware MMIO ---------------- */
#define USEC_TIMER          (*(volatile uint32_t *)0x60005010u)
#define TIMER2_CFG          (*(volatile uint32_t *)0x60005008u)
#define TIMER2_VAL          (*(volatile uint32_t *)0x6000500cu)
#define CPU_INT_STAT        (*(volatile uint32_t *)0x60004000u)
#define CPU_INT_EN_STAT     (*(volatile uint32_t *)0x60004020u)
#define CPU_INT_EN          (*(volatile uint32_t *)0x60004024u)
#define CPU_INT_DIS         (*(volatile uint32_t *)0x60004028u)
#define CLOCK_SOURCE        (*(volatile uint32_t *)0x60006020u)
#define PLL_CONTROL         (*(volatile uint32_t *)0x60006034u)
#define CPU_CTL             (*(volatile uint32_t *)0x60007000u)
#define COP_CTL             (*(volatile uint32_t *)0x60007004u)

/* ---------------- Stock 5G v1.3 Function Types ---------------- */
typedef void *(*fn_create_task_t)(const char *name, void (*entry)(void), void *arg,
                                  uint32_t prio, uint32_t stack_sz, uint32_t has_q, uint32_t q_len);
typedef void (*fn_sleep_ms_t)(uint32_t ms);
typedef void (*fn_post_key_t)(int keycode, int is_down, int is_isr);
typedef void (*fn_post_event_t)(void *ev, int is_isr);
typedef void (*fn_dispatch_ev_t)(void *ev);
typedef void (*fn_timer_set_t)(void *timer, uint32_t ms);
typedef void *(*fn_scsi_exec_t)(void *out_status, void *lun, void *cmd_obj);
typedef uint32_t (*fn_scsi_send_in_t)(void *cmd_obj, uint32_t len, void **buf_ptr_ptr);
typedef void *(*fn_get_art_t)(void *out_ref, void *mgr, uint32_t tid_lo, uint32_t tid_hi,
                              uint32_t fmt, uint32_t unk, uint32_t urgent);
typedef int (*fn_art_read_t)(void *file, uint32_t len, void *buf, uint32_t *bytes_read);
typedef int (*fn_art_blit_t)(void *art_img, void *view_ctx);
typedef void *(*fn_art_lock_t)(uint32_t handle);
typedef void (*fn_art_fmt_info_t)(void *out_info, int fmt_id);
typedef void (*fn_bmp_setup_t)(void *bmp_desc, void *dst_pixo_bmp);
typedef void (*fn_bmp_placeholder_t)(void *dst_pixo_bmp, void *desc, int a2, int a3);
typedef void (*fn_art_drain_t)(void *mgr);
typedef void (*fn_audio_start_t)(void *pcmq);
typedef int (*fn_np_handle_ev_t)(uint8_t *np, void *ev);
typedef int (*fn_get_rating_t)(void *track_ref);
typedef void (*fn_set_rating_t)(void *track_ref, int rating);
typedef uint64_t (*fn_get_dbid_t)(void *track_ref);
typedef void (*fn_lcd_blit_t)(void *a, int32_t *rect, int c);
typedef int (*fn_dispatch_cmd_t)(void *cmd_ev, void *arg);
typedef int (*fn_filter_track_t)(void *db, uint8_t *entry, void *arg2);
typedef uint8_t *(*fn_get_track_rec_t)(uint8_t *entry);
typedef void (*fn_db_void_t)(void *db);
typedef uint32_t (*fn_db_count_t)(void *db);
typedef uint32_t (*fn_db_mode_t)(void *db);
typedef void (*fn_cstr_to_pstr_t)(const char *cstr, void *pstr, uint32_t max_len);
typedef void *(*fn_get_settings_t)(void);
typedef uint32_t (*fn_get_main_mask_t)(void *prefs);
typedef void (*fn_set_main_mask_t)(void *prefs, uint32_t mask);
typedef void (*fn_menu_set_vis_t)(uint32_t item_id, uint32_t menu_id, uint32_t vis);
typedef void *(*fn_irq_disp_t)(uint32_t *frame);
typedef void (*fn_slide_start_t)(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3,
                                 uint32_t a4, uint32_t a5, uint32_t a6, uint32_t a7, uint32_t a8);
typedef void (*fn_slide_step_t)(void *sv, int first);
typedef void (*fn_set_boot_mode_t)(uint32_t mode);
typedef void (*fn_reboot_t)(void);
typedef int (*fn_kph_handler_t)(void *raw_ev);
typedef void (*fn_db_mark_dirty_t)(void *owner, int dirty);
typedef void (*fn_db_notify_t)(void *obs, uint32_t tag, void *tr, void *arg, int unk);
typedef void *(*fn_pixo_new_t)(uint32_t size);
typedef void *(*fn_menu_screen_ctor_t)(void *buf);
typedef void *(*fn_get_app_mgr_t)(void);
typedef void (*fn_push_screen_t)(void *parent, void *ctrl);
typedef void *(*fn_get_nav_t)(void);
typedef void (*fn_nav_pop_t)(void *nav);
typedef void *(*fn_get_mmv_t)(void);
typedef void *(*fn_mmv_find_view_t)(void *mmv, int16_t view_id);
typedef void (*fn_tr_get_str_t)(const void *tr, const uint16_t **out_ptr, uint32_t *out_len);
typedef void (*fn_tr_copy_str_t)(const void *tr, uint16_t *pstr_buf_256);
typedef int (*fn_u16_cmp_t)(int flags, const uint16_t *s1, uint32_t l1, const uint16_t *s2, uint32_t l2);
typedef void (*fn_db_free_t)(void *ptr);
typedef void *(*fn_player_get_tply_t)(void *player);
typedef int (*fn_tply_valid_t)(void *tply);
typedef int (*fn_apply_sc_t)(void *tply, uint16_t sc);
typedef void (*fn_reset_sc_t)(void *tply);
typedef void *(*fn_get_track_mgr_t)(void);
typedef uint8_t *(*fn_find_track_by_id_t)(void *mgr, uint32_t tid);
typedef uint8_t *(*fn_db_unwrap_t)(void *db);
typedef void (*fn_mutex_t)(void *mtx);
typedef void (*fn_tmgr_clear_t)(void *tmgr);
typedef int (*fn_tmgr_new_q_t)(void *tmgr, void *sdb, void **out_q);
typedef int (*fn_pq_append_t)(void *entry, void *pq, int a2, int a3);
typedef void (*fn_pq_set_shuf_t)(void *pq, int mode, int a2);
typedef void *(*fn_tmgr_get_entry_t)(void *tmgr, uint32_t idx);
typedef int (*fn_player_bind_t)(void *player, void *entry);
typedef int (*fn_player_play_t)(void *player, void *entry, uint32_t flags);
typedef void (*fn_np_refresh_t)(void *np);
typedef void (*fn_slide_to_np_t)(void *target, int a1, int a2);

/* ---------------- Stock 5G v1.3 Function Addresses ---------------- */
#define STOCK_CREATE_TASK   ((fn_create_task_t)0x0011c808u)
#define STOCK_SLEEP_MS      ((fn_sleep_ms_t)0x0011c9fcu)
#define STOCK_POST_KEY      ((fn_post_key_t)0x001ac198u)
#define STOCK_POST_EVENT    ((fn_post_event_t)0x00151a40u)
#define STOCK_DISPATCH_EV   ((fn_dispatch_ev_t)0x00151890u)
/* Player::GetPositionMs: wrapper -> state+0x2778, capped by +0x2998.
 * Verified stock callers: NP 0x1e7758, 0x1e91f8, 0x1e9be0. */
#define STOCK_PLAYER_POSITION ((uint32_t (*)(void *))0x0009bb30u)
#define STOCK_TIMER_SET     ((fn_timer_set_t)0x000bfde8u)
#define STOCK_SCSI_EXEC     ((fn_scsi_exec_t)0x00128938u)
#define STOCK_SCSI_SEND_IN  ((fn_scsi_send_in_t)0x001da4f8u)
#define STOCK_GET_ART       ((fn_get_art_t)0x002052f0u)
#define STOCK_ART_READ      ((fn_art_read_t)0x00225594u)
#define STOCK_ART_BLIT      ((fn_art_blit_t)0x00205c84u)
#define STOCK_ART_LOCK      ((fn_art_lock_t)0x001bca14u)
#define STOCK_ART_FMT_INFO  ((fn_art_fmt_info_t)0x00135038u)
#define STOCK_BMP_SETUP     ((fn_bmp_setup_t)0x00217884u)
#define STOCK_BMP_PLACEHOLDER ((fn_bmp_placeholder_t)0x0013b670u)
#define STOCK_ART_DRAIN     ((fn_art_drain_t)0x00206860u)
#define STOCK_AUDIO_START   ((fn_audio_start_t)0x002404dcu)
#define STOCK_NP_HANDLE_EV  ((fn_np_handle_ev_t)0x001eeb54u)
#define STOCK_GET_RATING    ((fn_get_rating_t)0x0021db6cu)
#define STOCK_SET_RATING    ((fn_set_rating_t)0x0021e2ccu)
#define STOCK_GET_DBID      ((fn_get_dbid_t)0x0021d088u)
#define STOCK_LCD_BLIT      ((fn_lcd_blit_t)0x0017ef98u)
#define STOCK_DISPATCH_CMD  ((fn_dispatch_cmd_t)0x0013d524u)
#define STOCK_FILTER_TRACK  ((fn_filter_track_t)0x001142a8u)
#define STOCK_GET_TRACK_REC ((fn_get_track_rec_t)0x0009e418u)
#define STOCK_DB_CLR_ARTIST ((fn_db_void_t)0x000a3620u)
#define STOCK_DB_CLR_ALBUM  ((fn_db_void_t)0x000a34b8u)
#define STOCK_DB_CLR_SONG   ((fn_db_void_t)0x000a3504u)
#define STOCK_DB_CLR_TRACK  ((fn_db_void_t)0x000a3450u)
#define STOCK_DB_CLR_CUR    ((fn_db_void_t)0x000a376cu)
#define STOCK_DB_INVAL_FLT  ((fn_db_void_t)0x000a37a8u)
#define STOCK_DB_FREE       ((fn_db_free_t)0x000a7f9cu)
#define STOCK_TR_GET_ARTIST  ((fn_tr_get_str_t)0x0009f904u)  /* locked pool only (inside FilterTrack) */
#define STOCK_TR_GET_ALBUM   ((fn_tr_get_str_t)0x0009f8b8u)  /* locked pool only (inside FilterTrack) */
#define STOCK_TR_COPY_ARTIST ((fn_tr_copy_str_t)0x0009f8f0u) /* unlocked-safe -> 0x9f0c4: [u16 len][u16[255]] (512 B) */
#define STOCK_TR_COPY_ALBUM  ((fn_tr_copy_str_t)0x0009f8a4u) /* unlocked-safe -> 0x9f0c4: [u16 len][u16[255]] (512 B) */
typedef int (*fn_db_row_artist_t)(void *db, uint32_t row, uint16_t *pstr);
#define STOCK_DB_ROW_ARTIST  ((fn_db_row_artist_t)0x0009cd18u)
typedef int (*fn_db_row_album_pstr_t)(void *db, uint32_t row, uint16_t *pstr);
#define STOCK_DB_ROW_ALBUM_PSTR ((fn_db_row_album_pstr_t)0x0009ca50u)
typedef uint32_t (*fn_pstr_to_cstr_t)(const uint16_t *pstr, void *dst, uint32_t dst_sz, uint32_t flg);
#define STOCK_PSTR_TO_CSTR     ((fn_pstr_to_cstr_t)0x001e99c0u)
typedef int (*fn_list_get_row_text_t)(void *provider, int req, int prop, uint32_t row, int *out);
#define STOCK_LIST_GET_ROW_TEXT ((fn_list_get_row_text_t)0x001ec614u)
#define STOCK_ROWTEXT_REQ       0x5374514eu /* 'NPQT' (stock ListWidget GetRowText) */
#define STOCK_PROP_ALBUM_ARTIST 0x6422u
#define STOCK_SV_TEXT_TAG       0x53747220u /* 'Str ' (StringView text request, 0x244350) */     /* parallels DB:: album row artist (0x9cd18) */
#define STOCK_VIEW_IT_INIT      ((void (*)(void *, void *))0x001e2828u)
#define STOCK_VIEW_IT_NEXT      ((int (*)(void *, void **))0x001e27e0u)
#define STOCK_VIEW_IT_END       ((void (*)(void *))0x001e2838u)
#define STOCK_SV_PAINT70        ((void (*)(void *, void *, int32_t *))0x002448b4u)
#define STOCK_RES_GET           ((void *(*)(void *, uint32_t, uint32_t))0x0021f258u)
#define STOCK_U16_CMP       ((fn_u16_cmp_t)0x00091c7cu)
#define STOCK_DB_TRACK_CNT  ((fn_db_count_t)0x0009df68u)
#define STOCK_GET_SHUFFLE   ((fn_db_mode_t)0x0009edb0u) /* 0=Off, 1=Songs, 2=Albums */
#define STOCK_GET_REPEAT    ((fn_db_mode_t)0x0009e96cu) /* 0=Off, 1=All, 2=One */
#define STOCK_CSTR_TO_PSTR  ((fn_cstr_to_pstr_t)0x00092948u)
#define STOCK_GET_SETTINGS  ((fn_get_settings_t)0x00193090u)
#define STOCK_GET_MAIN_MASK ((fn_get_main_mask_t)0x0009d880u)
#define STOCK_SET_MAIN_MASK ((fn_set_main_mask_t)0x000b34acu)
#define STOCK_MENU_SET_VIS  ((fn_menu_set_vis_t)0x0024bc38u)
#define STOCK_IRQ_DISP      ((fn_irq_disp_t)0x00277128u)
#define STOCK_SLIDE_START   ((fn_slide_start_t)0x002023a4u)
#define STOCK_SLIDE_STEP    ((fn_slide_step_t)0x002028fcu)
#define STOCK_SET_BOOT_MODE ((fn_set_boot_mode_t)0x0000104cu) /* 1='diskmode' */
#define STOCK_REBOOT        ((fn_reboot_t)0x00001630u)        /* PP5022 DEV_RS=4 */
#define STOCK_KPH_HANDLER   ((fn_kph_handler_t)0x0013d4f8u)   /* UI-thread 'kP&H' handler @ 0x2a9bc8 */
#define NAV_SCREEN_VT       0x0066dbf0u                       /* NavScreen vtable */
#define NAV_CMD_SONGS       0x0000410eu                       /* Music > Songs / Liked NavScreen ID @ +0x24 */
#define STOCK_DB_MARK_DIRTY ((fn_db_mark_dirty_t)0x000b3ee0u)
#define STOCK_DB_NOTIFY     ((fn_db_notify_t)0x000b2bc4u)
#define STOCK_PIXO_NEW      ((fn_pixo_new_t)0x0025a974u)
#define STOCK_MENU_SCR_CTOR ((fn_menu_screen_ctor_t)0x001fd33cu)
#define STOCK_MENU_SCR_VT   0x00672148u
#define STOCK_MENU_ON_EVENT 0x0018e4a0u
#define STOCK_MENU_SHOW     0x0028f27cu
#define STOCK_MENU_HIDE     0x0028f3b0u
#define STOCK_GET_APP_MGR   ((fn_get_app_mgr_t)0x001d30d8u)
#define STOCK_PUSH_SCREEN   ((fn_push_screen_t)0x001f8d64u)
#define STOCK_GET_NAV       ((fn_get_nav_t)0x0013c240u)
#define STOCK_NAV_POP       ((fn_nav_pop_t)0x0013c228u)
#define STOCK_GET_MMV       ((fn_get_mmv_t)0x0019ec64u)
#define STOCK_MMV_FIND_VIEW ((fn_mmv_find_view_t)0x0019e274u)
#define STOCK_PLAYER_GET_TPLY ((fn_player_get_tply_t)0x000ac46cu)
#define STOCK_TPLY_IS_VALID   ((fn_tply_valid_t)0x0010f7f8u)
#define STOCK_APPLY_SC        ((fn_apply_sc_t)0x00106ae0u)       /* WM8758 analog Sound Check */
#define STOCK_RESET_SC        ((fn_reset_sc_t)0x0010bf54u)       /* reset Sound Check to unity */
#define STOCK_GET_TRACK_MGR   ((fn_get_track_mgr_t)0x00196418u)
#define STOCK_FIND_TRACK_ID   ((fn_find_track_by_id_t)0x00235aecu)
#define STOCK_TR_COPY_GENRE   ((fn_tr_copy_str_t)0x0009fb8cu)
#define MPL_FILTER_RET(k, e) (k)
#define STOCK_DB_UNWRAP       ((fn_db_unwrap_t)0x0009bc6cu)
typedef void (*fn_pool_get_t)(void *pool, uint32_t off, const uint16_t **out_s, uint32_t *out_blen);
#define STOCK_POOL_GET        ((fn_pool_get_t)0x0009efe0u)
#ifdef PATCH_MAIN_PLAYLISTS
#define STOCK_DB_PL_SLOT_COUNT ((uint32_t (*)(uint8_t *))0x0009e008u)
#define STOCK_DB_PL_TITLE ((int (*)(uint8_t *, uint32_t, uint16_t *))0x0009cf90u)
#define STOCK_PL_NODE_TITLE ((void (*)(uint8_t *, uint16_t *))0x0009e42cu)
#define STOCK_DB_SEL_PL ((int (*)(uint8_t *, uint32_t, uint32_t))0x000914acu)
#endif
#define STOCK_MUTEX_LOCK      ((fn_mutex_t)0x000c9a84u)
#define STOCK_MUTEX_UNLOCK    ((fn_mutex_t)0x000c9b58u)
#define STOCK_TMGR_CLEAR      ((fn_tmgr_clear_t)0x0019630cu)
#define STOCK_TMGR_NEW_Q      ((fn_tmgr_new_q_t)0x00196790u)
#define STOCK_PQ_APPEND       ((fn_pq_append_t)0x00093504u)
#define STOCK_PQ_SET_SHUF     ((fn_pq_set_shuf_t)0x000b36b8u)
#define STOCK_TMGR_GET_ENTRY  ((fn_tmgr_get_entry_t)0x00235a54u)
#define STOCK_PLAYER_BIND     ((fn_player_bind_t)0x000acd80u)
#define STOCK_PLAYER_PLAY     ((fn_player_play_t)0x000ac6f4u)
#define STOCK_NP_REFRESH      ((fn_np_refresh_t)0x001ed8f4u)
#define STOCK_SLIDE_TO_NP     ((fn_slide_to_np_t)0x0024fd6cu)
#define STOCK_NP_SLIDE_TARGET 0x108233bcu

#define STOCK_UI_READY_500_ADDR     0x1081e128u /* MP3ExampleTask sets 500 @ 0x16b08c after InitApps & root push */
#define STOCK_LCD_FIRST_BLIT_ADDR   0x1081ec55u /* transient batch lock: set 0x17eff0, cleared 0x0c302c */
#define STOCK_RTXC_TICK_ADDR        0x1081db14u /* RTXC tick counter (@ 0x1081daf4+0x20, reloaded 0 on Reset) */
#define STOCK_RTXC_CLKBLK_FREE_ADDR 0x1081db1cu /* RTXC CLKBLK free list head (@ 0x1081daf4+0x28) */
#define STOCK_BOOT_ONCE_LATCH_ADDR  0x1081db30u /* Unreferenced 4B .data word (@ ROM 0x69bdd4=0, reloaded 0 on Reset @ 0x838b8) */
#define STOCK_COP_AUDIO_STATE_ADDR  0x1493c8dcu /* Uncached COP AudioEngine (0x14939f60)+0x297c: [0]=mState (2=STOPPED), [1]=dma (0=idle) */
#define STOCK_ALLOC_CLKBLK       ((void *(*)(void))0x000a614cu) /* Inactive 24B CLKBLK inside [0x1084b7ac..0x109368d8) */
#define STOCK_MENU_RELOAD        ((void (*)(void *))0x0023cb0cu) /* MenuListView::ReloadMenu (vt 0x6775b8+0xc8) */
#define STOCK_MENULIST_VT        0x006775b8u
#define MV_VT_SET_VISIBLE   (0x9cu / 4u)  /* View::SetVisible(mv, vis) @ 0x19d06c */
#define MV_VT_SELECT_ROW    (0x15cu / 4u) /* ListView::SelectRow(mv, row, redraw) @ 0x19f160/0x23ccb0 */
#define MMV_VT_GET_SEL_ROW  (0x160u / 4u) /* MainMenuView::GetSelectedRow(mmv) @ 0x19ec7c */
#define MMV_VT_SET_FOCUS    (0x1d4u / 4u) /* MainMenuView::SetFocusedView(mmv, view) @ 0x19dcd0 */

/* ---------------- Framebuffer, Keys & UI Constants ---------------- */
#define LCD_FB_ADDR         0x10885db0u /* 320x240 RGB565 framebuffer (stride 640 B) */
#define LCD_WIDTH           320u
#define LCD_HEIGHT          240u

#define KEY_MENU            0x6e
#define KEY_SELECT          0x6f
#define KEY_NEXT            0x5a
#define KEY_PREV            0x59
#define KEY_PLAY            0x10
#define EV_KEY_PRESS_HOLD   0x6b502648u /* 'kP&H' */
#define EV_KEY_AUTOREPEAT   0x6b417574u /* 'kAut' */

#define NP_CONTAINER_VID    0x5fceu /* NowPlaying Pixo container View ID */
#define NP_CHILD_CNTL_VID   0x63c4u /* Scrubber/controls child View in np->obs */
#define NP_TITLE_VID        0x63bdu /* NowPlaying Title StringView ID */
#define TAG_CNTL            0x436e746cu /* 'Cntl' */
#define SETTINGS_SHUFFLE_OFF 0x1cu  /* Settings+0x1c: 0=Off, 1=Songs, 2=Albums */
#define SETTINGS_REPEAT_OFF  0x1du  /* Settings+0x1d: 0=Off, 1=All, 2=One */
/* Stock firmware BMap RGB565 pixel data addresses (osos.bin mapped at 0x00000000) */
#define STOCK_BMAP_STAR_PIX     0x003dccb4u /* BMap 0x5ed7: 35x31, rb=72 (36 px stride), ink x=1..33 y=0..30 */
#define STOCK_BMAP_REP_ALL_PIX  0x003db9b0u /* BMap 0x5ec9: 21x19, rb=44 (22 px stride) */
#define STOCK_BMAP_REP_ONE_PIX  0x003dbd10u /* BMap 0x5eca: 21x19, rb=44 (22 px stride) */
#define STOCK_BMAP_SHUFFLE_PIX  0x003dc070u /* BMap 0x5ecb: 21x19, rb=44 (22 px stride) */
#define NP_SINGLETON_ADDR   0x1081da18u /* NowPlaying singleton ptr */
#define KEY_HOLD_STATE_ADDR 0x1081e114u /* active hold key byte @ +0x01 */
#define KEY_DOWN_TABLE_ADDR 0x10883474u /* byte flag per keycode @ +4 + keycode */
#define KEY_SUPP_TABLE_ADDR 0x10883589u /* stock key-up suppress table @ +keycode (0x1ac244) */


/* LCD power state: 0x17ee70 accepts 1 (off) / 4 (up), stores at
 * 0x17ee90; flush EndUpdate only clears ec55, never this byte. */
#define STOCK_LCD_READY_STATE_ADDR 0x1081ec56u

/* Menu ownership operations used by deferred post-InitApps reconstruction. */
#define STOCK_MENU_CREATE_CONTEXT ((void *(*)(void *, int16_t))0x00218258u)
#define STOCK_MENU_CREATE ((void *(*)(int16_t))0x0021829cu)
#define STOCK_MENU_COUNT(m) (*(const uint32_t *)(*(const uint8_t **)((const uint8_t *)(m) + 4u) + 4u))
#define STOCK_MENU_ITEM ((void *(*)(void *, uint32_t))0x00218580u)
#define STOCK_MENU_REMOVE ((void *(*)(void *, uint32_t))0x0021838cu)
#define STOCK_MENU_INSERT ((void (*)(void *, void *, int32_t))0x002182dcu)
#define STOCK_MENU_APPEND ((void (*)(void *, void *))0x00218248u)
#define STOCK_MENU_DELETE ((void (*)(void *))0x00218678u)
#define STOCK_MENU_DELETE_ROW(r) stock_menu_delete_row_once((r))
static inline void stock_menu_delete_row_once(void *row) {
    ((void (*)(void *))(*(const uintptr_t **)row)[1])(row);
}
#define STOCK_MENU_REFRESH ((void (*)(void *, void *))0x0023cc90u)
/* Same synchronous MnuS path used by MenuListView::OnShow (0x23cd90). */
#define STOCK_MENU_ON_SHOW ((void (*)(void *, uint32_t))0x0023cbd4u)


/* Stock scene factory: owner, native parent, serialized widget, resolver, flags. */
typedef void *(*fn_create_widget_t)(void *, void *, const void *, void *, uint32_t);
#define STOCK_GET_WIDGET_CONTEXT ((void *(*)(void))0x0013d480u)
#define STOCK_SET_WIDGET_CONTEXT ((void (*)(void *))0x0013d4e4u)
#define STOCK_CREATE_WIDGET ((fn_create_widget_t)0x0021a4f4u)

/* Player::SetGapless -> queued Audio command 0x35; five copied scalar parameters. */
typedef int (*fn_native_gapless_t)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t);
#define STOCK_NATIVE_GAPLESS ((fn_native_gapless_t)0x0010df54u)

#endif /* STOCK_5G_V13_H */

/* PixoMenuList extent (list vtable +0x80): recompute content height from the normal row template (task 096). */
typedef void (*fn_list_extent_t)(void *list);
#define STOCK_LIST_EXTENT ((fn_list_extent_t)0x0023ac20u)
