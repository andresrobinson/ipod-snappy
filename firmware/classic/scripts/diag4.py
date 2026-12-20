"""Huffman encoder and ARM decompressor."""
import struct

def huffman_pack(data):
    import collections, heapq
    freq=collections.Counter(data)
    heap=[(max(1,freq[i]),i,i) for i in range(256)]
    heapq.heapify(heap);serial=256
    while len(heap)>1:
        a=heapq.heappop(heap);b=heapq.heappop(heap)
        heapq.heappush(heap,(a[0]+b[0],serial,(a[2],b[2])));serial+=1
    lengths={}
    def walk(node,depth):
        if isinstance(node,int): lengths[node]=depth
        else:
            walk(node[0],depth+1);walk(node[1],depth+1)
    walk(heap[0][2],0)
    assert max(lengths.values())<=16
    order=sorted(lengths,key=lambda x:(lengths[x],x))
    counts=[sum(lengths[x]==n for x in order) for n in range(1,17)]
    codes={};code=0;prev=0
    for x in order:
        length=lengths[x];code<<=length-prev;codes[x]=(code,length);code+=1;prev=length
    out=bytearray(struct.pack('<I16H',len(data),*counts)+bytes(order));buf=0;bits=0
    for x in data:
        code,length=codes[x];buf=(buf<<length)|code;bits+=length
        while bits>=8:
            bits-=8;out.append((buf>>bits)&255)
    if bits:out.append((buf<<(8-bits))&255)
    return bytes(out)

HUFFMAN_UNPACK_ASM='''
huff_unpack:
    push {r4-r11,lr}
    ldr r3,[r0],#4
    add r3,r1,r3
    mov r4,r0
    add r11,r0,#32
    add r0,r11,#256
    mov r6,#0
huff_symbol:
    mov r7,#0
    mov r8,#0
    mov r9,#0
    mov r10,r4
huff_bit:
    cmp r6,#0
    ldrbeq r5,[r0],#1
    moveq r6,#8
    mov r7,r7,lsl #1
    tst r5,#128
    orrne r7,r7,#1
    mov r5,r5,lsl #1
    sub r6,r6,#1
    ldrh ip,[r10],#2
    sub r2,r7,r8
    cmp r2,ip
    blo huff_emit
    add r9,r9,ip
    add r8,r8,ip
    mov r8,r8,lsl #1
    b huff_bit
huff_emit:
    add r2,r9,r2
    ldrb r2,[r11,r2]
    strb r2,[r1],#1
    cmp r1,r3
    bne huff_symbol
    pop {r4-r11,pc}
'''
