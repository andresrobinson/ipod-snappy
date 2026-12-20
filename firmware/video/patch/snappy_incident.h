/* v1 fixed diagnostic storage. Owning tasks publish; USB reads committed RAM only.
 * No allocation, I/O, retry query, navigation or player mutation. */
#ifdef TRANSITION_TRACE
#define BNI_WORDS 256u
#define BNI_SLOTS 16u
struct browse_nav_incident_v1 { uint32_t w[BNI_WORDS]; };
static struct browse_nav_incident_v1 g_browse_incidents[BNI_SLOTS];
static volatile uint32_t g_browse_request __attribute__((section(".incident_shared")));
static uint32_t g_browse_sequence;
static uint32_t g_browse_active;
static uint32_t g_query_active;
static uint32_t g_browse_key_ptr,g_browse_key_len;
static uint16_t g_browse_raw_pstr[65];
static void incident_extract_raw(uint8_t *tr);
static uint32_t g_query_candidates,g_query_stock_rejects,g_query_key_rejects,g_query_first_reject;
struct stall_incident_v1 { uint32_t w[64]; };
static volatile struct stall_incident_v1 g_stall_storage[4] __attribute__((section(".incident_shared")));
/* All cores use the uncached alias. Each reason has a distinct owner/slot. */
#define STALL_RAM g_stall_storage
static volatile uint32_t g_incident_ready __attribute__((section(".incident_shared")));
static volatile uint32_t g_stall_wait[2][6] __attribute__((section(".incident_shared")));
static volatile uint32_t g_stall_command __attribute__((section(".incident_shared")));
static void incident_wait(uint32_t wait,uint32_t returning,uint32_t rc);
static void incident_init(void);
static void browse_incident(uint32_t phase,uint32_t a,uint32_t b,uint32_t c,uint32_t d);
static void stall_incident(uint32_t slot,uint32_t reason,uint32_t a,uint32_t b);
static void browse_settled(void);
static uint16_t incident_half(uint32_t off) {
    if(!ui_is_up() || !g_incident_ready) return 0xffffu;
    if(off>=0x9000u && off<0xb000u)
        return ((const volatile uint16_t *)g_browse_incidents)[off-0x9000u];
    if(off>=0xb000u && off<0xb200u)
        return ((const volatile uint16_t *)STALL_RAM)[off-0xb000u];
    return 0xffffu;
}
#else
#define incident_extract_raw(tr) ((void)0)
#define incident_init() ((void)0)
#define browse_incident(p,a,b,c,d) ((void)0)
#define stall_incident(s,r,a,b) ((void)0)
#define browse_settled() ((void)0)
#endif
