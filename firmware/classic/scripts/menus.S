/* Combined presentation only. Native getter and both native action/reset
 * services retain all setting storage and Main/Music notification behavior. */
.global grouped_menu_getter
grouped_menu_getter:
    ldr ip,=0x8909
    cmp r2,ip
    bne menu_getter_stock
    cmp r3,#29
    movhs r0,#0
    bxhs lr
    ldr ip,=0x53747220 /* label query: distinct scope, native value unchanged */
    cmp r1,ip
    bne 2f
    cmp r3,#17
    bne 2f
    /* Str queries return a resolved character pointer, never a resource ID.
     * The native caller copies this string directly. */
    ldr ip,=grouped_music_label
    ldr r0,[sp]
    str ip,[r0]
    mov r0,#1
    bx lr
2:  push {r2,r3,ip,lr}
    ldr ip,[sp,#16] /* fifth native argument: output pointer */
    str ip,[sp]
    bl grouped_menu_map
    adr lr,grouped_menu_getter_return
menu_getter_stock:
    push {r3-r11,lr}
    ldr pc,=0x081E2288
grouped_menu_getter_return:
    pop {r2,r3,ip,pc}
.global grouped_menu_compare
grouped_menu_compare:
    ldr ip,[sp,#36]
    ldr r1,=grouped_menu_getter_return
    cmp ip,r1
    bne 1f
    ldr ip,[sp,#44]
    cmp ip,r0
    moveq r0,r6
    mvnne r0,#0
1:  cmp r6,r0
    bx lr
.global grouped_menu_action
grouped_menu_action:
    cmp r0,#29
    ldrhs pc,=0x081D1458 /* invalid selection: native handled return, no setter */
    mov r3,r0
    bl grouped_menu_map
    mov r0,r3
    ldr ip,=0x890A
    cmp r2,ip
    ldreq pc,=0x081DC910 /* native Music setter tail, identical entry stack */
    cmp r0,#33
    ldr pc,=0x081D1414 /* native Main reset/setting branch */
.global grouped_menu_reset
grouped_menu_reset:
    push {r4,lr}
    mov r4,r0
    ldr ip,=0x081E021C
    blx ip
    mov r0,r4
    ldr ip,=0x081E032C
    blx ip
    pop {r4,pc}
/* r3 = combined unsigned index; output r2 = native unsigned category,
 * r3 = native unsigned index. Bounds are checked at both public entries. */
grouped_menu_map:
    adr ip,grouped_menu_indices
    ldrb r3,[ip,r3]
    ldr r2,=0x8909
    tst r3,#0x80
    addne r2,r2,#1
    and r3,r3,#0x7f
    bx lr
.balign 4
grouped_menu_indices:
    .byte 0,1,2,3,4,5,6,7,8,9,10,11,12,14,15,31,32
    .byte 128,129,130,131,132,133,134,135,136,137,138
    .byte 33
.balign 4
.ltorg
