#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "../../firmware/mini/patch/xfade_logic.h"

static uint32_t seed=28;
static uint32_t random32(void) {seed=1664525u*seed+1013904223u; return seed;}
static int32_t pcm(uint32_t track, uint32_t source) {
    return (int32_t)(track*0x1234567u+source*2654435761u);
}
static void schedule(unsigned trial) {
    xf_spool q;
    uint32_t capacity=257u+trial*7u, limit=capacity*4u/7u;
    int32_t *arena=calloc(capacity,sizeof(*arena)); assert(arena);
    assert(xf_spool_init(&q,capacity,trial));
    /* Both monotonic frame and descriptor cursors cross UINT32_MAX.
     * Physical arena position is independent of their modular arithmetic. */
    q.produced=q.consumed=UINT32_MAX-100u;
    q.head=q.tail=UINT32_MAX-10u;
    uint32_t lengths[3]={capacity*5+13u,capacity*3+27u,capacity*4+3u};
    unsigned producer=0,consumer=0;
    uint32_t made=0,heard=0,blocked=0,steps=0,pauses=0;
    while(consumer<3) {
        assert(++steps<1000000u);
        /* The sole decoder cannot start B until it has finished A. A consumer
         * continues during a forced 80-event open/refill stall at each EOF. */
        if(producer<3 && !blocked && random32()%3u) {
            xf_write w;
            uint32_t wanted=1u+random32()%97u;
            if(wanted>lengths[producer]-made) wanted=lengths[producer]-made;
            uint32_t n=xf_spool_reserve(&q,producer+1,producer,made,wanted,limit,&w);
            if(n) {
                assert(w.span.offset+n<=capacity);
                for(uint32_t i=0;i<n;i++) arena[w.span.offset+i]=pcm(producer+1,made+i);
                /* Unpublished producer writes do not change consumer credit. */
                uint32_t before=xf_spool_used(&q);
                assert(xf_spool_commit(&q,&w));
                assert(xf_spool_used(&q)==before+n);
                assert(!xf_spool_commit(&q,&w));
                made+=n;
                if(made==lengths[producer]) {producer++;made=0;blocked=80;}
            }
        }
        if(blocked) blocked--;
        if(random32()%11u==0) {pauses++;continue;}
        if(random32()%3u) {
            xf_span s;
            if(xf_spool_peek(&q,&s)) {
                assert(s.track==consumer+1 && s.generation==consumer && s.source==heard);
                uint32_t n=1u+random32()%79u; if(n>s.frames)n=s.frames;
                for(uint32_t i=0;i<n;i++) assert(arena[s.offset+i]==pcm(consumer+1,heard+i));
                assert(!xf_spool_consume(&q,s.frames+1));
                assert(xf_spool_consume(&q,n)); heard+=n;
                if(heard==lengths[consumer]) {consumer++;heard=0;}
            }
        }
        assert(xf_spool_used(&q)<=capacity);
    }
    assert(producer==3 && q.head==q.tail && !xf_spool_used(&q));
    assert(q.high_water<=capacity && q.low_water==0 && pauses);
    free(arena);
}
int main(void) {
    assert(XF_ARENA_BYTES==1200000u);
    assert(sizeof(xf_spool)<=XF_SCRATCH_BYTES);
    assert(!xf_boot_enabled(XF_BOOT_MIN_LARGEST-1u,1));
    assert(!xf_boot_enabled(XF_BOOT_MIN_LARGEST,0));
    assert(xf_boot_enabled(XF_BOOT_MIN_LARGEST,1));
    assert(XF_BOOT_MIN_LARGEST==1494968u);
    assert(XF_A_PARTITION_BYTES+XF_B_PARTITION_BYTES+XF_SCRATCH_BYTES==1200000u);
    assert(!(XF_A_PARTITION_BYTES%32u) && !(XF_B_PARTITION_BYTES%32u));
    assert(XF_A_RUNWAY_FRAMES*4u==XF_A_PARTITION_BYTES);
    assert(XF_B_HEAD_FRAMES*4u<=XF_B_PARTITION_BYTES);
    assert((XF_A_RUNWAY_FRAMES-88200u)*1000ull>1841ull*44100u);
    assert(!xf_boot_post_enabled(XF_HEAP_RESERVE-1u,1));
    assert(!xf_boot_post_enabled(UINT32_MAX,0));
    assert(xf_boot_post_enabled(XF_HEAP_RESERVE,1));
    /* All 13 accepted moments, not just Main Menu. Conservative
     * subtraction is an arithmetic regression, not an allocator replay. */
    const uint32_t largest[]={2090924,2097152,1933244,1671076,1671076,
        1671076,1671076,1671076,1548192,1548192,1548192,1548192,1548192};
    for(unsigned i=0;i<sizeof(largest)/sizeof(largest[0]);i++) {
        assert(xf_boot_enabled(largest[i],1));
        assert(xf_boot_post_enabled(largest[i]-XF_ARENA_BYTES-XF_ALLOC_OVERHEAD,1));
    }
    for(unsigned trial=0;trial<320;trial++) schedule(trial);
    xf_spool q; xf_write w; xf_span s;
    assert(!xf_spool_init(&q,0,0));
    assert(!xf_spool_init(&q,0x80000000u,0));
    assert(xf_spool_init(&q,4096,7));
    assert(xf_spool_reserve(&q,1,2,0,1024,4096,&w)==1024);
    assert(xf_spool_commit(&q,&w));
    assert(xf_spool_reserve(&q,1,2,1024,1024,4096,&w)==1024);
    xf_spool_cancel(&q);
    assert(!xf_spool_peek(&q,&s) && !xf_spool_consume(&q,1));
    assert(!xf_spool_commit(&q,&w));
    assert(!xf_spool_cancel_ack(&q,7));
    assert(xf_spool_used(&q)==1024); /* pinned until acknowledged */
    assert(xf_spool_cancel_ack(&q,8));
    assert(!xf_spool_commit(&q,&w) && !xf_spool_used(&q));
    /* Descriptor exhaustion must backpressure without losing source frames. */
    for(unsigned i=0;i<XF_SPOOL_SPANS;i++) {
        assert(xf_spool_reserve(&q,1,9,i,1,4096,&w)==1);
        assert(xf_spool_commit(&q,&w));
    }
    assert(!xf_spool_reserve(&q,1,9,XF_SPOOL_SPANS,1,4096,&w));
    assert(xf_spool_peek(&q,&s) && s.source==0);
    assert(xf_spool_consume(&q,1));
    assert(xf_spool_reserve(&q,1,9,XF_SPOOL_SPANS,1,4096,&w)==1);
    assert(xf_spool_commit(&q,&w));
    /* Firmware-facing policy cannot commit mixed-rate conversion. Stock joins
     * are exempt from feature errors, and never route through a FIR kernel. */
    xf_token t={1,2,1,1,44100,0};
    xf_transition x=xf_begin_rates(t,4ull*44100,48000);
    xf_ready r={t,88200,120000,192000,1,1,1,1,1};
    x.a_pos=88200;
    assert(!xf_can_commit(&x,&r));
    assert(xf_next(&x,&r).kind==XF_DRY_A && !x.emergency_errors);
    assert(!xf_uses_src(&x) && xf_b_output_rate(&x)==48000);
    x=xf_begin(t,4ull*44100);
    r=(xf_ready){t,88200,110250,176400,1,1,1,1,1};
    x.a_pos=88200;
    assert(xf_can_commit(&x,&r));
    assert(xf_b_required(&x)==97020u);
    r.b_reserved=97019u;
    assert(!xf_can_commit(&x,&r));
    r.b_reserved=97020u;
    assert(xf_can_commit(&x,&r));
    /* Native 2.2-second readiness still commits exactly 2 seconds, and the
     * first unmixed continuation is B[N], with neither repeat nor skip. */
    xf_transition complete=xf_begin(t,4ull*44100);
    uint32_t mixed=0;
    for(uint64_t a=0;a<176400u;a++) {
        if(a==100000u) {
            xf_pause(&complete,1);
            assert(xf_next(&complete,&r).kind==XF_PAUSED);
            assert(complete.a_pos==a);
            xf_pause(&complete,0);
        }
        xf_output o=xf_next(&complete,&r);
        assert(o.a==a);
        if(a<88200u) assert(o.kind==XF_DRY_A);
        else {
            assert(o.kind==XF_MIX && o.b==mixed && o.phase==mixed);
            mixed++;
        }
    }
    assert(mixed==88200u && !complete.emergency_errors);
    xf_output next=xf_next(&complete,&r);
    assert(next.kind==XF_B && next.b==88200u);
    xf_cancel(&complete);
    assert(xf_next(&complete,&r).kind==XF_FLUSH);
    r.published=0;
    assert(xf_next(&x,&r).kind==XF_DRY_A && x.emergency_errors==1);
    r.published=1;
    assert(xf_next(&x,&r).kind==XF_DRY_A && x.emergency_errors==1);
    puts("DRY SPOOL PASS: 320 schedules; open stalls, wrap, PCM order, backpressure, cancel acknowledgment; native-only policy");
}
