"""Give GCC's Thumb-1 indirect calls an ARM return address on ARMv4T.

Stock ARM functions return with MOV/LDM pc. GCC's default bx rN stubs leave
a Thumb LR, and -mcaller-super-interworking is unavailable with AAPCS.
Only rewrite the final compiler-generated stub table in the XF2 build.
"""
from pathlib import Path
import re
import sys

source, rtl, output = map(Path, sys.argv[1:])
asm = source.read_text()
table = re.search(r'(?:^\.L\d+:\n\s*bx\s+r[0-7]\n)+\Z', asm, re.M)
if not table or not re.search(r'\.code\s+16\s+\.align\s+1\s*$', asm[:table.start()]):
    sys.exit('Unrecognized GCC Thumb call table')
stubs = re.findall(r'(\.L\d+):\n\s*bx\s+(r[0-7])', table.group())
body = asm[:table.start()]
calls = sum(len(re.findall(r'\bbl\s+' + re.escape(label) + r'\b', body))
            for label, _ in stubs)

# The shared frame would hide stack arguments. Verify zero outgoing stack
# bytes for every indirect Thumb call, and fail closed on compiler changes.
checked = 0
for insn in rtl.read_text().split('\n(call_insn '):
    block = insn.split('\n(', 1)[0]
    if re.search(r'\{\*call(?:_value)?_reg_thumb1\}', block):
        if not re.search(r'\(call \(mem:SI \(reg[^\n]+\n\s*\(const_int 0 ', block):
            sys.exit('Unsupported Thumb call with stack arguments')
        checked += 1
if not calls or calls != checked:
    sys.exit(f'Thumb call count mismatch {calls} vs {checked}')

for label, reg in stubs:
    body += f'{label}:\n mov ip, {reg}\n b .Lstock_call\n'
output.write_text(body + """
 .balign 4
.Lstock_call:
 bx pc
 nop
 .arm
xf2_stock_call_arm:
 push {r4, lr}
 mov lr, pc
 bx ip
 pop {r4, lr}
 bx lr
""")
