"""Compact canonical length table; identical decoded Huffman/LZSS bytes."""
import struct
from diag4 import huffman_pack,HUFFMAN_UNPACK_ASM

def pack(data):
 old=huffman_pack(data);n,*counts=struct.unpack_from('<I16H',old)
 lengths=[0]*256;pos=36
 for length,count in enumerate(counts,1):
  for symbol in old[pos:pos+count]:lengths[symbol]=length
  pos+=count
 assert pos==292 and all(1<=v<=16 for v in lengths) and n<0x80000000
 table=bytes((lengths[i]&15)|((lengths[i+1]&15)<<4) for i in range(0,256,2))
 return struct.pack('<I16H',n|0x80000000,*counts)+table+old[292:]

UNPACK_ASM=HUFFMAN_UNPACK_ASM.replace('    add r3,r1,r3','    bic r3,r3,#0x80000000\n    add r3,r1,r3').replace('add r0,r11,#256','add r0,r11,#128').replace('mov r9,#0','mov r9,#1').replace('add r9,r9,ip','add r9,r9,#1')
old='''    add r2,r9,r2
    ldrb r2,[r11,r2]
    strb r2,[r1],#1'''
new='''    and r9,r9,#15
    mov r8,#0
huff_scan:
    mov r10,r8,lsr #1
    ldrb r7,[r11,r10]
    tst r8,#1
    movne r7,r7,lsr #4
    and r7,r7,#15
    cmp r7,r9
    bne huff_scan_next
    subs r2,r2,#1
    bmi huff_found
huff_scan_next:
    add r8,r8,#1
    cmp r8,#256
    blo huff_scan
    b ldr_timeout_reset
huff_found:
    strb r8,[r1],#1'''
assert UNPACK_ASM.count(old)==1
UNPACK_ASM=UNPACK_ASM.replace(old,new)

def _huffman_unpack_rd(data: bytes) -> bytes:
    n, *counts = struct.unpack_from("<I16H", data)
    compact = bool(n & 0x80000000)
    n &= 0x7fffffff
    if n > 0x20000 or sum(counts) != 256:
        raise ValueError("invalid Huffman envelope")
    if compact:
        if len(data) < 164:
            raise ValueError("truncated compact Huffman table")
        lengths = [((data[36 + i//2] >> (4*(i%2))) & 15) or 16 for i in range(256)]
        if [lengths.count(k) for k in range(1,17)] != counts:
            raise ValueError("inconsistent compact Huffman table")
        symbols = bytes(sorted(range(256), key=lambda i: (lengths[i], i)))
        header_bytes = 164
    else:
        symbols = data[36:292]
        header_bytes = 292
    out = bytearray(); bit = header_bytes*8
    for _ in range(n):
        code = first = index = 0
        for count in counts:
            code = (code << 1) | ((data[bit//8] >> (7-bit%8)) & 1); bit += 1
            if 0 <= code-first < count:
                out.append(symbols[index+code-first]); break
            index += count; first = (first+count) << 1
        else:
            raise ValueError("invalid Huffman code")
    return bytes(out)
