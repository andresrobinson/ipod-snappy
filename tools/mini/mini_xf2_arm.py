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


DETAIL_TAG = 0x58464400  # "XFD\0"
CHECK_NAMES = {
    1: "active_gt_2",
    2: "a_consumed_gt_published",
    3: "a_published_gt_end",
    4: "b_consumed_gt_published",
    5: "b_published_gt_end",
    6: "used_gt_cap",
}
SITE_NAMES = {
    1: "supervise_irq",
    2: "worker_ready",
    3: "worker_process",
    4: "decode_pre_publish",
    5: "decode_post_publish",
}


def signed_age(now: int, at: int) -> int:
    """Age in us. Negative when the stamp was written after the clock read."""
    return ((now - at + 0x80000000) & 0xFFFFFFFF) - 0x80000000


def decode_cores(bits: int) -> dict[str, str]:
    """Which core each task has run on since boot."""
    names = {0: "none", 1: "cpu", 2: "cop", 3: "both"}
    tasks = ("decode", "worker", "ui", "usb", "supervisor")
    return {task: names[(bits >> (2 * n)) & 3] for n, task in enumerate(tasks)}


def decode_fault_detail(words: tuple[int, ...]) -> dict | None:
    if len(words) < 10 or (words[0] & 0xFFFFFF00) != DETAIL_TAG:
        return None
    cause = words[0] & 0xFF
    info = words[1]
    if cause == 0x1A:
        cid = info & 0xFF
        site = (info >> 8) & 0xFF
        side_bits = (info >> 16) & 0xFF
        stage = (info >> 24) & 0xFF
        fail_side = side_bits & 3
        return {
            "cause": cause,
            "check_id": cid,
            "check_name": CHECK_NAMES.get(cid, f"unknown_{cid}"),
            "site": site,
            "site_name": SITE_NAMES.get(site, f"unknown_{site}"),
            "side": "B" if fail_side == 1 else ("both" if fail_side == 2 else "A"),
            "active": (side_bits >> 2) & 3,
            "reader_slot": (side_bits >> 4) & 1,
            "writer_slot": (side_bits >> 5) & 1,
            "eligible": (side_bits >> 6) & 1,
            "decided": (side_bits >> 7) & 1,
            "stage": stage,
            "timestamp_us": words[2],
            "published": words[3],
            "consumed": words[4],
            "used": words[5],
            "gen1": words[6],
            "gen2": words[7],
            "end": words[8],
            "writer": words[9] & 0xFFFF,
            "reader": (words[9] >> 16) & 0xFFFF,
        }
    if cause == 0x19:
        return {"cause": cause, "kind": {1: "undefined", 3: "prefetch", 4: "data"}.get(info, info),
                "abort_lr": words[2], "task_lr": words[3], "r0": words[4], "r4": words[5],
                "stack_code": [hex(w) for w in words[6:10] if w]}
    if cause == 0x17:
        flags = words[8]
        return {
            "cause": cause,
            "native": info & 1,
            "eng_2994": (info >> 8) & 0xFF,
            "stage": (info >> 24) & 0xFF,
            "timestamp_us": words[2],
            "retire_count": words[3],
            "stalled_position": words[4],
            "last_retire_us": words[5],
            "audio_since_us": words[6],
            "dma_commits": words[7],
            "dma_started": flags & 1,
            "dma_paused": (flags >> 1) & 1,
            "busy": (flags >> 2) & 1,
            "sleeping": (flags >> 3) & 1,
            "polling": (flags >> 4) & 1,
            "pool_wait": (flags >> 5) & 1,
            "active": (flags >> 6) & 1,
            "stock_track": (flags >> 7) & 1,
            "ui_pos": words[9],
        }
    path = info & 0x7F
    stage = (info >> 8) & 0xFF
    open_step = (info >> 16) & 0xF
    spin_loop_id = (info >> 20) & 0xF
    flags = (info >> 24) & 0xFF
    wr = words[7]
    path_names = {
        0x11: {1: "dead_producer_dsar", 2: "disarm_timeout"},
        0x07: {1: "worker_acquire", 2: "supervise"},
        0x02: {1: "stock_loop", 2: "native_supervise"},
    }
    spin_names = {
        0: "none",
        1: "worker_acquire",
        2: "quiesce",
        3: "cancel_flush",
        4: "format_wait",
        5: "gain_wait",
        6: "source_wait",
        7: "decode_flight",
        8: "decode_idle",
        9: "decode_tail",
        10: "drain",
        11: "usb_pace",
        12: "worker_poll",
    }
    out_det = {
        "cause": cause,
        "path": path,
        "path_name": path_names.get(cause, {}).get(path, f"path_{path}"),
        "stage": stage,
        "open_step": open_step,
        "spin_loop_id": spin_loop_id,
        "spin_loop_name": spin_names.get(spin_loop_id, f"loop_{spin_loop_id}"),
        "eligible": flags & 1,
        "decided": (flags >> 1) & 1,
        "fading": (flags >> 2) & 1,
        "eof": (flags >> 3) & 1,
        "active": (flags >> 4) & 1,
        "producing": (flags >> 5) & 1,
        "busy": (flags >> 6) & 1,
        "pool_wait": (flags >> 7) & 1,
        "timestamp_us": words[2],
        "used": words[3],
        "usb_busy": (info >> 7) & 1,
        "usb_send_at": words[4],
        "ui_at": words[5],
        "usb_at": words[6],
        "usb_age_us": signed_age(words[2], words[6]),
        "ui_age_us": signed_age(words[2], words[5]),
        "decode_age_us": signed_age(words[2], words[9]),
        "writer": wr & 0xFF,
        "reader": (wr >> 8) & 0xFF,
        "cores": decode_cores(wr >> 16),
        "dma_commits": words[8],
        "decode_at": words[9],
    }
    if cause == 0x04:
        # The reply was started but never finished only if send_at >= usb_at.
        started = signed_age(words[4], words[6]) >= 0
        out_det["usb_phase"] = "diag_send" if started else "before_diag_send"
    return out_det


def read_status(sg: str, *, timeout_ms=5000) -> dict:
    raw = c.sg_exec(sg, vendor42(b"XF2S"), rx_len=88, timeout_ms=timeout_ms)
    if len(raw) < 48:
        raise RuntimeError(f"truncated status ({len(raw)} bytes, expected 48 or 88)")
    magic, flags = struct.unpack_from("<2I", raw)
    if magic != MAGIC:
        raise RuntimeError(f"bad magic 0x{magic:08x} (XFADE2 host-arm build?)")
    block_max, block_over20 = struct.unpack_from("<2I", raw, 8)
    cov = struct.unpack_from("<8I", raw, 16)
    fault = (cov[7] >> 1) & 31 if cov[7] & 128 else 0
    prev_boot_fault = fault if (cov[7] & 192) == 128 else 0
    detail = decode_fault_detail(struct.unpack_from("<10I", raw, 48)) if len(raw) >= 88 else None
    out = {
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
    if detail is not None:
        out["fault_detail"] = detail
    return out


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
