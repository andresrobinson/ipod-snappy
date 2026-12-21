"""Reject ARM helpers that tail-call stock code on behalf of a Thumb caller.

Stock ARM functions return with LDM/MOV pc, which cannot enter Thumb state on
ARMv4T. A linker _from_thumb veneer leaves a Thumb return address in LR, so an
ARM helper behind it must call stock and return itself. If GCC turns that call
into a jump, stock returns into Thumb code while still in ARM state.
"""
from pathlib import Path
import re
import subprocess
import sys

PATCH = 0x33F000
KNOWN = {
    'orig_get_resource',  # hand-written: bl 1f gives stock an ARM return address
    'xf2_xhng',           # hang injection, never returns
}


def functions(elf):
    text = subprocess.check_output(
        ['arm-none-eabi-objdump', '-d', '-marmv4t', str(elf)], text=True)
    name = None
    for line in text.splitlines():
        head = re.match(r'[0-9a-f]+ <(.+)>:$', line)
        if head:
            name = head[1]
            out = []
            yield name, out
        elif name and re.match(r'\s+[0-9a-f]+:', line):
            out.append(line.split('\t'))


COND = '(?:eq|ne|cs|cc|mi|pl|hi|ls|ge|lt|gt|le)?'


def stock_tail_calls(code):
    """Addresses of jumps out of the patch without a return address set."""
    rows = [(int(r[0].strip(' :'), 16), r[2].strip(), ' '.join(r[3:])) for r in code
            if len(r) > 3]
    pool = {at: int(args, 16) for at, op, args in rows if op == '.word'}
    regs, bad, previous = {}, [], ''
    for at, op, args in rows:
        target = None
        load = re.match(r'(\w+), \[pc.*@ ([0-9a-f]+)', args)
        if op.startswith('ldr') and load:
            regs[load[1]] = pool.get(int(load[2], 16))
            if load[1] == 'pc':
                target = regs['pc']
        elif re.fullmatch('bx' + COND, op) and args.split()[0] != 'lr':
            if previous != 'mov lr, pc':
                # An unknown register is not proof of a safe target.
                target = regs.get(args.split()[0]) or 0
        elif re.fullmatch('b' + COND, op):
            target = int(args.split()[0], 16)
        if target is not None and not PATCH <= target < 0x400000:
            bad.append(at)
        previous = f'{op} {args}'
    return bad


def check(elf):
    code = dict(functions(elf))
    behind = [n[2:-len('_from_thumb')] for n in code
              if n.startswith('__') and n.endswith('_from_thumb')]
    behind = [n for n in behind if n not in KNOWN]
    assert behind, 'no Thumb-to-ARM veneers found'
    return len(behind), {n: [hex(a) for a in bad] for n in behind
                         if n in code and (bad := stock_tail_calls(code[n]))}


if __name__ == '__main__':
    build = Path(sys.argv[1] if len(sys.argv) > 1 else 'build/mini/xf2')
    count, bad = check(build / 'gapless.elf')
    if bad:
        sys.exit(f'FAIL ARM helpers tail-call stock for Thumb callers: {bad}')
    print(f'PASS {count} Thumb-to-ARM helpers return through their own frame')
