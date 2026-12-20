/* Local mode, view_id and armed. Keep this block in its original scope
 * in flag-off builds for byte-identical release code generation. */
uint32_t mode = 255u, view_id = 0u, armed = 255u;
uint8_t *mgr = STOCK_GET_ROOT_WIN();
const uint8_t *np = *(uint8_t *volatile *)0x1041e7b4u;
if (mgr != (uint8_t *)0 && np != (const uint8_t *)0) {
    const uint8_t *focus = *(uint8_t *volatile *)(mgr + 0x24u);
    armed = *(const volatile uint8_t *)(np + 0x1908u);
    if (focus != (const uint8_t *)0 &&
        *(const volatile uint16_t *)(focus + 0x1cu) == 0xff3eu &&
        !g_dev_ctl.pending && g_dev_ctl.cur_screen_id == 0xff3eu) {
        uint32_t vt = *(const uint32_t *)mgr;
        typedef uint8_t *(*fn_find_overlay_t)(uint8_t *, uint32_t);
        fn_find_overlay_t find = (fn_find_overlay_t)
            ((vt + (uint32_t)*(const int32_t *)(vt + 0x9cu)) & ~3u);
        const uint16_t ids[4] = {0x2634u, 0x2639u, 0x263au, 0x2637u};
        uint32_t count = 0u, candidate = 255u;
        for (uint32_t i = 0u; i < 4u; i++) {
            const uint8_t *view = find(mgr, ids[i]);
            if (view != (const uint8_t *)0 &&
                *(const volatile uint16_t *)(view + 0x1cu) == ids[i] &&
                *(const uint8_t *volatile *)(view + 0x10u) == focus &&
                (*(const volatile uint32_t *)(view + 0x20u) & 0x1800u) == 0x0800u) {
                count++;
                candidate = i;
                view_id = ids[i];
            }
        }
        if (count == 1u && (candidate != 1u || armed == 1u))
            mode = candidate;
        if (count != 1u) view_id = 0u;
    }
}
