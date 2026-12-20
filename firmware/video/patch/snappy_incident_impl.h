#ifdef TRANSITION_TRACE
static uint32_t incident_word(uint32_t p,uint32_t off) {
    return xfade_guard_sdram_span_ok(p,off+4u,3u)?*(const volatile uint32_t *)(p+off):0u;
}
static void __attribute__((used,noinline)) incident_init(void) {
    g_incident_ready=0u;g_browse_sequence=0u;g_browse_request=0u;g_browse_active=0u;g_query_active=0u;g_browse_raw_pstr[0]=0u;g_browse_key_ptr=0u;g_browse_key_len=0u;
    for(uint32_t i=0u;i<BNI_SLOTS*BNI_WORDS;i++) ((uint32_t *)g_browse_incidents)[i]=0u;
    for(uint32_t i=0u;i<256u;i++) ((volatile uint32_t *)STALL_RAM)[i]=0u;
    for(uint32_t i=0u;i<12u;i++) ((volatile uint32_t *)g_stall_wait)[i]=0u;
    g_stall_command=0u;
    __asm__ volatile("":::"memory");g_incident_ready=1u;
}
static void incident_pstr(uint32_t *out,const uint16_t *s,uint32_t n,uint32_t cap) {
    for(uint32_t i=0u;i<cap;i++) {
        uint16_t ch=(i<n && xfade_guard_sdram_span_ok((uint32_t)s,(i+1u)*2u,1u))?s[i]:0u;
        if(i&1u) out[i>>1]|=(uint32_t)ch<<16; else out[i>>1]=ch;
    }
}
static void incident_extract_raw(uint8_t *tr) {
    const uint16_t *p=0;uint32_t n=0u;
    STOCK_TR_GET_ARTIST(tr,&p,&n);g_browse_raw_pstr[0]=0u;
    if(n>64u) n=64u;
    if(n && xfade_guard_sdram_span_ok((uint32_t)p,n*2u,1u)) {
        g_browse_raw_pstr[0]=(uint16_t)n;
        for(uint32_t i=0u;i<n;i++) g_browse_raw_pstr[i+1u]=p[i];
    }
}
static void incident_local_pstr(uint32_t *out,const uint16_t *s,uint32_t n) {
    for(uint32_t i=0u;i<64u;i++) {
        uint32_t ch=(i<n)?s[i]:0u;
        if(i&1u) out[i>>1]|=ch<<16;else out[i>>1]=ch;
    }
}
static void __attribute__((noinline)) browse_incident(uint32_t phase,uint32_t a,uint32_t b,uint32_t c,uint32_t d) {
    if(!ui_is_up() || !g_incident_ready || !g_browse_active || *(volatile uint8_t *)0x60000000u!=0x55u) return;
    uint32_t seq=++g_browse_sequence;
    uint32_t *w=g_browse_incidents[(seq-1u)&15u].w;
    w[0]=0u;__asm__ volatile("":::"memory");
    for(uint32_t i=1u;i<BNI_WORDS;i++) w[i]=0u;
    w[1]=1u;w[2]=seq;w[3]=g_browse_request;w[4]=phase;w[5]=USEC_TIMER;
    w[6]=a;w[7]=b;w[8]=c;w[9]=d;
    uint32_t tr=(uint32_t)g_popup_tr,td=incident_word(tr,0u),db=(uint32_t)get_np_db();
    w[10]=tr;w[11]=td;w[12]=db;w[13]=g_alb_db_load_gen;
    w[14]=g_track_filter;w[15]=g_popup_saved_filter;w[16]=g_saved_db_valid;
    w[17]=g_filter_u16_pstr[0];incident_local_pstr(w+64,g_filter_u16_pstr+1,w[17]);
    w[18]=g_browse_raw_pstr[0];incident_local_pstr(w+96,g_browse_raw_pstr+1,w[18]);w[44]=phase!=1u && w[18]!=0u;
    const uint32_t listoff[7]={0xc88u,0xc8cu,0xc90u,0xc60u,0xc64u,0xc68u,0xc6cu};
    for(uint32_t i=0u;i<3u;i++) w[20u+i]=incident_word(db,listoff[i]);
    w[23]=g_saved_db.c88;w[24]=g_saved_db.c8c;w[25]=g_saved_db.c90;
    for(uint32_t i=3u;i<7u;i++) w[23u+i]=incident_word(db,listoff[i]);
    w[30]=incident_word(db,4u);w[31]=incident_word(w[30],0xecu);
    w[32]=g_query_candidates;w[33]=g_query_stock_rejects;w[34]=g_query_key_rejects;w[35]=g_query_first_reject;
    uint32_t mmv=g_ui_snapshot_mmv;w[36]=mmv;w[37]=incident_word(mmv,0x24u);w[38]=incident_word(mmv,0x28u);
    uint32_t app=*(const volatile uint32_t *)0x1081da80u;
    w[39]=incident_word(app,0xe0u);w[40]=incident_word(w[39],4u);
    w[42]=incident_word(a,0u);w[43]=incident_word(a,0x1cu)&65535u;
    uint32_t entry=incident_word(tr,0x24u);
    if(entry && incident_word(entry,0x20u)==tr) { w[45]=incident_word(entry,0x10u);w[245]=1u; }w[46]=incident_word(db,0xc94u);
    uint32_t parent=w[37];
    for(uint32_t i=0u;i<16u && xfade_guard_sdram_span_ok(parent,0x20u,3u);i++) {
        w[48u+i]=parent;w[41]=i+1u;
        uint32_t vt=incident_word(parent,0u);
        /* Stock Handler::GetParent at vtable+1c, verified 24f720 body. */
        if(vt<0x00660000u || vt>0x006a0000u-0x20u || (vt&3u) ||
           *(const uint32_t *)(vt+0x1cu)!=0x0024f720u) { w[19]|=512u;break; }
        parent=incident_word(incident_word(parent,8u),4u);
    }
    if(parent) w[19]|=1u;
    for(uint32_t i=0u;i<6u;i++) {
        uint32_t p=db+0x28u+i*0x200u,n=0u;
        if(xfade_guard_sdram_span_ok(db,0xc28u,3u)) n=*(const uint16_t *)p;
        w[128u+i*18u]=n;incident_pstr(w+129u+i*18u,(const uint16_t *)(p+2u),n,32u);
        if(n>32u) w[19]|=2u<<i;
    }
    w[236]=incident_word(db,0xc28u);w[237]=incident_word(db,0xc2cu);w[238]=incident_word(db,0xc30u);
    w[241]=g_browse_key_ptr;w[242]=g_browse_key_len;w[243]=is_sdram_ptr((const void *)g_browse_key_ptr);
    w[251]=g_popup_origin.valid|(g_popup_origin.pending<<1);w[252]=g_popup_origin.menu;w[253]=g_popup_origin.list;w[254]=g_popup_origin.row;
    w[248]=g_popup_origin.entries;w[244]=g_popup_origin.count;
    w[249]=g_popup_origin.menu_id;
    w[47]=incident_word(g_popup_origin.mmv,0u);
    w[246]=incident_word(w[37],0u);w[247]=incident_word(w[38],0u);
    uint32_t row=incident_word(w[38],0xa8u),rv=incident_word(row,0u);w[250]=0xffffffffu;
    if(rv>=0x00660000u && rv<=0x006a0000u-0x13cu && !(rv&3u)) {
        if(*(const uint32_t *)(rv+0x138u)==0x00257278u) w[250]=incident_word(row,0xb0u);
        else if(*(const uint32_t *)(rv+0x138u)==0x002533fcu) w[250]=incident_word(row,0xa4u);
    }
    if(w[17]>64u) w[19]|=128u;
    if(w[18]>64u) w[19]|=256u;
    w[239]=incident_word(db,0xc34u);w[240]=incident_word(db,0xc38u);
    __asm__ volatile("":::"memory");w[255]=seq;__asm__ volatile("":::"memory");w[0]=0x424e4931u;
}
static void __attribute__((used,noinline)) browse_settled(void) {
    if(!ui_is_up() || !g_incident_ready || g_browse_active!=1u ||
       g_query_active || transition_trace.depth) return;
    ui_snapshot_capture();
    if(!g_ui_snapshot[25] && g_ui_snapshot[30]) {
        browse_incident(9u,0u,0u,0u,0u);g_browse_active=2u;
    }
}
static void incident_wait(uint32_t wait,uint32_t returning,uint32_t rc) {
    if(!ui_is_up() || !g_incident_ready) return;
    uint32_t core=(*(volatile uint8_t *)0x60000000u==0xaau)?1u:0u;
    volatile uint32_t *w=g_stall_wait[core];
    w[1]=wait;w[4u+returning]++;
    if(returning) { w[0]=0u;w[3]=USEC_TIMER; } else { w[0]=1u;w[2]=USEC_TIMER; }
    (void)rc;
}
/* Independent UI command, COP EOF, pre-USB push, readiness slots. No periodic timer overwrites.
 * Unknown scheduler/codec/DMA owner values remain explicitly unavailable (valid mask).
 */
/* Read-only counterpart of the descriptor gate: never publishes guard failures. */
static int incident_pcmq(uint32_t q,uint32_t *sb,uint32_t *n,uint32_t *ix) {
    if(!xfade_guard_sdram_span_ok(q,XFADE_PCMQ_EXTENT,3u)) return 0;
    uint32_t count=incident_word(q,28u),alloc=incident_word(q,52u);
    uint32_t i1=incident_word(q,4u),i4=incident_word(q,16u),base=incident_word(q,48u);
    if(!count || count>64u || alloc<count || alloc>64u || i1>=count || i4>=count ||
       !xfade_guard_sdram_span_ok(base,alloc*28u,3u)) return 0;
    *sb=base;*n=count;*ix=i4;return 1;
}
static void __attribute__((noinline)) stall_incident(uint32_t slot,uint32_t reason,uint32_t a,uint32_t b) {
    if(!ui_is_up() || !g_incident_ready || slot>=4u) return;
    volatile uint32_t *w=STALL_RAM[slot].w;
    /* First actual returned-zero command/readiness survives later teardown. */
    if((slot==0u || slot==3u) && w[0]==0x53544931u && w[6]==0u) return;
    uint32_t seq=w[2]+1u;
    w[0]=0u;__asm__ volatile("":::"memory");
    for(uint32_t i=3u;i<64u;i++) w[i]=0u;
    w[1]=1u;w[2]=seq;w[3]=reason;w[4]=USEC_TIMER;w[5]=a;w[6]=b;
    uint32_t np=*(const volatile uint32_t *)(NP_SINGLETON_ADDR|0x04000000u);
    w[7]=np;w[8]=incident_word(np,0x2cu);w[9]=0u;
    uint32_t entry=incident_word(w[8],0x24u);
    if(entry && incident_word(entry,0x20u)==w[8]) { w[9]=incident_word(entry,0x10u);w[39]=1u; }
    w[10]=incident_word(np,0x1cu);w[11]=g_alb_db_load_gen;w[12]=g_track_filter;
    w[13]=g_browse_request;w[14]=g_saved_db_valid;w[15]=incident_word(np,0x434u);
    uint32_t holder=incident_word(w[10],0xca0u),engine=incident_word(holder,4u);
    if(slot==1u) engine=a;
    w[16]=engine;w[17]=incident_word(engine,0x2778u);w[18]=incident_word(engine,0x2998u);w[19]=incident_word(engine,0x297cu);
    if(xfade_bss_ready()) {
        w[20]=g_xfade_track_gen;w[21]=g_xfade_play_gen;w[22]=g_xfade_stream.state;w[23]=g_xfade_stream.ring_filled;
        w[24]=g_xfade_diag.bounds_errors;w[25]=g_xfade_diag.runway_errors;w[26]=g_xfade_diag.next_ok;
    }
    uint32_t tq=incident_word(engine,0x2e5cu),q=incident_word(tq,0x5cu);
    w[27]=tq;w[28]=q;
    if(xfade_guard_sdram_span_ok(q,XFADE_PCMQ_EXTENT,3u)) {
        w[29]=incident_word(q,4u);w[30]=incident_word(q,16u);w[31]=incident_word(q,28u);w[32]=incident_word(q,48u);w[33]=incident_word(q,52u);w[34]=1u;
    }
    w[35]=g_stall_wait[0][4];w[36]=g_stall_wait[0][5];w[37]=g_stall_wait[0][1];
    w[38]=0u; /* Full scheduler/decoder wait and hardware DMA ownership unavailable. */
    for(uint32_t core=0u;core<2u;core++)
        for(uint32_t i=0u;i<4u;i++) w[40u+core*4u+i]=g_stall_wait[core][i];
    w[48]=*(const volatile uint8_t *)0x14937339u;
    w[56]=g_stall_wait[1][4];w[57]=g_stall_wait[1][5];w[59]=6u;
    uint32_t slots=0u,count=0u,index=0u;
    if(incident_pcmq(q,&slots,&count,&index)) {
        w[53]=slots;w[54]=count;w[55]=index;w[59]|=1u;
        for(uint32_t i=0u;i<count;i++) {
            uint32_t sl=slots+i*28u;uint8_t state=*(const volatile uint8_t *)(sl+16u);
            if(state==8u) { w[49]++;w[51]+=incident_word(sl,8u); }
            if(state==5u) { w[50]++;w[52]+=incident_word(sl,8u); }
        }
    }
    w[60]=g_stall_command;
    __asm__ volatile("":::"memory");w[63]=seq;__asm__ volatile("":::"memory");w[0]=0x53544931u;
}
static int __attribute__((naked)) call_stock_incident_nav(uint32_t requested) {
    __asm__ volatile("push {r4,r5,r6,lr}\n\tldr pc,=0x0013ce58\n\t.ltorg\n\t");
    (void)requested;
}
int hook_incident_nav(uint32_t requested) {
    if(!ui_is_up()) return call_stock_incident_nav(requested);
    browse_incident(10u,requested,0u,0u,0u);
    int r=call_stock_incident_nav(requested);
    /* Slide completion also reaches native focus outside the event-manager
     * dispatch wrapper. Restore the row at this actual lifecycle boundary. */
    browse_origin_restore();
    browse_incident(16u,requested,r,g_popup_origin.pending,0u);
    return r;
}
static void __attribute__((used,noinline)) incident_approval(uint32_t result,uint32_t owner,uint32_t requested) {
    browse_incident(11u,requested,owner,result,incident_word(owner,0u));
}
void __attribute__((naked)) hook_incident_approval(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\n\tmov r1,r4\n\tmov r2,r5\n\tbl incident_approval\n\tpop {r0-r3,ip,lr}\n\tcmp r0,#0\n\tldr pc,=0x0013cefc\n\t.ltorg\n\t");
}
static void __attribute__((used,noinline)) incident_reject(uint32_t site) {
    if(ui_is_up() && g_query_active && !g_query_first_reject) g_query_first_reject=site;
}
void __attribute__((naked)) hook_incident_reject1(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\n\tmrs r3,cpsr\n\tpush {r3,r4}\n\tmov r0,#1\n\tbl incident_reject\n\tpop {r3,r4}\n\tmsr cpsr_f,r3\n\tpop {r0-r3,ip,lr}\n\tstrb r6,[r4,#0x1c]\n\tldr pc,=0x0011442c\n\t.ltorg\n\t");
}
void __attribute__((naked)) hook_incident_reject2(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\n\tmrs r3,cpsr\n\tpush {r3,r4}\n\tmov r0,#2\n\tbl incident_reject\n\tpop {r3,r4}\n\tmsr cpsr_f,r3\n\tpop {r0-r3,ip,lr}\n\tstrb r6,[r4,#0x1c]\n\tldr pc,=0x001145bc\n\t.ltorg\n\t");
}
static void __attribute__((used,noinline)) incident_push(uint32_t app,uint32_t ctrl) {
    (void)app;
    uint32_t id=(incident_word(ctrl,0u)==NAV_SCREEN_VT)
        ? incident_word(ctrl,0x24u) : (incident_word(ctrl,0x7cu)&65535u);
    if(id==0x4046u || id==0x643bu) stall_incident(2u,1u,ctrl,id);
    browse_incident(12u,ctrl,id,0u,0u);
}
void __attribute__((naked)) hook_incident_push(void) {
    __asm__ volatile("push {r0-r3,ip,lr}\n\tbl incident_push\n\tpop {r0-r3,ip,lr}\n\tpush {r4,lr}\n\tldr pc,=0x001f8d68\n\t.ltorg\n\t");
}
int hook_incident_readiness(uint8_t *np) {
    int r=((int (*)(uint8_t *))0x001e798cu)(np);
    stall_incident(3u,4u,(uint32_t)np,r);return r;
}
#endif
