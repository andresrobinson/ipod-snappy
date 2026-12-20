.syntax unified
.arm
/* Resource overlay: native parser/controller owns all interpretation.
 * Synthetic IDs cannot collide. Stock overrides apply only to the main file.
 * All lookup misses execute the original displaced entry instruction.
 */
.global grouped_resource_lookup
grouped_resource_lookup:
    push {r3-r7,lr}
    bl grouped_initialize_veneer
    bic r4,r2,#0x30
    ldr r7,=0x0DADF000
    cmp r4,r7
    bne grouped_search
    ldr r4,=0x53435354 /* SCST */
    cmp r1,r4
    ldrne r4,=0x534C7374 /* SLst */
    cmpne r1,r4
    ldrne r4,=0x43455654 /* CEVT */
    cmpne r1,r4
    bne grouped_search
    add r4,r7,#0x20
    cmp r2,r4
    ldr r2,=0x0DAD0C2E
    addeq r2,r2,#0x26
4:  ldmia sp,{r3-r7,lr}
    ldr pc,=0x08111B84
grouped_search:
    ldr r4,=grouped_resource_table
1:  ldr r5,[r4]
    cmp r5,#0
    beq 4b
    cmp r5,r1
    ldreq r6,[r4,#4]
    cmpeq r6,r2
    bne 3f
    cmp r2,r7
    bhs 2f
    /* Existing resource overrides belong to the main serialized file. */
    cmp r0,#0
    beq 4b
    ldr r5,[r0,#4]
    cmp r5,#0
    beq 4b
    ldr r5,[r5]
    ldr r7,=0x08400258
    cmp r5,r7
    bne 4b
2:  cmp r3,#0
    ldrne r5,[r4,#12]
    strne r5,[r3]
    ldr r0,[r4,#8]
    pop {r3-r7,pc}
3:  add r4,r4,#16
    b 1b

.balign 4
.global grouped_name_lookup
grouped_name_lookup:
    push {r0-r4,lr}
    bl grouped_initialize_veneer
    cmp r0,#0
    ldrne r4,[r0]
    cmpne r4,#0
    beq 4f
    ldrb r1,[r4]
    sub r1,r1,#'e'
    cmp r1,#15
    bhi 4f
    ldrb r2,[r4,#1]
    cmp r2,#0
    bne 4f
    ldr r2,=grouped_name_table
    ldr r2,[r2,r1,lsl #2]
    cmp r2,#0
    strne r2,[sp]
    popne {r0-r4,pc}
4:  pop {r0-r4,lr}
    mov r1,r0
    ldr pc,=0x082855A8


/* The baseline has no PC sampler hook. Its dormant, zeroed workspace is
 * exclusively owned by this staged candidate. Initialization is one bounded
 * copy before publication; no half-decoded resource can escape to a caller.
 */
grouped_initialize_veneer:
    push {r0-r12,lr}
    mrs r10,cpsr
    orr r0,r10,#0xc0
    msr cpsr_c,r0
    ldr r9,=0x0BF60000
    ldr r0,[r9]
    ldr r11,=grouped_magic
    cmp r0,r11
    beq grouped_ready
    ldr r0,=grouped_compressed
    ldr r1,=0x0BF60100
    ldr r2,=grouped_compressed_end
    ldr r12,=grouped_decoded_end
lzss_group:
    ldr r4,=grouped_split_end
    cmp r0,r4
    ldreq r0,=grouped_compressed_tail
    cmp r0,r2
    bhs grouped_publish
    ldrb r3,[r0],#1
    mov r8,#8
lzss_bit:
    cmp r0,r2
    bhs grouped_publish
    lsrs r3,r3,#1
    bcs lzss_match
    cmp r1,r12
    bhs grouped_fail
    ldrb r6,[r0],#1
    strb r6,[r1],#1
    b lzss_next
lzss_match:
    add r6,r0,#2
    cmp r6,r2
    bhi grouped_fail
    ldrb r6,[r0],#1
    ldrb r7,[r0],#1
    orr r6,r6,r7,lsl #8
    and r5,r6,#15
    add r5,r5,#3
    cmp r5,#18
    bne lzss_short
    cmp r0,r2
    bhs grouped_fail
    ldrb r7,[r0],#1
    add r5,r5,r7
lzss_short:
    mvn r6,r6,lsr #4
    add r6,r1,r6
    ldr r7,=0x0BF60100
    cmp r6,r7
    blo grouped_fail
    add r7,r1,r5
    cmp r7,r12
    bhi grouped_fail
lzss_copy:
    ldrb r7,[r6],#1
    strb r7,[r1],#1
    subs r5,r5,#1
    bne lzss_copy
lzss_next:
    subs r8,r8,#1
    bne lzss_bit
    b lzss_group
grouped_publish:
    cmp r1,r12
    bne grouped_fail
    str r11,[r9]
grouped_ready:
    msr cpsr_cxsf,r10
    pop {r0-r12,pc}
grouped_fail:
    /* Only immutable, encoder-verified bytes reach this path. Fail closed. */
    msr cpsr_cxsf,r10
    pop {r0-r12,lr}
    ldr pc,=0x0802606C
.ltorg
