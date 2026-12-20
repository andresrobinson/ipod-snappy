#!/usr/bin/env python3
"""
Single source of truth for the iPod Classic 7G ABDB debug header map (0x0BF00000..0x0BF000FF)
and RAM/NOR build manifest schema, shared by scripts/builder.py and tools/*.py.

Every byte of the 256-byte ABDB header is accounted for below:
  - 0x00..0xDF (224 B) is zero-initialized on every cold/warm boot by Bds.stripped (ab_hdr_zero).
    Every flag read before first write (wdtcon_cfg, disk_mode_active, flash_guard_active, wdt_armed_state,
    ui_heartbeat, wdt_boot_state, etc.) MUST reside strictly inside [0x00..0xE0).
  - 0xD0..0xDF (16 B) is written on EVERY LCD frame by lcd_frame_hook (stmia {r0,r1,r3,r5}: Layer-1
    addr, dim, stride_w, pos) and read by the Classic screenshot reader.
    NO watchdog or flash-guard state may ever overlap [0xD0..0xE0).
  - 0xE0..0xFF (32 B) is outside Bds.stripped's 0xE0-byte boot zero-init window and must NEVER hold
    boot-zeroed control flags.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

ABDB_HDR_ADDR = 0x0BF00000
ABDB_HDR_SIZE = 0x00000100
ABDB_BDS_ZERO_INIT_BYTES = 0xE0
ABDB_MAGIC = 0x42444241       # 'ABDB'
ABDB_IACK_MAGIC = 0x4B434149  # 'IACK'

# Pre-calibration candidate S5L8702 Layer-2 hardware WDTCON (0x3C800000) configuration written to
# wdtcon_cfg (0x0BF00090) once at early boot by ext_early_boot_init:
#   WDT_ENABLE (0x100000) | PRESCALE=15 (15<<16) | CLOCK_CS=7 (7<<12) | WDT_CLR (0xA00) = 0x001F7A00
# (~20 s backstop estimate > 10.0 s L1 FIQ; WDTCON[19:0] prescaler/clock-select bits are unmeasured on
# Classic 7G silicon until Step b2 calibrates them; live-tunable via MON_POKE32 in Step b2; NOR allowlist
# stays empty until Step b2 passes).
ABDB_DEFAULT_WDTCON_CFG = 0x001F7A00

BUILDER_PROVENANCE_INPUTS: tuple[str, ...] = (
    "VERSION",
    "patch/album_artist.c",
    "patch/crossfade.c",
    "build.py",
    "patch/start_radio.c",
    "release_flags_allow_removed.json",
    "release_flags_prev.json",
    "scripts/builder.py",
    "scripts/codec.py",
    "scripts/compact_huffman.py",
    "scripts/diag4.py",
    "scripts/events.py",
    "scripts/formats.py",
    "scripts/grouped.py",
    "scripts/menus.S",
    "scripts/overlay.S",
    "scripts/packing.py",
    "scripts/resources.py",
    "scripts/timer_route.S",
    "tools/abdb_map.py",

)

DEFAULT_IN_NOR_REL = "dumps/nor_boot_uid_decrypted.img"


def compute_in_nor_sha256(repo_root: Path, in_nor_path: Path | None = None) -> str:
    """Deterministic SHA-256 over the input decrypted NOR dump (dumps/nor_boot_uid_decrypted.img)."""
    p = Path(in_nor_path) if in_nor_path is not None else (Path(repo_root) / DEFAULT_IN_NOR_REL)
    if not p.is_file():
        raise RuntimeError(f"REFUSED: input NOR dump missing for provenance: {p}")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def query_arm_gcc_version() -> str:
    """Return the first non-empty line of `arm-none-eabi-gcc --version` for toolchain provenance."""
    res = subprocess.run(
        ["arm-none-eabi-gcc", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    first = next((ln.strip() for ln in res.stdout.splitlines() if ln.strip()), "")
    if not first:
        raise RuntimeError("REFUSED: arm-none-eabi-gcc --version returned empty output!")
    return first


def verify_clean_git_tree(repo_root: Path) -> str:
    """Verify the git working tree has zero uncommitted tracked changes and clean builder inputs."""
    root = Path(repo_root)
    if not (root / ".git").exists():
        raise RuntimeError(f"REFUSED: {root} is not a git repository; cannot verify clean tree!")
    st_tracked = subprocess.run(
        ["git", "status", "--porcelain", "-uno"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if st_tracked:
        raise RuntimeError(f"REFUSED: git working tree has uncommitted tracked changes:\n{st_tracked}")
    return compute_builder_git_commit(root, require_clean=True)


def compute_builder_inputs_sha256(repo_root: Path) -> str:
    """Deterministic SHA-256 over all builder source inputs."""
    h = hashlib.sha256()
    for rel in BUILDER_PROVENANCE_INPUTS:
        p = Path(repo_root) / rel
        if not p.is_file():
            raise RuntimeError(f"REFUSED: builder provenance input missing: {p}")
        h.update(rel.encode("utf-8") + b"\x00")
        h.update(p.read_bytes() + b"\x00")
    return h.hexdigest()


def compute_builder_git_commit(repo_root: Path, require_clean: bool = False) -> str:
    """Return the git commit hash of the last change to BUILDER_PROVENANCE_INPUTS (or '' in non-git scratch)."""
    root = Path(repo_root)
    if not (root / ".git").exists():
        return ""
    if require_clean:
        st = subprocess.run(
            ["git", "status", "--porcelain", "--", *BUILDER_PROVENANCE_INPUTS],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if st:
            raise RuntimeError(f"REFUSED: builder inputs have uncommitted modifications:\n{st}")
    out = subprocess.run(
        ["git", "log", "-n", "1", "--format=%H", "--", *BUILDER_PROVENANCE_INPUTS],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return out

# Core header words (0x00..0x47)
ABDB_OFF_MAGIC = 0x00
ABDB_OFF_WRITE_IDX = 0x04
ABDB_OFF_FRAME_SEQ = 0x08
ABDB_OFF_LIVE_FB = 0x0C
ABDB_OFF_FB_CAP_COUNT = 0x10
ABDB_OFF_SCRIPT_STATE = 0x14
ABDB_OFF_CAPTURE_REQ = 0x18
ABDB_OFF_RESERVED_1C = 0x1C
ABDB_OFF_LAST_DVFS = 0x20
ABDB_OFF_SCRIPT_TICKS = 0x24
ABDB_OFF_SCRIPT_ANGLE = 0x28
ABDB_OFF_PREV_WHEEL = 0x2C
ABDB_OFF_PREV_BUTTONS = 0x30
ABDB_OFF_AB_MODE = 0x34
ABDB_OFF_PENDING_INPUT = 0x38
ABDB_OFF_PREV_PENDING_INPUT = 0x3C
ABDB_OFF_CTRL_ZERO = 0x40
ABDB_OFF_IACK_MAGIC = 0x44
ABDB_OFF_RESERVED_48 = 0x48

# Debug monitor response + argument slots (0x50..0x6F)
ABDB_OFF_MON_RESP = 0x50
ABDB_OFF_RESERVED_58 = 0x58
ABDB_OFF_MON_ARGS = 0x60
ABDB_OFF_RESERVED_70 = 0x70
ABDB_OFF_SCRATCH_80 = 0x80

# Watchdog & NOR-flash guard words (0x90..0x9F: boot-zeroed < 0xE0, strictly disjoint from l1_desc 0xD0..0xDF)
ABDB_OFF_WDTCON_CFG = 0x90
ABDB_OFF_DISK_MODE = 0x94
ABDB_OFF_FLASH_GUARD = 0x98
ABDB_OFF_RESERVED_9C = 0x9C

# Runtime performance, UI pacing, & watchdog state words (0xA0..0xCF)
ABDB_OFF_HEAP_BINS = 0xA0
ABDB_OFF_UI_PERIOD_MS = 0xA4
ABDB_OFF_LAST_INPUT_US = 0xA8
ABDB_OFF_LAST_WHEEL = 0xAC
ABDB_OFF_LAST_PAN_US = 0xB0
ABDB_OFF_ALWAYS_60 = 0xB4
ABDB_OFF_UI_HEARTBEAT = 0xB8
ABDB_OFF_WDT_BOOT = 0xBC
ABDB_OFF_PREFS_BUF = 0xC0
ABDB_OFF_RESERVED_C4 = 0xC4
ABDB_OFF_WDT_ARMED = 0xC8
ABDB_OFF_WDT_PROOF = 0xCC

# Per-frame Layer-1 compositor descriptor written by lcd_frame_hook stmia (0xD0..0xDF, 4 words = 16 B)
ABDB_OFF_L1_DESC = 0xD0
ABDB_L1_DESC_SIZE = 0x10

# Tail outside Bds.stripped 0xE0-byte zero-init loop (0xE0..0xFF, 32 B)
ABDB_OFF_UNINIT_TAIL_E0 = 0xE0

# Complete partition of [0x00..0x100): (name, offset, size_bytes, requires_bds_zero_init)
ABDB_HEADER_FIELDS: tuple[tuple[str, int, int, bool], ...] = (
    ("magic", ABDB_OFF_MAGIC, 4, True),
    ("write_idx", ABDB_OFF_WRITE_IDX, 4, True),
    ("frame_seq", ABDB_OFF_FRAME_SEQ, 4, True),
    ("live_fb", ABDB_OFF_LIVE_FB, 4, True),
    ("fb_capture_count", ABDB_OFF_FB_CAP_COUNT, 4, True),
    ("script_state", ABDB_OFF_SCRIPT_STATE, 4, True),
    ("capture_req", ABDB_OFF_CAPTURE_REQ, 4, True),
    ("reserved_1c", ABDB_OFF_RESERVED_1C, 4, True),
    ("last_dvfs", ABDB_OFF_LAST_DVFS, 4, True),
    ("script_ticks", ABDB_OFF_SCRIPT_TICKS, 4, True),
    ("script_angle", ABDB_OFF_SCRIPT_ANGLE, 4, True),
    ("prev_wheel", ABDB_OFF_PREV_WHEEL, 4, True),
    ("prev_buttons", ABDB_OFF_PREV_BUTTONS, 4, True),
    ("ab_mode", ABDB_OFF_AB_MODE, 4, True),
    ("pending_input", ABDB_OFF_PENDING_INPUT, 4, True),
    ("prev_pending_input", ABDB_OFF_PREV_PENDING_INPUT, 4, True),
    ("ctrl_zero", ABDB_OFF_CTRL_ZERO, 4, True),
    ("iack_magic", ABDB_OFF_IACK_MAGIC, 4, True),
    ("reserved_48", ABDB_OFF_RESERVED_48, 8, True),
    ("mon_resp", ABDB_OFF_MON_RESP, 8, True),
    ("reserved_58", ABDB_OFF_RESERVED_58, 8, True),
    ("mon_args", ABDB_OFF_MON_ARGS, 16, True),
    ("reserved_70", ABDB_OFF_RESERVED_70, 16, True),
    ("scratch_80", ABDB_OFF_SCRATCH_80, 16, True),
    ("wdtcon_cfg", ABDB_OFF_WDTCON_CFG, 4, True),
    ("disk_mode_active", ABDB_OFF_DISK_MODE, 4, True),
    ("flash_guard_active", ABDB_OFF_FLASH_GUARD, 4, True),
    ("reserved_9c", ABDB_OFF_RESERVED_9C, 4, True),
    ("heap_bins_mode", ABDB_OFF_HEAP_BINS, 4, True),
    ("ui_frame_period_ms", ABDB_OFF_UI_PERIOD_MS, 4, True),
    ("last_input_us", ABDB_OFF_LAST_INPUT_US, 4, True),
    ("last_wheel", ABDB_OFF_LAST_WHEEL, 4, True),
    ("last_pan_us", ABDB_OFF_LAST_PAN_US, 4, True),
    ("always_60_flag", ABDB_OFF_ALWAYS_60, 4, True),
    ("ui_heartbeat", ABDB_OFF_UI_HEARTBEAT, 4, True),
    ("wdt_boot_state", ABDB_OFF_WDT_BOOT, 4, True),
    ("prefs_buf_ptr", ABDB_OFF_PREFS_BUF, 4, True),
    ("reserved_c4", ABDB_OFF_RESERVED_C4, 4, True),
    ("wdt_armed_state", ABDB_OFF_WDT_ARMED, 4, True),
    ("wdt_proof_mode", ABDB_OFF_WDT_PROOF, 4, True),
    ("l1_desc", ABDB_OFF_L1_DESC, ABDB_L1_DESC_SIZE, True),
    ("uninit_tail_e0", ABDB_OFF_UNINIT_TAIL_E0, 0x20, False),
)

EXT_CODE_START_OFF = 0x100


def abdb_offsets_dict() -> dict[str, int]:
    return {name: off for (name, off, _sz, _z) in ABDB_HEADER_FIELDS}


def validate_abdb_header_map() -> None:
    """Verify full 256-byte partition, 4-byte alignment, zero overlap, Bds zero-init bound,
    and strict disjointness between watchdog/flash-guard words and l1_desc [0xD0..0xDF]."""
    seen_names: set[str] = set()
    cursor = 0
    for name, off, size, req_zero in ABDB_HEADER_FIELDS:
        if name in seen_names:
            raise ValueError(f"Duplicate ABDB header field name: {name}")
        seen_names.add(name)
        if size <= 0 or (off % 4) != 0 or (size % 4) != 0:
            raise ValueError(f"Misaligned/empty ABDB header field {name}: off=0x{off:02X} size=0x{size:02X}")
        if off != cursor:
            raise ValueError(
                f"ABDB header map overlap/gap at {name}: expected off=0x{cursor:02X}, got 0x{off:02X}"
            )
        if req_zero and (off + size > ABDB_BDS_ZERO_INIT_BYTES):
            raise ValueError(
                f"ABDB field {name} [0x{off:02X}..0x{off + size:02X}) exceeds Bds zero-init ceiling "
                f"0x{ABDB_BDS_ZERO_INIT_BYTES:02X}"
            )
        cursor = off + size
    if cursor != ABDB_HDR_SIZE:
        raise ValueError(f"ABDB header map ends at 0x{cursor:02X}, expected 0x{ABDB_HDR_SIZE:02X}")
    l1_lo = ABDB_OFF_L1_DESC
    l1_hi = ABDB_OFF_L1_DESC + ABDB_L1_DESC_SIZE
    for guard_name, guard_off in (
        ("wdtcon_cfg", ABDB_OFF_WDTCON_CFG),
        ("disk_mode_active", ABDB_OFF_DISK_MODE),
        ("flash_guard_active", ABDB_OFF_FLASH_GUARD),
        ("wdt_armed_state", ABDB_OFF_WDT_ARMED),
    ):
        if not (guard_off + 4 <= l1_lo or guard_off >= l1_hi):
            raise ValueError(
                f"ABDB collision: {guard_name} (0x{guard_off:02X}) overlaps l1_desc [0x{l1_lo:02X}..0x{l1_hi:02X})"
            )
