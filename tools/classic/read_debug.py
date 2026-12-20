import re
import argparse
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "firmware/classic/tools"))
from abdb_map import ABDB_HDR_ADDR, ABDB_OFF_L1_DESC, ABDB_L1_DESC_SIZE

REPO_ROOT = Path(__file__).resolve().parents[2]
CLASSIC_SERIAL = os.getenv("CLASSIC_SERIAL")
SYSFS = Path(os.getenv("IPOD_SYSFS", "local/no-sysfs"))


def device_lock_path(serial: str = CLASSIC_SERIAL) -> Path:
    """Per-device exclusive flock file keyed by Classic serial under local/locks."""
    if not serial or serial != CLASSIC_SERIAL:
        raise ValueError(f"REFUSED: lock serial {serial!r} != Classic 7G serial {CLASSIC_SERIAL!r}")
    return REPO_ROOT / "local/locks" / f"ipod-classic-{serial}.lock"


@contextlib.contextmanager
def acquire_device_lock(serial: str = CLASSIC_SERIAL, purpose: str = "device-op"):
    """Hold a non-blocking exclusive flock on the per-device lock for the entire operation."""
    lock_path = device_lock_path(serial)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lfd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lfd)
            raise RuntimeError(
                f"REFUSED: Classic 7G device lock busy ({lock_path}) — another tool is active ({purpose})!"
            )
        yield lock_path
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lfd)
        except OSError:
            pass
DISCONNECT_ERRNOS = {errno.ENODEV, errno.EIO, errno.ESHUTDOWN, errno.ENOENT}
SG_IO = 0x2285
SG_DXFER_NONE = -1
SG_DXFER_FROM_DEV = -3

HDR_ADDR = ABDB_HDR_ADDR
LOG_ADDR = 0x0BF00100
FB0_ADDR = 0x0BF10100
FB1_ADDR = 0x0BF35900
FB_SIZE = 320 * 240 * 2  # 153,600 bytes (RGB565)
CHUNK_SIZE = 4096
INPUT_ACTIONS = {
    "menu-reset": 5,
    "select": 6,
    "right": 7,
    "left": 8,
    "play": 9,
    "menu": 10,
    "wheel-lift": 11,
    "select-hold": 12,
}

REPO_ROOT = Path(__file__).resolve().parents[2]


class SgIoHdr(ctypes.Structure):
    _fields_ = [
        ("interface_id", ctypes.c_int),
        ("dxfer_direction", ctypes.c_int),
        ("cmd_len", ctypes.c_ubyte),
        ("mx_sb_len", ctypes.c_ubyte),
        ("iovec_count", ctypes.c_ushort),
        ("dxfer_len", ctypes.c_uint),
        ("dxferp", ctypes.c_void_p),
        ("cmdp", ctypes.c_void_p),
        ("sbp", ctypes.c_void_p),
        ("timeout", ctypes.c_uint),
        ("flags", ctypes.c_uint),
        ("pack_id", ctypes.c_int),
        ("usr_ptr", ctypes.c_void_p),
        ("status", ctypes.c_ubyte),
        ("masked_status", ctypes.c_ubyte),
        ("msg_status", ctypes.c_ubyte),
        ("sb_len_wr", ctypes.c_ubyte),
        ("host_status", ctypes.c_ushort),
        ("driver_status", ctypes.c_ushort),
        ("resid", ctypes.c_int),
        ("duration", ctypes.c_uint),
        ("info", ctypes.c_uint),
    ]


def _verify_sysfs_usb_ancestry(
    start_dir: Path,
    label: str,
    serial: str = CLASSIC_SERIAL,
) -> dict:
    """Walk sysfs ancestors from start_dir and require USB 05ac:1261 + exact Classic serial."""
    cur = start_dir
    for _ in range(12):
        vid_p = cur / "idVendor"
        pid_p = cur / "idProduct"
        if vid_p.is_file() and pid_p.is_file():
            vid = vid_p.read_text().strip().lower()
            pid = pid_p.read_text().strip().lower()
            if (vid, pid) != ("05ac", "1261"):
                raise RuntimeError(
                    f"REFUSED: {label} has USB VID:PID {vid}:{pid} (expected 05ac:1261 Classic 7G)!"
                )
            ser_p = cur / "serial"
            if not ser_p.is_file():
                raise RuntimeError(
                    f"REFUSED: {label} sysfs USB node {cur} has no serial attribute; failing closed!"
                )
            dev_ser = ser_p.read_text().strip()
            if dev_ser != serial:
                raise RuntimeError(
                    f"REFUSED: {label} USB serial {dev_ser!r} != Classic 7G serial {serial!r}!"
                )
            busnum = (cur / "busnum").read_text().strip() if (cur / "busnum").is_file() else ""
            devpath = (cur / "devpath").read_text().strip() if (cur / "devpath").is_file() else ""
            return {"vid": vid, "pid": pid, "serial": serial, "busnum": busnum, "devpath": devpath, "usb_dir": str(cur)}
        if cur.parent == cur:
            break
        cur = cur.parent
    raise RuntimeError(f"REFUSED: could not verify USB VID:PID for {label} in sysfs; failing closed!")


def _verify_classic_usb_vid_pid(blk_name: str, sys_block_root: Path = (SYSFS / "block")) -> dict:
    """Verify via sysfs (fail-closed) that blk_name belongs to USB 05ac:1261 (never Video 1209 or Mini 1205)."""
    sys_blk = sys_block_root / blk_name / "device"
    if not sys_blk.exists():
        raise RuntimeError(f"REFUSED: sysfs device path missing for {blk_name} ({sys_blk}); failing closed!")
    return _verify_sysfs_usb_ancestry(sys_blk.resolve(), f"{blk_name}", serial=CLASSIC_SERIAL)


def verify_block_dev_usb_ancestry(
    dev_path: str,
    serial: str = CLASSIC_SERIAL,
    sys_block_root: Path = (SYSFS / "block"),
) -> dict:
    """Validate that a block device or partition (e.g. sdz1) belongs to Classic 7G (05ac:1261 + serial)."""
    if not serial or serial != CLASSIC_SERIAL:
        raise ValueError(f"REFUSED: target serial {serial!r} != Classic 7G serial {CLASSIC_SERIAL!r}")
    name = Path(dev_path).name
    candidates = [name]
    base = name.rstrip("0123456789")
    if base and base != name:
        candidates.append(base)
    if base.endswith("p") and len(base) > 1:
        candidates.append(base[:-1])
    for blk in candidates:
        dev_link = sys_block_root / blk / "device"
        if dev_link.exists():
            return _verify_sysfs_usb_ancestry(dev_link.resolve(), dev_path, serial=serial)
    raise RuntimeError(f"REFUSED: could not locate sysfs block ancestry for {dev_path} under {sys_block_root}")


def scsi_vendor_in(fd: int, cdb: bytes, resp_len: int, label: str) -> bytes:
    cdb_buf = ctypes.create_string_buffer(cdb, len(cdb))
    data_buf = ctypes.create_string_buffer(resp_len)
    sense_buf = ctypes.create_string_buffer(32)

    hdr = SgIoHdr()
    hdr.interface_id = ord("S")
    hdr.dxfer_direction = SG_DXFER_FROM_DEV
    hdr.cmd_len = len(cdb)
    hdr.mx_sb_len = 32
    hdr.dxfer_len = resp_len
    hdr.dxferp = ctypes.addressof(data_buf)
    hdr.cmdp = ctypes.addressof(cdb_buf)
    hdr.sbp = ctypes.addressof(sense_buf)
    hdr.timeout = 5000

    fcntl.ioctl(fd, SG_IO, hdr)
    if hdr.status != 0 or hdr.host_status != 0 or hdr.driver_status != 0 or hdr.resid:
        raise RuntimeError(
            f"{label} failed: status={hdr.status} host={hdr.host_status} "
            f"driver={hdr.driver_status} resid={hdr.resid}"
        )
    return data_buf.raw[:resp_len]

def scsi_inquiry(fd: int) -> tuple[str, str]:
    """Send standard 6-byte SCSI INQUIRY on the open fd and return (vendor, product)."""
    cdb = bytes([0x12, 0x00, 0x00, 0x00, 0x24, 0x00])
    resp = scsi_vendor_in(fd, cdb, 36, "SCSI_INQUIRY")
    vendor = resp[8:16].decode("ascii", errors="replace").strip()
    product = resp[16:32].decode("ascii", errors="replace").strip()
    return vendor, product


def verify_open_sg_fd(
    fd: int,
    serial: str = CLASSIC_SERIAL,
    sys_char_root: Path = (SYSFS / "dev/char"),
) -> dict:
    """Bind Classic 7G USB VID/PID/serial + SCSI INQUIRY directly to the opened fd
    via fstat(fd) major:minor before any vendor command is sent.
    INQUIRY strings ('Apple   ', 'iPod            ') verified in dumps/osos_decrypted.bin @ 0xFD19C."""
    if not serial or serial != CLASSIC_SERIAL:
        raise ValueError(f"REFUSED: target serial {serial!r} != Classic 7G serial {CLASSIC_SERIAL!r}")
    st = os.fstat(fd)
    major = os.major(st.st_rdev)
    minor = os.minor(st.st_rdev)
    dev_link = sys_char_root / f"{major}:{minor}" / "device"
    if not dev_link.exists():
        raise RuntimeError(
            f"REFUSED: open fd ({major}:{minor}) has no sysfs char device {dev_link}; failing closed!"
        )
    info = _verify_sysfs_usb_ancestry(dev_link.resolve(), f"fd({major}:{minor})", serial=serial)
    vendor, product = scsi_inquiry(fd)
    if vendor != "Apple" or not product.startswith("iPod"):
        raise RuntimeError(
            f"REFUSED: open fd ({major}:{minor}) SCSI INQUIRY mismatch: vendor={vendor!r} product={product!r} (expected Apple iPod)!"
        )
    info["vendor"] = vendor
    info["product"] = product
    return info


@contextlib.contextmanager
def open_classic_locked(
    purpose: str = "device-op",
    flags: int = os.O_RDWR,
    expected_dev: str | None = None,
    serial: str = CLASSIC_SERIAL,
):
    """Acquire exclusive per-device flock, find Classic 7G sgN, open fd, and verify open fd identity."""
    with acquire_device_lock(serial, purpose):
        sg_dev = find_classic_dev(serial=serial)
        if expected_dev and os.path.realpath(expected_dev) != os.path.realpath(sg_dev):
            raise RuntimeError(
                f"REFUSED: --dev {expected_dev} does not match verified Classic 7G {sg_dev} (serial {serial}, 05ac:1261)!"
            )
        fd = os.open(sg_dev, flags)
        try:
            dev_info = verify_open_sg_fd(fd, serial=serial)
            yield fd, sg_dev, dev_info
        finally:
            os.close(fd)


def find_classic_dev(
    serial: str = CLASSIC_SERIAL,
    sys_block_root: Path = (SYSFS / "block"),
    sys_sg_root: Path = (SYSFS / "class/scsi_generic"),
) -> str:
    if not serial or serial != CLASSIC_SERIAL:
        raise ValueError(f"REFUSED: target serial {serial!r} != Classic 7G serial {CLASSIC_SERIAL!r}")
    out = subprocess.check_output(["lsblk", "-dnpo", "NAME,SERIAL"], text=True)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].strip() == serial:
            blk_name = Path(parts[0].strip()).name
            _verify_classic_usb_vid_pid(blk_name, sys_block_root=sys_block_root)
            for sg_dir in sorted(sys_sg_root.glob("sg*")):
                if (sg_dir / "device" / "block" / blk_name).exists():
                    return str(Path(os.environ["IPOD_DEV_ROOT"]) / sg_dir.name)
            raise RuntimeError(f"REFUSED: no sgN node found for Classic block device {blk_name} (refusing sdX fallback)")
    raise RuntimeError(f"iPod Classic 7G (serial {serial}) not found via lsblk")


def get_play_state_strict(fd: int) -> int:
    """Fail-closed audio play_state check via READ_DEBUG (F7 52). Raises RuntimeError on bad/corrupt pointers."""
    player = struct.unpack("<I", scsi_read_mem(fd, 0x089CA7CC, 4))[0]
    if player == 0:
        return 0
    if not (0x08000000 <= player < 0x0C000000) or (player & 3):
        raise RuntimeError(f"REFUSED: corrupt/out-of-range g_audio_player pointer 0x{player:08X}")
    ctx = struct.unpack("<I", scsi_read_mem(fd, player + 0x64, 4))[0]
    if ctx == 0:
        return 0
    if not (0x08000000 <= ctx < 0x0C000000) or (ctx & 3):
        raise RuntimeError(f"REFUSED: corrupt/out-of-range audio ctx pointer 0x{ctx:08X}")
    state = struct.unpack("<I", scsi_read_mem(fd, ctx + 0x188, 4))[0] & 0xFFFF
    if state not in (0, 1, 2):
        raise RuntimeError(f"REFUSED: unexpected play_state value {state} (expected 0, 1, or 2)")
    return state


def _is_mapped_read_range(addr: int, length: int) -> bool:
    if length <= 0 or addr < 0:
        return False
    end = addr + length
    if 0x08000000 <= addr and end <= 0x0C000000:
        return True
    if 0x22000000 <= addr and end <= 0x22040000:
        return True
    return False


def scsi_read_chunk(fd: int, addr: int, length: int) -> bytes:
    if not _is_mapped_read_range(addr, length):
        raise ValueError(f"Refusing unmapped READ_DEBUG range: 0x{addr:08X}..0x{addr + length:08X}")
    assert 1 <= length <= CHUNK_SIZE
    cdb = struct.pack(">BBIH", 0xF7, 0x52, addr, length) + b"\x00\x00"
    cdb_buf = ctypes.create_string_buffer(cdb, len(cdb))
    data_buf = ctypes.create_string_buffer(length)
    sense_buf = ctypes.create_string_buffer(32)

    hdr = SgIoHdr()
    hdr.interface_id = ord("S")
    hdr.dxfer_direction = SG_DXFER_FROM_DEV
    hdr.cmd_len = len(cdb)
    hdr.mx_sb_len = 32
    hdr.dxfer_len = length
    hdr.dxferp = ctypes.addressof(data_buf)
    hdr.cmdp = ctypes.addressof(cdb_buf)
    hdr.sbp = ctypes.addressof(sense_buf)
    hdr.timeout = 5000

    fcntl.ioctl(fd, SG_IO, hdr)
    if hdr.status != 0 or hdr.host_status != 0 or hdr.driver_status != 0:
        raise RuntimeError(
            f"READ_DEBUG failed @ 0x{addr:08X} len={length}: "
            f"status={hdr.status} host={hdr.host_status} driver={hdr.driver_status}"
        )
    if hdr.resid != 0:
        raise RuntimeError(
            f"READ_DEBUG short read @ 0x{addr:08X} len={length}: resid={hdr.resid} (expected 0)"
        )
    return data_buf.raw[:length]


def scsi_read_mem(fd: int, addr: int, total_len: int) -> bytes:
    out = bytearray()
    off = 0
    while off < total_len:
        n = min(CHUNK_SIZE, total_len - off)
        out.extend(scsi_read_chunk(fd, addr + off, n))
        off += n
    return bytes(out)


def scsi_ctrl(fd: int, action: int) -> None:
    cdb = struct.pack(">BBB", 0xF7, 0x53, action) + b"\x00\x00\x00\x00\x00\x00\x00"
    cdb_buf = ctypes.create_string_buffer(cdb, len(cdb))
    data_buf = ctypes.create_string_buffer(4)
    sense_buf = ctypes.create_string_buffer(32)

    hdr = SgIoHdr()
    hdr.interface_id = ord("S")
    hdr.dxfer_direction = SG_DXFER_FROM_DEV
    hdr.cmd_len = len(cdb)
    hdr.mx_sb_len = 32
    hdr.dxfer_len = 4
    hdr.dxferp = ctypes.addressof(data_buf)
    hdr.cmdp = ctypes.addressof(cdb_buf)
    hdr.sbp = ctypes.addressof(sense_buf)
    hdr.timeout = 5000

    fcntl.ioctl(fd, SG_IO, hdr)
    if hdr.status != 0 or hdr.host_status != 0 or hdr.driver_status != 0:
        raise RuntimeError(
            f"CTRL_DEBUG({action}) failed: status={hdr.status} host={hdr.host_status} driver={hdr.driver_status}"
        )
    if action >= 5 and (hdr.resid or data_buf.raw != b"IACK"):
        raise RuntimeError("Input command rejected or unsupported by the loaded image")


def parse_header(raw: bytes) -> dict:
    fields = struct.unpack_from("<16I", raw, 0)
    magic, write_idx, frame_seq, live_fb, fb_caps, script_state, cap_req, _r1c, last_dvfs, script_ticks = fields[:10]
    ab_mode = fields[13]  # header + 0x34: 0=stock, 1=snappy
    return {
        "magic": magic,
        "magic_ok": magic == 0x42444241,
        "write_idx": write_idx,
        "frame_seq": frame_seq,
        "live_fb": live_fb,
        "fb_capture_count": fb_caps,
        "script_state": script_state,
        "capture_req": cap_req,
        "last_dvfs": last_dvfs,
        "script_ticks": script_ticks,
        "pending_input": fields[14],
        "ab_mode": "snappy" if ab_mode == 1 else "stock",
    }


def save_fb_png(raw: bytes, png_path: Path, keep_raw: bool = False) -> None:
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from fb_to_png import bgra8888_to_png, rgb565_to_png

    if keep_raw:
        png_path.with_suffix(".raw").write_bytes(raw)
    png = bgra8888_to_png(raw) if len(raw) >= 320 * 240 * 4 else rgb565_to_png(raw)
    png_path.write_bytes(png)
    print(f"Wrote {png_path} ({len(png):,} bytes)")




def main():
    parser = argparse.ArgumentParser(description="Classic state, input and live framebuffer")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--input", choices=INPUT_ACTIONS)
    action.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    with open_classic_locked() as (fd, _, _):
        header = parse_header(scsi_read_mem(fd, HDR_ADDR, 64))
        if not header["magic_ok"]:
            raise RuntimeError("Missing debug header")
        print(header, "play state", get_play_state_strict(fd))
        if args.input:
            scsi_ctrl(fd, INPUT_ACTIONS[args.input])
        if args.screenshot:
            pixels = scsi_read_mem(fd, header["live_fb"], 320 * 240 * 4)
            desc = scsi_read_mem(fd, HDR_ADDR + ABDB_OFF_L1_DESC, ABDB_L1_DESC_SIZE)
            address, size, stride, position = struct.unpack_from("<4I", desc)
            width, height = size >> 16, size & 65535
            x, y = position >> 16, position & 65535
            if (0x08000000 <= address < 0x0C000000 and width and height
                    and x + width <= 320 and y + height <= 240
                    and width * 2 <= stride * 4 <= 1280):
                from fb_to_png import composite_bgra_over_rgb565_to_png
                layer = scsi_read_mem(fd, address, stride * 4 * height)
                args.screenshot.write_bytes(composite_bgra_over_rgb565_to_png(
                    pixels, layer, width, height, x, y, stride * 4))
            else:
                save_fb_png(pixels, args.screenshot)


if __name__ == "__main__":
    main()
