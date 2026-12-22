/* XFADE2 images: armed at idle when Settings > Playback > Crossfade is on, or
 * by the USB command. A fault, a runaway skip or a USB disarm locks the
 * automatic arming out until the next restart or a change of the setting. */
#ifndef XFADE2_FAILSAFE_H
#define XFADE2_FAILSAFE_H
#include <stdint.h>

#define XF2_HOST_ARM_DELAY_US      3000000u   /* defer UI-ready after first Main Menu LCD blit */
#define XF2_DECODE_WAIT_CAP        5000000u

/* Host arm FSM (single byte — DSAR and UI loop both consult this only):
 * 0 IDLE — disarmed, no pending ARME
 * 1 PENDING — ARME accepted, waiting for UI loop
 * 2 ARMED — xf2_boot() completed once for this boot; re-ARME must not malloc again
 */
#define XF2_HOST_IDLE    0u
#define XF2_HOST_PENDING 1u
#define XF2_HOST_ARMED   2u
#define XF2_HOST_FAILED  3u

/* SCSI ARME / DSAR status bytes (XF2S reply[1] bits 31:24) */
#define XF2_SCSI_OK            0u
#define XF2_SCSI_ARMED         2u
#define XF2_SCSI_UI_NOT_READY  3u
#define XF2_SCSI_PENDING       4u
#define XF2_SCSI_PLAYBACK      5u
#define XF2_SCSI_DISK_MODE     6u
#define XF2_SCSI_XF2_ACTIVE    7u

/* The OSOS load itself revokes authorization before any task can run.
 * force_bss_init also resets it explicitly, even without an image reload. */
/* Word 7 of the uncached watch line. It used to share a cache line with
 * g_boot_inited: a COP that had run any hook while idle kept IDLE and played
 * the first songs after ARME through stock ("disarmed"). */
extern volatile uint8_t g_xf2_host_state;
__asm__(".equ g_xf2_host_state, xf2_watch_line + 0x1400001c\n.global g_xf2_host_state");
volatile uint8_t g_xf2_host_boot_failed __attribute__((section(".bss.host_arm")));
static volatile uint8_t g_xf2_ui_menu_up;
static volatile uint32_t g_xf2_ui_ready_deadline;
/* XF2S flags have seven spare bits above each boolean. */
static volatile uint8_t g_xf2_slide_hits, g_xf2_schedules, g_xf2_polls;
static volatile uint8_t g_arm_received, g_arm_deferred, g_arm_completed;
static void __attribute__((target("thumb"))) xf2_count(volatile uint8_t *counter) {
    if (*counter < 127u) ++*counter;
}
static volatile uint32_t g_xf2_host_scsi_code;
volatile uint32_t g_xf2_block_max_usec __attribute__((section(".bss.host_arm")));
volatile uint32_t g_xf2_block_over20 __attribute__((section(".bss.host_arm")));

/* Never consult retained data for control decisions. */
static volatile uint8_t g_xf2_disarming, g_xf2_need_handback;
static volatile uint8_t g_xf2_producing __attribute__((aligned(32)));
static uint32_t g_xf2_disarm_since;
static volatile uint8_t g_xf2_auto_off;
static uint8_t *g_xf2_arena_raw;
extern uint32_t __play_stage;
#define XF2_PLAY (*(volatile uint32_t *)((uintptr_t)&__play_stage | 0x10000000u))
#define XF2_PLAY_TAG 0x58465000u
typedef struct {
    uint32_t stage;
    uint32_t usec;
} xf2_stage_entry_t;
static volatile xf2_stage_entry_t g_xf2_stage_ring[16];
static volatile uint32_t g_xf2_stage_total;
static void __attribute__((target("thumb"),noinline)) xf2_play(unsigned stage) {
    uint32_t idx = g_xf2_stage_total++;
    g_xf2_stage_ring[idx & 15u].stage = stage;
    g_xf2_stage_ring[idx & 15u].usec = (*(volatile uint32_t *)0x60005010u);
    XF2_PLAY = XF2_PLAY_TAG | stage;
}
extern uint32_t __arm_stage;
#define XF2_STAGE (*(volatile uint32_t *)((uintptr_t)&__arm_stage | 0x10000000u))
#define XF2_STAGE_TAG 0x58463200u
static void xf2_stage(unsigned stage) {
    XF2_STAGE = XF2_STAGE_TAG | stage;
}

static void __attribute__((target("thumb"),noinline)) xf2_boot(void);
void xf2_session_end(void);

int xf2_host_disk_mode(void);
int xf2_host_playback_active(void);
int xf2_host_xf2_busy(void);
void xf2_host_finish_disarm(void);
void xf2_xf2s_cov_fill(uint32_t *dst);
const void *xf2_diag_snapshot(uint32_t *out_len);

static int xf2_fs_hooks_armed(void) {
#ifndef PATCH_XFADE2_FAILSAFE
    return 1;
#endif
    return g_xf2_host_state == XF2_HOST_ARMED;
}

static void __attribute__((target("thumb"),noinline)) xf2_host_poll_ui_ready(void) {
#ifdef PATCH_XFADE2_FAILSAFE
    xf2_count(&g_xf2_polls);
    if (g_xf2_ui_menu_up != 0u) {
        return;
    }
    uint32_t dl = g_xf2_ui_ready_deadline;
    if (dl == 0u) {
        return;
    }
    uint32_t now = (*(volatile uint32_t *)0x60005010u);
    if ((now - dl) < 0x80000000u) {
        g_xf2_ui_ready_deadline = 0u;
        g_xf2_ui_menu_up = 1u;
    }
#endif
}

static void __attribute__((target("thumb"),noinline)) xf2_host_schedule_ui_ready(void) {
#ifdef PATCH_XFADE2_FAILSAFE
    xf2_count(&g_xf2_schedules);
    if (g_xf2_ui_menu_up != 0u || g_xf2_ui_ready_deadline != 0u) {
        return;
    }
    /* Zero means unscheduled, even across timer wrap. Round up at most 1 us. */
    g_xf2_ui_ready_deadline = ((*(volatile uint32_t *)0x60005010u) + XF2_HOST_ARM_DELAY_US) | 1u;
#endif
}

static void __attribute__((target("thumb"),noinline)) xf2_host_scsi_disarm(void);
static uint32_t xf2_host_irq_save(void) {
    uint32_t irq, masked;
    __asm__ volatile("mrs %0,cpsr\norr %1,%0,#0xc0\nmsr cpsr_c,%1" : "=r"(irq), "=r"(masked) :: "memory");
    return irq;
}
static void __attribute__((noinline)) xf2_host_irq_restore(uint32_t irq) {
    __asm__ volatile("msr cpsr_c,%0" :: "r"(irq) : "memory");
}

#include "xfade2_watch.h"

static void __attribute__((target("thumb"),noinline)) xf2_host_mark_failed(void) {
    uint32_t irq = xf2_host_irq_save();
    if (g_xf2_host_state == XF2_HOST_PENDING) {
        g_xf2_host_state = XF2_HOST_FAILED;
    }
    xf2_host_irq_restore(irq);
}

/* Called with IRQs masked. Reject a busy request instead of leaving it
 * pending for a later, unrelated return to idle. */
static int __attribute__((target("thumb"),noinline)) xf2_host_can_arm(void) {
    if (g_xf2_host_state != XF2_HOST_PENDING || !g_xf2_ui_menu_up)
        return 0;
    if (xf2_host_playback_active())
        g_xf2_host_scsi_code = XF2_SCSI_PLAYBACK;
    else if (xf2_host_disk_mode())
        g_xf2_host_scsi_code = XF2_SCSI_DISK_MODE;
    else
        return 1;
    g_xf2_host_state = XF2_HOST_IDLE;
    return 0;
}

static void __attribute__((target("thumb"),noinline)) xf2_host_try_arm(void) {
#ifdef PATCH_XFADE2_FAILSAFE
    if (g_xf2_host_boot_failed != 0u) {
        xf2_host_mark_failed();
        return;
    }
    uint32_t irq = xf2_host_irq_save();
    if (!xf2_host_can_arm()) {
        xf2_host_irq_restore(irq);
        return;
    }
    xf2_host_irq_restore(irq);
    xf2_boot();
    if (g_xf2_host_boot_failed != 0u) {
        xf2_host_mark_failed();
        return;
    }
    irq = xf2_host_irq_save();
    if (xf2_host_can_arm()) {
        if (!xf2_watch_start()) {
            g_xf2_host_state = XF2_HOST_FAILED;
            xf2_host_irq_restore(irq);
            return;
        }
        xf2_count(&g_arm_completed);
        g_xf2_pool_wait = 0;
        g_xf2_host_state = XF2_HOST_ARMED;
        xf2_stage(4);
    }
    xf2_host_irq_restore(irq);
#endif
}

/* UI task, 20 times a second. Arms by itself while no song is loaded. In USB
 * disk mode or with Crossfade Off it hands the arena back to stock: the
 * library needs that memory to reload after a sync. */
static void xf2_arena_free(void);
int xf2_host_song_loaded(void);
static void __attribute__((target("thumb"),noinline)) xf2_host_auto(void) {
    int off = !xf2_fade_sec() && !g_xf2_auto_off;
    if (xf2_session_running() || (!xf2_host_disk_mode() && xf2_host_song_loaded()))
        return;
    if (off || xf2_host_disk_mode()) {
        if (g_xf2_host_state == XF2_HOST_ARMED) xf2_host_scsi_disarm();
        else if (g_xf2_host_state == XF2_HOST_IDLE) xf2_arena_free();
        return;
    }
    if (g_xf2_host_state != XF2_HOST_IDLE || g_xf2_auto_off || XF_BOOT_FAULT)
        return;
    xf2_host_poll_ui_ready();
    if (g_xf2_ui_menu_up) g_xf2_host_state = XF2_HOST_PENDING;
}

static void __attribute__((target("thumb"),noinline)) xf2_host_scsi_arm(void) {
    xf2_count(&g_arm_received);
    if (g_xf2_disarming) { g_xf2_host_scsi_code = XF2_SCSI_XF2_ACTIVE; return; }
    if (g_xf2_host_state == XF2_HOST_ARMED) {
        g_xf2_host_scsi_code = XF2_SCSI_ARMED;
        return;
    }
    if (g_xf2_host_state == XF2_HOST_PENDING) {
        g_xf2_host_scsi_code = XF2_SCSI_PENDING;
        return;
    }
    if (g_xf2_host_state == XF2_HOST_FAILED || g_xf2_host_boot_failed != 0u) {
        g_xf2_host_scsi_code = XF2_SCSI_UI_NOT_READY;
        return;
    }
    if (g_xf2_ui_menu_up == 0u) {
        g_xf2_host_scsi_code = XF2_SCSI_UI_NOT_READY;
        return;
    }
    g_xf2_host_scsi_code = XF2_SCSI_OK;
    xf2_count(&g_arm_deferred);
    /* Publish last. No queue, heap, scheduler or IRQ mask on the ARME path. */
    g_xf2_host_state = XF2_HOST_PENDING;
}

static void __attribute__((target("thumb"),noinline)) xf2_host_scsi_disarm(void) {
    uint32_t irq = xf2_host_irq_save();
    /* In native mode with a dead producer (cannot reach goto handback),
     * never silently disarm into a frozen player: REBT with XF_DETACH (0x11). */
    extern uint32_t g_xf2_stock_track;
    if (g_xf2_active && !g_xf2_stock_track && g_xf2_producing && !g_xf2_stock_loop &&
        g_xf2_decode_at && XF2_AGED(PP5020_USEC_TIMER, g_xf2_decode_at, 500000u) &&
        /* A paused producer is parked, not dead: it hands back on resume. */
        PP5020_USEC_TIMER - g_xf2_paused_at >= 500000u) {
        xf2_trip(XF_DETACH | (1u << 8));
    }
    /* Always apply host disarm immediately, even while stalled.
     * Reclaim session/COP gates, stop supervision (no reboot), and
     * hand playback back to stock. */
    g_xf2_host_scsi_code = XF2_SCSI_OK;
    g_xf2_disarming = 0;
    g_xf2_opening = 0;
    g_xf2_open_engine = 0;
    g_xf2_pool_wait = 0;
    xf2_host_finish_disarm();
    xf2_watch_stop();
    g_xf2_host_state = XF2_HOST_IDLE;
    g_xf2_ui_menu_up = 0u;
    g_xf2_ui_ready_deadline = 0u;
    xf2_host_irq_restore(irq);
}

#endif
