"""Optional linked test. Build XF2 first and run with Unicorn 2.1 and ARM nm.

Model loss of the SDRAM breadcrumb and retention of the stock IRAM reboot mailbox.
No external loader, USB or player is involved.
"""
from pathlib import Path
import struct
import subprocess

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
from unicorn.arm_const import (UC_CPU_ARM_TI925T, UC_ARM_REG_CPSR, UC_ARM_REG_LR,
                               UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP)

build = Path('build/mini/xf2')
image = (build / 'image.osos.bin').read_bytes()
symbols = subprocess.check_output(['arm-none-eabi-nm', build / 'gapless.elf'], text=True)
sym = {name: int(addr, 16) for addr, _, name in map(str.split, symbols.splitlines())}
watch = sym['xf2_watch_line'] | 0x10000000
host = sym['g_xf2_host_state']
timer, cmd, stop = 0x60005010, 0x10090000, 0x900000
cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
cpu.ctl_set_cpu_model(UC_CPU_ARM_TI925T)
for base, size in [(0, 0x1000000), (0x4000000, 0x400000), (0x10000000, 0x500000), (0x40000000, 0x20000),
                   (0x60000000, 0x10000), (0x70000000, 4096), (0xf000f000, 4096), (0x14000000, 0x1000000)]:
    cpu.mem_map(base, size)


def put(addr, value):
    cpu.mem_write(addr, struct.pack('<I', value & 0xffffffff))


def read(addr):
    return int.from_bytes(cpu.mem_read(addr, 4), 'little')


def call(pc, end, r0=0, r1=0, limit=1000000):
    for reg, value in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf00000),
                       (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, r0), (UC_ARM_REG_R1, r1)]:
        cpu.reg_write(reg, value)
    cpu.emu_start(pc, end, count=limit)
    if end:
        assert cpu.reg_read(UC_ARM_REG_PC) == end, hex(cpu.reg_read(UC_ARM_REG_PC))


def reload_os(expected):
    cpu.mem_write(0, image)
    cpu.mem_write(0x4000000, image)
    cpu.mem_write(0x10000000, image)
    cpu.mem_write(0x1038efe0, bytes(32))
    cpu.ctl_flush_tb()
    # Execute OSOS scatter-load and stock event reset, including the
    # adjacent +0x2c clear. External boot ROM is outside this model.
    call(0x1ff64, stop, limit=3000000)
    call(0xdd6e0, stop)
    call(0x887c4, 0x98928)
    assert not read(watch) and not cpu.mem_read(host, 1)[0]
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
    call(0xa7984, 0xddef0, 0, cmd)
    # The emulator maps the aliases independently. Inspect the source stack.
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    assert read(reply) == 0x58463248 and not read(reply + 4) & 0x10001
    assert read(reply + 44) & 0xfe == (0x80 | expected << 1 if expected else 0)


def wedge():
    start = 0xffff0000
    put(timer, start)
    put(watch, 1)
    put(0x60000000, 0xaa)
    cop = sym['g_xf2_cop'] | 0x10000000
    put(cop, 1)
    call(sym['xf2_cop_publish'], stop)
    assert read(cop + 4) == 1 and not read(watch + 16)
    put(0x60000000, 0x55)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXHNG\x16' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    assert read(watch + 12) == 22
    put(0x60000000, 0xaa)
    put(cop, 0)
    call(sym['xf2_cop_publish'], stop)
    assert not read(watch + 16)
    put(cop, 1)
    call(sym['xf2_cop_publish'], 0, limit=100)
    assert read(watch + 16) == start | 1 and cpu.reg_read(UC_ARM_REG_PC) != stop
    put(0x60000000, 0x55)
    put(sym['g_xf2_ui_at'], start)
    put(timer, start + 950000)
    call(sym['xf2_supervise'] | 1, stop)
    put(timer, start + 1000000)
    call(sym['xf2_supervise'] | 1, 0xf74)


for chip, slot in [(0x30, 0x40017f34), (0x32, 0x4001ff34)]:
    put(0x70000000, chip << 16)
    # Isolate the stock initializer from any external-loader effect.
    cpu.mem_write(0, image)
    cpu.mem_write(0x4000000, image)
    put(0x1038efe4, 0x5846e003)
    call(0x1ff64, stop, limit=3000000)
    assert read(0x1038efe4) == 0x5846e003
    put(slot, 0x5846e0ff)
    reload_os(0)
    assert read(slot) == 0x5846e0ff
    for cause in (3, 1, 2, 4, 18, 22):
        cpu.mem_write(host, b'\x02')
        if cause == 22:
            wedge()
        else:
            call(sym['xf2_trip'], 0xf74, cause)
        assert read(slot) == 0x5846e000 | cause and not cpu.mem_read(host, 1)[0]
        put(0x60006004, 0)
        call(0xf74, 0x40000490 if chip == 0x32 else 0xf8c)
        assert read(0x60006004) == 4 and read(slot) == 0x5846e000 | cause
        reload_os(cause)
        assert not read(slot)
        reload_os(0)
    print(f'PASS chip {chip:#x}, REBT, simulated reload, XF2S and COP deadline')
