/* TASK037 test-only firmware adapter. All PCM/metadata accesses are CPU-owned;
 * COP writes only scratch; its own writeback precedes the ready counter.
 * COP never touches the retained arena.
 * No new task. The existing TPCMQUEUE worker owns both pool stages and DMA.
 */
#ifndef PATCH_XFADE2
#error test_adapter_only
#endif
void *memset(void *dst,int value,unsigned count) {
    volatile unsigned char *p=dst;
    while(count--)*p++=(unsigned char)value;
    return dst;
}
void *memcpy(void *dst,const void *src,unsigned count) {
    volatile unsigned char *out=dst;const volatile unsigned char *in=src;
    while(count--)*out++=*in++;
    return dst;
}
#include "xfade_audio.h"
#include "xfade_sc_stock.h"
#include "heap_diag10_walk.h"
#if !defined(PATCH_CROSSFADE) || !defined(PATCH_GAPLESS) || !defined(PATCH_LOUDNESS) || !defined(PATCH_LIVE_FB)
#error XFADE2_requires_gapless_crossfade_loudness_live_fb
#endif
/* Isolated uncached CPU->COP control and COP->CPU acknowledgment line. */
static uint32_t g_xf2_cop[8] __attribute__((aligned(32)));
#define XF2_COP ((volatile uint32_t *)((uintptr_t)g_xf2_cop|XF2_UC))
static uint32_t g_xf2_dma_diag[8] __attribute__((aligned(32)));
#define XF2_DMA_DIAG ((volatile uint32_t *)((uintptr_t)g_xf2_dma_diag+XF2_UC))
enum xf2_wait_reason {
    XF2_WAIT_NONE = 0, XF2_WAIT_COP_FLIGHT = 1, XF2_WAIT_ARENA_FULL = 2,
    XF2_WAIT_PAUSED = 3, XF2_WAIT_SOURCE = 4, XF2_WAIT_TAIL = 5, XF2_WAIT_OTHER = 6,
    XF2_WAIT_POOL = 7, XF2_WAIT_USB_PACE = 8
};
enum xf2_spin_loop {
    XF2_LOOP_NONE = 0, XF2_LOOP_WORKER_ACQUIRE = 1, XF2_LOOP_QUIESCE = 2,
    XF2_LOOP_CANCEL_FLUSH = 3, XF2_LOOP_FORMAT_WAIT = 4, XF2_LOOP_GAIN_WAIT = 5,
    XF2_LOOP_SOURCE_WAIT = 6, XF2_LOOP_DECODE_FLIGHT = 7, XF2_LOOP_DECODE_IDLE = 8,
    XF2_LOOP_DECODE_TAIL = 9, XF2_LOOP_DRAIN = 10, XF2_LOOP_USB_PACE = 11,
    XF2_LOOP_WORKER_POLL = 12
};
enum xf2_decode_tag {
    XF2_DTAG_NONE = 0, XF2_DTAG_ENTER = 1, XF2_DTAG_CAPTURE_FAIL = 2,
    XF2_DTAG_FALLBACK_FAIL = 3, XF2_DTAG_DECLINED = 4, XF2_DTAG_SOURCE_WAIT = 5,
    XF2_DTAG_CODEC_DECODE = 6, XF2_DTAG_COP_YIELD = 7, XF2_DTAG_POLL_CMD = 8,
    XF2_DTAG_IDLE_YIELD = 9, XF2_DTAG_SEEK_RESTART = 10, XF2_DTAG_EOF_SEAMLESS = 11,
    XF2_DTAG_EOF_TAIL = 12, XF2_DTAG_STOPPED = 13, XF2_DTAG_HANDBACK = 14,
    XF2_DTAG_RETURNED = 15
};
typedef struct {
    uint32_t frames_decoded, bytes_read, last_read_off, file_chunk_idx, wake_count;
    uint32_t worker_ready_cnt, worker_sleep_cnt, worker_acquire_fail, signal_fail_cnt;
    uint32_t decode_iters, decode_yields, decode_work_us, decode_wait_us, decode_wait_reason;
    uint32_t worker_cpu_us, wait_cop_flight_us, wait_pool_us, wait_arena_full_us, wait_other_us;
    uint8_t flight, eof, wr_minus_rd, pad;
    uint32_t decode_exit_tag, spin_loop_id;
} xf2_prod_diag_t;
static xf2_prod_diag_t g_xf2_prod_diag __attribute__((used,aligned(32)));
__asm__(".equ g_xf2_prod_diag_uc, g_xf2_prod_diag + 0x14000000");
extern volatile xf2_prod_diag_t g_xf2_prod_diag_uc;
#define XF2_PD (g_xf2_prod_diag_uc)
static void __attribute__((target("thumb"),noinline)) xf2_decode_tag(uint32_t tag) {
    XF2_PD.decode_exit_tag = tag;
}
/* Real OSOS task sleep on CPU (0x9155c: syscall 20 OS_TaskSleep). Its second
 * argument is MILLISECONDS (stock passes 50, 100, 250, 2000): the device woke
 * about 1000 times a second with 1. ms == 0 only idles this core. It exists
 * so lower-priority tasks (USBHandler prio 10, USB MSC prio 51, UI prio 51)
 * run instead of being starved by IRAM_YIELD PROC_SLEEP. Keep ARM because
 * 0x9155c returns via pop {pc} without Thumb interworking. On COP (0xaa),
 * fall back to IRAM_YIELD so COP never touches CPU's OSOS kernel stack. */
static void __attribute__((target("arm"),noinline)) xf2_os_sleep(uint32_t ms) {
    if (ms && *(volatile uint8_t *)0x60000000u == 0x55u) {
        ((void (*)(uint32_t, uint32_t))0x9155cu)(0u, ms);
    } else {
        IRAM_YIELD();
    }
    /* Both callees return with LDM/MOV pc, which cannot enter Thumb state.
     * Keep this ARM frame: a tail call would hand them the Thumb caller's LR. */
    __asm__ volatile("" ::: "memory");
}
static void __attribute__((target("thumb"),noinline)) xf2_wait_sleep(uint32_t loop_id) {
    XF2_PD.spin_loop_id = loop_id;
    xf2_os_sleep(loop_id==XF2_LOOP_WORKER_POLL?10u:1u);
    XF2_PD.spin_loop_id = XF2_LOOP_NONE;
}
/* A frame costs ~19 ms of the 23.2 ms it plays for. Rounding every in-flight
 * wait up to a 10 ms tick can spend that margin, so keep the COP/IRQ wake and
 * give up a whole tick only while the USB or UI task is overdue. */
static int __attribute__((target("thumb"),noinline)) xf2_low_prio_overdue(void) {
    uint32_t now=PP5020_USEC_TIMER;
    return (g_xf2_usb_busy && XF2_AGED(now,g_xf2_usb_at,20000u)) ||
        (g_xf2_ui_at && XF2_AGED(now,g_xf2_ui_at,80000u));
}
/* A starvation fence belongs to this engine only. Stock 123c0c sets
 * engine+30 from the output queue before the 11aef8 stop query. Let
 * queued audio drain, then select stock state 2 instead of an empty NEXT. */
static int __attribute__((target("thumb"))) xf2_dma_starved(uint8_t *engine) {
    return xf_dma_stop(XF2_COP[7],(uintptr_t)engine,*(uint32_t *)(engine+0x30u));
}
/* Runs in the AAC COP decoder, BEFORE its ready counter at 110938.
 * Stock 642b8 writes back the cache of the executing core. */
void __attribute__((target("thumb"),noinline)) xf2_cop_publish(void) {
    /* Both gates are uncached. COP must see CPU arming after idle. */
    if(XF2_WATCH_LIVE && XF2_COP[0]) {
        int on_cop = *(volatile uint8_t *)0x60000000u == 0xaau;
        if(!on_cop)XF2_COP[2]++;
        XF_PUBLISH_SINCE=PP5020_USEC_TIMER | 1u;
#ifdef PATCH_XFADE2_FAILSAFE
        if(on_cop && XF_XHNG==XF_COP_PUBLISH) for (;;) {}
#endif
        STOCK_CACHE_FLUSH();XF2_COP[1]++;
        XF2_DMA_DIAG[2]=PP5020_USEC_TIMER;
        XF_PUBLISH_SINCE=0;
        /* Wake CPU from IRAM_YIELD() (0x77e04 PROC_SLEEP) immediately instead
         * of waiting up to 10 ms for the next TIMER1/DMA IRQ per AAC frame. */
        if(on_cop) *(volatile uint32_t *)0x60007000u &= ~0x80000000u;
    }
}
__attribute__((naked)) void hook_xf2_cop_publish(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\nbl xf2_cop_publish\npop {r0-r3,ip,lr}\n"
                     "ldr r0,[r4,#8]\nldr pc,=0x110934\n.ltorg\n");
}
typedef struct {
    uint32_t seq, kind, usec, epoch, a, b, a_position, b_position;
    int32_t margin;
    uint32_t used, low_water, emergencies, underruns, gain_a, gain_b, arena_status;
} xf2_event;
typedef struct {
    uint32_t magic, version, total, arena, arena_status, before, after, disabled;
    uint32_t gain, sc_on, emergencies, underruns, low_water, retired_a, dma_commits, fallback;
    uint32_t saturations_lo,saturations_hi,cop_frames,cop_wrong_core,format_fallbacks,producer_key,producer_gain,gain_waits;
    xf_coverage coverage;
    xf2_event events[64];
} xf2_telemetry;
static volatile xf2_telemetry g_xf2_telem __attribute__((aligned(32)));
#define XF2_T (*(volatile xf2_telemetry *)((uintptr_t)&g_xf2_telem+0x10000000u))
static xf_audio g_xf2 __attribute__((used,aligned(32)));
/* Uncached SDRAM alias for g_xf2 so CPU and COP never hold stale cached
 * copies of published/consumed/writer/reader across seeks or steady play. */
__asm__(".equ g_xf2_uc, g_xf2 + 0x14000000");
extern xf_audio g_xf2_uc;
#define XF2_A (g_xf2_uc)
static uint32_t __attribute__((target("thumb"),noinline)) xf2_stage_now(void) {
    uint32_t stage=XF2_PLAY ^ XF2_PLAY_TAG;
    return stage<=7u ? stage : (XF2_PLAY & 0xffu);
}
static void __attribute__((target("thumb"),noinline)) xf2_check_account(uint32_t site) {
    if(!xf2_fs_hooks_armed() || !g_xf2_active || XF2_A.cancelled ||
       *xf2_fault_slot() == (XF2_FAULT_TAG | XF_SEEK)) {
        g_xf2_acct_fail_pending = 0;
        return;
    }
    uint32_t stage = xf2_stage_now();
    /* supervise_irq skips stages 3 and 4 until the first post-seek DMA commit,
     * without clearing any pending debounce armed by another check site. */
    if(site == 1u && (stage == 3u || stage == 4u)) return;
    xf_audio_account_detail det;
    uint32_t cid = xf_audio_account_check(&XF2_A, &det);
    if(!cid) {
        g_xf2_acct_fail_pending = 0;
        return;
    }
    uint32_t now = PP5020_USEC_TIMER;
    if(!g_xf2_acct_fail_pending || g_xf2_acct_fail_gen != det.gen1) {
        g_xf2_acct_fail_pending = 1u;
        g_xf2_acct_fail_gen = det.gen1;
        g_xf2_acct_fail_us = now;
        return;
    }
    if(now - g_xf2_acct_fail_us < 20000u) return;
    uint32_t d[XF2_DETAIL_WORDS] = {
        XF2_DETAIL_TAG | XF_ACCOUNT,
        (cid & 0xffu) | ((site & 0xffu) << 8) | ((det.side & 0xffu) << 16) | ((stage & 0xffu) << 24),
        now,
        det.published,
        det.consumed,
        det.used,
        det.gen1,
        det.gen2,
        det.end,
        (det.writer & 0xffffu) | ((det.reader & 0xffffu) << 16)
    };
    xf2_write_detail(d);
    xf2_trip(XF_ACCOUNT);
}
static void __attribute__((target("thumb"),noinline)) xf2_write_generic_detail(unsigned cause, unsigned path) {
    uint32_t stage = xf2_stage_now();
    const xf_audio_source *a = &XF2_A.sources[XF2_A.reader & 1u];
    uint32_t flags = ((a->eligible != 0u) & 1u) | (((a->decided != 0u) & 1u) << 1) |
        (((a->fading != 0u) & 1u) << 2) | (((a->eof != 0u) & 1u) << 3) |
        (((g_xf2_active != 0u) & 1u) << 4) | (((g_xf2_producing != 0u) & 1u) << 5) |
        (((g_xf2_busy != 0u) & 1u) << 6) | (((g_xf2_pool_wait != 0u) & 1u) << 7);
    uint32_t d[XF2_DETAIL_WORDS] = {
        XF2_DETAIL_TAG | (cause & 0xffu),
        (path & 0x7fu) | ((g_xf2_usb_busy != 0u) << 7) | ((stage & 0xffu) << 8) | ((g_xf2_open_step & 0xfu) << 16) |
            ((XF2_PD.spin_loop_id & 0xfu) << 20) | (flags << 24),
        PP5020_USEC_TIMER,
        xf_audio_used(&XF2_A),
        g_xf2_usb_send_at,
        g_xf2_ui_at,
        g_xf2_usb_at,
        (XF2_A.writer & 0xffu) | ((XF2_A.reader & 0xffu) << 8) | (g_xf2_cores << 16),
        XF2_T.dma_commits,
        g_xf2_decode_at
    };
    xf2_write_detail(d);
}
static void __attribute__((target("thumb"),noinline)) xf2_seek_crumb(int set) {
    volatile uint32_t *slot = xf2_fault_slot();
    if(set) {
        if(xf2_fs_hooks_armed() && !*slot)*slot = XF2_FAULT_TAG | XF_SEEK;
    } else if(*slot == (XF2_FAULT_TAG | XF_SEEK)) {
        *slot = 0;
    }
}
static int16_t *g_xf2_arena;
/* Dedicated 32-byte cache line for UI-written session policy/gain controls,
 * isolated from AudioEngine/open-step fields across PP5020's dual caches. */
static struct {
    uint32_t policy, enabled, sc, gain;
    uint32_t pad[4];
} g_xf2_ctl __attribute__((aligned(32)));
#define g_xf2_policy  (g_xf2_ctl.policy)
#define g_xf2_enabled (g_xf2_ctl.enabled)
#define g_xf2_sc      (g_xf2_ctl.sc)
#define g_xf2_gain    (g_xf2_ctl.gain)
uint32_t g_xf2_active;

/* 151468 -> 120534 advances the same sample count as F7 53. A task
 * heartbeat, timer interrupt or empty DMA refill is not PCM progress.
 * While native, watch NEW AUDIO committed (XF2_T.dma_commits), NOT the
 * DMA retire count (which keeps advancing during underrun cycling), and
 * also trip if underruns rise by >40 in 1.5 s. */
static void xf2_audio_watch(uint32_t now) {
    static uint32_t position, track;
    volatile uint8_t *e = g_audio_engine ? g_audio_engine :
        (g_dev_ctl.cur_tid ? g_dev_ctl.cur_engine : 0);
    int native = g_xf2_active && !g_xf2_stock_track;
    if(!e || !xf2_fs_hooks_armed() || g_xf2_disarming || g_xf2_opening ||
       e[0x2994] || (!native && ((g_host_overlay>>8)&255u)==1u)) {
        g_audio_since=0;
        g_audio_ur_since=0;
        return;
    }
    uint32_t samples=native ? XF2_T.dma_commits : *(volatile uint32_t *)(e+0x2e08);
    uint32_t tid=g_dev_ctl.cur_tid ^ (native ? 0x80000000u : 0u);
    int ur_trip=0;
    if(native) {
        uint32_t ur=XF2_COP[4];
        if(!g_audio_ur_since || XF2_AGED(now,g_audio_ur_since & ~1u,1500000u)) {
            g_audio_ur_base=ur;
            g_audio_ur_since=now|1u;
        } else if((uint32_t)(ur-g_audio_ur_base)>XF2_UR_BURST) {
            ur_trip=1;
        }
    } else {
        g_audio_ur_since=0;
    }
    if(!g_audio_since || samples!=position || tid!=track) {
        position=samples;
        track=tid;
        g_audio_since=now|1u;
    }
    if(ur_trip || XF2_AGED(now,g_audio_since & ~1u,XF2_AUDIO_STALL_US)) {
        /* An IRQ cannot quiesce a pinned writer or replay the decoder. */
        uint32_t stage = xf2_stage_now();
        uint32_t dstart = *(volatile uint32_t *)(e + 0x1940u);
        uint32_t dpaused = *(volatile uint32_t *)(e + 0x28u);
        uint32_t d[XF2_DETAIL_WORDS] = {
            XF2_DETAIL_TAG | XF_AUDIO_STALL,
            ((uint32_t)(native != 0) & 1u) | (((uint32_t)e[0x2994u] & 0xffu) << 8) |
                (((uint32_t)(ur_trip != 0) & 1u) << 16) | ((stage & 0xffu) << 24),
            now,
            XF2_DMA_DIAG[0],
            position,
            XF2_DMA_DIAG[1],
            g_audio_since & ~1u,
            XF2_T.dma_commits,
            ((dstart != 0u) & 1u) | (((dpaused != 0u) & 1u) << 1) |
                ((g_xf2_busy != 0u) << 2) | ((g_xf2_sleeping != 0u) << 3) |
                ((g_xf2_polling != 0u) << 4) | ((g_xf2_pool_wait != 0u) << 5) |
                ((g_xf2_active != 0u) << 6) | ((g_xf2_stock_track != 0u) << 7) |
                ((XF2_COP[4] & 0xffffu) << 16),
            *(volatile uint32_t *)(e + 0x2e08u)
        };
        xf2_write_detail(d);
        xf2_trip(XF_AUDIO_STALL);
    }
}

uint32_t g_xf2_stock_track;
static uint32_t g_xf2_bytes, g_xf2_epoch;
/* All mutable XF2 state belongs to the boot-cleared range. Explicitly
 * clear both shared objects through the alias used by COP/DMA as well.
 * Neither the old arena nor any prior stock listener may be followed. */
static void __attribute__((target("thumb"),noinline)) xf2_reset_controls(void) {
    g_xf2_gain=32768u;
    g_xf2_epoch=1u;
    memset((void *)XF2_COP,0,sizeof g_xf2_cop);
    memset((void *)XF2_DMA_DIAG,0,sizeof g_xf2_dma_diag);
    memset((void *)&g_xf2_sync_uc,0,sizeof g_xf2_sync_raw);
    memset((void *)&XF2_PD,0,sizeof g_xf2_prod_diag);
    memset((void *)&XF2_T,0,sizeof XF2_T);
}
static uint32_t __attribute__((noinline)) xf2_irq(void) {
    uint32_t irq,masked;
    __asm__ volatile("mrs %0,cpsr\norr %1,%0,#0xc0\nmsr cpsr_c,%1" : "=r"(irq),"=r"(masked) :: "memory");
    return irq;
}
static void __attribute__((noinline)) xf2_restore(uint32_t irq) {__asm__ volatile("msr cpsr_c,%0"::"r"(irq):"memory");}
static int __attribute__((target("thumb"),noinline)) xf2_on(void) {
    if (!xf2_fs_hooks_armed()) {
        return 0;
    }
    return g_xf2_policy & 1u;
}
static uint32_t xf2_read(uint32_t p) {return *(volatile uint32_t *)p;}
static uint32_t xf2_clock(void) {return PP5020_USEC_TIMER;}
static uint32_t __attribute__((target("thumb"),noinline)) xf2_scan_heap(void) {
    heap10_walk_t w=heap10_walk(xf2_read(0x103cdc5cu),0x103cdc58u,0x10000000u,0x12000000u,xf2_read,xf2_clock);
    if(w.sum!=xf2_read(0x103ca028u))w.error=5;
    return w.error?0:w.largest;
}
/* Stock mutex returns via LDM pc, which cannot switch to Thumb on ARM7. */
static uint32_t __attribute__((target("arm"),noinline)) xf2_largest(void) {
    ((void(*)(void))0xd1308u)();
    uint32_t largest = xf2_scan_heap();
    ((void(*)(void))0xd135cu)();
    return largest;
}
/* Only under CPU exclusion; USB copies the uncached, sequence-committed ring. */
static void __attribute__((target("thumb"),noinline)) xf2_event_record(uint32_t kind) {
    XF2_T.saturations_lo=(uint32_t)XF2_A.saturations;XF2_T.saturations_hi=(uint32_t)(XF2_A.saturations>>32);
    XF2_T.cop_frames=XF2_COP[1];XF2_T.cop_wrong_core=XF2_COP[2];
    XF2_T.underruns=XF2_COP[4];
    uint32_t seq=XF2_T.total+1u;
    volatile xf2_event *e=&XF2_T.events[(seq-1u)&63u];
    const xf_audio_source *a=&XF2_A.sources[XF2_A.reader&1u], *b=&XF2_A.sources[(XF2_A.reader+1u)&1u];
    if(kind==3u && a->id>b->id){const xf_audio_source *old=a;a=b;b=old;}
    e->seq=0;e->kind=kind;e->usec=PP5020_USEC_TIMER;e->epoch=XF2_A.epoch;
    e->a=a->id;e->b=b->id;e->a_position=a->consumed;e->b_position=b->consumed;
    e->margin=XF2_A.margin;e->used=xf_audio_used(&XF2_A);e->low_water=XF2_A.low_water;
    e->emergencies=XF2_A.emergencies;e->underruns=XF2_T.underruns;
    e->gain_a=a->gain;e->gain_b=b->gain;e->arena_status=XF2_T.arena_status;
    e->seq=seq;XF2_T.total=seq;XF2_T.emergencies=XF2_A.emergencies;XF2_T.low_water=XF2_A.low_water;
}
static xf_history g_xf2_history;
void __attribute__((target("thumb"))) xf2_xf2s_cov_fill(uint32_t *d) {
    uint32_t irq=xf2_irq();
    volatile xf_coverage *c=&XF2_T.coverage;
    d[0]=c->seen;
    for(unsigned i=0;i<5;i++)d[i+1]=c->buckets[i];
    d[6]=c->fault;d[7]=c->reason;
    xf2_restore(irq);
}
#ifndef XF2_DECODE_WAIT_CAP
#define XF2_DECODE_WAIT_CAP 5000000u
#endif
#define XF2_WORKER_RENDER_CHUNK 256u
#define XF2_DMA_POOL_TARGET 6u
#define XF2_DMA_PRIME_BLOCKS 4u
#define XF2_DMA_PRIME_CAP_US 120000u
#define XF2_WAIT_US 100000u
#define XF2_STEREO_FRAME_BYTES 4u
static volatile uint32_t g_xf2_prime_start_us;
static uint32_t g_xf2_worker_gen;
static void __attribute__((target("thumb"),noinline)) xf2_open_mark(uint32_t step) {
    if(!xf2_fs_hooks_armed())return;
    g_xf2_open_step=step;
    g_xf2_open_step_at=PP5020_USEC_TIMER;
    if(step==1u){g_xf2_open_step_mask=2u;g_xf2_open_engine=0;}
    else g_xf2_open_step_mask|=1u<<step;
}
static void __attribute__((target("thumb"),noinline)) xf2_cache_flush(void) {
    STOCK_CACHE_FLUSH();
}
static void __attribute__((target("thumb"),noinline)) xf2_boot(void) {
#ifdef PATCH_XFADE2_FAILSAFE
    extern volatile uint8_t g_xf2_host_boot_failed;
    if(g_xf2_host_boot_failed)return;
#endif
    xf2_stage(1);
    XF2_T.magic=0x58463241u;XF2_T.version=4;XF2_T.before=xf2_largest();
    if(g_xf2_arena) {
        uint32_t largest=xf2_largest();
        if(!xf_boot_post_enabled(largest,1)) {
#ifdef PATCH_XFADE2_FAILSAFE
            g_xf2_host_boot_failed=1u;
#endif
            return;
        }
        g_xf2_enabled=1;
        XF2_T.arena=(uint32_t)g_xf2_arena;XF2_T.arena_status=g_xf2_enabled?1u:3u;
        XF2_T.disabled=g_xf2_enabled?0u:1u;
        xf2_stage(3);
        xf2_cache_flush();
        xf_audio_init(&XF2_A,g_xf2_epoch);
        uint32_t irq=xf2_irq();xf2_event_record(1);xf2_restore(irq);
        return;
    }
    /* Alignment slack is outside the exact 1,517,056-byte arena. */
    xf2_stage(2);
    uint8_t *raw=STOCK_MALLOC(XF_ARENA_BYTES+28u);
    XF2_T.after=xf2_largest();
    if(raw)g_xf2_arena=(int16_t *)((((uintptr_t)raw+31u)&~31u)|0x10000000u);
    g_xf2_enabled=raw && xf_boot_post_enabled(XF2_T.after,XF2_T.after!=0);
    g_xf2_arena_raw=raw;
    if(!g_xf2_enabled) {
        xf2_arena_free();
#ifdef PATCH_XFADE2_FAILSAFE
        g_xf2_host_boot_failed=1u;
#endif
    }
    XF2_T.arena=(uint32_t)g_xf2_arena;XF2_T.arena_status=raw?(g_xf2_enabled?1u:3u):2u;
    XF2_T.disabled=g_xf2_enabled?0u:1u;
    xf2_stage(3);
    xf2_cache_flush();
    xf_audio_init(&XF2_A,g_xf2_epoch);
    uint32_t irq=xf2_irq();xf2_event_record(1);xf2_restore(irq);
}
static void __attribute__((target("thumb"),noinline)) xf2_arena_free(void) {
    if(g_xf2_arena_raw)((void(*)(void *))0xf2798u)(g_xf2_arena_raw); /* pairs with 0xfb7b0 */
    g_xf2_arena_raw=0;
    g_xf2_arena=0;
}
static xf_audio_marks g_xf2_gained;
static xf_gain_bindings g_xf2_gains;
static void __attribute__((target("thumb"),noinline)) xf2_quiesce(void);
/* Never disarm into a wedged stock player. Any armed wait timeout
 * trips REBT with the exact cause recorded in the IRAM mailbox. */
static void __attribute__((target("thumb"),noinline)) xf2_abort_wait(unsigned cause) {
    xf2_trip(cause);
}
static int __attribute__((target("thumb"),noinline)) xf2_capture_decode_gain(uint8_t *engine,uint32_t *codec) {
    if(!xf2_fs_hooks_armed())return 1;
    xf2_play(2);
    /* The setup hook precedes decoder output. Wait on live fields only,
     * sharing the gain wait's cancellation and stock polling discipline. */
    if(xf2_on()) {
        uint32_t start=PP5020_USEC_TIMER;
        while(!xf_format_known(*(volatile uint32_t *)(engine+0x2e40u),
                               *(volatile uint8_t *)(engine+0x2e48u))) {
            xf2_quiesce();
            if(xf2_fs_hooks_armed() && PP5020_USEC_TIMER-start>=XF2_WAIT_US)xf2_abort_wait(XF_FORMAT);
            if(!xf2_fs_hooks_armed()) {
                xf2_handback(engine,*(uint8_t **)(engine+0x2e80u));
                return 1;
            }
            if(IRAM_POLL_MSG(engine,codec)) {
                xf2_cancel(*(uint8_t **)(engine+0x2e80u));
                g_xf2_active=0;g_seamless_active=0;XF2_COP[0]=XF2_COP[3]=0;return 0;
            }
            xf2_wait_sleep(XF2_LOOP_FORMAT_WAIT);
        }
    }
    g_xf2_session_live=1;g_xf2_decode_bits=engine[0x2e49u];g_xf2_decode_gain=32768u;
    if(!g_xf2_sc || !xf2_on())return 1;
    const gapless_entry_t *entry=0;
    uint32_t object=parse_leading_decimal_auto(engine+0x1740u,16u);
    for(uint32_t i=0;object && i<MFIL_CACHE_SLOTS;i++)
        if(g_mfil_cache[i].key==object){entry=&g_mfil_cache[i];break;}
    uint32_t key=entry?entry->source_key:hash_path_auto(engine+0x1740u,256u);
    XF2_T.producer_key=key;
    uint32_t t0=PP5020_USEC_TIMER;
    for(;;) {
        uint32_t irq=xf2_irq();int found=xf_gain_find(&g_xf2_gains,key,&g_xf2_decode_gain);xf2_restore(irq);
        if(found){XF2_T.producer_gain=g_xf2_decode_gain;return 1;}
        if(xf2_fs_hooks_armed() && PP5020_USEC_TIMER-t0>=XF2_WAIT_US)xf2_abort_wait(XF_GAIN);
        if(!xf2_fs_hooks_armed()) {
            xf2_handback(engine,*(uint8_t **)(engine+0x2e80u));
            return 1;
        }
        XF2_T.gain_waits++;
        /* No source sample is published under another track's coefficient. */
        xf2_quiesce();
        if(IRAM_POLL_MSG(engine,codec)) {
            xf2_cancel(*(uint8_t **)(engine+0x2e80u));
            g_xf2_active=0;g_seamless_active=0;XF2_COP[0]=XF2_COP[3]=0;return 0;
        }
        xf2_wait_sleep(XF2_LOOP_GAIN_WAIT);
    }
}
/* The controller owns queue/TrackRecord references for this synchronous call.
 * Retain only a value key and coefficient, never a DB/presentation pointer. */
static void __attribute__((target("thumb"),noinline)) xf2_prepare_next(const uint8_t *ctrl,const uint8_t *entry,const uint8_t *track) {
    if(!xf2_fs_hooks_armed() || !xf2_on() || !g_xf2_sc || !track)return;
    const uint8_t *prefs=*(const uint8_t *const *)ctrl;
    uint16_t sc=prefs && prefs[0xb1eu]?*(const uint16_t *)(track+0x82u):0;
    uint16_t slot=loudness_lookup_album_slot(*(const uint32_t *)(track+0xe0u));
    if(prefs && prefs[0xb1eu] && loudness_is_album_context(ctrl,entry,track,slot)) {
        uint16_t album=loudness_album_sc_from_slot(slot);if(album)sc=album;
    }
    /* Stock STOCK_SET_LOCATION (0xa696c) stores up to 0x37 (55) chars. */
    uint32_t key=hash_path_auto(track+0xb0u,55u);
    uint32_t gain=xf_sc_gain(xf_sc_stock_adjust(sc),12);
    uint32_t irq=xf2_irq();xf_gain_bind(&g_xf2_gains,key,gain);xf2_restore(irq);
}

static void __attribute__((target("thumb"),noinline)) xf2_gain_copy(uint8_t *dst,const uint8_t *src,uint32_t bytes,uint32_t gain,uint32_t bits) {
    if(gain==32768u){fast_memcpy(dst,src,bytes);return;}
    if(!xf_sc_packed(dst,src,bytes,bits,(uint16_t)gain)) {fast_memcpy(dst,src,bytes);XF2_T.fallback++;}
}
static void __attribute__((target("thumb"),noinline)) xf2_mark_buffer(uint8_t *pcm) {
    uint32_t irq=xf2_irq();xf_audio_mark(&g_xf2_gained,(uintptr_t)pcm);xf2_restore(irq);
}
static void __attribute__((target("thumb"),noinline)) xf2_clear_gained_marks(void) {
    uint32_t irq=xf2_irq();g_xf2_gained=(xf_audio_marks){0};xf2_restore(irq);
}
static int __attribute__((target("thumb"),noinline)) xf2_buffer_gained(uint8_t *pcm) {
    return xf_audio_take_mark(&g_xf2_gained,(uintptr_t)pcm);
}
extern volatile uint8_t g_xfade_next_ok;
static void __attribute__((target("thumb"),noinline)) xf2_track(void *player,uint8_t *ctrl) {
    uint32_t irq=xf2_irq();
    /* The controller can refresh Sound Check on the same song during
     * a scrub. The live-view hook stores the new id after this call. */
    const uint8_t *entry=*(const uint8_t *const *)(ctrl+0x2a8u);
    const uint8_t *track=entry?*(const uint8_t *const *)(entry+0x20u):0;
    int changed=!g_xf2_adv_n || !track || !g_dev_ctl.cur_tid ||
       g_dev_ctl.cur_tid!=*(const uint32_t *)(track+0xe0u);
    if(changed) {
        if(!g_xf2_adv_n) {
            g_xf2_adv_n=1u;
        } else {
            /* Clear any unused XHNG on track change so it cannot affect later tracks. */
            XF_XHNG=0;
            /* The last song was still decoding, so the user skipped it. The
             * guard is for songs that end by themselves at once. */
            if((((0x3fu<<XF2_DTAG_SOURCE_WAIT)|(1u<<XF2_DTAG_STOPPED))>>XF2_PD.decode_exit_tag)&1u)g_xf2_adv_n=1u;
            uint32_t now=PP5020_USEC_TIMER;
            uint32_t d1=now-g_xf2_adv_t[1], d0=g_xf2_adv_t[1]-g_xf2_adv_t[0];
            if(g_xf2_adv_n>=3u && d1<=XF2_STALL_US && d0<=XF2_STALL_US-d1) {
                *xf2_fault_slot()=XF2_FAULT_TAG | XF_RUNAWAY_SKIP;
                XF2_PLAY=XF2_FAULT_TAG | XF_RUNAWAY_SKIP;
                g_xf2_adv_n=0;
                g_xf2_adv_t[0]=g_xf2_adv_t[1]=0;
                xf2_restore(irq);
                g_xf2_auto_off=1u;
                xf2_host_scsi_disarm();
                return;
            }
            if(g_xf2_adv_n<3u)g_xf2_adv_t[g_xf2_adv_n++-1u]=now;
            else{g_xf2_adv_t[0]=g_xf2_adv_t[1];g_xf2_adv_t[1]=now;}
        }
    }
    if(!g_xf2_session_live && !g_xf2_opening) {
        g_xf2_open_at=PP5020_USEC_TIMER;
        g_xf2_opening=1;
    }
    xf2_play(1);
    xf2_open_mark(1u);
    if(changed)
        xf_change(&XF2_T.coverage,&g_xf2_history,xf2_fade_sec()!=0);
    xf2_restore(irq);
    const uint8_t *prefs=ctrl?*(const uint8_t *const *)ctrl:0;
    if(!g_xf2_session_live)g_xf2_gains=(xf_gain_bindings){0};
    g_xf2_policy=xf_audio_session(g_xf2_policy,g_xf2_enabled,xf2_fade_sec()!=0,prefs && prefs[0xb1eu],!g_xf2_session_live);
    g_xf2_sc=(g_xf2_policy&2u)!=0;
    if(!g_xf2_sc)g_xf2_gain=32768;
    XF2_T.sc_on=g_xf2_sc;XF2_T.gain=g_xf2_gain;
    if(g_xf2_sc) {
        loudness_flush_pending();
        /* Set session hardware headroom before any source publication. */
        STOCK_SET_SOUNDCHECK(player,1u);
        xf2_prepare_next(ctrl,entry,track);
    }
    xf2_cache_flush();
}
/* Receives stock's actual d56b8-converted code, including PATCH_LOUDNESS.
 * The original hardware setter only sees the constant +12 while SC is On.
 * Wheel calls still run the stock volume mappings on every update. */
int __attribute__((target("thumb"),noinline)) xf2_sc_adjust(int adjustment) {
    if(g_xf2_sc && xf2_on()) {
        /* Stock d56b8 bounds its converted adjustment to [-12,+12]. */
        g_xf2_gain=xf_sc_gain(adjustment,12);XF2_T.gain=g_xf2_gain;
        return 12;
    }
    return xf2_on()?0:adjustment;
}
__attribute__((naked)) void hook_xf2_sc(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\nmov r0,r1\nbl xf2_sc_adjust\nstr r0,[sp,#4]\npop {r0-r3,ip,lr}\n"
                     "push {r4,r5,r6,lr}\nldr pc,=0x141580\n.ltorg\n");
}
__attribute__((naked)) void hook_xf2_sc_alt(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\nmov r0,r1\nbl xf2_sc_adjust\nstr r0,[sp,#4]\npop {r0-r3,ip,lr}\n"
                     "ldr r3,=0x10412a20\nldr pc,=0x14154c\n.ltorg\n");
}
int __attribute__((target("thumb"),noinline)) xf2_alt_effective(unsigned volume,int stock) {
    return xf2_on()?(g_xf2_sc && volume?12:0):stock;
}
/* Alternate mapping load at 146498: preserve logical wheel value in r6 and
 * the stock zero/mute case; no cached/replayed wheel events or PCM volume. */
__attribute__((naked)) void hook_xf2_alt_load(void) {
    __asm__ volatile("push {r0,r2,r3,ip,lr}\nsub sp,sp,#4\nldrh r1,[r1]\nmov r0,r6\nbl xf2_alt_effective\nmov r1,r0\n"
                     "add sp,sp,#4\npop {r0,r2,r3,ip,pc}\n");
}
/* A synchronous 4001b4bc wake pins the sender in 140130 until the
 * worker dispatches it. Post a copied, asynchronous notification instead.
 * Its empty handler cannot leave a false stock input credit at q+e0 on
 * cancellation. Stock relative vtable, eight-byte message header. */
__asm__(".pushsection .text\n.arm\n.balign 4\nxf2_notice:\n"
        ".word 1f-xf2_notice,2f-xf2_notice\n"
        "1: bx lr\n2: mov r0,#8\nbx lr\n.popsection");
extern const uint32_t xf2_notice[];
/* 0: running, 1: blocked on the stock mailbox, 2: polling every tick. */
#define XF2_SLEEP_POLL 2u
static void __attribute__((target("thumb"),noinline)) xf2_signal(uint8_t *q) {
    if(g_xf2_sleeping==XF2_SLEEP_POLL)return;
    uint32_t irq=xf2_irq(),sleeping=g_xf2_sleeping;
    g_xf2_sleeping=0;xf2_restore(irq);
    if(!sleeping)return;
    uint32_t msg[2]={(uintptr_t)xf2_notice,1};
    uint32_t *box=(uint32_t *)(q+0x1f7c);
    /* Single try from 140238. A full mailbox already has work pending. */
    if(((int(*)(void *,void *))0x111f48u)(box,msg)) {
        XF2_PD.wake_count++;
        XF2_DMA_DIAG[5]=PP5020_USEC_TIMER;
        uint32_t *event=(uint32_t *)*box;
        uint32_t *vt=(uint32_t *)*event;
        ((void(*)(void *))((uintptr_t)vt+*vt))(event);
    } else {
        XF2_PD.signal_fail_cnt++;
        g_xf2_sleeping=1;
    }
}
static uint32_t __attribute__((target("thumb"),noinline)) xf2_pool_ready(uint8_t *q) {
    if(!q)return 0;
    uint8_t *pool=*(uint8_t *volatile *)(q+0x60u);
    if(!pool)return 0;
    uint32_t pslots=*(volatile uint32_t *)(pool+0x1cu);
    uint8_t *slots=*(uint8_t *volatile *)(pool+0x30u);
    if(!slots || pslots>128u)return 0;
    uint32_t pready=0;
    for(uint32_t i=0;i<pslots;i++)
        if(*(volatile uint8_t *)(slots+16u*i+8u)==9u)pready++;
    return pready;
}
static int __attribute__((target("thumb"),noinline)) xf2_block_ready(void) {
    uint32_t avail=xf_audio_available(&XF2_A,XF_AUDIO_BLOCK);
    if(avail>=XF_AUDIO_BLOCK)return 1;
    if(!avail)return 0;
    const xf_audio_source *a=&XF2_A.sources[XF2_A.reader&1u];
    uint32_t fade_start=a->end-a->fade_frames;
    return a->eof || XF2_A.starved || (a->end-a->consumed<XF_AUDIO_BLOCK) ||
        (a->eligible && !a->decided && a->consumed<fade_start && fade_start-a->consumed<XF_AUDIO_BLOCK);
}
static void __attribute__((target("thumb"),noinline)) xf2_signal_ready(uint8_t *q) {
    uint32_t irq=xf2_irq();
    uint32_t now=PP5020_USEC_TIMER;
    uint8_t *eng=*(uint8_t **)(q+0x5cu);
    int dma_live=eng && *(volatile uint32_t *)(eng+0x1940u) && !*(volatile uint32_t *)(eng+0x28u);
    if(!dma_live)g_xf2_pool_wait=0;
    int pool_ok=!g_xf2_pool_wait || XF2_DMA_DIAG[0]!=XF2_DMA_DIAG[3] ||
        (now-XF2_DMA_DIAG[4])>=50000u;
    int need_wake=g_xf2_sleeping==1u ||
        (!g_xf2_sleeping && *(volatile uint32_t *)(q+0x1fc0u)!=0u && (now-XF2_DMA_DIAG[5])>=20000u);
    int wake=g_xf2_active && !g_xf2_busy && pool_ok && need_wake && xf2_block_ready();
    if(wake)g_xf2_sleeping=1u;
    xf2_restore(irq);
    if(wake)xf2_signal(q);
}
/* In stock mode return its mailbox readiness; in native mode probe the spool.
 * Sleep is armed before rechecking publication under the same CPU exclusion. */
static int __attribute__((target("thumb"),noinline)) xf2_worker_probe(uint8_t *q) {
#ifdef PATCH_XFADE2_FAILSAFE
    if(!q && XF_XHNG==XF_WORKER) for (;;) {}
#endif
    uint32_t irq=xf2_irq();
    if(!xf2_fs_hooks_armed() || !g_xf2_active) {
        g_xf2_busy=0;
        xf2_restore(irq);
        return *(volatile uint32_t *)(q+0xe0u)!=0;
    }
    XF2_PD.worker_ready_cnt++;
    uint8_t *eng=*(uint8_t **)(q+0x5cu);
    uint8_t state=eng[0x2994];
    int seamless_drain=(g_seamless_active!=0u) ||
        (XF2_A.reader<XF2_A.writer && xf_audio_current(&XF2_A)->eof!=0u);
    uint32_t playing=!g_xf2_polling && !g_xf2_disarming && state!=1u && (state!=2u || seamless_drain);
    uint32_t gen0=XF2_A.gen;
    if(playing && !(gen0 & 1u) && gen0 != g_xf2_worker_gen) {
        xf2_restore(irq);
        xf2_cache_flush();
        irq=xf2_irq();
        gen0=XF2_A.gen;
        if(!(gen0 & 1u)) g_xf2_worker_gen=gen0;
    }
    if(playing && !(gen0 & 1u) && !XF2_A.cancelled) {
        xf_audio_advance(&XF2_A);
        xf2_check_account(2u);
    }
    int dma_live=*(volatile uint32_t *)(eng+0x1940u) && !*(volatile uint32_t *)(eng+0x28u);
    if(!dma_live)g_xf2_pool_wait=0;
    int ready=0;
    if(playing && !(gen0 & 1u) && !XF2_A.cancelled) {
        if(dma_live && !xf_audio_current(&XF2_A)->eof && xf2_pool_ready(q)>=XF2_DMA_POOL_TARGET) {
            g_xf2_pool_wait=1u;
            XF2_DMA_DIAG[3]=XF2_DMA_DIAG[0];
        } else if(xf2_block_ready()) {
            g_xf2_pool_wait=0;
            ready=1;
        }
    }
    /* Re-check dma_started and generation before every sleep so a seek/cancel
     * never leaves pool_wait=1 or misses newly published data. */
    if(!ready) {
        int dma_now=*(volatile uint32_t *)(eng+0x1940u) && !*(volatile uint32_t *)(eng+0x28u);
        if(!dma_now)g_xf2_pool_wait=0;
        if(playing && XF2_A.gen!=gen0 && !(XF2_A.gen & 1u) && !XF2_A.cancelled && xf2_block_ready()) {
            g_xf2_pool_wait=0;
            ready=1;
        }
    }
    /* Inside a seek/cancel odd-gen bracket, reset consumer-owned counters on
     * the worker core before flushing and acknowledging g_xf2_flush_req. */
    if(!ready && !playing && (XF2_A.cancelled || (XF2_A.gen & 1u))) {
        XF2_A.sources[0].consumed=0;
        XF2_A.sources[1].consumed=0;
        XF2_A.reader=0;
    }
    /* Reserve before returning readiness. DSAR may preempt at 151328. */
    g_xf2_busy=ready;
    g_xf2_sleeping=ready?0u:1u;
    if(!ready) {
        XF2_DMA_DIAG[4]=PP5020_USEC_TIMER;
        XF2_PD.worker_sleep_cnt++;
    }
    uint32_t req=g_xf2_flush_req;
    xf2_restore(irq);
    if(!ready && !playing) {
        g_xf2_flush_ack=req;
        xf2_cache_flush();
    }
    return ready;
}
/* All of the current source is published, or no producer runs: nobody is left
 * to wake this worker until the next track decodes. Nap 10 ms. Return 0 when
 * attended, or when a stock message waits: the caller must receive it. */
static int __attribute__((target("thumb"),noinline)) xf2_unattended_nap(uint8_t *q) {
    if(!*(volatile uint32_t *)(q+0x1fc0u) || !xf2_fs_hooks_armed() || !g_xf2_active ||
       (g_xf2_producing && !(XF2_A.reader<XF2_A.writer && xf_audio_current(&XF2_A)->eof)))return 0;
    g_xf2_sleeping=XF2_SLEEP_POLL;
    xf2_wait_sleep(XF2_LOOP_WORKER_POLL);
    xf2_cache_flush();
    return 2;
}
/* While a producer runs, block on the stock mailbox: it retries the wake on
 * every pass. Polling through a whole song froze the device in a seek
 * (bcf1d9d3). Unattended, poll every 10 ms; the queue holds 139 ms. A real
 * mailbox message always returns to the stock receiver. */
int __attribute__((target("thumb"),noinline)) xf2_worker_ready(uint8_t *q) {
    for(;;) {
        int ready=xf2_worker_probe(q);
        if(ready || !xf2_unattended_nap(q))return ready;
    }
}
__attribute__((naked)) void hook_xf2_wait(void) {
    __asm__ volatile("push {r1-r3,ip,lr}\nsub sp,sp,#4\nmov r0,r4\nbl xf2_worker_ready\nadd sp,sp,#4\npop {r1-r3,ip,pc}\n");
}
/* The stock pool has separate free/input and worker/DMA phases. Reserve an
 * empty slot through a WORKER LOCAL pointer, publish its input phase, acquire
 * that same slot at the stock worker stage, then process/pack/commit normally.
 * No producer acquisition, and never touch engine+1948 in the spool path.
 * A failed actual pool acquisition yields with no transaction pinned. */
int __attribute__((target("thumb"),noinline)) xf2_worker_acquire(uint8_t *q,uint8_t **out) {
    if(!xf2_fs_hooks_armed() || g_xf2_disarming || !g_xf2_busy){
        if(g_xf2_busy){g_xf2_busy=0;return 0;}
        ((fn_pcmq_acquire_t)0x20c88u)(q,out);return 1;
    }
    uint32_t retire_before=XF2_DMA_DIAG[0];
    uint8_t *slot=0;
    IRAM_PCMQ_ACQUIRE(q,&slot);
    if(!slot) {
        /* The queue is full and nobody will wake us. Release the reservation,
         * nap and probe again; blocking on the mailbox here lost the end of
         * the song (70fb0b23). */
        g_xf2_busy=0;
        if(xf2_unattended_nap(q))return 2;
        /* Only wait for a DMA retire in steady state when DMA is running
         * (started && !paused). Before the first prime/commit, after seek
         * reset, or while paused, never wait on a DMA retire. */
        uint8_t *eng=*(uint8_t **)(q+0x5cu);
        int dma_live=eng && *(volatile uint32_t *)(eng+0x1940u) && !*(volatile uint32_t *)(eng+0x28u);
        g_xf2_pool_wait=dma_live?1u:0u;
        g_xf2_sleeping=1;
        XF2_DMA_DIAG[3]=retire_before;
        XF2_DMA_DIAG[4]=PP5020_USEC_TIMER;
        XF2_PD.worker_acquire_fail++;
        if(PP5020_USEC_TIMER-g_xf2_worker_at>=2000000u)xf2_abort_wait(XF_POOL | (1u << 8));
        return 0;
    }
    g_xf2_pool_wait=0;
    IRAM_PCMQ_COMMIT(q);
    ((fn_pcmq_acquire_t)0x20c88u)(q,out);
    return 1;
}
__attribute__((naked)) void hook_xf2_acquire(void) {
    __asm__ volatile("push {r2,r3,ip,lr}\nbl xf2_worker_acquire\ncmp r0,#1\npop {r2,r3,ip,lr}\n"
                     "ldreq pc,=0x15134c\nldrhi pc,=0x151324\nldr pc,=0x151330\n.ltorg\n");
}
/* 151360 has the original process ABI. q = descriptor - 88. */
static uint32_t __attribute__((target("thumb"),noinline)) xf2_process(uint8_t *engine,uint8_t *format,uint8_t *pcm,uint32_t bytes) {
    uint8_t *q=format-0x88u;
    /* A reservation survives a timed detach through its final commit. */
    if(!xf2_fs_hooks_armed() || g_xf2_stock_track) {
        if(!g_xf2_busy)return ((uint32_t(*)(uint8_t *,uint8_t *,uint8_t *,uint32_t))0x10ca64u)(engine,format,pcm,bytes);
    }
    if(!g_xf2_busy) {
        /* The stock decode fallback remains available. Apply SC to its packed
         * source before the original processing/EQ, from the first sample. */
        if(!xf2_buffer_gained(pcm) && g_xf2_sc && xf2_on()  ) {
            xf2_gain_copy(pcm,pcm,bytes,g_xf2_decode_gain,engine[0x2e49u]);
        }
        return ((uint32_t(*)(uint8_t *,uint8_t *,uint8_t *,uint32_t))0x10ca64u)(engine,format,pcm,bytes);
    }
    xf2_play(5);
    uint32_t bt0=PP5020_USEC_TIMER,irq=xf2_irq(),my_gen=XF2_A.gen,old_decided=xf_audio_current(&XF2_A)->decided;
    if(!old_decided && !xf2_fade_sec())xf_audio_current(&XF2_A)->eligible=0;
    uint32_t pool_bytes=*(uint32_t *)(*(uint8_t **)(q+0x60u)+0x2cu);
    uint32_t wanted=pool_bytes/8u;if(wanted>XF_AUDIO_BLOCK)wanted=XF_AUDIO_BLOCK;
    uint32_t rendered=0;
    while(rendered<wanted && !(my_gen&1u) && XF2_A.gen==my_gen) {
        uint32_t chunk=wanted-rendered;
        if(chunk>XF2_WORKER_RENDER_CHUNK)chunk=XF2_WORKER_RENDER_CHUNK;
        uint32_t n=xf_audio_render(&XF2_A,g_xf2_arena,(int16_t *)(pcm+(rendered*XF2_STEREO_FRAME_BYTES)),chunk);
        if(!n)break;
        rendered+=n;
        xf2_restore(irq);
        irq=xf2_irq();
    }
    g_xf2_bytes=rendered*XF2_STEREO_FRAME_BYTES;
    xf2_check_account(3u);
    int crossfade_ok=!old_decided && xf_audio_current(&XF2_A)->decided;
    if(crossfade_ok)xf2_event_record(4);
    xf2_restore(irq);
    /* Stock EQ wrapper ABI: (pcmq, coefficient/state pointer, PCM, input bytes).
     * One global history on the mix; no per-source EQ execution. */
    void *eq=((void *(*)(void *))0x20c10u)(q);
    if(eq) {
        /* EQ only reads rate/channels/bits from this format descriptor (133be8,
         * IRAM 400008cc). Keep B setup's live queue descriptor untouched. */
        uint32_t descriptor[38]={0};
        descriptor[0x8cu/4u]=xf_audio_current(&XF2_A)->rate;
        ((uint8_t *)descriptor)[0x94u]=2;((uint8_t *)descriptor)[0x95u]=16;
        ((void(*)(void *,void *,void *,uint32_t))0x133be8u)(descriptor,eq,pcm,g_xf2_bytes);
    }
    {uint32_t u=PP5020_USEC_TIMER-bt0;XF2_PD.worker_cpu_us+=u;if(u>g_xf2_block_max_usec)g_xf2_block_max_usec=u;if(u>20000u)g_xf2_block_over20++;}
    return g_xf2_bytes;
}
uint32_t hook_xf2_process(uint8_t *engine,uint8_t *format,uint8_t *pcm,uint32_t bytes) {
    return xf2_process(engine,format,pcm,bytes);
}
void hook_xf2_clock(uint8_t *engine,uint32_t samples) {
    if(g_xf2_busy)samples=g_xf2_bytes/4u;
    ((void(*)(uint8_t *,uint32_t))0x1204f8u)(engine,samples);
}
void __attribute__((target("thumb"),noinline)) xf2_worker_done(uint8_t *q) {
    if(g_xf2_stock_loop)g_xf2_worker_at=PP5020_USEC_TIMER;
    xf2_core_mark(1u);
    if(g_xf2_busy) {
        /* The queue's own back pointer never changes. g_last_engine is cached
         * and written by the COP: read stale as 0, no block was counted, 32
         * filled the queue and DMA never started (fault 23 on a shuffle). */
        uint8_t *engine=*(uint8_t **)(q+0x5cu);
        (*(uint32_t *)(engine+0x1954u))++;
        XF2_COP[5]++;
        /* Publish only after pack/commit. A replacement slot releases
         * the fence, even when a probe already advanced the reader. */
        if(XF2_A.starved==2u && !XF2_COP[7])XF2_T.coverage.fault++;
        XF2_COP[7]=XF2_A.starved?(uintptr_t)engine:0;
        g_xf2_worker_at=PP5020_USEC_TIMER;
        xf2_play(6);
        XF2_T.dma_commits++;
        XF2_T.low_water=XF2_A.low_water;
        g_xf2_busy=0;
    }
}
__attribute__((naked)) void hook_xf2_done(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\nmov r0,r4\nbl xf2_worker_done\npop {r0-r3,ip,lr}\nmov r0,#0\nldr pc,=0x151470\n.ltorg\n");
}
static void __attribute__((target("thumb"),noinline)) xf2_quiesce(void) {
    uint32_t start=PP5020_USEC_TIMER;
    for(uint32_t spin=0;g_xf2_busy && spin<XF2_DECODE_WAIT_CAP;spin++) {
        if(PP5020_USEC_TIMER-start>=XF2_WAIT_US)break;
        xf2_wait_sleep(XF2_LOOP_QUIESCE);
    }
    if(g_xf2_busy && (xf2_fs_hooks_armed() || g_xf2_need_handback))xf2_trip(XF_QUIESCE);
}
static void __attribute__((target("thumb"),noinline)) xf2_cancel(uint8_t *q) {
    g_xf2_polling=1u;
    g_xf2_acct_fail_pending=0u;
    xf2_quiesce();
    uint32_t irq=xf2_irq();
    if(g_xf2_busy){xf2_restore(irq);return;}
    XF2_COP[7]=XF2_COP[3]=0;
    /* Enter the single odd-gen bracket before any counter reset or worker flush. */
    xf_audio_cancel(&XF2_A);xf2_event_record(6);xf2_restore(irq);
    uint32_t req=g_xf2_flush_req+1u;
    if(!req)req=1u;
    g_xf2_flush_req=req;
    xf2_cache_flush();
    /* Handshake with worker core while g_xf2_polling==1 and gen is odd so the
     * worker resets its consumer counters and flushes/invalidates its L1 cache
     * before xf_audio_init() publishes the clean even gen. */
    if(q && g_xf2_active && *(uint32_t *)(q+0x18u) && q[0x69u]!=1u) {
        uint32_t ft0=PP5020_USEC_TIMER;
        for(uint32_t spins=0; g_xf2_flush_ack!=req && spins<256u &&
            (PP5020_USEC_TIMER-ft0)<20000u; spins++) {
            if(g_xf2_sleeping || (spins & 3u)==3u) {
                g_xf2_sleeping=1u;
                xf2_signal(q);
            }
            xf2_wait_sleep(XF2_LOOP_CANCEL_FLUSH);
            if(g_xf2_flush_ack!=req)xf2_cache_flush();
        }
    }
    if(!q)return;
    STOCK_PCMQ_FLUSH(q);
    /* STOP is idempotent at 11ee18. Before START the worker may
     * already have queued slots, with no channel to complete them. */
    uint32_t *ctl=*(uint32_t **)(q+0x70);
    if((XF2_COP[0] || g_xf2_need_handback) && ctl && *ctl==0x222acu && !STOCK_PCMQ_IS_EMPTY(q)) {
        uint8_t *out=(uint8_t *)ctl[14];
        if(out && out[57]==1u) {
            uint32_t *tx=*(uint32_t **)(out+24);
            uint32_t qid=*(uint32_t *)(q+0x6cu);
            if(tx && tx[12]==qid)((fn_pcmq_void_t)0x14eb78u)(tx);
        }
    }
    /* 14e8b8 stops the channel but only its caller 10dd08 resets START.
     * Count only new worker commits before priming both descriptors. */
    uint8_t *engine=*(uint8_t **)(q+0x5c);
    *(uint32_t *)(engine+0x1940)=0;
    ((void (*)(void *))0x1207d4u)(engine);
    *(uint32_t *)(engine+0x28)=0;
    g_xf2_pool_wait=0;
    XF2_DMA_DIAG[3]=XF2_DMA_DIAG[0];
    XF2_DMA_DIAG[4]=0;
    /* Reset XF2_A inside the same odd-gen bracket while g_xf2_polling==1;
     * worker is asleep until xf2_signal(q) after the flush. */
    irq=xf2_irq();
    uint32_t errors=XF2_A.emergencies;
    (void)xf_audio_cancel_ack(&XF2_A,++g_xf2_epoch,1,1);
    XF2_A.emergencies=errors;
    g_xf2_gained=(xf_audio_marks){0};
    xf2_restore(irq);
    g_xf2_polling=0;
    g_xf2_sleeping=1;
    xf2_cache_flush();
    xf2_signal(q);
}
static void __attribute__((target("thumb"),noinline)) xf2_handback(uint8_t *engine,uint8_t *q) {
    xf2_cancel(q);
    g_xf2_active=0;g_xf2_producing=0;g_xf2_need_handback=0;g_seamless_active=0;g_xf2_pool_wait=0;
    g_ring_wr=g_ring_rd=g_fifo_len=0;
#ifdef PATCH_CROSSFADE
    g_xfade_pending=g_xfade_len=g_xfade_rd=g_xfade_total=0;
#endif
    XF2_COP[0]=XF2_COP[3]=XF2_COP[7]=0;
    if(q) {
        STOCK_DMA_RESET(q,0u,2u);
        STOCK_PCMQ_REINIT(q,*(uint32_t *)(engine+0x90c8u));
    }
    *(uint32_t *)(engine+0x1940u)=0u;
    ((void (*)(void *))0x1207d4u)(engine);
    *(uint32_t *)(engine+0x28u)=0u;
}
static int __attribute__((target("thumb"),noinline)) xf2_poll(uint8_t *engine,uint32_t *codec,int *seek) {
    /* A successful pause poll is progress. No output is due while
     * paused, but a blocked poll or a pinned reservation still expires. */
    if(!g_xf2_busy && (engine[0x2994]==1 || engine[0x2994]==2))
        g_xf2_worker_at=g_xf2_decode_at=PP5020_USEC_TIMER;
    /* No command pending (113414). Consecutive worker reservations
     * need not quiesce for a no-op poll. */
    if(xf2_fs_hooks_armed() && *(volatile uint32_t *)(engine+0x1310u)) {
        *seek=0;return 0;
    }
    /* Exclude new reservations through the stock stop/flush callback. */
    g_xf2_polling=1;
    xf2_cache_flush();
    xf2_quiesce();
    if(!xf2_fs_hooks_armed())return 1;
    uint8_t saved=engine[0x1314u];engine[0x1314u]=0xff;
    int stop=IRAM_POLL_MSG(engine,codec);
    uint8_t msg=engine[0x1314u];if(msg==0xff)engine[0x1314u]=saved;
    *seek=msg==5u || msg==12u;
    if(stop || (*seek && (!g_xf2_active || g_xf2_stock_track)))g_audio_since=0;
    if(!stop && !*seek) {
        /* The worker can retire the only launch notice inside the
         * gate. Retry before yielding or asking for another frame. */
        g_xf2_polling=0;
        xf2_signal_ready(*(uint8_t **)(engine+0x2e80u));
    }
    return stop;
}
static void __attribute__((target("thumb"),noinline)) xf2_start_dma(uint8_t *engine,void *q) {
    uint8_t state=engine[0x2994u];
    int seamless_drain=(g_seamless_active!=0u) ||
        (XF2_A.reader<XF2_A.writer && xf_audio_current(&XF2_A)->eof!=0u);
    /* Only immutable callback identity and a run gate cross to DMA context. */
    XF2_COP[6]=*(uint32_t *)((uint8_t *)q+0x6cu);
    XF2_COP[3]=g_xf2_active && XF2_A.started && *(uint32_t *)(engine+0x1940u) &&
        state!=1u && (state!=2u || seamless_drain) && (XF2_A.reader<XF2_A.writer || g_has_next_track);
    if(XF2_T.underruns!=XF2_COP[4]) {
        uint32_t irq=xf2_irq();xf2_event_record(8);xf2_restore(irq);
    }
    if(xf2_fs_hooks_armed() && !xf2_dma_starved(engine) && state!=1u && state!=2u) {
        /* Blocks queued since DMA last stopped, uncached. engine+1954 shares
         * a cache line with fields that both cores write. */
        int32_t primed = (int32_t)XF2_COP[5];
        int eof = xf_audio_current(&XF2_A)->eof != 0u;
        if(!*(uint32_t *)(engine+0x1940u)) {
            int32_t need = eof ? 1 :
                ((PP5020_USEC_TIMER - g_xf2_prime_start_us >= XF2_DMA_PRIME_CAP_US) ? 2 : (int32_t)XF2_DMA_PRIME_BLOCKS);
            if(primed >= need){IRAM_PCMQ_START(q);xf2_play(7);*(uint32_t *)(engine+0x1940u)=1;}
        } else if(*(uint32_t *)(engine+0x28u) && primed >= (eof ? 1 : 2)) {
            IRAM_PCMQ_RESUME(q);*(uint32_t *)(engine+0x28u)=0;
        }
    }
}
/* Source-only producer; retires six behind COP normally. The AAC COP hook
 * writes back before its stock ready counter. Its completion acknowledges
 * publication of the final six at EOF. CPU flush is NOT a COP acknowledgment.
 * Returning to stock B setup is impossible before every valid A slice is gained
 * and published. This retains the one decoder and creates no feeder task. */
static int __attribute__((target("thumb"),noinline)) xf2_source_begin(uint32_t end,uint32_t rate,uint32_t channels,int eligible,int successor) {
    uint32_t irq=xf2_irq();
    int ok=xf_audio_begin(&XF2_A,end,rate,(uint16_t)g_xf2_decode_gain,eligible,successor);
    if(ok)xf_audio_attach(&XF2_A,&XF2_T.coverage,&g_xf2_history,channels,
                          successor && !g_xfade_next_ok);
    xf2_restore(irq);
    if(ok)xf2_cache_flush();
    return ok;
}
static uint32_t __attribute__((target("thumb"),noinline)) xf2_native_decline_reason(uint8_t *engine,uint32_t *codec,const gapless_entry_t *entry,uint32_t packet) {
    /* A stock fallback's unpublished six packets/FIFO stay in its existing
     * pipeline until drained. Native re-entry must not discard that ownership. */
    if(!xf2_fs_hooks_armed())return XF2_DECLINE_DISARMED;
    if(g_xf2_stock_track)return XF2_DECLINE_STOCK_TRACK;
    if(!xf2_on())return XF2_DECLINE_POLICY_OFF;
    if(g_seamless_active && (g_ring_wr!=g_ring_rd || g_fifo_len))return XF2_DECLINE_RING_UNFLUSHED;
    if(!entry || !entry->samplecount)return XF2_DECLINE_NO_ENTRY;
    if(!g_scratch_buf)return XF2_DECLINE_NO_SCRATCH;
    if(!packet || packet>MAX_FRAME_BYTES)return XF2_DECLINE_BAD_PACKET;
    /* The five decoder classes in OSOS: MP3 20dd8, AIFF 21744, WAV 2237c,
     * AAC 2398c, Apple Lossless 24460. */
    if(*codec-0x20dd8u>ALAC_CODEC_VTABLE-0x20dd8u)return XF2_DECLINE_UNSUPPORTED_CODEC;
    if(engine[0x2e48u]!=1u && engine[0x2e48u]!=2u)return XF2_DECLINE_BAD_CHANNELS;
    uint8_t bits=engine[0x2e49u];
    if(bits!=8u && bits!=16u && bits!=24u && bits!=32u)return XF2_DECLINE_BAD_BITS;
    if(!xf_rate_valid(*(uint32_t *)(engine+0x2e40u)))return XF2_DECLINE_BAD_RATE;
    return XF2_DECLINE_NONE;
}
static int __attribute__((target("thumb"),noinline)) xf2_native_ok(uint8_t *engine,uint32_t *codec,const gapless_entry_t *entry,uint32_t packet) {
    return xf2_native_decline_reason(engine,codec,entry,packet)==XF2_DECLINE_NONE;
}
static void __attribute__((target("thumb"),noinline)) xf2_decode_yield(uint32_t reason) {
    uint32_t t0=PP5020_USEC_TIMER;
    uint32_t loop_id=XF2_LOOP_DECODE_IDLE,tag=XF2_DTAG_IDLE_YIELD;
    if(reason==XF2_WAIT_COP_FLIGHT){loop_id=XF2_LOOP_DECODE_FLIGHT;tag=XF2_DTAG_COP_YIELD;}
    else if(reason==XF2_WAIT_SOURCE){loop_id=XF2_LOOP_SOURCE_WAIT;tag=XF2_DTAG_SOURCE_WAIT;}
    else if(reason==XF2_WAIT_TAIL){loop_id=XF2_LOOP_DECODE_TAIL;tag=XF2_DTAG_EOF_TAIL;}
    XF2_PD.decode_wait_reason=reason;
    XF2_PD.decode_exit_tag=tag;
    XF2_PD.decode_yields++;
    if(reason==XF2_WAIT_COP_FLIGHT && !xf2_low_prio_overdue())xf2_os_sleep(0u);
    else xf2_wait_sleep(loop_id);
    uint32_t dt=PP5020_USEC_TIMER-t0;
    XF2_PD.decode_wait_us+=dt;
    if(reason==XF2_WAIT_COP_FLIGHT)XF2_PD.wait_cop_flight_us+=dt;
    else if(reason==XF2_WAIT_POOL)XF2_PD.wait_pool_us+=dt;
    else if(reason==XF2_WAIT_ARENA_FULL)XF2_PD.wait_arena_full_us+=dt;
    else XF2_PD.wait_other_us+=dt;
}
static int __attribute__((target("thumb"),noinline)) xf2_decode(uint8_t *engine,uint32_t *codec,const gapless_entry_t *entry,
                      uint32_t packet,uint64_t *decoded_io,uint64_t begin,uint64_t end) {
    uint32_t reason=xf2_native_decline_reason(engine,codec,entry,packet);
    if(reason!=XF2_DECLINE_NONE) {
        g_xf2_track_owner=XF2_OWNER_STOCK;
        g_xf2_decline_reason=(uint8_t)reason;
        xf2_decode_tag(XF2_DTAG_DECLINED);
        return 0;
    }
    uint64_t decoded=*decoded_io;
    uint32_t channels=engine[0x2e48u],bits=engine[0x2e49u],frame_bytes=channels*(bits/8u);
    uint32_t rate=*(uint32_t *)(engine+0x2e40u);
    uint8_t *q=*(uint8_t **)(engine+0x2e80u);
    /* Stock 4001bab4 skips the mailbox without a PCM worker. */
    if(!*(uint32_t *)(q+0x18u) || q[0x69u]==1u) {
        g_xf2_track_owner=XF2_OWNER_STOCK;
        g_xf2_decline_reason=XF2_DECLINE_NO_PCMQ_WORKER;
        xf2_decode_tag(XF2_DTAG_DECLINED);
        return 0;
    }
    g_xf2_track_owner=XF2_OWNER_NATIVE;
    g_xf2_decline_reason=XF2_DECLINE_NONE;
    /* An unsupported->native join first drains the original input pipeline. */
    if(!g_xf2_active && !g_xf2_stock_track) {
        if(g_seamless_active){g_seamless_active=0;STOCK_EOF_DRAIN(engine);}
        g_ring_wr=g_ring_rd=g_fifo_len=0;
        uint32_t errors=XF2_A.emergencies;xf_audio_init(&XF2_A,++g_xf2_epoch);XF2_A.emergencies=errors;
        xf2_cache_flush();
        /* The worker can already be asleep on the stock mailbox. */
        g_xf2_worker_at=PP5020_USEC_TIMER;
        g_xf2_pool_wait=0;
        g_xf2_polling=0;g_xf2_sleeping=1;g_xf2_active=1;
    }
    uint64_t actual_begin=decoded>begin?decoded:begin;
    if(end<=actual_begin)return 1;
    int stopped=0,seek=0;
start_source:
    /* Count from zero only while DMA is stopped. A song that begins during a
     * pause must keep its count, or a full queue could never resume. */
    if(!*(uint32_t *)(engine+0x1940u))XF2_COP[5]=0;
    for(uint32_t spins=0;;spins++) {
        if(!xf2_fs_hooks_armed() || g_xf2_stock_track)goto handback;
        if(xf2_source_begin((uint32_t)((end-actual_begin)/frame_bytes),rate,channels,g_xfade_next_ok && xf2_fade_sec(),g_has_next_track)) {
            break;
        }
        g_xf2_decode_at=PP5020_USEC_TIMER;
        if(spins>=XF2_DECODE_WAIT_CAP)xf2_trip(XF_SOURCE);
        xf2_start_dma(engine,q);
        if(xf2_poll(engine,codec,&seek)){
            if(!xf2_fs_hooks_armed() || g_xf2_stock_track)goto handback;
            stopped=1;break;
        }
        if(seek)goto restart_seek;
        xf2_decode_yield(XF2_WAIT_SOURCE);
    }
    xf2_seek_crumb(0);
    g_xf2_prime_start_us=PP5020_USEC_TIMER;
    xf2_play(3);
    if(seek)xf2_wait_sleep(XF2_LOOP_DECODE_IDLE);
    XF2_COP[0]=1u;
    xf2_cache_flush();
    uint32_t rd=0,wr=0;int flight=0,ready=0;
    uint16_t offsets[8],lengths[8];uint32_t partial=0;
    uint32_t irq=xf2_irq();xf2_event_record(2);xf2_restore(irq);
    for(uint32_t decode_spins=0;!stopped;decode_spins++) {
        uint32_t iter_t0=PP5020_USEC_TIMER;
        XF2_PD.decode_iters++;xf2_core_mark(0u);
        int did_work=0;
        if(decode_spins>=XF2_DECODE_WAIT_CAP)xf2_trip(XF_FRAME);
        if(!flight && (engine[0x2994]==1 || engine[0x2994]==2))decode_spins=0;
        if(!xf2_fs_hooks_armed() && !flight)goto handback;
        int eof=codec_is_eof(codec)!=0;
        if(!flight && (engine[0x2994u]==1u || engine[0x2994u]==2u ||
                       *(volatile uint32_t *)(engine+0x1310u)==0u))goto poll_commands;
        if(!flight && !eof && wr-rd<7u && (decoded>=end || xf_audio_room(&XF2_A)>0u)) {
            uint8_t *out=scratch_slot(wr&7u);
            xf2_decode_tag(XF2_DTAG_CODEC_DECODE);
            if(codec_decode_frame(codec,out,1000u)){flight=1;XF2_PD.flight=1;did_work=1;}
        }
        if(flight && (ready || codec_is_frame_ready(codec))) {
            ready=0;
            /* Only AAC writes back its PCM in the publication hook. The
             * others need it here, on the core that decoded the frame. */
            if(*codec!=0x2398cu)xf2_cache_flush();
            uint64_t from=decoded,to=decoded+packet;decoded=to;
            uint64_t lo=from<begin?begin:from,hi=to>end?end:to;
            offsets[wr&7u]=hi>lo?(uint16_t)(lo-from):0;
            lengths[wr&7u]=hi>lo?(uint16_t)(hi-lo):0;
            decode_spins=0;g_xf2_decode_at=PP5020_USEC_TIMER;
            XF2_PD.frames_decoded++;
            XF2_PD.bytes_read=(uint32_t)to;
            XF2_PD.last_read_off=(uint32_t)from;
            XF2_PD.file_chunk_idx=(*codec==0x2398cu)?*(volatile uint32_t *)((uint8_t *)codec+0x2cd4u):0xffffffffu;
            XF2_PD.flight=0;
            wr++;flight=0;did_work=1;
        }
        eof=codec_is_eof(codec)!=0;
        XF2_PD.eof=(uint8_t)eof;
        XF2_PD.wr_minus_rd=(uint8_t)(wr-rd);
        if(wr-rd>6u || (eof && !flight && wr!=rd)) {
            uint32_t slot=rd&7u,n=(lengths[slot]-partial)/frame_bytes;
            if(n>XF_AUDIO_BLOCK)n=XF_AUDIO_BLOCK;
            const int16_t *pcm=(const int16_t *)((uintptr_t)(scratch_slot(slot)+offsets[slot]+partial)|0x10000000u);
            irq=xf2_irq();uint32_t old=XF2_A.sources[(XF2_A.writer-1u)&1u].published;
            xf2_check_account(4u);
            uint32_t room=xf_audio_room(&XF2_A);
            if(n>room)n=room;
            /* Only this producer can consume room. Let the worker and
             * interrupts run between bounded, completely published slices. */
            uint32_t sent=0;
            while(sent<n) {
                uint32_t chunk=n-sent;
                if(chunk>XF2_WORKER_RENDER_CHUNK)chunk=XF2_WORKER_RENDER_CHUNK;
                if(!xf_audio_publish_format(&XF2_A,g_xf2_arena,
                        (const uint8_t *)pcm+sent*frame_bytes,chunk,channels,bits))break;
                sent+=chunk;
                xf2_restore(irq);
                irq=xf2_irq();
            }
            xf2_check_account(5u);
            const xf_audio_source *source=&XF2_A.sources[(XF2_A.writer-1u)&1u];
            if(source->id>1u && old<XF_AUDIO_BLOCK && source->published>=XF_AUDIO_BLOCK) {
                xf2_event_record(3);
            }
            xf2_restore(irq);
            if(sent || lengths[slot]==partial) {
                if(!old && sent)xf2_play(4);
                partial+=sent*frame_bytes;if(partial==lengths[slot]){rd++;partial=0;}
                did_work=1;
            }
        }
        /* Retry after pool backpressure even with no new publication. */
        xf2_signal_ready(q);
        xf2_start_dma(engine,q);
        if(eof && !flight && rd==wr) {
            irq=xf2_irq();int complete=xf_audio_eof(&XF2_A);XF2_T.retired_a+=wr;
            if(!complete)XF2_T.fallback++;
            g_xf2_pool_wait=0;
            xf2_event_record(7);xf2_restore(irq);xf2_cache_flush();xf2_signal(q);break;
        }
        /* Commands cannot discard a COP output reservation. Poll only after
         * its writer has acknowledged completion/publication. */
        if(flight) {
            XF2_PD.decode_work_us+=PP5020_USEC_TIMER-iter_t0;
            xf2_decode_yield(XF2_WAIT_COP_FLIGHT);
            uint32_t pw=PP5020_USEC_TIMER;
            for(uint32_t k=0;k<32u && !(ready=codec_is_frame_ready(codec)) && PP5020_USEC_TIMER-pw<64u;k++) {}
            continue;
        }
poll_commands:
        XF2_PD.decode_work_us+=PP5020_USEC_TIMER-iter_t0;
        xf2_decode_tag(XF2_DTAG_POLL_CMD);
        if(xf2_poll(engine,codec,&seek)){
            if(!xf2_fs_hooks_armed() || g_xf2_stock_track)goto handback;
            stopped=1;break;
        }
        if(seek)goto restart_seek;
        if(!did_work) {
            uint32_t reason=(engine[0x2994u]==1u || engine[0x2994u]==2u)?XF2_WAIT_PAUSED:
                (xf_audio_room(&XF2_A)==0u?XF2_WAIT_ARENA_FULL:
                 (g_xf2_pool_wait?XF2_WAIT_POOL:XF2_WAIT_OTHER));
            /* The next song can be a full runway ahead while seconds of this
             * one still play. The worker and 0x17 limits cover that wait. */
            if(reason==XF2_WAIT_ARENA_FULL)g_xf2_decode_at=PP5020_USEC_TIMER;
            xf2_decode_yield(reason);
        }
    }
    if(stopped){
        xf2_decode_tag(XF2_DTAG_STOPPED);
        xf2_cancel(q);
detached:
        xf2_seek_crumb(0);
        g_xf2_active=0;XF2_COP[0]=XF2_COP[3]=0;g_seamless_active=0;
    } else if(STOCK_CHECK_PENDING(engine,2)==0 && g_has_next_track){xf2_decode_tag(XF2_DTAG_EOF_SEAMLESS);g_seamless_active=1;}
    else {
        /* Stop may supersede a predicted successor. */
        irq=xf2_irq();XF2_A.sources[(XF2_A.writer-1u)&1u].eligible=0;xf2_restore(irq);
        /* Natural playlist end: finish real PCM, including a short final slot. */
        for(uint32_t tail_spins=0;XF2_A.reader<XF2_A.writer;tail_spins++) {
            /* Waiting only for output here. Commit age still bounds
             * the worker, and a nonreturning poll expires separately. */
            g_xf2_decode_at=PP5020_USEC_TIMER;
            if(tail_spins>=XF2_DECODE_WAIT_CAP)xf2_trip(XF_TAIL);
            xf2_start_dma(engine,q);xf2_signal(q);
            if(xf2_poll(engine,codec,&seek)){
                if(!xf2_fs_hooks_armed() || g_xf2_stock_track)goto handback;
                xf2_cancel(q);break;
            }
            if(seek)goto restart_seek;
            xf2_decode_yield(XF2_WAIT_TAIL);
        }
        XF2_COP[3]=0;
        if(!g_xf2_stock_track) {
            xf2_quiesce();
            if(!g_xf2_stock_track && xf2_fs_hooks_armed())STOCK_EOF_DRAIN(engine);
        }
        g_xf2_active=0;XF2_COP[0]=XF2_COP[3]=0;g_seamless_active=0;
    }
    g_last_samplerate=rate;g_last_frame_bytes=packet;g_last_slot_bytes=*(uint32_t *)(engine+0x90c8u);
    return 1;

restart_seek:
    xf2_decode_tag(XF2_DTAG_SEEK_RESTART);
    /* Pre-write 0x1B XF_SEEK before touching cancel/PCMQ so even an unhooked
     * reset during a native seek leaves a diagnostic cause in IRAM. */
    xf2_seek_crumb(1);
    /* No COP writer is in flight at any poll site. Re-enter normal
     * admission with empty scratch indices, including during tail drain. */
    xf2_cancel(q);
    uint32_t ms=*(uint32_t *)(engine+0x131cu);
    uint64_t reference=(uint64_t)gapless_udiv64_32((uint64_t)ms*rate,1000u)*frame_bytes;
    uint32_t frame=*codec==0x2398cu?*(uint32_t *)((uint8_t *)codec+0x2cd4u):0;
    uint64_t position=gapless_aac_seek_bytes(ms,frame,frame_bytes);
    decoded=!ms?0:(gapless_b11_use_frame(*codec,packet/frame_bytes,ms,reference,position,frame_bytes)?position:begin+reference);
    if(!xf2_fs_hooks_armed() || g_xf2_stock_track)goto handback;
    actual_begin=decoded>begin?decoded:begin;
    if(end<=actual_begin)goto detached;
    goto start_source;

handback:
    xf2_decode_tag(XF2_DTAG_HANDBACK);
    xf2_seek_crumb(0);
    xf2_handback(engine,q);
    g_xf2_track_owner=XF2_OWNER_STOCK;
    g_xf2_decline_reason=XF2_DECLINE_HANDBACK;
    *decoded_io=decoded;
    g_last_samplerate=rate;g_last_frame_bytes=packet;g_last_slot_bytes=*(uint32_t *)(engine+0x90c8u);
    return 0;
}
static int __attribute__((target("thumb"))) xf2_usb_range(uint32_t addr,uint32_t len) {
    XF2_T.underruns=XF2_COP[4];
#ifdef XF2_FREEZE_DIAG
    (void)addr;(void)len;
    return 1; /* Lab image only: the host copies RAM out of a hung player. */
#else
    /* Screenshots any time. Other memory only while no song needs the bus. */
    if((addr>=MINI_LCD_FB_ADDR && addr-MINI_LCD_FB_ADDR<3960u && len<=64u) || !xf2_session_running())return 1;
    uint32_t base=(uint32_t)&g_xf2_telem+0x10000000u;
    return addr>=base && len<=sizeof(g_xf2_telem) && addr-base<=sizeof(g_xf2_telem)-len;
#endif
}
/* 10ce60: B needs another codec. Stock flushes the output queue, stops its
 * channel and clears engine+1940 before it reopens. A still plays from the
 * arena here, so that cut it off and nothing restarted DMA. Skip all three
 * during a join. */
__attribute__((naked)) void hook_xf2_codec_change(void) {
    __asm__ volatile("ldr r1,=g_xf2_active\nldr r1,[r1]\nldr r2,=g_seamless_active\nldrb r2,[r2]\n"
                     "cmp r1,#0\ncmpne r2,#0\nldrne pc,=0x10ce6c\nldr pc,=0x14e8b8\n.ltorg\n");
}
/* d3fa0: the MP3 opener flushes and then switches off the COP cache, since its
 * decoder runs from IRAM. Our copy and gain loop runs from SDRAM: 7 times
 * slower that way, so MP3 reached 75% of real time. Report "no cache device"
 * while armed, which skips both calls. AAC always runs with the cache on. */
__attribute__((naked)) void hook_xf2_keep_cache(void) {
    __asm__ volatile("ldr r3,=g_xf2_host_state\nldr r3,[r3]\ncmp r3,#2\nmoveq r0,#1\nmoveq pc,lr\n"
                     "ldr pc,=0x20b60\n.ltorg\n");
}
/* 11a640/11a724: one file parser, and a second open fails at once. A skip
 * posts the old decoder's close to the parser task, then opens the next song
 * from the queue task. With the output worker running the open could win; it
 * failed and the player moved one song too far. Both sites run on the CPU
 * outside the parser task, so let it finish: 60 sleeps at most. */
uint32_t __attribute__((target("thumb"),noinline)) xf2_parser_wait(volatile uint32_t *busy) {
    for(uint32_t n=60;n && *busy && xf2_fs_hooks_armed();n--)
        xf2_os_sleep(5u);
    return *busy;
}
__attribute__((naked)) void hook_xf2_parser_busy(void) {
    __asm__ volatile("push {r0,r2,r3,ip,lr}\nsub sp,sp,#4\nbl xf2_parser_wait\nmov r1,r0\n"
                     "add sp,sp,#4\npop {r0,r2,r3,ip,pc}\n");
}
static int __attribute__((target("thumb"),noinline)) xf2_fallback_drain(uint8_t *engine,uint32_t *codec,const gapless_entry_t *entry,uint32_t packet) {
    int native=xf2_native_ok(engine,codec,entry,packet);
    int match=xf_decoder_format_match(g_xf2_history.rate,g_xf2_history.channels,
                                      *(uint32_t *)(engine+0x2e40u),engine[0x2e48u]);
    if(!native)XF2_COP[0]=XF2_COP[3]=0;
    if(g_xf2_active && (!native || match==0)) {
        xf2_drain(engine);
        /* Setup kept the previous output pool alive. Restore the decoder's
         * requested size before any new-format or stock writes. */
        if(!g_xf2_stock_track) {
            uint8_t *q=*(uint8_t **)(engine+0x2e80u);
            STOCK_DMA_RESET(q,0u,2u);
            STOCK_PCMQ_REINIT(q,*(uint32_t *)(engine+0x90c8u));
            *(uint32_t *)(engine+0x1940u)=0;
            ((void (*)(void *))0x1207d4u)(engine);
            *(uint32_t *)(engine+0x28u)=0;
            g_xf2_need_handback=0;
        }
    }
    return 1;
}
/* Completed-buffer refill calls at 129f30/12a010/12a110 and peek
 * fallback at 12a150. Stock
 * 11aff8 returns stream+34's zero placeholder when its descriptor is empty,
 * then the callback submits that very buffer through output vtable+40.
 * Runs on the DMA callback's core: no cached CPU state, event-ring mutation,
 * allocator, flush, or new audio data. Count each requested fallback refill. */
static uint32_t __attribute__((target("thumb"),noinline)) xf2_refill(uint8_t *stream,uint32_t *out,uint32_t address) {
    uint32_t result=((uint32_t(*)(void *,void *))address)(stream,out);
    if(address==0x11aff8u){XF2_DMA_DIAG[0]++;XF2_DMA_DIAG[1]=PP5020_USEC_TIMER;}
    if(xf2_fs_hooks_armed() && XF2_COP[3] && XF2_COP[6]==*(uint32_t *)(stream+0x30u) &&
       out[0]==*(uint32_t *)(stream+0x34u))XF2_COP[4]++;
    return result;
}
/* 14eb78 has stopped the channel and called the listener for +18.
 * Retire the pointer as completion does. Otherwise a full ring has no
 * null terminator and a partial ring still rejects new submissions. */
void hook_xf2_release(uint32_t *stream) {
    if(g_boot_inited==0xCAFEBABEu &&
       ((XF2_COP[0] && XF2_COP[6]==stream[12]) || g_xf2_need_handback))
        ((uint32_t *)stream[2])[2u*stream[6]]=0;
    ((void (*)(void *))0x1204d8u)(stream);
}
uint32_t hook_xf2_next(uint8_t *stream,uint32_t *out) {return xf2_refill(stream,out,0x11aff8u);}
uint32_t hook_xf2_peek(uint8_t *stream,uint32_t *out) {return xf2_refill(stream,out,0x11af9cu);}

/* Fixed spool format, without modifying B's live format/setup descriptor. */
uint32_t hook_xf2_pack_format(uint32_t channels,uint32_t bits) {
    if(g_xf2_busy){channels=2;bits=16;}
    return ((uint32_t(*)(uint32_t,uint32_t))0x11a474u)(channels,bits);
}
void hook_xf2_aux(uint8_t *engine,void *mid,uint32_t channels,void *pcm) {
    if(g_xf2_busy)channels=2;
    ((void(*)(uint8_t *,void *,uint32_t,void *))0x1456b4u)(engine,mid,channels,pcm);
}
static void __attribute__((target("thumb"),noinline)) xf2_drain(uint8_t *engine) {
    if(!xf2_fs_hooks_armed() || !g_xf2_active)return;
    XF2_COP[3]=0;
    uint8_t *q=*(uint8_t **)(engine+0x2e80u);
    /* When C is incompatible, A may still be mixing with B. End only
     * the writer's outgoing edge, preserving the earlier join. */
    uint32_t irq=xf2_irq();
    XF2_A.sources[(XF2_A.writer-1u)&1u].eligible=0;
    xf2_restore(irq);
    for(uint32_t spin=0;xf2_fs_hooks_armed() && XF2_A.reader<XF2_A.writer;spin++){
        g_xf2_decode_at=PP5020_USEC_TIMER;
        if(spin>=XF2_DECODE_WAIT_CAP)xf2_trip(XF_DRAIN);
        xf2_start_dma(engine,q);xf2_signal(q);xf2_wait_sleep(XF2_LOOP_DRAIN);
    }
    if(!g_xf2_stock_track) {
        xf2_quiesce();
        if(!g_xf2_stock_track && xf2_fs_hooks_armed())STOCK_EOF_DRAIN(engine);
    }
    g_xf2_active=0;XF2_COP[7]=XF2_COP[0]=XF2_COP[3]=0;g_seamless_active=0;
}
void __attribute__((target("thumb"),noinline)) xf2_before_setup(uint8_t *engine) {
    if(!xf2_fs_hooks_armed())return;
    /* The CPU changed policy and queue flags since this core last read them. */
    xf2_cache_flush();
    if(!g_xf2_opening) {
        g_xf2_open_at=PP5020_USEC_TIMER;
        g_xf2_opening=1;
    }
    /* No B format yet. Keep A pinned through setup. */
    g_xf2_open_engine=engine;
    xf2_open_mark(3u);
}
__attribute__((naked)) void hook_xf2_setup(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\nbl xf2_before_setup\npop {r0-r3,ip,lr}\n"
                     "push {r4-r11,lr}\nldr pc,=0x10cc50\n.ltorg\n");
}

void __attribute__((target("thumb"),noinline)) xf2_session_end(void) {
    if(!xf2_fs_hooks_armed() && !g_xf2_disarming && !g_xf2_session_live && !XF2_COP[0] && !XF2_COP[3])return;
    uint32_t irq=xf2_irq();
    g_audio_engine=0;
    g_xf2_opening=0;
    g_xf2_open_engine=0;
    g_xf2_polling=0;
    g_xf2_adv_n=0;
    g_xf2_adv_t[0]=g_xf2_adv_t[1]=0;
    XF_XHNG=0;
    xf_close(&XF2_T.coverage,&g_xf2_history);
    xf2_restore(irq);
    g_xf2_gained=(xf_audio_marks){0};XF2_COP[0]=XF2_COP[7]=XF2_COP[3]=0;g_xf2_session_live=0;g_xf2_policy=0;g_xf2_sc=0;
    g_xf2_stock_track=0;
    g_xf2_track_owner=XF2_OWNER_NONE;g_xf2_decline_reason=XF2_DECLINE_NONE;
    xf2_cache_flush();
}

#ifdef PATCH_XFADE2_FAILSAFE
#define XF2_DIAG_MAGIC   0x58463244u /* "XF2D" */
#define XF2_DIAG_VERSION 8u
typedef struct {
    uint32_t magic, version, size, now_us;
    uint32_t xf_writer, xf_reader, xf_used, xf_a_published, xf_a_consumed, xf_a_end, xf_flags;
    uint32_t pool_slot_bytes, engine_slot_bytes, pool_slots, slots_primed, pool_ready, q_credit;
    uint32_t dma_started, dma_paused, dma_commits, dma_retire_count, dma_last_retire_us, dma_underruns;
    uint32_t eng_2994, eng_2e08, cur_tid, audio_engine, cur_engine, host_overlay;
    uint32_t frames_decoded, bytes_read, last_read_off, file_chunk_idx, error_codes, prod_flags, wake_count;
    uint32_t watch_line[6];
    uint32_t audio_since, worker_at, decode_at, open_at, ui_at, usb_at, tick_at, disarm_since;
    uint32_t cop[4], cop7_starve, cop_last_publish_us;
    uint32_t last_play_stage, stage_ring_total;
    xf2_stage_entry_t stage_ring[16];
    uint32_t open_step, open_step_at, open_step_mask;
    uint32_t seq, copied_at, q_mbox_empty;
    uint32_t worker_ready_cnt, worker_sleep_cnt, worker_acquire_fail, signal_fail_cnt;
    uint32_t track_owner_info;
    uint32_t decode_iters, decode_yields, decode_work_us, decode_wait_us, decode_wait_reason;
    uint32_t worker_cpu_us, wait_cop_flight_us, wait_pool_us, wait_arena_full_us, wait_other_us;
    uint32_t arena_target, decode_exit_tag, usb_progress_at, spin_loop_id;
} xf2_diag_t;
static xf2_diag_t g_xf2_diag __attribute__((aligned(32)));
static volatile uint32_t g_xf2_diag_seq;
/* Read-only diagnostic snapshot: takes no locks, writes only to g_xf2_diag + seq. */
const void * __attribute__((target("thumb"),noinline)) xf2_diag_snapshot(uint32_t *out_len) {
    uint32_t *base = (uint32_t *)((uintptr_t)&g_xf2_diag | 0x10000000u);
    uint32_t *p = base;
    if (out_len) *out_len = sizeof(xf2_diag_t);
    *p++ = XF2_DIAG_MAGIC;
    *p++ = XF2_DIAG_VERSION;
    *p++ = sizeof(xf2_diag_t);
    *p++ = PP5020_USEC_TIMER;
    *p++ = XF2_A.writer;
    *p++ = XF2_A.reader;
    *p++ = xf_audio_used(&XF2_A);
    const xf_audio_source *a = &XF2_A.sources[XF2_A.reader & 1u];
    *p++ = a->published;
    *p++ = a->consumed;
    *p++ = a->end;
    *p++ = (XF2_A.started & 1u) | ((XF2_A.paused & 1u) << 1) |
        ((XF2_A.cancelled & 1u) << 2) | ((XF2_A.starved & 3u) << 4) |
        ((a->eof & 1u) << 8) | ((a->eligible & 1u) << 9) |
        ((a->decided & 1u) << 10) | ((a->fading & 1u) << 11);
    volatile uint8_t *e = g_audio_engine ? g_audio_engine :
        (g_dev_ctl.cur_engine ? g_dev_ctl.cur_engine : g_xf2_open_engine);
    uint32_t psb = 0, esb = 0, pslots = 0, primed = 0, pready = 0, qcred = 0;
    uint32_t dstart = 0, dpaused = 0, e2994 = 0xffffffffu, e2e08 = 0, qmbox = 0xffffffffu;
    if (e) {
        esb = *(volatile uint32_t *)(e + 0x90c8u);
        primed = *(volatile uint32_t *)(e + 0x1954u);
        dstart = *(volatile uint32_t *)(e + 0x1940u);
        dpaused = *(volatile uint32_t *)(e + 0x28u);
        e2994 = e[0x2994u];
        e2e08 = *(volatile uint32_t *)(e + 0x2e08u);
        uint8_t *q = *(uint8_t *volatile *)(e + 0x2e80u);
        if (q) {
            qcred = *(volatile uint32_t *)(q + 0xe0u);
            qmbox = *(volatile uint32_t *)(q + 0x1fc0u);
            pready = xf2_pool_ready(q);
            uint8_t *pool = *(uint8_t *volatile *)(q + 0x60u);
            if (pool) {
                pslots = *(volatile uint32_t *)(pool + 0x1cu);
                psb = *(volatile uint32_t *)(pool + 0x2cu);
            }
        }
    }
    *p++ = psb; *p++ = esb; *p++ = pslots; *p++ = primed; *p++ = pready; *p++ = qcred;
    *p++ = dstart; *p++ = dpaused; *p++ = XF2_T.dma_commits;
    *p++ = XF2_DMA_DIAG[0]; *p++ = XF2_DMA_DIAG[1]; *p++ = XF2_COP[4];
    *p++ = e2994; *p++ = e2e08; *p++ = g_dev_ctl.cur_tid;
    *p++ = (uint32_t)g_audio_engine; *p++ = (uint32_t)g_dev_ctl.cur_engine; *p++ = g_host_overlay;
    *p++ = XF2_PD.frames_decoded;
    *p++ = XF2_PD.bytes_read;
    *p++ = XF2_PD.last_read_off;
    *p++ = XF2_PD.file_chunk_idx;
    *p++ = (g_xf2_host_scsi_code & 0xffu) | ((XF2_T.fallback & 0xffu) << 8) |
        ((XF2_A.emergencies & 0xffu) << 16) | ((XF2_T.coverage.fault & 0xffu) << 24);
    *p++ = (g_xf2_producing != 0u) | ((g_xf2_busy != 0u) << 1) |
        ((g_xf2_sleeping != 0u) << 2) | ((g_xf2_active != 0u) << 3) |
        ((g_xf2_polling != 0u) << 4) | ((g_xf2_disarming != 0u) << 5) |
        ((g_xf2_opening != 0u) << 6) | ((g_xf2_pool_wait != 0u) << 7) |
        ((uint32_t)(g_xf2_host_state & 0xfu) << 8) | ((g_xf2_stock_track != 0u) << 12) |
        ((g_xf2_stock_loop != 0) << 13) | ((XF2_PD.flight != 0u) << 14) |
        ((XF2_PD.eof != 0u) << 15) | ((uint32_t)XF2_PD.wr_minus_rd << 16) |
        ((g_xf2_policy & 0xffu) << 24);
    *p++ = XF2_PD.wake_count;
    *p++ = XF2_WATCH_LIVE; *p++ = XF_COP_SINCE; *p++ = XF_TIMER_SAMPLE;
    *p++ = XF_XHNG; *p++ = XF_PUBLISH_SINCE; *p++ = XF_BOOT_FAULT;
    *p++ = g_audio_since; *p++ = g_xf2_worker_at; *p++ = g_xf2_decode_at; *p++ = g_xf2_open_at;
    *p++ = g_xf2_ui_at; *p++ = g_xf2_usb_at; *p++ = g_xf2_tick; *p++ = g_xf2_disarm_since;
    memcpy(p, (const void *)XF2_COP, 16u); p += 4;
    *p++ = XF2_COP[7]; *p++ = XF2_DMA_DIAG[2];
    *p++ = XF2_PLAY; *p++ = g_xf2_stage_total;
    memcpy(p, (const void *)g_xf2_stage_ring, sizeof(g_xf2_stage_ring));
    p += 32;
    *p++ = g_xf2_open_step;
    *p++ = g_xf2_open_step_at;
    *p++ = g_xf2_open_step_mask;
    *p++ = ++g_xf2_diag_seq;
    *p++ = PP5020_USEC_TIMER;
    *p++ = qmbox;
    memcpy(p, (const void *)&XF2_PD.worker_ready_cnt, 16u);
    p += 4;
    *p++ = (uint32_t)g_xf2_track_owner | ((uint32_t)g_xf2_decline_reason << 8) | (g_xf2_cores << 16);
    memcpy(p, (const void *)&XF2_PD.decode_iters, 40u);
    p += 10;
    *p++ = (XF2_A.writer != XF2_A.reader && a->rate) ?
        (a->rate == 44100u ? XF_A_RUNWAY_FRAMES : XF_AUDIO_CAP - XF_AUDIO_BLOCK) : 0u;
    *p++ = XF2_PD.decode_exit_tag;
    *p++ = g_xf2_usb_progress_at;
    *p++ = XF2_PD.spin_loop_id;
    return base;
}
#endif
