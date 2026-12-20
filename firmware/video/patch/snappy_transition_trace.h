/* Uncached, bounded, allocation/I/O-free diagnostic flight recorder.
 * CPU and COP own distinct lanes; IRQ/FIQ exclusion serializes each core.
 * Record commit is published last. Readers validate it before/after reading.
 * No calls into stock firmware, no audio control and no recovery behavior. */
#ifdef TRANSITION_TRACE
#define TRANSITION_MAGIC 0x54303933u
#define TRANSITION_BUILD 0x09300004u
#define TRANSITION_SLOTS 228u
struct transition_record { uint32_t w[16]; };
struct transition_trace {
    uint32_t magic, build, recorder_pc, bytes;
    uint32_t sequence[4], cursor[4];
    uint32_t depth, focus, canvas, art_owner;
    uint32_t pending_gen, wake_gen, eof_gen, retire_gen;
    uint32_t counters[4][32];
    struct transition_record records[4][TRANSITION_SLOTS];
    /* First observation per failure reason survives hot audio lanes. */
    uint32_t failures[64][24];
    uint32_t last_pcmq;
};
static volatile struct transition_trace transition_trace
    __attribute__((section(".transition_trace"),used));
static void transition_init(void) {
    if (!ui_is_up() ||
        *(volatile uint8_t *)0x60000000u != 0x55u) return;
    g_ui_snapshot_mmv=0u;
    ui_snapshot_init();
    incident_init();
    transition_trace.magic=0u;
    transition_trace.build=TRANSITION_BUILD;
    transition_trace.recorder_pc=(uint32_t)transition_init;
    transition_trace.bytes=sizeof(transition_trace);
    for (uint32_t i=0;i<4u;i++) { transition_trace.sequence[i]=0u;transition_trace.cursor[i]=0u; }
    transition_trace.depth=0u; transition_trace.focus=0u;
    transition_trace.canvas=0u; transition_trace.art_owner=0u;
    transition_trace.pending_gen=0u; transition_trace.wake_gen=0u;
    transition_trace.eof_gen=0u; transition_trace.retire_gen=0u;
    __asm__ volatile("" ::: "memory");
    for(uint32_t lane=0;lane<4u;lane++)
        for(uint32_t kind=0;kind<32u;kind++) transition_trace.counters[lane][kind]=0u;
    transition_trace.last_pcmq=0u;
    for (uint32_t i=0;i<64u;i++)
        for (uint32_t j=0;j<24u;j++) transition_trace.failures[i][j]=0u;
    transition_trace.magic=TRANSITION_MAGIC;
}
static void __attribute__((noinline)) transition_step(uint32_t kind,uint32_t a,
        uint32_t b,uint32_t c,uint32_t d) {
    /* All fields and readiness are read through uncached aliases on both cores. */
    if (!ui_is_up()) return;
    if (transition_trace.magic!=TRANSITION_MAGIC || transition_trace.build!=TRANSITION_BUILD) return;
    uint32_t ps,tmp;
    __asm__ volatile("mrs %0,cpsr\n\torr %1,%0,#0xc0\n\tmsr cpsr_c,%1"
                     : "=r"(ps),"=r"(tmp) :: "memory");
    uint32_t lane=(*(volatile uint8_t *)0x60000000u==0xaau)?1u:0u;
    /* Raw UI input/dispatch must survive the high-rate audio stream until
     * the host has checked the camera. Consumers within that dispatch use
     * the same protected lane; background timer consumers stay frequent. */
    if ((kind>=16u && kind<32u) || kind==1u || kind==2u || kind==10u ||
        ((kind==7u || kind==8u) && transition_trace.depth!=0u)) lane+=2u;
    uint32_t count=0u;
    if(kind<32u) count=++transition_trace.counters[lane][kind];
    /* Keep full timer progress counts, but only one in sixteen repetitive
     * NP timer entry/return records. Native commands/mode changes are not
     * sampled. No division/helper calls while interrupts are masked. */
    if (((kind==16u && b==9u) || (kind==17u && d==9u)) && (count&15u)!=1u) {
        __asm__ volatile("msr cpsr_c,%0"::"r"(ps):"memory");
        return;
    }
    uint32_t seq=transition_trace.sequence[lane];
    uint32_t slot=transition_trace.cursor[lane];
    volatile uint32_t *w=transition_trace.records[lane][slot].w;
    w[0]=0xffffffffu; w[1]=USEC_TIMER; w[2]=kind; w[3]=transition_trace.depth;
    w[4]=a;w[5]=b;w[6]=c;w[7]=d;
    uint32_t pc; __asm__ volatile("mov %0,pc":"=r"(pc));
    w[8]=pc;w[9]=(uint32_t)__builtin_return_address(0);
    w[10]=transition_trace.focus;w[11]=transition_trace.canvas;
    w[12]=transition_trace.art_owner;w[13]=transition_trace.pending_gen;
    w[14]=transition_trace.wake_gen;w[15]=transition_trace.eof_gen;
    __asm__ volatile("" ::: "memory");
    w[0]=seq;transition_trace.sequence[lane]=seq+1u;
    transition_trace.cursor[lane]=(slot+1u==TRANSITION_SLOTS)?0u:slot+1u;
    __asm__ volatile("msr cpsr_c,%0"::"r"(ps):"memory");
}
static void __attribute__((used,noinline)) transition_timer(void *timer,uint32_t ms,uint32_t caller) {
    transition_step(6u,(uint32_t)timer,ms,caller,0u);
}
void __attribute__((naked)) hook_transition_timer(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\n\tmov r2,lr\n\tbl transition_timer\n\t"
                     "pop {r0-r3,ip,lr}\n\tpush {r4,r5,r6,lr}\n\t"
                     "ldr pc,[pc,#-4]\n\t.word 0x000bfdec\n\t");
}
int hook_transition_consumer(uint32_t mgr,uint32_t consumer,uint32_t ev,uint32_t arg,uint32_t flag) {
    transition_step(7u,consumer,ev,mgr,arg);
    int rc=((int (*)(uint32_t,uint32_t,uint32_t,uint32_t,uint32_t))0x00120e7cu)(mgr,consumer,ev,arg,flag);
    transition_step(8u,consumer,ev,rc,flag);
    return rc;
}
#define TRANSITION(k,a,b,c,d) transition_step(k,(uint32_t)(a),(uint32_t)(b),(uint32_t)(c),(uint32_t)(d))
#else
#define TRANSITION(k,a,b,c,d) ((void)0)
#endif
