/* TASK027b, Mini AAC stereo test images only.
 * PATCH_RATE_SWITCH_TEST=1: drained/reset control; =2: READY drain, no reset.
 * Keep stock format metadata live while deferring physical codec/clock writes. All hardware work stays on the
 * player thread, after stock READY drain. No IRQ bus calls or allocation. */
#if PATCH_RATE_SWITCH_TEST != 1 && PATCH_RATE_SWITCH_TEST != 2
#error rate_switch_test_mode_must_be_1_or_2
#endif
#if !defined(PATCH_LIVE_FB) || !defined(PATCH_OVERLAY_ID)
#error rate_switch_test_requires_guarded_live_fb
#endif
/* This line is written only through the uncached alias after force_bss_init's
 * initial cache flush; isolation prevents later cached neighbors overwriting it.
 * DMA callbacks and the player can execute on different PortalPlayer cores. */
volatile uint32_t g_rate_sync[24] __attribute__((aligned(32)));
#define RT_SYNC ((volatile uint32_t *)((uint32_t)g_rate_sync|0x10000000u))
#define rt_phase RT_SYNC[0]
#define rt_obj RT_SYNC[5]
#define rt_hz RT_SYNC[6]
#define rt_old RT_SYNC[7]
#define rt_cut RT_SYNC[8]
#define rt_capture RT_SYNC[9]
#define g_rate_command_count RT_SYNC[10]
static uint8_t rt_head[8192] __attribute__((aligned(32)));
typedef struct { uint32_t kind,obj,target,v0,v1,begin,end,result; } rate_command_t;
rate_command_t g_rate_commands[32] __attribute__((aligned(32)));
#define RT_COMMANDS ((volatile rate_command_t *)((uint32_t)g_rate_commands|0x10000000u))
typedef struct { uint32_t seq,kind,usec,old_hz,new_hz,fifo,ring,
    ready,dma,clock,extra,engine_state; } rate_test_event_t;
typedef struct __attribute__((aligned(32))) {
    uint32_t total,capacity; rate_test_event_t events[128];
} rate_test_ring_t;
volatile rate_test_ring_t g_rate_test;
#define RT_RING (*(volatile rate_test_ring_t *)((uint32_t)&g_rate_test|0x10000000u))
/* Use the stock active-window count: pool+4 is the starting descriptor,
 * pool+1c is its count, and the backing ring can have 455 descriptors. */
static uint32_t rt_ready(uint8_t *eng) {
    uint8_t *q=eng ? *(uint8_t **)(eng+0x2e80u):0;
    void *pool=q ? *(void **)(q+0x60u):0;
    if(!pool) return 0xffffffffu;
    uint32_t count=0;
    ((uint32_t (*)(void *,uint32_t *))0x0011a4ac)(pool,&count);
    return count;
}
static void rt_event_at(uint32_t kind,uint8_t *eng,uint32_t extra,uint32_t stamp,uint32_t hwfifo) {
    uint32_t irq,masked;
    __asm__ volatile("mrs %0, cpsr\norr %1, %0, #0x80\nmsr cpsr_c, %1" : "=r"(irq),"=r"(masked)::"memory");
    uint32_t seq=RT_RING.total+1u;
    volatile rate_test_event_t *e=&RT_RING.events[(seq-1u)&127u];
    e->seq=0;e->kind=kind;e->usec=stamp ? stamp : PP5020_USEC_TIMER;
    e->old_hz=rt_old;e->new_hz=rt_hz;e->fifo=g_fifo_len;
    e->ring=g_ring_wr-g_ring_rd;e->ready=rt_ready(eng);
    e->dma=eng ? *(uint32_t *)(eng+0x1940u):0xffffffffu;
    e->clock=hwfifo==0xffffffffu ? *(volatile uint32_t *)0x7000280cu : hwfifo;
    e->extra=extra;e->engine_state=(eng ? eng[0x2994u]:0xffu)|((*(volatile uint32_t *)0x60000000u&0xffu)<<8);
    e->seq=seq;RT_RING.capacity=128;RT_RING.total=seq;
    STOCK_CACHE_FLUSH();
    __asm__ volatile("msr cpsr_c, %0"::"r"(irq):"memory");
}
static void rt_event(uint32_t kind,uint8_t *eng,uint32_t extra) {
    rt_event_at(kind,eng,extra,0,0xffffffffu);
}
static void rt_command(uint32_t kind,void *obj,uint32_t target,uint32_t v0,uint32_t v1) {
    uint32_t n=g_rate_command_count;
    if(n>=32u) {rt_event(10,g_last_engine,6);return;}
    volatile rate_command_t *c=&RT_COMMANDS[n];
    c->kind=kind;c->obj=(uint32_t)obj;c->target=target;
    c->v0=v0;c->v1=v1;c->begin=c->end=c->result=0;
    g_rate_command_count=n+1u;
}
/* Full selector runs now so B's software decoder/query metadata becomes native.
 * Only its physical bus writes and MCLK dispatch are staged below. */
uint32_t hook_rate_test_select(uint8_t *obj,uint32_t *desc) {
    if(g_boot_inited!=0xCAFEBABEu)
        return ((uint32_t (*)(void *,void *))0x00142568)(obj,desc);
    uint32_t hz=desc[2];
    /* Setup may repeat the same format after the COP starts decoding B.
     * Never cancel an armed boundary or reprogram hardware on that repeat. */
    if(rt_phase) {
        if((rt_obj|0x10000000u)==((uint32_t)obj|0x10000000u) && hz==rt_hz) {
            RT_SYNC[18]++;RT_SYNC[19]=hz;return 0;
        }
        RT_SYNC[20]++;RT_SYNC[21]=hz;return 1;
    }
    if(g_seamless_active && rt_phase!=5u && g_last_engine &&
       g_last_engine[0x2e48u]==2u && g_last_engine[0x2e49u]==16u &&
       ((g_last_samplerate==44100u && hz==48000u) ||
        (g_last_samplerate==48000u && hz==44100u))) {
        rt_obj=(uint32_t)obj;rt_old=g_last_samplerate;rt_hz=hz;
        g_rate_command_count=0;RT_SYNC[1]=RT_SYNC[2]=RT_SYNC[16]=0;rt_phase=1u;rt_event(1,g_last_engine,0);
        rt_capture=1u;
        uint32_t ret=((uint32_t (*)(void *,void *))0x00142568)(obj,desc);
        rt_capture=0;rt_event(18,g_last_engine,g_rate_command_count);
        if(ret) rt_event(10,g_last_engine,7);
        return ret;
    }
    return ((uint32_t (*)(void *,void *))0x00142568)(obj,desc);
}
/* Actual 143e68 MCLK dispatch, original MOV pc,r2 at 143f54. */
uint32_t hook_rate_test_family(void *obj,uint32_t *desc,uint32_t target) {
    if(g_boot_inited==0xCAFEBABEu && rt_capture) {rt_command(1,obj,target,desc[0],desc[1]);return 0;}
    return ((uint32_t (*)(void *,void *))target)(obj,desc);
}
/* WM codec's two-byte bus transaction at 156ea0. Metadata/shadow updates
 * after the original bus call still execute normally, even while deferred. */
uint32_t rate_test_bus(void *obj,uint8_t *data,uint32_t len,uint32_t *out,uint32_t target) {
    if(g_boot_inited==0xCAFEBABEu && rt_capture && len==2u && (uint32_t)obj==*(uint32_t *)(rt_obj+0x18u)) {
        rt_command(2,obj,target,(uint32_t)data[0]|((uint32_t)data[1]<<8),len);
        if(out) *out=len;
        return 0;
    }
    return ((uint32_t (*)(void *,void *,uint32_t,void *))target)(obj,data,len,out);
}
__attribute__((naked)) void hook_rate_test_bus(void) {
    __asm__ volatile("push {r4, lr}\nsub sp, sp, #8\nstr ip, [sp]\n"
                     "bl rate_test_bus\nadd sp, sp, #8\npop {r4, pc}\n");
}
/* Keep an independent witness on the proposed low-level rate setter. */
uint32_t hook_rate_test_clock(void *obj,void *desc) {
    if(g_boot_inited==0xCAFEBABEu) rt_event(5,g_last_engine,0);
    uint32_t ret=((uint32_t (*)(void *,void *))0x0011e8d4)(obj,desc);
    if(g_boot_inited==0xCAFEBABEu) rt_event(6,g_last_engine,ret);
    return ret;
}
static void rt_apply(uint8_t *eng) {
    rt_phase=5u;rt_event(4,eng,0);
    ((void (*)(void *))0x00112544)((void *)(rt_obj+0x20u));
    for(uint32_t i=0;i<g_rate_command_count;i++) {
        volatile rate_command_t *c=&RT_COMMANDS[i];c->begin=PP5020_USEC_TIMER;
        if(c->kind==1u)
            c->result=((uint32_t (*)(void *,void *))c->target)((void *)c->obj,(void *)&c->v0);
        else
            c->result=((uint32_t (*)(void *,void *,uint32_t,void *))c->target)((void *)c->obj,(void *)&c->v0,c->v1,0);
        c->end=PP5020_USEC_TIMER;
        if(c->result) rt_event(10,eng,8);
    }
    ((void (*)(void *))0x00114d3c)((void *)(rt_obj+0x20u));
    rt_event(7,eng,0);
}
static void rt_wake(uint8_t *eng,void *q) {
    while((int32_t)(*(uint32_t *)(eng+0x1958u))>0) {
        --*(uint32_t *)(eng+0x1958u);++*(uint32_t *)(eng+0x1954u);
        if(*(uint32_t *)((uint8_t *)q+0x18u)) IRAM_PCMQ_WAKE(q);
    }
}
static int rt_prepare(void) {
    uint32_t available=0;
    for(uint32_t i=g_ring_rd;g_ring_wr-i>=4u;i++) available+=g_ring_len[i&7u];
    if(available<sizeof(rt_head)) return 0;
    uint32_t n=0;
    while(n<sizeof(rt_head)) {
        uint32_t slot=g_ring_rd&7u,len=g_ring_len[slot];
        if(!len) {g_ring_rd++;continue;}
        uint32_t take=sizeof(rt_head)-n;if(take>len) take=len;
        const uint8_t *pcm=(const uint8_t *)((uint32_t)scratch_slot(slot)|0x10000000u);
        fast_memcpy(rt_head+n,pcm+g_ring_off[slot],take);n+=take;
        g_ring_off[slot]+=take;g_ring_len[slot]-=take;
        if(!g_ring_len[slot]) g_ring_rd++;
    }
    return 1;
}
static void rt_gate(uint8_t *eng,void *q,uint32_t bytes) {
    if(rt_phase!=1u || g_ring_rd!=rt_cut) return;
    uint32_t pad=0;
    if(g_fifo_len && g_fifo_len<bytes) {
        pad=bytes-g_fifo_len;
        for(uint32_t i=g_fifo_len;i<bytes;i++) g_fifo_buf[i]=g_fifo_buf[i-4u];
        g_fifo_len=bytes;
    }
    uint32_t start=PP5020_USEC_TIMER;
    while(g_fifo_len>=bytes) {
        flush_fifo_to_pcmq(eng,bytes);rt_wake(eng,q);IRAM_YIELD();
        if(PP5020_USEC_TIMER-start>2000000u) {rt_event(10,eng,2);break;}
    }
    int prepared=rt_prepare();if(!prepared) rt_event(10,eng,3);
    rt_event(2,eng,pad);rt_phase=2u;
    rt_event(11,eng,0);STOCK_EOF_DRAIN(eng);rt_event(12,eng,0);
#if PATCH_RATE_SWITCH_TEST == 1
    /* Supported reset control, after READY drains. */
    rt_event(26,eng,0);STOCK_DMA_RESET(q,0u,2u);rt_event(3,eng,0);
    STOCK_PCMQ_REINIT(q,g_last_slot_bytes);rt_event(27,eng,0);
#else
    /* READY reaches zero at buffer retirement. Keep physical DMA running;
     * its stock zero fallback bridges the clock call. Event 3 is this queue
     * boundary observation, NOT a DMA-stop or FIFO-empty assertion. */
    rt_event(3,eng,1);
#endif
    rt_apply(eng);*(uint32_t *)(eng+0x1940u)=0u;rt_phase=4u;
    if(prepared) {
        if(!flush_direct_to_pcmq(eng,rt_head,4096u) ||
           !flush_direct_to_pcmq(eng,rt_head+4096u,4096u)) rt_event(10,eng,4);
        rt_wake(eng,q);rt_event(8,eng,0);IRAM_PCMQ_START(q);
        rt_event(9,eng,0);*(uint32_t *)(eng+0x1940u)=1u;rt_phase=0;
    }
}
