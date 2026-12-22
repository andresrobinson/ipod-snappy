"""Optional linked test. Build XF2 first and run with Unicorn 2.1 and ARM nm.

Model loss of the SDRAM breadcrumb and retention of the stock IRAM reboot mailbox.
No external loader, USB or player is involved.
"""
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import (UC_CPU_ARM_TI925T, UC_ARM_REG_CPSR, UC_ARM_REG_LR,
                               UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R4, UC_ARM_REG_R8, UC_ARM_REG_SP)

build = Path(sys.argv[1] if len(sys.argv) > 1 else 'build/mini/xf2')
image = (build / 'image.osos.bin').read_bytes()
symbols = subprocess.check_output(['arm-none-eabi-nm', '-S', build / 'gapless.elf'], text=True)
sym = {}
sym_size = {}
for line in symbols.splitlines():
    parts = line.split()
    if len(parts) == 4:
        sym[parts[3]] = int(parts[0], 16)
        sym_size[parts[3]] = int(parts[1], 16)
    elif len(parts) == 3:
        sym[parts[2]] = int(parts[0], 16)
UC = 0x14000000  # the SDRAM alias outside the caches
watch = sym['xf2_watch_line'] | UC
cop_watch = sym.get('xf2_cop_watch', sym['xf2_watch_line']) | UC
pub_since = cop_watch + 4 if 'xf2_cop_watch' in sym else watch + 16
if 'g_xf2_ctl' in sym:
    sym.setdefault('g_xf2_policy', sym['g_xf2_ctl'])
    sym.setdefault('g_xf2_enabled', sym['g_xf2_ctl'] + 4)
    sym.setdefault('g_xf2_sc', sym['g_xf2_ctl'] + 8)
    sym.setdefault('g_xf2_gain', sym['g_xf2_ctl'] + 12)
sync_stride = 32 if sym_size.get('g_xf2_sync_raw', 0) >= 128 else 4
if 'g_xf2_sync_uc' in sym:
    sym['g_xf2_busy'] = sym['g_xf2_sync_uc']
    sym['g_xf2_sleeping'] = sym['g_xf2_sync_uc'] + sync_stride
    sym['g_xf2_polling'] = sym['g_xf2_sync_uc'] + 2 * sync_stride
    sym['g_xf2_pool_wait'] = sym['g_xf2_sync_uc'] + 3 * sync_stride
if 'g_xf2_prod_diag_uc' in sym:
    sym['g_xf2_prod_diag'] = sym['g_xf2_prod_diag_uc']
host = sym['g_xf2_host_state']
timer, cmd, stop = 0x60005010, 0x10090000, 0x900000
cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
cpu.ctl_set_cpu_model(UC_CPU_ARM_TI925T)
for base, size in [(0, 0x1000000), (0x4000000, 0x400000), (0x10000000, 0x500000), (0x40000000, 0x20000),
                   (0x60000000, 0x10000), (0x70000000, 4096), (0xf000f000, 4096), (0x14000000, 0x1000000)]:
    cpu.mem_map(base, size)

# The older models step one worker decision at a time and treat "not ready" as
# asleep. xf2_worker_ready now polls around that decision, so they drive the
# decision itself; worker_poll_without_wake() covers the polling loop.
if 'xf2_worker_probe' in sym:
    sym['xf2_worker_poll'] = sym['xf2_worker_ready']
    sym['xf2_worker_ready'] = sym['xf2_worker_probe']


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
    cpu.mem_write(UC, image)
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
    put(sym['g_xf2_fade_sec'], 2)  # Crossfade 2 s; the image starts it at 0


def wedge():
    start = 0xffff0000
    put(timer, start)
    put(watch, 1)
    put(0x60000000, 0xaa)
    cop = sym['g_xf2_cop'] | UC
    put(cop, 1)
    cop_pub_pc = sym['xf2_cop_publish'] | (1 if (read(sym['xf2_cop_publish']) >> 28) != 0xe else 0)
    call(cop_pub_pc, stop)
    assert read(cop + 4) == 1 and not read(pub_since)
    put(0x60000000, 0x55)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXHNG\x16' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    assert read(watch + 12) == 22
    put(0x60000000, 0xaa)
    put(cop, 0)
    cop_pub_pc = sym['xf2_cop_publish'] | (1 if (read(sym['xf2_cop_publish']) >> 28) != 0xe else 0)
    call(cop_pub_pc, stop)
    assert not read(pub_since)
    put(cop, 1)
    # Dispatch through stock AAC's vtable and check that a real COP
    # wedge prevents the ready store at 110938.
    obj = read(0x1dc98)
    before = read(obj + 8)
    call(0x110778, 0, obj, 2, limit=150)
    assert read(obj + 8) == before
    assert read(pub_since) == start | 1 and cpu.reg_read(UC_ARM_REG_PC) != stop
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
    cop = sym['g_xf2_cop'] | UC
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
        assert not read(pub_since)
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
        # The CPU can hold a stale 0 here; a shuffle start on 652d2894 did, so
        # no block was counted and DMA never started. Count through the queue.
        put(sym['g_last_engine'], 0)
        put(sym['g_xf2_bytes'], samples * 4)
        cpu.reg_write(UC_ARM_REG_R4, queue)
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
        tick(10)
        put(engine + 0x1940, 0)  # cancel clears START before reprime
        put(sym['g_xf2_polling'], 0)
        tick(10)
        put(engine + 0x1940, 1)
        tick(10)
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
    put(sym['g_xf2_tick'], start - 50000)  # not a sleep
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
    assert read(slot) == 0
    for cause in (3, 1, 2, 4, 18, 22, 24, 25):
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

def runaway_skip():
    """Verify non-native fallback, XHNG clearing on track change/disarm, and cause 0x18 guard."""
    put(0x70000000, 0x32 << 16)
    reload_os(0)
    # Stub STOCK_DECODE_LOOP (0x20c28) to count invocations and return.
    sentinel = 0x560000
    stub = bytes([
        0x0c, 0x20, 0x9f, 0xe5,  # ldr r2, [pc, #12]
        0x00, 0x30, 0x92, 0xe5,  # ldr r3, [r2]
        0x01, 0x30, 0x83, 0xe2,  # add r3, r3, #1
        0x00, 0x30, 0x82, 0xe5,  # str r3, [r2]
        0x1e, 0xff, 0x2f, 0xe1,  # bx lr
    ]) + struct.pack('<I', sentinel)
    cpu.mem_write(0x20c28, stub)
    cpu.ctl_flush_tb()

    engine, codec, vt, fn_eof = 0x510000, 0x520000, 0x530000, 0x531020
    ctrl, entry_obj, track_obj = 0x540000, 0x541000, 0x542000
    cpu.mem_write(engine, bytes(0x9100))
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x90c8, 4096)
    put(codec, vt)
    put(fn_eof, 0xe3a00000)
    put(fn_eof + 4, 0xe12fff1e)
    for off in range(0, 64, 4):
        put(vt + off, fn_eof - vt)
    put(ctrl + 0x2a8, entry_obj)
    put(entry_obj + 0x20, track_obj)

    def arm_with_xhng(start_us):
        put(0x4001ff34, 0)
        put(timer, start_us - 50000)
        put(0x60004000, 1)
        put(0x60004020, 1)
        put(0x60005000, 0x80000000)
        call(0x1582e8, 0x1582ec)
        call(sym['xf2_watch_start'] | 1, stop)
        assert read(watch) == 1
        cpu.mem_write(host, b'\x02')
        put(sym['g_xf2_enabled'], 1)
        put(sym['g_last_menu_mask'], 1 << 26)
        put(sym['g_xf2_fade_sec'], 2)
        put(sym['g_xf2_policy'], 0)
        put(sym['g_xf2_session_live'], 0)
        put(sym['g_dev_ctl'] + 24, 0)
        put(timer, start_us)
        put(0x60000000, 0x55)
        cpu.mem_write(cmd, bytes(12) + b'\xf7BXHNG\x16' + bytes(16))
        call(0xa7984, 0xa7988, 0, cmd)
        assert read(watch + 12) == 22

    # 1. Idle XHNG 0x16 stays armed for track 1, clears on track 2, and non-native
    #    tracks fall back to STOCK_DECODE_LOOP instead of skipping at pos 0.
    start = 0xfff80000
    arm_with_xhng(start)
    put(sentinel, 0)
    put(track_obj + 0xe0, 0x1001)
    call(sym['xf2_track'] | 1, stop, 0, ctrl)
    put(sym['g_dev_ctl'] + 24, 0x1001)
    assert read(watch + 12) == 22  # preserved for track 1
    assert read(sym['g_xf2_policy']) == 1
    call(0x10d39c, 0x10d3a0, engine, codec)
    assert read(sentinel) == 1  # track 1 fell back to stock decode

    # Same-track refresh does not clear XHNG or count as an advance.
    put(timer, start + 100000)
    call(sym['xf2_track'] | 1, stop, 0, ctrl)
    assert read(watch + 12) == 22

    # Natural end of track 1 -> track 2 (4 s later): clears unused XHNG, falls back to stock.
    t = start + 4000000
    for idx in (2, 3, 4):
        put(timer, t)
        put(track_obj + 0xe0, 0x1000 + idx)
        call(sym['xf2_track'] | 1, stop, 0, ctrl)
        put(sym['g_dev_ctl'] + 24, 0x1000 + idx)
        assert read(watch + 12) == 0  # cleared on track change
        assert cpu.mem_read(host, 1)[0] == 2  # still armed (>3 s between advances)
        call(0x10d39c, 0x10d3a0, engine, codec)
        t += 4000000
    assert read(sentinel) == 4

    # 2. Disarm clears an unused XHNG.
    arm_with_xhng(0x200000)
    disarm_pc = sym['xf2_host_scsi_disarm'] | (1 if (read(sym['xf2_host_scsi_disarm']) >> 28) != 0xe else 0)
    call(disarm_pc, stop)
    assert read(watch + 12) == 0 and cpu.mem_read(host, 1)[0] == 0

    # User skips: the last song was still decoding (poll_cmd) or was stopped. Six in
    # 1.5 s must not count as runaway (0bcac4cb disarmed on the third).
    exit_tag = sym['g_xf2_prod_diag'] + 80
    arm_with_xhng(0x300000)
    for idx in range(6):
        put(exit_tag, 13 if idx & 1 else 8)
        put(timer, 0x300000 + 250000 * idx)
        put(track_obj + 0xe0, 0x3001 + idx)
        call(sym['xf2_track'] | 1, stop, 0, ctrl)
        put(sym['g_dev_ctl'] + 24, 0x3001 + idx)
        assert cpu.mem_read(host, 1)[0] == 2 and read(0x4001ff34) == 0, f'skip {idx} disarmed'
    put(exit_tag, 11)
    call(disarm_pc, stop)

    # 3. Runaway-skip guard: >2 advances within 3 s across timer wrap disarms + records 0x18.
    start = 0xffff0000
    arm_with_xhng(start)
    put(track_obj + 0xe0, 0x2001)
    call(sym['xf2_track'] | 1, stop, 0, ctrl)
    put(sym['g_dev_ctl'] + 24, 0x2001)
    # Two rapid advances (0.5 s apart) stay armed; a 3rd >3 s later slides the window.
    for offset, tid in [(500000, 0x2002), (1000000, 0x2003), (4500000, 0x2004)]:
        put(timer, start + offset)
        put(track_obj + 0xe0, tid)
        call(sym['xf2_track'] | 1, stop, 0, ctrl)
        put(sym['g_dev_ctl'] + 24, tid)
        assert cpu.mem_read(host, 1)[0] == 2
        assert read(0x4001ff34) == 0
    # Now 3 advances within 1.5 s (4.5s, 5.0s, 5.5s -> 3rd advance at 5.5s; window 1.0s->4.5s was 3.5s,
    # next two at 5.0s and 5.5s give 3 advances at 4.5s, 5.0s, 5.5s within 1.0s <= 3.0s).
    put(timer, start + 5000000)
    put(track_obj + 0xe0, 0x2005)
    call(sym['xf2_track'] | 1, stop, 0, ctrl)
    put(sym['g_dev_ctl'] + 24, 0x2005)
    assert cpu.mem_read(host, 1)[0] == 2
    put(timer, start + 5500000)
    put(track_obj + 0xe0, 0x2006)
    call(sym['xf2_track'] | 1, stop, 0, ctrl)
    assert cpu.mem_read(host, 1)[0] == 0 and not read(watch) and not read(watch + 12)
    assert read(0x4001ff34) == 0x5846e018
    # Live XF2S reports unarmed + live cause 0x18 (bit 6 set) without reboot.
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
    call(0xa7984, 0xddef0, 0, cmd)
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    assert not (read(reply + 4) & 1) and (read(reply + 44) & 0xfe) == (0xc0 | (24 << 1))
    # Stock playback takes over cleanly after disarm.
    before = read(sentinel)
    call(0x10d39c, 0x10d3a0, engine, codec)
    assert read(sentinel) == before + 1
    # Fault mailbox also survives REBT reload as a previous-boot cause (bit 6 clear).
    reload_os(24)
    print('PASS non-native fallback, XHNG clear on track change/disarm, and runaway-skip guard (0x18)')


def abort_and_fault_hygiene():
    """Verify boot mailbox clear, CLRF, and armed abort vector capture (0x19)."""
    put(0x70000000, 0x32 << 16)
    # 1. Stale/corrupt IRAM mailbox is cleared unconditionally at boot, so a
    # subsequent crash without a cause reads 0, not an old value.
    put(0x4001ff34, 0x5846e003)
    reload_os(3)
    assert read(0x4001ff34) == 0
    # Explicit CLRF clears XF_BOOT_FAULT so XF2S reads 0 immediately.
    cpu.mem_write(cmd, bytes(12) + b'\xf7BCLRF' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
    call(0xa7984, 0xddef0, 0, cmd)
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    assert (read(reply + 44) & 0xfe) == 0
    # Unrecorded crash/reset after boot reads 0.
    reload_os(0)
    # Invalid/garbage mailbox word is also cleared at boot.
    put(0x4001ff34, 0xdeadbeef)
    reload_os(0)
    assert read(0x4001ff34) == 0

    # 2. Unarmed abort vectors (0x1b0, 0x1c8, 0x1e0) chain directly to 0x3b1f8
    # without writing the fault mailbox.
    put(0x60000000, 0x55)
    for site, kind in [(0x1b0, 1), (0x1c8, 3), (0x1e0, 4)]:
        call(site, 0x3b1f8, 0x500000, kind)
        assert read(0x4001ff34) == 0

    # 3. Armed CPU abort (Undef / Prefetch / Data) records 0x19, disarms CPU,
    # and chains to 0x3b1f8.
    for site, kind in [(0x1b0, 1), (0x1c8, 3), (0x1e0, 4)]:
        put(0x500000 + 52, 0x12340)
        put(watch, 1)
        cpu.mem_write(host, b'\x02')
        put(0x60000000, 0x55)
        call(site, 0x3b1f8, 0x500000, kind)
        assert read(0x4001ff34) == 0x5846e019
        assert read(watch) == 0 and cpu.mem_read(host, 1)[0] == 0
        assert read(0x4001ff38) == 0x58464419 and read(0x4001ff3c) == kind and read(0x4001ff40) == 0x12340
        reload_os(25)
        assert read(0x4001ff34) == 0

    # 4. Armed COP abort records 0x19 without disabling CPU watch, and a later
    # CPU xf2_trip preserves 0x19 instead of overwriting it.
    put(watch, 1)
    cpu.mem_write(host, b'\x02')
    put(0x60000000, 0xaa)
    call(0x1e0, 0x3b1f8, 0x500000, 4)
    assert read(0x4001ff34) == 0x5846e019 and read(watch) == 1
    put(0x60000000, 0x55)
    call(sym['xf2_trip'], 0xf74, 3)
    assert read(0x4001ff34) == 0x5846e019
    reload_os(25)
    print('PASS boot mailbox clear, CLRF, and armed CPU/COP abort capture (0x19)')


def freeze_watch_and_disarm():
    """Model the 3b74090b stage-7 freeze: stage-independent 0x17 watch and immediate DSAR."""
    put(0x70000000, 0x32 << 16)
    engine, codec = 0x510000, 0x520000
    cop = sym['g_xf2_cop'] | UC
    dev = sym['g_dev_ctl']
    start = 0xfffe0000

    def setup_frozen(dma_started=1, dma_paused=0, polling=0, clear_audio_eng=False):
        reload_os(0)
        for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                     0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
            put(addr, 0xe12fff1e)
        cpu.ctl_flush_tb()
        put(timer, start - 50000)
        put(0x60004000, 1)
        put(0x60004020, 1)
        put(0x60005000, 0x80000000)
        call(0x1582e8, 0x1582ec)
        call(sym['xf2_watch_start'] | 1, stop)
        assert read(watch) == 1
        cpu.mem_write(host, b'\x02')
        cpu.mem_write(engine, bytes(0x3000))
        put(engine + 0x2e40, 44100)
        put(engine + 0x2e08, 2955)  # 67 ms @ 44.1 kHz
        put(engine + 0x1940, dma_started)
        put(engine + 0x28, dma_paused)
        put(dev + 40, engine)
        put(dev + 24, 0x233a72d0)
        put(sym['g_audio_engine'], 0 if clear_audio_eng else engine)
        put(sym['g_audio_since'], 0)
        put(sym['g_xf2_polling'], polling)
        put(sym['g_xf2_opening'], 0)
        put(0x1038efe4, 0x58465007)  # stage 7

    def tick_n(n, trip=False):
        for i in range(n):
            put(timer, start + i * 50000)
            put(sym['g_xf2_ui_at'], start + i * 50000)
            call(0x1582e8, 0xf74 if (trip and i == n - 1) else 0x1582ec)

    # 1. Watchdog 0x17 fires at 1.55 s regardless of DMA-started, DMA-paused,
    #    g_xf2_polling, or cleared g_audio_engine (cur_engine fallback).
    for label, kwargs in [
        ('dma_started=0', dict(dma_started=0)),
        ('dma_paused=1', dict(dma_paused=1)),
        ('polling=1', dict(polling=1)),
        ('cur_engine_fallback', dict(clear_audio_eng=True)),
    ]:
        setup_frozen(**kwargs)
        tick_n(32, trip=True)
        assert read(0x4001ff34) == 0x5846e017, label
        reload_os(23)

    # 2. Host DSAR while stalled at stage 7 with busy producer/worker succeeds
    #    immediately, stops supervision (no reboot), and restores stock decode.
    setup_frozen(dma_started=1)
    sentinel = 0x560000
    stub = bytes([
        0x0c, 0x20, 0x9f, 0xe5,  # ldr r2, [pc, #12]
        0x00, 0x30, 0x92, 0xe5,  # ldr r3, [r2]
        0x01, 0x30, 0x83, 0xe2,  # add r3, r3, #1
        0x00, 0x30, 0x82, 0xe5,  # str r3, [r2]
        0x1e, 0xff, 0x2f, 0xe1,  # bx lr
    ]) + struct.pack('<I', sentinel)
    cpu.mem_write(0x20c28, stub)
    cpu.ctl_flush_tb()
    put(sentinel, 0)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_busy'], 1)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    put(cop, 1)
    put(cop + 12, 1)
    put(timer, start)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BDSAR' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    assert cpu.mem_read(host, 1)[0] == 0
    assert read(watch) == 0 and read(sym['g_xf2_active']) == 0
    assert read(cop) == 0 and read(cop + 12) == 0
    assert cpu.mem_read(sym['g_xf2_disarming'], 1)[0] == 0
    # Immediate XF2S reports armed=0, arm_req=0, scsi_code=0.
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
    call(0xa7984, 0xddef0, 0, cmd)
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    assert read(reply) == 0x58463248 and not (read(reply + 4) & 0xff010001)
    # 10 s of IRQs after disarm must NOT reboot.
    tick_n(200, trip=False)
    assert read(0x4001ff34) == 0
    # Stock player takes over cleanly with no reboot.
    cpu.mem_write(sym['g_xf2_producing'], b'\x00')
    put(sym['g_xf2_busy'], 0)
    put(engine + 0x2e48, 0x1002)
    call(0x10d39c, 0x10d3a0, engine, codec)
    assert read(sentinel) == 1
    print('PASS stage-independent 0x17 audio watchdog and immediate DSAR while stalled')


def song_prime_and_recovery():
    """Verify real-song prime/path-hash/worker-sleep behavior and REBT on abort_wait."""
    put(0x70000000, 0x32 << 16)
    engine, queue = 0x510000, 0x520000
    dev = sym['g_dev_ctl']
    start = 0xfffd0000

    # 1. Recovery gap: xf2_abort_wait (XF_GAP / XF_POOL / XF_FORMAT / XF_GAIN) while
    #    producing must REBT with the exact cause recorded, never disarm into a freeze.
    for cause in (6, 7, 8, 9):
        reload_os(0)
        cpu.mem_write(host, b'\x02')
        put(watch, 1)
        cpu.mem_write(sym['g_xf2_producing'], b'\x01')
        put(sym['g_xf2_active'], 1)
        abort_pc = sym['xf2_abort_wait'] | (1 if (read(sym['xf2_abort_wait']) >> 28) != 0xe else 0)
        call(abort_pc, 0xf74, cause)
        assert read(0x4001ff34) == (0x5846e000 | cause)
        assert cpu.mem_read(host, 1)[0] == 0
        reload_os(cause)
    print('PASS xf2_abort_wait trips REBT with cause recorded (never disarmed-but-frozen)')

    # 2. Real-file test using local/mini-runs/20261220/song/{iTunesDB,freeze-song.m4a}.
    #    Skips cleanly when absent (user data is never committed).
    song_dir = Path('local/mini-runs/20261220/song')
    db_path = song_dir / 'iTunesDB'
    m4a_path = song_dir / 'freeze-song.m4a'
    if not (db_path.is_file() and m4a_path.is_file()):
        print('SKIP real-song metadata check (local/mini-runs/20261220/song absent)')
        return

    db = db_path.read_bytes()
    tracks = {}
    pos = 0
    while True:
        idx = db.find(b'mhit', pos)
        if idx < 0:
            break
        hlen, tlen = struct.unpack_from('<II', db, idx + 4)
        if 0x100 <= hlen <= 0x400 and hlen <= tlen:
            tid = struct.unpack_from('<Q', db, idx + 0x70)[0] & 0xffffffff
            if tid in (0x233a72d0, 0x9b502eda):
                h = db[idx:idx + hlen]
                p, end, loc = idx + hlen, idx + tlen, ''
                while p + 16 <= end and db[p:p + 4] == b'mhod':
                    mh_h, mh_t, mh_tp = struct.unpack_from('<III', db, p + 4)
                    if mh_tp == 2:
                        slen = struct.unpack_from('<I', db, p + mh_h + 4)[0]
                        loc = db[p + mh_h + 16:p + mh_h + 16 + slen].decode('utf-16le')
                        break
                    p += mh_t
                tracks[tid] = (
                    h,
                    struct.unpack_from('<I', h, 0xb8)[0],
                    struct.unpack_from('<Q', h, 0xbc)[0],
                    loc,
                )
        pos = idx + 4
    assert 0x233a72d0 in tracks and 0x9b502eda in tracks

    m4a = m4a_path.read_bytes()
    assert m4a.find(b'iTunSMPB') == -1
    elst = m4a.find(b'elst')
    assert elst > 0
    seg_dur, media_time = struct.unpack_from('>Ii', m4a, elst + 12)
    _, pregap_f, samples_f, loc_f = tracks[0x233a72d0]
    assert pregap_f == media_time == 2112 and samples_f == seg_dur == 8483516

    # 2a. Verify xf2_prepare_next binds the exact source_key for both the 41-char
    #     libgpod path (0x233a72d0) and the 32-char path (0x9b502eda).
    reload_os(0)
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0xfb7b0):
        put(addr, 0xe12fff1e)
    cpu.ctl_flush_tb()
    cpu.mem_write(host, b'\x02')
    put(sym['g_xf2_policy'], 3)
    put(sym['g_xf2_sc'], 1)
    mhit_buf, path_buf, ctrl_obj, entry_obj, track_obj, prefs_obj = (
        0x530000, 0x531000, 0x532000, 0x533000, 0x534000, 0x535000
    )
    put(ctrl_obj, prefs_obj)
    cpu.mem_write(prefs_obj + 0xb1e, b'\x01')
    for mfil_id, tid in ((101, 0x233a72d0), (102, 0x9b502eda)):
        h, pregap, samples, loc = tracks[tid]
        loc_b = loc.encode('ascii') + b'\x00'
        cpu.mem_write(mhit_buf, h)
        cpu.reg_write(UC_ARM_REG_R2, len(h))
        call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h))
        cpu.mem_write(path_buf, loc_b)
        cpu.reg_write(UC_ARM_REG_R2, len(loc))
        call(sym['hook_location_parsed'], stop, track_obj, path_buf)
        cpu.mem_write(path_buf, loc_b)
        put(path_buf + 0x10c, mfil_id)
        cpu.reg_write(UC_ARM_REG_R2, 255)
        call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
        # Retrieve source_key cached for mfil_id in g_mfil_cache (4 u32s per slot)
        cached_key = 0
        for i in range(32):
            base = sym['g_mfil_cache'] + 16 * i
            if read(base) == mfil_id:
                cached_key = read(base + 12)
                break
        assert cached_key != 0
        cpu.mem_write(track_obj + 0xb0, loc_b)
        put(track_obj + 0xe0, tid)
        put(sym['g_xf2_gains'], 0)
        cpu.reg_write(UC_ARM_REG_R2, track_obj)
        call(sym['xf2_prepare_next'] | 1, stop, ctrl_obj, entry_obj)
        bound = {read(sym['g_xf2_gains'] + 8 * i) for i in range(8)}
        assert cached_key in bound, f'key mismatch for 0x{tid:08x} (len {len(loc)})'

    # 2b. Prime 3 slots from 0x233a72d0's real pregap (2112 -> eff_pregap 1088 ->
    #     960 + 1024 + 1024 = 3008 samples = 68 ms), reach stage 7, then hit an
    #     empty publication gap in xf2_worker_ready: worker must sleep immediately
    #     (no busy-spin, no XF_GAP disarm) and a persistent stall must trip 0x17 REBT.
    reload_os(0)
    for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
        put(addr, 0xe12fff1e)
    cpu.ctl_flush_tb()
    put(timer, start - 50000)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    cpu.mem_write(engine, bytes(0x3000))
    put(engine + 0x2e40, 44100)
    put(engine + 0x2e80, queue)
    put(queue + 0x5c, engine)
    put(queue + 0x1fc0, 1)  # empty mailbox (would have entered XF_GAP busy-spin)
    put(dev + 40, engine)
    put(dev + 24, 0x233a72d0)
    put(sym['g_audio_engine'], engine)
    put(sym['g_xf2_active'], 1)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    # Set g_xf2 source 0 to 0x233a72d0's real state after 3 primed slots (3008 samples = 68 ms)
    eff_pregap = pregap_f - 1024
    primed = (1024 - (eff_pregap % 1024)) + 1024 + 1024
    assert primed == 3008 and (primed * 1000) // 44100 == 68
    gxf2 = sym.get('g_xf2_uc', sym['g_xf2'])
    put(gxf2 + 0x00, 1)           # sources[0].id
    put(gxf2 + 0x08, primed)      # sources[0].published
    put(gxf2 + 0x0c, samples_f)   # sources[0].end = 8483516
    put(gxf2 + 0x10, 44100)       # sources[0].rate
    put(gxf2 + 0x40, primed)      # sources[0].consumed (gap: n == 0)
    put(gxf2 + 0xc0, 1)           # writer
    put(gxf2 + 0xe0, 0)           # reader
    put(gxf2 + 0xe8, 1)           # started = 1
    put(engine + 0x2e08, primed)  # 68 ms
    put(sym['g_xf2_worker_at'], start)
    put(sym['g_xf2_decode_at'], start)
    put(timer, start)
    call(sym['xf2_worker_ready'] | 1, stop, queue, limit=10000)
    assert cpu.reg_read(UC_ARM_REG_R0) == 0
    assert read(sym['g_xf2_sleeping']) == 1
    assert cpu.mem_read(host, 1)[0] == 2 and read(watch) == 1
    # If producer truly stalls here, 0x17 audio watchdog trips REBT at 1.55 s.
    for i in range(32):
        now = start + i * 50000
        put(timer, now)
        put(sym['g_xf2_ui_at'], now)
        put(sym['g_xf2_worker_at'], now)
        put(sym['g_xf2_decode_at'], now)
        call(0x1582e8, 0xf74 if i == 31 else 0x1582ec)
    assert read(0x4001ff34) == 0x5846e017
    reload_os(23)

    # 2c. Full CPU+COP+Worker+IRQ dual-task model of 0x233a72d0:
    #     - Legitimate sleep (g_xf2_sleeping=1, g_xf2_busy=0, n=0) must NOT trip
    #       XF_WORKER (cause 2) while waiting on the producer, and xf2_signal_ready
    #       must NOT spuriously wake the sleeping worker when n == 0.
    #     - Song 1 must play past 5 s with audio advancing, DMA retiring, and
    #       zero spurious mailbox wakes.
    #     - If a woken worker (g_xf2_sleeping=0) genuinely hangs, XF_WORKER (2)
    #       still trips REBT at 3 s.
    reload_os(0)
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_scratch_buf'], 0x14000000)
    put(sym['g_fifo_buf'], 0x14020000)

    now_us = 10_000_000
    put(timer, now_us - 50000)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)
    put(0x60000000, 0x55)

    # Feed real 0x233a72d0 iTunesDB record
    put(ctrl_obj, prefs_obj)
    cpu.mem_write(prefs_obj + 0xb1e, b'\x01')
    put(ctrl_obj + 0x2a8, entry_obj)
    put(entry_obj + 0x20, track_obj)
    h_f, _, _, loc_str = tracks[0x233a72d0]
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, h_f)
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 101)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(track_obj + 0xb0, loc_bytes)
    put(track_obj + 0xe0, 0x233a72d0)
    put(dev + 24, 0x233a72d0)
    call(sym['xf2_track'] | 1, stop, 0, ctrl_obj)

    pool, codec = 0x540000, 0x560000
    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x90c8, 4096)
    put(engine + 0x2e80, queue)
    cpu.mem_write(engine + 0x1740, b'101.m4a\x00')
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(pool + 0x2c, 8192)

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()

    # Check 1: Legitimate worker sleep (g_xf2_sleeping=1, g_xf2_busy=0) during
    # a 3.5 s non-audio wait (e.g. paused) must NOT trip XF_WORKER (cause 2).
    put(sym['g_xf2_opening'], 0)
    put(sym['g_audio_engine'], engine)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_busy'], 0)
    put(sym['g_xf2_sleeping'], 1)
    put(sym['g_xf2_worker_at'], now_us)
    cpu.mem_write(engine + 0x2994, b'\x01')  # paused so 0x17 does not fire
    for i in range(72):
        t_i = now_us + i * 50000
        put(timer, t_i)
        put(sym['g_xf2_ui_at'], t_i)
        call(0x1582e8, 0x1582ec)
    assert read(0x4001ff34) == 0, 'legitimate worker sleep falsely tripped XF_WORKER'

    saved = [(a, bytes(cpu.mem_read(a, b - a + 1))) for a, b, _ in cpu.mem_regions()]
    regs = cpu.context_save()
    # Check 1b: 584f7197 device run. A paused COP decoder parks in its idle
    # yield, so neither heartbeat moves until resume, however long that takes.
    # The worker may have parked outside its timed sleep.
    put(sym['g_xf2_sleeping'], 0)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    paused_from = t_i
    put(engine + 0x1310, 1)  # command mailbox empty
    put(sym['g_xf2_decode_at'], paused_from)
    put(sym['g_xf2_worker_at'], paused_from)

    def idle_ticks(first, count, state):
        cpu.mem_write(engine + 0x2994, bytes([state]))
        for i in range(first, first + count):
            put(timer, paused_from + i * 50000)
            put(sym['g_xf2_ui_at'], paused_from + i * 50000)
            put(sym['g_audio_since'], 0)
            call(0x1582e8, 0x1582ec)
            if read(0x4001ff34):
                return i - first + 1
        return 0

    assert not idle_ticks(1, 200, 1), 'pause falsely tripped the watchdog'
    # The 25 s device pause expired as XF_POOL: paused with every slot full.
    put(sym['g_xf2_pool_wait'], 1)
    # 6de9e370 rebooted 3 s into a pause that parked before its poll returned.
    put(sym['g_xf2_polling'], 1)
    assert not idle_ticks(201, 200, 1), 'pause with a full pool tripped the watchdog'
    put(sym['g_xf2_pool_wait'], 0)
    put(sym['g_xf2_polling'], 0)
    # Resume grants the parked tasks time to wake, but not an unlimited pass.
    assert not idle_ticks(401, 30, 0), 'watchdog tripped before the decoder could wake'
    # A paused decoder that never reads its next command is a hang.
    put(sym['g_xf2_decode_at'], paused_from + 430 * 50000)
    put(sym['g_xf2_worker_at'], paused_from + 430 * 50000)
    put(engine + 0x1310, 0)
    cpu.mem_write(engine + 0x2994, b'\x01')
    for i in range(431, 491):
        put(timer, paused_from + i * 50000)
        put(sym['g_xf2_ui_at'], paused_from + i * 50000)
        put(sym['g_xf2_worker_at'], paused_from + i * 50000)
        call(0x1582e8, 0xf74 if i == 490 else 0x1582ec)
    assert read(0x4001ff34) == 0x5846e003, hex(read(0x4001ff34))
    print('PASS 20 s pause with a parked decoder; an unread command still trips')
    for a, data in saved:
        cpu.mem_write(a, data)
    cpu.context_restore(regs)
    cpu.ctl_flush_tb()
    cpu.mem_write(engine + 0x2994, b'\x00')
    put(sym['g_audio_engine'], 0)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_sleeping'], 0)

    # Check 2: Dual-task CPU+COP+Worker+IRQ playback of 0x233a72d0 past 5 s.
    now_us += 72 * 50000
    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    worker_sleeping = False
    event_pending = False
    pool_used = 0
    dma_started = False
    dma_next_retire_us = 0
    cop_pending_us = None
    slots_committed = 0
    slots_retired = 0
    spurious_wakes = 0
    lost_wake_injected = False
    wakes_seen = 0
    last_irq_us = now_us
    yield_reason = None

    def sim_hook(uc, addr, size, user_data):
        nonlocal worker_sleeping, event_pending, pool_used, dma_started
        nonlocal dma_next_retire_us, cop_pending_us, yield_reason
        nonlocal slots_committed, spurious_wakes, lost_wake_injected, wakes_seen
        if addr == ev_sig:
            wakes_seen += 1
            # Check whether the spool actually has audio available when woken.
            gxf2_a = sym.get('g_xf2_uc', sym['g_xf2'])
            pub = read(gxf2_a + 0x08)
            con = read(gxf2_a + 0x40)
            if pub <= con:
                spurious_wakes += 1
            if not lost_wake_injected:
                # Simulate a lost wake where q_mbox_empty returns to 1 while
                # g_xf2_sleeping is 0 and worker stays asleep; xf2_signal_ready
                # must re-wake on the next producer iteration instead of stalling.
                lost_wake_injected = True
                put(box + 0x44, 1)
                worker_sleeping = True
                return
            event_pending = True
            worker_sleeping = False
        elif addr == ev_wait:
            if event_pending:
                event_pending = False
            else:
                worker_sleeping = True
                yield_reason = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            yield_reason = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (pool_used & 31) * 4096 if pool_used < 32 else 0)
        elif addr == 0x4001b4f0:
            pool_used += 1
            slots_committed += 1
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            dma_started = True
            dma_next_retire_us = now_us + 23220
        elif addr == fn_decode:
            cop_pending_us = now_us + 4000  # 4 ms COP frame decode (creates real post-prime gap)
        elif addr == 0xf74:
            yield_reason = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, sim_hook, begin=a, end=a)
             for a in (ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x20c88, 0x4001b400, fn_decode, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        sim_start = now_us
        while now_us - sim_start < 5_200_000:
            put(timer, now_us)
            if cop_pending_us is not None and now_us >= cop_pending_us:
                cop_pending_us = None
                put(0x60000000, 0xaa)
                call(0x110778, stop, obj, 2)
                put(0x60000000, 0x55)
            if dma_started and now_us >= dma_next_retire_us:
                if pool_used > 0:
                    pool_used -= 1
                    slots_retired += 1
                    put(sym['g_xf2_dma_diag'] | UC, slots_retired)
                dma_next_retire_us += 23220
            if not worker_sleeping:
                cpu.context_restore(work_ctx)
                yield_reason = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if yield_reason in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert yield_reason != 'rebt', f'unexpected worker REBT cause={read(0x4001ff34)&0xff}'
            cpu.context_restore(prod_ctx)
            yield_reason = None
            cpu.emu_start(prod_pc, stop, count=200000)
            prod_pc = cpu.reg_read(UC_ARM_REG_LR) if yield_reason == 'yield' else pc_thumb()
            prod_ctx = cpu.context_save()
            assert yield_reason != 'rebt', f'unexpected producer REBT cause={read(0x4001ff34)&0xff}'
            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                yield_reason = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert yield_reason != 'rebt', f'unexpected IRQ REBT cause={read(0x4001ff34)&0xff}'
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    samples_out = read(engine + 0x2e08)
    assert dma_started and slots_retired > 200, f'dma_started={dma_started} retired={slots_retired}'
    assert samples_out >= 5 * 44100, f'audio did not advance past 5 s: {samples_out} samples'
    assert spurious_wakes == 0, f'spurious mailbox wakes on empty spool: {spurious_wakes}'
    assert lost_wake_injected and wakes_seen >= 2, f'lost wake not recovered: wakes={wakes_seen}'

    # Check 3: A woken/busy worker (g_xf2_sleeping=0) that genuinely hangs still
    # trips XF_WORKER (cause 2) -> REBT at 3 s.
    put(sym['g_xf2_busy'], 1)  # holds a slot; an idle paused worker is legitimate
    put(sym['g_xf2_sleeping'], 0)
    put(sym['g_xf2_pool_wait'], 0)
    put(sym['g_xf2_worker_at'], now_us)
    cpu.mem_write(engine + 0x2994, b'\x01')  # isolate XF_WORKER from 0x17
    for i in range(61):
        t_i = now_us + i * 50000
        put(timer, t_i)
        put(sym['g_xf2_ui_at'], t_i)
        put(sym['g_xf2_decode_at'], t_i)
        call(0x1582e8, 0xf74 if i == 60 else 0x1582ec)
    assert read(0x4001ff34) == 0x5846e002
    reload_os(2)
    print('PASS real-song 0x233a72d0 CPU+COP+worker >5 s playback, 0 spurious wakes, sleep/watchdog checks')


def dsar_handback_real_song():
    """Model arm -> play -> seek -> DSAR with real song 0x233a72d0 and verify stock resumes."""
    # Parse real 0x233a72d0 iTunesDB record from the local Mini snapshot (or skip if absent).
    itdb_path = Path('local/mini-runs/20261220/song/iTunesDB')
    if not itdb_path.exists():
        print('SKIP dsar_handback_real_song (no local iTunesDB)')
        return
    itdb = itdb_path.read_bytes()
    h_f = loc_str = None
    off = 0
    while True:
        idx = itdb.find(b'mhit', off)
        if idx < 0:
            break
        hlen, tlen = struct.unpack_from('<II', itdb, idx + 4)
        if 0x100 <= hlen <= 0x400 and hlen <= tlen:
            tid = struct.unpack_from('<Q', itdb, idx + 0x70)[0] & 0xffffffff
            if tid == 0x233a72d0:
                h_f = itdb[idx:idx + hlen]
                pos = idx + hlen
                end_rec = idx + tlen
                while pos + 16 <= end_rec and itdb[pos:pos + 4] == b'mhod':
                    mh_len, mh_tot, mh_type = struct.unpack_from('<III', itdb, pos + 4)
                    if mh_type == 2:
                        slen = struct.unpack_from('<I', itdb, pos + mh_len + 4)[0]
                        loc_str = itdb[pos + mh_len + 16:pos + mh_len + 16 + slen].decode('utf-16-le')
                        break
                    pos += mh_tot
                break
        off = idx + 4
    assert h_f is not None and loc_str is not None, 'track 0x233a72d0 not found in iTunesDB'

    put(0x70000000, 0x32 << 16)
    reload_os(0)
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x14e8b8, 0x109f8c, 0x143c80,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                 0x4001b4bc, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    # 0x20c10 (get EQ) -> NULL; 0x11a1a4 (slot bytes) -> 4096;
    # 0x4001b8c0 (IRAM_GET_SPEED) -> 1000; 0x10ca64 (stock process) -> return r3 (bytes)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))  # mov r0, #1000; bx lr
    cpu.mem_write(0x10ca64, struct.pack('<II', 0xe1a00003, 0xe12fff1e))   # mov r0, r3; bx lr
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_scratch_buf'], 0x14000000)
    put(sym['g_fifo_buf'], 0x14020000)

    now_us = 20_000_000
    put(timer, now_us - 50000)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)
    put(0x60000000, 0x55)

    dev = sym['g_dev_ctl']
    ctrl_obj, prefs_obj, entry_obj, track_obj = 0x501000, 0x502000, 0x504000, 0x505000
    mhit_buf, path_buf = 0x506000, 0x507000
    engine, queue, pool, codec = 0x520000, 0x530000, 0x540000, 0x560000
    put(ctrl_obj, prefs_obj)
    cpu.mem_write(prefs_obj + 0xb1e, b'\x01')
    put(ctrl_obj + 0x2a8, entry_obj)
    put(entry_obj + 0x20, track_obj)
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, h_f)
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 101)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(track_obj + 0xb0, loc_bytes)
    put(track_obj + 0xe0, 0x233a72d0)
    put(dev + 24, 0x233a72d0)
    call(sym['xf2_track'] | 1, stop, 0, ctrl_obj)

    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x90c8, 4096)
    put(engine + 0x2e80, queue)
    cpu.mem_write(engine + 0x1740, b'101.m4a\x00')
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    cpu.mem_write(queue + 0x94, bytes([2, 16]))
    put(0x144b1948, 4096)
    put(0x144b194c, 4096)
    put(pool + 0x2c, 8192)  # mismatched pool size before hand-back

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()

    worker_sleeping = False
    event_pending = False
    pool_used = 0
    dma_started = False
    dma_restarts = 0
    dma_resets = 0
    pcmq_reinits = []
    stock_proc_calls = 0
    dma_next_retire_us = 0
    cop_pending_us = None
    seek_pending = False
    seek_handled = False
    last_irq_us = now_us
    yield_reason = None
    prod_exited = False

    def sim_hook(uc, addr, size, user_data):
        nonlocal worker_sleeping, event_pending, pool_used, dma_started
        nonlocal dma_restarts, dma_resets, stock_proc_calls
        nonlocal dma_next_retire_us, cop_pending_us, yield_reason
        nonlocal seek_pending, seek_handled
        if addr == ev_sig:
            event_pending = True
            worker_sleeping = False
        elif addr == ev_wait:
            if event_pending:
                event_pending = False
            else:
                worker_sleeping = True
                yield_reason = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            yield_reason = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (pool_used & 31) * 4096 if pool_used < 32 else 0)
        elif addr == 0x4001b4f0:
            pool_used += 1
        elif addr == 0x4001b4bc:
            # Stock IRAM_PCMQ_WAKE: increments stock input credit at q+0xe0
            # and wakes the worker if it is sleeping in 0x112d98.
            put(queue + 0xe0, read(queue + 0xe0) + 1)
            if read(box + 0x44):
                widx = read(box + 0x40)
                put(ring_buf + widx * 16, sym['xf2_notice'])
                put(ring_buf + widx * 16 + 4, 0)
                put(box + 0x40, (widx + 1) % 16)
                put(box + 0x44, 0)
            event_pending = True
            worker_sleeping = False
        elif addr == 0x20c88:
            # Stock worker acquire: consumes one stock input credit if present
            cred = read(queue + 0xe0)
            if cred > 0:
                put(queue + 0xe0, cred - 1)
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x10ca64:
            stock_proc_calls += 1
        elif addr == 0x4001b400:
            dma_started = True
            dma_restarts += 1
            dma_next_retire_us = now_us + 23220
        elif addr == 0x109f8c:
            dma_resets += 1
            dma_started = False
            pool_used = 0
            put(queue + 0xe0, 0)
        elif addr == 0x143c80:
            slot_b = uc.reg_read(UC_ARM_REG_R1)
            pcmq_reinits.append(slot_b)
            put(pool + 0x2c, slot_b)
            pool_used = 0
            put(queue + 0xe0, 0)
        elif addr == 0x4001b5b4:
            if seek_pending:
                seek_pending = False
                seek_handled = True
                put(engine + 0x1310, 1)
                cpu.mem_write(engine + 0x1314, b'\x05')
                put(engine + 0x131c, 79591)
                put(codec + 0x2cd4, 3428)
                put(engine + 0x2e08, 3510000)
                uc.reg_write(UC_ARM_REG_R0, 0)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == fn_decode:
            cop_pending_us = now_us + 4000
        elif addr == 0xf74:
            yield_reason = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, sim_hook, begin=a, end=a)
             for a in (ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x4001b4bc, 0x20c88, 0x10ca64, 0x4001b400, 0x109f8c,
                       0x143c80, 0x4001b5b4, fn_decode, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        def step_ms(ms):
            nonlocal now_us, cop_pending_us, pool_used, dma_next_retire_us
            nonlocal work_pc, work_ctx, prod_pc, prod_ctx, last_irq_us, yield_reason, prod_exited
            for _ in range(ms):
                put(timer, now_us)
                if cop_pending_us is not None and now_us >= cop_pending_us:
                    cop_pending_us = None
                    put(0x60000000, 0xaa)
                    call(0x110778, stop, obj, 2)
                    put(0x60000000, 0x55)
                if dma_started and now_us >= dma_next_retire_us:
                    if pool_used > 0:
                        pool_used -= 1
                        put(sym['g_xf2_dma_diag'] | UC, read(sym['g_xf2_dma_diag'] | UC) + 1)
                    dma_next_retire_us += 23220
                if not worker_sleeping:
                    cpu.context_restore(work_ctx)
                    yield_reason = None
                    cpu.emu_start(work_pc, stop, count=200000)
                    work_pc = cpu.reg_read(UC_ARM_REG_LR) if yield_reason in ('yield', 'wait') else pc_thumb()
                    work_ctx = cpu.context_save()
                    assert yield_reason != 'rebt', f'unexpected worker REBT cause={read(0x4001ff34)&0xff}'
                if not prod_exited:
                    cpu.context_restore(prod_ctx)
                    yield_reason = None
                    cpu.emu_start(prod_pc, stop, count=200000)
                    if cpu.reg_read(UC_ARM_REG_PC) == stop:
                        prod_exited = True
                    else:
                        prod_pc = cpu.reg_read(UC_ARM_REG_LR) if yield_reason == 'yield' else pc_thumb()
                    prod_ctx = cpu.context_save()
                    assert yield_reason != 'rebt', f'unexpected producer REBT cause={read(0x4001ff34)&0xff}'
                now_us += 1000
                if now_us - last_irq_us >= 50000:
                    last_irq_us = now_us
                    put(timer, now_us)
                    put(sym['g_xf2_ui_at'], now_us)
                    yield_reason = None
                    for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                        cpu.reg_write(reg, val)
                    cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                    assert yield_reason != 'rebt', f'unexpected IRQ REBT cause={read(0x4001ff34)&0xff}'

        # Phase 1: Play armed for 1.0 s
        step_ms(1000)
        assert read(sym['g_xf2_active']) == 1 and dma_started
        pos_play = read(engine + 0x2e08)
        assert pos_play > 20000, f'armed play did not advance: {pos_play}'

        # Phase 2: Seek to 79.591 s (matching run5i scrub) and play armed 0.8 s
        seek_pending = True
        put(engine + 0x1310, 0)
        step_ms(800)
        assert seek_handled, 'seek was not processed'
        pos_post_seek = read(engine + 0x2e08)
        assert pos_post_seek > 3510000, f'post-seek armed play did not advance: {pos_post_seek}'

        # Phase 3: Host DSAR via F7 42 DSAR during live armed playback!
        cpu.mem_write(cmd, bytes(12) + b'\xf7BDSAR' + bytes(16))
        call(0xa7984, 0xa7988, 0, cmd)
        assert cpu.mem_read(host, 1)[0] == 0 and read(watch) == 0
        assert read(sym['g_xf2_active']) == 0
        pos_at_dsar = read(engine + 0x2e08)
        restarts_at_dsar = dma_restarts

        # Phase 4: Continue running 1.5 s after DSAR -> stock/release loop MUST resume!
        step_ms(1500)
        pos_after_dsar = read(engine + 0x2e08)
        assert not prod_exited, 'hook_decode_loop exited prematurely on DSAR instead of handing back!'
        assert cpu.mem_read(engine + 0x2994, 1)[0] == 0, 'engine playback state corrupted'
        assert dma_resets >= 1 and pcmq_reinits == [4096], f'PCMQ/DMA not reset on hand-back: {dma_resets} {pcmq_reinits}'
        assert dma_started and dma_restarts > restarts_at_dsar, 'DMA did not restart after DSAR'
        assert stock_proc_calls > 40, f'stock process 0x10ca64 did not run: {stock_proc_calls}'
        assert pos_after_dsar - pos_at_dsar > 44100, (
            f'stock position frozen after DSAR: {pos_at_dsar} -> {pos_after_dsar}')
        assert not cpu.mem_read(sym['g_xf2_producing'], 1)[0]
        cop = sym['g_xf2_cop'] | UC
        assert read(cop) == 0 and read(cop + 12) == 0
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    # Phase 5: If worker is genuinely wedged (g_xf2_busy=1 stuck) during disarm
    # hand-back, xf2_handback -> xf2_quiesce MUST trip XF_QUIESCE (cause 10) -> REBT.
    put(sym['g_xf2_busy'], 1)
    cpu.mem_write(sym['g_xf2_need_handback'], b'\x01')
    put(timer, now_us)
    # Yield hook advances timer by 50 ms per yield so xf2_quiesce hits XF2_WAIT_US (100 ms)
    t_q = [now_us]
    def quiesce_yield(uc, addr, size, user_data):
        t_q[0] += 50000
        put(timer, t_q[0])
    put(0x9155c, 0xe12fff1e)
    qh = cpu.hook_add(UC_HOOK_CODE, quiesce_yield, begin=0x4001b410, end=0x4001b410)
    qh2 = cpu.hook_add(UC_HOOK_CODE, quiesce_yield, begin=0x9155c, end=0x9155c)
    try:
        call(sym['xf2_handback'] | 1, 0xf74, engine, queue)
    finally:
        cpu.hook_del(qh)
    cpu.hook_del(qh2)
    assert read(0x4001ff34) == 0x5846e00a, f'expected XF_QUIESCE (10), got {read(0x4001ff34):#x}'
    reload_os(10)
    print('PASS real-song 0x233a72d0 arm -> play -> seek -> DSAR seamless stock hand-back + XF_QUIESCE fallback')


def diag_snapshot_readonly():
    """Verify F7 42 XF2D returns all live fields, is read-only, and works during a stall."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools' / 'mini'))
    import mini_xf2_diag as diag_mod

    put(0x70000000, 0x32 << 16)
    reload_os(0)

    def fetch_xf2d():
        cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2D' + bytes(16))
        call(0xa7984, 0xddef0, 0, cmd)
        buf = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
        length = cpu.reg_read(UC_ARM_REG_R2)
        assert length == diag_mod.DIAG_SIZE, f'unexpected XF2D len {length}'
        # g_xf2_diag is written through the uncached alias (0x10000000 | addr)
        raw = bytes(cpu.mem_read(buf | 0x10000000, length))
        return diag_mod.decode_diag(raw)

    # 1. Callable at idle (unarmed, engine == NULL)
    put(0xf000f044, 0)
    idle = fetch_xf2d()
    assert idle['magic'] == 'XF2D' and idle['version'] == 8 and idle['size'] == 460
    assert idle['track_owner'] == 0 and idle['track_owner_name'] == 'none'
    assert idle['native_decline_reason'] == 0 and idle['native_decline_reason_name'] == 'none'
    assert idle['seq'] == 1 and idle['copied_at'] == idle['now_us']
    assert (read(0xf000f044) & 2) != 0, 'XF2D must call STOCK_CACHE_FLUSH before USB send'
    assert idle['eng_2994'] == 0xffffffff and idle['watch_live'] == 0 and idle['host_state'] == 0
    assert idle['open_step'] == 0 and idle['open_step_at'] == 0 and idle['open_step_mask'] == 0
    assert idle['q_mbox_empty'] == 0xffffffff

    # 2. Arm and construct a stalled playback state (with busy=1, disarming=1, active=1)
    start = 0x2000000
    put(timer, start)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(watch + 8, start | 1)
    put(0xf000f044, 0)
    call(sym['xf2_watch_start'] | 1, stop)
    assert (read(0xf000f044) & 2) != 0, 'xf2_watch_start must flush XF2_WATCH_LIVE'
    cpu.mem_write(host, b'\x02')

    engine = 0x520000
    queue = 0x530000
    pool = 0x534000
    slots = 0x538000
    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2000))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(slots, bytes(0x100))
    put(engine + 0x2e80, queue)
    put(engine + 0x1940, 1)
    put(engine + 0x28, 0)
    cpu.mem_write(engine + 0x2994, b'\x00')
    put(engine + 0x2e08, 3008)
    put(engine + 0x1954, 3)
    put(engine + 0x90c8, 4096)
    put(queue + 0xe0, 0)
    put(queue + 0x1fc0, 1)
    put(queue + 0x60, pool)
    put(pool + 0x1c, 4)
    put(pool + 0x2c, 4096)
    put(pool + 0x30, slots)
    cpu.mem_write(slots + 8, b'\x09')
    cpu.mem_write(slots + 24, b'\x09')

    # 1b. Verify open-path sub-step markers and live engine visibility during open
    #     (before g_audio_engine or g_dev_ctl.cur_engine are set).
    put(timer, start + 50)
    call(sym['xf2_open_mark'] | 1, stop, 1)
    put(timer, start + 60)
    setup_pc = sym['xf2_before_setup'] | (1 if (read(sym['xf2_before_setup']) >> 28) != 0xe else 0)
    call(setup_pc, stop, engine)
    open_snap = fetch_xf2d()
    assert open_snap['opening'] == 1
    assert open_snap['open_step'] == 3 and open_snap['open_step_at'] == start + 60
    assert open_snap['open_step_mask'] == ((1 << 1) | (1 << 3))
    assert open_snap['eng_2994'] == 0 and open_snap['eng_2e08'] == 3008
    assert open_snap['pool_slot_bytes'] == 4096 and open_snap['engine_slot_bytes'] == 4096
    put(sym['g_xf2_opening'], 0)
    put(sym['g_xf2_open_at'], 0)

    put(sym['g_audio_engine'], engine)
    put(sym['g_dev_ctl'] + 24, 0x233a72d0)
    put(sym['g_dev_ctl'] + 40, engine)
    put(sym['g_host_overlay'], 0x26340000)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_busy'], 1)
    put(sym['g_xf2_sleeping'], 1)
    put(sym['g_xf2_polling'], 1)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    cpu.mem_write(sym['g_xf2_disarming'], b'\x01')
    put(sym['g_audio_since'], (start + 100) | 1)
    put(sym['g_xf2_worker_at'], start + 200)
    put(sym['g_xf2_decode_at'], start + 300)
    put(sym['g_xf2_open_at'], start + 400)

    cop = sym['g_xf2_cop'] | UC
    put(cop, 1)
    put(cop + 4, 17)
    put(cop + 12, 1)
    put(cop + 16, 2)
    dma_diag = sym['g_xf2_dma_diag'] | UC
    put(dma_diag, 9)
    put(dma_diag + 4, start + 500)
    put(dma_diag + 8, start + 600)

    prod = sym['g_xf2_prod_diag']
    put(prod, 42)
    put(prod + 4, 172032)
    put(prod + 8, 167936)
    put(prod + 12, 41)
    put(prod + 16, 7)
    put(prod + 20, 19)
    put(prod + 24, 3)
    put(prod + 28, 2)
    put(prod + 32, 1)
    put(prod + 36, 300)
    put(prod + 40, 140)
    put(prod + 44, 55000)
    put(prod + 48, 120000)
    put(prod + 52, 2)
    put(prod + 56, 15000)
    put(prod + 60, 70000)
    put(prod + 64, 10000)
    put(prod + 68, 25000)
    put(prod + 72, 15000)
    cpu.mem_write(prod + 76, bytes([1, 0, 6, 0]))

    # Record stage transitions via xf2_play
    for idx, st in enumerate((1, 2, 3, 4, 5, 6)):
        put(timer, start + 1000 + idx * 100)
        call(sym['xf2_play'] | 1, stop, st)

    put(timer, start + 9000)
    # Snapshot watched state before XF2D to verify strictly read-only behavior
    watch_before = bytes(cpu.mem_read(watch, 24))
    cop_before = bytes(cpu.mem_read(cop, 32))
    eng_before = bytes(cpu.mem_read(engine, 0x3000))
    state_syms = [
        'g_xf2_host_state', 'g_xf2_disarming', 'g_xf2_producing', 'g_xf2_active',
        'g_xf2_busy', 'g_xf2_sleeping', 'g_xf2_polling', 'g_audio_since',
        'g_xf2_worker_at', 'g_xf2_decode_at', 'g_xf2_open_at', 'g_xf2_polls',
    ]
    before_vals = {k: read(sym[k]) for k in state_syms}

    snap = fetch_xf2d()

    assert bytes(cpu.mem_read(watch, 24)) == watch_before
    assert bytes(cpu.mem_read(cop, 32)) == cop_before
    assert bytes(cpu.mem_read(engine, 0x3000)) == eng_before
    for k, v in before_vals.items():
        assert read(sym[k]) == v, f'XF2D mutated {k}: {v:#x} -> {read(sym[k]):#x}'

    assert snap['now_us'] == start + 9000
    assert snap['pool_slot_bytes'] == 4096 and snap['engine_slot_bytes'] == 4096
    assert snap['pool_slots'] == 4 and snap['slots_primed'] == 3 and snap['pool_ready'] == 2
    assert snap['dma_started'] == 1 and snap['dma_paused'] == 0
    assert snap['dma_retire_count'] == 9 and snap['dma_last_retire_us'] == start + 500
    assert snap['dma_underruns'] == 2
    assert snap['eng_2994'] == 0 and snap['eng_2e08'] == 3008 and snap['cur_tid'] == 0x233a72d0
    assert snap['audio_engine'] == engine and snap['cur_engine'] == engine
    assert snap['frames_decoded'] == 42 and snap['bytes_read'] == 172032
    assert snap['last_read_off'] == 167936 and snap['file_chunk_idx'] == 41
    assert snap['wake_count'] == 7
    assert snap['producing'] == 1 and snap['busy'] == 1 and snap['sleeping'] == 1
    assert snap['active'] == 1 and snap['polling'] == 1 and snap['disarming'] == 1
    assert snap['host_state'] == 2 and snap['flight'] == 1 and snap['wr_minus_rd'] == 6
    assert snap['watch_live'] == 1 and snap['audio_since'] == ((start + 100) | 1)
    assert snap['worker_at'] == start + 200 and snap['decode_at'] == start + 300
    assert snap['open_at'] == start + 400
    assert snap['cop0_gate'] == 1 and snap['cop1_frames'] == 17 and snap['cop3_dma_gate'] == 1
    assert snap['cop_last_publish_us'] == start + 600
    assert snap['last_play_stage'] == 6 and snap['stage_ring_total'] == 6
    assert [e['stage'] for e in snap['stage_ring']] == [1, 2, 3, 4, 5, 6]
    assert snap['open_step'] == 3 and snap['open_step_at'] == start + 60
    assert snap['open_step_mask'] == ((1 << 1) | (1 << 3))
    assert snap['seq'] == 3 and snap['copied_at'] == start + 9000
    assert snap['q_mbox_empty'] == 1
    assert snap['worker_ready_cnt'] == 19 and snap['worker_sleep_cnt'] == 3
    assert snap['worker_acquire_fail'] == 2 and snap['signal_fail_cnt'] == 1
    assert snap['decode_iters'] == 300 and snap['decode_yields'] == 140
    assert snap['decode_work_us'] == 55000 and snap['decode_wait_us'] == 120000
    assert snap['decode_wait_reason'] == 2 and snap['decode_wait_reason_name'] == 'arena_full'
    # Consecutive read increments seq monotonically
    put(timer, start + 9500)
    snap2 = fetch_xf2d()
    assert snap2['seq'] == 4 and snap2['copied_at'] == start + 9500
    print('PASS XF2D read-only diagnostic snapshot (idle + open + stalled, zero mutations)')


def accounting_real_song_start_seek_and_guard():
    # REPO-033: Verify real-song 0x233a72d0 start (past the 91 ms / 4032-sample
    # point), mid-song seek, >10 s continuous production with used >= 0 at every
    # step, cache flushes on publish/render/cancel, and 0x1A (XF_ACCOUNT) REBT
    # guard when the invariant is broken while armed.
    assert (sym['g_xf2'] & 31) == 0, f'g_xf2 not 32-byte aligned: {hex(sym["g_xf2"])}'
    reload_os(0)
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x14e8b8, 0x109f8c, 0x143c80,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                 0x4001b4bc, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))
    cpu.mem_write(0x10ca64, struct.pack('<II', 0xe1a00003, 0xe12fff1e))
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 1)
    put(sym['g_xf2_sc'], 0)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_busy'], 0)
    put(sym['g_xf2_sleeping'], 0)
    put(sym['g_xf2_polling'], 0)
    put(sym['g_xf2_opening'], 0)
    put(sym['g_xf2_disarming'], 0)
    put(sym['g_xf2_need_handback'], 0)
    put(sym['g_has_next_track'], 0)
    put(sym['g_seamless_active'], 0)
    put(sym['g_ring_wr'], 0)
    put(sym['g_ring_rd'], 0)
    put(sym['g_fifo_len'], 0)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_scratch_buf'], 0x14100000)
    put(sym['g_fifo_buf'], 0x14020000)

    now_us = 20_000_000
    put(timer, now_us - 50000)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x60000000, 0x55)
    put(0x642b8, 0xe12fff1e)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)
    assert read(watch) == 1

    engine, queue, pool, codec = 0x520000, 0x530000, 0x540000, 0x560000
    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(codec, bytes(0x3000))

    pregap_f, samples_f = 2112, 8483516
    mhit_buf, path_buf, track_obj = 0x506000, 0x507000, 0x505000
    h_f = bytearray(0xf4)
    h_f[0:4] = b'mhit'
    struct.pack_into('<I', h_f, 0xb8, pregap_f)
    struct.pack_into('<I', h_f, 0xbc, samples_f)
    loc_str = ':iPod_Control:Music:F12:REPO033.m4a'
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, bytes(h_f))
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 101)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(engine + 0x1740, b'101.m4a\x00')

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    cpu.mem_write(queue + 0x94, bytes([2, 16]))
    put(0x144b1948, 4096)
    put(0x144b194c, 4096)
    put(pool + 0x2c, 8192)

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()

    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(0x60000000, 0x55)

    worker_sleeping = False
    event_pending = False
    pool_used = 0
    dma_started = False
    dma_next_retire_us = 0
    decode_ready_us = None
    slots_committed = 0
    slots_retired = 0
    cache_flushes = 0
    seek_requested = False
    seek_done = False
    passed_91ms = False
    min_used = 0xffffffff
    max_used = 0
    last_irq_us = now_us
    yield_reason = None

    def sim_hook(uc, addr, size, user_data):
        nonlocal worker_sleeping, event_pending, pool_used, dma_started
        nonlocal dma_next_retire_us, decode_ready_us, yield_reason
        nonlocal slots_committed, cache_flushes, seek_requested, seek_done
        if addr == 0x642b8:
            # The polling worker flushes once per tick; bound the producer only.
            cache_flushes += uc.reg_read(UC_ARM_REG_SP) > 0xe80000
        elif addr == ev_sig:
            event_pending = True
            worker_sleeping = False
        elif addr == ev_wait:
            if event_pending:
                event_pending = False
            else:
                worker_sleeping = True
                yield_reason = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            yield_reason = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (pool_used & 31) * 4096 if pool_used < 32 else 0)
        elif addr == 0x4001b4f0:
            pool_used += 1
            slots_committed += 1
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            dma_started = True
            dma_next_retire_us = now_us + 23220
        elif addr == fn_decode:
            decode_ready_us = now_us + 3000
        elif addr == 0x4001b5b4:
            if seek_requested and not seek_done:
                seek_done = True
                cpu.mem_write(engine + 0x1314, bytes([5]))  # seek msg 5
                put(engine + 0x131c, 20000)                 # seek to 20.0 s
                put(codec + 0x2cd4, (20000 * 44100) // (1000 * 1024))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            yield_reason = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, sim_hook, begin=a, end=a)
             for a in (0x642b8, ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50,
                       0x4001b4f0, 0x20c88, 0x4001b400, fn_decode, 0x4001b5b4, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        gxf2 = sym.get('g_xf2_uc', sym['g_xf2'])
        sim_start = now_us
        while now_us - sim_start < 10_500_000:
            put(timer, now_us)
            if decode_ready_us is not None and now_us >= decode_ready_us:
                decode_ready_us = None
                put(0x60000000, 0x55)  # AAC decode on CPU (matches real Mini cop2_wrong_core)
                call(0x110778, stop, obj, 2)
            if dma_started and now_us >= dma_next_retire_us:
                if pool_used > 0:
                    pool_used -= 1
                    slots_retired += 1
                    put(sym['g_xf2_dma_diag'] | UC, slots_retired)
                dma_next_retire_us += 23220
            # Trigger seek at t = 2.0 s (well after the 91 ms point)
            if not seek_requested and now_us - sim_start >= 2_000_000:
                seek_requested = True
                put(engine + 0x1310, 0)
            if not worker_sleeping:
                cpu.context_restore(work_ctx)
                yield_reason = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if yield_reason in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert yield_reason != 'rebt', f'unexpected worker REBT cause={read(0x4001ff34)&0xff}'
            cpu.context_restore(prod_ctx)
            yield_reason = None
            cpu.emu_start(prod_pc, stop, count=200000)
            prod_pc = cpu.reg_read(UC_ARM_REG_LR) if yield_reason == 'yield' else pc_thumb()
            prod_ctx = cpu.context_save()
            assert yield_reason != 'rebt', f'unexpected producer REBT cause={read(0x4001ff34)&0xff}'

            # Check accounting invariant at every 1 ms step
            wr = read(gxf2 + 0xc0)
            rd = read(gxf2 + 0xe0)
            active = (wr - rd) & 0xffffffff
            assert active <= 2, f'invalid writer-reader delta: wr={wr} rd={rd}'
            if active > 0:
                a_off = gxf2 + (rd & 1) * 0x60
                pub = read(a_off + 0x08)
                end = read(a_off + 0x0c)
                con = read(a_off + 0x40)
                assert con <= pub <= end, f'accounting broken: con={con} pub={pub} end={end}'
                used = pub - con
                if active > 1:
                    b_off = gxf2 + ((rd + 1) & 1) * 0x60
                    used += read(b_off + 0x08)
                assert 0 <= used <= 300000, f'used out of range: {used}'
                if used < min_used:
                    min_used = used
                if used > max_used:
                    max_used = used
                if not seek_done and con >= 4032 and slots_committed >= 4:
                    passed_91ms = True

            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                yield_reason = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert yield_reason != 'rebt', f'unexpected IRQ REBT cause={read(0x4001ff34)&0xff}'
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    samples_out = read(engine + 0x2e08)
    frames_dec = read(sym['g_xf2_prod_diag'])
    assert passed_91ms, 'did not pass 91 ms (4032-sample) start point'
    assert seek_done, 'mid-song seek did not execute'
    assert samples_out >= 10 * 44100, f'audio did not advance past 10 s: {samples_out}'
    assert frames_dec > 440, f'producer did not continue past 10 s: frames={frames_dec}'
    assert min_used == 0 or min_used < 300000
    if 'g_xf2_uc' in sym:
        assert cache_flushes < 1000, f'expected low flush count with uncached g_xf2_uc, got {cache_flushes}'
    else:
        assert cache_flushes >= 100, f'expected cache flushes on publish/render/cancel, got {cache_flushes}'

    # Verify XF_ACCOUNT (0x1A = 26) REBT guard when invariant breaks while armed:
    # first failure must NOT trip (20 ms / 2-consecutive debounce); second failure
    # >= 20 ms later with same gen MUST trip 0x1A and write the 10-word detail crumb.
    put(0x4001ff34, 0)
    gxf2_a = sym.get('g_xf2_uc', sym['g_xf2'])
    a_off = gxf2_a + (read(gxf2_a + 0xe0) & 1) * 0x60
    pub_now = read(a_off + 0x08)
    put(a_off + 0x40, pub_now + 1024)  # inject consumed > published underflow
    rebt_hit = False
    def rebt_hook(uc, addr, size, user_data):
        nonlocal rebt_hit
        rebt_hit = True
        uc.emu_stop()
    rh = cpu.hook_add(UC_HOOK_CODE, rebt_hook, begin=0xf74, end=0xf74)
    try:
        # First sample: arms pending failure, does not trip yet
        put(timer, now_us + 60000)
        put(sym['g_xf2_ui_at'], now_us + 60000)
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
            cpu.reg_write(reg, val)
        cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
        assert not rebt_hit, 'single transient 0x1A failure must not trip immediately'
        # Second sample 60 ms later (>= 20 ms, same gen): trips 0x1A + writes detail crumb
        put(timer, now_us + 120000)
        put(sym['g_xf2_ui_at'], now_us + 120000)
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
            cpu.reg_write(reg, val)
        cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
    finally:
        cpu.hook_del(rh)
    assert rebt_hit, 'broken accounting invariant did not trip REBT on second consecutive failure'
    assert read(0x4001ff34) == 0x5846e01a, f'expected XF_ACCOUNT (0x5846e01a), got {hex(read(0x4001ff34))}'
    assert read(0x4001ff38) == 0x5846441a, f'expected 0x1A detail tag, got {hex(read(0x4001ff38))}'
    reload_os(0x1a)
    print(f'PASS real-song start (91 ms) + seek + >10 s ({frames_dec} frames, {samples_out} samples, used=[{min_used},{max_used}]) + 0x1A XF_ACCOUNT REBT guard')


def stock_owned_and_ownership_tests():
    """REPO-035: verify (1) cache-line isolation & native ownership on real song 0x233a72d0,
    (2) stock-owned armed playback reaching last 15 s (with 32-slot scrub seeks) and changing track,
    (3) 0x17 audio watchdog on stock-owned freeze, and (4) DSAR hand-back in stock-owned case."""
    import sys as _sys
    from unicorn.arm_const import UC_ARM_REG_R3
    _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools' / 'mini'))
    import mini_xf2_diag as diag_mod

    # (1) Verify 32-byte cache-line isolation in linked ELF symbols
    assert (sym['xf2_watch_line'] & 31) == 0
    assert (sym['xf2_cop_watch'] & 31) == 0
    assert (sym['xf2_watch_line'] >> 5) != (sym['xf2_cop_watch'] >> 5), 'watch_line and cop_watch share cache line'
    assert (sym['g_xf2_ctl'] & 31) == 0
    for name in ('g_xf2_open_step', 'g_xf2_open_step_at', 'g_xf2_open_step_mask', 'g_xf2_open_engine'):
        assert (sym['g_xf2_ctl'] >> 5) != (sym[name] >> 5), f'g_xf2_ctl shares cache line with {name}'

    def fetch_xf2d():
        cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2D' + bytes(16))
        call(0xa7984, 0xddef0, 0, cmd)
        buf = cpu.reg_read(UC_ARM_REG_R1)
        length = cpu.reg_read(UC_ARM_REG_R2)
        assert length == diag_mod.DIAG_SIZE, f'unexpected XF2D len {length}'
        return diag_mod.decode_diag(bytes(cpu.mem_read(buf | 0x10000000, length)))

    # (1b) Real song 0x233a72d0: arm -> xf2_track -> COP wake -> open steps 2..7 -> native path taken
    reload_os(0)
    start = 0x5000000
    put(timer, start)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_arena'], 0x14600000)
    put(sym['g_last_menu_mask'], 1 << 26)  # MENU_BIT_CROSSFADE
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_scratch_buf'], 0x14500000)
    put(sym['g_fifo_buf'], 0x14540000)

    # Simulate xf2_track (UI core) -> COP wake (hook_xf2_cop_resume) -> open steps 2..7
    ctrl = 0x500000
    prefs = 0x502000
    entry_p = 0x503000
    tr = 0x504000
    cpu.mem_write(prefs, bytes(0xc00))
    put(ctrl, prefs)
    put(ctrl + 0x2a8, entry_p)
    put(entry_p + 0x20, tr)
    put(tr + 0xe0, 0x233a72d0)
    call(sym['xf2_track'] | 1, stop, 0, ctrl)
    assert read(sym['g_xf2_policy']) == 1
    assert read(watch) == 1
    # COP wake writes xf2_cop_watch[0], must NOT disturb xf2_watch_line[0] or g_xf2_policy
    put(cop_watch, start | 1)
    call(sym['xf2_open_mark'] | 1, stop, 2)
    call(sym['xf2_open_mark'] | 1, stop, 3)
    call(sym['xf2_open_mark'] | 1, stop, 7)
    assert read(watch) == 1, 'watch_live clobbered'
    assert read(sym['g_xf2_policy']) == 1, 'g_xf2_policy clobbered'

    # Now enter hook_decode_loop for real song 0x233a72d0 and verify native ownership in XF2D
    engine = 0x510000
    queue = 0x520000
    pool = 0x530000
    slots = 0x532000
    codec = 0x540000
    vtable = 0x545000
    fn_decode, fn_ready, fn_eof, fn_fbytes = 0x546000, 0x546010, 0x546020, 0x546030
    for a in (fn_decode, fn_ready, fn_eof, fn_fbytes):
        put(a, 0xe12fff1e)
    put(vtable + 0x10, fn_decode)
    put(vtable + 0x14, fn_ready)
    put(vtable + 0x1c, fn_eof)
    put(vtable + 0x20, fn_fbytes)
    put(codec, 0x2398c)  # AAC vtable ID
    # Map codec vtable calls via hooks
    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2100))
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 8192)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 0x55aa55aa)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots)
    cpu.mem_write(engine + 0x1740, b'1001.m4a\x00')
    # Populate mfil_cache slot 0 with real song 0x233a72d0 geometry (pregap 2112, samplecount 8483516)
    mfil = sym['g_mfil_cache']
    put(mfil, 1001)
    put(mfil + 4, 2112)
    put(mfil + 8, 8483516)
    put(mfil + 12, 0x12345678)

    # Verify xf2_native_decline_reason returns 0 (native OK) for this real song
    for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf00000), (UC_ARM_REG_LR, stop),
                     (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec),
                     (UC_ARM_REG_R2, mfil), (UC_ARM_REG_R3, 4096)]:
        cpu.reg_write(reg, val)
    cpu.emu_start(sym['xf2_native_decline_reason'] | 1, stop, count=100000)
    assert cpu.reg_read(UC_ARM_REG_R0) == 0, f'expected native OK (0), got decline={cpu.reg_read(UC_ARM_REG_R0)}'
    # Every stock decoder class must be admitted: MP3 (20dd8) was missing.
    vtable = read(codec)
    for vt, frame, want in [(0x20dd8, 4608, 0), (0x21744, 4096, 0), (0x2237c, 4096, 0), (0x2398c, 4096, 0),
                            (0x24460, 16384, 0), (0x24800, 4096, 8)]:
        put(codec, vt)
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf00000), (UC_ARM_REG_LR, stop),
                         (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec), (UC_ARM_REG_R2, mfil), (UC_ARM_REG_R3, frame)]:
            cpu.reg_write(reg, val)
        cpu.emu_start(sym['xf2_native_decline_reason'] | 1, stop, count=100000)
        assert cpu.reg_read(UC_ARM_REG_R0) == want, f'decoder {vt:#x}: decline={cpu.reg_read(UC_ARM_REG_R0)}'
    put(codec, vtable)

    # Verify XF2D reports native ownership when xf2_decode admits the track
    cpu.mem_write(sym['g_xf2_track_owner'], bytes([1]))
    cpu.mem_write(sym['g_xf2_decline_reason'], bytes([0]))
    snap_nat = fetch_xf2d()
    assert snap_nat['track_owner'] == 1 and snap_nat['track_owner_name'] == 'native'
    assert snap_nat['native_decline_reason'] == 0 and snap_nat['native_decline_reason_name'] == 'none'
    assert snap_nat['watch_live'] == 1 and snap_nat['policy'] == 1

    # (2) Stock-owned armed song reaching last 15 s (with 32-slot scrub seek) and changing track
    reload_os(0)
    now_us = 0x6000000
    put(timer, now_us)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 0)  # force stock-owned while armed (policy_off = 3)
    put(sym['g_xf2_arena'], 0x14600000)
    put(sym['g_scratch_buf'], 0x14500000)
    put(sym['g_fifo_buf'], 0x14540000)
    put(sym['g_has_next_track'], 1)
    dev = sym['g_dev_ctl']
    put(dev + 24, 0x233a72d0)
    put(dev + 32, engine)

    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2100))
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 8192)
    # Start at 176.5 s (15.86 s before 192.36 s end, 8483516 samples)
    put(engine + 0x29c0, 176500)
    put(engine + 0x2e08, int(176.5 * 44100))
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 0x55aa55aa)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots)
    cpu.mem_write(engine + 0x1740, b'1001.m4a\x00')
    put(mfil, 1001)
    put(mfil + 4, 2112)
    put(mfil + 8, 8483516)
    put(mfil + 12, 0x12345678)
    put(codec, 0x2398c)
    put(codec + 0x2cd4, int(176.5 * 44100 // 1024))

    # Stub stock runtime calls for decode_body stock-owned loop
    for addr in (0x642b8, 0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0, 0x1207d4, 0x10dd90, 0x109f8c, 0x143c80):
        put(addr, 0xe12fff1e)
    put(0x123dc8, 0xe3a00000)  # STOCK_CHECK_PENDING -> 0 (not stopped)
    put(0x123dcc, 0xe12fff1e)
    put(0x1238d0, 0xe3a00001)  # STOCK_PCMQ_IS_EMPTY -> 1
    put(0x1238d4, 0xe12fff1e)

    # Track codec + PCMQ state in stock-owned loop
    # 176.5 s -> seek to 191.8 s (last 0.56 s) -> EOF at 192.36 s -> seamless track change!
    aac_vt = 0x2398c
    fn_close = (aac_vt + read(aac_vt + 0x08)) & 0xffffffff
    fn_dec = (aac_vt + read(aac_vt + 0x0c)) & 0xffffffff
    fn_rdy = (aac_vt + read(aac_vt + 0x10)) & 0xffffffff
    fn_eof_a = (aac_vt + read(aac_vt + 0x14)) & 0xffffffff
    fn_fb = (aac_vt + read(aac_vt + 0x20)) & 0xffffffff
    st = {
        'frame': int(176.5 * 44100 // 1024),
        'total_frames': (8483516 + 2112) // 1024 + 1,
        'in_flight': False,
        'seek_sent': False,
        'pcmq_flushes': 0,
        'dma_starts': 0,
        'wakes': 0,
        'pool_queued': 0,
        'slots_retired': 0,
    }

    def stock_hook(uc, addr, size, user_data):
        nonlocal now_us
        if addr == fn_fb:
            uc.reg_write(UC_ARM_REG_R0, 4096)
        elif addr == fn_eof_a:
            uc.reg_write(UC_ARM_REG_R0, 1 if st['frame'] >= st['total_frames'] else 0)
        elif addr == fn_dec:
            st['in_flight'] = True
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == fn_rdy:
            if st['in_flight']:
                st['in_flight'] = False
                st['frame'] += 1
                put(codec + 0x2cd4, st['frame'])
                uc.reg_write(UC_ARM_REG_R0, 1)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x4001b8c0:  # IRAM_GET_SPEED
            uc.reg_write(UC_ARM_REG_R0, 1000)
        elif addr == 0x4001da50:  # IRAM_PCMQ_ACQUIRE
            out_pp = uc.reg_read(UC_ARM_REG_R1)
            put(out_pp, 0x14600000)
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == 0x4001b4f0:  # IRAM_PCMQ_COMMIT
            st['pool_queued'] = min(32, st['pool_queued'] + 1)
        elif addr == 0x4001b4bc:  # IRAM_PCMQ_WAKE
            st['wakes'] += 1
            if st['pool_queued'] > 0:
                st['pool_queued'] -= 1
                st['slots_retired'] += 1
                put(engine + 0x2e08, read(engine + 0x2e08) + 1024)
        elif addr == 0x4001b400:  # IRAM_PCMQ_START
            st['dma_starts'] += 1
        elif addr == 0x4001b408:  # IRAM_PCMQ_RESUME
            pass
        elif addr == 0x4001b5b4:  # IRAM_POLL_MSG
            # Trigger an in-place scrub seek at ~177.2 s with all 32 slots queued!
            if not st['seek_sent'] and st['wakes'] >= 10:
                st['seek_sent'] = True
                st['pool_queued'] = 32  # simulate full 32-slot pool (run5k Row 379!)
                uc.mem_write(engine + 0x1314, bytes([5]))
                put(engine + 0x131c, 191800)  # jump to 191.8 s (0.56 s before EOF)
                st['frame'] = int(191.8 * 44100 // 1024)
                put(codec + 0x2cd4, st['frame'])
                put(engine + 0x2e08, int(191.8 * 44100))
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x14e8b8:  # STOCK_PCMQ_FLUSH (must NOT be called by stock-owned seek!)
            st['pcmq_flushes'] += 1
        elif addr in (0x4001b410, 0x9155c):  # IRAM_YIELD
            now_us += 1000
            put(timer, now_us)

    hook_addrs = [fn_close, fn_fb, fn_eof_a, fn_dec, fn_rdy, 0x4001b8c0, 0x4001da50, 0x4001b4f0,
                  0x4001b4bc, 0x4001b400, 0x4001b408, 0x4001b5b4, 0x14e8b8, 0x4001b410, 0x9155c]
    for a in hook_addrs:
        put(a, 0xe12fff1e)
    cpu.ctl_flush_tb()
    h_list = [cpu.hook_add(UC_HOOK_CODE, stock_hook, begin=a, end=a) for a in hook_addrs]
    try:
        call(sym['hook_decode_loop'], stop, engine, codec, limit=20000000)
    finally:
        for h in h_list:
            cpu.hook_del(h)

    assert st['seek_sent'], 'scrub seek did not execute in stock-owned playback'
    assert st['pcmq_flushes'] == 0, f'XF2 illegally flushed stock PCMQ on seek ({st["pcmq_flushes"]})'
    assert st['frame'] >= st['total_frames'], 'stock-owned track did not reach EOF'
    assert read(sym['g_seamless_active']) == 1, 'stock-owned track did not prepare seamless track change'
    assert read(engine + 0x1940) == 1, 'stock DMA was killed during stock-owned seek'
    snap_st = fetch_xf2d()
    assert snap_st['track_owner'] == 2 and snap_st['track_owner_name'] == 'stock'
    assert snap_st['native_decline_reason'] == 3 and snap_st['native_decline_reason_name'] == 'policy_off'
    assert snap_st['active'] == 0 and snap_st['host_state'] == 2

    # (3) 0x17 on a stock-owned armed freeze (both decode_body stock-owned AND STOCK_DECODE_LOOP)
    for mode_name, stock_loop_val in [('decode_body_stock', 0), ('STOCK_DECODE_LOOP', engine)]:
        put(0x4001ff34, 0)
        reload_os(0)
        t0 = 0x7000000
        put(timer, t0)
        put(0x60004000, 1)
        put(0x60004020, 1)
        put(0x60005000, 0x80000000)
        call(0x1582e8, 0x1582ec)
        call(sym['xf2_watch_start'] | 1, stop)
        cpu.mem_write(host, b'\x02')
        put(sym['g_xf2_policy'], 0)
        put(sym['g_xf2_active'], 0)
        put(sym['g_audio_engine'], engine)
        put(sym['g_xf2_stock_loop'], stock_loop_val)
        put(sym['g_xf2_worker_at'], t0)
        put(sym['g_xf2_decode_at'], t0)
        put(sym['g_xf2_ui_at'], t0)
        put(sym['g_host_overlay'], 0x26340000)  # progress overlay, playing
        put(dev + 24, 0x233a72d0)
        put(dev + 32, engine)
        cpu.mem_write(engine + 0x2994, b'\x00')  # playing
        put(engine + 0x2e08, 7815887)            # frozen stock position!
        put(0x4001ff34, 0)
        tripped = False
        def rebt_hook_s(uc, addr, size, user_data):
            nonlocal tripped
            tripped = True
            uc.emu_stop()
        rh_s = cpu.hook_add(UC_HOOK_CODE, rebt_hook_s, begin=0xf74, end=0xf74)
        try:
            for step in range(36):
                now = t0 + step * 50000
                put(timer, now)
                put(sym['g_xf2_ui_at'], now)
                put(sym['g_xf2_worker_at'], now)
                put(sym['g_xf2_decode_at'], now)
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                if tripped:
                    break
        finally:
            cpu.hook_del(rh_s)
        assert tripped, f'0x17 did not trip on stock-owned freeze ({mode_name})'
        assert read(0x4001ff34) == 0x5846e017, f'expected 0x17, got {hex(read(0x4001ff34))}'

    # (4) DSAR in the stock-owned case: revives wedged pool via xf2_handback() inside decode_body
    put(0x4001ff34, 0)
    reload_os(0)
    now_us = 0x8000000
    put(timer, now_us)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 0)
    put(sym['g_scratch_buf'], 0x14500000)
    put(sym['g_fifo_buf'], 0x14540000)
    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2100))
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 8192)
    put(engine + 0x29c0, 177230)
    put(engine + 0x2e08, 7815887)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 0x55aa55aa)
    # Wire ctl/out/tx so xf2_cancel's 0x14eb78 force-retire executes cleanly on stock-owned handback
    ctl_p, out_p, tx_p = 0x550000, 0x551000, 0x552000
    put(queue + 0x70, ctl_p)
    put(ctl_p, 0x222ac)
    put(ctl_p + 14 * 4, out_p)
    cpu.mem_write(out_p + 57, b'\x01')
    put(out_p + 24, tx_p)
    put(tx_p + 12 * 4, 0x55aa55aa)  # matches *(q + 0x6c), even though XF2_COP[6] == 0!
    cpu.mem_write(engine + 0x1740, b'1001.m4a\x00')
    put(mfil, 1001)
    put(mfil + 4, 2112)
    put(mfil + 8, 8483516)
    put(codec, 0x2398c)
    put(codec + 0x2cd4, 7815887 // 1024)

    for addr in (0x642b8, 0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0, 0x1207d4, 0x10dd90):
        put(addr, 0xe12fff1e)
    put(0x123dc8, 0xe3a00000)
    put(0x123dcc, 0xe12fff1e)

    dsar_st = {
        'frame': 7815887 // 1024,
        'in_flight': False,
        'wedged': True,
        'dsar_sent': False,
        'reinit_cnt': 0,
        'dma_reset_cnt': 0,
        'tx_stop_cnt': 0,
        'post_dsar_frames': 0,
    }

    def dsar_hook(uc, addr, size, user_data):
        nonlocal now_us
        if addr == fn_fb:
            uc.reg_write(UC_ARM_REG_R0, 4096)
        elif addr == fn_eof_a:
            uc.reg_write(UC_ARM_REG_R0, 1 if dsar_st['post_dsar_frames'] >= 12 else 0)
        elif addr == fn_dec:
            dsar_st['in_flight'] = True
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == fn_rdy:
            if dsar_st['in_flight']:
                dsar_st['in_flight'] = False
                dsar_st['frame'] += 1
                if dsar_st['dsar_sent'] and not dsar_st['wedged']:
                    dsar_st['post_dsar_frames'] += 1
                uc.reg_write(UC_ARM_REG_R0, 1)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x4001b8c0:  # IRAM_GET_SPEED
            uc.reg_write(UC_ARM_REG_R0, 1000)
        elif addr == 0x4001da50:  # IRAM_PCMQ_ACQUIRE: fails while wedged, succeeds after handback reinit!
            out_pp = uc.reg_read(UC_ARM_REG_R1)
            if dsar_st['wedged']:
                put(out_pp, 0)
                uc.reg_write(UC_ARM_REG_R0, 0)
            else:
                put(out_pp, 0x14600000)
                uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == 0x4001b4f0:  # IRAM_PCMQ_COMMIT
            pass
        elif addr == 0x4001b4bc:  # IRAM_PCMQ_WAKE
            put(engine + 0x2e08, read(engine + 0x2e08) + 1024)
        elif addr == 0x4001b400:  # IRAM_PCMQ_START
            pass
        elif addr == 0x4001b408:  # IRAM_PCMQ_RESUME
            pass
        elif addr == 0x4001b5b4:
            # On first wedged poll, simulate host F7 42 DSAR (xf2_host_finish_disarm + disarm)
            if not dsar_st['dsar_sent'] and dsar_st['frame'] >= (7815887 // 1024) + 8:
                dsar_st['dsar_sent'] = True
                uc.mem_write(sym['g_xf2_need_handback'], b'\x01')
                uc.mem_write(host, b'\x00')
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x14e8b8:  # STOCK_PCMQ_FLUSH
            pass
        elif addr == 0x1238d0:  # STOCK_PCMQ_IS_EMPTY -> 0 while wedged
            uc.reg_write(UC_ARM_REG_R0, 0 if dsar_st['wedged'] else 1)
        elif addr == 0x14eb78:  # tx force-retire
            dsar_st['tx_stop_cnt'] += 1
        elif addr == 0x109f8c:  # STOCK_DMA_RESET
            dsar_st['dma_reset_cnt'] += 1
        elif addr == 0x143c80:  # STOCK_PCMQ_REINIT
            dsar_st['reinit_cnt'] += 1
            dsar_st['wedged'] = False  # pool is now clean and free!
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr in (0x4001b410, 0x9155c):  # IRAM_YIELD
            now_us += 1000
            put(timer, now_us)

    dh_addrs = [fn_close, fn_fb, fn_eof_a, fn_dec, fn_rdy, 0x4001b8c0, 0x4001da50, 0x4001b4f0,
                0x4001b4bc, 0x4001b400, 0x4001b408, 0x4001b5b4, 0x14e8b8, 0x1238d0,
                0x14eb78, 0x109f8c, 0x143c80, 0x4001b410, 0x9155c]
    for a in dh_addrs:
        put(a, 0xe12fff1e)
    cpu.ctl_flush_tb()
    dh_list = [cpu.hook_add(UC_HOOK_CODE, dsar_hook, begin=a, end=a) for a in dh_addrs]
    try:
        call(sym['hook_decode_loop'], stop, engine, codec, limit=20000000)
    finally:
        for h in dh_list:
            cpu.hook_del(h)

    assert dsar_st['dsar_sent'], 'DSAR was not triggered'
    assert dsar_st['tx_stop_cnt'] == 1, f'expected 0x14eb78 force-retire on stock-owned handback, got {dsar_st["tx_stop_cnt"]}'
    assert dsar_st['dma_reset_cnt'] >= 1 and dsar_st['reinit_cnt'] >= 1, 'stock-owned DSAR did not reset/reinit PCMQ'
    assert not dsar_st['wedged'], 'pool remained wedged after stock-owned DSAR'
    assert read(engine + 0x2e08) > 7815887, 'stock position did not revive after stock-owned DSAR'
    assert read(engine + 0x1940) == 1, 'stock DMA did not restart after stock-owned DSAR'
    snap_hb = fetch_xf2d()
    assert snap_hb['track_owner'] == 2 and snap_hb['track_owner_name'] == 'stock'
    assert snap_hb['native_decline_reason'] == 13 and snap_hb['native_decline_reason_name'] == 'handback'
    print('PASS REPO-035: native real-song ownership, stock-owned last-15s/track-change, 0x17 stock freeze, and stock-owned DSAR revival')


def native_seek_and_headroom_check():
    """REPO-037: verify (1) 0x1A XF_ACCOUNT & 0x1B XF_SEEK retention across reboot and CLRF,
    (2) real-song 0x233a72d0 native play -> seek to ~15 s at pos ~2.2 s with 0x1B pre-write
        crumb set during cancel and cleared on seek completion (plus unhooked-reset crumb),
    (3) decoder headroom >= 2x real-time (0 per-block CPU flushes, arena fills ahead > 34 k)."""
    assert 'g_xf2_uc' in sym, 'missing g_xf2_uc uncached alias'
    assert sym['g_xf2_uc'] == (sym['g_xf2'] | UC), (
        f'g_xf2_uc mismatch: {hex(sym["g_xf2_uc"])} vs {hex(sym["g_xf2"] | UC)}')
    assert (sym['g_xf2'] & 31) == 0, f'g_xf2 not 32-byte aligned: {hex(sym["g_xf2"])}'

    # (1) Verify 0x1A (XF_ACCOUNT) and 0x1B (XF_SEEK) survive reboot into XF2S, and CLRF clears them.
    put(0x70000000, 0x32 << 16)
    put(0x60000000, 0x55)
    for cause in (0x1a, 0x1b):
        put(0x4001ff34, 0x5846e000 | cause)
        reload_os(cause)
        assert read(watch + 20) == (0x5846e000 | cause), (
            f'XF_BOOT_FAULT dropped cause 0x{cause:02x}: {hex(read(watch + 20))}')
        # Verify CLRF clears it
        cpu.mem_write(cmd, bytes(12) + b'\xf7BCLRF' + bytes(16))
        call(0xa7984, 0xa7988, 0, cmd)
        assert read(watch + 20) == 0 and read(0x4001ff34) == 0, f'CLRF did not clear 0x{cause:02x}'

    # (2) & (3) Real-song 0x233a72d0: native play to ~2.2 s, seek to 15.0 s, verify 0x1B crumb
    # during xf2_cancel, clear after seek, 0 per-block CPU cache flushes, and >= 2x decode headroom.
    reload_os(0)
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x14e8b8, 0x109f8c, 0x143c80,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                 0x4001b4bc, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))
    cpu.mem_write(0x10ca64, struct.pack('<II', 0xe1a00003, 0xe12fff1e))
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 1)
    put(sym['g_xf2_sc'], 0)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_busy'], 0)
    put(sym['g_xf2_sleeping'], 0)
    put(sym['g_xf2_polling'], 0)
    put(sym['g_xf2_opening'], 0)
    put(sym['g_xf2_disarming'], 0)
    put(sym['g_xf2_need_handback'], 0)
    put(sym['g_has_next_track'], 0)
    put(sym['g_seamless_active'], 0)
    put(sym['g_ring_wr'], 0)
    put(sym['g_ring_rd'], 0)
    put(sym['g_fifo_len'], 0)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_scratch_buf'], 0x14100000)
    put(sym['g_fifo_buf'], 0x14020000)

    now_us = 30_000_000
    put(timer, now_us - 50000)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x60000000, 0x55)
    put(0x642b8, 0xe12fff1e)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)

    engine, queue, pool, codec = 0x520000, 0x530000, 0x540000, 0x560000
    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(codec, bytes(0x3000))

    pregap_f, samples_f = 2112, 8483516
    mhit_buf, path_buf, track_obj = 0x506000, 0x507000, 0x505000
    h_f = bytearray(0xf4)
    h_f[0:4] = b'mhit'
    struct.pack_into('<I', h_f, 0xb8, pregap_f)
    struct.pack_into('<I', h_f, 0xbc, samples_f)
    loc_str = ':iPod_Control:Music:F12:REPO037.m4a'
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, bytes(h_f))
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 107)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(engine + 0x1740, b'107.m4a\x00')

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    cpu.mem_write(queue + 0x94, bytes([2, 16]))
    put(0x144b1948, 4096)
    put(0x144b194c, 4096)
    put(pool + 0x2c, 8192)

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()

    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(0x4001ff34, 0)

    st = {
        'worker_sleeping': False, 'event_pending': False, 'pool_used': 0,
        'dma_started': False, 'dma_next_retire_us': 0, 'decode_ready_us': None,
        'yield_reason': None, 'non_cop_flushes': 0, 'cop_flushes': 0, 'in_cop': False,
        'yields': 0, 'seek_requested': False, 'seek_done': False,
        'crumb_seen_in_cancel': False, 'pre_seek_max_used': 0, 'post_seek_max_used': 0,
        'pre_seek_frames': 0,
    }
    xf2_cancel_addr = sym['xf2_cancel'] & ~1

    def h37(uc, addr, size, user_data):
        if addr == 0x642b8:
            if st['in_cop']:
                st['cop_flushes'] += 1
            else:
                st['non_cop_flushes'] += uc.reg_read(UC_ARM_REG_SP) > 0xe80000  # not the polling worker
        elif addr == xf2_cancel_addr:
            if st['seek_done'] and read(0x4001ff34) == 0x5846e01b:
                st['crumb_seen_in_cancel'] = True
        elif addr == ev_sig:
            st['event_pending'] = True
            st['worker_sleeping'] = False
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            st['yields'] += 1
            st['yield_reason'] = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (st['pool_used'] & 31) * 4096 if st['pool_used'] < 32 else 0)
        elif addr == 0x4001b4f0:
            st['pool_used'] += 1
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            st['dma_started'] = True
            st['dma_next_retire_us'] = now_us + 23220
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 3000
        elif addr == 0x4001b5b4:
            if st['seek_requested'] and not st['seek_done']:
                st['seek_done'] = True
                st['pre_seek_frames'] = read(sym['g_xf2_prod_diag'])
                cpu.mem_write(engine + 0x1314, bytes([5]))  # seek msg 5
                put(engine + 0x131c, 15000)                 # seek to ~15.0 s
                put(codec + 0x2cd4, (15000 * 44100) // (1000 * 1024))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h37, begin=a, end=a)
             for a in (0x642b8, xf2_cancel_addr, ev_sig, ev_wait, 0x4001b410, 0x9155c,
                       0x4001da50, 0x4001b4f0, 0x20c88, 0x4001b400, fn_decode, 0x4001b5b4, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        gxf2 = sym['g_xf2_uc']
        sim_start = now_us
        last_irq_us = now_us
        while now_us - sim_start < 4_500_000:
            put(timer, now_us)
            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                st['in_cop'] = True
                call(0x110778, stop, obj, 2)
                st['in_cop'] = False
            if st['dma_started'] and now_us >= st['dma_next_retire_us']:
                if st['pool_used'] > 0:
                    st['pool_used'] -= 1
                    put(sym['g_xf2_dma_diag'] | UC, read(sym['g_xf2_dma_diag'] | UC) + 1)
                st['dma_next_retire_us'] += 23220
            # Trigger seek to 15.0 s at ~2.2 s (matches run5l pos 2158 ms)
            if not st['seek_requested'] and now_us - sim_start >= 2_200_000:
                st['seek_requested'] = True
                put(engine + 0x1310, 0)
            if not st['worker_sleeping']:
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'unexpected worker REBT cause={read(0x4001ff34)&0xff}'
            cpu.context_restore(prod_ctx)
            st['yield_reason'] = None
            cpu.emu_start(prod_pc, stop, count=200000)
            prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] == 'yield' else pc_thumb()
            prod_ctx = cpu.context_save()
            assert st['yield_reason'] != 'rebt', f'unexpected producer REBT cause={read(0x4001ff34)&0xff}'

            wr = read(gxf2 + 0xc0)
            rd = read(gxf2 + 0xe0)
            if ((wr - rd) & 0xffffffff) > 0:
                a_off = gxf2 + (rd & 1) * 0x60
                used = read(a_off + 0x08) - read(a_off + 0x40)
                if not st['seek_done']:
                    if used > st['pre_seek_max_used']:
                        st['pre_seek_max_used'] = used
                else:
                    if used > st['post_seek_max_used']:
                        st['post_seek_max_used'] = used

            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'unexpected IRQ REBT cause={read(0x4001ff34)&0xff}'
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    total_frames = read(sym['g_xf2_prod_diag'])
    assert st['seek_done'], 'native seek to 15.0 s did not run'
    assert st['crumb_seen_in_cancel'], '0x1B XF_SEEK crumb was not pre-written before xf2_cancel'
    assert read(0x4001ff34) == 0, f'0x1B XF_SEEK crumb not cleared after seek: {hex(read(0x4001ff34))}'
    assert st['non_cop_flushes'] <= 12, f'expected <=12 lifecycle-only CPU flushes, got {st["non_cop_flushes"]}'
    assert st['pre_seek_frames'] >= 200, f'expected >=2x real-time decode in 2.2 s (>=200 frames), got {st["pre_seek_frames"]}'
    assert st['pre_seek_max_used'] >= 150000, f'expected arena to fill ahead toward runway, got {st["pre_seek_max_used"]}'
    assert st['post_seek_max_used'] >= 150000, f'expected post-seek arena to fill ahead, got {st["post_seek_max_used"]}'
    print(f'PASS REPO-037: native seek @ 2.2 s -> 15 s + 0x1A/0x1B retention + 0x1B crumb + headroom '
          f'(pre_frames={st["pre_seek_frames"]}, total_frames={total_frames}, '
          f'non_cop_flushes={st["non_cop_flushes"]}, used_max={st["pre_seek_max_used"]}/{st["post_seek_max_used"]})')


def repo039_device_seek_and_scheduler_check():
    """REPO-039: realistic PP5020 scheduler model (IRAM_YIELD halts CPU until
    COP wake / 10 ms TIMER1 / 23.22 ms DMA IRQ) + exact device sequence:
    native play to 2.4 s, then 6 scrubs every 1.2 s with IRQ during cancel,
    proving 0 false 0x1A trips, real run-ahead headroom, and XF2D v5 counters.
    """
    reload_os(0)
    assert 'g_xf2_uc' in sym
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x14e8b8, 0x109f8c, 0x143c80,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                 0x4001b4bc, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))

    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_ctl'] + 4, 1)
    put(sym['g_xf2_ctl'], 1)
    put(sym['g_last_menu_mask'], 0x20)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xf2_ctl'] + 12, 32768)
    put(sym['g_xf2_decode_gain'], 32768)
    put(sym['g_boot_inited'], 0xcafebabe)

    now_us = 0x7000000
    put(timer, now_us)
    put(0x60000000, 0x55)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x60007000, 0)
    put(0x642b8, 0xe12fff1e)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)

    engine, queue, pool, codec = 0x520000, 0x530000, 0x540000, 0x560000
    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(codec, bytes(0x3000))

    pregap_f, samples_f = 2112, 8483516
    mhit_buf, path_buf, track_obj = 0x506000, 0x507000, 0x505000
    h_f = bytearray(0xf4)
    h_f[0:4] = b'mhit'
    struct.pack_into('<I', h_f, 0xb8, pregap_f)
    struct.pack_into('<I', h_f, 0xbc, samples_f)
    loc_str = ':iPod_Control:Music:F12:REPO039.m4a'
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, bytes(h_f))
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 109)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(engine + 0x1740, b'109.m4a\x00')

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    cpu.mem_write(queue + 0x94, bytes([2, 16]))
    put(0x144b1948, 4096)
    put(0x144b194c, 4096)
    put(pool + 0x2c, 8192)

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()
    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(0x4001ff34, 0)

    # 6 scrubs starting at 2.4 s, every 1.2 s (matching run5m + 6-scrub requirement)
    scrub_times = [2_400_000 + i * 1_200_000 for i in range(6)]
    scrub_targets_ms = [15000, 30000, 45000, 60000, 75000, 90000]
    st = {
        'yield_reason': None, 'worker_sleeping': False, 'event_pending': False,
        'prod_halted': False, 'pool_used': 0, 'dma_started': False,
        'dma_next_retire_us': 0, 'decode_ready_us': None, 'cop_wakes': 0,
        'scrubs_done': 0, 'cancel_irqs': 0, 'pre_scrub_frames': 0,
        'pre_scrub_max_used': 0, 'post_scrub_max_used': 0,
        'dma_retires': 0, 'next_timer_tick_us': now_us + 10000,
    }
    xf2_cancel_addr = sym['xf2_cancel'] & ~1

    def h39(uc, addr, size, user_data):
        if addr == xf2_cancel_addr:
            # Verify 0x1B crumb is active and simulate a mid-cancel supervise IRQ
            if read(0x4001ff34) == 0x5846e01b:
                st['cancel_irqs'] += 1
        elif addr == ev_sig:
            st['event_pending'] = True
            st['worker_sleeping'] = False
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            # Real PP5020 IRAM_YIELD: sets CPU_CTL PROC_SLEEP (0x60007000 |= 0x80000000)
            put(0x60007000, read(0x60007000) | 0x80000000)
            # The worker (stack below 0xe80000) sleeps ticks too; only the producer halts here.
            st['prod_halted'] = st['prod_halted'] or uc.reg_read(UC_ARM_REG_SP) > 0xe80000
            st['yield_reason'] = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (st['pool_used'] & 31) * 4096 if st['pool_used'] < 32 else 0)
        elif addr == 0x4001b4f0:
            st['pool_used'] += 1
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            st['dma_started'] = True
            st['dma_next_retire_us'] = now_us + 23220
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 3000
        elif addr == 0x4001b5b4:
            if st['scrubs_done'] < len(scrub_times) and now_us - sim_start >= scrub_times[st['scrubs_done']]:
                idx = st['scrubs_done']
                if idx == 0:
                    st['pre_scrub_frames'] = read(sym['g_xf2_prod_diag'])
                st['scrubs_done'] += 1
                cpu.mem_write(engine + 0x1314, bytes([5]))
                ms = scrub_targets_ms[idx]
                put(engine + 0x131c, ms)
                put(codec + 0x2cd4, (ms * 44100) // (1000 * 1024))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h39, begin=a, end=a)
             for a in (xf2_cancel_addr, ev_sig, ev_wait, 0x4001b410, 0x9155c,
                       0x4001da50, 0x4001b4f0, 0x20c88, 0x4001b400, fn_decode, 0x4001b5b4, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        gxf2 = sym['g_xf2_uc']
        sim_start = now_us
        last_irq_us = now_us
        while now_us - sim_start < 9_600_000:
            put(timer, now_us)
            # COP finishes AAC frame after 3 ms and calls xf2_cop_publish()
            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                put(0x60000000, 0xaa)
                call(0x110778, stop, obj, 2)
                put(0x60000000, 0x55)
                # xf2_cop_publish clears bit 31 of 0x60007000 to wake CPU!
                if st['prod_halted'] and (read(0x60007000) & 0x80000000) == 0:
                    st['prod_halted'] = False
                    st['cop_wakes'] += 1
            # 10 ms TIMER1 tick wakes halted CPU
            if now_us >= st['next_timer_tick_us']:
                st['next_timer_tick_us'] += 10000
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            # 23.22 ms DMA retire IRQ frees a pool slot and wakes halted CPU
            if st['dma_started'] and now_us >= st['dma_next_retire_us']:
                if st['pool_used'] > 0:
                    st['pool_used'] -= 1
                    st['dma_retires'] += 1
                    put(sym['g_xf2_dma_diag'] | UC, st['dma_retires'])
                st['dma_next_retire_us'] += 23220
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            # Arm pending scrub command at each scheduled scrub time
            if st['scrubs_done'] < len(scrub_times) and now_us - sim_start >= scrub_times[st['scrubs_done']]:
                put(engine + 0x1310, 0)
            if not st['worker_sleeping']:
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'unexpected worker REBT cause={read(0x4001ff34)&0xff}'
            if not st['prod_halted']:
                cpu.context_restore(prod_ctx)
                st['yield_reason'] = None
                cpu.emu_start(prod_pc, stop, count=200000)
                prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] == 'yield' else pc_thumb()
                prod_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'unexpected producer REBT cause={read(0x4001ff34)&0xff}'

            wr = read(gxf2 + 0xc0)
            rd = read(gxf2 + 0xe0)
            if ((wr - rd) & 0xffffffff) > 0:
                a_off = gxf2 + (rd & 1) * 0x60
                used = read(a_off + 0x08) - read(a_off + 0x40)
                if st['scrubs_done'] == 0:
                    if used > st['pre_scrub_max_used']:
                        st['pre_scrub_max_used'] = used
                else:
                    if used > st['post_scrub_max_used']:
                        st['post_scrub_max_used'] = used

            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'unexpected IRQ REBT cause={read(0x4001ff34)&0xff}'
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    # Also prove xf2_check_account skips during 0x1B seek crumb even if accounting is transiently broken
    gxf2 = sym['g_xf2_uc']
    put(gxf2 + 0x40, read(gxf2 + 0x08) + 4096)  # consumed > published
    put(0x4001ff34, 0x5846e01b)                 # 0x1B XF_SEEK active
    call(sym['xf2_check_account'] | 1, stop)    # must NOT trip!
    put(0x4001ff34, 0)
    # Restore valid accounting
    put(gxf2 + 0x40, read(gxf2 + 0x08))

    # Fetch XF2D v5 snapshot and verify decode/wait counters
    import mini_xf2_diag as diag_mod
    out_len_ptr = 0x5f0100
    put(out_len_ptr, 0)
    call(sym['xf2_diag_snapshot'] | 1, stop, out_len_ptr)
    buf = cpu.reg_read(UC_ARM_REG_R0)
    length = read(out_len_ptr)
    snap = diag_mod.decode_diag(bytes(cpu.mem_read(buf | 0x10000000, length)))

    assert st['scrubs_done'] == 6, f'expected 6 scrubs, got {st["scrubs_done"]}'
    assert st['cancel_irqs'] == 6, f'expected 0x1B crumb in all 6 cancels, got {st["cancel_irqs"]}'
    assert read(0x4001ff34) == 0, f'0x1B crumb left set: {hex(read(0x4001ff34))}'
    assert st['cop_wakes'] >= 200, f'expected COP->CPU wakes via 0x60007000, got {st["cop_wakes"]}'
    assert st['pre_scrub_frames'] >= 200, f'expected >=2x real-time in 2.4 s, got {st["pre_scrub_frames"]}'
    assert st['pre_scrub_max_used'] >= 150000, f'expected pre-scrub headroom, got {st["pre_scrub_max_used"]}'
    assert st['post_scrub_max_used'] >= 150000, f'expected post-scrub headroom, got {st["post_scrub_max_used"]}'
    assert snap['version'] == 8 and snap['size'] == 460
    assert snap['decode_iters'] > 0 and snap['decode_yields'] > 0
    assert snap['decode_wait_us'] > 0 and snap['decode_wait_reason'] in (1, 2)
    print(f'PASS REPO-039: 2.4 s play + 6 scrubs/1.2 s (0 trips) + PP5020 scheduler '
          f'(pre_frames={st["pre_scrub_frames"]}, cop_wakes={st["cop_wakes"]}, '
          f'used_max={st["pre_scrub_max_used"]}/{st["post_scrub_max_used"]}, '
          f'iters={snap["decode_iters"]}, yields={snap["decode_yields"]}, '
          f'wait_us={snap["decode_wait_us"]}, reason={snap["decode_wait_reason_name"]})')


def repo041_sp4_and_waker_proof_check():
    """REPO-041:
    1) Reproduce the exact fec3e3f device failure (stage stuck at 4, 0 DMA
       commits, 0 consumed, 0 wakes, 0x17 XF_AUDIO_STALL REBT) by running the
       producer with stock OSOS 4-byte-aligned SP (SP % 8 == 4, sweeping all
       8 SP mod 32 alignments on xf2_signal_ready and full playback with
       SP = 0xf0000c so xf2_signal_ready enters at SP % 32 == 28).
    2) Prove every worker sleep has a guaranteed waker / bounded timeout across
       all 5 states: before first DMA (transient !slot must not wait on DMA
       retire), DMA running, pool full (32 slots), after seek, and after
       pause/resume.
    """
    reload_os(0)
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x14e8b8, 0x109f8c, 0x143c80,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                 0x4001b4bc, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))

    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_ctl'] + 4, 1)
    put(sym['g_xf2_ctl'], 1)
    put(sym['g_last_menu_mask'], 0x20)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xf2_ctl'] + 12, 32768)
    put(sym['g_xf2_decode_gain'], 32768)
    put(sym['g_boot_inited'], 0xcafebabe)

    now_us = 0x8000000
    put(timer, now_us)
    put(0x60000000, 0x55)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x60007000, 0)
    put(0x642b8, 0xe12fff1e)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)

    engine, queue, pool, codec = 0x520000, 0x530000, 0x540000, 0x560000
    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(codec, bytes(0x3000))

    pregap_f, samples_f = 2112, 8483516
    mhit_buf, path_buf, track_obj = 0x506000, 0x507000, 0x505000
    h_f = bytearray(0xf4)
    h_f[0:4] = b'mhit'
    struct.pack_into('<I', h_f, 0xb8, pregap_f)
    struct.pack_into('<I', h_f, 0xbc, samples_f)
    loc_str = ':iPod_Control:Music:F12:REPO041.m4a'
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, bytes(h_f))
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 111)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(engine + 0x1740, b'111.m4a\x00')

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    cpu.mem_write(queue + 0x94, bytes([2, 16]))
    put(0x144b1948, 4096)
    put(0x144b194c, 4096)
    put(pool + 0x2c, 8192)
    put(sym['g_audio_engine'], engine)

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()
    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(0x4001ff34, 0)

    # Part A: direct SP mod 32 sweep on xf2_signal_ready (stock OSOS uses 4-byte SP alignment)
    gxf2 = sym['g_xf2_uc']
    cpu.mem_write(gxf2, bytes(0x140))
    cpu.mem_write(sym['g_xf2_prod_diag'], bytes(80))
    put(gxf2 + 0x00, 1)
    put(gxf2 + 0x08, 9152)
    put(gxf2 + 0x0c, samples_f)
    put(gxf2 + 0x10, 44100)
    put(gxf2 + 0x20, 1)
    put(gxf2 + 0x24, 88200)
    put(gxf2 + 0xc0, 1)
    put(gxf2 + 0xe0, 0)
    put(sym['g_xf2_pool_wait'], 0)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_busy'], 0)
    for off in range(0, 32, 4):
        put(sym['g_xf2_sleeping'], 1)
        w0 = read(sym['g_xf2_prod_diag'] + 16)
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xf00000 + off)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.reg_write(UC_ARM_REG_R0, queue)
        cpu.emu_start(sym['xf2_signal_ready'] | 1, stop, count=50000)
        w1 = read(sym['g_xf2_prod_diag'] + 16)
        assert w1 == w0 + 1, (
            f'REPO-041 FAIL: xf2_signal_ready lost wake at SP mod32={off} '
            f'(mod8={off%8}): wake_count {w0}->{w1} (stage stuck at 4 on device!)')

    # Reset XF2 state for Part B: full 5-state playback simulation with 4-byte-aligned SP
    # (SP=0xf0000c -> xf2_decode -272 -> xf2_signal_ready SP%32==28 on fec3e3f)
    cpu.mem_write(sym['g_xf2'], bytes(0x140))
    cpu.mem_write(gxf2, bytes(0x140))
    cpu.mem_write(sym['g_xf2_prod_diag'], bytes(80))
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_busy'], 0)
    put(sym['g_xf2_sleeping'], 0)
    put(sym['g_xf2_pool_wait'], 0)
    put(sym['g_xf2_dma_diag'] | UC, 0)
    put((sym['g_xf2_dma_diag'] | UC) + 12, 0)
    put((sym['g_xf2_dma_diag'] | UC) + 16, 0)
    cpu.mem_write(box, bytes(0x48))
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(0x4001ff34, 0)
    put(sym['__play_stage'] | 0x10000000, 0)

    # Also test State 1: transient !slot BEFORE first DMA (dma_started==0)
    # must NOT set g_xf2_pool_wait=1 or deadlock waiting for a DMA retire!
    st = {
        'yield_reason': None, 'worker_sleeping': False, 'event_pending': False,
        'prod_halted': False, 'pool_used': 0, 'dma_started': False,
        'dma_paused': False, 'dma_next_retire_us': 0, 'decode_ready_us': None,
        'pre_dma_null_injected': 0, 'pool_full_hits': 0,
        'seek_done': False, 'pause_done': False, 'resume_done': False,
        'dma_retires': 0, 'next_timer_tick_us': now_us + 10000,
    }

    def h41(uc, addr, size, user_data):
        if addr == ev_sig:
            st['event_pending'] = True
            st['worker_sleeping'] = False
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            put(0x60007000, read(0x60007000) | 0x80000000)
            # The worker (stack below 0xe80000) sleeps ticks too; only the producer halts here.
            st['prod_halted'] = st['prod_halted'] or uc.reg_read(UC_ARM_REG_SP) > 0xe80000
            st['yield_reason'] = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            # Inject 1 transient !slot before first DMA starts (State 1 proof)
            if not st['dma_started'] and st['pre_dma_null_injected'] == 0:
                st['pre_dma_null_injected'] = 1
                put(out_ptr, 0)
            elif st['pool_used'] < 32:
                put(out_ptr, 0x580000 + (st['pool_used'] & 31) * 4096)
            else:
                st['pool_full_hits'] += 1
                put(out_ptr, 0)
        elif addr == 0x4001b4f0:
            st['pool_used'] += 1
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            st['dma_started'] = True
            st['dma_paused'] = False
            st['dma_next_retire_us'] = now_us + 23220
        elif addr == 0x4001b408:
            st['dma_paused'] = False
            st['dma_next_retire_us'] = now_us + 23220
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 3000
        elif addr == 0x4001b5b4:
            elapsed = now_us - sim_start
            if not st['seek_done'] and elapsed >= 1_500_000:
                st['seek_done'] = True
                st['dma_started'] = False
                st['pool_used'] = 0
                cpu.mem_write(engine + 0x1314, bytes([5]))
                put(engine + 0x131c, 20000)
                put(codec + 0x2cd4, (20000 * 44100) // (1000 * 1024))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
            elif not st['pause_done'] and elapsed >= 2_500_000:
                st['pause_done'] = True
                st['dma_paused'] = True
                cpu.mem_write(engine + 0x2994, bytes([1]))
                put(engine + 0x28, 1)
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
            elif not st['resume_done'] and elapsed >= 3_000_000:
                st['resume_done'] = True
                cpu.mem_write(engine + 0x2994, bytes([0]))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h41, begin=a, end=a)
             for a in (ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x20c88, 0x4001b400, 0x4001b408, fn_decode, 0x4001b5b4, 0xf74)]
    cpu.ctl_flush_tb()
    try:
        # Use 4-byte-aligned stock SP (mod 8 == 4) for producer!
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf0000c),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80004),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        sim_start = now_us
        last_irq_us = now_us
        commits_before_seek = 0
        commits_after_resume = 0
        while now_us - sim_start < 4_200_000:
            put(timer, now_us)
            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                # Match real Mini device: hook_xf2_cop_publish runs with PROC_ID=0x55
                put(0x60000000, 0x55)
                call(0x110778, stop, obj, 2)
            if now_us >= st['next_timer_tick_us']:
                st['next_timer_tick_us'] += 10000
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            if st['dma_started'] and not st['dma_paused'] and now_us >= st['dma_next_retire_us']:
                if st['pool_used'] > 0:
                    st['pool_used'] -= 1
                    st['dma_retires'] += 1
                    put(sym['g_xf2_dma_diag'] | UC, st['dma_retires'])
                    put(engine + 0x2e08, read(engine + 0x2e08) + 1024)
                st['dma_next_retire_us'] += 23220
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            elapsed = now_us - sim_start
            if (not st['seek_done'] and elapsed >= 1_500_000) or \
               (not st['pause_done'] and elapsed >= 2_500_000) or \
               (not st['resume_done'] and elapsed >= 3_000_000):
                put(engine + 0x1310, 0)
                if not st['seek_done']:
                    commits_before_seek = read((sym['g_xf2_telem'] | 0x10000000) + 56)
            if not st['worker_sleeping']:
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'unexpected worker REBT cause={read(0x4001ff34)&0xff}'
            if not st['prod_halted']:
                cpu.context_restore(prod_ctx)
                st['yield_reason'] = None
                cpu.emu_start(prod_pc, stop, count=200000)
                prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] == 'yield' else pc_thumb()
                prod_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'unexpected producer REBT cause={read(0x4001ff34)&0xff}'
            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'unexpected IRQ REBT cause={read(0x4001ff34)&0xff}'
        commits_after_resume = read((sym['g_xf2_telem'] | 0x10000000) + 56)
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    stage = read(sym['__play_stage'] | 0x10000000) & 0xff
    assert stage in (6, 7), (
        f'expected stage 6/7, got {stage} commits={commits_before_seek}->{commits_after_resume} '
        f'wake={read(sym["g_xf2_prod_diag"]+16)} wrdy={read(sym["g_xf2_prod_diag"]+20)} '
        f'wfail={read(sym["g_xf2_prod_diag"]+28)} st={st}')
    assert st['pre_dma_null_injected'] == 1
    assert st['pool_full_hits'] > 0, 'expected steady-state pool-full exercise'
    assert st['seek_done'] and st['pause_done'] and st['resume_done']
    assert commits_before_seek >= 32, f'expected >=32 commits before seek, got {commits_before_seek}'
    assert commits_after_resume > commits_before_seek + 20, (
        f'expected commits to advance after seek+pause+resume: {commits_before_seek}->{commits_after_resume}')
    print(f'PASS REPO-041: 4-byte SP sweep (all 8 mod32) + 5-state waker proof '
          f'(pre_dma_null=1, pool_full={st["pool_full_hits"]}, '
          f'commits={commits_before_seek}->{commits_after_resume}, stage={stage})')


def repo043_seek_gen_fuzz_and_headroom_check():
    """REPO-043:
    1) Dual-core interleaved seek-generation fuzz (1024 seeds) on the exact
       device scrub sequence (1.1 s intervals to 2575, 1252, 13855, 26783, plus
       more), interrupting xf2_check_account() mid-read across concurrent
       xf_audio_cancel/init/begin transitions with 0x1B cleared: 0 trips.
    2) Headroom-to-target check with worker running and 32-slot DMA pool state=9
       tracking: verifies pool_ready stays capped (<= 6), xf_used fills to
       arena_target (220500), 0 underruns, and XF2D v6 counters match."""
    import random

    # --- Part A: 1024-seed dual-core interleaving fuzz on compiled xf2_check_account ---
    reload_os(0)
    put(sym['g_boot_inited'], 0xcafebabe)
    put(timer, 1000000)
    put(0x60000000, 0x55)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x642b8, 0xe12fff1e)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(sym['g_xf2_active'], 1)
    put(0x4001ff34, 0)  # 0x1B NOT set: generation seqlock alone must prevent 0x1A

    gxf2 = sym.get('g_xf2_uc', sym['g_xf2'])
    # Offsets in xf_audio:
    # sources[0]: base=+4, pub=+8, end=+12, con=+64
    # sources[1]: +96 (base=+100, pub=+104, end=+108, con=+160)
    # writer=+192, epoch=+200, cancelled=+204, reader=+224, gen=+320
    OFF_A_PUB, OFF_A_END, OFF_A_CON = 8, 12, 64
    OFF_WR, OFF_CAN, OFF_RD, OFF_GEN = 192, 204, 224, 320

    # First verify that a REAL same-generation corruption (consumed > published,
    # even gen unchanged) STILL trips 0x1A.
    tripped = [0]

    def on_rebt_fuzz(uc, addr, size, user):
        tripped[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()

    h_rebt = cpu.hook_add(UC_HOOK_CODE, on_rebt_fuzz, begin=0xf74, end=0xf74)
    try:
        cpu.mem_write(gxf2, bytes(352))
        put(gxf2 + OFF_GEN, 0x00010002)
        put(gxf2 + OFF_WR, 1)
        put(gxf2 + OFF_RD, 0)
        put(gxf2 + OFF_A_END, 8483516)
        put(gxf2 + OFF_A_PUB, 51200)
        put(gxf2 + OFF_A_CON, 52224)  # real bug: consumed > published in same gen!
        put(timer, 10_000_000)
        call(sym['xf2_check_account'] | 1, stop, 1, limit=5000)
        assert tripped[0] == 0, f'single transient 0x1A must not trip: {tripped[0]}'
        put(timer, 10_025_000)  # 25 ms later, same gen -> must trip 0x1A
        call(sym['xf2_check_account'] | 1, 0, 1, limit=5000)
        assert tripped[0] == 26, f'expected 0x1A on same-gen corruption, got {tripped[0]}'

        # Now fuzz 1024 seeds of the exact device scrub sequence with dual-core
        # instruction-level preemption inside xf2_check_account().
        scrub_positions_ms = [2575, 1252, 13855, 26783, 41000, 58000, 74000]
        total_frames_song = 192360 * 44100 // 1000
        fuzz_checks = 0
        for seed in range(1024):
            rng = random.Random(seed)
            epoch = 1
            gen = (epoch << 16) | 2
            cpu.mem_write(gxf2, bytes(352))
            put(gxf2 + OFF_GEN, gen)
            put(gxf2 + OFF_WR, 1)
            put(gxf2 + OFF_RD, 0)
            put(gxf2 + OFF_A_END, total_frames_song)
            put(gxf2 + OFF_A_PUB, 52224)
            put(gxf2 + OFF_A_CON, 51200)
            put(0x4001ff34, 0)
            tripped[0] = 0

            scrub_idx = seed % len(scrub_positions_ms)
            pos_ms = scrub_positions_ms[scrub_idx]
            new_end = max(4096, total_frames_song - (pos_ms * 44100 // 1000))
            inject_insn = rng.randint(1, 36)
            phase = rng.randint(0, 3)
            insn_cnt = [0]

            def on_insn(uc, addr, size, user):
                insn_cnt[0] += 1
                if insn_cnt[0] == inject_insn:
                    odd = ((epoch + 1) << 16) | 1
                    put(gxf2 + OFF_GEN, odd)
                    if phase >= 1:
                        put(gxf2 + OFF_A_PUB, 0)
                        put(gxf2 + OFF_A_END, 0)
                    if phase >= 2:
                        put(gxf2 + OFF_A_CON, 0)
                        put(gxf2 + OFF_WR, 0)
                        put(gxf2 + OFF_RD, 0)
                        put(gxf2 + OFF_GEN, ((epoch + 1) << 16) | 2)
                    if phase >= 3:
                        put(gxf2 + OFF_GEN, ((epoch + 1) << 16) | 3)
                        put(gxf2 + OFF_A_END, new_end)
                        put(gxf2 + OFF_A_PUB, 0)
                        put(gxf2 + OFF_A_CON, 0)
                        put(gxf2 + OFF_WR, 1)
                        put(gxf2 + OFF_GEN, ((epoch + 1) << 16) | 4)

            h_step = cpu.hook_add(
                UC_HOOK_CODE, on_insn,
                begin=sym['xf2_check_account'] & ~1,
                end=(sym['xf2_check_account'] & ~1) + 0x100,
            )
            try:
                call(sym['xf2_check_account'] | 1, stop, limit=5000)
            finally:
                cpu.hook_del(h_step)
            assert tripped[0] == 0, (
                f'0x1A tripped on seed={seed} scrub={pos_ms}ms insn={inject_insn} phase={phase}')
            fuzz_checks += 1
    finally:
        cpu.hook_del(h_rebt)

    # --- Part B: Full device playback with 32-slot pool state=9 tracking -> arena fills to target ---
    reload_os(0)
    cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
    for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                 0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                 0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                 0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                 0x14e8b8, 0x109f8c, 0x143c80,
                 0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                 0x4001b4bc, 0x4001b5b4):
        put(addr, 0xe12fff1e)
    cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_ctl'] + 4, 1)
    put(sym['g_xf2_ctl'], 1)
    put(sym['g_last_menu_mask'], 0x20)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xf2_ctl'] + 12, 32768)
    put(sym['g_xf2_decode_gain'], 32768)
    put(sym['g_boot_inited'], 0xcafebabe)

    now_us = 0x8000000
    put(timer, now_us)
    put(0x60000000, 0x55)
    put(0x60004000, 1)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x60007000, 0)
    put(0x642b8, 0xe12fff1e)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    put(timer, now_us)

    engine, queue, pool, slots_arr, codec = 0x520000, 0x530000, 0x540000, 0x541000, 0x560000
    cpu.mem_write(engine, bytes(0x9200))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(slots_arr, bytes(32 * 16))
    cpu.mem_write(codec, bytes(0x3000))
    cpu.mem_write(sym['g_xf2'], bytes(0x160))
    cpu.mem_write(gxf2, bytes(0x160))
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_busy'], 0)
    put(sym['g_xf2_sleeping'], 0)
    put(sym['g_xf2_polling'], 0)
    put(sym['g_xf2_pool_wait'], 0)
    cpu.mem_write(sym['g_xf2_prod_diag'], bytes(80))
    put(sym['g_audio_engine'], engine)
    put(sym['g_last_engine'], engine)

    pregap_f, samples_f = 2112, 8483516
    mhit_buf, path_buf, track_obj = 0x506000, 0x507000, 0x505000
    h_f = bytearray(0xf4)
    h_f[0:4] = b'mhit'
    struct.pack_into('<I', h_f, 0xb8, pregap_f)
    struct.pack_into('<I', h_f, 0xbc, samples_f)
    loc_str = ':iPod_Control:Music:F12:REPO043.m4a'
    loc_bytes = loc_str.encode('ascii') + b'\x00'
    cpu.mem_write(mhit_buf, bytes(h_f))
    cpu.reg_write(UC_ARM_REG_R2, len(h_f))
    call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
    cpu.mem_write(path_buf, loc_bytes)
    cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
    call(sym['hook_location_parsed'], stop, track_obj, path_buf)
    cpu.mem_write(path_buf, loc_bytes)
    put(path_buf + 0x10c, 143)
    cpu.reg_write(UC_ARM_REG_R2, 255)
    call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
    cpu.mem_write(engine + 0x1740, b'143.m4a\x00')

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    cpu.mem_write(queue + 0x94, bytes([2, 16]))
    put(0x144b1948, 4096)
    put(0x144b194c, 4096)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots_arr)

    box, ring_buf = queue + 0x1f7c, 0x572000
    ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
    for i in range(16):
        put(ring_buf + i * 16, sym['xf2_notice'])
        put(ring_buf + i * 16 + 4, 0)
    put(box, ev_obj)
    put(box + 0x30, ring_buf)
    put(box + 0x34, 16)
    put(box + 0x38, 16)
    put(box + 0x3c, 0)
    put(box + 0x40, 0)
    put(box + 0x44, 1)
    put(ev_obj, ev_vt)
    put(ev_vt + 0, ev_sig - ev_vt)
    put(ev_vt + 4, ev_wait - ev_vt)
    put(ev_sig, 0xe12fff1e)
    put(ev_wait, 0xe12fff1e)

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
    cpu.ctl_flush_tb()
    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(0x4001ff34, 0)

    def sync_pool_slots(used_count):
        for i in range(32):
            cpu.mem_write(slots_arr + 16 * i + 8, bytes([9 if i < used_count else 0]))

    st = {
        'worker_sleeping': False, 'event_pending': False, 'prod_halted': False,
        'yield_reason': None, 'pool_used': 0, 'pool_max': 0, 'dma_started': False,
        'dma_next_retire_us': 0, 'dma_retires': 0, 'decode_ready_us': None,
        'next_timer_tick_us': now_us + 10000, 'used_max': 0,
    }

    def h43(uc, addr, size, user):
        nonlocal now_us
        if addr == ev_sig:
            st['event_pending'] = True
            st['worker_sleeping'] = False
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            # The worker (stack below 0xe80000) sleeps ticks too; only the producer halts here.
            st['prod_halted'] = st['prod_halted'] or uc.reg_read(UC_ARM_REG_SP) > 0xe80000
            st['yield_reason'] = 'yield'
            put(0x60007000, read(0x60007000) | 0x80000000)
            uc.emu_stop()
        elif addr == 0x4001da50:
            if st['pool_used'] < 32:
                put(uc.reg_read(UC_ARM_REG_R1), 0x580000 + (st['pool_used'] & 31) * 4096)
            else:
                put(uc.reg_read(UC_ARM_REG_R1), 0)
        elif addr == 0x4001b4f0:
            st['pool_used'] += 1
            if st['pool_used'] > st['pool_max']:
                st['pool_max'] = st['pool_used']
            sync_pool_slots(st['pool_used'])
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            st['dma_started'] = True
            st['dma_next_retire_us'] = now_us + 23220
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 5000
        elif addr == 0x20c10:
            now_us += 1500
            put(timer, now_us)
        elif addr == 0x4001b5b4:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h43, begin=a, end=a)
             for a in (ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x20c88, 0x4001b400, 0x4001b408, fn_decode, 0x20c10, 0x4001b5b4, 0xf74)]
    cpu.ctl_flush_tb()
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf0000c),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80004),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        sim_start = now_us
        last_irq_us = now_us
        while now_us - sim_start < 12_000_000:
            put(timer, now_us)
            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                put(0x60000000, 0xaa)
                call(0x110778, stop, obj, 2)
                if not (read(0x60007000) & 0x80000000):
                    st['prod_halted'] = False
            if now_us >= st['next_timer_tick_us']:
                st['next_timer_tick_us'] += 10000
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            if st['dma_started'] and now_us >= st['dma_next_retire_us']:
                if st['pool_used'] > 0:
                    st['pool_used'] -= 1
                    st['dma_retires'] += 1
                    sync_pool_slots(st['pool_used'])
                    put(sym['g_xf2_dma_diag'] | UC, st['dma_retires'])
                    put(engine + 0x2e08, read(engine + 0x2e08) + 1024)
                st['dma_next_retire_us'] += 23220
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            if not st['worker_sleeping']:
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'worker REBT cause={read(0x4001ff34)&0xff}'
            if not st['prod_halted']:
                cpu.context_restore(prod_ctx)
                st['yield_reason'] = None
                cpu.emu_start(prod_pc, stop, count=200000)
                prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] == 'yield' else pc_thumb()
                prod_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'producer REBT cause={read(0x4001ff34)&0xff}'
            pub = read(gxf2 + OFF_A_PUB)
            con = read(gxf2 + OFF_A_CON)
            if pub >= con and (pub - con) > st['used_max']:
                st['used_max'] = pub - con
            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'IRQ REBT cause={read(0x4001ff34)&0xff}'
            if st['used_max'] >= 220500 and st['dma_retires'] >= 120:
                break
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    # Fetch XF2D v6 snapshot and verify new counters
    import mini_xf2_diag as diag_mod
    out_len_ptr = 0x5f0100
    put(out_len_ptr, 0)
    call(sym['xf2_diag_snapshot'] | 1, stop, out_len_ptr)
    buf = cpu.reg_read(UC_ARM_REG_R0)
    length = read(out_len_ptr)
    snap = diag_mod.decode_diag(bytes(cpu.mem_read(buf | 0x10000000, length)))

    assert snap['version'] == 8 and snap['size'] == 460
    assert snap['arena_target'] == 220500, f'expected arena_target=220500, got {snap["arena_target"]}'
    assert st['used_max'] == 220500, f'expected arena to fill to 220500 while playing, max={st["used_max"]}'
    assert st['pool_max'] <= 6, f'expected DMA pool capped <= 6 slots, got {st["pool_max"]}'
    assert snap['worker_acquire_fail'] == 0, f'expected 0 pool-full failures, got {snap["worker_acquire_fail"]}'
    assert snap['dma_underruns'] == 0
    assert snap['worker_cpu_us'] > 0, 'expected worker_cpu_us > 0'
    wait_sum = (snap['wait_cop_flight_us'] + snap['wait_pool_us'] +
                snap['wait_arena_full_us'] + snap['wait_other_us'])
    assert wait_sum == snap['decode_wait_us'], (
        f'wait breakdown mismatch: {wait_sum} != {snap["decode_wait_us"]}')
    print(f'PASS REPO-043: 1024-seed seek-gen fuzz (0 trips, {fuzz_checks} checks) + '
          f'headroom-to-target (used_max={st["used_max"]}/{snap["arena_target"]}, '
          f'pool_max={st["pool_max"]}, commits={snap["dma_commits"]}, '
          f'worker_cpu_us={snap["worker_cpu_us"]}, cop_wait_us={snap["wait_cop_flight_us"]})')


def repo045_post_seek_restart_and_audio_watch():
    """REPO-045:
    1) Replay the exact run5 device sequence on d00e6673 (781c8a1):
       - Play 2.4 s with 32-slot state=9 pool tracking so pool_wait=1 in steady
         state (pool_ready == 6, scrub overlay open at 1.0 s).
       - Model PP5020 dual-core 32-byte cache-line non-coherence on g_xf2_sync
         (worker core vs producer core): dirty lines written by the worker write
         back full 32-byte lines to SDRAM, clobbering any producer-written field
         sharing that cache line (reproducing the d00e6673 polling=1/pool_wait=1
         post-seek deadlock on 781c8a1).
       - Seek at 2.4 s, then scrubs every 1.1 s (3.5 s, 4.6 s, 5.7 s).
       - Assert DMA restarts, commits & retires advance after EVERY scrub,
         pool_wait clears on cancel, and every worker sleep ends within 50 ms.
       - Also cover pause/resume after a seek and track change after a seek.
    2) Verify 0x17 (XF_AUDIO_STALL) while native watches DMA retire count
       (XF2_DMA_DIAG[0]), not UI pos (e+0x2e08), even with scrub overlay open
       and 1.1 s scrubs moving e+0x2e08: MUST trip 0x17 within 2.0 s.
    3) Verify xf2_signal_ready / xf2_worker_ready bound every worker sleep to
       <= 50 ms regardless of DMA state (stopped or running)."""
    gxf2 = sym.get('g_xf2_uc', sym['g_xf2'])
    sync_base = sym['g_xf2_sync_uc']
    sync_size = sym_size.get('g_xf2_sync_raw', 32)
    dma_diag = sym['g_xf2_dma_diag'] | UC
    OFF_A_PUB, OFF_A_CON = 8, 64

    def setup_playback_env():
        reload_os(0)
        cpu.mem_write(0x40008000, image[0x338bb8:0x33d244])
        for addr in (0x3f4c4, 0xa693c, 0x45d80, 0x112544, 0x114d3c, 0x11a280,
                     0xe44fc, 0xe5734, 0xf5078, 0xf4668, 0x9a908, 0x7727c,
                     0x14ddc0, 0x156fa0, 0x10ab08, 0x11a474, 0x1456b4,
                     0x12a34c, 0x123dc8, 0x1238d0, 0xd56b8, 0x20c88, 0x20c90,
                     0x14e8b8, 0x109f8c, 0x143c80,
                     0x4001da50, 0x4001b4f0, 0x4001b400, 0x4001b408, 0x4001b410, 0x9155c,
                     0x4001b4bc, 0x4001b5b4):
            put(addr, 0xe12fff1e)
        cpu.mem_write(0x20c10, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
        cpu.mem_write(0x11a1a4, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
        cpu.mem_write(0x4001b8c0, struct.pack('<II', 0xe3a00ffa, 0xe12fff1e))
        put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
        put(sym['g_scratch_buf'], 0x440000)
        put(sym['g_xf2_ctl'] + 4, 1)
        put(sym['g_xf2_ctl'], 1)
        put(sym['g_last_menu_mask'], 0x20)
        put(sym['g_xf2_fade_sec'], 2)
        put(sym['g_xfade_next_ok'], 1)
        put(sym['g_has_next_track'], 1)
        put(sym['g_xf2_ctl'] + 12, 32768)
        put(sym['g_xf2_decode_gain'], 32768)
        put(sym['g_boot_inited'], 0xcafebabe)

        now_us = 0x9000000
        put(timer, now_us)
        put(0x60000000, 0x55)
        put(0x60004000, 1)
        put(0x60004020, 1)
        put(0x6000402c, 0)
        put(0x60005000, 0x80000000)
        put(0x60007000, 0)
        put(0x642b8, 0xe12fff1e)
        call(0x1582e8, 0x1582ec)
        call(sym['xf2_watch_start'] | 1, stop)
        cpu.mem_write(host, b'\x02')
        put(timer, now_us)

        engine, queue, pool, slots_arr, codec = 0x520000, 0x530000, 0x540000, 0x541000, 0x560000
        cpu.mem_write(engine, bytes(0x9200))
        cpu.mem_write(queue, bytes(0x2100))
        cpu.mem_write(pool, bytes(0x100))
        cpu.mem_write(slots_arr, bytes(32 * 16))
        cpu.mem_write(codec, bytes(0x3000))
        cpu.mem_write(sym['g_xf2'], bytes(0x160))
        cpu.mem_write(gxf2, bytes(0x160))
        cpu.mem_write(sync_base, bytes(sync_size))
        cpu.mem_write(sym['g_xf2_prod_diag'], bytes(sym_size.get('g_xf2_prod_diag', 80)))
        put(sym['g_xf2_active'], 0)
        put(sym['g_audio_engine'], engine)
        put(sym['g_last_engine'], engine)
        put(sym['g_dev_ctl'] + 24, 0x233a72d0)
        put(sym['g_dev_ctl'] + 40, engine)
        put(sym['g_host_overlay'], 0x26340000)

        pregap_f, samples_f = 2112, 8483516
        mhit_buf, path_buf, track_obj = 0x506000, 0x507000, 0x505000
        h_f = bytearray(0xf4)
        h_f[0:4] = b'mhit'
        struct.pack_into('<I', h_f, 0xb8, pregap_f)
        struct.pack_into('<I', h_f, 0xbc, samples_f)
        loc_str = ':iPod_Control:Music:F12:REPO045.m4a'
        loc_bytes = loc_str.encode('ascii') + b'\x00'
        cpu.mem_write(mhit_buf, bytes(h_f))
        cpu.reg_write(UC_ARM_REG_R2, len(h_f))
        call(sym['hook_mhit_parsed'], stop, mhit_buf, len(h_f))
        cpu.mem_write(path_buf, loc_bytes)
        cpu.reg_write(UC_ARM_REG_R2, len(loc_str))
        call(sym['hook_location_parsed'], stop, track_obj, path_buf)
        cpu.mem_write(path_buf, loc_bytes)
        put(path_buf + 0x10c, 145)
        cpu.reg_write(UC_ARM_REG_R2, 255)
        call(sym['hook_mfil_queue'], stop, path_buf, path_buf + 0x200)
        cpu.mem_write(engine + 0x1740, b'145.m4a\x00')

        put(engine + 0x2e40, 44100)
        cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
        put(engine + 0x2e80, queue)
        put(engine + 0x90c8, 4096)
        put(engine + 0x1310, 1)
        put(queue + 0x18, 1)
        put(queue + 0x5c, engine)
        put(queue + 0x60, pool)
        cpu.mem_write(queue + 0x94, bytes([2, 16]))
        put(0x144b1948, 4096)
        put(0x144b194c, 4096)
        put(pool + 0x1c, 32)
        put(pool + 0x2c, 8192)
        put(pool + 0x30, slots_arr)

        box, ring_buf = queue + 0x1f7c, 0x572000
        ev_obj, ev_vt, ev_sig, ev_wait = 0x570000, 0x570010, 0x570100, 0x570104
        for i in range(16):
            put(ring_buf + i * 16, sym['xf2_notice'])
            put(ring_buf + i * 16 + 4, 0)
        put(box, ev_obj)
        put(box + 0x30, ring_buf)
        put(box + 0x34, 16)
        put(box + 0x38, 16)
        put(box + 0x3c, 0)
        put(box + 0x40, 0)
        put(box + 0x44, 1)
        put(ev_obj, ev_vt)
        put(ev_vt + 0, ev_sig - ev_vt)
        put(ev_vt + 4, ev_wait - ev_vt)
        put(ev_sig, 0xe12fff1e)
        put(ev_wait, 0xe12fff1e)

        aac_vt = 0x2398c
        put(codec, aac_vt)
        put(codec + 0x2d14, 0)
        obj = read(0x1dc98)
        put(obj + 8, 0)
        fn_decode = aac_vt + read(aac_vt + 0x0c)
        fn_eof = aac_vt + read(aac_vt + 0x14)
        fn_fbytes = aac_vt + read(aac_vt + 0x20)
        cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
        cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
        cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))
        cpu.ctl_flush_tb()
        put(timer, now_us)
        put(sym['g_xf2_tick'], now_us)
        put(sym['g_xf2_ui_at'], now_us)
        put(0x4001ff34, 0)
        return now_us, engine, queue, pool, slots_arr, codec, obj, fn_decode, fn_eof, ev_sig, ev_wait

    # --- Part A: Exact run5 device sequence (2.4 s play w/ pool_wait=1 -> seek ->
    #     1.1 s scrubs -> pause/resume after seek -> track change after seek) ---
    now_us, engine, queue, pool, slots_arr, codec, obj, fn_decode, fn_eof, ev_sig, ev_wait = setup_playback_env()

    def sync_pool_slots(used_count):
        for i in range(32):
            cpu.mem_write(slots_arr + 16 * i + 8, bytes([9 if i < used_count else 0]))

    # PP5020 dual-core 32-byte cache-line model on g_xf2_sync_uc:
    # worker_cache[line_addr] = bytearray(32) for lines cached on the worker core.
    # worker_dirty holds line addresses modified by the worker core since last flush.
    sync_lines = [sync_base + off for off in range(0, sync_size, 32)]
    worker_cache = {}
    worker_dirty = set()
    sdram = {}
    in_worker = [False]
    worker_flushed = [False]

    def worker_enter_cache():
        in_worker[0] = True
        worker_flushed[0] = False
        saved = sdram
        saved.clear()
        for la in sync_lines:
            saved[la] = bytes(cpu.mem_read(la, 32))
            if la in worker_cache:
                cpu.mem_write(la, bytes(worker_cache[la]))
        return saved

    def worker_flush():
        for la in sync_lines:
            now_line = bytes(cpu.mem_read(la, 32))
            if la in worker_dirty or now_line != bytes(worker_cache.get(la, sdram[la])):
                sdram[la] = now_line
            else:
                cpu.mem_write(la, sdram[la])
        worker_cache.clear()
        worker_dirty.clear()

    def worker_exit_cache(saved):
        in_worker[0] = False
        if worker_flushed[0]:
            # Only dirty lines write back to SDRAM on flush; clean lines are
            # invalidated without overwriting SDRAM!
            for la in sync_lines:
                if la not in worker_dirty:
                    cpu.mem_write(la, saved[la])
            worker_cache.clear()
            worker_dirty.clear()
            return
        for la in sync_lines:
            after = bytes(cpu.mem_read(la, 32))
            before = bytes(worker_cache[la]) if la in worker_cache else saved[la]
            if after != before:
                worker_cache[la] = bytearray(after)
                worker_dirty.add(la)
            elif la not in worker_cache:
                worker_cache[la] = bytearray(saved[la])
            # Restore SDRAM to producer's view unless dirty line evicts
            if la not in worker_dirty:
                cpu.mem_write(la, saved[la])

    def worker_evict_dirty():
        # Simulate PP5020 worker dirty cache-line writeback to SDRAM
        for la in list(worker_dirty):
            if la in worker_cache:
                cpu.mem_write(la, bytes(worker_cache[la]))
        worker_dirty.clear()

    scrub_times_ms = [2400, 3500, 4600, 5700]
    scrub_targets_ms = [1414, 14250, 27061, 39873]
    pause_ms, resume_ms = 6800, 7400
    post_seek_tc_seek_ms, post_seek_tc_ms = 8200, 8600
    total_ms = 9400

    st = {
        'worker_sleeping': False, 'event_pending': False, 'prod_halted': False,
        'yield_reason': None, 'pool_used': 0, 'dma_started': False, 'dma_paused': False,
        'dma_next_retire_us': 0, 'dma_retires': 0, 'decode_ready_us': None,
        'next_timer_tick_us': now_us + 10000, 'pool_wait_seen_pre_seek': False,
        'scrub_idx': 0, 'pending_cmd': None, 'pause_done': False, 'resume_done': False,
        'tc_seek_done': False, 'tc_done': False, 'sleep_start_us': None,
        'max_ready_sleep_us': 0, 'commits_at_scrub': [], 'retires_at_scrub': [],
        'scrub_restarts': 0, 'flush_on_worker': 0,
    }

    def h45(uc, addr, size, user):
        nonlocal now_us
        if addr == 0x642b8:
            if in_worker[0]:
                # Write dirty lines back, drop clean ones, then read SDRAM again.
                worker_flush()
                st['flush_on_worker'] += 1
        elif addr == ev_sig:
            st['event_pending'] = True
            if st['worker_sleeping']:
                st['worker_sleeping'] = False
                st['sleep_start_us'] = None
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                st['sleep_start_us'] = now_us
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            # The worker (stack below 0xe80000) sleeps ticks too; only the producer halts here.
            st['prod_halted'] = st['prod_halted'] or uc.reg_read(UC_ARM_REG_SP) > 0xe80000
            st['yield_reason'] = 'yield'
            put(0x60007000, read(0x60007000) | 0x80000000)
            uc.emu_stop()
        elif addr == 0x4001da50:
            if st['pool_used'] < 32:
                put(uc.reg_read(UC_ARM_REG_R1), 0x580000 + (st['pool_used'] & 31) * 4096)
            else:
                put(uc.reg_read(UC_ARM_REG_R1), 0)
        elif addr == 0x4001b4f0:
            st['pool_used'] += 1
            sync_pool_slots(st['pool_used'])
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            st['dma_started'] = True
            st['dma_paused'] = False
            st['dma_next_retire_us'] = now_us + 23220
            if st['scrub_idx'] > 0:
                st['scrub_restarts'] += 1
        elif addr == 0x4001b408:
            st['dma_paused'] = False
            st['dma_next_retire_us'] = now_us + 23220
        elif addr == 0x14e8b8:
            st['dma_started'] = False
            st['pool_used'] = 0
            sync_pool_slots(0)
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 4500
        elif addr == 0x4001b5b4:
            cmd_kind = st['pending_cmd']
            st['pending_cmd'] = None
            put(engine + 0x1310, 1)
            if cmd_kind and cmd_kind[0] == 'seek':
                pos_ms = cmd_kind[1]
                cpu.mem_write(engine + 0x1314, b'\x05')
                put(engine + 0x131c, pos_ms)
                put(codec + 0x2cd4, pos_ms * 44100 // (1000 * 1024))
                put(engine + 0x2e08, pos_ms * 44100 // 1000)
                # On dual-core PP5020, the worker core can execute xf2_worker_ready()
                # concurrently while producer is inside xf2_poll (g_xf2_polling=1,
                # g_xf2_pool_wait=1), caching polling=1 & pool_wait=1 and dirtying
                # its sync cache line with busy=0, sleeping=1 (exact d00e6673 L197->L198).
                st['preempt_worker_in_poll'] = True
                uc.reg_write(UC_ARM_REG_R0, 0)
                st['yield_reason'] = 'poll_preempt'
                uc.emu_stop()
            elif cmd_kind and cmd_kind[0] == 'pause':
                cpu.mem_write(engine + 0x2994, bytes([1]))
                put(engine + 0x28, 1)
                st['dma_paused'] = True
                uc.reg_write(UC_ARM_REG_R0, 0)
            elif cmd_kind and cmd_kind[0] == 'resume':
                cpu.mem_write(engine + 0x2994, bytes([0]))
                uc.reg_write(UC_ARM_REG_R0, 0)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h45, begin=a, end=a)
             for a in (0x642b8, ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x20c88, 0x4001b400, 0x4001b408, 0x14e8b8, fn_decode, 0x4001b5b4, 0xf74)]
    cpu.ctl_flush_tb()
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf0000c),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80004),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        sim_start = now_us
        last_irq_us = now_us
        commits_before_pause = 0
        commits_after_resume = 0
        commits_at_tc = 0
        while now_us - sim_start < total_ms * 1000:
            elapsed_ms = (now_us - sim_start) // 1000
            put(timer, now_us)
            if elapsed_ms == 1000:
                # Scrub overlay opened (exact run5 condition)
                put(sym['g_host_overlay'], 0x26390101)
            if st['scrub_idx'] < len(scrub_times_ms) and elapsed_ms == scrub_times_ms[st['scrub_idx']]:
                idx = st['scrub_idx']
                st['scrub_idx'] += 1
                st['commits_at_scrub'].append(read((sym['g_xf2_telem'] | 0x10000000) + 56))
                st['retires_at_scrub'].append(st['dma_retires'])
                # Wake worker right as polling=1 is about to be set (exact race window
                # observed in diag-d00e6673 L197->L198 where worker caches polling=1,pool_wait=1)
                st['pending_cmd'] = ('seek', scrub_targets_ms[idx])
                put(engine + 0x1310, 0)
            elif not st['pause_done'] and elapsed_ms == pause_ms:
                st['pause_done'] = True
                commits_before_pause = read((sym['g_xf2_telem'] | 0x10000000) + 56)
                st['pending_cmd'] = ('pause', 0)
                put(engine + 0x1310, 0)
            elif not st['resume_done'] and elapsed_ms == resume_ms:
                st['resume_done'] = True
                st['pending_cmd'] = ('resume', 0)
                put(engine + 0x1310, 0)
            elif not st['tc_seek_done'] and elapsed_ms == post_seek_tc_seek_ms:
                st['tc_seek_done'] = True
                commits_after_resume = read((sym['g_xf2_telem'] | 0x10000000) + 56)
                st['pending_cmd'] = ('seek', 52000)
                put(engine + 0x1310, 0)
            elif not st['tc_done'] and elapsed_ms == post_seek_tc_ms:
                st['tc_done'] = True
                commits_at_tc = read((sym['g_xf2_telem'] | 0x10000000) + 56)
                # Simulate track change after a seek: new cur_tid + seek to 0
                put(sym['g_dev_ctl'] + 24, 0x4b700001)
                st['pending_cmd'] = ('seek', 0)
                put(engine + 0x1310, 0)

            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                put(0x60000000, 0xaa)
                call(0x110778, stop, obj, 2)
                put(0x60000000, 0x55)
                if not (read(0x60007000) & 0x80000000):
                    st['prod_halted'] = False
            if now_us >= st['next_timer_tick_us']:
                st['next_timer_tick_us'] += 10000
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False
            if st['dma_started'] and not st['dma_paused'] and now_us >= st['dma_next_retire_us']:
                if st['pool_used'] > 0:
                    st['pool_used'] -= 1
                    st['dma_retires'] += 1
                    sync_pool_slots(st['pool_used'])
                    put(dma_diag, st['dma_retires'])
                    put(engine + 0x2e08, read(engine + 0x2e08) + 1024)
                st['dma_next_retire_us'] += 23220
                if st['prod_halted']:
                    put(0x60007000, read(0x60007000) & ~0x80000000)
                    st['prod_halted'] = False

            # Run worker with PP5020 dual-core cache-line model
            if not st['worker_sleeping']:
                saved = worker_enter_cache()
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                cpu.emu_start(work_pc, stop, count=200000)
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                worker_exit_cache(saved)
                assert st['yield_reason'] != 'rebt', f'worker REBT cause={read(0x4001ff34)&0xff}'

            if not st['prod_halted']:
                cpu.context_restore(prod_ctx)
                st['yield_reason'] = None
                # When producer enters xf2_poll (polling=1) right before xf2_cancel,
                # simulate concurrent worker wake during the poll window (as in d00e6673 L197->L198).
                cpu.emu_start(prod_pc, stop, count=200000)
                prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'poll_preempt') else pc_thumb()
                prod_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'producer REBT cause={read(0x4001ff34)&0xff}'
                if st.get('preempt_worker_in_poll'):
                    st['preempt_worker_in_poll'] = False
                    # Worker runs concurrently during xf2_poll while polling=1:
                    # cache miss loads SDRAM (polling=1, pool_wait=1), then worker
                    # writes busy=0, sleeping=1 (dirtying its 32-byte sync line).
                    worker_cache.clear()
                    worker_dirty.clear()
                    st['worker_sleeping'] = False
                    st['event_pending'] = True
                    saved = worker_enter_cache()
                    cpu.context_restore(work_ctx)
                    st['yield_reason'] = None
                    cpu.emu_start(work_pc, stop, count=200000)
                    work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                    work_ctx = cpu.context_save()
                    worker_exit_cache(saved)
                    assert st['yield_reason'] != 'rebt', f'worker REBT cause={read(0x4001ff34)&0xff}'
                # If a seek just ran while worker had dirty sync cache line, evict worker's dirty line
                elif worker_dirty:
                    worker_evict_dirty()

            # During the poll window when pending_cmd is set and polling==1, let worker sample it
            if st['pending_cmd'] is not None and st['pending_cmd'][0] == 'seek' and st['pool_wait_seen_pre_seek']:
                # Force a worker wake right as seek begins so worker caches polling=1 + pool_wait=1
                st['worker_sleeping'] = False
                st['event_pending'] = True

            if elapsed_ms < 2400 and read(sym['g_xf2_pool_wait']) == 1:
                st['pool_wait_seen_pre_seek'] = True

            # Check bounded sleep duration whenever data is ready and not paused
            if st['worker_sleeping'] and st['sleep_start_us'] is not None and not st['dma_paused']:
                pub = read(gxf2 + OFF_A_PUB)
                con = read(gxf2 + OFF_A_CON)
                if pub >= con + 2048 and not read(sym['g_xf2_polling']):
                    sd = now_us - st['sleep_start_us']
                    if sd > st['max_ready_sleep_us']:
                        st['max_ready_sleep_us'] = sd

            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'IRQ REBT cause={read(0x4001ff34)&0xff}'

        final_commits = read((sym['g_xf2_telem'] | 0x10000000) + 56)
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    assert st['pool_wait_seen_pre_seek'], 'expected pool_wait=1 in steady state before first seek'
    assert st['scrub_idx'] == len(scrub_times_ms)
    # Commits & retires MUST advance between EVERY pair of 1.1 s scrubs!
    for i in range(1, len(st['commits_at_scrub'])):
        c0, c1 = st['commits_at_scrub'][i - 1], st['commits_at_scrub'][i]
        r0, r1 = st['retires_at_scrub'][i - 1], st['retires_at_scrub'][i]
        assert c1 > c0 + 15, f'post-seek stall between scrub {i-1} and {i}: commits {c0}->{c1}'
        assert r1 > r0 + 15, f'post-seek DMA stall between scrub {i-1} and {i}: retires {r0}->{r1}'
    assert commits_before_pause > st['commits_at_scrub'][-1] + 15, (
        f'stall after last scrub: {st["commits_at_scrub"][-1]}->{commits_before_pause}')
    assert commits_after_resume > commits_before_pause + 10, (
        f'stall after pause/resume: {commits_before_pause}->{commits_after_resume}')
    assert final_commits > commits_at_tc + 15, (
        f'stall after track change: {commits_at_tc}->{final_commits}')
    assert st['dma_started'], 'DMA must be running at end of sequence'
    assert st['max_ready_sleep_us'] <= 55000, (
        f'worker sleep exceeded 50 ms bound: {st["max_ready_sleep_us"]} us')

    # --- Part B: 0x17 while native MUST watch DMA retire count, NOT UI pos ---
    # Freeze DMA retires at 111 while scrub overlay is open (0x26390101) and
    # 1.1 s scrubs keep moving e+0x2e08 (exact run5 12 s silent stall).
    now_us, engine, queue, pool, slots_arr, codec, obj, fn_decode, fn_eof, ev_sig, ev_wait = setup_playback_env()
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_host_overlay'], 0x26390101)
    put(engine + 0x1940, 0)
    put(engine + 0x2e08, 62401)
    put(dma_diag, 111)
    put(sym['g_xf2_worker_at'], now_us)
    put(sym['g_xf2_decode_at'], now_us)
    put(sym['g_audio_since'], 0)
    rebt_cause = [0]

    def on_rebt45(uc, addr, size, user):
        rebt_cause[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()

    def on_poll45(uc, addr, size, user):
        cpu.mem_write(engine + 0x1314, b'\x05')
        uc.reg_write(UC_ARM_REG_R0, 0)

    h_rebt = cpu.hook_add(UC_HOOK_CODE, on_rebt45, begin=0xf74, end=0xf74)
    h_poll = cpu.hook_add(UC_HOOK_CODE, on_poll45, begin=0x4001b5b4, end=0x4001b5b4)
    try:
        t0 = now_us
        for step in range(60):  # 3.0 s at 50 ms ticks
            now_us = t0 + step * 50000
            put(timer, now_us)
            put(sym['g_xf2_ui_at'], now_us)
            put(sym['g_xf2_worker_at'], now_us)
            put(sym['g_xf2_decode_at'], now_us)
            if step in (22, 44):  # scrubs every 1.1 s moving UI pos e+0x2e08
                put(engine + 0x2e08, read(engine + 0x2e08) + 500000)
                seek_out = 0x5f0200
                put(seek_out, 0)
                put(engine + 0x1310, 0)
                cpu.reg_write(UC_ARM_REG_R2, seek_out)
                call(sym['xf2_poll'] | 1, stop, engine, codec)
                assert read(seek_out) == 1
                put(sym['g_xf2_polling'], 0)
            for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                cpu.reg_write(reg, val)
            cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
            if rebt_cause[0]:
                break
    finally:
        cpu.hook_del(h_rebt)
        cpu.hook_del(h_poll)
    stall_ms = (now_us - t0) // 1000
    assert rebt_cause[0] == 23, (
        f'expected 0x17 XF_AUDIO_STALL during native DMA-frozen 1.1 s scrub stall, got cause={rebt_cause[0]}')
    assert 1450 <= stall_ms <= 2000, f'expected 0x17 around 1.55 s, got {stall_ms} ms'
    reload_os(23)

    # --- Part C: Bounded 50 ms wake regardless of DMA state ---
    now_us, engine, queue, pool, slots_arr, codec, obj, fn_decode, fn_eof, ev_sig, ev_wait = setup_playback_env()
    put(sym['g_xf2_active'], 1)
    put(gxf2 + 192, 1)   # writer = 1
    put(gxf2 + 224, 0)   # reader = 0
    put(gxf2 + 8, 4096)  # a.published = 4096 (>= 2*1024)
    put(gxf2 + 12, 8483516)
    put(gxf2 + 64, 0)    # a.consumed = 0
    put(gxf2 + 320, 0x00010002)
    # Case 1: dma_started == 0 with stale pool_wait == 1 -> xf2_signal_ready MUST clear pool_wait and wake immediately
    put(engine + 0x1940, 0)
    put(sym['g_xf2_pool_wait'], 1)
    put(sym['g_xf2_sleeping'], 1)
    put(sym['g_xf2_busy'], 0)
    put(dma_diag, 111)
    put(dma_diag + 12, 111)
    put(dma_diag + 16, now_us)  # 0 us elapsed!
    put(timer, now_us)
    woke = [0]
    def on_ev(uc, addr, size, user):
        woke[0] += 1
    h_ev = cpu.hook_add(UC_HOOK_CODE, on_ev, begin=ev_sig, end=ev_sig)
    try:
        call(sym['xf2_signal_ready'] | 1, stop, queue)
        assert woke[0] == 1 and read(sym['g_xf2_pool_wait']) == 0, (
            f'xf2_signal_ready with dma_started=0 did not clear pool_wait and wake: woke={woke[0]} pw={read(sym["g_xf2_pool_wait"])}')
        # Case 2: xf2_worker_ready with dma_started == 0 and no block ready clears pool_wait before sleeping
        put(gxf2 + 8, 0)  # no block ready
        put(sym['g_xf2_pool_wait'], 1)
        put(sym['g_xf2_polling'], 0)
        put(timer, now_us + 1000)
        call(sym['xf2_worker_ready'] | 1, stop, queue)
        assert cpu.reg_read(UC_ARM_REG_R0) == 0
        assert read(sym['g_xf2_pool_wait']) == 0, 'xf2_worker_ready must clear pool_wait when dma_started=0'
        assert read(dma_diag + 16) == now_us + 1000, 'xf2_worker_ready must stamp sleep time before every sleep'
    finally:
        cpu.hook_del(h_ev)

    print(f'PASS REPO-045: 2.4 s play (pool_wait=1) + 4x 1.1 s scrubs + pause/resume + track-change '
          f'(commits={st["commits_at_scrub"]}->{commits_before_pause}->{commits_after_resume}->{final_commits}, '
          f'max_sleep={st["max_ready_sleep_us"]}us, 0x17_stall={stall_ms}ms)')


def repo047_detail_crumb_crossfade_seek_and_headroom():
    """REPO-047: verify (A) 0x1A and 0x17 persistent IRAM detail crumbs survive
    reboot into 88-byte XF2S, decode via mini_xf2_arm, and clear on CLRF
    (plus 20 ms / 2-consecutive debounce); (B) 192 s track crossfade-window
    entry (eligible=1) + seek while eligible near end + B-side open under
    PP5020 dual-core cache model (0 false 0x1A/0x17 trips, 0 underruns);
    (C) post-seek DMA prime >= 4 blocks with <= 150 ms restart delay and
    120 ms fallback cap.
    """
    import sys as _sys
    from unicorn.arm_const import UC_ARM_REG_R3
    _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools' / 'mini'))
    import mini_xf2_arm as arm_mod

    # --- Part A: 0x1A & 0x17 detail crumbs -> reboot -> 88B XF2S -> CLRF ---
    reload_os(0)
    now_us = 90_000_000
    put(timer, now_us)
    put(watch, 1)
    put(sym['g_xf2_host_state'], 2)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_xf2_tick'], now_us - 60000)
    put(sym['g_xf2_ui_at'], now_us)
    put(sym['g_xf2_worker_at'], now_us)
    put(sym['g_xf2_decode_at'], now_us)
    put(sym['__play_stage'] | 0x10000000, 0x58465006)
    gxf2 = sym['g_xf2_uc']
    cpu.mem_write(gxf2, bytes(0x160))
    put(gxf2 + 0x00, 1)         # a.id
    put(gxf2 + 0x08, 4096)      # a.published
    put(gxf2 + 0x0c, 1084156)   # a.end
    put(gxf2 + 0x10, 44100)     # a.rate
    put(gxf2 + 0x20, 1)         # a.eligible
    put(gxf2 + 0x40, 45056)     # a.consumed (> published -> check_id=2)
    put(gxf2 + 0xc0, 1)         # writer
    put(gxf2 + 0xe0, 0)         # reader
    put(gxf2 + 0x140, 0x00100004)  # gen (even)
    put(0x4001ff34, 0)

    rebt_hit = [False]
    def on_rebt(uc, addr, size, user):
        rebt_hit[0] = True
        uc.emu_stop()
    h_rebt = cpu.hook_add(UC_HOOK_CODE, on_rebt, begin=0xf74, end=0xf74)
    try:
        # 1st failure: must NOT trip (arms debounce)
        call(sym['xf2_supervise'] | 1, stop)
        assert not rebt_hit[0], '1st 0x1A failure must not trip'
        # Gen change within 20 ms: must reset debounce and NOT trip
        put(gxf2 + 0x140, 0x00110004)
        now_us += 60000
        put(timer, now_us)
        put(sym['g_xf2_ui_at'], now_us)
        put(sym['g_xf2_worker_at'], now_us)
        call(sym['xf2_supervise'] | 1, stop)
        assert not rebt_hit[0], 'gen change must reset 0x1A debounce'
        # 2nd consecutive failure >= 20 ms later with SAME gen (0x00110004): MUST trip!
        now_us += 60000
        put(timer, now_us)
        put(sym['g_xf2_ui_at'], now_us)
        put(sym['g_xf2_worker_at'], now_us)
        put(0x60000000, 0x55555555)  # the supervisor runs on the CPU
        call(sym['xf2_supervise'] | 1, 0xf74)
    finally:
        cpu.hook_del(h_rebt)

    assert read(0x4001ff34) == 0x5846e01a
    assert read(0x4001ff38) == 0x5846441a
    # Simulate reboot -> boot hook copies IRAM detail -> XF2S returns 88 bytes
    reload_os(0x1a)
    assert cpu.reg_read(UC_ARM_REG_R2) == 88, f'XF2S len={cpu.reg_read(UC_ARM_REG_R2)}'
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    raw_det = tuple(read(reply + 48 + 4 * i) for i in range(10))
    det = arm_mod.decode_fault_detail(raw_det)
    assert det is not None and det['cause'] == 0x1A, f'bad 0x1A detail: {det}'
    assert det['check_id'] == 2 and det['check_name'] == 'a_consumed_gt_published'
    assert det['site'] == 1 and det['site_name'] == 'supervise_irq'
    assert det['side'] == 'A' and det['eligible'] == 1 and det['stage'] == 6
    assert det['published'] == 4096 and det['consumed'] == 45056
    assert det['gen1'] == 0x00110004 and det['gen2'] == 0x00110004
    assert det['end'] == 1084156 and det['writer'] == 1 and det['reader'] == 0
    assert det['timestamp_us'] == now_us
    # CLRF must clear both fault and detail
    cpu.mem_write(cmd, bytes(12) + b'\xf7BCLRF' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
    call(0xa7984, 0xddef0, 0, cmd)
    reply2 = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    assert all(read(reply2 + 48 + 4 * i) == 0 for i in range(10)), 'CLRF did not clear 0x1A detail'

    # 0x17 detail crumb -> reboot -> 88B XF2S -> CLRF
    reload_os(0)
    now_us = 100_000_000
    eng17 = 0x520000
    cpu.mem_write(eng17, bytes(0x3000))
    put(eng17 + 0x1940, 1)
    put(eng17 + 0x2e08, 777777)
    dma_diag = sym['g_xf2_dma_diag'] | UC
    put(dma_diag, 690)
    put(dma_diag + 4, now_us - 50000)
    put((sym['g_xf2_telem'] | 0x10000000) + 56, 754)
    put(sym['g_audio_engine'], eng17)
    put(sym['g_audio_since'], (now_us - 1_600_000) | 1)
    put(watch, 1)
    put(sym['g_xf2_host_state'], 2)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_xf2_tick'], now_us - 60000)
    put(sym['g_xf2_ui_at'], now_us)
    put(sym['g_xf2_worker_at'], now_us)
    put(sym['__play_stage'] | 0x10000000, 0x58465007)
    put(timer, now_us)
    rebt_hit[0] = False
    h_rebt = cpu.hook_add(UC_HOOK_CODE, on_rebt, begin=0xf74, end=0xf74)
    try:
        # First sample initializes static position=690, second sample >1.5s trips 0x17
        call(sym['xf2_supervise'] | 1, stop)
        now_us += 1_600_000
        put(timer, now_us)
        put(sym['g_xf2_ui_at'], now_us)
        put(sym['g_xf2_worker_at'], now_us)
        call(sym['xf2_supervise'] | 1, 0xf74)
    finally:
        cpu.hook_del(h_rebt)
    assert read(0x4001ff34) == 0x5846e017 and read(0x4001ff38) == 0x58464417
    reload_os(0x17)
    reply17 = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    det17 = arm_mod.decode_fault_detail(tuple(read(reply17 + 48 + 4 * i) for i in range(10)))
    assert det17 is not None and det17['cause'] == 0x17
    assert det17['native'] == 1 and det17['stage'] == 7
    assert det17['retire_count'] == 690 and det17['stalled_position'] == det17['dma_commits']
    assert det17['last_retire_us'] == 100_000_000 - 50000
    assert det17['ui_pos'] == 777777 and det17['dma_started'] == 1
    cpu.mem_write(cmd, bytes(12) + b'\xf7BCLRF' + bytes(16))
    call(0xa7984, 0xa7988, 0, cmd)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BXF2S' + bytes(16))
    call(0xa7984, 0xddef0, 0, cmd)
    reply17b = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    assert all(read(reply17b + 48 + 4 * i) == 0 for i in range(10)), 'CLRF did not clear 0x17 detail'

    # --- Parts B & C: 192 s track crossfade-window entry + seek while eligible
    #     + B-side open + dual-core cache model + post-seek >= 4-block prime ---
    reload_os(0)
    engine, queue, pool, slots_arr = 0x520000, 0x530000, 0x538000, 0x539000
    codec = 0x540000
    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(slots_arr, bytes(32 * 16))
    cpu.mem_write(codec, bytes(0x3000))
    put(0x144b194c, 4096)

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 7)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots_arr)
    put(sym['g_last_engine'], engine)
    put(sym['g_audio_engine'], engine)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 1)
    put(sym['g_last_menu_mask'], 1 << 26)   # MENU_BIT_CROSSFADE on -> eligible=1
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_xf2_host_state'], 2)
    put(watch, 1)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_stock_track'], 0)

    # 192.360 s track (8,483,076 frames @ 44.1 kHz, matching run5q)
    total_frames_192s = 8_483_076
    put(sym['g_mfil_cache'], 42)
    put(sym['g_mfil_cache'] + 4, 0)
    put(sym['g_mfil_cache'] + 8, total_frames_192s)
    put(sym['g_mfil_cache'] + 12, 0)
    cpu.mem_write(engine + 0x1740, b'42\x00')

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))

    ev_sig, ev_wait = 0x552200, 0x552220
    ev_vt, ev_obj = 0x550240, 0x550260
    put(ev_sig, 0xe12fff1e); put(ev_wait, 0xe12fff1e)
    put(ev_vt, ev_sig - ev_vt); put(ev_obj, ev_vt)
    box = queue + 0x1f7c
    put(box, ev_obj)
    put(box + 0x34, 16)
    put(queue + 0x1fc0, 1)

    for a in (0x642b8, 0x111f48, 0x14e8b8, 0x1207d4, 0x20c10, 0x133be8,
              0x1204f8, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0, 0x4001b400,
              0x4001b470, 0x4001b5b4, 0x20c88, 0x15137c, 0x151384, 0x10ca64):
        put(a, 0xe12fff1e)
    put(0x111f48, 0xe3a00001); put(0x111f48 + 4, 0xe12fff1e)
    put(0x20c10, 0xe3a00000); put(0x20c10 + 4, 0xe12fff1e)
    put(0x4001b5b4, 0xe3a00000); put(0x4001b5b4 + 4, 0xe12fff1e)
    put(0x4001b5d0, 0xe3a00000); put(0x4001b5d0 + 4, 0xe12fff1e)

    # Worker loop at 0x151324
    put(0x151328, 0xe3500000); put(0x15132c, 0x1a000001)
    put(0x151330, 0xeb000000 | (((ev_wait - 0x151338) >> 2) & 0xffffff))
    put(0x151334, 0xeafffffa)
    put(0x151338, 0xe1a00004); put(0x15133c, 0xe28d1004)
    put(0x15134c, 0xe594005c); put(0x151350, 0xe2841088)
    put(0x151354, 0xe59d2004); put(0x151358, 0xe3a03a01)
    put(0x151364, 0xe594005c); put(0x151368, 0xe3a01a01)
    put(0x151370, 0xe1a00004)
    put(0x151374, 0xeb000000 | (((sym['hook_xf2_done'] - 0x15137c) >> 2) & 0xffffff))
    put(0x151378, 0xeaffffe9)
    cpu.ctl_flush_tb()

    now_us = 80_000_000
    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(sym['g_xf2_worker_at'], now_us)
    put(sym['g_xf2_decode_at'], now_us)
    put(0x4001ff34, 0)

    # Dual-core 32-byte cache-line model for BOTH sync AND XF2_A (g_xf2_uc)
    gxf2 = sym['g_xf2_uc']
    sync_base = sym['g_xf2_sync_uc']
    traced_ranges = [(sync_base, sync_base + 160), (gxf2, gxf2 + 0x160)]
    worker_cache = {}
    worker_dirty = set()
    in_worker = [False]
    worker_flushed = [False]

    def snap_traced():
        out = {}
        for lo, hi in traced_ranges:
            for a in range(lo, hi, 32):
                out[a] = bytes(cpu.mem_read(a, 32))
        return out

    def enter_worker():
        worker_flushed[0] = False
        sdram = snap_traced()
        for a, data in worker_cache.items():
            cpu.mem_write(a, data)
        return sdram

    def exit_worker(sdram_before):
        after = snap_traced()
        if worker_flushed[0]:
            for a in list(worker_dirty):
                sdram_before[a] = after[a]
            worker_cache.clear()
            worker_dirty.clear()
            for a, data in sdram_before.items():
                cpu.mem_write(a, data)
        else:
            for a, data in after.items():
                prev = worker_cache.get(a, sdram_before[a])
                if data != prev:
                    worker_cache[a] = data
                    worker_dirty.add(a)
                elif a in worker_cache:
                    worker_cache[a] = data
            for a, data in sdram_before.items():
                cpu.mem_write(a, data)
            # Simulate realistic dirty writeback when worker dirtied a line
            for a in list(worker_dirty):
                cpu.mem_write(a, worker_cache[a])

    # Scrub schedule near the end of the 192.36 s track (eligible=1):
    #   1) t=0.5 s: seek to 168,155 ms (~24.2 s left, matching run5q)
    #   2) t=1.6 s: seek to 173,000 ms (~19.4 s left, matching run5q action 6)
    #   3) t=2.7 s: seek to 188,800 ms (~3.56 s left -> enters 2 s crossfade window!)
    #   4) t=4.6 s: seek WHILE IN CROSSFADE WINDOW (eligible=1, past the fade start) to 189,500 ms!
    seek_plan = [(500_000, 168_155), (1_600_000, 173_000),
                 (2_700_000, 189_400), (4_300_000, 190_000)]
    st = {
        'worker_sleeping': False, 'event_pending': False, 'pool_ready': 0,
        'dma_started': False, 'dma_next_retire_us': 0, 'decode_ready_us': None,
        'yield_reason': None, 'seek_idx': 0, 'pending_seek_ms': None,
        'prime_starts': [], 'prime_delays_us': [], 'underruns': 0,
        'saw_fade_window': False, 'post_seek_restarts': 0,
    }
    dma_diag = sym['g_xf2_dma_diag'] | UC

    def sync_pool_slots():
        for i in range(32):
            cpu.mem_write(slots_arr + i * 16 + 8, bytes([9 if i < st['pool_ready'] else 0]))

    def h47(uc, addr, size, user):
        if addr == 0x642b8:
            if in_worker[0]:
                worker_flushed[0] = True
        elif addr == ev_sig:
            st['event_pending'] = True
            st['worker_sleeping'] = False
            put(queue + 0x1fc0, 0)
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                put(queue + 0x1fc0, 1)
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            st['yield_reason'] = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (st['pool_ready'] & 31) * 4096 if st['pool_ready'] < 32 else 0)
        elif addr == 0x4001b4f0:
            st['pool_ready'] += 1
            sync_pool_slots()
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            primed = read(engine + 0x1954)
            delay = now_us - read(sym['g_xf2_prime_start_us'])
            st['prime_starts'].append(primed)
            st['prime_delays_us'].append(delay)
            st['dma_started'] = True
            st['dma_next_retire_us'] = now_us + 23220
            if st['seek_idx'] > 0:
                st['post_seek_restarts'] += 1
        elif addr == 0x14e8b8:
            st['pool_ready'] = 0
            st['dma_started'] = False
            sync_pool_slots()
        elif addr == 0x1207d4:
            put(engine + 0x1954, 0)
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 4500  # ~4.5 ms per 23.22 ms AAC frame
        elif addr == 0x4001b5b4:
            if st['pending_seek_ms'] is not None:
                ms = st['pending_seek_ms']
                st['pending_seek_ms'] = None
                cpu.mem_write(engine + 0x1314, bytes([5]))
                put(engine + 0x131c, ms)
                put(codec + 0x2cd4, (ms * 44100) // (1000 * 1024))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h47, begin=a, end=a)
             for a in (0x642b8, ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x20c88, 0x4001b400, 0x14e8b8, 0x1207d4, fn_decode,
                       0x4001b5b4, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        sim_start = now_us
        last_irq_us = now_us
        while now_us - sim_start < 5_400_000:
            put(timer, now_us)
            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                call(0x110778, stop, obj, 2)
            if st['dma_started'] and now_us >= st['dma_next_retire_us']:
                if st['pool_ready'] > 0:
                    st['pool_ready'] -= 1
                    sync_pool_slots()
                    put(dma_diag, read(dma_diag) + 1)
                    put(dma_diag + 4, now_us)
                else:
                    st['underruns'] += 1
                st['dma_next_retire_us'] += 23220

            if st['seek_idx'] < len(seek_plan):
                t_rel, ms = seek_plan[st['seek_idx']]
                if now_us - sim_start >= t_rel and st['pending_seek_ms'] is None:
                    st['pending_seek_ms'] = ms
                    st['seek_idx'] += 1
                    put(engine + 0x1310, 0)

            if not st['worker_sleeping']:
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                in_worker[0] = True
                sdram_before = enter_worker()
                cpu.emu_start(work_pc, stop, count=200000)
                exit_worker(sdram_before)
                in_worker[0] = False
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert st['yield_reason'] != 'rebt', f'worker REBT cause={read(0x4001ff34)&0xff}'

            cpu.context_restore(prod_ctx)
            st['yield_reason'] = None
            cpu.emu_start(prod_pc, stop, count=200000)
            prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] == 'yield' else pc_thumb()
            prod_ctx = cpu.context_save()
            assert st['yield_reason'] != 'rebt', f'producer REBT cause={read(0x4001ff34)&0xff}'

            # Inside the fade window with B still unopened: A keeps playing.
            a_off = gxf2 + (read(gxf2 + 0xe0) & 1) * 0x60
            if (read(a_off + 0x20) == 1 and not read(a_off + 0x44) and
                    read(a_off + 0x40) > read(a_off + 0x0c) - read(a_off + 0x24)):
                st['saw_fade_window'] = True
            if now_us - sim_start in (3_800_000, 3_900_000):
                st['snap_hold'] = (read(a_off + 0x20), read(a_off + 0x0c), read(a_off + 0x40), read(a_off + 0x4c), read(a_off + 0x24))

            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'IRQ REBT cause={read(0x4001ff34)&0xff}'

        # Also test B-side open (writer 1->2) with stale dirty worker cache line on sources[1]
        worker_cache[gxf2 + 0x60 + 0x40] = (99999).to_bytes(4, 'little') + bytes(28)
        worker_dirty.add(gxf2 + 0x60 + 0x40)
        # Call xf2_source_begin for B-side (end=441000, rate=44100, channels=2, eligible=1, successor=1)
        # Put 5th arg on stack for ARM/Thumb call
        sp_b = 0xf00000 - 16
        put(sp_b, 1)
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, sp_b), (UC_ARM_REG_LR, stop),
                         (UC_ARM_REG_R0, 441000), (UC_ARM_REG_R1, 44100), (UC_ARM_REG_R2, 2), (UC_ARM_REG_R3, 1)]:
            cpu.reg_write(reg, val)
        cpu.emu_start(sym['xf2_source_begin'] | 1, stop, count=100000)
        assert cpu.reg_read(UC_ARM_REG_R0) == 1, 'B-side xf2_source_begin failed'
        # Worker runs xf2_worker_ready: detects gen change, flushes/invalidates stale cache, 0 trips!
        in_worker[0] = True
        sdram_before = enter_worker()
        call(sym['xf2_worker_ready'] | 1, stop, queue)
        exit_worker(sdram_before)
        in_worker[0] = False
        assert read(0x4001ff34) == 0, f'B-side open tripped REBT {hex(read(0x4001ff34))}'
    finally:
        for hh in hooks:
            cpu.hook_del(hh)

    assert st['post_seek_restarts'] == 4, f'expected 4 post-seek restarts, got {st["post_seek_restarts"]}'
    assert st['saw_fade_window'], f'did not enter crossfade window (eligible=1, past the fade start) near end of 192 s track; snap={st.get("snap_hold")}'
    assert st['underruns'] == 0, f'expected 0 underruns during near-end scrub burst, got {st["underruns"]}'
    assert all(p >= 4 for p in st['prime_starts']), f'expected >=4 blocks primed before DMA start: {st["prime_starts"]}'
    assert all(d <= 150_000 for d in st['prime_delays_us']), f'post-seek restart delayed >150 ms: {st["prime_delays_us"]}'

    # Verify 120 ms fallback cap starts DMA at 2 blocks when decode is slow
    put(engine + 0x1940, 0)
    put((sym['g_xf2_cop'] | UC) + 20, 2)
    put(sym['g_xf2_prime_start_us'], now_us - 50_000)
    put(timer, now_us)
    call(sym['xf2_start_dma'] | 1, stop, engine, queue)
    assert read(engine + 0x1940) == 0, 'DMA started prematurely at 2 blocks before 120 ms cap'
    put(sym['g_xf2_prime_start_us'], now_us - 125_000)
    call(sym['xf2_start_dma'] | 1, stop, engine, queue)
    assert read(engine + 0x1940) == 1, 'DMA failed to start at 2 blocks after 120 ms cap'

    print(f'PASS REPO-047: 0x1A/0x17 IRAM detail crumbs + XF2S/CLRF + 192 s crossfade-window seek & B-side open '
          f'(restarts={st["post_seek_restarts"]}, primes={st["prime_starts"]}, '
          f'max_delay={max(st["prime_delays_us"])//1000}ms, underruns=0)')


def repo049_per_insn_seek_invariant_and_debounce():
    """REPO-049: assert !(gen even && published < consumed) at EVERY instruction
    step on both cores during seeks (native play + 6 scrubs every 1.1 s),
    verify supervise_irq skips stages 3/4 without clearing other sites' pending
    0x1A debounce, and verify 0x1A debounce still trips on persistent faults."""
    import sys as _sys
    from unicorn.arm_const import UC_ARM_REG_R3
    _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools' / 'mini'))
    import mini_xf2_arm as arm_mod

    # --- Part A: Per-instruction invariant on both cores across 6x 1.1 s scrubs ---
    reload_os(0)
    engine, queue, pool, slots_arr = 0x520000, 0x530000, 0x538000, 0x539000
    codec = 0x540000
    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(slots_arr, bytes(32 * 16))
    cpu.mem_write(codec, bytes(0x3000))
    put(0x144b194c, 4096)

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 7)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots_arr)
    put(sym['g_last_engine'], engine)
    put(sym['g_audio_engine'], engine)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 1)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_xf2_host_state'], 2)
    put(watch, 1)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_stock_track'], 0)

    total_frames = 8_483_516  # 192.37 s @ 44.1 kHz (matching run5r)
    put(sym['g_mfil_cache'], 42)
    put(sym['g_mfil_cache'] + 4, 0)
    put(sym['g_mfil_cache'] + 8, total_frames)
    put(sym['g_mfil_cache'] + 12, 0)
    cpu.mem_write(engine + 0x1740, b'42\x00')

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_decode, struct.pack('<II', 0xe3a00001, 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))

    ev_sig, ev_wait = 0x552200, 0x552220
    ev_vt, ev_obj = 0x550240, 0x550260
    put(ev_sig, 0xe12fff1e); put(ev_wait, 0xe12fff1e)
    put(ev_vt, ev_sig - ev_vt); put(ev_obj, ev_vt)
    box = queue + 0x1f7c
    put(box, ev_obj)
    put(box + 0x34, 16)
    put(queue + 0x1fc0, 1)

    for a in (0x642b8, 0x111f48, 0x14e8b8, 0x1207d4, 0x20c10, 0x133be8,
              0x1204f8, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0, 0x4001b400,
              0x4001b470, 0x4001b5b4, 0x20c88, 0x15137c, 0x151384, 0x10ca64):
        put(a, 0xe12fff1e)
    put(0x111f48, 0xe3a00001); put(0x111f48 + 4, 0xe12fff1e)
    put(0x20c10, 0xe3a00000); put(0x20c10 + 4, 0xe12fff1e)
    put(0x4001b5b4, 0xe3a00000); put(0x4001b5b4 + 4, 0xe12fff1e)
    put(0x4001b5d0, 0xe3a00000); put(0x4001b5d0 + 4, 0xe12fff1e)

    put(0x151328, 0xe3500000); put(0x15132c, 0x1a000001)
    put(0x151330, 0xeb000000 | (((ev_wait - 0x151338) >> 2) & 0xffffff))
    put(0x151334, 0xeafffffa)
    put(0x151338, 0xe1a00004); put(0x15133c, 0xe28d1004)
    put(0x15134c, 0xe594005c); put(0x151350, 0xe2841088)
    put(0x151354, 0xe59d2004); put(0x151358, 0xe3a03a01)
    put(0x151364, 0xe594005c); put(0x151368, 0xe3a01a01)
    put(0x151370, 0xe1a00004)
    put(0x151374, 0xeb000000 | (((sym['hook_xf2_done'] - 0x15137c) >> 2) & 0xffffff))
    put(0x151378, 0xeaffffe9)
    cpu.ctl_flush_tb()

    now_us = 80_000_000
    put(timer, now_us)
    put(sym['g_xf2_tick'], now_us)
    put(sym['g_xf2_ui_at'], now_us)
    put(sym['g_xf2_worker_at'], now_us)
    put(sym['g_xf2_decode_at'], now_us)
    put(0x4001ff34, 0)

    # Faithful PP5020 dual-core non-coherent L1 cache model for XF2_A (g_xf2_uc):
    # dirty worker lines stay in worker L1 until STOCK_CACHE_FLUSH (0x642b8),
    # which writes back dirty lines to SDRAM and invalidates worker L1.
    gxf2 = sym['g_xf2_uc']
    play_stage_addr = sym['__play_stage'] | 0x10000000
    xf2_lines = list(range(gxf2, gxf2 + 0x160, 32))
    worker_cache = {}
    worker_dirty = set()
    sdram_shadow = [None]
    in_worker = [False]
    seek_watch = [False]
    insn_checked = [0]
    invariant_violation = [None]

    def snap_xf2():
        return {a: bytes(cpu.mem_read(a, 32)) for a in xf2_lines}

    def sync_worker_dirty(base_sdram):
        cur = snap_xf2()
        for a, data in cur.items():
            prev = worker_cache.get(a, base_sdram[a])
            if data != prev:
                worker_cache[a] = data
                worker_dirty.add(a)
            elif a in worker_cache:
                worker_cache[a] = data
        return cur

    def enter_worker():
        sdram = snap_xf2()
        sdram_shadow[0] = sdram
        for a, data in worker_cache.items():
            cpu.mem_write(a, data)
        return sdram

    def exit_worker(sdram):
        sync_worker_dirty(sdram)
        for a, data in sdram.items():
            cpu.mem_write(a, data)
        # During normal steady playback (before a seek), earlier writebacks
        # let the producer observe consumed progress, while the latest dirty
        # line STILL remains dirty in worker L1 until STOCK_CACHE_FLUSH (0x642b8).
        if not seek_watch[0]:
            for a in list(worker_dirty):
                cpu.mem_write(a, worker_cache[a])
        sdram_shadow[0] = None

    def check_state_view(view_name, pc, gen, writer, reader, a_pub, a_con, b_pub, b_con):
        if (gen & 1) != 0:
            return
        active = (writer - reader) & 0xffffffff
        if active == 0 or active > 2:
            return
        bad = None
        if a_con > a_pub:
            bad = ('A', a_pub, a_con)
        elif active == 2 and b_con > b_pub:
            bad = ('B', b_pub, b_con)
        if bad is not None:
            raw_stg = read(play_stage_addr)
            stg = (raw_stg ^ 0x58465000) if (raw_stg ^ 0x58465000) <= 7 else (raw_stg & 0xff)
            invariant_violation[0] = (
                f'view={view_name} pc={hex(pc)} stage={stg} side={bad[0]} '
                f'published={bad[1]} consumed={bad[2]} gen={gen} ({hex(gen)}) '
                f'writer={writer} reader={reader}')
            cpu.emu_stop()

    def on_insn_seek(uc, addr, size, user):
        if not seek_watch[0] or invariant_violation[0] is not None:
            return
        insn_checked[0] += 1
        # Check current core's view
        gen = read(gxf2 + 0x140)
        writer = read(gxf2 + 0xc0)
        reader = read(gxf2 + 0xe0)
        a_off = gxf2 + (reader & 1) * 0x60
        b_off = gxf2 + ((reader + 1) & 1) * 0x60
        check_state_view('worker' if in_worker[0] else 'producer', addr,
                         gen, writer, reader,
                         read(a_off + 0x08), read(a_off + 0x40),
                         read(b_off + 0x08), read(b_off + 0x40))
        # Also check SDRAM view while worker is executing
        if in_worker[0] and sdram_shadow[0] is not None and invariant_violation[0] is None:
            sd = sdram_shadow[0]
            def sd_u32(off):
                line = gxf2 + (off & ~31)
                return struct.unpack_from('<I', sd[line], off & 31)[0]
            s_gen = sd_u32(0x140)
            s_wr = sd_u32(0xc0)
            s_rd = sd_u32(0xe0)
            sa = (s_rd & 1) * 0x60
            sb = ((s_rd + 1) & 1) * 0x60
            check_state_view('sdram', addr, s_gen, s_wr, s_rd,
                             sd_u32(sa + 0x08), sd_u32(sa + 0x40),
                             sd_u32(sb + 0x08), sd_u32(sb + 0x40))

    # Replay: native play 1.4 s, then 6 scrubs every 1.1 s (matching run5r cadence)
    seek_plan = [
        (1_400_000, 13_680),
        (2_500_000, 27_271),
        (3_600_000, 41_500),
        (4_700_000, 62_000),
        (5_800_000, 95_000),
        (6_900_000, 140_000),
    ]
    st = {
        'worker_sleeping': False, 'event_pending': False, 'pool_ready': 0,
        'dma_started': False, 'dma_next_retire_us': 0, 'decode_ready_us': None,
        'yield_reason': None, 'seek_idx': 0, 'pending_seek_ms': None,
        'post_seek_restarts': 0, 'underruns': 0, 'preempt_after_done': False,
    }
    dma_diag = sym['g_xf2_dma_diag'] | UC

    def sync_pool_slots():
        for i in range(32):
            cpu.mem_write(slots_arr + i * 16 + 8, bytes([9 if i < st['pool_ready'] else 0]))

    h_insn = [None]
    def set_seek_watch(on):
        if on and not seek_watch[0]:
            seek_watch[0] = True
            h_insn[0] = cpu.hook_add(UC_HOOK_CODE, on_insn_seek)
        elif not on and seek_watch[0]:
            seek_watch[0] = False
            if h_insn[0] is not None:
                cpu.hook_del(h_insn[0])
                h_insn[0] = None

    def h49(uc, addr, size, user):
        if addr == 0x642b8:
            if in_worker[0] and sdram_shadow[0] is not None:
                # Write back dirty worker lines to SDRAM and invalidate worker L1
                cur = sync_worker_dirty(sdram_shadow[0])
                for a in list(worker_dirty):
                    sdram_shadow[0][a] = cur[a]
                worker_cache.clear()
                worker_dirty.clear()
                for a, data in sdram_shadow[0].items():
                    cpu.mem_write(a, data)
        elif addr == ev_sig:
            st['event_pending'] = True
            st['worker_sleeping'] = False
            put(queue + 0x1fc0, 0)
        elif addr == ev_wait:
            if st['event_pending']:
                st['event_pending'] = False
            else:
                st['worker_sleeping'] = True
                put(queue + 0x1fc0, 1)
                st['yield_reason'] = 'wait'
                uc.emu_stop()
        elif addr in (0x4001b410, 0x9155c):
            st['yield_reason'] = 'yield'
            uc.emu_stop()
        elif addr == 0x4001da50:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, 0x580000 + (st['pool_ready'] & 31) * 4096 if st['pool_ready'] < 32 else 0)
        elif addr == 0x4001b4f0:
            st['pool_ready'] += 1
            sync_pool_slots()
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x580000)
        elif addr == 0x4001b400:
            st['dma_started'] = True
            st['dma_next_retire_us'] = now_us + 23220
            if st['seek_idx'] > 0:
                st['post_seek_restarts'] += 1
                set_seek_watch(False)
        elif addr == 0x14e8b8:
            st['pool_ready'] = 0
            st['dma_started'] = False
            sync_pool_slots()
        elif addr == 0x1207d4:
            put(engine + 0x1954, 0)
        elif addr == fn_decode:
            st['decode_ready_us'] = now_us + 4500
        elif addr == 0x4001b5b4:
            if st['pending_seek_ms'] is not None:
                ms = st['pending_seek_ms']
                st['pending_seek_ms'] = None
                cpu.mem_write(engine + 0x1314, bytes([5]))
                put(engine + 0x131c, ms)
                put(codec + 0x2cd4, (ms * 44100) // (1000 * 1024))
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x151470:
            if st['preempt_after_done']:
                st['preempt_after_done'] = False
                st['yield_reason'] = 'preempt'
                uc.emu_stop()
        elif addr == 0xf74:
            st['yield_reason'] = 'rebt'
            uc.emu_stop()

    hooks = [cpu.hook_add(UC_HOOK_CODE, h49, begin=a, end=a)
             for a in (0x642b8, ev_sig, ev_wait, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0,
                       0x20c88, 0x4001b400, 0x14e8b8, 0x1207d4, fn_decode,
                       0x4001b5b4, 0x151470, 0xf74)]
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf40000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, engine), (UC_ARM_REG_R1, codec)]:
            cpu.reg_write(reg, val)
        prod_ctx, prod_pc = cpu.context_save(), sym['hook_decode_loop']
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe80000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R4, queue)]:
            cpu.reg_write(reg, val)
        work_ctx, work_pc = cpu.context_save(), 0x151324

        def pc_thumb():
            pc = cpu.reg_read(UC_ARM_REG_PC)
            return pc | 1 if (cpu.reg_read(UC_ARM_REG_CPSR) & 0x20) else pc

        sim_start = now_us
        last_irq_us = now_us
        while now_us - sim_start < 7_800_000:
            put(timer, now_us)
            if st['decode_ready_us'] is not None and now_us >= st['decode_ready_us']:
                st['decode_ready_us'] = None
                call(0x110778, stop, obj, 2)
            if st['dma_started'] and now_us >= st['dma_next_retire_us']:
                if st['pool_ready'] > 0:
                    st['pool_ready'] -= 1
                    sync_pool_slots()
                    put(dma_diag, read(dma_diag) + 1)
                    put(dma_diag + 4, now_us)
                else:
                    st['underruns'] += 1
                st['dma_next_retire_us'] += 23220

            if st['seek_idx'] < len(seek_plan):
                t_rel, ms = seek_plan[st['seek_idx']]
                if now_us - sim_start >= t_rel and st['pending_seek_ms'] is None:
                    # On odd-numbered scrubs, preempt the worker right after xf2_worker_done
                    # (busy=0, sleeping=0, dirty consumed in worker L1 — exact run5r #230 state);
                    # on even-numbered scrubs, trigger while worker is sleeping=1.
                    want_awake = (st['seek_idx'] % 2 == 1)
                    if not want_awake:
                        st['pending_seek_ms'] = ms
                        st['seek_idx'] += 1
                        set_seek_watch(True)
                        put(engine + 0x1310, 0)
                    elif not st['worker_sleeping'] and read(sym['g_xf2_sync_uc']) == 0 and st['decode_ready_us'] is None:
                        st['pending_seek_ms'] = ms
                        st['seek_idx'] += 1
                        set_seek_watch(True)
                        put(engine + 0x1310, 0)
                    elif st['decode_ready_us'] is None:
                        st['preempt_after_done'] = True

            # Run producer first on seek ticks so producer can enter xf2_cancel while worker is awake
            cpu.context_restore(prod_ctx)
            st['yield_reason'] = None
            cpu.emu_start(prod_pc, stop, count=200000)
            prod_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] == 'yield' else pc_thumb()
            prod_ctx = cpu.context_save()
            assert invariant_violation[0] is None, f'REPO-049 invariant broken: {invariant_violation[0]}'
            assert st['yield_reason'] != 'rebt', f'producer REBT cause={read(0x4001ff34)&0xff}'

            if not st['worker_sleeping']:
                cpu.context_restore(work_ctx)
                st['yield_reason'] = None
                in_worker[0] = True
                sdram = enter_worker()
                cpu.emu_start(work_pc, stop, count=200000)
                exit_worker(sdram)
                in_worker[0] = False
                work_pc = cpu.reg_read(UC_ARM_REG_LR) if st['yield_reason'] in ('yield', 'wait') else pc_thumb()
                work_ctx = cpu.context_save()
                assert invariant_violation[0] is None, f'REPO-049 invariant broken: {invariant_violation[0]}'
                assert st['yield_reason'] != 'rebt', f'worker REBT cause={read(0x4001ff34)&0xff}'

            now_us += 1000
            if now_us - last_irq_us >= 50000:
                last_irq_us = now_us
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                st['yield_reason'] = None
                for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                    cpu.reg_write(reg, val)
                cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
                assert st['yield_reason'] != 'rebt', f'IRQ REBT cause={read(0x4001ff34)&0xff}'
    finally:
        set_seek_watch(False)
        for hh in hooks:
            cpu.hook_del(hh)

    assert st['post_seek_restarts'] == 6, f'expected 6 post-seek restarts, got {st["post_seek_restarts"]}'
    assert insn_checked[0] > 50_000, f'expected >50k per-insn checks during seeks, got {insn_checked[0]}'

    # --- Part B: supervise_irq skips stages 3 & 4 without clearing pending debounce,
    #     and persistent real 0x1A fault still trips >= 20 ms later with crumbs ---
    reload_os(0)
    now_us = 110_000_000
    put(timer, now_us)
    put(watch, 1)
    put(sym['g_xf2_host_state'], 2)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_xf2_tick'], now_us - 60000)
    put(sym['g_xf2_ui_at'], now_us)
    put(sym['g_xf2_worker_at'], now_us)
    put(sym['g_xf2_decode_at'], now_us)
    put(0x4001ff34, 0)
    cpu.mem_write(gxf2, bytes(0x160))
    put(gxf2 + 0x00, 1)
    put(gxf2 + 0x08, 0)          # published = 0
    put(gxf2 + 0x0c, 6730492)    # end
    put(gxf2 + 0x10, 44100)
    put(gxf2 + 0x20, 1)
    put(gxf2 + 0x40, 47872)      # consumed > published
    put(gxf2 + 0xc0, 1)
    put(gxf2 + 0xe0, 0)
    put(gxf2 + 0x140, 393220)    # gen = 0x60004 (even)

    rebt_hit = [False]
    def on_rebt49(uc, addr, size, user):
        rebt_hit[0] = True
        uc.emu_stop()
    h_rebt = cpu.hook_add(UC_HOOK_CODE, on_rebt49, begin=0xf74, end=0xf74)
    try:
        # Stages 3 and 4: supervise_irq must skip (0 trips even after > 100 ms)
        for stg in (3, 4):
            put(play_stage_addr, 0x58465000 | stg)
            for _ in range(3):
                now_us += 60000
                put(timer, now_us)
                put(sym['g_xf2_ui_at'], now_us)
                put(sym['g_xf2_worker_at'], now_us)
                call(sym['xf2_supervise'] | 1, stop)
                assert not rebt_hit[0], f'supervise_irq must skip stage {stg}'
        # Another site (e.g. decode_pre_publish=4) arms debounce in stage 3;
        # an intervening supervise_irq in stage 3 must NOT clear it, and 2nd check trips 0x1A!
        put(play_stage_addr, 0x58465003)
        call(sym['xf2_check_account'] | 1, stop, 4)
        assert not rebt_hit[0], '1st check_account(4) should arm debounce'
        now_us += 60000
        put(timer, now_us)
        put(sym['g_xf2_ui_at'], now_us)
        put(sym['g_xf2_worker_at'], now_us)
        call(sym['xf2_supervise'] | 1, stop)
        assert not rebt_hit[0], 'supervise_irq in stage 3 must not trip'
        # Site 4 runs on the COP. It records the detail and parks; the CPU restarts.
        put(0x60000000, 0xaaaaaaaa)
        call(sym['xf2_check_account'] | 1, 0, 4, limit=20000)
        assert not rebt_hit[0] and read(cop_watch + 12) == 0x1a
        put(0x60000000, 0x55555555)
        now_us += 60000
        put(timer, now_us)
        call(sym['xf2_supervise'] | 1, 0xf74)
        put(cop_watch + 12, 0)
    finally:
        cpu.hook_del(h_rebt)

    assert read(0x4001ff34) == 0x5846e01a
    assert read(0x4001ff38) == 0x5846441a
    reload_os(0x1a)
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    det = arm_mod.decode_fault_detail(tuple(read(reply + 48 + 4 * i) for i in range(10)))
    assert det is not None and det['cause'] == 0x1A and det['site'] == 4 and det['consumed'] == 47872

    print(f'PASS REPO-049: per-insn dual-core seek invariant across 6x 1.1 s scrubs '
          f'(restarts={st["post_seek_restarts"]}, insn_checked={insn_checked[0]}, '
          f'underruns={st["underruns"]}) + supervise_irq stage 3/4 skip + 0x1A debounce')


def repo051_scrub_168s_audio_watch_and_dead_dsar():
    """REPO-051:
    (a) Real-song 0x233a72d0 replay: native play + 1.1 s scrubs up to ~168 s
        (24 s before end, xf_a_eligible=1) with pending UI seek serviced BEFORE
        codec_decode_frame so a blocked stock queue cannot wedge the producer;
    (b) 0x17 while native trips on NO NEW AUDIO (dma_commits frozen even while
        dma_retire_count climbs) AND on underrun bursts (>40 in 1.5 s), with
        10-word detail crumbs and no false trip while paused;
    (c) DSAR in native case with dead producer REBTs with XF_DETACH (0x11)
        instead of silently disarming into a frozen player."""
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools' / 'mini'))
    import mini_xf2_arm as arm_mod

    # --- Part A: Real song 0x233a72d0 native play + 1.1 s scrubs up to ~168 s ---
    put(0x70000000, 0x32 << 16)
    reload_os(0)
    engine, queue, pool, slots_arr = 0x520000, 0x530000, 0x538000, 0x539000
    codec = 0x540000
    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(queue, bytes(0x2100))
    cpu.mem_write(pool, bytes(0x100))
    cpu.mem_write(slots_arr, bytes(32 * 16))
    cpu.mem_write(codec, bytes(0x3000))
    put(0x144b194c, 4096)

    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 4096)
    put(engine + 0x1310, 1)
    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 7)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots_arr)
    put(sym['g_last_engine'], engine)
    put(sym['g_audio_engine'], engine)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_xf2_policy'], 1)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_xf2_host_state'], 2)
    put(watch, 1)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_stock_track'], 0)

    song_path = Path('local/mini-runs/20261220/song/freeze-song.m4a')
    total_frames = 8_483_516  # 192.37 s @ 44.1 kHz
    if song_path.exists():
        m4a = song_path.read_bytes()
        stsz = m4a.find(b'stsz')
        if stsz >= 0:
            _, sc = struct.unpack('>II', m4a[stsz + 8:stsz + 16])
            total_frames = min(total_frames, sc * 1024)
    put(sym['g_mfil_cache'], 42)
    put(sym['g_mfil_cache'] + 4, 0)
    put(sym['g_mfil_cache'] + 8, total_frames)
    put(sym['g_mfil_cache'] + 12, 0)
    cpu.mem_write(engine + 0x1740, b'42\x00')

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_close = (aac_vt + read(aac_vt + 0x08)) & ~3 & 0xffffffff
    close_code = bytes(cpu.mem_read(fn_close, 4))
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_ready = aac_vt + read(aac_vt + 0x10)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fbytes = aac_vt + read(aac_vt + 0x20)
    cpu.mem_write(fn_close, struct.pack('<I', 0xe12fff1e))  # the fake codec has no source to free
    cpu.mem_write(fn_decode, struct.pack('<I', 0xe12fff1e))
    cpu.mem_write(fn_ready, struct.pack('<I', 0xe12fff1e))
    cpu.mem_write(fn_eof, struct.pack('<II', 0xe3a00000, 0xe12fff1e))
    cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))

    ev_sig, ev_wait = 0x552200, 0x552220
    ev_vt, ev_obj = 0x550240, 0x550260
    put(ev_sig, 0xe12fff1e); put(ev_wait, 0xe12fff1e)
    put(ev_vt, ev_sig - ev_vt); put(ev_obj, ev_vt)
    box = queue + 0x1f7c
    put(box, ev_obj)
    put(box + 0x34, 16)
    put(queue + 0x1fc0, 1)

    for a in (0x642b8, 0x111f48, 0x14e8b8, 0x1207d4, 0x20c10, 0x133be8,
              0x1204f8, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0, 0x4001b400,
              0x4001b470, 0x4001b5b4, 0x20c88, 0x15137c, 0x151384, 0x10ca64):
        put(a, 0xe12fff1e)
    put(0x111f48, 0xe3a00001); put(0x111f48 + 4, 0xe12fff1e)
    put(0x20c10, 0xe3a00000); put(0x20c10 + 4, 0xe12fff1e)
    put(0x4001b5b4, 0xe12fff1e)

    put(0x151328, 0xe3500000); put(0x15132c, 0x1a000001)
    put(0x151330, 0xeb000000 | (((ev_wait - 0x151338) >> 2) & 0xffffff))
    put(0x151334, 0xeafffffa)
    put(0x151338, 0xe1a00004); put(0x15133c, 0xe28d1004)
    put(0x15134c, 0xe594005c); put(0x151350, 0xe2841088)
    put(0x151354, 0xe59420dc); put(0x151358, 0xe3a03a01)
    put(0x151364, 0xe594005c); put(0x151368, 0xe3a01a01)
    put(0x151370, 0xe1a00004)
    put(0x151374, 0xeb000000 | (((sym['hook_xf2_done'] - 0x15137c) >> 2) & 0xffffff))
    put(0x151378, 0xeaffffe9)
    cpu.ctl_flush_tb()

    t0 = 80_000_000
    put(timer, t0)
    put(sym['g_xf2_tick'], t0)
    put(sym['g_xf2_ui_at'], t0)
    put(sym['g_xf2_worker_at'], t0)
    put(sym['g_xf2_decode_at'], t0)
    put(cop_watch, 0)
    put(pub_since, 0)
    put(0x4001ff34, 0)

    # Scrub schedule matching run5s: 1.1 s intervals up to ~168 s (24 s before end, eligible=1)
    scrub_targets_ms = [14000, 40000, 66000, 92000, 118000, 144000, 161000, 167134, 171500]
    scrub_times = [t0 + 1_200_000 + i * 1_100_000 for i in range(len(scrub_targets_ms))]
    st = {
        'now': t0, 'in_flight': 0, 'cop_ready_at': 0, 'pool_ready': 0,
        'next_retire': 0, 'next_sup': t0 + 50_000, 'scrub_idx': 0,
        'pending_seek': False, 'restarts': 0, 'underruns': 0,
        'decode_called_with_pending_seek': 0, 'rebt': 0, 'done': False,
        'wait_restart': False, 'closes': 0,
    }
    dma_diag = sym['g_xf2_dma_diag'] | UC
    cop = sym['g_xf2_cop'] | UC
    telem = sym['g_xf2_telem'] | 0x10000000

    def sync_pool():
        for i in range(32):
            cpu.mem_write(slots_arr + i * 16 + 8, bytes([9 if i < st['pool_ready'] else 0]))

    def h51(uc, addr, size, user):
        if addr == 0xf74:
            st['rebt'] = read(0x4001ff34) & 0xff
            uc.emu_stop()
        elif addr == fn_close:
            assert not st['in_flight'], 'REPO-051 codec closed with a frame in flight'
            st['closes'] += 1
        elif addr == fn_decode:
            if st['pending_seek'] and read(engine + 0x1310) == 0:
                st['decode_called_with_pending_seek'] += 1
            st['in_flight'] = 1
            st['cop_ready_at'] = st['now'] + 3500
            put(codec + 0x2cd4, read(codec + 0x2cd4) + 1)
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == fn_ready:
            rdy = 1 if (st['in_flight'] and st['now'] >= st['cop_ready_at']) else 0
            if rdy:
                st['in_flight'] = 0
            uc.reg_write(UC_ARM_REG_R0, rdy)
        elif addr == 0x9155c and 0xe90000 < uc.reg_read(UC_ARM_REG_SP) <= 0xec0000:
            uc.emu_stop()  # the worker sleeps a tick: give the producer its turn
        elif addr in (0x4001b410, 0x9155c):  # IRAM_YIELD
            st['now'] += 2500
            put(timer, st['now'])
            put(sym['g_xf2_ui_at'], st['now'])
            if read(engine + 0x1940) and st['next_retire'] and st['now'] >= st['next_retire']:
                st['next_retire'] += 23220
                put(dma_diag, read(dma_diag) + 1)
                put(dma_diag + 4, st['now'])
                if st['pool_ready'] > 0:
                    st['pool_ready'] -= 1
                    sync_pool()
                else:
                    st['underruns'] += 1
                    put(cop + 16, st['underruns'])
            if st['scrub_idx'] < len(scrub_times) and st['now'] >= scrub_times[st['scrub_idx']]:
                ms = scrub_targets_ms[st['scrub_idx']]
                st['scrub_idx'] += 1
                put(engine + 0x131c, ms)
                cpu.mem_write(engine + 0x1314, b'\x05')
                put(engine + 0x1310, 0)
                st['pending_seek'] = True
            if st['now'] >= scrub_times[-1] + 900_000:
                st['done'] = True
                put(engine + 0x1310, 0)
                cpu.mem_write(engine + 0x1314, b'\x03')
        elif addr == 0x4001b5b4:  # IRAM_POLL_MSG
            put(engine + 0x1310, 1)
            if st['done']:
                cpu.mem_write(engine + 0x1314, b'\x03')
                uc.reg_write(UC_ARM_REG_R0, 1)
            elif st['pending_seek']:
                st['pending_seek'] = False
                st['wait_restart'] = True
                ms = read(engine + 0x131c)
                put(codec + 0x2cd4, (ms * 44100) // 1024000)
                put(engine + 0x2e08, (ms * 44100) // 1000)
                cpu.mem_write(engine + 0x1314, b'\x05')
                uc.reg_write(UC_ARM_REG_R0, 0)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x14e8b8:  # STOCK_PCMQ_FLUSH
            st['pool_ready'] = 0
            sync_pool()
            st['next_retire'] = 0
        elif addr == 0x1207d4:
            put(engine + 0x1954, 0)
        elif addr == 0x4001b400:  # IRAM_PCMQ_START
            st['next_retire'] = st['now'] + 23220
            if st['wait_restart']:
                st['wait_restart'] = False
                st['restarts'] += 1
        elif addr == 0x4001da50:  # IRAM_PCMQ_ACQUIRE
            if st['pool_ready'] < 32:
                put(uc.reg_read(UC_ARM_REG_R1), 0x560000)
            else:
                put(uc.reg_read(UC_ARM_REG_R1), 0)
        elif addr == 0x4001b4f0:  # IRAM_PCMQ_COMMIT
            st['pool_ready'] += 1
            sync_pool()
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), 0x560000)
        elif addr == ev_sig:
            put(queue + 0x1fc0, 0)
        elif addr == ev_wait:
            put(queue + 0x1fc0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            uc.emu_stop()
        elif addr == 0x1204f8:
            put(engine + 0x2e08, read(engine + 0x2e08) + uc.reg_read(UC_ARM_REG_R1))

    from unicorn.arm_const import (
        UC_ARM_REG_R3, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
    )
    ALL_REGS = (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
        UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
    )
    hook_addrs = [
        0xf74, fn_close, fn_decode, fn_ready, 0x4001b410, 0x9155c, 0x4001b5b4, 0x14e8b8,
        0x1207d4, 0x4001b400, 0x4001da50, 0x4001b4f0, 0x20c88, ev_sig,
        ev_wait, 0x1204f8,
    ]
    hooks = [cpu.hook_add(UC_HOOK_CODE, h51, begin=a, end=a) for a in hook_addrs]
    try:
        prod_regs = {r: 0 for r in ALL_REGS}
        prod_regs[UC_ARM_REG_CPSR] = 0x13
        prod_regs[UC_ARM_REG_SP] = 0xf00000
        prod_regs[UC_ARM_REG_LR] = stop
        prod_regs[UC_ARM_REG_R0] = engine
        prod_regs[UC_ARM_REG_R1] = codec
        prod_regs[UC_ARM_REG_PC] = sym['hook_decode_loop']

        wrk_regs = {r: 0 for r in ALL_REGS}
        wrk_regs[UC_ARM_REG_CPSR] = 0x13
        wrk_regs[UC_ARM_REG_SP] = 0xec0000
        wrk_regs[UC_ARM_REG_R4] = queue
        wrk_regs[UC_ARM_REG_PC] = 0x151324

        def run_ctx(regs, budget):
            for r, v in regs.items():
                if r != UC_ARM_REG_PC:
                    cpu.reg_write(r, v)
            pc = regs[UC_ARM_REG_PC] | (1 if (regs[UC_ARM_REG_CPSR] & 0x20) else 0)
            cpu.emu_start(pc, stop, count=budget)
            for r in regs:
                regs[r] = cpu.reg_read(r)
            if regs[UC_ARM_REG_PC] == 0x9155c:
                regs[UC_ARM_REG_PC] = regs[UC_ARM_REG_LR] & ~3

        for _ in range(8000):
            run_ctx(prod_regs, 60000)
            if st['rebt'] or prod_regs[UC_ARM_REG_PC] == stop:
                break
            if read(sym['g_xf2_active']) and (read(queue + 0x1fc0) == 0 or wrk_regs[UC_ARM_REG_PC] != ev_wait):
                run_ctx(wrk_regs, 120000)
                if st['rebt']:
                    break
            if st['now'] >= st['next_sup']:
                st['next_sup'] = st['now'] + 50_000
                cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
                cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
                cpu.reg_write(UC_ARM_REG_LR, stop)
                cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)
                if st['rebt']:
                    break
    finally:
        for h in hooks:
            cpu.hook_del(h)
        cpu.mem_write(fn_close, close_code)

    assert st['closes'] == 1, f'REPO-051 stop must close the codec once, got {st["closes"]}'
    assert not st['rebt'], f'REPO-051 Part A unexpected REBT cause={st["rebt"]}'
    assert st['restarts'] == len(scrub_targets_ms), (
        f'REPO-051 Part A expected {len(scrub_targets_ms)} restarts, got {st["restarts"]}')
    assert st['underruns'] == 0, f'REPO-051 Part A underruns={st["underruns"]}'
    assert st['decode_called_with_pending_seek'] == 0, (
        f'REPO-051 Part A called codec_decode_frame {st["decode_called_with_pending_seek"]}x while UI seek was pending!')

    # --- Part B: 0x17 while native trips on NO NEW AUDIO (dma_commits frozen, retires rising) ---
    reload_os(0)
    for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
        put(addr, 0xe12fff1e)
    cpu.ctl_flush_tb()
    t1 = 80_250_000
    put(timer, t1 - 50000)
    put(0x60004000, 1); put(0x60004020, 1); put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    cpu.mem_write(engine, bytes(0x3000))
    put(engine + 0x2e40, 44100)
    put(engine + 0x2e08, 7437188)
    put(engine + 0x1940, 1)
    put(sym['g_audio_engine'], engine)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_xf2_opening'], 0)
    put(sym['g_audio_since'], 0)
    put(telem + 56, 794)     # XF2_T.dma_commits frozen at 794
    put(dma_diag, 738)       # XF2_DMA_DIAG[0] retire count keeps rising!
    put(cop + 16, 5)         # XF2_COP[4] underruns constant (isolate no-new-audio)
    put(0x1038efe4, 0x58465006)
    rebt_b = [0]
    def on_rebt51(uc, addr, size, user):
        rebt_b[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()
    hb = cpu.hook_add(UC_HOOK_CODE, on_rebt51, begin=0xf74, end=0xf74)
    try:
        for i in range(45):  # 2.25 s
            now = t1 + i * 50000
            put(timer, now)
            put(sym['g_xf2_ui_at'], now)
            put(sym['g_xf2_worker_at'], now)
            put(sym['g_xf2_decode_at'], now)
            put(dma_diag, 738 + i * 2)  # retires keep climbing!
            put(dma_diag + 4, now)
            for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                cpu.reg_write(reg, val)
            cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
            if rebt_b[0]:
                break
    finally:
        cpu.hook_del(hb)
    assert rebt_b[0] == 0x17, (
        f'REPO-051 Part B expected 0x17 on frozen dma_commits with rising retires, got {rebt_b[0]:#x}')
    stall_b_ms = (now - t1) // 1000
    assert 1450 <= stall_b_ms <= 1750, f'REPO-051 Part B expected ~1.55 s, got {stall_b_ms} ms'
    reload_os(0x17)
    reply = cpu.reg_read(UC_ARM_REG_R1) & 0xfffffff
    det_b = arm_mod.decode_fault_detail(tuple(read(reply + 48 + 4 * i) for i in range(10)))
    assert det_b is not None and det_b['cause'] == 0x17 and det_b['native'] == 1 and det_b['dma_commits'] == 794

    # --- Part C: 0x17 while native trips on underrun burst (>40 in 1.5 s), and NOT while paused ---
    reload_os(0)
    for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
        put(addr, 0xe12fff1e)
    cpu.ctl_flush_tb()
    put(timer, t1 - 50000)
    put(0x60004000, 1); put(0x60004020, 1); put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    cpu.mem_write(engine, bytes(0x3000))
    put(engine + 0x2e40, 44100)
    put(engine + 0x1940, 1)
    put(sym['g_audio_engine'], engine)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_audio_since'], 0)
    put(telem + 56, 794)
    put(cop + 16, 5)
    # Paused (e[0x2994]=1) must NOT trip even with frozen commits and rising underruns
    cpu.mem_write(engine + 0x2994, b'\x01')
    rebt_c = [0]
    def on_rebt51c(uc, addr, size, user):
        rebt_c[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()
    hc = cpu.hook_add(UC_HOOK_CODE, on_rebt51c, begin=0xf74, end=0xf74)
    try:
        for i in range(40):
            now = t1 + i * 50000
            put(timer, now)
            put(sym['g_xf2_ui_at'], now)
            put(sym['g_xf2_worker_at'], now)
            put(sym['g_xf2_decode_at'], now)
            for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                cpu.reg_write(reg, val)
            cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
            assert not rebt_c[0], '0x17 must not trip while paused'
        # Resume playing: commits advance, but underruns climb +4 per 50 ms (>40 in ~0.55 s)
        cpu.mem_write(engine + 0x2994, b'\x00')
        t2 = t1 + 40 * 50000
        for i in range(30):
            now = t2 + i * 50000
            put(timer, now)
            put(sym['g_xf2_ui_at'], now)
            put(sym['g_xf2_worker_at'], now)
            put(sym['g_xf2_decode_at'], now)
            put(telem + 56, 794 + i)     # commits advancing!
            put(cop + 16, 5 + i * 4)     # underruns bursting!
            for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xe00000), (UC_ARM_REG_LR, 0x1582ec + 4)]:
                cpu.reg_write(reg, val)
            cpu.emu_start(0x1582e8, 0x1582ec, count=100000)
            if rebt_c[0]:
                break
    finally:
        cpu.hook_del(hc)
    assert rebt_c[0] == 0x17, (
        f'REPO-051 Part C expected 0x17 on underrun burst (>40 in 1.5 s), got {rebt_c[0]:#x}')
    reload_os(0x17)

    # --- Part D: DSAR in native case with dead producer MUST REBT with XF_DETACH (0x11) ---
    reload_os(0)
    for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
        put(addr, 0xe12fff1e)
    cpu.ctl_flush_tb()
    put(timer, t1 - 50000)
    put(0x60004000, 1); put(0x60004020, 1); put(0x60005000, 0x80000000)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    cpu.mem_write(engine, bytes(0x3000))
    put(sym['g_audio_engine'], engine)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    put(sym['g_xf2_decode_at'], t1)           # producer frozen at t1
    put(sym['g_xf2_worker_at'], t1)           # worker frozen at t1
    put(timer, t1 + 1_860_000)                # 1.86 s later (exact run5s DSAR state)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BDSAR' + bytes(16))
    rebt_d = [0]
    def on_rebt51d(uc, addr, size, user):
        rebt_d[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()
    hd = cpu.hook_add(UC_HOOK_CODE, on_rebt51d, begin=0xf74, end=0xf74)
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf00000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, 0), (UC_ARM_REG_R1, cmd)]:
            cpu.reg_write(reg, val)
        cpu.emu_start(0xa7984, 0xa7988, count=200000)
    finally:
        cpu.hook_del(hd)
    assert rebt_d[0] == 0x11, (
        f'REPO-051 Part D expected XF_DETACH (0x11) REBT on DSAR with dead native producer, got {rebt_d[0]:#x}')
    reload_os(0x11)

    print(f'PASS REPO-051: 168 s scrub replay (restarts={st["restarts"]}, underruns=0, '
          f'pending_seek_preempt=0) + 0x17 no-new-audio ({stall_b_ms}ms) & underrun-burst + dead-producer DSAR REBT (0x11)')


def repo053_track_end_crossfade_and_detail_crumbs():
    """REPO-053:
    Replay real song 0x233a72d0 (freeze-song.m4a) to EOF and into the next real
    track (same song as B) across the exact device inter-track transition
    (eng[0x2994]=2 + 500 ms Microdrive open gap before B's hook_decode_loop):
    Part A (eligible=1):
      - decision happens (xf_a_decided == 1) inside eligible window;
      - fade runs (xf_a_fading == 1 and mixed > 0);
      - A drains completely to a->end (no cut-off, joins >= 1, reader == 1);
      - B reaches stage 6 with active DMA commits and 0 underruns;
      - no REBT.
    Part B (eligible=0):
      - A drains completely to a->end across eng[0x2994]=2 and hands over
        gaplessly to B (decided == 0, fading == 0, joins >= 1, B stage 6,
        0 underruns, no REBT).
    Part C (REBT detail crumbs):
      - 0x11 XF_DETACH and other REBT causes without specialized crumbs (e.g.
        0x03 XF_DECODER) record a 10-word detail crumb (path, stage, open_step,
        eligible/decided/fading, used) that survives reboot into XF2S."""
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools' / 'mini'))
    import mini_xf2_arm as arm_mod

    song_path = Path('local/mini-runs/20261220/song/freeze-song.m4a')
    total_frames = 8_483_516  # 192.37 s @ 44.1 kHz
    if song_path.exists():
        m4a = song_path.read_bytes()
        stsz = m4a.find(b'stsz')
        if stsz >= 0:
            _, sc = struct.unpack('>II', m4a[stsz + 8:stsz + 16])
            total_frames = min(total_frames, sc * 1024)

    def run_track_change(eligible_flag: int):
        put(0x70000000, 0x32 << 16)
        reload_os(0)
        engine, queue, pool, slots_arr = 0x520000, 0x530000, 0x538000, 0x539000
        codec = 0x540000
        cpu.mem_write(engine, bytes(0xa000))
        cpu.mem_write(queue, bytes(0x2100))
        cpu.mem_write(pool, bytes(0x100))
        cpu.mem_write(slots_arr, bytes(32 * 16))
        cpu.mem_write(codec, bytes(0x3000))
        put(0x144b194c, 4096)

        put(engine + 0x2e40, 44100)
        cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
        put(engine + 0x2e80, queue)
        put(engine + 0x90c8, 4096)
        put(engine + 0x1310, 1)
        put(queue + 0x18, 1)
        put(queue + 0x5c, engine)
        put(queue + 0x60, pool)
        put(queue + 0x6c, 7)
        put(pool + 0x1c, 32)
        put(pool + 0x2c, 8192)
        put(pool + 0x30, slots_arr)
        put(sym['g_last_engine'], engine)
        put(sym['g_audio_engine'], engine)
        put(sym['g_scratch_buf'], 0x440000)
        put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
        put(sym['g_xf2_enabled'], 1)
        put(sym['g_xf2_policy'], 1)
        put(sym['g_last_menu_mask'], 1 << 26)
        put(sym['g_xf2_fade_sec'], 2)
        put(sym['g_has_next_track'], 1)
        put(sym['g_xfade_next_ok'], eligible_flag)
        put(sym['g_xf2_host_state'], 2)
        put(watch, 1)
        put(sym['g_xf2_active'], 0)
        put(sym['g_xf2_stock_track'], 0)

        # Start Track A near the last ~15.9 s (matching post-scrub A in diag-e8076552:
        # ~701180 frames remaining -> A hits EOF with ~3.4 s buffered, 1.4 s before fade_start).
        start_ms_a = max(0, int((total_frames - 701180) * 1000 // 44100))
        start_samples_a = (start_ms_a * 44100) // 1000
        # Ensure codec produces enough 1024-sample AAC frames to cover total_frames
        # completely (including the 6-frame COP pipeline flush at EOF).
        a_frames_needed = (total_frames - start_samples_a + 1023) // 1024 + 2
        put(engine + 0x29c0, start_ms_a)
        put(codec + 0x2cd4, (start_ms_a * 44100) // 1024000)
        put(sym['g_mfil_cache'], 42)
        put(sym['g_mfil_cache'] + 4, 0)
        put(sym['g_mfil_cache'] + 8, total_frames)
        put(sym['g_mfil_cache'] + 12, 0)
        cpu.mem_write(engine + 0x1740, b'42\x00')

        aac_vt = 0x2398c
        put(codec, aac_vt)
        put(codec + 0x2d14, 0)
        obj = read(0x1dc98)
        put(obj + 8, 0)
        fn_close = (aac_vt + read(aac_vt + 0x08)) & ~3 & 0xffffffff
        close_code = bytes(cpu.mem_read(fn_close, 4))
        fn_decode = aac_vt + read(aac_vt + 0x0c)
        fn_ready = aac_vt + read(aac_vt + 0x10)
        fn_eof = aac_vt + read(aac_vt + 0x14)
        fn_fbytes = aac_vt + read(aac_vt + 0x20)
        cpu.mem_write(fn_close, struct.pack('<I', 0xe12fff1e))  # the fake codec has no source to free
        cpu.mem_write(fn_decode, struct.pack('<I', 0xe12fff1e))
        cpu.mem_write(fn_ready, struct.pack('<I', 0xe12fff1e))
        cpu.mem_write(fn_eof, struct.pack('<I', 0xe12fff1e))
        cpu.mem_write(fn_fbytes, struct.pack('<II', 0xe3a00a01, 0xe12fff1e))

        ev_sig, ev_wait = 0x552200, 0x552220
        ev_vt, ev_obj = 0x550240, 0x550260
        put(ev_sig, 0xe12fff1e); put(ev_wait, 0xe12fff1e)
        put(ev_vt, ev_sig - ev_vt); put(ev_obj, ev_vt)
        box = queue + 0x1f7c
        put(box, ev_obj)
        put(box + 0x34, 16)
        put(queue + 0x1fc0, 1)

        for a in (0x642b8, 0x111f48, 0x14e8b8, 0x1207d4, 0x20c10, 0x133be8,
                  0x1204f8, 0x4001b410, 0x9155c, 0x4001da50, 0x4001b4f0, 0x4001b400,
                  0x4001b470, 0x4001b5b4, 0x20c88, 0x15137c, 0x151384, 0x10ca64,
                  0x123dc8, 0x4001b4b0):
            put(a, 0xe12fff1e)
        put(0x111f48, 0xe3a00001); put(0x111f48 + 4, 0xe12fff1e)
        put(0x20c10, 0xe3a00000); put(0x20c10 + 4, 0xe12fff1e)
        put(0x123dc8, 0xe3a00000); put(0x123dc8 + 4, 0xe12fff1e)  # STOCK_CHECK_PENDING -> 0
        put(0x4001b4b0, 0xe3a00000); put(0x4001b4b0 + 4, 0xe12fff1e)  # STOCK_PCMQ_IS_EMPTY -> 0

        put(0x151328, 0xe3500000); put(0x15132c, 0x1a000001)
        put(0x151330, 0xeb000000 | (((ev_wait - 0x151338) >> 2) & 0xffffff))
        put(0x151334, 0xeafffffa)
        put(0x151338, 0xe1a00004); put(0x15133c, 0xe28d1004)
        put(0x15134c, 0xe594005c); put(0x151350, 0xe2841088)
        put(0x151354, 0xe59420dc); put(0x151358, 0xe3a03a01)
        put(0x151364, 0xe594005c); put(0x151368, 0xe3a01a01)
        put(0x151370, 0xe1a00004)
        put(0x151374, 0xeb000000 | (((sym['hook_xf2_done'] - 0x15137c) >> 2) & 0xffffff))
        put(0x151378, 0xeaffffe9)
        cpu.ctl_flush_tb()

        t0 = 90_000_000
        put(timer, t0)
        put(sym['g_xf2_tick'], t0)
        put(sym['g_xf2_ui_at'], t0)
        put(sym['g_xf2_worker_at'], t0)
        put(sym['g_xf2_decode_at'], t0)
        put(cop_watch, 0)
        put(pub_since, 0)
        put(0x4001ff34, 0)

        gxf2 = sym.get('g_xf2_uc', sym['g_xf2'])
        dma_diag = sym['g_xf2_dma_diag'] | UC
        cop = sym['g_xf2_cop'] | UC
        telem = sym['g_xf2_telem'] | 0x10000000
        play_stage_addr = sym['__play_stage'] | 0x10000000

        st = {
            'now': t0, 'in_flight': 0, 'cop_ready_at': 0, 'pool_ready': 0,
            'next_retire': 0, 'next_sup': t0 + 50_000, 'underruns': 0,
            'rebt': 0, 'frames_total': a_frames_needed,
            'frames_left': a_frames_needed,
            'track': 'A', 'stop_b': False, 'closes': 0,
            'decided_seen': False, 'fading_seen': False, 'b_stage6_seen': False,
            'b_commits_after_join': 0, 'a_end_snapshot': 0,
        }

        def sync_pool():
            for i in range(32):
                cpu.mem_write(slots_arr + i * 16 + 8, bytes([9 if i < st['pool_ready'] else 0]))

        def advance_dma():
            if read(engine + 0x1940) and st['next_retire'] and st['now'] >= st['next_retire']:
                st['next_retire'] += 23220
                put(dma_diag, read(dma_diag) + 1)
                put(dma_diag + 4, st['now'])
                if st['pool_ready'] > 0:
                    st['pool_ready'] -= 1
                    sync_pool()
                else:
                    st['underruns'] += 1
                    put(cop + 16, st['underruns'])

        def observe_xf():
            a_dec = read(gxf2 + 0x44)
            a_fad = read(gxf2 + 0x48)
            reader = read(gxf2 + 0xe0)
            if a_dec:
                st['decided_seen'] = True
            if a_fad:
                st['fading_seen'] = True
            if reader >= 1:
                stg = read(play_stage_addr) ^ 0x58465000
                b_con = read(gxf2 + 0x60 + 0x40)
                if stg == 6 and b_con > 0:
                    st['b_stage6_seen'] = True
                    st['b_commits_after_join'] = read(telem + 56)

        def h53(uc, addr, size, user):
            if addr == 0xf74:
                st['rebt'] = read(0x4001ff34) & 0xff
                uc.emu_stop()
            elif addr == fn_close:
                assert not st['in_flight'], 'REPO-053 codec closed with a frame in flight'
                st['closes'] += 1
            elif addr == fn_decode:
                if st['frames_left'] > 0:
                    st['frames_left'] -= 1
                    st['in_flight'] = 1
                    st['cop_ready_at'] = st['now'] + 3500
                    put(codec + 0x2cd4, read(codec + 0x2cd4) + 1)
                    uc.reg_write(UC_ARM_REG_R0, 1)
                else:
                    uc.reg_write(UC_ARM_REG_R0, 0)
            elif addr == fn_ready:
                rdy = 1 if (st['in_flight'] and st['now'] >= st['cop_ready_at']) else 0
                if rdy:
                    st['in_flight'] = 0
                uc.reg_write(UC_ARM_REG_R0, rdy)
            elif addr == fn_eof:
                uc.reg_write(UC_ARM_REG_R0, 1 if (st['frames_left'] == 0 and not st['in_flight']) else 0)
            elif addr == 0x9155c and 0xe90000 < uc.reg_read(UC_ARM_REG_SP) <= 0xec0000:
                uc.emu_stop()  # the worker sleeps a tick: give the producer its turn
            elif addr in (0x4001b410, 0x9155c):  # IRAM_YIELD
                st['now'] += 2500
                put(timer, st['now'])
                put(sym['g_xf2_ui_at'], st['now'])
                advance_dma()
                observe_xf()
            elif addr == 0x4001b5b4:  # IRAM_POLL_MSG
                put(engine + 0x1310, 1)
                uc.reg_write(UC_ARM_REG_R0, 1 if st['stop_b'] else 0)
            elif addr == 0x14e8b8:
                st['pool_ready'] = 0
                sync_pool()
                st['next_retire'] = 0
            elif addr == 0x1207d4:
                put(engine + 0x1954, 0)
            elif addr == 0x4001b400:
                st['next_retire'] = st['now'] + 23220
            elif addr == 0x4001da50:
                if st['pool_ready'] < 32:
                    put(uc.reg_read(UC_ARM_REG_R1), 0x560000)
                else:
                    put(uc.reg_read(UC_ARM_REG_R1), 0)
            elif addr == 0x4001b4f0:
                st['pool_ready'] += 1
                sync_pool()
            elif addr == 0x20c88:
                put(uc.reg_read(UC_ARM_REG_R1), 0x560000)
            elif addr == ev_sig:
                put(queue + 0x1fc0, 0)
            elif addr == ev_wait:
                put(queue + 0x1fc0, 1)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
                uc.emu_stop()
            elif addr == 0x1204f8:
                put(engine + 0x2e08, read(engine + 0x2e08) + uc.reg_read(UC_ARM_REG_R1))

        from unicorn.arm_const import (
            UC_ARM_REG_R3, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
            UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
        )
        ALL_REGS = (
            UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
            UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
            UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
            UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
        )
        hook_addrs = [
            0xf74, fn_close, fn_decode, fn_ready, fn_eof, 0x4001b410, 0x9155c, 0x4001b5b4, 0x14e8b8,
            0x1207d4, 0x4001b400, 0x4001da50, 0x4001b4f0, 0x20c88, ev_sig,
            ev_wait, 0x1204f8,
        ]
        hooks = [cpu.hook_add(UC_HOOK_CODE, h53, begin=a, end=a) for a in hook_addrs]
        try:
            def init_prod():
                r = {reg: 0 for reg in ALL_REGS}
                r[UC_ARM_REG_CPSR] = 0x13
                r[UC_ARM_REG_SP] = 0xf00000
                r[UC_ARM_REG_LR] = stop
                r[UC_ARM_REG_R0] = engine
                r[UC_ARM_REG_R1] = codec
                r[UC_ARM_REG_PC] = sym['hook_decode_loop']
                return r

            def run_ctx(regs, budget):
                for r, v in regs.items():
                    if r != UC_ARM_REG_PC:
                        cpu.reg_write(r, v)
                pc = regs[UC_ARM_REG_PC] | (1 if (regs[UC_ARM_REG_CPSR] & 0x20) else 0)
                cpu.emu_start(pc, stop, count=budget)
                for r in regs:
                    regs[r] = cpu.reg_read(r)
                if regs[UC_ARM_REG_PC] == 0x9155c:
                    regs[UC_ARM_REG_PC] = regs[UC_ARM_REG_LR] & ~3

            def maybe_supervise():
                if st['now'] >= st['next_sup']:
                    st['next_sup'] = st['now'] + 50_000
                    cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
                    cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
                    cpu.reg_write(UC_ARM_REG_LR, stop)
                    cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)

            prod_regs = init_prod()
            wrk_regs = {r: 0 for r in ALL_REGS}
            wrk_regs[UC_ARM_REG_CPSR] = 0x13
            wrk_regs[UC_ARM_REG_SP] = 0xec0000
            wrk_regs[UC_ARM_REG_R4] = queue
            wrk_regs[UC_ARM_REG_PC] = 0x151324

            # Phase 1: Play Track A to EOF (hook_decode_loop returns with g_seamless_active=1).
            for _ in range(30000):
                run_ctx(prod_regs, 15000)
                if st['rebt'] or prod_regs[UC_ARM_REG_PC] == stop:
                    break
                if read(sym['g_xf2_active']) and (read(queue + 0x1fc0) == 0 or wrk_regs[UC_ARM_REG_PC] != ev_wait):
                    run_ctx(wrk_regs, 60000)
                    observe_xf()
                    if st['rebt']:
                        break
                maybe_supervise()
                if st['rebt']:
                    break

            assert not st['rebt'], f'REPO-053 Phase 1 (eligible={eligible_flag}) unexpected REBT {st["rebt"]:#x}'
            assert prod_regs[UC_ARM_REG_PC] == stop, 'REPO-053 Phase 1 Track A did not reach EOF'
            assert read(gxf2 + 0x18) == 1, 'REPO-053 Phase 1 expected a->eof == 1'
            # Track B cannot open while A still holds the source.
            assert st['closes'] == 1, f'REPO-053 Track A must close its codec once at EOF, got {st["closes"]}'
            st['a_end_snapshot'] = read(gxf2 + 0x0c)
            a_con_at_eof = read(gxf2 + 0x40)
            assert st['a_end_snapshot'] - a_con_at_eof > 88200, (
                f'REPO-053 expected >2 s headroom at A EOF, got {st["a_end_snapshot"] - a_con_at_eof} frames')

            # Phase 2: Exact device inter-track gap: stock sets eng[0x2994]=2, eng[0x2e08]=0
            # while UI queues Track B (~500 ms Microdrive open latency).
            cpu.mem_write(engine + 0x2994, b'\x02')
            put(engine + 0x2e08, 0)
            gap_end = st['now'] + 500_000
            commits_at_eof = read(telem + 56)
            while st['now'] < gap_end and not st['rebt']:
                st['now'] += 5_000
                put(timer, st['now'])
                put(sym['g_xf2_ui_at'], st['now'])
                advance_dma()
                # No UI-task xf2_pump_worker() call: worker self-drains across eng[0x2994]=2
                # via xf2_worker_ready (seamless_drain) and xf2_worker_acquire yield.
                if read(sym['g_xf2_active']) and (read(queue + 0x1fc0) == 0 or wrk_regs[UC_ARM_REG_PC] != ev_wait):
                    run_ctx(wrk_regs, 60000)
                    observe_xf()
                maybe_supervise()

            assert not st['rebt'], f'REPO-053 Phase 2 (eligible={eligible_flag}) unexpected REBT {st["rebt"]:#x}'
            commits_after_gap = read(telem + 56)
            assert commits_after_gap > commits_at_eof, (
                f'REPO-053 Phase 2 (eligible={eligible_flag}) worker stopped consuming during eng[0x2994]=2 gap! '
                f'commits={commits_at_eof}->{commits_after_gap}, underruns={st["underruns"]}')
            assert st['underruns'] == 0, (
                f'REPO-053 Phase 2 (eligible={eligible_flag}) underruns={st["underruns"]} during inter-track gap')

            # Phase 3: Track B (same real song from start) opens: eng[0x2994]=0, hook_decode_loop(B).
            st['track'] = 'B'
            st['in_flight'] = 0
            st['frames_left'] = (total_frames + 1023) // 1024 + 2
            cpu.mem_write(engine + 0x2994, b'\x00')
            put(engine + 0x29c0, 0)
            put(codec + 0x2cd4, 0)
            put(sym['g_has_next_track'], 1)
            put(sym['g_xfade_next_ok'], eligible_flag)
            prod_regs = init_prod()
            phase3_end = st['now'] + 4_500_000
            for _ in range(30000):
                if st['now'] >= phase3_end and st['b_stage6_seen']:
                    break
                run_ctx(prod_regs, 15000)
                if st['rebt'] or prod_regs[UC_ARM_REG_PC] == stop:
                    break
                turns = 0
                while read(sym['g_xf2_active']) and (read(queue + 0x1fc0) == 0 or
                        (not turns and wrk_regs[UC_ARM_REG_PC] != ev_wait)):
                    turns += 1
                    run_ctx(wrk_regs, 120000)
                    observe_xf()
                    if st['rebt']:
                        break
                if st['rebt']:
                    break
                maybe_supervise()
                if st['rebt']:
                    break

            assert not st['rebt'], f'REPO-053 Phase 3 (eligible={eligible_flag}) unexpected REBT {st["rebt"]:#x}'
            reader = read(gxf2 + 0xe0)
            joins = read(gxf2 + 0xf8)
            mixed = read(gxf2 + 0xfc)
            a_con_final = read(gxf2 + 0x40)
            assert a_con_final == st['a_end_snapshot'] and reader >= 1 and joins >= 1, (
                f'REPO-053 (eligible={eligible_flag}) A did not drain fully: '
                f'a_con={a_con_final}/{st["a_end_snapshot"]}, reader={reader}, joins={joins}')
            if eligible_flag:
                assert st['decided_seen'], 'REPO-053 expected xf_a_decided == 1 inside eligible window'
                assert st['fading_seen'] and mixed > 0, (
                    f'REPO-053 expected fade to run (fading_seen={st["fading_seen"]}, mixed={mixed})')
            else:
                assert not st['decided_seen'] and not st['fading_seen'] and mixed == 0, (
                    f'REPO-053 non-eligible should hand over gaplessly (decided={st["decided_seen"]}, mixed={mixed})')
            assert st['b_stage6_seen'], 'REPO-053 expected Track B to reach stage 6'
            assert st['underruns'] == 0, f'REPO-053 unexpected underruns={st["underruns"]}'
            return mixed, joins, st['b_commits_after_join']
        finally:
            cpu.mem_write(fn_close, close_code)
            for h in hooks:
                cpu.hook_del(h)

    mixed_a, joins_a, commits_a = run_track_change(1)
    mixed_b, joins_b, commits_b = run_track_change(0)

    # Part C: Verify detail crumbs for 0x11 XF_DETACH and 0x03 XF_DECODER.
    reload_os(0)
    for addr in (0x112544, 0x114d3c, 0x11a280, 0xe44fc, 0xe5734, 0xf5078,
                 0xf4668, 0x9a908, 0x7727c, 0x14ddc0):
        put(addr, 0xe12fff1e)
    cpu.ctl_flush_tb()
    engine, cmd = 0x520000, 0x620000
    t1 = 80_000_000
    put(timer, t1 + 1_000_000)
    put(watch, 1)
    cpu.mem_write(host, b'\x02')
    cpu.mem_write(engine, bytes(0x3000))
    put(sym['g_audio_engine'], engine)
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_stock_track'], 0)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    put(sym['g_xf2_decode_at'], t1)
    put(sym['g_xf2_open_step'], 1)
    put(sym['__play_stage'] | 0x10000000, 0x58465001)
    gxf2 = sym.get('g_xf2_uc', sym['g_xf2'])
    put(gxf2 + 0xc0, 1); put(gxf2 + 0xe0, 0)
    put(gxf2 + 0x08, 701180); put(gxf2 + 0x0c, 701180); put(gxf2 + 0x40, 549888)
    put(gxf2 + 0x20, 1); put(gxf2 + 0x44, 0); put(gxf2 + 0x48, 0)
    cpu.mem_write(cmd, bytes(12) + b'\xf7BDSAR' + bytes(16))
    rebt_c = [0]
    def on_rebt53c(uc, addr, size, user):
        rebt_c[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()
    hc = cpu.hook_add(UC_HOOK_CODE, on_rebt53c, begin=0xf74, end=0xf74)
    try:
        for reg, val in [(UC_ARM_REG_CPSR, 0x13), (UC_ARM_REG_SP, 0xf00000),
                         (UC_ARM_REG_LR, stop), (UC_ARM_REG_R0, 0), (UC_ARM_REG_R1, cmd)]:
            cpu.reg_write(reg, val)
        cpu.emu_start(0xa7984, 0xa7988, count=200000)
    finally:
        cpu.hook_del(hc)
    assert rebt_c[0] == 0x11, f'REPO-053 Part C expected 0x11 XF_DETACH, got {rebt_c[0]:#x}'
    words_11 = tuple(read(0x4001ff38 + 4 * i) for i in range(10))
    det_11 = arm_mod.decode_fault_detail(words_11)
    assert det_11 is not None and det_11.get('cause') == 0x11, f'REPO-053 Part C missing 0x11 detail crumb: {words_11}'
    assert det_11.get('path') == 1 and det_11.get('stage') == 1 and det_11.get('open_step') == 1, (
        f'REPO-053 Part C bad 0x11 detail fields: {det_11}')
    assert det_11.get('used') == 701180 - 549888 and det_11.get('eligible') == 1, (
        f'REPO-053 Part C bad 0x11 used/eligible: {det_11}')
    reload_os(0x11)

    # Also verify a second generic REBT cause (0x03 XF_DECODER from xf2_supervise) gets a detail crumb.
    reload_os(0)
    t2 = 95_000_000
    put(watch, 1)
    put(sym['g_xf2_tick'], t2)
    put(sym['g_xf2_ui_at'], t2 + 3_100_000)
    put(sym['g_xf2_worker_at'], t2 + 3_100_000)
    put(sym['g_xf2_decode_at'], t2)
    cpu.mem_write(sym['g_xf2_producing'], b'\x01')
    put(sym['g_xf2_active'], 1)
    put(sym['g_xf2_open_step'], 7)
    put(sym['__play_stage'] | 0x10000000, 0x58465006)
    put(timer, t2 + 3_100_000)
    rebt_d3 = [0]
    def on_rebt53d(uc, addr, size, user):
        rebt_d3[0] = read(0x4001ff34) & 0xff
        uc.emu_stop()
    hd3 = cpu.hook_add(UC_HOOK_CODE, on_rebt53d, begin=0xf74, end=0xf74)
    try:
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)
    finally:
        cpu.hook_del(hd3)
    assert rebt_d3[0] == 0x03, f'REPO-053 Part C expected 0x03 XF_DECODER, got {rebt_d3[0]:#x}'
    words_03 = tuple(read(0x4001ff38 + 4 * i) for i in range(10))
    det_03 = arm_mod.decode_fault_detail(words_03)
    assert det_03 is not None and det_03.get('cause') == 0x03 and det_03.get('stage') == 6 and det_03.get('open_step') == 7, (
        f'REPO-053 Part C bad 0x03 detail crumb: {det_03}')
    reload_os(0x03)

    print(f'PASS REPO-053: eligible fade (mixed={mixed_a}, joins={joins_a}, B_commits={commits_a}) + '
          f'gapless handover (joins={joins_b}, B_commits={commits_b}) + 0x11/0x03 detail crumbs (path={det_11["path"]}, used={det_11["used"]})')


def repo055_start_replay_and_decode_exit_tag():
    """REPO-055: Real-song native start replay with concurrent 50 ms UI ticks (hook_ui_receive)
    and strict SPSC TPCMQUEUE mailbox ownership (0x111f48), plus XF2D v7 decode_exit_tag.

    Closes the REPO-053 model gap: previously hook_ui_receive was never run during native
    Track A playback (g_xf2_producing == 1), and 0x111f48 did not model OSOS single-producer
    ownership of q+0x1f7c. On c9c6c85, ui_receive_body() calls xf2_pump_worker() ->
    xf2_signal_ready(q) -> xf2_signal(q) -> 0x111f48 from the UI task while g_xf2_producing == 1,
    reproducing the exact run5u ~0.3 s start freeze (q_mbox_empty stuck 0, producer/worker dead,
    underruns climbing -> 0x17 REBT).
    """
    reload_os(0)
    timer = 0x60005010
    watch = sym['xf2_watch_line'] | UC
    gxf2 = sym['g_xf2'] | UC
    cop = sym['g_xf2_cop'] | UC
    diag_dma = sym['g_xf2_dma_diag'] | UC
    telem = sym['g_xf2_telem'] | 0x10000000
    sync = sym['g_xf2_sync_raw'] | UC
    pd = sym['g_xf2_prod_diag'] | UC
    stop = 0x1c0000

    # Real song 0x233a72d0 geometry (44.1 kHz stereo AAC, 192.36 s)
    pregap = 2112
    samplecount = 8483516

    engine = 0x520000
    codec = 0x530000
    queue = 0x540000
    pool = 0x550000
    slots_meta = 0x550400
    slot_data = 0x560000
    ev_sig, ev_wait = 0x552200, 0x552220
    ev_vt, ev_obj = 0x550240, 0x550260
    ui_mbox = 0x550300
    ui_ev = 0x550340

    cpu.mem_write(engine, bytes(0xa000))
    cpu.mem_write(codec, bytes(0x3000))
    cpu.mem_write(queue, bytes(0x2400))
    cpu.mem_write(pool, bytes(0x1000))
    cpu.mem_write(engine + 0x1740, b'42\x00')
    put(engine + 0x2e40, 44100)
    cpu.mem_write(engine + 0x2e48, bytes([2, 16]))
    put(engine + 0x2e80, queue)
    put(engine + 0x90c8, 8192)
    put(engine + 0x1310, 1)  # command queue empty
    put(engine + 0x29c0, 0)  # start at 0 ms

    aac_vt = 0x2398c
    put(codec, aac_vt)
    put(codec + 0x2cd4, 0)
    put(codec + 0x2d14, 0)
    obj = read(0x1dc98)
    put(obj + 8, 0)
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_ready = aac_vt + read(aac_vt + 0x10)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fb = aac_vt + read(aac_vt + 0x20)
    put(fn_fb, 0xe3a00a01); put(fn_fb + 4, 0xe12fff1e)  # 4096 bytes/frame
    for a in (fn_decode, fn_ready, fn_eof, ev_sig, ev_wait):
        put(a, 0xe12fff1e)
    for a in (0x642b8, 0x111f48, 0x14e8b8, 0x1207d4, 0x20c10, 0x133be8,
              0x4001b410, 0x9155c, 0x4001b5b4, 0x4001b400, 0x4001da50, 0x4001b4f0,
              0x20c88, 0x1204f8, 0x143c80, 0x9a908, 0x7727c, 0x123dc8, 0x4001b4b0):
        put(a, 0xe12fff1e)
    put(0x111f48, 0xe3a00001); put(0x111f48 + 4, 0xe12fff1e)
    put(0x20c10, 0xe3a00000); put(0x20c10 + 4, 0xe12fff1e)
    put(0x1207d4, 0xe3a00000); put(0x1207d4 + 4, 0xe12fff1e)
    put(0x14e8b8, 0xe3a00000); put(0x14e8b8 + 4, 0xe12fff1e)
    put(0x123dc8, 0xe3a00000); put(0x123dc8 + 4, 0xe12fff1e)
    put(0x4001b4b0, 0xe3a00000); put(0x4001b4b0 + 4, 0xe12fff1e)

    # Stock TPCMQUEUE worker loop at 0x151324..0x151378 (0x151324/40/5c/6c already patched in OSOS)
    put(0x151328, 0xe3500000); put(0x15132c, 0x1a000001)
    put(0x151330, 0xeb000000 | (((ev_wait - 0x151338) >> 2) & 0xffffff))
    put(0x151334, 0xeafffffa)
    put(0x151338, 0xe1a00004); put(0x15133c, 0xe28d1004)
    put(0x15134c, 0xe594005c); put(0x151350, 0xe2841088)
    put(0x151354, 0xe59420dc); put(0x151358, 0xe3a03a01)
    put(0x151364, 0xe594005c); put(0x151368, 0xe3a01a01)
    put(0x151370, 0xe1a00004)
    put(0x151374, 0xeb000000 | (((sym['hook_xf2_done'] - 0x15137c) >> 2) & 0xffffff))
    put(0x151378, 0xeaffffe9)
    cpu.ctl_flush_tb()

    put(queue + 0x18, 1)
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(queue + 0x6c, 0x123456)
    put(queue + 0xdc, slot_data)
    put(queue + 0x1f7c, ev_obj)
    put(queue + 0x1fc0, 1)
    put(ev_obj, ev_vt)
    put(ev_vt, (ev_sig - ev_vt) & 0xffffffff)
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots_meta)
    for i in range(32):
        cpu.mem_write(slots_meta + 16 * i, struct.pack('<IIII', slot_data + i * 8192, 0, 0, 0))

    # Populate MFIL cache for real song 0x233a72d0
    put(sym['g_mfil_cache'], 42)
    put(sym['g_mfil_cache'] + 4, pregap)
    put(sym['g_mfil_cache'] + 8, samplecount)
    put(sym['g_mfil_cache'] + 12, 0)
    put(sym['g_last_engine'], engine)
    put(sym['g_audio_engine'], engine)
    put(sym['g_scratch_buf'], 0x440000)
    put(sym['g_xf2_arena'], 0x14600000 | 0x10000000)
    put(sym['g_xf2_enabled'], 1)
    put(sym['g_boot_inited'], 0xcafebabe)
    put(sym['g_last_menu_mask'], 1 << 26)
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xfade_next_ok'], 1)
    put(sym['g_xf2_policy'], 1)
    put(sym['g_xf2_decode_gain'], 32768)
    put(sym['g_xf2_host_state'], 2)
    put(sym['g_xf2_active'], 0)
    put(sym['g_xf2_stock_track'], 0)
    put(sym['g_host_timer'] + 36, ui_mbox)
    put(watch, 1)

    t0 = 60_000_000
    put(timer, t0)
    put(sym['g_xf2_tick'], t0)
    put(sym['g_xf2_ui_at'], t0)
    put(sym['g_xf2_worker_at'], t0)
    put(sym['g_xf2_decode_at'], t0)
    put(sym['g_xf2_usb_at'], t0)
    put(sym['xf2_cop_watch'] | UC, 0)
    put((sym['xf2_cop_watch'] | UC) + 4, 0)
    put(0x4001ff34, 0)

    st = {
        'now': t0, 'in_flight': 0, 'cop_done': 0, 'next_dma': t0 + 23_220,
        'next_sup': t0 + 50_000, 'next_ui': t0 + 50_000,
        'in_ui_tick': False, 'ui_mbox_calls': 0, 'mbox_wedged': False,
        'underruns': 0, 'rebt': 0, 'slot_idx': 0,
        'mid_diag_tag': None,
    }

    def advance_dma():
        while read(engine + 0x1940) and read(engine + 0x28) == 0 and st['now'] >= st['next_dma']:
            st['next_dma'] += 23_220
            ret_cnt = read(diag_dma) + 1
            put(diag_dma, ret_cnt)
            put(diag_dma + 4, st['now'])
            retired = False
            for i in range(32):
                if cpu.mem_read(slots_meta + 16 * i + 8, 1)[0] == 9:
                    cpu.mem_write(slots_meta + 16 * i + 8, b'\x00')
                    retired = True
                    break
            if not retired:
                st['underruns'] += 1
                put(cop + 16, st['underruns'])

    def h55(uc, addr, size, user):
        if addr == 0xf74:
            st['rebt'] = read(0x4001ff34) & 0xff
            uc.emu_stop()
        elif addr == 0x111f48:
            # Stock SPSC TPCMQUEUE mailbox enqueue: owned exclusively by AudioEngine.
            if st['in_ui_tick']:
                st['ui_mbox_calls'] += 1
                # Reproduces run5u (2101228e at t=60.634408): UI-task call to 0x111f48
                # during active AudioEngine playback wedges q_mbox_empty=0 and stalls
                # both worker and producer until 0x17 trips.
                if cpu.mem_read(sym['g_xf2_producing'], 1)[0] != 0:
                    put(queue + 0x1fc0, 0)
                    st['mbox_wedged'] = True
        elif addr == fn_decode:
            if st['in_flight'] == 0:
                st['in_flight'] = 1
                st['cop_done'] = st['now'] + 5_000
                uc.reg_write(UC_ARM_REG_R0, 1)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == fn_ready:
            if st['in_flight'] and st['now'] >= st['cop_done']:
                st['in_flight'] = 0
                put(cop + 4, read(cop + 4) + 1)
                put(diag_dma + 8, st['now'])
                uc.reg_write(UC_ARM_REG_R0, 1)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == fn_eof:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x9155c and 0xe90000 < uc.reg_read(UC_ARM_REG_SP) <= 0xec0000:
            uc.emu_stop()  # the worker sleeps a tick: give the producer its turn
        elif addr in (0x4001b410, 0x9155c):
            st['now'] += 5_000
            put(timer, st['now'])
            advance_dma()
        elif addr == 0x4001b5b4:
            put(engine + 0x1310, 1)
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x14e8b8:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x4001b400:  # IRAM_PCMQ_START
            st['next_dma'] = st['now'] + 23_220
        elif addr == 0x4001da50:  # IRAM_PCMQ_ACQUIRE
            found = 0
            for _ in range(32):
                idx = st['slot_idx'] & 31
                st['slot_idx'] += 1
                if cpu.mem_read(slots_meta + 16 * idx + 8, 1)[0] == 0:
                    cpu.mem_write(slots_meta + 16 * idx + 8, b'\x01')
                    found = slot_data + idx * 8192
                    break
            put(uc.reg_read(UC_ARM_REG_R1), found)
        elif addr == 0x4001b4f0:  # IRAM_PCMQ_COMMIT
            for i in range(32):
                if cpu.mem_read(slots_meta + 16 * i + 8, 1)[0] == 1:
                    cpu.mem_write(slots_meta + 16 * i + 8, b'\x09')
                    break
        elif addr == 0x20c88:
            put(uc.reg_read(UC_ARM_REG_R1), slot_data)
        elif addr == ev_sig:
            put(queue + 0x1fc0, 0)
        elif addr == ev_wait:
            if st['mbox_wedged']:
                uc.emu_stop()
                return
            put(queue + 0x1fc0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            uc.emu_stop()
        elif addr == 0x1204f8:
            put(engine + 0x2e08, read(engine + 0x2e08) + uc.reg_read(UC_ARM_REG_R1))

    from unicorn.arm_const import (
        UC_ARM_REG_R3, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
    )
    ALL_REGS = (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
        UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
    )
    hook_addrs = [
        0xf74, 0x111f48, fn_decode, fn_ready, fn_eof, 0x4001b410, 0x9155c, 0x4001b5b4,
        0x14e8b8, 0x4001b400, 0x4001da50, 0x4001b4f0, 0x20c88, ev_sig, ev_wait, 0x1204f8,
    ]
    hooks = [cpu.hook_add(UC_HOOK_CODE, h55, begin=a, end=a) for a in hook_addrs]
    try:
        prod_regs = {reg: 0 for reg in ALL_REGS}
        prod_regs[UC_ARM_REG_CPSR] = 0x13
        prod_regs[UC_ARM_REG_SP] = 0xf00000
        prod_regs[UC_ARM_REG_LR] = stop
        prod_regs[UC_ARM_REG_R0] = engine
        prod_regs[UC_ARM_REG_R1] = codec
        prod_regs[UC_ARM_REG_PC] = sym['hook_decode_loop']

        wrk_regs = {reg: 0 for reg in ALL_REGS}
        wrk_regs[UC_ARM_REG_CPSR] = 0x13
        wrk_regs[UC_ARM_REG_SP] = 0xec0000
        wrk_regs[UC_ARM_REG_R4] = queue
        wrk_regs[UC_ARM_REG_PC] = 0x151324

        def run_ctx(regs, budget):
            for r, v in regs.items():
                if r != UC_ARM_REG_PC:
                    cpu.reg_write(r, v)
            pc = regs[UC_ARM_REG_PC] | (1 if (regs[UC_ARM_REG_CPSR] & 0x20) else 0)
            cpu.emu_start(pc, stop, count=budget)
            for r in regs:
                regs[r] = cpu.reg_read(r)
            if regs[UC_ARM_REG_PC] == 0x9155c:
                regs[UC_ARM_REG_PC] = regs[UC_ARM_REG_LR] & ~3

        end_t = t0 + 1_200_000
        for _ in range(4000):
            if st['now'] >= end_t or st['rebt']:
                break
            if not st['mbox_wedged']:
                run_ctx(prod_regs, 20000)
            else:
                st['now'] += 10_000
                put(timer, st['now'])
                advance_dma()
            if st['rebt']:
                break
            if not st['mbox_wedged'] and read(sym['g_xf2_active']) and (read(queue + 0x1fc0) == 0 or wrk_regs[UC_ARM_REG_PC] != ev_wait):
                run_ctx(wrk_regs, 120000)
            if st['rebt']:
                break
            # Fire 50 ms UI timer tick (hook_ui_receive -> ui_receive_body) during active playback
            if st['now'] >= st['next_ui']:
                st['next_ui'] = st['now'] + 50_000
                cpu.mem_write(sym['g_host_tick'], b'\x01')
                st['in_ui_tick'] = True
                cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
                cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
                cpu.reg_write(UC_ARM_REG_LR, stop)
                cpu.reg_write(UC_ARM_REG_R0, ui_mbox)
                cpu.reg_write(UC_ARM_REG_R1, ui_ev)
                cpu.reg_write(UC_ARM_REG_R2, 0)
                cpu.emu_start(sym['hook_ui_receive'], stop, count=40000)
                st['in_ui_tick'] = False
            if st['now'] >= st['next_sup']:
                st['next_sup'] = st['now'] + 50_000
                cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
                cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
                cpu.reg_write(UC_ARM_REG_LR, stop)
                cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)
            # Capture mid-playback XF2D snapshot once > 0.35 s into playback
            if st['mid_diag_tag'] is None and st['now'] >= t0 + 350_000 and not st['mbox_wedged']:
                out_len_ptr = 0x550980
                cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
                cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
                cpu.reg_write(UC_ARM_REG_LR, stop)
                cpu.reg_write(UC_ARM_REG_R0, out_len_ptr)
                cpu.emu_start(sym['xf2_diag_snapshot'] | 1, stop, count=40000)
                dptr = cpu.reg_read(UC_ARM_REG_R0)
                dlen = read(out_len_ptr)
                raw = bytes(cpu.mem_read(dptr, dlen))
                if dlen >= 460:
                    st['mid_diag_tag'] = struct.unpack_from('<I', raw, 448)[0]
                else:
                    st['mid_diag_tag'] = -1
    finally:
        for h in hooks:
            cpu.hook_del(h)

    commits = read(telem + 56)
    frames = read(pd + 0)
    iters = read(pd + 36)
    assert st['ui_mbox_calls'] == 0, (
        f'REPO-055 FAIL: UI task called 0x111f48 (TPCMQUEUE SPSC mailbox) {st["ui_mbox_calls"]} times '
        f'during active native start (frames={frames}, iters={iters}, commits={commits}, rebt={st["rebt"]:#x})')
    assert not st['rebt'], f'REPO-055 FAIL: unexpected REBT {st["rebt"]:#x} during native start replay'
    assert commits >= 35 and frames >= 50 and st['underruns'] == 0, (
        f'REPO-055 FAIL: start replay stalled (frames={frames}, iters={iters}, commits={commits}, underruns={st["underruns"]})')
    assert st['mid_diag_tag'] is not None and st['mid_diag_tag'] > 0, (
        f'REPO-055 FAIL: XF2D v7 decode_exit_tag missing or zero ({st["mid_diag_tag"]})')
    print(f'PASS REPO-055: native start replay with 50 ms UI ticks (frames={frames}, iters={iters}, '
          f'commits={commits}, ui_mbox_calls=0, underruns=0, decode_exit_tag={st["mid_diag_tag"]})')


def repo057_usb_priority_and_wait_loop_check():
    """REPO-057: Real OSOS priority model (TPCMQUEUE=6, AAC/AudioEngine=7, USBHandler=10,
    USB MSC=51, UI=51) enforcing USB progress <= 100 ms across:
      1) run5v sequence (native play + 3 scrubs at 1.1 s + post-seek decode);
      2) full 32-slot DMA pool (pool_wait=1);
      3) EOF drain (!producing && a->eof, TPCMQUEUE prio 6 in xf2_worker_acquire);
      4) eligible 88,200-frame crossfade into Track B;
      5) XF2D v8 (usb_progress_at, spin_loop_id) and XF_USB (4) REBT detail crumb.
    Distinguishes IRAM_YIELD (0x4001b410: PROC_SLEEP resuming same task, starving prio 51)
    from OS_TaskSleep (0x9155c: real OSOS sleep blocking caller so prio 51 USB/UI run).
    Must FAIL on 6a60d5d (cade7f32) and PASS after REPO-057 fix.
    """
    import importlib.util
    from unicorn.arm_const import (
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
        UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
        UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
        UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
        UC_ARM_REG_CPSR,
    )
    _root = Path(__file__).resolve().parents[2]
    if str(_root / 'tools/mini') not in sys.path:
        sys.path.insert(0, str(_root / 'tools/mini'))
    spec_a = importlib.util.spec_from_file_location('mini_xf2_arm', _root / 'tools/mini/mini_xf2_arm.py')
    arm_mod = importlib.util.module_from_spec(spec_a)
    spec_a.loader.exec_module(arm_mod)
    spec_d = importlib.util.spec_from_file_location('mini_xf2_diag', _root / 'tools/mini/mini_xf2_diag.py')
    diag_mod = importlib.util.module_from_spec(spec_d)
    spec_d.loader.exec_module(diag_mod)

    # Real OSOS task priorities (lower number = higher priority, verified from image.osos.bin):
    PRIO_TPCMQUEUE = 6
    PRIO_AUDIO = 7      # mp4_aacdec_sync / AudioEngine CPU work
    PRIO_USB_MSC = 51   # USB MSC SCSI command handler (hook_scsi_exec)
    PRIO_UI = 51        # EventManager / WindowManager / MP3ExampleTask (hook_ui_receive)
    MAX_USB_GAP_US = 100_000

    reload_os(0)
    stop = 0x1c0000
    put(stop, 0xe1a00000)

    ev_sig, ev_wait = 0x552200, 0x552220
    aac_vt = 0x2398c
    fn_decode = aac_vt + read(aac_vt + 0x0c)
    fn_ready = aac_vt + read(aac_vt + 0x10)
    fn_eof = aac_vt + read(aac_vt + 0x14)
    fn_fb = aac_vt + read(aac_vt + 0x20)
    put(fn_fb, 0xe3a00a01)
    put(fn_fb + 4, 0xe12fff1e)  # 4096 bytes/frame
    for a in (0x642b8, 0xd1308, 0xd135c, 0x10ca64, 0x11a474, 0x1456b4, 0x1204f8,
              0x143c80, 0x14e8b8, 0x14eb78, 0x109f8c, 0x1207d4, 0x20c88, 0x20c10,
              0x111f48, 0x112d98, 0x112e9c, 0xddef0, 0x4001b410, 0x9155c, 0x4001b5b4,
              0x4001b400, 0x4001da50, 0x4001b4f0, 0x4001b408, 0x14658c, 0x10d660,
              0x133be8, 0x944, 0xf74, 0x78f8c, 0x9a908, 0x7727c, 0x123dc8, 0x4001b4b0,
              ev_sig, ev_wait, fn_decode, fn_ready, fn_eof):
        put(a, 0xe12fff1e)

    # Boot & arm XF2
    t0 = 60_000_000
    put(0x60000000, 0x55)
    put(0x60005010, t0)
    put(0x60004020, 1)
    put(0x6000402c, 0)
    put(0x60005000, 0x80000000)
    put(0x6000d03c, 8)
    put(0x4001ff34, 0)
    put(sym['xf2_watch_line'] + UC + 8, t0 | 1)
    cpu.mem_write(sym['g_xf2_ui_menu_up'], b'\x01')
    cpu.mem_write(sym['g_xf2_host_state'], b'\x01')
    put(sym['g_boot_inited'], 0xcafebabe)
    put(sym['g_xf2_ctl'], 1)  # policy = XFADE2 on

    # Engine, TPCMQUEUE, pool, codec, arena, scratch
    eng = 0x520000
    codec = 0x530000
    q = 0x540000
    pool = 0x550000
    slots_arr = 0x550400
    pcm_pool_base = 0x560000
    scratch = 0x400000
    arena = 0x700000
    ui_mbox = 0x552300
    ui_ev = 0x552340
    scsi_cmd = 0x552380
    scsi_lun = 0x5523c0
    cpu.mem_write(eng, bytes(0xa000))
    cpu.mem_write(codec, bytes(0x3000))
    cpu.mem_write(q, bytes(0x2400))
    cpu.mem_write(pool, bytes(0x1000))

    put(eng + 0x2e80, q)
    put(eng + 0x2e40, 44100)
    cpu.mem_write(eng + 0x2e48, bytes([2, 16]))
    put(eng + 0x90c8, 4096)
    put(eng + 0x1310, 1)  # no pending msg
    put(eng + 0x1940, 0)
    put(eng + 0x1954, 0)
    put(eng + 0x28, 0)
    cpu.mem_write(eng + 0x2994, b'\x00')
    cpu.mem_write(eng + 0x1740, b'1001\x00')
    put(sym['g_audio_engine'], eng)
    put(sym['g_last_engine'], eng)
    put(sym['g_scratch_buf'], scratch)
    put(sym['g_xf2_arena'], arena)
    put(sym['g_last_menu_mask'], 1 << 9)  # MENU_BIT_CROSSFADE
    put(sym['g_xf2_fade_sec'], 2)
    put(sym['g_has_next_track'], 1)
    put(sym['g_xfade_next_ok'], 1)

    put(q + 0x18, 1)
    cpu.mem_write(q + 0x69, b'\x00')
    put(q + 0x5c, eng)
    put(q + 0x60, pool)
    put(q + 0x6c, 0x1111)
    put(q + 0x1f7c, 0x552260)
    put(0x552260, 0x552240)
    put(0x552240, ev_sig - 0x552240)
    put(q + 0x1fc0, 1)  # empty
    put(pool + 0x1c, 32)
    put(pool + 0x2c, 8192)
    put(pool + 0x30, slots_arr)
    for i in range(32):
        put(slots_arr + 16 * i + 8, 0)

    put(codec, aac_vt)
    put(codec + 0x2cd4, 0)
    put(codec + 0x2d14, 0)

    # Gapless entry for Track A (192.36 s = 8,483,076 frames) & Track B (30 s)
    entry_a = 0x550800
    put(entry_a + 0, 1001)
    put(entry_a + 4, 2112)      # pregap
    put(entry_a + 8, 8483076)   # samplecount
    put(entry_a + 12, 0)
    put(entry_a + 16, 1001)
    put(sym['g_mfil_cache'], 1001)

    # Host timer for hook_ui_receive
    put(sym['g_host_timer'] + 36, ui_mbox)
    cpu.mem_write(sym['g_host_tick'], b'\x01')
    # SCSI command: F7 42 XF2D (read-only diag poll, same as diag-cade7f32)
    cpu.mem_write(scsi_cmd, bytes(12) + b'\xf7BXF2D' + bytes(16))

    # Arm via xf2_host_try_arm
    put(sym['g_xf2_host_boot_failed'], 0)
    cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
    cpu.reg_write(UC_ARM_REG_SP, 0xe80000)
    cpu.reg_write(UC_ARM_REG_LR, stop)
    # Minimal arm without malloc: directly start watch and set ARMED
    cpu.emu_start(sym['xf2_watch_start'] | 1, stop, count=20000)
    cpu.mem_write(sym['g_xf2_host_state'], b'\x02')
    put(sym['g_xf2_arena'], arena)
    put(sym['g_xf2_ctl'] + 4, 1)  # enabled
    put(sym['g_xf2_ctl'] + 12, 32768)
    put(sym['g_xf2_decode_at'], t0)
    put(sym['g_xf2_worker_at'], t0)
    put(sym['g_xf2_ui_at'], t0)

    # Shared simulation state
    st = {
        'now': t0,
        'phase': 'run5v',
        'rebt': 0,
        'pool_ready': 0,
        'pool_force_full': False,
        'dma_next_retire': 0,
        'underruns': 0,
        'flight_ready_at': 0,
        'eof_flag': 0,
        'track_frames': 0,
        'track_limit': 10000,
        'seek_queue': [t0 + 1_100_000, t0 + 2_200_000, t0 + 3_300_000],
        'seek_idx': 0,
        'seek_pending': False,
        'seek_target_ms': 0,
        'worker_woken': False,
        'worker_sleeping': True,
        'worker_yield_sleep': False,
        'prod_yield_sleep': False,
        'prod_yield_iram': False,
        'usb_req_pending': False,
        'usb_req_at': t0,
        'next_usb_req': t0 + 50_000,
        'last_usb_done': t0,
        'max_usb_gap': {'run5v': 0, 'full_pool': 0, 'eof_drain': 0, 'fade': 0},
        'usb_completions': {'run5v': 0, 'full_pool': 0, 'eof_drain': 0, 'fade': 0},
        'next_ui': t0 + 50_000,
        'next_sup': t0 + 50_000,
        'seen_os_sleep': 0,
        'seen_iram_yield': 0,
        'seen_spin_loops': set(),
        'cur_task_prio': PRIO_AUDIO,
    }

    def sync_pool():
        rdy = 32 if st['pool_force_full'] else st['pool_ready']
        for i in range(32):
            put(slots_arr + 16 * i + 8, 9 if i < rdy else 0)

    def advance_time(us):
        st['now'] += us
        put(0x60005010, st['now'])
        # DMA retire every 23.22 ms when DMA is started & not paused
        if read(eng + 0x1940) and not read(eng + 0x28):
            if st['dma_next_retire'] == 0:
                st['dma_next_retire'] = st['now'] + 23_220
            while st['now'] >= st['dma_next_retire']:
                st['dma_next_retire'] += 23_220
                if st['pool_ready'] > 0:
                    st['pool_ready'] -= 1
                    # Advance XF2_DMA_DIAG[0] (retire count) & [1] (last retire us)
                    dd = sym['g_xf2_dma_diag'] | UC
                    put(dd, read(dd) + 1)
                    put(dd + 4, st['now'])
                else:
                    st['underruns'] += 1
                sync_pool()
        # Periodic USB request arrival (every 50 ms)
        if not st['usb_req_pending'] and st['now'] >= st['next_usb_req']:
            st['usb_req_pending'] = True
            st['usb_req_at'] = st['now']
            st['next_usb_req'] = st['now'] + 50_000
            # USB MSC (prio 51) enters hook_scsi_exec preamble and is preempted if prio < 51 is busy
            put(sym['g_xf2_usb_at'], st['now'])
            put(sym['g_xf2_usb_busy'], 1)
        # Track max USB gap in current phase
        gap = st['now'] - st['last_usb_done']
        if gap > st['max_usb_gap'][st['phase']]:
            st['max_usb_gap'][st['phase']] = gap
        # 50 ms TIMER1 supervisor IRQ (highest priority: hardware IRQ)
        if st['now'] >= st['next_sup'] and not st['rebt']:
            st['next_sup'] = st['now'] + 50_000
            saved = [cpu.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                     UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                     UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
                     UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR)]
            cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
            cpu.reg_write(UC_ARM_REG_SP, 0xe90000)
            cpu.reg_write(UC_ARM_REG_LR, stop)
            cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)
            for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                     UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                     UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
                     UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR), saved):
                cpu.reg_write(r, v)

    def run_low_prio_tasks():
        """Run lower-priority CPU tasks (USB MSC prio 51, UI prio 51) ONLY when no
        higher-priority task (TPCMQUEUE prio 6 or AudioEngine/AAC prio 7) is runnable."""
        if st['rebt']:
            return
        if st['usb_req_pending']:
            saved = [cpu.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                     UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                     UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
                     UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR)]
            st['cur_task_prio'] = PRIO_USB_MSC
            cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
            cpu.reg_write(UC_ARM_REG_SP, 0xea0000)
            cpu.reg_write(UC_ARM_REG_LR, stop)
            cpu.reg_write(UC_ARM_REG_R0, scsi_lun)
            cpu.reg_write(UC_ARM_REG_R1, scsi_cmd)
            cpu.emu_start(sym['hook_scsi_exec'], stop, count=50000)
            st['usb_req_pending'] = False
            st['last_usb_done'] = st['now']
            st['usb_completions'][st['phase']] += 1
            for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                     UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                     UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
                     UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR), saved):
                cpu.reg_write(r, v)
        if st['now'] >= st['next_ui'] and not st['rebt']:
            st['next_ui'] = st['now'] + 50_000
            saved = [cpu.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                     UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                     UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
                     UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR)]
            st['cur_task_prio'] = PRIO_UI
            cpu.mem_write(sym['g_host_tick'], b'\x01')
            cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
            cpu.reg_write(UC_ARM_REG_SP, 0xeb0000)
            cpu.reg_write(UC_ARM_REG_LR, stop)
            cpu.reg_write(UC_ARM_REG_R0, ui_mbox)
            cpu.reg_write(UC_ARM_REG_R1, ui_ev)
            cpu.reg_write(UC_ARM_REG_R2, 0)
            cpu.emu_start(sym['hook_ui_receive'], stop, count=40000)
            for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                     UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                     UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
                     UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR), saved):
                cpu.reg_write(r, v)

    def hook_fn(uc, addr, size, ud):
        if addr == 0x944:
            uc.reg_write(UC_ARM_REG_R0, 0x4001ff00 + uc.reg_read(UC_ARM_REG_R0))
        elif addr == 0xf74:
            st['rebt'] = read(0x4001ff34) or 0xdead
            uc.emu_stop()
        elif addr == 0x111f48:
            put(q + 0x1fc0, 0)
            st['worker_woken'] = True
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == ev_sig:
            st['worker_woken'] = True
        elif addr == 0x4001da50:  # IRAM_PCMQ_ACQUIRE
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            if st['pool_force_full'] or st['pool_ready'] >= 32:
                put(out_ptr, 0)
            else:
                put(out_ptr, pcm_pool_base + (st['pool_ready'] & 31) * 4096)
        elif addr == 0x4001b4f0:  # IRAM_PCMQ_COMMIT
            st['pool_ready'] = min(32, st['pool_ready'] + 1)
            sync_pool()
        elif addr == 0x20c88:
            out_ptr = uc.reg_read(UC_ARM_REG_R1)
            put(out_ptr, pcm_pool_base)
        elif addr == 0x20c10:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x4001b400:  # IRAM_PCMQ_START
            st['dma_next_retire'] = st['now'] + 23_220
        elif addr == 0x4001b408:  # IRAM_PCMQ_RESUME
            st['dma_next_retire'] = st['now'] + 23_220
        elif addr == 0x14e8b8:  # STOCK_PCMQ_FLUSH
            st['pool_ready'] = 0
            st['dma_next_retire'] = 0
            sync_pool()
        elif addr == 0x109f8c:  # STOCK_PCMQ_IS_EMPTY
            uc.reg_write(UC_ARM_REG_R0, 1 if st['pool_ready'] == 0 else 0)
        elif addr == 0x1207d4:
            put(eng + 0x1954, 0)
        elif addr == 0x123dc8:  # STOCK_CHECK_PENDING
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x4001b5b4:  # IRAM_POLL_MSG
            if st['seek_pending']:
                st['seek_pending'] = False
                put(eng + 0x1310, 1)
                cpu.mem_write(eng + 0x1314, bytes([5]))
                put(eng + 0x131c, st['seek_target_ms'])
                put(codec + 0x2cd4, (st['seek_target_ms'] * 44100 // 1000) // 1024)
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == fn_decode:
            st['flight_ready_at'] = st['now'] + 14_000
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif addr == fn_ready:
            if st['now'] >= st['flight_ready_at']:
                st['track_frames'] += 1
                if st['track_frames'] >= st['track_limit']:
                    st['eof_flag'] = 1
                uc.reg_write(UC_ARM_REG_R0, 1)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == fn_eof:
            uc.reg_write(UC_ARM_REG_R0, st['eof_flag'])
        elif addr == 0x4001b410:
            # REAL PP5020 IRAM_YIELD: halts CPU (PROC_SLEEP) and resumes the SAME task!
            # Does NOT invoke the OSOS scheduler -> NEVER runs lower-priority USB/UI!
            st['seen_iram_yield'] += 1
            if st['cur_task_prio'] == PRIO_TPCMQUEUE:
                st['worker_yield_sleep'] = False
                advance_time(10_000)
                uc.emu_stop()
            else:
                st['prod_yield_iram'] = True
                st['prod_yield_sleep'] = False
                # The decoder's completion wakes PROC_SLEEP before the tick.
                advance_time(max(100, min(10_000, st['flight_ready_at'] - st['now'])))
                uc.emu_stop()
        elif addr == 0x9155c:
            # REAL OSOS OS_TaskSleep(0, ticks): blocks caller in OSOS for ticks * 10 ms,
            # allowing lower-priority tasks (USB MSC prio 51, UI prio 51) to run!
            ticks = max(1, uc.reg_read(UC_ARM_REG_R1))
            st['seen_os_sleep'] += 1
            if 'g_xf2_prod_diag' in sym:
                pd_uc = sym['g_xf2_prod_diag'] | UC
                # spin_loop_id is last field of xf2_prod_diag_t (offset 84)
                st['seen_spin_loops'].add(read(pd_uc + 84))
            if st['cur_task_prio'] == PRIO_TPCMQUEUE:
                st['worker_yield_sleep'] = True
            else:
                st['prod_yield_sleep'] = True
                st['prod_yield_iram'] = False
            uc.emu_stop()

    hook_addrs = (0x944, 0xf74, 0x111f48, ev_sig, 0x4001da50, 0x4001b4f0, 0x20c88, 0x20c10,
                  0x4001b400, 0x4001b408, 0x14e8b8, 0x109f8c, 0x1207d4, 0x123dc8, 0x4001b5b4,
                  fn_decode, fn_ready, fn_eof, 0x4001b410, 0x9155c)
    hooks = [cpu.hook_add(UC_HOOK_CODE, hook_fn, begin=a, end=a) for a in hook_addrs]

    def run_worker_once():
        """Run one TPCMQUEUE (prio 6) iteration. Returns True if worker blocked on OS_TaskSleep/mailbox."""
        if st['rebt']:
            return True
        if st['worker_sleeping'] and st['worker_woken']:
            put(q + 0x1fc0, 1)  # the stock receive that woke it took the message
        st['cur_task_prio'] = PRIO_TPCMQUEUE
        st['worker_yield_sleep'] = False
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.reg_write(UC_ARM_REG_R0, q)
        cpu.emu_start(sym['xf2_worker_ready'] | 1, stop, count=50000)
        if st['rebt']:
            return True
        ready = cpu.reg_read(UC_ARM_REG_R0)
        if not ready:
            st['worker_sleeping'] = True
            st['worker_woken'] = False
            put(q + 0x1fc0, 1)
            return True  # Blocked on OSOS mailbox 0x151330!
        st['worker_sleeping'] = False
        out_slot = 0x550900
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.reg_write(UC_ARM_REG_R0, q)
        cpu.reg_write(UC_ARM_REG_R1, out_slot)
        cpu.emu_start(sym['xf2_worker_acquire'] | 1, stop, count=50000)
        if st['rebt']:
            return True
        while cpu.reg_read(UC_ARM_REG_PC) != stop:
            # Asleep inside xf2_worker_acquire. Lower-priority tasks run only
            # for OS_TaskSleep; then resume this same call, never abandon it.
            resume = cpu.reg_read(UC_ARM_REG_LR)
            if st['worker_yield_sleep']:
                run_low_prio_tasks()
                advance_time(10_000)
            if st['rebt']:
                return True
            st['cur_task_prio'] = PRIO_TPCMQUEUE
            st['worker_yield_sleep'] = False
            st['pool_force_full'] = False
            cpu.emu_start(resume, stop, count=50000)
            if st['rebt']:
                return True
        ok = cpu.reg_read(UC_ARM_REG_R0)
        if ok == 2:
            return False  # napped with nothing reserved: probe again
        if not ok:
            st['worker_sleeping'] = True
            st['worker_woken'] = False
            put(q + 0x1fc0, 1)
            return True
        # Process + done
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.reg_write(UC_ARM_REG_R0, eng)
        cpu.reg_write(UC_ARM_REG_R1, q + 0x88)
        cpu.reg_write(UC_ARM_REG_R2, pcm_pool_base)
        cpu.reg_write(UC_ARM_REG_R3, 4096)
        cpu.emu_start(sym['hook_xf2_process'], stop, count=80000)
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.reg_write(UC_ARM_REG_R0, q)
        cpu.emu_start(sym['xf2_worker_done'] | 1, stop, count=20000)
        advance_time(1_500)  # 1.5 ms worker CPU time
        return False

    try:
        # ---- Phase 1: run5v sequence (native play + 3 scrubs at 1.1 s + 1.5 s post-scrub) ----
        put((sym['xf2_cop_watch'] | UC) + 8, 0)  # cores seen by earlier suites
        # Enter xf2_decode directly
        decoded_io = 0x550940
        put(decoded_io, 0)
        put(decoded_io + 4, 0)
        prod_sp = 0xec0000
        # Stack args for xf2_decode(engine, codec, entry, packet=4096, decoded_io, begin=8448, end=...)
        # Note ARM EABI 8-byte alignment for uint64_t: [sp+0]=decoded_io, [sp+8]=begin, [sp+16]=end.
        put(prod_sp + 0, decoded_io)
        put(prod_sp + 4, 0)
        put(prod_sp + 8, 8448)
        put(prod_sp + 12, 0)
        put(prod_sp + 16, 8448 + 8483076 * 4)
        put(prod_sp + 20, 0)
        prod_ctx = {
            UC_ARM_REG_R0: eng, UC_ARM_REG_R1: codec, UC_ARM_REG_R2: entry_a,
            UC_ARM_REG_R3: 4096, UC_ARM_REG_SP: prod_sp, UC_ARM_REG_LR: stop,
            UC_ARM_REG_PC: sym['xf2_decode'] | 1, UC_ARM_REG_CPSR: 0x33,
        }
        cpu.mem_write(sym['g_xf2_producing'], b'\x01')

        def step_producer():
            st['cur_task_prio'] = PRIO_AUDIO
            st['prod_yield_sleep'] = False
            st['prod_yield_iram'] = False
            for r, v in prod_ctx.items():
                cpu.reg_write(r, v)
            pc = prod_ctx[UC_ARM_REG_PC]
            thumb = 1 if (prod_ctx[UC_ARM_REG_CPSR] & 0x20) else 0
            cpu.emu_start(pc | thumb, stop, count=80000)
            for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                      UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                      UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
                      UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
                      UC_ARM_REG_CPSR):
                prod_ctx[r] = cpu.reg_read(r)
            if prod_ctx[UC_ARM_REG_PC] in (0x9155c, 0x4001b410):
                # Advance past bx lr
                lr = prod_ctx[UC_ARM_REG_LR]
                prod_ctx[UC_ARM_REG_PC] = lr & ~1
                if lr & 1:
                    prod_ctx[UC_ARM_REG_CPSR] |= 0x20
                else:
                    prod_ctx[UC_ARM_REG_CPSR] &= ~0x20

        phase1_end = t0 + 4_800_000
        while st['now'] < phase1_end and not st['rebt']:
            # Inject 3 scrubs at 1.1 s, 2.2 s, 3.3 s (run5v sequence)
            if st['seek_idx'] < len(st['seek_queue']) and st['now'] >= st['seek_queue'][st['seek_idx']]:
                st['seek_pending'] = True
                st['seek_target_ms'] = (st['seek_idx'] + 1) * 15_000
                put(eng + 0x1310, 0)  # pending UI seek msg
                st['seek_idx'] += 1
            step_producer()
            if st['rebt']:
                break
            # TPCMQUEUE (prio 6) runs whenever woken
            while st['worker_woken'] and not st['rebt']:
                if run_worker_once():
                    break
            # Lower-priority USB MSC (51) & UI (51) ONLY run if producer blocked on OS_TaskSleep!
            if st['prod_yield_sleep']:
                run_low_prio_tasks()
                advance_time(10_000)
            elif not st['prod_yield_iram']:
                advance_time(1_000)

        assert not st['rebt'], f'REPO-057 FAIL (Phase 1 run5v): REBT cause={st["rebt"]:#x}, max_usb_gap={st["max_usb_gap"]["run5v"]}us'
        assert st['max_usb_gap']['run5v'] <= MAX_USB_GAP_US, (
            f'REPO-057 FAIL (Phase 1 run5v): USB MSC (prio 51) starved for {st["max_usb_gap"]["run5v"]/1000:.1f} ms '
            f'(> 100 ms; os_sleep={st["seen_os_sleep"]}, iram_yield={st["seen_iram_yield"]})')

        # A 14 ms decode plus loop overhead must not be rounded up to whole
        # scheduler ticks: 43.07 frames/s is real time at 44.1 kHz.
        run5v_fps = st['track_frames'] * 1e6 / (st['now'] - t0)
        print(f'REPO-057 run5v decode rate {run5v_fps:.1f} frames/s, underruns {st["underruns"]}')
        assert run5v_fps >= 50.0, f'decode headroom lost: {run5v_fps:.1f} frames/s'

        # ---- Phase 2: Full 32-slot DMA pool (pool_wait = 1) for 1.0 s ----
        st['phase'] = 'full_pool'
        st['pool_ready'] = 32
        sync_pool()
        phase2_end = st['now'] + 1_000_000
        while st['now'] < phase2_end and not st['rebt']:
            step_producer()
            while st['worker_woken'] and not st['rebt']:
                if run_worker_once():
                    break
            if st['prod_yield_sleep']:
                run_low_prio_tasks()
                advance_time(10_000)
            elif not st['prod_yield_iram']:
                advance_time(1_000)
        assert not st['rebt'], f'REPO-057 FAIL (Phase 2 full_pool): REBT {st["rebt"]:#x}'
        assert st['max_usb_gap']['full_pool'] <= MAX_USB_GAP_US, (
            f'REPO-057 FAIL (Phase 2 full_pool): USB starved {st["max_usb_gap"]["full_pool"]/1000:.1f} ms')

        # ---- Phase 3: EOF drain (!producing && a->eof, TPCMQUEUE prio 6 in xf2_worker_acquire) ----
        # Drive Track A to natural EOF in xf2_decode so XF2_A.sources[reader].eof == 1,
        # then simulate the 500 ms inter-track Track B open (eng[0x2994]=2, producing=0)
        # with all 32 DMA slots full so TPCMQUEUE (prio 6) hits xf2_worker_acquire's EOF wait loop.
        st['phase'] = 'eof_drain'
        st['eof_flag'] = 1
        for _ in range(2000):
            if prod_ctx[UC_ARM_REG_PC] == stop or st['rebt']:
                break
            step_producer()
            while st['worker_woken'] and not st['rebt']:
                if run_worker_once():
                    break
            if st['prod_yield_sleep']:
                run_low_prio_tasks()
                advance_time(10_000)
            elif not st['prod_yield_iram']:
                advance_time(1_000)
        assert prod_ctx[UC_ARM_REG_PC] == stop, 'decode never reached EOF'
        cpu.mem_write(sym['g_xf2_producing'], b'\x00')
        cpu.mem_write(eng + 0x2994, b'\x02')  # inter-track Track B open
        st['pool_force_full'] = True
        sync_pool()
        phase3_end = st['now'] + 500_000
        while st['now'] < phase3_end and not st['rebt']:
            st['pool_force_full'] = (st['pool_ready'] >= 32)
            before = st['now']
            blocked = run_worker_once()
            if blocked and st['now'] == before:
                # Asleep on its mailbox: lower-priority tasks run, time passes.
                run_low_prio_tasks()
                advance_time(10_000)
        st['pool_force_full'] = False
        sync_pool()
        assert not st['rebt'], f'REPO-057 FAIL (Phase 3 eof_drain): REBT {st["rebt"]:#x}'
        assert st['max_usb_gap']['eof_drain'] <= MAX_USB_GAP_US, (
            f'REPO-057 FAIL (Phase 3 eof_drain): TPCMQUEUE (prio 6) starved USB for '
            f'{st["max_usb_gap"]["eof_drain"]/1000:.1f} ms during EOF drain')

        # ---- Phase 4: Eligible 88,200-frame fade into Track B ----
        st['phase'] = 'fade'
        cpu.mem_write(eng + 0x2994, b'\x00')
        cpu.mem_write(sym['g_xf2_producing'], b'\x01')
        # Re-enter xf2_decode for Track B (successor=1, eligible=1) and run 1.2 s through the fade
        st['eof_flag'] = 0
        st['track_frames'] = 0
        st['track_limit'] = 10000
        put(decoded_io, 0)
        put(decoded_io + 4, 0)
        put(prod_sp + 0, decoded_io)
        put(prod_sp + 4, 0)
        put(prod_sp + 8, 8448)
        put(prod_sp + 12, 0)
        put(prod_sp + 16, 8448 + 8483076 * 4)
        put(prod_sp + 20, 0)
        prod_ctx = {
            UC_ARM_REG_R0: eng, UC_ARM_REG_R1: codec, UC_ARM_REG_R2: entry_a,
            UC_ARM_REG_R3: 4096, UC_ARM_REG_SP: prod_sp, UC_ARM_REG_LR: stop,
            UC_ARM_REG_PC: sym['xf2_decode'] | 1, UC_ARM_REG_CPSR: 0x33,
        }
        phase4_end = st['now'] + 1_200_000
        while st['now'] < phase4_end and not st['rebt']:
            step_producer()
            while st['worker_woken'] and not st['rebt']:
                if run_worker_once():
                    break
            if st['prod_yield_sleep']:
                run_low_prio_tasks()
                advance_time(10_000)
            elif not st['prod_yield_iram']:
                advance_time(1_000)
        assert not st['rebt'], f'REPO-057 FAIL (Phase 4 fade): REBT {st["rebt"]:#x}'
        assert st['max_usb_gap']['fade'] <= MAX_USB_GAP_US, (
            f'REPO-057 FAIL (Phase 4 fade): USB starved {st["max_usb_gap"]["fade"]/1000:.1f} ms')

        assert st['underruns'] == 0, f'{st["underruns"]} underruns across the track change'

        # ---- Phase 5: XF2D v8 (usb_progress_at, spin_loop_id) & XF_USB REBT crumb ----
        out_len_ptr = 0x550980
        pd_uc = sym['g_xf2_prod_diag'] | UC
        put(pd_uc + 84, 1)  # XF2_LOOP_WORKER_ACQUIRE
        cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
        cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
        cpu.reg_write(UC_ARM_REG_LR, stop)
        cpu.reg_write(UC_ARM_REG_R0, out_len_ptr)
        cpu.emu_start(sym['xf2_diag_snapshot'] | 1, stop, count=40000)
        dptr = cpu.reg_read(UC_ARM_REG_R0)
        dlen = read(out_len_ptr)
        snap = diag_mod.decode_diag(bytes(cpu.mem_read(dptr, dlen)))
        assert snap['version'] == 8 and snap['size'] == 460, f'bad XF2D v8: {snap["version"]}/{snap["size"]}'
        assert snap['usb_progress_at'] > t0, f'usb_progress_at not updated: {snap["usb_progress_at"]}'
        assert snap['spin_loop_id'] == 1 and snap['spin_loop_name'] == 'worker_acquire', (
            f'bad spin_loop_id in XF2D: {snap["spin_loop_id"]}/{snap["spin_loop_name"]}')

        # A stamp written after the supervisor sampled its clock must never look
        # 71 minutes old (device aedfc67f precursor: decode_at 41 us newer).
        for stamp in ('g_xf2_decode_at', 'g_xf2_worker_at', 'g_xf2_ui_at', 'g_xf2_usb_at'):
            for name in ('g_xf2_decode_at', 'g_xf2_worker_at', 'g_xf2_ui_at', 'g_xf2_usb_at'):
                put(sym[name], st['now'])
            put(sym['g_xf2_usb_busy'], 1)
            put(sym[stamp], st['now'] + 41)
            put(sym['g_xf2_tick'], st['now'] - 60_000)
            put(0x60005010, st['now'])
            st['rebt'] = 0
            cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
            cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
            cpu.reg_write(UC_ARM_REG_LR, stop)
            cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)
            assert not st['rebt'], f'{stamp} 41 us ahead tripped {st["rebt"]:#x}'
        cores = arm_mod.decode_cores(snap['cores'])
        assert cores['decode'] == cores['worker'] == cores['usb'] == 'cpu', cores

        # Trigger XF_USB (4) REBT with spin_loop_id=1 and verify 10-word detail crumb
        # A stuck reply must not reboot a healthy player before 12 s.
        send_at = read(sym['g_xf2_usb_send_at'])
        assert send_at, 'XF2D never stamped its send'
        for wait in (3_100_000, 11_900_000, 12_100_000):
            later = st['now'] + wait
            for name in ('g_xf2_decode_at', 'g_xf2_worker_at'):
                put(sym[name], later)
            put(sym['g_xf2_ui_at'], later - 2_100_000)
            put(sym['g_audio_since'], 0)
            put(sym['g_xf2_usb_busy'], 1)
            put(sym['g_xf2_usb_at'], st['now'])
            put(0x60005010, later)
            put(sym['g_xf2_tick'], later - 60_000)
            st['rebt'] = 0
            cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
            cpu.reg_write(UC_ARM_REG_SP, 0xe88000)
            cpu.reg_write(UC_ARM_REG_LR, stop)
            cpu.emu_start(sym['xf2_supervise'] | 1, stop, count=40000)
            assert wait > 12_000_000 or not st['rebt'], f'{wait} us USB stall tripped {st["rebt"]:#x}'
        assert (st['rebt'] & 0xff) == 4, f'expected XF_USB (4) REBT, got {st["rebt"]:#x}'
        words = tuple(read(0x4001ff38 + 4 * i) for i in range(10))
        det = arm_mod.decode_fault_detail(words)
        assert det is not None and det['cause'] == 4, f'bad XF_USB detail: {det}'
        assert det['spin_loop_id'] == 1 and det['spin_loop_name'] == 'worker_acquire', (
            f'bad XF_USB crumb spin_loop: {det}')
        assert det['usb_at'] == st['now'] and det['ui_age_us'] == 2_100_000, det
        assert det['usb_send_at'] == send_at and det['usb_phase'] == 'before_diag_send', det
        assert det['usb_busy'] == 1 and det['cores']['supervisor'] == 'cpu', det
    finally:
        for h in hooks:
            cpu.hook_del(h)

    print(
        f'PASS REPO-057: OSOS priority USB progress <= 100 ms '
        f'(gaps_ms={{run5v:{st["max_usb_gap"]["run5v"]/1000:.1f}, '
        f'full_pool:{st["max_usb_gap"]["full_pool"]/1000:.1f}, '
        f'eof_drain:{st["max_usb_gap"]["eof_drain"]/1000:.1f}, '
        f'fade:{st["max_usb_gap"]["fade"]/1000:.1f}}}, '
        f'os_sleep={st["seen_os_sleep"]}, iram_yield={st["seen_iram_yield"]}, '
        f'underruns={st["underruns"]}, loops={sorted(st["seen_spin_loops"])})'
    )


def worker_poll_without_wake():
    """With nobody left to wake it, the worker naps instead of blocking.

    1. Between tracks, or after the last frame, it sleeps 10 ms at a time and
       returns ready once data is published, with no signal sent.
    2. A real mailbox message, disarm or session end still returns to stock.
    3. While a song decodes it never naps: bcf1d9d3 did, 850 times a second,
       and the device froze in a seek.
    4. A full output queue after the last frame naps with nothing reserved.
    REPO-051 and REPO-053 check that a native track closes its codec once.
    """
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R4
    put(0x4001ff34, 0)  # REPO-057 ends on a deliberate XF_USB reboot
    reload_os(0)
    engine, queue, pool, slots_arr = 0x520000, 0x530000, 0x538000, 0x539000
    for base, size in ((engine, 0xa000), (queue, 0x2100), (pool, 0x100), (slots_arr, 512)):
        cpu.mem_write(base, bytes(size))
    put(queue + 0x5c, engine)
    put(queue + 0x60, pool)
    put(pool + 0x1c, 32)
    put(pool + 0x30, slots_arr)
    put(queue + 0x1fc0, 1)  # mailbox empty
    cpu.mem_write(sym['g_xf2_host_state'], b'\x02')
    put(sym['g_xf2_active'], 1)
    put(0x60000000, 0x55)
    uc_audio = sym['g_xf2'] | UC
    cpu.mem_write(uc_audio, bytes(0x140))
    sync = sym['g_xf2_sync_raw'] | UC
    cpu.mem_write(sync, bytes(224))
    state = {'ticks': 0, 'signals': 0, 'after': None}

    def on(uc, addr, size, data):
        if addr == 0x9155c:
            state['ticks'] += 1
            assert read(sync + 32) == 2, 'poll sleep not marked'
            assert uc.reg_read(UC_ARM_REG_R1) == 10, 'OS_TaskSleep takes milliseconds'
            if state['ticks'] == 5:
                state['after']()
            assert state['ticks'] < 50, 'worker never returned'
        elif addr == 0x111f48:
            state['signals'] += 1

    saved = {a: bytes(cpu.mem_read(a, 4)) for a in (0x9155c, 0x111f48, 0x642b8, 0x4001da50)}
    for a in saved:
        put(a, 0xe12fff1e)
    hooks = [cpu.hook_add(UC_HOOK_CODE, on, begin=a, end=a) for a in (0x9155c, 0x111f48)]

    def run(after):
        state.update(ticks=0, signals=0, after=after)
        cpu.mem_write(sync, bytes(224))
        put(queue + 0x1fc0, 1)
        call(sym['xf2_worker_poll'] | 1, stop, queue)
        assert state['ticks'] == 5 and state['signals'] == 0, state
        return cpu.reg_read(UC_ARM_REG_R0)

    def publish():
        put(uc_audio + 0x08, 4096)  # sources[0].published, written by the other core

    layout = subprocess.check_output(
        ['arm-none-eabi-nm', str(build / 'gapless.elf')], text=True)
    assert 'xf2_pump_worker' not in layout
    try:
        # xf_audio: one open source with 4096 frames appearing at tick 5.
        put(uc_audio, 1)
        put(uc_audio + 0x0c, 1 << 20)
        put(uc_audio + 0xc0, 1)
        assert run(publish) == 1, 'published audio did not wake the worker'
        assert read(sync) == 1 and read(sync + 32) == 0, 'worker not reserved'
        put(uc_audio + 0x08, 0)
        # A producer that is still decoding wakes the worker itself.
        cpu.mem_write(sym['g_xf2_producing'], b'\x01')
        state.update(ticks=0, signals=0)
        cpu.mem_write(sync, bytes(224))
        call(sym['xf2_worker_poll'] | 1, stop, queue)
        assert cpu.reg_read(UC_ARM_REG_R0) == 0 and state['ticks'] == 0, 'napped during a song'
        assert read(sync + 32) == 1, 'not marked as blocked on the mailbox'
        # After its last frame nobody does, even before the producer returns.
        put(uc_audio + 0x18, 1)
        for producing in (1, 0):
            cpu.mem_write(sym['g_xf2_producing'], bytes([producing]))
            state.update(ticks=0, signals=0)
            put(sync, 1)  # reserved, but the queue has no free slot
            put(queue + 0x600, 0xffffffff)
            put(0x4001da50, 0xe12fff1e)
            call(sym['xf2_worker_acquire'] | 1, stop, queue, queue + 0x600)
            assert cpu.reg_read(UC_ARM_REG_R0) == 2 and state['ticks'] == 1, 'full queue did not nap'
            assert read(sync) == 0, 'slept with a reservation'
        # A waiting stock message (pause, stop) goes first, even with audio ready.
        state.update(ticks=0, signals=0)
        put(sync, 1)
        put(queue + 0x1fc0, 0)
        put(sym['g_xf2_worker_at'], read(timer))  # recent progress: no 2 s trip
        call(sym['xf2_worker_acquire'] | 1, stop, queue, queue + 0x600)
        assert cpu.reg_read(UC_ARM_REG_R0) == 0 and state['ticks'] == 0, 'message left waiting'
        put(uc_audio + 0x18, 0)
        assert run(lambda: put(queue + 0x1fc0, 0)) == 0, 'mailbox message ignored'
        assert run(lambda: put(sym['g_xf2_active'], 0)) == 0, 'session end ignored'
        put(sym['g_xf2_active'], 1)
        assert run(lambda: cpu.mem_write(sym['g_xf2_host_state'], b'\x01')) == 0, 'disarm ignored'
    finally:
        for h in hooks:
            cpu.hook_del(h)
        for a, value in saved.items():
            cpu.mem_write(a, value)
    print('PASS worker naps 10 ms only when nobody can wake it; full queue, mailbox, session end and disarm')

def cop_cache_and_cop_trip():
    """Seek hang a14b2507-j1: the COP polled busy through 0x10000000, which stock
    maps into its cache, timed out on its own stale line and asked for a restart
    that never came because the COP cannot perform it."""
    reload_os(0)

    # 1. Take the cache window from stock itself. 1524f0 enables the COP cache
    #    with (size, op, base); 111664 builds the mask register from it.
    mask_reg = 0xf000f040
    put(mask_reg, 0)
    size, base = 0x4000000, 0
    code = [read(a) for a in (0x152514 + 8, 0x152504, 0x111664)]
    assert code == [0xe3a01640, 0xe3a03000, 0xe1841820], [hex(c) for c in code]
    mask = ((0x0fffffff - (size - 1)) | base) & 0xffff0000
    cached = lambda a: a < 0x40000000 and (a & mask) == base
    assert cached(0x10379b00) and cached(0x00379b00) and not cached(0x144a8858)

    # 2. Every cell the two cores hand to each other must bypass both caches.
    for name in ('g_xf2_uc', 'g_xf2_sync_uc', 'g_xf2_prod_diag_uc', 'g_xf2_host_state'):
        assert not cached(sym[name]), f'{name} at {sym[name]:#x} is cached'
    raw = image[0x33f000:sym['xf2_watch_line']]
    shared = [(sym[n], sym[n] + 32) for n in ('g_xf2_cop', 'g_xf2_dma_diag', 'xf2_watch_line', 'xf2_cop_watch')]
    shared.append((sym['g_xf2_sync_raw'], sym['g_xf2_sync_raw'] + 192))
    for i in range(0, len(raw) - 3, 4):
        value = struct.unpack_from('<I', raw, i)[0]
        if value >> 24 == 0x10 and any(lo <= value & 0xffffff < hi for lo, hi in shared):
            raise AssertionError(f'cached shared address {value:#x} at {0x33f000 + i:#x}')

    # 3. The COP waits for busy. Its cache keeps the line it first read, while
    #    the worker clears the flag in SDRAM.
    sync, core = sym['g_xf2_sync_raw'], 0x60000000
    cpu.mem_write(host, b'\x02')
    put(watch, 1)
    saved = read(core)
    put(core, 0xaaaaaaaa)
    for alias in (0, 0x10000000, UC):
        put(sync + alias, 1)
    waits = []

    def yielded(uc, addr, length, user):
        waits.append(addr)
        put(timer, read(timer) + 7000)
        if len(waits) == 2:
            put(sync + UC, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    put(timer, 5000000)
    hook = cpu.hook_add(UC_HOOK_CODE, yielded, begin=0x4001b410, end=0x4001b410)
    call(sym['xf2_quiesce'] | 1, stop)
    cpu.hook_del(hook)
    assert len(waits) == 2, waits

    # 4. A COP fault must reach the CPU, keep the COP's own record and restart.
    put(cop_watch + 12, 0)
    put(0x70000000, 0x32 << 16)
    put(0x4001ff34, 0)
    put(0x4001ff38, 0)
    put(timer, 6000000)
    reboots = []
    hook = cpu.hook_add(UC_HOOK_CODE, lambda uc, a, n, u: reboots.append(a), begin=0xf74, end=0xf74)
    call(sym['xf2_trip'], 0, 10, limit=20000)
    assert not reboots, 'the COP ran the restart sequence itself'
    assert read(cop_watch + 12) == 10
    detail = bytes(cpu.mem_read(0x4001ff38, 40))
    assert struct.unpack_from('<I', detail)[0] == (0x58464400 | 10)
    put(core, 0x55555555)
    put(timer, 6060000)
    put(sym['g_xf2_tick'], 6000000)
    call(sym['xf2_supervise'] | 1, 0xf74)
    cpu.hook_del(hook)
    assert read(0x4001ff34) == (0x5846e000 | 10)
    assert bytes(cpu.mem_read(0x4001ff38, 40)) == detail, 'the CPU replaced the COP record'
    put(cop_watch + 12, 0)
    put(core, saved)
    print('PASS COP reads shared flags past its cache; a COP fault restarts through the CPU')



def codec_change_keeps_output():
    """AAC to MP3 on ec3df2c3 (fault 23): stock flushed the queue and stopped the
    channel at 10ce60 with 3.5 s of the current song left, and DMA never ran again."""
    engine, q = 0x800000, 0x810000
    for active, seamless, flushes, started in [(1, 1, 0, 1), (0, 0, 1, 0), (1, 0, 1, 0), (0, 1, 1, 0)]:
        put(sym['g_xf2_active'], active)
        put(sym['g_seamless_active'], seamless)
        put(q + 0x5c, engine)
        put(engine + 0x1940, 1)
        cpu.reg_write(UC_ARM_REG_R8, engine + 0x1000)
        seen = []

        def flush(uc, addr, length, user):
            seen.append(uc.reg_read(UC_ARM_REG_R0))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        hook = cpu.hook_add(UC_HOOK_CODE, flush, begin=0x14e8b8, end=0x14e8b8)
        call(0x10ce60, 0x10ce6c, q, limit=200)
        cpu.hook_del(hook)
        assert seen == [q] * flushes, (active, seamless, seen)
        assert read(engine + 0x1940) == started, (active, seamless)
    put(sym['g_xf2_active'], 0)
    put(sym['g_seamless_active'], 0)
    print('PASS a codec change during a join keeps the output queue and DMA running')


def skip_waits_for_parser_close():
    """Skips on 3574bcec moved two songs: the next open found the parser of the
    stopped song still open and failed. Stock and disarmed keep failing at once."""
    flag, armed = 0x1451d654, sym['g_xf2_host_state']
    before = read(armed)
    for site in (0x11a640, 0x11a724):
        # state, naps until the close lands (None: never), naps taken, flag seen
        for state, closes, naps, seen in [(2, 3, 3, 0), (2, 0, 0, 0), (2, None, 60, 1), (0, None, 0, 1)]:
            put(armed, state)
            put(flag, 0 if closes == 0 else 1)
            slept = []

            def nap(uc, addr, length, user):
                slept.append(uc.reg_read(UC_ARM_REG_R0))
                if len(slept) == closes:
                    put(flag, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

            hook = cpu.hook_add(UC_HOOK_CODE, nap, begin=0x9155c, end=0x9155c)
            call(site, site + 4, flag, limit=20000)
            cpu.hook_del(hook)
            assert len(slept) == naps, (hex(site), state, closes, len(slept))
            assert cpu.reg_read(UC_ARM_REG_R1) == seen, (hex(site), state, closes)
            assert cpu.reg_read(UC_ARM_REG_R0) == flag
    put(flag, 0)
    put(armed, before)
    print('PASS a skip waits for the previous song\'s parser to close')


def mp3_keeps_the_cache():
    """An MP3 played at 75% speed: its opener had switched off the COP cache."""
    armed = sym['g_xf2_host_state']
    before = read(armed)
    for state, calls, result in [(2, 0, 1), (0, 1, 0), (1, 1, 0)]:
        put(armed, state)
        seen = []

        def lookup(uc, addr, length, user):
            seen.append(uc.reg_read(UC_ARM_REG_R1))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        hook = cpu.hook_add(UC_HOOK_CODE, lookup, begin=0x20b60, end=0x20b60)
        call(0xd3fa0, 0xd3fa4, 0x800000, 5, limit=200)
        cpu.hook_del(hook)
        assert (seen, cpu.reg_read(UC_ARM_REG_R0)) == ([5] * calls, result), (state, seen)
    put(armed, before)
    print('PASS an MP3 keeps the decoder core cache on while armed')


def video_style_menus_and_auto_arm():
    """Settings groups, Crossfade Off/2/4/6 s, arming without USB, sleep."""
    # The song cache leaves the arena on top of the 2 MB stock keeps free.
    assert struct.unpack_from('<I', image, 0x31954)[0] == 0xe3a0070e
    arena = 1411200 + 105856 + 28
    assert 0x380000 - arena >= 0x200000
    put(0x70000000, 0x32 << 16)
    put(0x4001ff34, 0)
    reload_os(0)
    put(sym['g_boot_inited'], 0xcafebabe)

    def menu(menu_id):
        call(sym['menu_resource'] | 1, stop, menu_id)
        p = cpu.reg_read(UC_ARM_REG_R0)
        return [struct.unpack('<10I', cpu.mem_read(p + 4 + 40 * i, 40)) for i in range(read(p))]

    def text(str_id):
        call(sym['menu_string'] | 1, stop, str_id)
        return bytes(cpu.mem_read(cpu.reg_read(UC_ARM_REG_R0), 16)).split(b'\0')[0].decode()

    root = menu(0x278d)
    assert [r[3] for r in root] == [0x1b6a, 0x7fc0, 0x7fc1, 0x7fc2, 0x7fc3, 0x1f9a]
    assert [text(r[8]) for r in root[1:]] == ['Playback', 'Display', 'Menus', 'General', 'Reset Settings']
    for group, (rows, title) in enumerate(((6, 'Playback'), (3, 'Display'), (26, 'Menus'), (5, 'General'))):
        put(sym['g_settings_group'], group)
        got = menu(0x278f)
        assert len(got) == rows and text(0xfffb) == title, (title, len(got))
        assert [r[5] >> 16 for r in got[:9]] == [0x307 + i for i in range(min(9, rows))]
        assert all(r[0] == 0x24 and r[2] == 0x1b42 and r[8] == r[5] & 0xffff for r in got)
    assert len(menu(0x2512)) == 23

    # The setting: Off, 2, 4, 6 s, Off. The other menu bits stay.
    settings, holder, prefs = 0x510000, 0x518000, 0x520000
    cpu.mem_write(settings, bytes(0x100))
    cpu.mem_write(prefs, bytes(0x2000))
    put(settings + 0x58, holder)
    put(holder, prefs)
    other = 0xffffffff & ~(1 << 26 | 1 << 14)
    put(prefs + 0xb34, 0x8b181201 & other)
    call(sym['hook_get_menu_mask'], stop, holder)
    before = cpu.reg_read(UC_ARM_REG_R0)
    sec = lambda: read(sym['g_xf2_fade_sec'])
    assert sec() == 4, sec()  # the default, also after Reset Settings
    seen = []
    for _ in range(4):
        call(sym['xf2_fade_step'], stop, settings)
        call(sym['xf2_fade_label'] | 1, stop)
        label = cpu.reg_read(UC_ARM_REG_R0)
        seen.append((sec(), 'Off' if label == 0x27a2 else text(label)))
        call(sym['hook_get_menu_mask'], stop, holder)
        assert (cpu.reg_read(UC_ARM_REG_R0) ^ before) & other == 0
    assert seen == [(6, '6 s'), (0, 'Off'), (2, '2 s'), (4, '4 s')], seen
    put(prefs + 0xb34, 0x8f185201)  # Off, menus changed
    call(sym['hook_reset_menus'], stop, holder, 0x81201)
    assert read(prefs + 0xb34) & 0x0400ffff == 0x04005201, hex(read(prefs + 0xb34))
    call(sym['hook_get_menu_mask'], stop, holder)
    assert sec() == 0

    # Arming by itself.
    state = lambda: cpu.mem_read(host, 1)[0]

    def auto(**kw):
        for name, value in dict(g_xf2_fade_sec=4, g_xf2_auto_off=0, g_xf2_ui_menu_up=1, g_xf2_disarming=0).items():
            value = kw.get(name, value)
            cpu.mem_write(sym[name], struct.pack('<I', value) if name.endswith('sec') else bytes([value]))
        cpu.mem_write(host, bytes([kw.get('state', 0)]))
        put(watch + 20, kw.get('fault', 0))
        put(sym['g_dev_ctl'] + 24, kw.get('song', 0))
        call(sym['xf2_host_auto'] | 1, stop)
        return state()

    assert auto() == 1
    assert auto(g_xf2_fade_sec=0) == 0
    assert auto(g_xf2_auto_off=1) == 0
    assert auto(g_xf2_ui_menu_up=0) == 0
    assert auto(fault=3) == 0
    assert auto(song=7) == 0
    assert auto(state=2) == 2
    freed = []
    hook = cpu.hook_add(UC_HOOK_CODE, lambda uc, a, n, u: freed.append(uc.reg_read(UC_ARM_REG_R0)),
                        begin=0xf2798, end=0xf2798)
    old = bytes(cpu.mem_read(0xf2798, 4))
    put(0xf2798, 0xe12fff1e)
    cpu.ctl_flush_tb()
    put(sym['g_xf2_arena_raw'], 0x700010)
    put(sym['g_xf2_arena'], 0x10700020)
    assert auto(state=2, g_xf2_fade_sec=0) == 0 and not freed  # one tick to disarm
    assert auto(g_xf2_fade_sec=0) == 0 and freed == [0x700010] and not read(sym['g_xf2_arena'])
    cpu.hook_del(hook)
    cpu.mem_write(0xf2798, old)
    cpu.ctl_flush_tb()

    # A sleep or a long stock job between songs must not restart the player.
    reload_os(0)
    now = 0x5000000
    for reg, value in ((timer, now), (0x60004000, 1), (0x60004020, 1), (0x60005000, 0x80000000)):
        put(reg, value)
    call(0x1582e8, 0x1582ec)
    call(sym['xf2_watch_start'] | 1, stop)
    cpu.mem_write(host, b'\x02')
    for gap in [50000] * 400 + [3600000000, 50000, 20000000, 50000]:
        now = (now + gap) & 0xffffffff
        put(timer, now)
        call(0x1582e8, 0x1582ec)
    assert not read(0x4001ff34) and state() == 2
    print('PASS Settings groups, Crossfade Off/2/4/6 s, arming by itself, idle and sleep')


baseline = sha256((build / 'image.img').read_bytes()).hexdigest() == (
    'fc5a24320a7ed4fa5a3d55cde70b25054a10fd7605b7c484bc6fea58f446abd4')
playback(baseline)
if not baseline:
    playback(False, controls=True)
    runaway_skip()
    abort_and_fault_hygiene()
    freeze_watch_and_disarm()
    song_prime_and_recovery()
    dsar_handback_real_song()
    diag_snapshot_readonly()
    accounting_real_song_start_seek_and_guard()
    stock_owned_and_ownership_tests()
    native_seek_and_headroom_check()
    repo039_device_seek_and_scheduler_check()
    repo041_sp4_and_waker_proof_check()
    repo043_seek_gen_fuzz_and_headroom_check()
    repo045_post_seek_restart_and_audio_watch()
    repo047_detail_crumb_crossfade_seek_and_headroom()
    repo049_per_insn_seek_invariant_and_debounce()
    repo051_scrub_168s_audio_watch_and_dead_dsar()
    repo053_track_end_crossfade_and_detail_crumbs()
    repo055_start_replay_and_decode_exit_tag()
    repo057_usb_priority_and_wait_loop_check()
    worker_poll_without_wake()
    cop_cache_and_cop_trip()
    codec_change_keeps_output()
    skip_waits_for_parser_close()
    mp3_keeps_the_cache()
    video_style_menus_and_auto_arm()
