.syntax unified
.arm
/* Timer F may be re-enabled by native Clicker after watchdog initialization.
 * On this firmware its shared IRQ7 slot is empty; native IRQ8 owns the timer
 * service. Forward only the observed unowned pending Timer32 IRQ to its native service.
 * IRQStatus is passive; VectAddr must only be read by the stock dispatcher.
 * The caller already gives H expiry priority. No registrations or masks change.
 */
grouped_timer_irq_fallback:
    ldr r1,=0x38E00000
    ldr r1,[r1]
    tst r1,#0x80
    beq grouped_timer_stock_dispatch
    ldr r1,=0x22010224
    ldmia r1,{r2,r3}
    cmp r2,#0
    ldreq r2,=0x22002608
    cmpeq r2,r3
    bne grouped_timer_stock_dispatch
    /* The native service itself checks each timer's enable and pending bits. */
    push {r0,lr}
    blx r3
    pop {r0,lr}
grouped_timer_stock_dispatch:
    ldr pc,=0x220080AC
.ltorg
