/*
 * Shared stock firmware addresses for iPod Mini 2G (Firmware-7.2.6.1 / PP5020).
 * All addresses are verified against osos_stock.bin (virtual 0x00000000 == physical 0x10000000).
 */
#ifndef STOCK_MINI_2G_H
#define STOCK_MINI_2G_H

#include <stdint.h>

/* LCD framebuffer: 138x110 2-bpp packed grayscale (36-byte row stride, 3960 bytes total) */
#define MINI_LCD_FB_ADDR       0x103cdc9cu
#define MINI_LCD_FB            ((uint8_t *)MINI_LCD_FB_ADDR)
#define MINI_LCD_WIDTH         138u
#define MINI_LCD_HEIGHT        110u
#define MINI_LCD_STRIDE        36u
#define MINI_LCD_FB_SIZE       (MINI_LCD_HEIGHT * MINI_LCD_STRIDE)

/* USB Mass Storage BOT / SCSI dispatch */
typedef uint32_t (*fn_scsi_exec_t)(void *lun, void *cmd_obj);
typedef uint32_t (*fn_usb_bot_send_t)(void *bot, const void *buf, uint32_t len);
#define STOCK_SCSI_EXEC        ((fn_scsi_exec_t)0x00112e9cu)
#define STOCK_USB_BOT_SEND     ((fn_usb_bot_send_t)0x000ddef0u)

/* Hard system reset (PP5020 IRAM reset stub -> DEV_RS = 4, cold boot from flash) */
typedef void (*fn_stock_reboot_t)(void);
#define STOCK_REBOOT           ((fn_stock_reboot_t)0x00000f74u)

/* AppMgr / ScreenManager / MenuView native menu push & pop call chain */
typedef void *(*fn_get_appmgr_t)(void);
typedef void (*fn_appmgr_push_state_def_t)(void *app, uint32_t enter_tcmd);
typedef void (*fn_appmgr_bind_key_t)(void *app, uint32_t kind, uint32_t key, uint32_t tcmd);
typedef void (*fn_appmgr_pop_state_t)(void *app);
typedef void (*fn_appmgr_set_str_t)(void *app, uint32_t data_id, uint32_t str_id);
typedef void (*fn_appmgr_set_str_prov_t)(void *app, uint32_t data_id, uint32_t str_id, void *prov);
typedef int32_t (*fn_appmgr_get_str_id_t)(void *app, uint32_t data_id);
typedef uint32_t (*fn_appmgr_get_str_cls_t)(void *app, uint32_t data_id);
typedef void *(*fn_get_singleton_t)(uint32_t class_id);
typedef void (*fn_slide_to_view_t)(void *mgr, int view_id, uint32_t dir, uint32_t speed, uint32_t dur);
typedef void (*fn_load_menu_res_t)(void *menu_view, uint32_t menu_id);
typedef void (*fn_ui_hold_event_t)(void *ev);
#define STOCK_GET_APPMGR            ((fn_get_appmgr_t)0x000695dcu)
#define STOCK_APPMGR_PUSH_STATE_DEF ((fn_appmgr_push_state_def_t)0x0001bcf8u)
#define STOCK_APPMGR_BIND_KEY       ((fn_appmgr_bind_key_t)0x0001bd38u)
#define STOCK_APPMGR_POP_STATE      ((fn_appmgr_pop_state_t)0x0001bc98u)
#define STOCK_APPMGR_SET_STR        ((fn_appmgr_set_str_t)0x00095bd8u)
#define STOCK_APPMGR_SET_STR_PROV   ((fn_appmgr_set_str_prov_t)0x00095b60u)
#define STOCK_APPMGR_GET_STR_ID     ((fn_appmgr_get_str_id_t)0x0006f700u)
#define STOCK_APPMGR_GET_STR_CLS    ((fn_appmgr_get_str_cls_t)0x0006d780u)
#define STOCK_GET_SINGLETON         ((fn_get_singleton_t)0x000623fcu)
#define STOCK_SLIDE_TO_VIEW         ((fn_slide_to_view_t)0x0001bf78u)
#define STOCK_LOAD_MENU_RES         ((fn_load_menu_res_t)0x0004ebe0u)
#define STOCK_UI_HOLD_EVENT         ((fn_ui_hold_event_t)0x00091d70u)

/* ListView / iTunesDB TrackRecord helpers */
typedef int32_t (*fn_listview_get_sel_t)(void *lv);
typedef void (*fn_tr_get_str_t)(const void *tr, const uint16_t **ptr, uint32_t *len);
typedef int (*fn_utf16_cmp_t)(void *collator, const uint16_t *a, uint32_t alen, const uint16_t *b, uint32_t blen);
#define STOCK_LISTVIEW_GET_SEL      ((fn_listview_get_sel_t)0x00092018u)
#define STOCK_TR_GET_ARTIST         ((fn_tr_get_str_t)0x00074b28u)
#define STOCK_TR_GET_ALBUM          ((fn_tr_get_str_t)0x00074adcu)
#define STOCK_TR_GET_GENRE          ((fn_tr_get_str_t)0x00074d78u)
#define STOCK_UTF16_CMP             ((fn_utf16_cmp_t)0x00040cdcu)

/* Stock PlayQueue builder & playback start (verified from 0xa1af4 / 0xa1580 / 0xbfeb0) */
typedef void (*fn_db_free_queue_t)(void *db);
typedef int (*fn_db_alloc_queue_t)(void *db, void **out_q);
typedef int (*fn_q_append_t)(void *entry, void *q, uint32_t a, uint32_t b);
typedef void (*fn_q_set_shuffle_t)(void *q, uint32_t en);
typedef int (*fn_ctrl_set_queue_t)(void *ctrl, void *entry);
typedef int (*fn_ctrl_play_entry_t)(void *ctrl, void *entry, uint32_t flag);
typedef void (*fn_notify_tag_t)(uint32_t tag);
typedef void (*fn_np_refresh_t)(void *np);
#define STOCK_DB_FREE_QUEUE         ((fn_db_free_queue_t)0x000514c8u)
#define STOCK_DB_ALLOC_QUEUE        ((fn_db_alloc_queue_t)0x000985c0u)
#define STOCK_Q_APPEND              ((fn_q_append_t)0x00046facu)
#define STOCK_Q_SET_SHUFFLE         ((fn_q_set_shuffle_t)0x000c4c20u)
#define STOCK_CTRL_SET_QUEUE        ((fn_ctrl_set_queue_t)0x000a3488u)
#define STOCK_CTRL_PLAY_ENTRY       ((fn_ctrl_play_entry_t)0x000a2ec0u)
#define STOCK_NOTIFY_TAG            ((fn_notify_tag_t)0x000c1124u)
#define STOCK_NP_REFRESH            ((fn_np_refresh_t)0x000d9478u)

#endif /* STOCK_MINI_2G_H */
