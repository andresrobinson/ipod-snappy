/* UI callbacks publish a bounded observation, never a general memory reader.
 * K/Y latches only that published cache: no UI objects, framebuffer, stock
 * calls, allocation, I/O, interrupt masks, waits or UI/playback writes in the
 * diagnostic path. The host serializes complete acquisitions. */
#ifdef TRANSITION_TRACE
#define UI_SNAPSHOT_WORDS 52u
static uint32_t g_ui_snapshot[UI_SNAPSHOT_WORDS];
static uint32_t g_ui_snapshot_cache[2][UI_SNAPSHOT_WORDS];
static uint32_t g_ui_snapshot_latched[UI_SNAPSHOT_WORDS];
/* Two independent UI callback witnesses, read only on a failure. Each row:
 * stage, enter time, return time, entries, returns, arg0, arg1, last stage time.
 * This is observation only; no timeout, recovery or watchdog is attached. */
static volatile uint32_t g_ui_callback_state[2][8];
static volatile uint32_t g_ui_snapshot_epoch;
static uint32_t g_ui_snapshot_last_publish;
static volatile uint8_t SNAPPY_INIT_ZERO g_ui_snapshot_cache_ready;
static void __attribute__((noinline)) ui_snapshot_init(void) {
#ifdef STAR_TIMING_DIAGNOSTIC
    for(uint32_t i=0;i<34u*320u;i++) ((volatile uint16_t *)st_present)[i]=0xffffu;
    st_seq=st_wraps=st_title_hash=st_ref_valid=st_ref_rating=st_ref_track=0u;
    for(uint32_t i=0;i<ST_SLOTS;i++) for(uint32_t j=0;j<ST_WORDS;j++) st_records[i][j]=0u;
#endif
#ifdef STAR_PAINT_DIAGNOSTIC
    for(uint32_t i=0;i<STAR_DIAG_WORDS;i++) star_diag[i]=star_diag_cache[i]=star_diag_latched[i]=0u;
    for(uint32_t i=0;i<STAR_PIXEL_HALVES;i++) star_pixels_cache[i]=star_pixels_latched[i]=0u;
#endif
    g_ui_snapshot_epoch=0u;
    g_ui_snapshot_last_publish=USEC_TIMER-100000u;
    for(uint32_t i=0u;i<UI_SNAPSHOT_WORDS;i++) {
        g_ui_snapshot[i]=0u;g_ui_snapshot_cache[0][i]=0u;
        g_ui_snapshot_cache[1][i]=0u;g_ui_snapshot_latched[i]=0u;
    }
    for(uint32_t i=0u;i<16u;i++) ((volatile uint32_t *)g_ui_callback_state)[i]=0u;
    __asm__ volatile("":::"memory");
    g_ui_snapshot_cache_ready=1u;
}
static void ui_callback_enter(uint32_t scope,uint32_t a,uint32_t b) {
    volatile uint32_t *s=g_ui_callback_state[scope];
    s[1]=USEC_TIMER;s[5]=a;s[6]=b;s[3]++;s[7]=s[1];s[0]=1u;
}
static void ui_callback_stage(uint32_t scope,uint32_t stage) {
    g_ui_callback_state[scope][7]=USEC_TIMER;
    g_ui_callback_state[scope][0]=stage;
}
static void ui_callback_return(uint32_t scope) {
    volatile uint32_t *s=g_ui_callback_state[scope];
    s[2]=USEC_TIMER;s[4]++;s[7]=s[2];s[0]=0u;
}
static uint32_t ui_snap_word(uint32_t p,uint32_t off) {
    return xfade_guard_sdram_span_ok(p,off+4u,3u)
        ? *(const volatile uint32_t *)(p+off) : 0u;
}
static uint32_t ui_snap_id(uint32_t p) { return ui_snap_word(p,0x1cu)&65535u; }
static uint32_t ui_snap_visible(uint32_t p) {
    return (ui_snap_word(p,0x20u)&0x1800u)==0x800u;
}
static uint32_t ui_snap_child(uint32_t p,uint32_t id) {
    uint32_t count=ui_snap_word(p,0x7cu),arr=ui_snap_word(p,0x80u);
    if(count>16u || !xfade_guard_sdram_span_ok(arr,count*4u,3u)) return 0u;
    for(uint32_t i=0u;i<count;i++) {
        uint32_t c=ui_snap_word(arr,i*4u);
        if(ui_snap_word(c,0x10u)==p && ui_snap_id(c)==id) return c;
    }
    return 0u;
}
static uint32_t ui_snap_hash(uint32_t x,uint32_t y,uint32_t w,uint32_t h,uint32_t step) {
    uint32_t hash=2166136261u;
    const volatile uint16_t *fb=(const volatile uint16_t *)LCD_FB_ADDR;
    for(uint32_t dy=0u;dy<h;dy+=step)
        for(uint32_t dx=0u;dx<w;dx+=step)
            hash=(hash^fb[(y+dy)*LCD_WIDTH+x+dx])*16777619u;
    return hash;
}
static void __attribute__((noinline)) ui_snapshot_capture(void) {
    if(!ui_is_up()) return;
#ifdef STAR_PAINT_DIAGNOSTIC
    uint32_t rr=(uint32_t)g_np_view_5fce;
    uint32_t nn=ui_snap_child(rr,0x63b2u);
    uint32_t middle=ui_snap_child(nn,0xfea9u);
    uint32_t branch=ui_snap_child(middle,0x63bau);
    uint32_t geometry[]={ui_snap_child(branch,0xfe9cu),ui_snap_child(branch,0x63bdu),
        ui_snap_child(ui_snap_child(nn,0xfea8u),0x5fddu),ui_snap_child(nn,0x63c3u)};
    for(uint32_t j=0;j<4u;j++) {
        star_diag[106+j*5u]=geometry[j];
        for(uint32_t i=0;i<4u;i++) star_diag[107+j*5u+i]=ui_snap_word(geometry[j],0x58u+i*4u);
    }
    const volatile uint16_t *capture_fb=(const volatile uint16_t *)LCD_FB_ADDR;
    for(uint32_t y=0;y<13u;y++) for(uint32_t x=0;x<77u;x++)
        star_pixels_cache[y*77u+x]=capture_fb[(125u+y)*320u+163u+x];
    for(uint32_t x=0;x<320u;x++) {
        star_pixels_cache[1001u+x]=capture_fb[41u*320u+x];
        star_pixels_cache[1321u+x]=capture_fb[176u*320u+x];
    }
    for(uint32_t i=0;i<STAR_DIAG_WORDS;i++) star_diag_cache[i]=star_diag[i];
#endif
    uint32_t *s=g_ui_snapshot;
    uint32_t seq=USEC_TIMER;
    for(uint32_t i=0u;i<UI_SNAPSHOT_WORDS;i++) s[i]=0u;
    s[0]=0x55493039u;s[1]=3u;s[2]=seq;s[3]=USEC_TIMER;
    s[12]=0xffffffffu;s[13]=0xffffffffu;s[14]=0xffffffffu;
    uint32_t mmv=g_ui_snapshot_mmv;
    uint32_t focus=ui_snap_word(mmv,0x24u), menu=ui_snap_word(mmv,0x28u);
    s[4]=mmv;s[5]=focus;s[6]=ui_snap_id(focus);s[7]=menu;
    s[8]=ui_snap_word(focus,0u);
    uint32_t app=*(const volatile uint32_t *)0x1081da80u;
    uint32_t stack=ui_snap_word(app,0xe0u);
    /* Stock ScreenStack::Top @13c298 is exactly ldr r0,[r0,#4]. */
    if(ui_snap_word(stack,0u)==0x006670b4u) s[9]=ui_snap_word(stack,4u);
    s[10]=ui_snap_word(s[9],0u);s[11]=ui_snap_id(menu);
    /* Decode only validated stock MenuScreen and List row getters. Unknown
     * classes remain explicitly unknown; never invoke a virtual getter. */
    if(s[10]==STOCK_MENU_SCR_VT || s[10]==(uint32_t)g_popup_vtable) s[13]=ui_snap_word(s[9],0x78u)&65535u;
    /* Main's fixed title-bar path. StringView +0x24 is the retained
     * resource text ID; dynamic text is explicitly represented by zero.
     * Never search arbitrary descendants or invoke a text resolver. */
    static const uint16_t path[]={0xfeecu,0xfeebu,0x5e05u,0x5fbau,0xfee3u,0x5fbcu};
    uint32_t title=ui_snap_word(mmv,0x18u);
    for(uint32_t i=0u;i<6u && title;i++) title=ui_snap_child(title,path[i]);
    if(ui_snap_word(title,0x18u)==0x53747220u && ui_snap_word(title,0u)==0x00677920u)
        s[13]=ui_snap_word(title,0x24u);
    uint32_t row=ui_snap_word(menu,0xa8u), vt=ui_snap_word(row,0u);
    if(vt>=0x00660000u && vt<=0x006a0000u-0x13cu && !(vt&3u) &&
       *(const uint32_t *)(vt+0x138u)==0x00257278u)
        s[12]=ui_snap_word(row,0xb0u);
    else if(vt>=0x00660000u && vt<=0x006a0000u-0x13cu && !(vt&3u) &&
       *(const uint32_t *)(vt+0x138u)==0x002533fcu)
        s[12]=ui_snap_word(row,0xa4u);
    uint32_t root=(uint32_t)g_np_view_5fce, scrub=(uint32_t)g_np_view_63c4;
    uint32_t p=focus, in_np=0u;
    for(uint32_t i=0u;i<8u && xfade_guard_sdram_span_ok(p,0x84u,3u);i++) {
        uint32_t id=ui_snap_id(p);
        if(p==root && id==NP_CONTAINER_VID && ui_snap_visible(p)) in_np=1u;
        if(id==POPUP_MENU_VIEW_ID || id==0x5f73u) s[15]|=1u;
        p=ui_snap_word(p,0x10u);
    }
    uint32_t count=ui_snap_word(root,0x7cu), children=ui_snap_word(root,0x80u), bodies=0u;
    if(count<=8u && xfade_guard_sdram_span_ok(children,count*4u,3u))
        for(uint32_t i=0u;i<count;i++) {
            uint32_t child=ui_snap_word(children,i*4u);
            if(ui_snap_word(child,0x10u)!=root) continue;
            uint32_t id=ui_snap_id(child);
            if(id==0x63b2u) bodies|=1u|(ui_snap_visible(child)?4u:0u);
            if(id==0x63b3u) bodies|=2u|(ui_snap_visible(child)?8u:0u);
        }
    s[16]=bodies;s[17]=ui_snap_visible(scrub);s[18]=g.np_canvas_ready;
    if(g_np_popup_pending) s[15]|=2u;
    s[19]=g_star_drawn;s[20]=(STAR_X0<<16)|STAR_Y0;
    s[21]=(STAR_ROW_W<<16)|STAR_H;
    s[22]=(*(const volatile uint32_t *)0x6000d024u>>3)&1u;
    s[23]=ui_snap_hash(STAR_X0,STAR_Y0,STAR_ROW_W,STAR_H,1u);
    s[24]=ui_snap_hash(0u,0u,320u,24u,4u);
    s[25]=ui_snap_word(ui_snap_word(mmv,0x108u),0xb0u)&255u;
    s[26]=transition_trace.depth;
    const volatile uint16_t *fb=(const volatile uint16_t *)LCD_FB_ADDR;
    for(uint32_t star=0u;star<5u;star++)
        for(uint32_t y=0u;y<STAR_H;y++)
            for(uint32_t x=0u;x<STAR_W;x++) {
                uint16_t expected=k_star_pal[k_star_13x13[y][x]];
                if(expected==0xffffu) continue;
                s[33]++;
                if(fb[(STAR_Y0+y)*LCD_WIDTH+STAR_X0+star*STAR_PITCH+x]==expected) s[32]++;
            }
    s[34]=0xffffffffu;
    if(s[10]==NAV_SCREEN_VT) s[34]=ui_snap_word(s[9],0x24u);
    else if(s[10]==STOCK_MENU_SCR_VT || s[10]==(uint32_t)g_popup_vtable)
        s[34]=ui_snap_word(s[9],0x7cu)&65535u;
    s[35]=UI_SNAPSHOT_WORDS*4u;
    uint32_t normal=ui_snap_child(root,0x63b2u);
    uint32_t panes=ui_snap_child(normal,0xfea8u);
    static const uint16_t pane_ids[]={0x5fddu,0x5fe0u,0x5fe1u,0x5fe3u,0x5fe4u,0x5fe5u,0x5fe7u};
    for(uint32_t i=0u;i<7u;i++) {
        uint32_t pane=ui_snap_child(panes,pane_ids[i]);
        s[36u+i]=ui_snap_word(pane,0x20u);
    }
    uint32_t progress=ui_snap_child(ui_snap_child(panes,0x5fddu),0x63c2u);
    s[43]=progress;s[44]=ui_snap_word(progress,0u);s[45]=ui_snap_word(progress,0x20u);
    s[46]=ui_snap_word(progress,0x78u);s[47]=ui_snap_word(progress,0x7cu);
    s[48]=ui_snap_word(progress,0x80u);s[49]=ui_snap_word(progress,0x84u);
    s[50]=ui_snap_word(progress,0x88u);s[51]=ui_snap_word(progress,0x8cu);
    /* Resource-qualified pane ownership: 5fdd is the filled progress
     * pane, 5fe3 is the seek/diamond pane. 63c4 is a native rating/control widget, and remains
     * hidden in both normal and scrub. Multiple visible panes are a slide,
     * never admission for another Select. Descendant flags under a hidden
     * normal body do not override positive full-art body ownership. */
    s[14]=0xffffffffu;s[17]=0u;
    if(in_np && bodies==7u) {
        uint32_t visible=0u, selected=0xffffffffu;
        for(uint32_t i=0u;i<7u;i++)
            if((s[36u+i]&0x1800u)==0x800u) {visible++;selected=i;}
        if(visible==1u && selected==0u) s[14]=1u;
        if(visible==1u && selected==3u) {s[14]=2u;s[17]=1u;}
        if(visible==1u && selected==4u) s[15]|=16u; /* blocked native pane: never Select */
        if(visible==1u && selected==5u) s[15]|=32u; /* blocked native pane: never Select */
        if(visible==1u && (selected==1u || selected==2u || selected==6u)) s[15]|=64u;
    }
    if(in_np && bodies==11u) s[14]=3u;
    if(s[12]!=0xffffffffu) {
        uint32_t ds=ui_snap_word(menu,0xa4u);
        if((ui_snap_word(ds,0x20u)&255u) || (ui_snap_word(ds,0x2cu)&65535u)) s[15]|=4u;
        if(ui_snap_word(menu,0xc8u)&1u) s[15]|=8u;
    }
    s[27]=USEC_TIMER;s[28]=ui_snap_word(mmv,0x24u);s[29]=ui_snap_word(mmv,0x28u);
    /* Stable anchors are necessary, not proof against an ABA paint. Host
     * checks consecutive settled samples and checksums before navigation. */
    s[30]=(focus && focus==s[28] && menu==s[29] && !s[25] && !s[26]);

    s[31]=seq;
}
static void __attribute__((noinline)) ui_snapshot_publish(void) {
    if(!ui_is_up() || !g_ui_snapshot_cache_ready ||
       *(volatile uint8_t *)0x60000000u!=0x55u) return;
    uint32_t cpsr;__asm__ volatile("mrs %0,cpsr":"=r"(cpsr));
    if(cpsr&0xc0u) return;
    uint32_t now=USEC_TIMER;
    if((uint32_t)(now-g_ui_snapshot_last_publish)<100000u) return;
    g_ui_snapshot_last_publish=now;
    ui_snapshot_capture();
    uint32_t next=g_ui_snapshot_epoch+1u;
    for(uint32_t i=0u;i<UI_SNAPSHOT_WORDS;i++)
        g_ui_snapshot_cache[next&1u][i]=g_ui_snapshot[i];
    __asm__ volatile("":::"memory");
    g_ui_snapshot_epoch=next;
    browse_settled();
}
static void __attribute__((noinline)) ui_snapshot_latch(void) {
    if(!g_ui_snapshot_cache_ready) {
        g_ui_snapshot_latched[0]=0u;g_ui_snapshot_latched[1]=0u;
        return;
    }
    for(uint32_t attempt=0u;attempt<2u;attempt++) {
        uint32_t epoch=g_ui_snapshot_epoch;
        for(uint32_t i=0u;i<UI_SNAPSHOT_WORDS;i++)
            g_ui_snapshot_latched[i]=g_ui_snapshot_cache[epoch&1u][i];
        __asm__ volatile("":::"memory");
        if(epoch==g_ui_snapshot_epoch) {
            /* Backlight timeout need not repaint a stationary menu. This
             * single read-only GPIO register is safe in the SCSI context. */
            g_ui_snapshot_latched[22]=(*(const volatile uint32_t *)0x6000d024u>>3)&1u;
            return;
        }
    }
    /* A reader never spins or admits a torn publication. */
    g_ui_snapshot_latched[0]=0u;
    g_ui_snapshot_latched[1]=0u;
}
static uint16_t ui_snapshot_half(uint32_t off) {
    if(off==0u) ui_snapshot_latch();
    return (uint16_t)(g_ui_snapshot_latched[off>>1]>>((off&1u)*16u));
}
/* Compact primary screen witness: identical latched state, 25 autosense
 * halfwords rather than 104. The detailed schema remains available above. */
#define UI_SNAPSHOT_COMPACT_HALVES 25u
static uint16_t ui_snapshot_compact_half(uint32_t off) {
    if(off==0u) ui_snapshot_latch();
    const uint32_t *s=g_ui_snapshot_latched;
    switch(off) {
    case 0: return s[0]==0x55493039u && s[1]==3u ? 0x5549u : 65535u;
    case 1: return (uint16_t)s[1];
    case 2: return (uint16_t)s[2];
    case 3: return (uint16_t)(s[2]>>16);
    case 4: return (uint16_t)s[6];
    case 5: return (uint16_t)s[11];
    case 6: return s[12]<65535u ? (uint16_t)s[12] : 65535u;
    case 7: return s[13]<65535u ? (uint16_t)s[13] : 65535u;
    case 8: return (uint16_t)((s[14]&255u) | (s[22]<<8) | (s[19]<<9) |
        (s[30]<<10) | ((s[18]==255u)<<11) | ((s[25]!=0u)<<12) | ((s[26]!=0u)<<13));
    case 9: return (uint16_t)s[15];
    case 10: return (uint16_t)s[16];
    case 11: return (uint16_t)s[17];
    case 12: return (uint16_t)(((s[20]>>8)&0xff00u)|(s[20]&255u));
    case 13: return (uint16_t)(((s[21]>>8)&0xff00u)|(s[21]&255u));
    case 14: return (uint16_t)s[23];
    case 15: return (uint16_t)(s[23]>>16);
    case 16: return (uint16_t)s[24];
    case 17: return (uint16_t)(s[24]>>16);
    case 18: return (uint16_t)s[32];
    case 19: return (uint16_t)s[33];
    case 20: return (uint16_t)s[34];
    case 21: return (uint16_t)(s[34]>>16);
    case 22: {uint32_t dt=s[27]-s[3];return dt<65535u ? (uint16_t)dt : 65535u;}
    case 23: return (uint16_t)s[31];
    case 24: return (uint16_t)(s[31]>>16);
    default: return 65535u;
    }
}
#endif
