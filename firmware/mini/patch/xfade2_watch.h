/* CPU IRQ supervisor. Use only boot-cleared state, never retained crumbs.
 * Progress on one task must not extend the deadline of another. */
#define XF2_USB_STALL_US 12000000u
/* Stock can hold the UI task for seconds while it sorts a long list. */
#define XF2_UI_STALL_US 15000000u
/* The supervisor itself did not run for this long: the player was asleep. */
#define XF2_SLEEP_GAP_US 5000000u
#ifdef XF2_FREEZE_DIAG
#define XF2_STALL_US 20000000u
#define XF2_AUDIO_STALL_US 18000000u
#define XF2_UR_BURST 4000u
#else
#define XF2_STALL_US 3000000u
#define XF2_AUDIO_STALL_US 1500001u
#define XF2_UR_BURST 40u
#endif
/* A stamp can be written after "now" was sampled. An unsigned age would wrap
 * to ~71 minutes and trip on a healthy task, so compare it as signed. */
#define XF2_AGED(now,at,limit) ((int32_t)((now)-(at))>=(int32_t)(limit))
enum xf2_fault {
    XF_UI=1, XF_WORKER, XF_DECODER, XF_USB, XF_CACHE, XF_GAP, XF_POOL,
    XF_FORMAT, XF_GAIN, XF_QUIESCE, XF_SOURCE, XF_FRAME, XF_TAIL, XF_DRAIN,
    XF_FALLBACK, XF_FIFO, XF_DETACH, XF_COP_YIELD, XF_USB_FLUSH, XF_USB_PRIME, XF_OPEN, XF_COP_PUBLISH, XF_AUDIO_STALL, XF_RUNAWAY_SKIP, XF_ABORT, XF_ACCOUNT, XF_SEEK
};
#define XF_FAULT_MAX XF_SEEK
#define XF2_FAULT_TAG 0x5846e000u
#define XF2_DETAIL_TAG 0x58464400u
#define XF2_DETAIL_WORDS 10u
static uint32_t g_xf2_boot_detail[XF2_DETAIL_WORDS];
static uint32_t g_xf2_acct_fail_gen, g_xf2_acct_fail_us;
static uint8_t g_xf2_acct_fail_pending;
static volatile uint32_t g_xf2_open_at, g_xf2_opening;
static volatile uint32_t g_xf2_open_step, g_xf2_open_step_at, g_xf2_open_step_mask;
static volatile uint8_t *volatile g_xf2_open_engine;
enum xf2_owner { XF2_OWNER_NONE = 0, XF2_OWNER_NATIVE = 1, XF2_OWNER_STOCK = 2 };
enum xf2_decline {
    XF2_DECLINE_NONE = 0, XF2_DECLINE_DISARMED = 1, XF2_DECLINE_STOCK_TRACK = 2,
    XF2_DECLINE_POLICY_OFF = 3, XF2_DECLINE_RING_UNFLUSHED = 4,
    XF2_DECLINE_NO_ENTRY = 5, XF2_DECLINE_NO_SCRATCH = 6,
    XF2_DECLINE_BAD_PACKET = 7, XF2_DECLINE_UNSUPPORTED_CODEC = 8,
    XF2_DECLINE_BAD_CHANNELS = 9, XF2_DECLINE_BAD_BITS = 10,
    XF2_DECLINE_BAD_RATE = 11, XF2_DECLINE_NO_PCMQ_WORKER = 12,
    XF2_DECLINE_HANDBACK = 13
};
static volatile uint8_t g_xf2_track_owner, g_xf2_decline_reason;
static volatile uint32_t g_xf2_ui_at, g_xf2_worker_at, g_xf2_decode_at;
/* Last supervisor tick that saw an idle pause. CPU only. */
static uint32_t g_xf2_paused_at;
static volatile uint32_t g_xf2_usb_at, g_xf2_usb_progress_at, g_xf2_usb_send_at;
/* Stock enables the COP cache with base 0, size 64 MB (1524d8 -> 1115d4), and
 * the mask it builds ignores address bits 28-31. 0x10000000 is therefore
 * cached exactly like 0x00000000. The 0x14000000 alias, which stock uses for
 * its own shared objects, is not. A COP that polled busy through 0x10000000
 * could reread its own stale line until the quiesce limit. */
#define XF2_UC 0x14000000u
/* Disjoint 32-byte cache lines for busy/sleeping/polling/pool_wait so PP5020's
 * non-coherent dual-core caches never
 * let worker dirty-line writebacks (busy/sleeping) clobber producer-cleared
 * polling/pool_wait across a seek/cancel. */
typedef struct {
    uint32_t busy __attribute__((aligned(32)));
    uint32_t sleeping __attribute__((aligned(32)));
    uint32_t polling __attribute__((aligned(32)));
    uint32_t pool_wait __attribute__((aligned(32)));
    uint32_t flush_ack __attribute__((aligned(32)));
    uint32_t flush_req __attribute__((aligned(32)));
    uint32_t pad[7];
} __attribute__((aligned(32))) xf2_sync_t;
static xf2_sync_t g_xf2_sync_raw __attribute__((used,aligned(32)));
__asm__(".equ g_xf2_sync_uc, g_xf2_sync_raw + 0x14000000");
extern volatile xf2_sync_t g_xf2_sync_uc;
#define g_xf2_busy      (g_xf2_sync_uc.busy)
#define g_xf2_sleeping  (g_xf2_sync_uc.sleeping)
#define g_xf2_polling   (g_xf2_sync_uc.polling)
#define g_xf2_pool_wait (g_xf2_sync_uc.pool_wait)
#define g_xf2_flush_ack (g_xf2_sync_uc.flush_ack)
#define g_xf2_flush_req (g_xf2_sync_uc.flush_req)
/* Isolate the uncached enable from dirty BSS and cached writers. The
 * loader supplies zero even before force_bss_init. Keep outstanding
 * transactions covered until the final DSAR acknowledgement. */
volatile uint32_t xf2_watch_line[8] __attribute__((section(".data.watch_line"),aligned(32))) = {0};
#define XF2_WATCH_LIVE (*(volatile uint32_t *)((uintptr_t)xf2_watch_line|XF2_UC))
/* Disjoint 32-byte cache line for COP-written timestamps so COP writebacks
 * can never overwrite CPU-owned XF2_WATCH_LIVE on PP5020 non-coherent caches. */
volatile uint32_t xf2_cop_watch[8] __attribute__((aligned(32)));
#define XF2_COP_WATCH ((volatile uint32_t *)((uintptr_t)xf2_cop_watch+XF2_UC))
/* Valid only during the synchronous stock decode call. */
static volatile uint8_t *volatile g_xf2_stock_loop;
extern uint32_t g_xf2_active;

#define XF_REG(a) (*(volatile uint32_t *)(a))
/* Stock 105de4 -> 14aec0, pin 0x23 (GPIOD input bit 3). */
#define XF_USB_POWER (*(volatile uint8_t *)0x6000d03cu & 8u)
#define XF_COP_SINCE XF2_COP_WATCH[0]
#define XF_TIMER_SAMPLE (&XF2_WATCH_LIVE)[2]
/* Stock reboot mailbox, past the last OSOS field (+0x30). The stock
 * accessor selects the IRAM bank from PP_VER1 without a poll and returns
 * via LDM/MOV pc, so keep the call in ARM and return via BX lr. */
static volatile uint32_t * __attribute__((target("arm"),noinline)) xf2_fault_slot(void) {
    volatile uint32_t *slot = ((volatile uint32_t *(*)(unsigned))0x944u)(0x34u);
    __asm__ volatile("" ::: "memory");
    return slot;
}
static void __attribute__((target("thumb"),noinline)) xf2_write_detail(const uint32_t *d) {
    volatile uint32_t *slot = xf2_fault_slot();
    for (unsigned i = 0; i < XF2_DETAIL_WORDS; i++) slot[1u + i] = d[i];
}
#define XF_PUBLISH_SINCE XF2_COP_WATCH[1]
#define XF_BOOT_FAULT (&XF2_WATCH_LIVE)[5]
#define XF_XHNG (&XF2_WATCH_LIVE)[3]
#define XF_COP_TRIP XF2_COP_WATCH[3] /* never cleared: it always ends in a restart */
static volatile uint32_t g_xf2_usb_busy, g_xf2_tick, g_xhng_at;
/* Two bits per task: bit 2n ran on CPU, bit 2n+1 ran on COP. Tasks:
 * 0 decode loop, 1 output worker, 2 UI, 3 USB, 4 supervisor. */
#define g_xf2_cores XF2_COP_WATCH[2]
static void __attribute__((target("thumb"),noinline)) xf2_core_mark(uint32_t task) {
    uint32_t bit=(*(volatile uint8_t *)0x60000000u==0x55u ? 1u : 2u)<<(2u*task);
    if(!(g_xf2_cores & bit))g_xf2_cores|=bit;
}
static uint32_t g_xf2_adv_t[2];
static uint8_t g_xf2_adv_n;

/* CPU only. The engine is valid through stock drain until session end.
 * Reset even on same-engine track/seek restarts between IRQ samples. */
static volatile uint8_t *volatile g_audio_engine;
static volatile uint32_t g_audio_since;
static uint32_t g_audio_ur_base, g_audio_ur_since;
static void __attribute__((target("thumb"))) xf2_audio_watch(uint32_t now);
static void __attribute__((target("thumb"),noinline)) xf2_check_account(uint32_t site);

static void __attribute__((target("thumb"),noinline)) xf2_watch_stop(void) {
    XF2_WATCH_LIVE=0;
    g_audio_engine=0;
    g_audio_since=0;
    g_audio_ur_since=0;
    g_xf2_acct_fail_pending=0;
    g_xf2_adv_n=0;
    g_xf2_adv_t[0]=g_xf2_adv_t[1]=0;
    XF_XHNG=0;
    XF_TIMER_SAMPLE=0;
    STOCK_CACHE_FLUSH();
}
static int __attribute__((target("thumb"),noinline)) xf2_watch_start(void) {
    /* TIMER2 is a tone one-shot. Require recent independent TIMER1
     * delivery on CPU IRQ, including while the tone queue is empty. */
    uint32_t now=PP5020_USEC_TIMER, sample=XF_TIMER_SAMPLE;
    if (!sample || now-(sample & ~1u)>100000u ||
        !(XF_REG(0x60004020u)&1) || (XF_REG(0x6000402cu)&1) ||
        !(XF_REG(0x60005000u)&0x80000000u))
        return 0;
    XF_BOOT_FAULT=XF_PUBLISH_SINCE=XF_COP_SINCE=0;
    g_xf2_acct_fail_pending=0;
    g_xf2_adv_n=0;
    g_xf2_adv_t[0]=g_xf2_adv_t[1]=0;
    g_xf2_tick=g_xf2_ui_at=g_xf2_usb_progress_at=now;
    XF2_WATCH_LIVE=1;
    STOCK_CACHE_FLUSH();
    return 1;
}

static void __attribute__((target("thumb"),noinline)) xf2_write_generic_detail(unsigned cause, unsigned path);

/* Record the cause. Returns on the CPU only. */
void __attribute__((used,target("thumb"),noinline)) xf2_trip_body(unsigned cause_and_path) {
    xf2_host_irq_save();
    unsigned cause = cause_and_path & 0xffu;
    volatile uint32_t *slot = xf2_fault_slot();
    if (*slot != (XF2_FAULT_TAG | XF_ABORT)) {
        *slot = XF2_FAULT_TAG | cause;
        if (slot[1] != (XF2_DETAIL_TAG | cause))
            xf2_write_generic_detail(cause, cause_and_path >> 8);
    }
    /* The stock reset sequence does not restart the player from the COP. Hand
     * the cause to the CPU supervisor, which runs from TIMER1. */
    if (*(volatile uint8_t *)0x60000000u == 0xaau) {
        XF_COP_TRIP = cause;
        for (;;) {}
    }
    g_xf2_host_state = XF2_HOST_IDLE;
}
/* Same chip detection and bounded IRAM reset sequence as F7 42 REBT.
 * Never restart the resident OSOS while the reset is pending. */
__attribute__((naked,noreturn,noinline)) void xf2_trip(unsigned cause_and_path __attribute__((unused))) {
    __asm__ volatile("ldr r3,=xf2_trip_body\nmov lr,pc\nbx r3\n"
                     "ldr r3,=%c0\nmov lr,pc\nmov pc,r3\n1: b 1b\n.ltorg\n" :: "i"(STOCK_REBOOT));
}

/* Record CPU/COP undefined-instruction, prefetch-abort or data-abort while
 * armed, then chain to stock 0x3b1f8 (REBT on CPU, event+sleep on COP). */
__attribute__((naked,noinline)) void xf2_svc_regs(uint32_t *out __attribute__((unused))) {
    __asm__ volatile("mrs r2,cpsr\nmsr cpsr_c,#0xd3\nstr sp,[r0]\nstr lr,[r0,#4]\nmsr cpsr_c,r2\nbx lr\n");
}
/* frame: stock's r0-r12 and the abort LR. Keep where it happened, and the
 * first return addresses on the task's stack. */
static void __attribute__((used,target("thumb"),noinline)) xf2_record_abort(const uint32_t *frame, uint32_t kind) {
    volatile uint32_t *slot = xf2_fault_slot();
    uint32_t svc[2], n = 7u;
    *slot = XF2_FAULT_TAG | XF_ABORT;
    xf2_svc_regs(svc);
    slot[1] = XF2_DETAIL_TAG | XF_ABORT;
    slot[2] = kind;
    slot[3] = frame[13];
    slot[4] = svc[1];
    slot[5] = frame[0];
    slot[6] = frame[4];
    slot[7] = slot[8] = slot[9] = slot[10] = 0;
    for (const uint32_t *p = (const uint32_t *)(svc[0] & ~3u), *e = p + 96; p < e && n < 11u; p++)
        if (*p - 0x1000u < 0x34b000u && !(*p & 2u)) slot[n++] = *p;
    if ((*(volatile uint8_t *)0x60000000u) == 0x55u) {
        g_xf2_host_state = XF2_HOST_IDLE;
        XF2_WATCH_LIVE = 0;
    }
}
__attribute__((naked)) void hook_xf2_abort(void) {
    __asm__ volatile(
        "ldr r2,=xf2_watch_line+0x14000000\n"
        "ldr r2,[r2]\n"
        "cmp r2,#0\n"
        "ldreq pc,=0x3b1f8\n"
        "push {r0,r1,lr}\n"
        "bl xf2_record_abort\n"
        "pop {r0,r1,lr}\n"
        "ldr pc,=0x3b1f8\n"
        ".ltorg\n");
}

/* Sample TIMER1 even before ARME. Chain every returning IRQ, including
 * simultaneous sources, with stock's original LR adjustment and frame.
 * Only stock reads the ACK registers or changes timer configuration. */
uint32_t xf2_timer_stack[128] __attribute__((aligned(8)));
__attribute__((naked)) void hook_xf2_irq(void) {
    __asm__ volatile(
        "push {r0,r1}\nldr r0,=xf2_watch_line+0x14000000\n"
        "ldr r1,=0x60004000\nldr r1,[r1]\ntst r1,#1\n"
        "ldrne r1,=0x60005010\nldrne r1,[r1]\norrne r1,r1,#1\nstrne r1,[r0,#8]\n"
        "ldr r0,[r0]\ncmp r0,#0\nbeq 1f\nmov r0,sp\nldr sp,=xf2_timer_stack+512\n"
        "push {r0-r3,ip,lr}\nbl xf2_supervise\npop {r0-r3,ip,lr}\nmov sp,r0\n"
        "1: pop {r0,r1}\nsub lr,lr,#4\nldr pc,=0x1582ec\n.ltorg\n");
}
static void __attribute__((target("thumb"),noinline)) xf2_expire(uint32_t now,uint32_t at,uint32_t cause) {
    if(XF2_AGED(now,at,XF2_STALL_US))xf2_trip(cause);
}
/* Defined with the session state in gapless.c. */
int xf2_session_running(void);
void __attribute__((target("thumb"))) xf2_supervise(void) {
    uint32_t now=PP5020_USEC_TIMER;
    uint32_t gap=now-g_xf2_tick;
    if(gap<50000u)return;
    g_xf2_tick=now;
    xf2_core_mark(4u);
    if(XF_COP_TRIP)xf2_trip(XF_COP_TRIP);
    /* Nothing of ours runs between sessions: browsing, a library reload or a
     * sync may block a task as long as stock lets it. After a sleep every
     * stamp is old, so start the limits again instead of restarting. */
    if(gap>=XF2_SLEEP_GAP_US || (!XF_XHNG && !xf2_session_running())) {
        g_xf2_ui_at=g_xf2_worker_at=g_xf2_decode_at=g_xf2_open_at=g_xf2_disarm_since=g_xf2_usb_at=now;
        g_audio_since=0;
        g_audio_ur_since=0;
        if(gap>=XF2_SLEEP_GAP_US)XF_COP_SINCE=XF_PUBLISH_SINCE=0;
        return;
    }
    /* Read the clock after each COP stamp to avoid racing a new frame. */
    uint32_t publish=XF_PUBLISH_SINCE;
    if(publish && XF2_AGED(PP5020_USEC_TIMER,publish & ~1u,1000000u))xf2_trip(XF_COP_PUBLISH);
    uint32_t cop=XF_COP_SINCE;
    if(cop)xf2_expire(PP5020_USEC_TIMER,cop & ~1u,XF_COP_YIELD);
    if(g_xf2_disarming)xf2_expire(now,g_xf2_disarm_since,XF_DETACH | (2u << 8));
    if(g_xf2_opening)xf2_expire(now,g_xf2_open_at,XF_OPEN);
    if(g_xf2_usb_busy) {
        if(!XF_USB_POWER)g_xf2_usb_busy=0;
        /* A stuck reply does not stop playback. 584f7197 played through a
         * 5.7 s stall that the host's own 5 s timeout and reset cleared. */
        else if(XF2_AGED(now,g_xf2_usb_at,XF2_USB_STALL_US))xf2_trip(XF_USB);
    }
    xf2_audio_watch(now);
    if(g_xf2_active && !g_xf2_disarming)xf2_check_account(1u);
    /* A paused player raises no DMA interrupt, so the COP decoder sleeps until
     * resume and cannot refresh its heartbeat, sometimes before the pause poll
     * has returned. That is idle, not stuck, while its mailbox (engine+0x1310)
     * stays empty. An unread command or a pinned reservation still expires,
     * and resume gets a full limit to make progress. */
    volatile uint8_t *e=g_audio_engine;
    if(e && e[0x2994]==1u && *(volatile uint32_t *)(e+0x1310u) && !g_xf2_busy)g_xf2_paused_at=now;
    if(g_xf2_stock_loop) {
        if((uint8_t)(g_xf2_stock_loop[0x2994]-1u)<2u)g_xf2_worker_at=now;
        else xf2_expire(now,g_xf2_worker_at,XF_WORKER | (1u << 8));
    }
    if(g_xf2_active && !g_xf2_busy && g_xf2_sleeping && !g_xf2_pool_wait)
        g_xf2_worker_at=now;
    if(now-g_xf2_paused_at>=XF2_STALL_US) { /* unsigned: safe if never paused */
        if(g_xf2_active | g_xf2_busy)
            xf2_expire(now,g_xf2_worker_at,g_xf2_pool_wait ? (XF_POOL | (2u << 8)) : (XF_WORKER | (2u << 8)));
        if(g_xf2_producing)xf2_expire(now,g_xf2_decode_at,XF_DECODER);
    }
    if(XF2_AGED(now,g_xf2_ui_at,XF_XHNG ? XF2_STALL_US : XF2_UI_STALL_US))xf2_trip(XF_UI);
}

/* Replace only the busy poll in stock 642b8. Preserve the original idle
 * fast path, including before boot and on COP. A cache failure can mask
 * IRQs, so bound it locally even if the timer stops ticking. */
__attribute__((naked)) void hook_xf2_cache(void) {
    __asm__ volatile(
        "ldr r1,=0x6000c000\nldr r0,[r1]\ntst r0,#0x8000\nmoveq pc,lr\n"
        "ldr r0,=xf2_watch_line+0x14000000\nldr r0,[r0]\ncmp r0,#0\nldreq pc,=0x642cc\n"
        "push {r2,lr}\nmov r2,#64\n"
        "1: ldr r0,[r1]\ntst r0,#0x8000\npopeq {r2,pc}\n"
        "subs r2,r2,#1\nbne 1b\nmov r0,%0\nb xf2_trip\n.ltorg\n" :: "I"(XF_CACHE));
}

/* CPU idle can also sleep at 77e04. Let stock IRQs interrupt the sleep. */
__attribute__((naked)) void hook_xf2_cpu_yield(void) {
    __asm__ volatile(
        "ldr r1,=xf2_watch_line+0x14000000\nldr r1,[r1]\ncmp r1,#0\n"
        "msrne cpsr_c,#0x53\nadr lr,1f\nldr pc,=0x77dfc\n1: msr cpsr_c,#0xd3\nldr pc,=0x10b160\n.ltorg\n");
}

/* Publish before the sleep store itself. r8 survives every retry.
 * Resume with stock's mask for bookkeeping once the wait ends.
 * COP writes only xf2_cop_watch[0], keeping xf2_watch_line clean on COP. */
__attribute__((naked)) void hook_xf2_cop_yield(void) {
    __asm__ volatile(
        "ldr r1,=xf2_watch_line+0x14000000\nldr r2,[r1]\ncmp r2,#0\nbeq 1f\n"
        "ldr r1,=xf2_cop_watch+0x14000000\norr r2,r8,#1\nstr r2,[r1]\nmsr cpsr_c,#0x53\n"
        "1: str fp,[r0,#4]\n"
#ifdef PATCH_XFADE2_FAILSAFE
        "ldr r1,=xf2_watch_line+0x14000000\nldr r2,[r1,#12]\ncmp r2,#18\nbeq 1b\n"
#endif
        "ldr pc,=0x10b19c\n.ltorg\n");
}
__attribute__((naked)) void hook_xf2_cop_resume(void) {
    __asm__ volatile(
        "ldrne pc,=0x10b164\nmsr cpsr_c,#0xd3\n"
        "ldr r1,=xf2_cop_watch+0x14000000\nstr r0,[r1]\nldr pc,=0x10b1b0\n.ltorg\n");
}

static uint32_t __attribute__((target("thumb"),noinline)) xf2_endpoint(volatile uint32_t *reg,unsigned cause) {
    unsigned left=32;
    while(*reg) {
        if(XF2_WATCH_LIVE && !--left) {
            if(XF_USB_POWER)xf2_trip(cause);
            return 0;
        }
    }
    return 0;
}
/* Both inline waits resume with stock's r0 == 0 at CMP. */
uint32_t hook_xf2_flush(unsigned unused __attribute__((unused)),volatile uint32_t *reg) {
    return xf2_endpoint(reg,XF_USB_FLUSH);
}
uint32_t hook_xf2_prime(unsigned unused __attribute__((unused)),volatile uint32_t *reg) {
    return xf2_endpoint(reg,XF_USB_PRIME);
}
uint32_t hook_xf2_relocate(volatile uint32_t **ctrl) {
    xf2_endpoint(ctrl[0x6c/4],XF_USB_FLUSH);
    xf2_endpoint(ctrl[0x68/4],XF_USB_PRIME);
    uint32_t stat=*ctrl[0x70/4];
    *ctrl[0x6c/4]=stat;
    xf2_endpoint(ctrl[0x6c/4],XF_USB_FLUSH);
    return stat;
}
