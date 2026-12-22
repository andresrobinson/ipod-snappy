#include <assert.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include "../../firmware/mini/patch/xfade_policy_host.h"
#include "../../firmware/mini/patch/xfade_audio.h"
#include "../../firmware/mini/patch/xfade_sc_stock.h"
static uint32_t seed=37;
static uint32_t rnd(void){seed=1664525u*seed+1013904223u;return seed>>8;}
static int16_t sample(unsigned source,unsigned frame,unsigned ch){return (int16_t)((source*37u+frame*17u+ch*137u)%8001u-4000);}
static void schedule(unsigned trial,int late) {
    xf_audio s;xf_audio_init(&s,trial+1u);
    int16_t *arena=calloc(XF_AUDIO_CAP*2u,sizeof(int16_t));assert(arena);
    int16_t in[2048],out[2048];
#ifdef XF_HOST_DEVICE_SIZES
    const uint32_t ends[]={700000,750000,670000}; /* over twice the 6 s fade */
#else
    const uint32_t ends[]={400000,450000,370000};
#endif
    uint32_t rate=trial&1u?48000u:44100u;
    uint32_t made=0,producer=0,consumer=0,heard=0,steps=0,stall=0;
    while(consumer<3u) {
        if(++steps>=100000u) {fprintf(stderr,"deadlock trial=%u late=%d producer=%u consumer=%u made=%u heard=%u writer=%u reader=%u used=%u room=%u A=%u/%u/%u B=%u/%u/%u\n",trial,late,producer,consumer,made,heard,s.writer,s.reader,xf_audio_used(&s),xf_audio_room(&s),s.sources[0].consumed,s.sources[0].published,s.sources[0].end,s.sources[1].consumed,s.sources[1].published,s.sources[1].end);abort();}
        if(producer<3u && !made && s.writer==producer) {
            if(xf_audio_begin(&s,ends[producer],rate,producer==1?xf_sc_gain(-12,12):32768,producer<2,producer<2)) {
                if(producer==1u)xf_audio_bind_fade(&s.sources[0],ends[1]);
            }
        }
        if(producer<3 && s.writer==producer+1u && rnd()%3 && !stall) {
            uint32_t n=1u+rnd()%1024u;
            if(n>ends[producer]-made)n=ends[producer]-made;
            if(n>xf_audio_room(&s))n=xf_audio_room(&s);
            for(uint32_t i=0;i<n;i++)for(uint32_t ch=0;ch<2;ch++)in[2*i+ch]=sample(producer,made+i,ch);
            if(n && xf_audio_publish(&s,arena,in,n)) {
                made+=n;
                if(made==ends[producer]) {
                    assert(xf_audio_eof(&s));
                    producer++;made=0;
                    if(late && producer==2)stall=15000;
                }
            }
        }
        if(stall)stall--;
        if(rnd()%17==0){xf_audio_pause(&s,1);assert(!xf_audio_render(&s,arena,out,1024));xf_audio_pause(&s,0);}
        if(rnd()%4==0) {
            uint32_t old_reader=s.reader;xf_audio_advance(&s);
            if(s.reader!=old_reader)consumer++;
            if(consumer>=3)break;
            uint32_t n=xf_audio_render(&s,arena,out,1u+rnd()%1024u);
            if(n)heard+=n;
        }
        assert(xf_audio_account_ok(&s));
        assert(xf_audio_used(&s)<=XF_AUDIO_CAP);
    }
    assert(producer==3);
    uint32_t faded=2u*XF_FADE_SEC*rate;
    assert(!s.emergencies);
    uint32_t total=ends[0]+ends[1]+ends[2];
    if(late) {
        /* A late song shortens its fade; only the last 250 ms may be held. */
        assert(s.mixed>=XF_FADE_SEC*rate+rate/4u && s.mixed<=faded);
        assert(heard>=total-s.mixed && heard<=total-s.mixed+XF_HOLD_MAX);
    } else {
        assert(s.mixed==faded);assert(heard==total-faded);
    }
    assert(!s.saturations);free(arena);
}
/* A plays on while B opens, then fades over whatever is left. */
static void late_open(uint32_t behind,uint32_t want_mixed,uint32_t want_held) {
    const uint32_t rate=44100,end=200000;
    xf_audio s;xf_audio_init(&s,1);
    int16_t *arena=calloc(XF_AUDIO_CAP*2u,sizeof(int16_t)),*in=calloc(2048u,sizeof(int16_t)),out[2048];assert(arena && in);
    assert(xf_audio_begin(&s,end,rate,32768,1,1));
    uint32_t start=end-XF_FADE_SEC*rate;
    for(uint32_t i=0;i<end;i+=1000)
        while(!xf_audio_publish(&s,arena,in,1000))assert(xf_audio_render(&s,arena,out,1024));
    assert(s.sources[0].consumed<start && xf_audio_eof(&s));
    while(s.sources[0].consumed<start) {
        uint32_t n=start-s.sources[0].consumed;
        assert(xf_audio_render(&s,arena,out,n<1024?n:1024));
    }
    for(uint32_t left=behind;left;) {
        uint32_t n=xf_audio_render(&s,arena,out,left<1024?left:1024);
        if(!n)break;
        left-=n;
    }
    assert(s.sources[0].held==want_held && !s.sources[0].decided);
    assert(xf_audio_begin(&s,end,rate,32768,0,0));
    xf_audio_bind_fade(&s.sources[0],end);
    for(unsigned i=0;i<90;i++)assert(xf_audio_publish(&s,arena,in,1000));
    while(s.reader==0){assert(xf_audio_render(&s,arena,out,1024));xf_audio_advance(&s);}
    assert(s.mixed==want_mixed);
    /* The gains must complete their sweep exactly at the end of A. */
    uint64_t swept=(uint64_t)want_mixed*32768u/(want_mixed-1u);
    assert(s.sources[0].mix_t==swept && s.sources[1].consumed==want_mixed);
    free(arena);free(in);
}
static void short_tail(uint32_t missing,int fades) {
    xf_audio s;xf_audio_init(&s,1);
    int16_t *arena=calloc(XF_AUDIO_CAP*2u,sizeof(int16_t)),*in=calloc(2048u,sizeof(int16_t));assert(arena && in);
    assert(xf_audio_begin(&s,100000u+missing,44100,32768,1,1));
    for(unsigned i=0;i<100;i++)assert(xf_audio_publish(&s,arena,in,1000));
    assert(!xf_audio_eof(&s) && s.sources[0].end==100000u && !!s.sources[0].eligible==fades);
    free(arena);free(in);
}
int main(void) {
#ifdef XF_HOST_DEVICE_SIZES
    /* Any Crossfade choice, with the buffer the player has. */
    assert(XF_ARENA_BYTES==1517056u && XF_A_RUNWAY_FRAMES<=XF_AUDIO_CAP);
    assert(XF_A_RUNWAY_FRAMES>=44100u*(XF_FADE_SEC+2u));
    for(unsigned i=0;i<64;i++){schedule(i,0);schedule(i+64,1);}
    return 0;
#endif
    late_open(0,88200,0);late_open(20000,68200,0);late_open(77175,11025,0);
    late_open(77175+3000,11025,3000);late_open(200000,11025,XF_HOLD_MAX);
    short_tail(28516,1);short_tail(44100,1);short_tail(44101,0);
    for(unsigned i=0;i<65536u;i++)putchar(xf_sc_stock_adjust((uint16_t)i)+12);
    xf_gain_bindings bindings={0};uint32_t bound=99;
    assert(!xf_gain_find(&bindings,0,&bound) && bound==99);
    for(uint32_t i=1;i<=8;i++)xf_gain_bind(&bindings,i,i*100);
    for(uint32_t i=1;i<=8;i++)assert(xf_gain_find(&bindings,i,&bound) && bound==i*100);
    xf_gain_bind(&bindings,4,8231);assert(xf_gain_find(&bindings,4,&bound) && bound==8231);
    for(uint32_t i=9;i<40;i++)xf_gain_bind(&bindings,i,32768);
    assert(!xf_gain_find(&bindings,4,&bound));
    for(uint32_t i=32;i<40;i++)assert(xf_gain_find(&bindings,i,&bound) && bound==32768);
    for(uint32_t bits=8;bits<=32;bits+=8)for(uint32_t channels=1;channels<=2;channels++) {
        xf_audio state;xf_audio_init(&state,1);int16_t *memory=calloc(XF_AUDIO_CAP*2,sizeof(int16_t));assert(memory);
        uint8_t input[64];int16_t output[16];
        for(unsigned i=0;i<sizeof input;i++)input[i]=(uint8_t)(i*137u);
        assert(xf_audio_begin(&state,8,44100,8231,0,0));
        assert(xf_audio_publish_format(&state,memory,input,8,channels,bits));assert(xf_audio_eof(&state));
        assert(xf_audio_render(&state,memory,output,8)==8);
        for(unsigned i=0;i<8;i++)for(unsigned c=0;c<2;c++) {
            unsigned index=channels*i+(channels==1?0:c);
            uint64_t raw=0;for(unsigned k=0;k<bits/8;k++)raw|=(uint64_t)input[index*(bits/8)+k]<<(8*k);
            int64_t value=raw;if(raw&(1ull<<(bits-1)))value-=(1ull<<bits);
            double native=value*65536.0/(1ull<<bits);
            int64_t normalized=(int64_t)(native+(native<0?-.5:.5));
            if(normalized>32767)normalized=32767;
            if(normalized< -32768)normalized=-32768;
            assert(output[2*i+c]==xf_sc_sample((int16_t)normalized,8231));
        }
        free(memory);
    }
    for(unsigned i=0;i<64;i++){schedule(i,0);schedule(i+64,1);}
    xf_audio s;xf_audio_init(&s,7);
    int16_t *arena=calloc(XF_AUDIO_CAP*2,sizeof(int16_t));assert(arena);
    int16_t in[16]={32767,-32768},out[16];
    assert(xf_audio_begin(&s,8,44100,xf_sc_gain(0,12),0,0));
    assert(xf_audio_publish(&s,arena,in,8));assert(xf_audio_eof(&s));
    assert(xf_audio_render(&s,arena,out,8)==8);
    assert(out[0]==xf_sc_sample(in[0],xf_sc_gain(0,12)));
    xf_audio_cancel(&s);assert(!xf_audio_ready(&s,8));assert(!xf_audio_publish(&s,arena,in,1));
    assert(!xf_audio_cancel_ack(&s,7,1,1));assert(!xf_audio_cancel_ack(&s,8,0,1));assert(!xf_audio_cancel_ack(&s,8,1,0));
    assert(xf_audio_cancel_ack(&s,8,1,1));assert(!xf_audio_used(&s));free(arena);
    xf_audio_init(&s,9);arena=calloc(XF_AUDIO_CAP*2,sizeof(int16_t));assert(arena);
    assert(xf_audio_begin(&s,8,48000,xf_sc_gain(-12,12),0,0));
    assert(xf_audio_publish_channels(&s,arena,in,8,1));assert(xf_audio_eof(&s));
    assert(xf_audio_render(&s,arena,out,8)==8);
    for(unsigned i=0;i<8;i++)assert(out[2*i]==out[2*i+1] && out[2*i]==xf_sc_sample(in[i],xf_sc_gain(-12,12)));
    free(arena);
    xf_audio_marks marks={0};marks.next=UINT32_MAX-15u;
    for(uintptr_t i=1;i<=32;i++)xf_audio_mark(&marks,i);
    for(uintptr_t i=1;i<=32;i++){assert(xf_audio_take_mark(&marks,i));assert(!xf_audio_take_mark(&marks,i));}
    uint8_t packed[4],scaled[4];
    for(uint32_t bits=8;bits<=32;bits+=8)for(unsigned gain=0;gain<25;gain++)for(unsigned k=0;k<65536;k++) {
        uint32_t value=k*65537u;
        for(uint32_t j=0;j<bits/8;j++)packed[j]=(uint8_t)(value>>(j*8u));
        assert(xf_sc_packed(scaled,packed,bits/8,bits,xf_sc_attenuation_q15[gain]));
        uint64_t mask=(1ull<<bits)-1,raw=value&mask;
        int64_t signed_value=raw;if(raw&(1ull<<(bits-1)))signed_value-=(1ull<<bits);
        double reference=signed_value*(xf_sc_attenuation_q15[gain]/32768.0);
        uint64_t expected=(uint64_t)(int64_t)(reference+(reference<0?-.5:.5))&mask;
        for(uint32_t j=0;j<bits/8;j++)assert(scaled[j]==(uint8_t)(expected>>(8*j)));
        if(bits==16) {int16_t sample=(int16_t)(uint16_t)value;int16_t expected=xf_sc_sample(sample,xf_sc_attenuation_q15[gain]);assert(scaled[0]==(uint8_t)expected && scaled[1]==(uint8_t)((uint16_t)expected>>8));}
    }
    xf_audio_init(&s,1);    assert(xf_audio_begin(&s,200000,44100,32768,1,1));
    assert(xf_audio_begin(&s,200000,44100,32768,1,1));
    s.started=1;s.sources[0].published=200000;s.sources[0].eof=1;
    xf_audio_bind_fade(&s.sources[0],200000);
    s.sources[0].consumed=200000-s.sources[0].fade_frames;
    s.sources[1].published=XF_B_READY_FRAMES(44100);
    assert(xf_audio_available(&s,1024)>0);assert(!s.sources[0].decided && !s.emergencies);
    assert(xf_audio_ready(&s,1024)>0);assert(s.sources[0].decided && !s.emergencies);
    for(unsigned mismatch=0;mismatch<2;mismatch++) {
        xf_audio_init(&s,1);assert(xf_audio_begin(&s,200000,44100,32768,1,1));
        s.started=1;s.sources[0].published=200000;s.sources[0].eof=1;s.sources[0].consumed=111800;
        assert(xf_audio_begin(&s,mismatch?200000:60000,mismatch?48000:44100,32768,0,0));
        assert(xf_audio_ready(&s,1024)>0);assert(!s.emergencies && !s.sources[0].fading);
    }
    for(unsigned i=0;i<1000000u;i++) {
        uint32_t ga=rnd()%32768u,gb=rnd()%32768u;
        int16_t a=(int16_t)rnd(),b=(int16_t)rnd();uint64_t clips=0;
        int64_t v=(int64_t)a*ga+(int64_t)b*gb;
        v=v>=0?(v+16383)/32767:-((-v+16383)/32767);
        int clipped=v>32767 || v< -32768;
        if(v>32767)v=32767;
        if(v< -32768)v=-32768;
        assert(xf_mix_coeff(a,b,ga,gb,&clips)==v && clips==(unsigned)clipped);
    }
    assert(xf_audio_session(0,1,1,1,1)==3);
    assert(xf_audio_session(3,1,0,0,0)==3);
    assert(xf_audio_session(3,1,0,0,1)==0);
    assert(xf_audio_session(0,0,1,1,1)==0);
    assert(xf_audio_session(0,1,1,0,1)==1);
    /* Producer and consumer counters must sit on disjoint 32-byte cache lines. */
    assert(offsetof(xf_audio_source,published)/32u != offsetof(xf_audio_source,consumed)/32u);
    assert(offsetof(xf_audio,writer)/32u != offsetof(xf_audio,reader)/32u);
    /* Invariant guard rejects underflow, overshoot, and invalid writer-reader delta. */
    xf_audio_init(&s,1);assert(xf_audio_account_ok(&s));
    assert(xf_audio_begin(&s,4096,44100,32768,0,0));
    s.sources[0].published=4032;s.sources[0].consumed=4032;
    assert(xf_audio_account_ok(&s) && xf_audio_used(&s)==0);
    s.sources[0].consumed=4032+1024;assert(!xf_audio_account_ok(&s));
    s.sources[0].consumed=0;s.sources[0].published=5000;assert(!xf_audio_account_ok(&s));
    s.sources[0].published=4032;s.reader=2;assert(!xf_audio_account_ok(&s));
    puts("AUDIO PASS: 128 schedules, 3-source chaining, exact fades, late B hold, gain from sample zero, wrap/backpressure, pause, fenced cancellation");
}
