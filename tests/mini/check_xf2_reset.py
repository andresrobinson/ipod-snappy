"""Optional linked test. Build XF2 first and run with Unicorn 2.1 and ARM nm.

Model loss of the SDRAM breadcrumb and retention of the stock IRAM reboot mailbox.
No external loader, USB or player is involved.
"""
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
from unicorn.arm_const import (UC_CPU_ARM_TI925T, UC_ARM_REG_CPSR, UC_ARM_REG_LR,
                               UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_SP)

build = Path(sys.argv[1] if len(sys.argv) > 1 else 'build/mini/xf2')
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
    # Dispatch through stock AAC's vtable and check that a real COP
    # wedge prevents the ready store at 110938.
    obj = read(0x1dc98)
    before = read(obj + 8)
    call(0x110778, 0, obj, 2, limit=150)
    assert read(obj + 8) == before
    assert read(watch + 16) == start | 1 and cpu.reg_read(UC_ARM_REG_PC) != stop
    put(0x60000000, 0x55)
    put(sym['g_xf2_ui_at'], start)
    put(timer, start + 950000)
    call(sym['xf2_supervise'] | 1, stop)
    put(timer, start + 1000000)
    call(sym['xf2_supervise'] | 1, 0xf74)


def playback(legacy, controls=False):
    """Model CPU AAC dispatch followed by a non-retiring stock output slot.

    This is a sufficient trace, not a claim about which core ran on hardware.
    Keep the real ready, PCM clock, START, drain loop, UI and IRQ instructions.
    """
    # Exercise both returns through the ARM/Thumb GetResource bridge.
    put(0x71c04, 0xe8bd807c)  # stock pop {r2-r6,pc}
    call(0x71c00, stop, 0x1234)
    assert cpu.reg_read(UC_ARM_REG_R0) == 0x1234
    # Use data outside the stock code range.
    engine, queue, pool, slots, codec = range(0x510000, 0x560000, 0x10000)
    cop = sym['g_xf2_cop'] | 0x10000000
    dev = sym['g_dev_ctl']
    start = 0xfff00000
    put(timer, start - 50000)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    assert read(watch) == 1
    put(timer, start)
    put(0x60000000, 0x55)
    cpu.mem_write(host, b'\x02')
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXHNG\x16' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    assert read(watch + 12) == 22

    # Suspend the producer at the decode body. Save its stack
    # across calls to the other tasks. Supply the decoded PCM lengths below.
    cpu.mem_write(sym['decode_body'], b'\x70\x47')  # Thumb bx lr
    cpu.ctl_flush_tb()
    call(0x10d39c, sym['decode_body'], engine, codec)
    producer = cpu.context_save()
    frame = bytes(cpu.mem_read(0xefff00, 256))
    assert cpu.mem_read(sym['g_xf2_producing'], 1)[0]

    # Stock 1dc04 installs this vtable. Use the no-transform branch in
    # 110778 and the AAC overlay's actual Ready method, including its credit.
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    obj = read(0x1dc98)
    vt = read(0x1dc9c)
    publish = vt + read(vt + 12)
    ready = 0x2398c + read(0x2399c)
    assert (publish, ready) == (0x110778, 0x40008578)
    put(cop, 1)
    put(codec + 0x2d14, 0)
    put(obj + 8, 0)
    for i in range(9):
        call(publish, stop, obj, 2)
        call(ready, stop, codec)
        assert cpu.reg_read(UC_ARM_REG_R0) == 1 and read(obj + 8) == i + 1
        assert not read(watch + 16)
    assert read(cop + 8) == 9

    # Stub OS mutexes, clock notification, timer queue and hardware endpoints.
    # Run the decode wrapper with a returning body to isolate post-decode drain.
    for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
        put(addr, 0xe12fff1e)  # bx lr
    cpu.ctl_flush_tb()
    put(dev + 40, engine)
    put(dev + 24, 123)
    cpu.mem_write(engine, bytes(0x3000))
    put(engine + 0x2e40, 44100)
    put(engine + 0x2e80, queue)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(pool + 0x1c, 3)
    put(pool + 0x30, slots)
    for i, samples in enumerate((1024, 1024, 864)):
        put(slots + 16*i + 8, 9)
        put(sym['g_xf2_busy'], 1)
        put(sym['g_last_engine'], engine)
        put(sym['g_xf2_bytes'], samples * 4)
        call(0x151468, 0x151470, engine)
    assert read(engine + 0x1954) == 3 and read(engine + 0x2e08) == 2912
    call(sym['xf2_start_dma'] | 1, stop, engine, queue)
    assert read(engine + 0x1940) == 1 and read(0x1038efe4) == 0x58465007
    put(cop, 0)
    cpu.mem_write(0xefff00, frame)
    cpu.context_restore(producer)
    cpu.emu_start(sym['decode_body'] | 1, 0x10d3a0, count=1000)
    assert cpu.reg_read(UC_ARM_REG_PC) == 0x10d3a0
    assert not cpu.mem_read(sym['g_xf2_producing'], 1)[0]
    call(0x10d4b8, 0x10ddb8, engine)
    cpu.emu_start(0x10ddb8, 0x10ddb4, count=2000)
    assert cpu.reg_read(UC_ARM_REG_PC) == 0x10ddb4

    def check_np():
        cpu.mem_write(cmd, bytes(12) + b'\xf7S' + bytes(16))
        call(0xa7984, 0xddef0, 0, cmd)
        reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
        assert read(reply + 12) == 123 and read(reply + 16) == 66
        cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
        call(0xa7984, 0xddef0, 0, cmd)
        reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
        assert read(reply + 4) & 1 and read(reply + 44) & 0x8e == 14

    elapsed = 0

    def tick(count, trip=False, scrub=False):
        nonlocal elapsed
        for _ in range(count):
            put(timer, start + elapsed)
            put(cmd + 12, sym['g_host_timer'])
            call(read(0x168da4), stop, cmd)
            call(sym['hook_ui_receive'], stop, read(sym['g_host_timer'] + 36), cmd)
            assert read(sym['g_xf2_ui_at']) == read(timer)
            if scrub:
                put(sym['g_host_overlay'], 0x0101)
            call(0x1582e8, 0xf74 if trip else 0x1582ec)
            elapsed += 50000

    check_np()
    tick(31)
    check_np()
    if legacy:
        tick(1770)
        check_np()
        print('PASS baseline: UI alive, stage 7, 66 ms, no trip after 90 s')
        return
    if not controls:
        tick(1, trip=True)
        assert read(0x4001ff34) == 0x5846e017
        reload_os(23)
        print('PASS stage 7, 66 ms, IRQ -> REBT at 1.55 s across wrap, cause 23')
        return

    # Start each transition near expiry. Long inactive intervals must
    # discard elapsed time, even if position and engine are unchanged.
    for state in (1, 2, 3, 4):  # pause, stop, forward and reverse scan
        call(0x14575c, stop, engine, state)
        tick(80)
        call(0x14575c, stop, engine, 0)
        tick(30)
    tick(80, scrub=True)
    tick(30)
    for message in (5, 12):
        # Return a seek from the stock message receiver between two IRQs.
        # The poll itself must invalidate the old deadline.
        seek = slots + 128
        cpu.reg_write(UC_ARM_REG_R2, seek)
        call(sym['xf2_poll'] | 1, 0x4001b5b4, engine, codec)
        assert read(sym['g_xf2_polling']) and read(sym['g_audio_since'])
        cpu.mem_write(engine + 0x1314, bytes([message]))
        cpu.reg_write(UC_ARM_REG_R0, 0)
        cpu.emu_start(cpu.reg_read(UC_ARM_REG_LR), stop, count=1000)
        assert cpu.reg_read(UC_ARM_REG_PC) == stop
        assert read(seek) and not read(sym['g_audio_since'])
        tick(80)
        put(engine + 0x1940, 0)  # cancel clears START before reprime
        put(sym['g_xf2_polling'], 0)
        tick(80)
        put(engine + 0x1940, 1)
        tick(30)
    put(dev + 24, 456)  # track changes without a position change
    tick(30)
    call(0x10cc4c, 0x10cc50, engine)
    tick(40)
    call(0x10d39c, 0x10d3a0, engine, codec)
    tick(30)
    for _ in range(5):
        call(0x1204f8, stop, engine, 1024)
        tick(30)
    cpu.mem_write(host, b'\x00')
    tick(80)
    cpu.mem_write(host, b'\x02')
    # Check wrap with live decoder/worker timestamps that could mask
    # the stall if the audio deadline shared either task's heartbeat.
    elapsed = 0
    put(sym['g_xf2_active'], 1)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    for _ in range(31):
        put(sym['g_xf2_decode_at'], start + elapsed)
        put(sym['g_xf2_worker_at'], start + elapsed)
        tick(1)
    print('PASS pause, stop, scans, scrub, seek, track change, progress and disarm')
    tick(1, trip=True)
    assert read(0x4001ff34) == 0x5846e017
    reload_os(23)
    print('PASS live worker and decoder timestamps cannot hide a stall')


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

baseline = sha256((build / 'image.img').read_bytes()).hexdigest() == (
    'fc5a24320a7ed4fa5a3d55cde70b25054a10fd7605b7c484bc6fea58f446abd4')
playback(baseline)
if not baseline:
    playback(False, controls=True)
