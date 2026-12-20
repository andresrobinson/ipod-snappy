/* TEST-only next-boot export through the stock Preferences file API.
 * The host creates iPod_Control\\Snappy; never write partitions directly. */
static uint32_t settings_export_state;
static void __attribute__((noinline)) settings_trace_boot_init(void) {
    if (!ui_is_up()) return;
    settings_export_state = 0u;
}

static void __attribute__((noinline)) settings_trace_save_boot(void) {
    if (!ui_is_up()) return;
    if (*(const volatile uint8_t *)0x60000000u != 0x55u) return;
    uint32_t ps;
    __asm__ volatile("mrs %0, cpsr":"=r"(ps));
    /* Stock UI may keep FIQ masked. Filesystem scheduling requires IRQs;
     * exclude exception modes as well as an IRQ-masked task. */
    if ((ps & 0x80u) || ((ps & 0x1fu) != 0x13u && (ps & 0x1fu) != 0x1fu)) return;
    volatile struct settings_trace *t = &settings_trace;
    if (settings_export_state == 0u) {
        /* Sample only at the first completed dispatch of this boot. A fault
         * captured later must survive untouched until the following boot. */
        settings_export_state = (t->magic == 0x53303835u &&
            (t->frozen == 1u || t->sequence != 0u)) ? 1u : 2u;
        /* A stock fatal/reset may bypass the ARM exception vectors. Export
         * its live breadcrumbs too, explicitly distinct from a fault frame. */
        if (settings_export_state == 1u && t->frozen == 0u) {
            t->kind = 0u;
            t->frozen = 2u;
        }
    }
    if (settings_export_state != 1u) return;
    if (*(const volatile uint8_t *)(0x1086c144u + 0x0du) != 0u ||
        ((int (*)(int))0x000db050u)(0) != 1) return;
    settings_export_state = 2u; /* one transaction attempt per boot */
    struct { uint32_t vol; char path[260]; } spec;
    spec.vol = 0u;
    const char *path = "iPod_Control\\Snappy\\fault.bin";
    uint32_t i = 0u;
    do { spec.path[i] = path[i]; } while (path[i++] != '\0');
    for (; i < sizeof(spec.path); i++) spec.path[i] = '\0';
    int fd = -1;
    typedef int (*open_fn)(const void *,uint32_t,uint32_t,int *);
    typedef int (*io_fn)(int,const void *,uint32_t,uint32_t,uint32_t *);
    typedef int (*read_fn)(int,void *,uint32_t,uint32_t,uint32_t *);
    typedef int (*fd_fn)(int);
    if (((open_fn)0x000a449cu)(&spec,0x64617461u,2u,&fd) != 0 || fd < 0) return;
    uint32_t n = 0u;
    int wr = ((io_fn)0x000a4d84u)(fd,(const void *)t,sizeof(*t),1u,&n);
    int flush = ((fd_fn)0x000bfe50u)(fd);
    int close = ((fd_fn)0x000a4400u)(fd);
    if (wr || flush || close || n != sizeof(*t)) return;
    fd = -1;
    if (((open_fn)0x000a449cu)(&spec,0x64617461u,1u,&fd) != 0 || fd < 0) return;
    uint8_t buf[64];
    int ok = 1;
    for (i = 0u; i < sizeof(*t) && ok; i += sizeof(buf)) {
        uint32_t len = sizeof(*t) - i;
        if (len > sizeof(buf)) len = sizeof(buf);
        n = 0u;
        if (((read_fn)0x000a4504u)(fd,buf,len,0u,&n) != 0 || n != len) ok = 0;
        for (uint32_t j = 0u; j < len && ok; j++)
            if (buf[j] != ((const volatile uint8_t *)t)[i+j]) ok = 0;
    }
    close = ((fd_fn)0x000a4400u)(fd);
    if (ok && !close) {
        t->magic = 0u; /* clear only after durable write + exact readback */
        t->frozen = 0u;
    }
}
