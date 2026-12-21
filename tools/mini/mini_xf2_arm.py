#!/usr/bin/env python3
"""USB host arm/disarm/status for XFADE2 test images (vendor SCSI F7 42)."""
import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ipod_ctl as c  # noqa: E402

SERIAL = c.MINI_SERIAL
MAGIC = 0x58463248  # XF2H


def find_sg() -> str:
    u = c.find_mini_usb_dir()
    if not u:
        raise RuntimeError("iPod Mini 2G (05ac:1205) not found")
    ser = Path(u) / "serial"
    if ser.exists() and ser.read_text().strip() != SERIAL:
        raise RuntimeError("Wrong Mini serial (expected pinned test unit)")
    return c.find_mini_sg()


def vendor42(tag: bytes) -> bytes:
    if len(tag) != 4:
        raise ValueError("tag must be 4 ASCII bytes")
    return bytes([0xF7, 0x42]) + tag + bytes(4)


def read_status(sg: str, *, timeout_ms=5000) -> dict:
    raw = c.sg_exec(sg, vendor42(b"XF2S"), rx_len=48, timeout_ms=timeout_ms)
    if len(raw) < 48:
        raise RuntimeError(f"truncated status ({len(raw)} bytes, expected 48)")
    magic, flags = struct.unpack_from("<2I", raw)
    if magic != MAGIC:
        raise RuntimeError(f"bad magic 0x{magic:08x} (XFADE2 host-arm build?)")
    block_max, block_over20 = struct.unpack_from("<2I", raw, 8)
    cov = struct.unpack_from("<8I", raw, 16)
    fault = (cov[7] >> 1) & 31 if cov[7] & 128 else 0
    prev_boot_fault = fault if (cov[7] & 192) == 128 else 0
    return {
        "armed": flags & 1,
        "ui_menu_up": (flags >> 8) & 1,
        "arm_req": (flags >> 16) & 1,
        "scsi_code": (flags >> 24) & 0xFF,
        "slide_2512": (flags >> 1) & 127,
        "ui_schedules": (flags >> 9) & 127,
        "ui_polls": (flags >> 17) & 127,
        "block_max_usec": block_max,
        "block_over20": block_over20,
        "cov_seen": cov[0],
        "cov_faded": cov[1],
        "cov_gapless_album": cov[2],
        "cov_short_lt_500ms": cov[3],
        "cov_format": cov[4],
        "cov_other": cov[5],
        "cov_fault": cov[6],
        "cov_other_reason": cov[7] & 1,
        "arm_received": (cov[7] >> 8) & 255,
        "arm_deferred": (cov[7] >> 16) & 255,
        "arm_completed": cov[7] >> 24,
        "last_arm_stage": 0 if fault else (cov[7] >> 4) & 7,
        "last_play_stage": 0 if fault else (cov[7] >> 1) & 7,
        "last_fault": fault,
        "prev_boot_fault": prev_boot_fault,
    }


def clear_fault(sg: str, *, timeout_ms=5000) -> None:
    c.sg_exec(sg, vendor42(b"CLRF"), timeout_ms=timeout_ms)


def main() -> int:
    ap = argparse.ArgumentParser(description="XFADE2 USB host arm (F7 42 ARME / DSAR / XF2S / CLRF)")
    ap.add_argument("command", choices=["arm", "disarm", "status", "clear-fault"])
    ap.add_argument("--dev", default="auto", help="sg device or auto")
    args = ap.parse_args()
    sg = find_sg()
    if args.dev not in ("auto", sg):
        ap.error("Device identity mismatch")
    if args.command == "arm":
        c.sg_exec(sg, vendor42(b"ARME"))
        print("arm request sent (UI must be on Main Menu; poll status)")
    elif args.command == "disarm":
        c.sg_exec(sg, vendor42(b"DSAR"))
        print("disarm requested (poll status until armed clears)")
    elif args.command == "clear-fault":
        clear_fault(sg)
        print("fault cleared")
    else:
        print(read_status(sg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
