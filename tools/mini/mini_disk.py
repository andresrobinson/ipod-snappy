"""Serial-pinned normal reboot/mount/eject path; never operates on another iPod."""
import hashlib
import re
import subprocess
import time
from pathlib import Path
import ipod_ctl as c

SERIAL = c.MINI_SERIAL

def disk_mode():
    u = Path(c.find_mini_usb_dir())
    if (u/'serial').read_text().strip() != SERIAL:
        raise RuntimeError('Wrong Mini serial')
    try:
        st = c.read_state(c.find_mini_sg())
    except RuntimeError:
        st = {}
    if st.get('screen_id') != 0x3382:
        try:
            c.sg_exec(c.find_mini_sg(), bytes([0xf7,0x42,0x52,0x45,0x42,0x54,0,0,0,0]))
        except RuntimeError as exc:
            if 'host=7' not in str(exc):
                raise  # reboot can disconnect before SG_IO completes
    for _ in range(100):
        try:
            b = c.find_mini_blk()
        except RuntimeError:
            time.sleep(.5)
            continue
        if Path(b+'2').exists():
            time.sleep(2)
            return b
        time.sleep(.5)
    raise RuntimeError('Disk Mode timeout')

def mount(b, writable=False):
    if b != c.find_mini_blk():
        raise RuntimeError('Mini block device changed')
    mounted = subprocess.run(['findmnt','-nr','-S',b+'2'], capture_output=True, timeout=5)
    if mounted.returncode == 0:
        subprocess.run(['udisksctl','unmount','-b',b+'2'], check=True, timeout=15)
    subprocess.run(['udisksctl','mount','-b',b+'2','-o','rw' if writable else 'ro'], check=True, timeout=15)
    raw = subprocess.check_output(['findmnt','--raw','-nr','-o','TARGET','-S',b+'2'],text=True, timeout=5).strip()
    return Path(re.sub(r'\\x([0-9a-fA-F]{2})',lambda m:chr(int(m[1],16)),raw))

def eject(b):
    subprocess.run(['udisksctl','unmount','-b',b+'2'], check=True, timeout=15)
    c.sg_exec(c.find_mini_sg(),bytes([0x1e,0,0,0,0,0]))
    c.sg_exec(c.find_mini_sg(),bytes([0x1b,0,0,0,2,0]))
    for _ in range(100):
        try:
            st = c.read_state(c.find_mini_sg())
            if st['screen_id'] not in (0,0x3382):
                return st
        except (RuntimeError, FileNotFoundError):
            pass
        time.sleep(.5)
    raise RuntimeError('UI timeout')
