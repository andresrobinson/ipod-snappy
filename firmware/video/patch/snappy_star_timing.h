/* DIAGNOSTIC ONLY. UI is the sole producer; USB reads fixed committed slots.
 * No display, input, allocation or dirty APIs are called by this recorder. */
#if defined(STAR_TIMING_DIAGNOSTIC) && !defined(TRANSITION_TRACE)
#error STAR_TIMING_DIAGNOSTIC_requires_TRANSITION_TRACE_initialization_and_paged_reader
#endif
#ifdef STAR_TIMING_DIAGNOSTIC
#define ST_SLOTS 1024u
#define ST_WORDS 7u
static volatile uint32_t st_records[ST_SLOTS][ST_WORDS];
static uint32_t st_seq, st_wraps, st_title_hash;
static uint16_t st_count[21u*67u];
/* Submitted strip state: update only pixels owned by each stock rectangle.
 * Paints outside the rectangle cannot erase/create a presented witness. */
static uint16_t st_present[34u*320u];
static uint32_t st_ref_valid, st_ref_rating, st_ref_track;
static uint32_t st_latched[ST_WORDS];
static void st_reference(const uint16_t *p,uint32_t stride,int32_t ox,int32_t oy,
                         const int32_t *bounds,uint32_t rating,uint32_t track) {
    if(144+oy<0 || 165+oy>bounds[2] || 163+ox<0 || 230+ox>bounds[3]) return;
    uint32_t ink=0u;
    for(uint32_t y=0;y<21u;y++) for(uint32_t x=0;x<67u;x++) {
        uint16_t v=p[(144+y+oy)*stride+163+x+ox];
        st_count[y*67u+x]=v;ink+=v!=0xffffu;
    }
    st_ref_rating=rating;st_ref_track=track;st_ref_valid=ink;
}
/* Exact independent N-of-M template, with clipped visible glyph witnesses.
 * Matching white space alone is never evidence of body presence. */
static void __attribute__((noinline,used)) st_probe(const volatile uint16_t *stars,const volatile uint16_t *count,int32_t shift,uint32_t *r) {
    uint32_t ink=0u,bad=0u,expected=0u,matched=0u,other=0u;
    for(uint32_t y=0;y<21u;y++) for(uint32_t x=0;x<67u;x++) {
        int32_t dx=163+(int32_t)x+shift;
        if(dx<0 || dx>=320) continue;
        uint16_t v=st_count[y*67u+x];
        ink+=v!=0xffffu;bad+=count[y*320u+dx]!=v;
    }
    for(uint32_t y=0;y<13u;y++) for(uint32_t x=0;x<77u;x++) {
        int32_t dx=163+(int32_t)x+shift;
        if(dx<0 || dx>=320) continue;
        uint32_t sx=x%16u;
        uint16_t v=k_star_pal[sx<13u?k_star_13x13[y][sx]:0u];
        uint16_t actual=stars[y*320u+dx];
        if(v!=0xffffu) {expected++;matched+=actual==v;}
        else other+=actual!=0xffffu;
    }
    r[0]=ink;r[1]=bad;r[2]=expected;r[3]=matched;r[4]=other;
}
static void __attribute__((noinline)) st_submit(const int32_t *rect,int c) {
    uint32_t now=USEC_TIMER;
    const volatile uint16_t *fb=(const volatile uint16_t *)LCD_FB_ADDR;
    for(uint32_t y=0;y<34u;y++) {
        int32_t sy=(int32_t)y+(y<13u?125:131);
        if(sy<rect[0] || sy>=rect[2]) continue;
        int32_t left=rect[1]>0?rect[1]:0,right=rect[3]<320?rect[3]:320;
        for(int32_t x=left;x<right;x++) st_present[y*320u+x]=fb[sy*320u+x];
    }
    uint32_t seq=++st_seq,slot=(seq-1u)%ST_SLOTS;
    volatile uint32_t *r=st_records[slot];r[0]=0u;
    r[1]=now;
    r[2]=((uint32_t)rect[0]&65535u)|((uint32_t)rect[1]<<16);
    r[3]=((uint32_t)rect[2]&65535u)|((uint32_t)rect[3]<<16);
    uint32_t representable=1u;
    for(uint32_t i=0;i<4u;i++) if(rect[i]<-32768 || rect[i]>32767) representable=0u;
    (void)c;
    uint8_t *mmv=(uint8_t *)g_ui_snapshot_mmv;
    uint8_t *slide=is_sdram_span(mmv,0x10cu)?*(uint8_t **)(mmv+0x108u):0;
    uint32_t active=is_sdram_span(slide,0x228u)?slide[0xb0u]:0u;
    if(rect[0]<=58 && rect[1]<=163 && rect[2]>=81 && rect[3]>=310) {
        uint32_t hash=2166136261u;
        for(uint32_t y=58;y<81u;y++) for(uint32_t x=163;x<310u;x++)
            hash=(hash^fb[y*320u+x])*16777619u;
        st_title_hash=hash&0xffffffu;
    }
    r[4]=((st_ref_rating&255u)<<18)|((active&1u)<<26)|(representable<<27);
    r[5]=st_ref_valid?0x40000000u:0u;

    int32_t shifts[2]={0,320};
    if(active) {shifts[0]=*(int32_t *)(slide+0x1c8u);shifts[1]=*(int32_t *)(slide+0x21cu);}
    for(uint32_t k=0;k<2u;k++) {
        uint32_t p[5];
        for(uint32_t j=0;j<5u;j++) ((volatile uint32_t *)p)[j]=0u;
        if(st_ref_valid && shifts[k]>=-320 && shifts[k]<=320)
            st_probe(st_present,st_present+13u*320u,shifts[k],p);
        uint32_t offset=shifts[k]>=-320 && shifts[k]<=320?(uint32_t)(shifts[k]+320):1023u;
        r[5]|=offset<<(k*10u);
        r[4]|=(p[2]&511u)<<(k*9u);
        uint32_t flags=(p[0]!=0u)|((p[1]==0u)<<1)|
            ((p[2]!=0u && p[2]==p[3] && p[4]==0u)<<2)|((p[3]!=0u)<<3);
        r[5]|=flags<<(20u+k*4u);
        r[5]|=(p[4]!=0u)<<(28u+k);
    }
    if(seq>ST_SLOTS) st_wraps++;
    r[6]=(st_title_hash&65535u)|((st_wraps&65535u)<<16);
    if(st_wraps>65535u) r[5]|=0x80000000u;
    __asm__ volatile("":::"memory");r[0]=seq;
}
/* Each slot starts at c000+slot*14 halfwords; first half latches exactly one
 * record. Re-read sequence afterward to reject replacement during acquisition.
 * Header b300: magic, version, latest sequence, wraps, capacity, record words. Version2 packs booleans/counts to sustain the zero-data link. */
static uint16_t __attribute__((noinline,used)) st_half(uint32_t off) {
    uint32_t value=0u;
    if(off>=0xb300u && off<0xb30cu) {
        uint32_t h[]={0x53543138u,2u,st_seq,st_wraps,ST_SLOTS,ST_WORDS};
        uint32_t n=off-0xb300u;value=h[n>>1];return (uint16_t)(value>>((n&1u)*16u));
    }
    if(off>=0xc000u && off<0xc000u+ST_SLOTS*ST_WORDS*2u) {
        uint32_t n=off-0xc000u,slot=udiv32(n,ST_WORDS*2u),h=n-slot*(ST_WORDS*2u);
        if(!h) for(uint32_t i=0;i<ST_WORDS;i++) st_latched[i]=st_records[slot][i];
        value=st_latched[h>>1];return (uint16_t)(value>>((h&1u)*16u));
    }
    return 0xffffu;
}
#endif
