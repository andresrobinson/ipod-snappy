#!/usr/bin/env python3
"""Read-only diagnostic snapshot reader for XFADE2 test images (vendor SCSI F7 42 XF2D)."""
import argparse
import json
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ipod_ctl as c  # noqa: E402

SERIAL = c.MINI_SERIAL
MAGIC = 0x58463244  # "XF2D"
VERSION = 8
DIAG_WORDS = 115
DIAG_SIZE = DIAG_WORDS * 4
PLAY_TAG = 0x58465000
FAULT_TAG = 0x5846E000
STAGE_RING_LEN = 16
OWNER_NAMES = {0: "none", 1: "native", 2: "stock"}
DECODE_EXIT_TAG_NAMES = {
    0: "none",
    1: "enter",
    2: "capture_fail",
    3: "fallback_fail",
    4: "declined",
    5: "source_wait",
    6: "codec_decode",
    7: "cop_yield",
    8: "poll_cmd",
    9: "idle_yield",
    10: "seek_restart",
    11: "eof_seamless",
    12: "eof_tail",
    13: "stopped",
    14: "handback",
    15: "returned",
}
WAIT_REASON_NAMES = {
    0: "none",
    1: "cop_flight",
    2: "arena_full",
    3: "paused",
    4: "source_wait",
    5: "tail_drain",
    6: "idle_other",
    7: "pool",
    8: "usb_pace",
}
SPIN_LOOP_NAMES = {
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
DECLINE_NAMES = {
    0: "none",
    1: "disarmed",
    2: "stock_track",
    3: "policy_off",
    4: "ring_unflushed",
    5: "no_entry",
    6: "no_scratch",
    7: "bad_packet",
    8: "unsupported_codec",
    9: "bad_channels",
    10: "bad_bits",
    11: "bad_rate",
    12: "no_pcmq_worker",
    13: "handback",
}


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


def decode_diag(raw: bytes) -> dict:
    """Decode a 460-byte F7 42 XF2D v8 snapshot into a structured dict."""
    if len(raw) < DIAG_SIZE:
        raise RuntimeError(f"truncated XF2D snapshot ({len(raw)} bytes, expected {DIAG_SIZE})")
    w = struct.unpack_from(f"<{DIAG_WORDS}I", raw)
    magic, version, size, now_us = w[0], w[1], w[2], w[3]
    if magic != MAGIC:
        raise RuntimeError(f"bad XF2D magic 0x{magic:08x} (expected 0x{MAGIC:08x})")
    if version != VERSION:
        raise RuntimeError(f"unsupported XF2D version {version} (expected {VERSION})")
    if size != DIAG_SIZE:
        raise RuntimeError(f"unexpected XF2D size {size} (expected {DIAG_SIZE})")

    xf_flags = w[10]
    error_codes = w[33]
    prod_flags = w[34]
    last_play_raw = w[56]
    stage_total = w[57]

    ring_raw = [
        {"stage": w[58 + 2 * i], "usec": w[58 + 2 * i + 1]}
        for i in range(STAGE_RING_LEN)
    ]
    count = min(stage_total, STAGE_RING_LEN)
    start_idx = (stage_total - count) & (STAGE_RING_LEN - 1) if count else 0
    stage_ring = [ring_raw[(start_idx + i) & (STAGE_RING_LEN - 1)] for i in range(count)]

    last_play_stage = (last_play_raw ^ PLAY_TAG) if (last_play_raw ^ PLAY_TAG) <= 7 else 0
    last_play_fault = (
        (last_play_raw ^ FAULT_TAG) if 1 <= (last_play_raw ^ FAULT_TAG) <= 27 else 0
    )
    owner_word = w[100]
    track_owner = owner_word & 0xFF
    decline_reason = (owner_word >> 8) & 0xFF
    wait_reason = w[105]

    return {
        "magic": "XF2D",
        "version": version,
        "size": size,
        "now_us": now_us,
        # PCM queue (XF2 arena + stock PCMQ pool)
        "xf_writer": w[4],
        "xf_reader": w[5],
        "xf_used": w[6],
        "xf_a_published": w[7],
        "xf_a_consumed": w[8],
        "xf_a_end": w[9],
        "xf_flags": xf_flags,
        "xf_started": xf_flags & 1,
        "xf_paused": (xf_flags >> 1) & 1,
        "xf_cancelled": (xf_flags >> 2) & 1,
        "xf_starved": (xf_flags >> 4) & 3,
        "xf_a_eof": (xf_flags >> 8) & 1,
        "xf_a_eligible": (xf_flags >> 9) & 1,
        "xf_a_decided": (xf_flags >> 10) & 1,
        "xf_a_fading": (xf_flags >> 11) & 1,
        "pool_slot_bytes": w[11],
        "engine_slot_bytes": w[12],
        "pool_slots": w[13],
        "slots_primed": w[14],
        "pool_ready": w[15],
        "q_credit": w[16],
        # DMA
        "dma_started": w[17],
        "dma_paused": w[18],
        "dma_commits": w[19],
        "dma_retire_count": w[20],
        "dma_last_retire_us": w[21],
        "dma_underruns": w[22],
        # Stock engine fields used by watchdogs
        "eng_2994": w[23],
        "eng_2e08": w[24],
        "cur_tid": w[25],
        "audio_engine": w[26],
        "cur_engine": w[27],
        "host_overlay": w[28],
        "overlay_scrub_armed": (w[28] >> 8) & 0xFF,
        # Producer / decoder
        "frames_decoded": w[29],
        "bytes_read": w[30],
        "last_read_off": w[31],
        "file_chunk_idx": w[32],
        "error_codes": error_codes,
        "scsi_code": error_codes & 0xFF,
        "fallback_count": (error_codes >> 8) & 0xFF,
        "emergencies": (error_codes >> 16) & 0xFF,
        "cov_fault": (error_codes >> 24) & 0xFF,
        "prod_flags": prod_flags,
        "producing": prod_flags & 1,
        "busy": (prod_flags >> 1) & 1,
        "sleeping": (prod_flags >> 2) & 1,
        "active": (prod_flags >> 3) & 1,
        "polling": (prod_flags >> 4) & 1,
        "disarming": (prod_flags >> 5) & 1,
        "opening": (prod_flags >> 6) & 1,
        "pool_wait": (prod_flags >> 7) & 1,
        "host_state": (prod_flags >> 8) & 0xF,
        "stock_track": (prod_flags >> 12) & 1,
        "stock_loop": (prod_flags >> 13) & 1,
        "flight": (prod_flags >> 14) & 1,
        "eof": (prod_flags >> 15) & 1,
        "wr_minus_rd": (prod_flags >> 16) & 0xFF,
        "policy": (prod_flags >> 24) & 0xFF,
        "wake_count": w[35],
        # Watchdog timestamps and live flags
        "watch_live": w[36],
        "cop_since": w[37],
        "timer_sample": w[38],
        "xhng": w[39],
        "publish_since": w[40],
        "boot_fault": w[41],
        "audio_since": w[42],
        "worker_at": w[43],
        "decode_at": w[44],
        "open_at": w[45],
        "ui_at": w[46],
        "usb_at": w[47],
        "tick_at": w[48],
        "disarm_since": w[49],
        # COP state
        "cop0_gate": w[50],
        "cop1_frames": w[51],
        "cop2_wrong_core": w[52],
        "cop3_dma_gate": w[53],
        "cop7_starve": w[54],
        "cop_last_publish_us": w[55],
        # Stage transitions
        "last_play_stage_raw": last_play_raw,
        "last_play_stage": last_play_stage,
        "last_play_fault": last_play_fault,
        "stage_ring_total": stage_total,
        "stage_ring": stage_ring,
        # Open-path sub-step markers (1=xf2_track, 2=mfil_queue, 3=before_setup,
        # 4=set_vol/pre-fs-open, 5=dma_reset/pre-codec-open, 6=pcmq_reinit, 7=decode_loop)
        "open_step": w[90],
        "open_step_at": w[91],
        "open_step_mask": w[92],
        # Snapshot integrity & worker/mailbox deciding counters (v3)
        "seq": w[93],
        "copied_at": w[94],
        "q_mbox_empty": w[95],
        "worker_ready_cnt": w[96],
        "worker_sleep_cnt": w[97],
        "worker_acquire_fail": w[98],
        "signal_fail_cnt": w[99],
        # Track ownership & native decline reason (v4)
        "track_owner": track_owner,
        "track_owner_name": OWNER_NAMES.get(track_owner, f"unknown({track_owner})"),
        "native_decline_reason": decline_reason,
        # Two bits per task (CPU, COP): decode, worker, UI, USB, supervisor.
        "cores": owner_word >> 16,
        "native_decline_reason_name": DECLINE_NAMES.get(
            decline_reason, f"unknown({decline_reason})"
        ),
        # Producer decode/wait profiling counters (v5)
        "decode_iters": w[101],
        "decode_yields": w[102],
        "decode_work_us": w[103],
        "decode_wait_us": w[104],
        "decode_wait_reason": wait_reason,
        "decode_wait_reason_name": WAIT_REASON_NAMES.get(
            wait_reason, f"unknown({wait_reason})"
        ),
        # Worker CPU time, producer wait breakdown, and arena target (v6)
        "worker_cpu_us": w[106],
        "wait_cop_flight_us": w[107],
        "wait_pool_us": w[108],
        "wait_arena_full_us": w[109],
        "wait_other_us": w[110],
        "arena_target": w[111],
        # Decode loop last exit/park tag (v7)
        "decode_exit_tag": w[112],
        "decode_exit_tag_name": DECODE_EXIT_TAG_NAMES.get(
            w[112], f"unknown({w[112]})"
        ),
        # USB last-progress timestamp & active XF2 spin-loop id (v8)
        "usb_progress_at": w[113],
        "spin_loop_id": w[114],
        "spin_loop_name": SPIN_LOOP_NAMES.get(w[114], f"unknown({w[114]})"),
    }


def read_diag(sg: str, *, timeout_ms: int = 5000) -> dict:
    raw = c.sg_exec(sg, vendor42(b"XF2D"), rx_len=DIAG_SIZE, timeout_ms=timeout_ms)
    return decode_diag(raw)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Read-only XFADE2 diagnostic snapshot (F7 42 XF2D)"
    )
    ap.add_argument("--dev", default="auto", help="sg device or auto")
    ap.add_argument(
        "--watch",
        type=int,
        default=0,
        metavar="N",
        help="sample N times (every --interval seconds) as JSONL",
    )
    ap.add_argument(
        "--interval",
        type=float,
        default=0.1,
        help="watch sampling interval in seconds (default: 0.1 = 100 ms)",
    )
    ap.add_argument("--out", help="optional output path for JSONL (default: stdout)")
    ap.add_argument("--timeout-ms", type=int, default=5000, help="SCSI timeout in ms")
    args = ap.parse_args()

    sg = find_sg()
    if args.dev not in ("auto", sg):
        ap.error("Device identity mismatch")

    if args.watch > 0:
        out_fp = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout
        prev_seq = 0
        prev_now = None
        try:
            for i in range(args.watch):
                t0 = time.monotonic()
                try:
                    snap = read_diag(sg, timeout_ms=args.timeout_ms)
                except Exception as exc:
                    sys.stderr.write(f"sample {i}: read error ({exc}); retrying\n")
                    sys.stderr.flush()
                else:
                    # The device clock restarts only on reboot (or its 71 min
                    # wrap). Never keep polling the next boot's session.
                    now_us = snap.get("now_us", 0)
                    if prev_now is not None and now_us < prev_now:
                        sys.stderr.write(f"sample {i}: device rebooted; watch ends\n")
                        break
                    prev_now = now_us
                    seq = snap.get("seq", 0)
                    stale = seq == 0 or seq <= prev_seq
                    snap["stale"] = stale
                    if stale:
                        sys.stderr.write(
                            f"sample {i}: STALE XF2D read (seq={seq}, prev_seq={prev_seq})\n"
                        )
                        sys.stderr.flush()
                    else:
                        prev_seq = seq
                    snap["host_t"] = t0
                    out_fp.write(json.dumps(snap, separators=(",", ":")) + "\n")
                    out_fp.flush()
                if i + 1 < args.watch:
                    rem = args.interval - (time.monotonic() - t0)
                    if rem > 0:
                        time.sleep(rem)
        finally:
            if args.out:
                out_fp.close()
    else:
        snap = read_diag(sg, timeout_ms=args.timeout_ms)
        text = json.dumps(snap, indent=2) + "\n"
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
