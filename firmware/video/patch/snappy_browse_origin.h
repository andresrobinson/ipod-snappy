/* A one-album auto-skip reuses the stock Songs list and resets its selection.
 * Restore the source row once, after stock has shown the restored source model.
 * This runs only at the existing UI dispatch return, never in LCD/USB/audio.
 */
#ifdef PATCH_HOLDSELECT
static uint32_t browse_origin_generation(void) {
#ifdef PATCH_ALBUMS_CACHE
    return g_alb_db_load_gen;
#else
    return 0u;
#endif
}
static void browse_origin_capture(void *mmv) {
    g_popup_origin.valid=0u;g_popup_origin.pending=0u;
    uint8_t *db=get_np_db();
    if(!is_sdram_span(mmv,0x2cu) || !is_sdram_span(db,0xc94u) ||
       *(const uint32_t *)(db+0xc34u)!=4u) return;
    uint8_t *menu=*(uint8_t **)((uint8_t *)mmv+0x28u);
    if(!is_sdram_span(menu,0x24u)) return;
    uint8_t *list=((uint8_t *(*)(void *,uint32_t))0x00222dd0u)(menu,0x1700u);
    if(!is_sdram_span(list,0x24u)) return;
    int row=(*(int (***)(void *))mmv)[MMV_VT_GET_SEL_ROW](mmv);
    uint32_t entries=*(const uint32_t *)(db+0xc88u),count=*(const uint32_t *)(db+0xc90u);
    if(count>0x3fffffffu || row<0 || (uint32_t)row>=count || !is_sdram_span((void *)entries,count*4u)) return;
    g_popup_origin.mmv=(uint32_t)mmv;
    g_popup_origin.menu_id=*(const uint16_t *)(menu+0x1cu);
    g_popup_origin.menu=(uint32_t)menu;g_popup_origin.list=(uint32_t)list;
    g_popup_origin.db=(uint32_t)db;g_popup_origin.generation=browse_origin_generation();
    g_popup_origin.entries=entries;g_popup_origin.count=count;g_popup_origin.row=(uint32_t)row;
    g_popup_origin.valid=1u;
}
/* Popup construction can rebuild the source array. Bind row restoration to
 * the exact array that the navigation transaction now owns, not its precursor. */
static void __attribute__((used,noinline)) browse_origin_bind_snapshot(void) {
    if(!g_popup_origin.valid) return;
    if(!g_saved_db_valid || (uint32_t)get_np_db()!=g_popup_origin.db ||
       g_popup_origin.generation!=browse_origin_generation()) {
        g_popup_origin.valid=0u;g_popup_origin.pending=0u;return;
    }
    uint32_t old=g_popup_origin.entries;
    g_popup_origin.entries=g_saved_db.c88;g_popup_origin.count=g_saved_db.c90;
    browse_incident(14u,old,g_popup_origin.entries,g_popup_origin.count,g_popup_origin.generation);
}
static void __attribute__((used,noinline)) browse_origin_restore(void) {
    if(!ui_is_up() || !g_popup_origin.pending) return;
    uint8_t *db=get_np_db();
    if(g_popup_origin.generation!=browse_origin_generation() || (uint32_t)db!=g_popup_origin.db) {
        g_popup_origin.pending=0u;g_popup_origin.valid=0u;return;
    }
    /* The registry lookup is context-sensitive outside native dispatch.
     * Retain the observed owning MMV instead of resolving a different context. */
    uint8_t *mmv=(uint8_t *)g_popup_origin.mmv;
    if(!is_sdram_span(mmv,0x2cu)) return;
    uint32_t mmv_vt=*(const uint32_t *)mmv;
    /* Stock has base and derived MMV tables sharing this exact interface. */
    if(mmv_vt<0x00660000u || mmv_vt>0x006a0000u-0x164u || (mmv_vt&3u) ||
       *(const uint32_t *)(mmv_vt+0x160u)!=0x0019ec7cu) return;
    uint8_t *menu=*(uint8_t **)(mmv+0x28u);
    if(!is_sdram_span(menu,0x24u) || *(const uint16_t *)(menu+0x1cu)!=g_popup_origin.menu_id ||
       g_track_filter!=g_popup_saved_filter) return;
    /* Current native list/model identity and source array must all match. */
    uint32_t row=g_popup_origin.row;
    if(!is_sdram_span(db,0xc94u) || *(const uint32_t *)(db+0xc88u)!=g_popup_origin.entries ||
       *(const uint32_t *)(db+0xc90u)!=g_popup_origin.count || row>=g_popup_origin.count) return;
    if(*(const uint32_t *)(db+0xc34u)!=4u) return;
    /* Native single-album navigation may recreate the source widget. Rebind
     * only inside the restored source's logical view and exact DB array. */
    uint8_t *list=((uint8_t *(*)(void *,uint32_t))0x00222dd0u)(menu,0x1700u);
    if(!is_sdram_span(list,0xbcu) || *(const uint32_t *)(list+0xb4u)!=0u) return;
    uint32_t vt=*(const uint32_t *)list;
    if(vt<0x00660000u || vt>0x006a0000u-0x160u || (vt&3u)) return;
    uint32_t setter=*(const uint32_t *)(vt+0x15cu);
    if(setter!=0x0023958cu || *(const uint32_t *)(vt+0x130u)!=0x002395c8u) return;
    g_popup_origin.pending=0u;g_popup_origin.valid=0u;
    browse_origin_select(list,(int)row);
    browse_incident(13u,(uint32_t)list,row,(uint32_t)db,g_popup_origin.entries);
}
#endif
