#!/usr/bin/env python3
"""
Injects the compiled gapless.bin blob at 0x0033f000 in iPod Mini 2G osos.bin,
patches the selected BL hook sites, repacks with a valid 32-bit PortalPlayer checksum,
and verifies every patched branch instruction with arm-none-eabi-objdump.
"""

import argparse
import shutil
import struct
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT.parent))
import fw_tool

PATCH_BASE = 0x0033F000

VALID_PATCHES = {"gapless", "nowplaying", "holdselect", "compilations", "nootg", "liked", "shuffleliked", "loudness", "crossfade", "radio", "fastslide", "live_fb", "screendump", "battmon", "usb_spin_inst"}

# Required boot + About "Snappy" row + REBT (reboot-to-Disk-Mode) hooks whenever any patch is active
COMMON_HOOKS = [
    (0x000887C4, 0xEB004057, "hook_boot_init"),        # bl 0x98928 (always clears .bss on every boot)
    (0x00049298, 0xEB009900, "hook_get_view_res"),     # bl 0x6f6a0 (View resource lookup: About Snappy row + Now Playing)
    (0x00061920, 0xEB00375E, "hook_get_view_res"),
    (0x00061AE0, 0xEB0036EE, "hook_get_view_res"),
    (0x0006862C, 0xEB001C1B, "hook_get_view_res"),
    (0x000DC1E8, 0xEBFE4D2C, "hook_get_view_res"),
    (0x000DC2D8, 0xEBFE4CF0, "hook_get_view_res"),
    (0x000DC3E4, 0xEBFE4CAD, "hook_get_view_res"),
    (0x000A7984, 0xEB01AD44, "hook_scsi_exec"),        # bl 0x112e9c (release: F7 42 REBT only; dev live_fb: +F7 52/53/4B/54)
]

GAPLESS_HOOKS = [
    (0x000B0470, 0xEBFE3C13, "hook_mhit_parsed"),      # bl 0x3f4c4
    (0x000B2104, 0xEBFFD20C, "hook_location_parsed"),  # bl 0xa693c
    (0x000D4BF0, 0xEBFDC462, "hook_mfil_queue"),       # bl 0x45d80 (maps MFIL virtual ptr -> gapless entry)
    (0x0010D548, 0xEBFFC1F1, "hook_pre_advance"),      # bl 0xfdd14
    (0x0011AEF8, 0xEB0023B2, "hook_dma_is_stopped"),   # bl 0x123dc8 (DMA callback IsState(STOPPED))
    (0x0010CD14, 0xEB00E6B6, "hook_set_vol"),          # bl 0x1467f4 (suppress volume blip on seamless open)
    (0x0010CF00, 0xEBFFF421, "hook_dma_reset"),        # bl 0x109f8c
    (0x0010D304, 0xEB00DA5D, "hook_pcmq_reinit"),      # bl 0x143c80
    (0x0010D39C, 0xEBFC4E21, "hook_decode_loop"),      # bl 0x20c28 (0x4001b914)
    (0x0010D4B8, 0xEB000234, "hook_eof_drain"),        # bl 0x10dd90
    (0x0010D4C0, 0xEB000206, "hook_eof_stop"),         # bl 0x10dce0
]

RATING_COMMIT_HOOK = [
    (0x0003C858, 0xEB021DA5, "hook_rating_commit"),    # bl 0xc3ef4 (redraw star + sync TrackRecord[0x7e])
]

NOWPLAYING_HOOKS = [
    (0x00059548, 0xEB01C8E2, "hook_np_scroll_reset"),  # bl 0xcb8d8 (ScrollingText::Draw text-change lockstep reset)
    (0x0007CB10, 0xEB013B70, "hook_np_scroll_tick"),   # bl 0xcb8d8 (ScrollingText::HandleTimerEvent lockstep barrier)
    (0x000C92E0, 0xEB00097C, "hook_np_scroll_reset"),  # bl 0xcb8d8 (ScrollingText::OnShow lockstep reset)
]

HOLDSELECT_HOOKS = [
    (0x00091E2C, 0xEB00501C, "hook_hold_post_event"),  # bl 0xa5ea4 (mark Select hold consumed; deliver 'kP&H' to UI)
    (0x000A8E28, 0xEBFFF427, "hook_hw_key"),           # bl 0xa5ecc (clean hold-Select release + stop hold timer)
    (0x000A8EBC, 0xEBFFC683, "hook_hold_timer_start"), # bl 0x9a8d0 (shorten Hold-Select threshold 2000ms -> 500ms)
    (0x0008C678, 0xEB002D46, "hook_run_tcmd"),         # bl 0x97b98 (handle CMD_HOLD_POPUP + item actions)
]

NOOTG_HOOKS = [
    (0x00091E2C, 0xEB00501C, "hook_hold_post_event"),  # bl 0xa5ea4 (suppress Hold-Select OTG creation)
    (0x000A8E28, 0xEBFFF427, "hook_hw_key"),           # bl 0xa5ecc (clean hold-Select release)
]

SHUFFLELIKED_HOOKS = [
    (0x0006D308, 0xEBFFFFF8, "hook_get_menu_mask"),    # bl 0x6d2f0 (invert spare bit 24 -> default On)
    (0x0006D314, 0xEBFFED45, "hook_get_menu_bit"),     # bl 0x68830 (map STR_SHUFFLE_LIKED_ID -> bit 24)
    (0x000C4388, 0xEBFEA3D8, "hook_get_menu_mask"),    # bl 0x6d2f0 (in SetMainMenuItemEnabled)
    (0x000C4394, 0xEBFE9125, "hook_get_menu_bit"),     # bl 0x68830 (in SetMainMenuItemEnabled)
]

LOUDNESS_HOOKS = [
    (0x000B0470, 0xEBFE3C13, "hook_mhit_parsed"),      # bl 0x3f4c4 (also used by gapless; deduplicated below)
    (0x000B0750, 0xEBFE3B5B, "hook_mhod_hdr"),         # bl 0x3f4c4 (capture current MHOD type)
    (0x000B2164, 0xEBFE65DB, "hook_mhod_str_read"),    # bl 0x4b8d8 (hash Album & Artist strings)
    (0x000B0A30, 0xEBFE0245, "hook_mhod_skip"),        # bl 0x3134c (read & hash MHOD 22 Album Artist)
    (0x000D4BF0, 0xEBFDC462, "hook_mfil_queue"),       # bl 0x45d80 (cache track path for ReplayGain fallback)
    (0x000A3ECC, 0xEB00C5F9, "hook_set_soundcheck"),   # bl 0xd56b8 (apply Track / Album SC or ReplayGain)
]

CROSSFADE_HOOKS = [
    (0x000B0470, 0xEBFE3C13, "hook_mhit_parsed"),       # bl 0x3f4c4 (album slot table)
    (0x000B0750, 0xEBFE3B5B, "hook_mhod_hdr"),          # bl 0x3f4c4 (MHOD type)
    (0x000B2164, 0xEBFE65DB, "hook_mhod_str_read"),     # bl 0x4b8d8 (hash Album & Artist)
    (0x000B0A30, 0xEBFE0245, "hook_mhod_skip"),         # bl 0x3134c (hash MHOD 22 Album Artist)
    (0x000A3E9C, 0xEB00C5ED, "hook_xfade_track_start"), # bl 0xd5658 (unconditional track start -> continuous vs non-continuous join)
]

LIVE_FB_HOOKS = [
    (0x000D5ACC, 0xEBFFFFA1, "hook_slide_to_view"),    # bl 0xd5958 (profiler timestamp; only clamps if fastslide active)
]

COMPILATIONS_HOOKS = [
    (0x0008C678, 0xEB002D46, "hook_run_tcmd"),         # bl 0x97b98 (toggle compilations filter & invalidate caches)
    (0x00046450, 0xEB001865, "hook_filter_track"),     # bl 0x4c5ec (FilterTrack caller 1)
    (0x00047A50, 0xEB0012E5, "hook_filter_track"),     # bl 0x4c5ec (FilterTrack caller 2)
    (0x000482E0, 0xEB0010C1, "hook_filter_track"),     # bl 0x4c5ec (FilterTrack caller 3)
    (0x00048E2C, 0xEB000DEE, "hook_filter_track"),     # bl 0x4c5ec (BuildBrowseList FilterTrack)
    (0x0004A7B8, 0xEB00078B, "hook_filter_track"),     # bl 0x4c5ec (BuildTrackList FilterTrack)
    (0x0004C4B0, 0xEB00004D, "hook_filter_track"),     # bl 0x4c5ec (FilterTrack caller 6)
    (0x000BFEF8, 0xEBFEB247, "hook_is_same_queue"),    # bl 0x6c81c (force playback queue rebuild after filter switch)
    (0x000BFF98, 0xEBFEB21F, "hook_is_same_queue"),    # bl 0x6c81c (force playback queue rebuild after filter switch)
    (0x00048DC8, 0xEB012B2A, "hook_browse_begin"),     # bl 0x93a78 (clear CI browse dedup table)
    (0x00048E48, 0xE1A0F00A, "hook_browse_get_str"),   # mov pc, sl (album-artist & (album,aart) dedup)
    (0x00048E78, 0xEBFFDF97, "hook_browse_adj_cmp"),   # bl 0x40cdc (defer dedup to hook_browse_get_str)
    (0x00048F58, 0xEB023C84, "hook_browse_end"),       # bl 0xd8170 (unified collation & Artist->Albums year sort)
    (0x0004C654, 0xEBFFD1A0, "hook_utf16_cmp_ci"),     # bl 0x40cdc (FilterTrack string match 1)
    (0x0004C688, 0xEB00A126, "hook_tr_get_eff_artist"),# bl 0x74b28 (FilterTrack Artist -> MHOD 22 fallback MHOD 4)
    (0x0004C6A8, 0xEBFFD18B, "hook_utf16_cmp_ci"),     # bl 0x40cdc (FilterTrack string match 2)
    (0x0004C6FC, 0xEBFFD176, "hook_utf16_cmp_ci"),     # bl 0x40cdc (FilterTrack string match 3)
    (0x0004C750, 0xEBFFD161, "hook_utf16_cmp_ci"),     # bl 0x40cdc (FilterTrack string match 4)
    (0x0004C7C8, 0xEBFFD143, "hook_utf16_cmp_ci"),     # bl 0x40cdc (FilterTrack string match 5)
    (0x0006C408, 0xEBFFFD04, "hook_get_artist_at_index"), # bl 0x6b820 (Artists list UI render 1)
    (0x00086128, 0xEBFF95BC, "hook_get_artist_at_index"), # bl 0x6b820 (Artists list UI render 2)
    (0x000BEAD0, 0xEBFEB352, "hook_get_artist_at_index"), # bl 0x6b820 (SelectArtist -> db+0x270)
]


FASTSLIDE_HOOKS = [
    (0x000D5ACC, 0xEBFFFFA1, "hook_slide_to_view"),    # bl 0xd5958 (ScreenManager::SlideToView 120ms/15ms)
]


def load_symbols(elf_path: Path) -> dict[str, int]:
    nm_bin = shutil.which("arm-none-eabi-nm")
    out = subprocess.check_output([nm_bin, str(elf_path)], text=True)
    syms = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    return syms


def encode_arm_bl(src_addr: int, dst_addr: int) -> int:
    diff = dst_addr - (src_addr + 8)
    if diff % 4 != 0 or not (-0x2000000 <= diff <= 0x1FFFFFC):
        raise ValueError(f"BL out of range: 0x{src_addr:08x} -> 0x{dst_addr:08x}")
    imm24 = (diff >> 2) & 0xFFFFFF
    return 0xEB000000 | imm24


def main() -> int:
    ap = argparse.ArgumentParser(description="Apply gapless C/ARM patch to Mini 7.2.6.1 firmware")
    ap.add_argument("--orig", required=True)
    ap.add_argument("--elf", default=str(REPO_ROOT / "patch/build/gapless.elf"))
    ap.add_argument("--bin", default=str(REPO_ROOT / "patch/build/gapless.bin"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--patches", default="gapless,nowplaying,holdselect",
                    help="Comma-separated patches: gapless,nowplaying,holdselect")
    ap.add_argument("--tag-version", action="store_true", help="Also patch 'Version' -> 'Gapless' in About")
    args = ap.parse_args()
    import hashlib
    if hashlib.sha256(Path(args.orig).read_bytes()).hexdigest() != "68297a76cfde19473a3a04996fb88ccd6520b661dc279c1ddb3824d76a4d763a":
        raise SystemExit("Wrong stock mini SHA-256")

    selected = {p.strip() for p in args.patches.split(",") if p.strip()}
    unknown = selected - VALID_PATCHES
    if unknown or not selected:
        raise SystemExit(f"ERROR: invalid --patches={args.patches!r} (valid: {sorted(VALID_PATCHES)})")
    print(f"Selected patches: {', '.join(sorted(selected))}")

    syms = load_symbols(Path(args.elf))
    blob = Path(args.bin).read_bytes()
    print(f"Loaded patch blob: {len(blob)} bytes (0x{len(blob):x}) @ 0x{PATCH_BASE:08x}")
    max_blob = 0xD540 if "g_xf2_host_state" in syms else 0xC000
    if len(blob) > max_blob and "g_xf2_telem" in syms:
        max_blob = 0xD800
    if len(blob) > max_blob:
        raise SystemExit(
            f"ERROR: patch blob ({len(blob)} B) exceeds {max_blob} B slot before aupd!"
        )

    _, orig_data = fw_tool.load_firmware_bytes(Path(args.orig))
    entries = fw_tool.parse_directory(orig_data)
    osos_e = next(e for e in entries if e["id_rev"] == "osos")
    osos = bytearray(orig_data[osos_e["file_offset"] : osos_e["file_offset"] + osos_e["length"]])

    # Extend osos to PATCH_BASE + len(blob), sector-aligned
    new_len = fw_tool.align_up(PATCH_BASE + len(blob))
    if len(osos) < new_len:
        osos.extend(b"\x00" * (new_len - len(osos)))

    # Inject compiled patch blob at PATCH_BASE
    osos[PATCH_BASE : PATCH_BASE + len(blob)] = blob

    # Patch the BL hook sites for selected features
    active_hooks = list(COMMON_HOOKS)
    if selected == {"live_fb"}:
        # Leave stock views (including About) untouched on the tools image.
        active_hooks = [h for h in active_hooks if h[2] != "hook_get_view_res"]
    if "gapless" in selected:
        active_hooks.extend(GAPLESS_HOOKS)
    if "nowplaying" in selected or "liked" in selected or "shuffleliked" in selected:
        active_hooks.extend(RATING_COMMIT_HOOK)
    if "nowplaying" in selected:
        active_hooks.extend(NOWPLAYING_HOOKS)
    if "holdselect" in selected:
        active_hooks.extend(HOLDSELECT_HOOKS)
    elif "nootg" in selected:
        active_hooks.extend(NOOTG_HOOKS)
    if "compilations" in selected or "liked" in selected or "shuffleliked" in selected or "holdselect" in selected:
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in COMPILATIONS_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])
    if "shuffleliked" in selected or "holdselect" in selected or "crossfade" in selected or "radio" in selected or "compilations" in selected or "fastslide" in selected:
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in SHUFFLELIKED_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])
    if "loudness" in selected:
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in LOUDNESS_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])
    if "crossfade" in selected:
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in CROSSFADE_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])
    if "fastslide" in selected:
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in FASTSLIDE_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])
    if "live_fb" in selected:
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in LIVE_FB_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])
    if "battmon" in selected:
        BATTMON_HOOKS = [
            (0x0010B15C, 0xEBFDB326, "hook_battmon_cpu_sleep"),
            (0x0003A7E0, 0xEB00F57E, "hook_battmon_cop_sleep"),
        ]
        seen_addrs = {a for a, _, _ in active_hooks}
        for h in BATTMON_HOOKS:
            if h[0] not in seen_addrs:
                active_hooks.append(h)
                seen_addrs.add(h[0])

    for hook_addr, expected, sym_name in active_hooks:
        actual = struct.unpack_from("<I", osos, hook_addr)[0]
        if actual != expected:
            raise SystemExit(
                f"ERROR at 0x{hook_addr:08x}: expected 0x{expected:08x}, found 0x{actual:08x}"
            )
        if sym_name not in syms:
            raise SystemExit(f"ERROR: symbol {sym_name!r} not found in {args.elf}")
        target = syms[sym_name]
        bl_word = encode_arm_bl(hook_addr, target)
        struct.pack_into("<I", osos, hook_addr, bl_word)
        print(f"  HOOK 0x{hook_addr:08x}: 0x{expected:08x} -> 0x{bl_word:08x}  (bl {sym_name} @ 0x{target:08x})")

    if "gapless" in selected:
        # NOP 0x0010d4c4..0x0010d4f0 (0x90bc->close() and 0x90c0->close(), now handled inside hook_eof_stop)
        for nop_addr in range(0x0010D4C4, 0x0010D4F4, 4):
            struct.pack_into("<I", osos, nop_addr, 0xE1A00000)
        print("  NOP  0x0010d4c4..0x0010d4f0 (12 insns moved into hook_eof_stop)")

        # Hook all 5 callers of 0x0010dd08 (4 tail-branches + 1 IRAM veneer pointer at 0x0032db18)
        t_10dd08 = syms["hook_10dd08"]
        for b_addr, exp_w, cond in [
            (0x0010DBC8, 0xEA00004E, 0xEA000000),
            (0x0010DC68, 0x0A000026, 0x0A000000),
            (0x0010DCB8, 0xEA000012, 0xEA000000),
            (0x0010DCDC, 0xEA000009, 0xEA000000),
        ]:
            assert struct.unpack_from("<I", osos, b_addr)[0] == exp_w
            b_word = cond | (((t_10dd08 - (b_addr + 8)) >> 2) & 0xFFFFFF)
            struct.pack_into("<I", osos, b_addr, b_word)
        assert struct.unpack_from("<I", osos, 0x0032DB18)[0] == 0x0010DD08
        struct.pack_into("<I", osos, 0x0032DB18, t_10dd08)
        print(f"  HOOK 0x0010dd08 (4 branches + veneer 0x32db18 -> hook_10dd08 @ 0x{t_10dd08:08x})")

        # Raise TPCMQUEUE buffer clamp in 0x00141738 from 8 (~185ms) to 32 (~743ms) so Track 2 opens before underrun
        assert struct.unpack_from("<I", osos, 0x00141738)[0] == 0xE3500008
        assert struct.unpack_from("<I", osos, 0x0014173C)[0] == 0x83A00008
        struct.pack_into("<I", osos, 0x00141738, 0xE3500020)  # cmp r0, #32
        struct.pack_into("<I", osos, 0x0014173C, 0x83A00020)  # movhi r0, #32
        print("  CLMP 0x00141738..0x0014173c: TPCMQUEUE max buffers 8 -> 32")

    if "hook_xf2_wait" in syms:
        # Flag is discovered from linked symbols, so a stale make variable cannot
        # install a branch to an absent adapter. Every stock instruction is checked.
        assert struct.unpack_from("<I", osos, 0x168da4)[0] == 0xd20dc
        struct.pack_into("<I", osos, 0x168da4, syms["hook_host_timer"])
        # REBT's 0x32 chip-ID path copies f9c..139b to IRAM before
        # polling 7000003c bit 30 with interrupts masked. Keep the reset
        # store reachable even if that bit never rises. Only relative
        # branches inside the copied routine work after relocation.
        for site, expected, replacement in [
            (0x1000, 0xe1a00000, 0xe3a02801),  # mov r2,#65536
            (0x101c, 0x0afffffc, 0x0a000003),  # beq 1030
            (0x102c, 0xe1a00000, 0xea000006),  # b 104c after reset
            (0x1030, 0xe1a00000, 0xe2522001),  # subs r2,r2,#1
            (0x1034, 0xe1a00000, 0x1afffff6),  # bne 1014
            (0x1038, 0xe1a00000, 0xeafffff8),  # b 1020 on timeout
        ]:
            assert struct.unpack_from("<I", osos, site)[0] == expected
            struct.pack_into("<I", osos, site, replacement)
        xf2_hooks = [
            (0x10b15c, 0xebfdb326, "hook_xf2_cpu_yield", True),
            (0x10b198, 0xe580b004, "hook_xf2_cop_yield", True),
            (0x10b1ac, 0x1affffec, "hook_xf2_cop_resume", True),
            (0x14e764, 0xe590106c, "hook_xf2_relocate", True),
            (0x14efc4, 0xe5910000, "hook_xf2_flush", False),
            (0x14f010, 0xe5910000, "hook_xf2_prime", False),
            (0x1582e8, 0xe24ee004, "hook_xf2_irq", True),
            (0x642c8, 0xe59f1010, "hook_xf2_cache", True),
            (0x78f88, 0xebfff8bb, "hook_ui_receive", False),
            (0x949bc, 0xeb00cb49, "hook_host_timer_init", False),
            (0x10cc4c, 0xe92d4ff0, "hook_xf2_setup", True),
            (0x10ce60, 0xeb010694, "hook_xf2_codec_change", False),
            (0xd3fa0, 0xebfd32ee, "hook_xf2_keep_cache", False),
            (0x11a640, 0xe5901000, "hook_xf2_parser_busy", False),
            (0x11a724, 0xe5901000, "hook_xf2_parser_busy", False),
            (0x1513f8, 0xebff241d, "hook_xf2_pack_format", False),
            (0x1513e4, 0xebffd0b2, "hook_xf2_aux", False),
            (0x110930, 0xe5940008, "hook_xf2_cop_publish", True),
            (0x151324, 0xe59400e0, "hook_xf2_wait", False),
            (0x151348, 0xebfb3e4e, "hook_xf2_acquire", True),
            (0x151360, 0xebfeedbf, "hook_xf2_process", False),
            (0x151468, 0xebff3c22, "hook_xf2_clock", False),
            (0x15146c, 0xe3a00000, "hook_xf2_done", True),
            (0x14157c, 0xe92d4070, "hook_xf2_sc", True),
            (0x141548, 0xe59f3024, "hook_xf2_sc_alt", True),
            (0x146498, 0xe1d110b0, "hook_xf2_alt_load", False),
            (0x14ec48, 0xebff4622, "hook_xf2_release", False),
            (0x129f30, 0xebffc430, "hook_xf2_next", False),
            (0x12a010, 0xebffc3f8, "hook_xf2_next", False),
            (0x12a110, 0xebffc3b8, "hook_xf2_next", False),
            (0x12a150, 0xebffc391, "hook_xf2_peek", False),
            (0x1b0, 0xeb00ec10, "hook_xf2_abort", False),
            (0x1c8, 0xeb00ec0a, "hook_xf2_abort", False),
            (0x1e0, 0xeb00ec04, "hook_xf2_abort", False),
        ]
        for address, expected, symbol, tail in xf2_hooks:
            assert struct.unpack_from("<I", osos, address)[0] == expected
            word = encode_arm_bl(address, syms[symbol]) - (0x01000000 if tail else 0)
            struct.pack_into("<I", osos, address, word)
            print(f"  XF2  0x{address:08x} -> {symbol} @ 0x{syms[symbol]:08x}")
        for address, expected in [(0x15141c, 0xebfee5b9), (0x151424, 0xebfb3e19)]:
            assert struct.unpack_from("<I", osos, address)[0] == expected
        assert struct.unpack_from("<I", osos, 0x000F1100)[0] == 0xE3A02006

    if "hook_heap10_worker" in syms:
        assert struct.unpack_from("<I", osos, 0xd204c)[0] == 0xeb000003
        struct.pack_into("<I", osos, 0xd204c,
                         encode_arm_bl(0xd204c, syms["hook_heap10_worker"]))
        if "hook_heap10_alloc" in syms:
            assert struct.unpack_from("<I", osos, 0xd121c)[0] == 0xe92d4030
            struct.pack_into("<I", osos, 0xd121c,
                             encode_arm_bl(0xd121c, syms["hook_heap10_alloc"]) - 0x01000000)

    if "hook_heap9_alloc" in syms:
        assert struct.unpack_from("<I", osos, 0xd121c)[0] == 0xe92d4030
        struct.pack_into("<I", osos, 0xd121c,
                         encode_arm_bl(0xd121c, syms["hook_heap9_alloc"]) - 0x01000000)

    if "hook_rate_test_select" in syms:
        assert struct.unpack_from("<I", osos, 0x142aec)[0] == 0xEBFFFE9D
        struct.pack_into("<I", osos, 0x142aec, encode_arm_bl(0x142aec, syms["hook_rate_test_select"]))
        assert struct.unpack_from("<I", osos, 0x14307c)[0] == 0xEBFF6E14
        struct.pack_into("<I", osos, 0x14307c, encode_arm_bl(0x14307c, syms["hook_rate_test_clock"]))
        assert struct.unpack_from("<I", osos, 0x143f54)[0] == 0xE1A0F002
        struct.pack_into("<I", osos, 0x143f54, encode_arm_bl(0x143f54, syms["hook_rate_test_family"]))
        assert struct.unpack_from("<I", osos, 0x156ea0)[0] == 0xE1A0F00C
        struct.pack_into("<I", osos, 0x156ea0, encode_arm_bl(0x156ea0, syms["hook_rate_test_bus"]))
        print("  TASK027b test-only stock format, MCLK, codec bus, clock wrappers; stock drain/reset")

    if "hook_b12_open" in syms:
        assert struct.unpack_from("<I", osos, 0x10d0fc)[0] == 0xE1A0F00C
        struct.pack_into("<I", osos, 0x10d0fc, encode_arm_bl(0x10d0fc, syms["hook_b12_open"]))
        assert struct.unpack_from("<I", osos, 0x10cc4c)[0] == 0xE92D4FF0
        struct.pack_into("<I", osos, 0x10cc4c, encode_arm_bl(0x10cc4c, syms["hook_b12_track_open"]) - 0x01000000)
        print("  B12 timing-only codec Open wrapper @ 0x10d0fc")

    if "holdselect" in selected or "live_fb" in selected:
        # Hook UI-thread 'kP&H' event handler table entry (0x00168d8c: 0x00091d70 -> hook_ui_hold_event)
        assert struct.unpack_from("<I", osos, 0x00168D8C)[0] == 0x00091D70
        t_ui_hold = syms["hook_ui_hold_event"]
        struct.pack_into("<I", osos, 0x00168D8C, t_ui_hold)
        print(f"  PTR  0x00168d8c: 0x00091d70 -> hook_ui_hold_event @ 0x{t_ui_hold:08x}")

    if "holdselect" in selected:
        # Hook NowPlaying::HandleEvent relative vtable slot (0x00026318 + 0x24 = 0x0002633c)
        np_vt_base = 0x00026318
        np_vt_slot = 0x0002633C
        assert struct.unpack_from("<I", osos, np_vt_slot)[0] == 0x00056D48  # -> 0x0007d060
        t_np_ev = syms["hook_nowplaying_event"]
        struct.pack_into("<I", osos, np_vt_slot, (t_np_ev - np_vt_base) & 0xFFFFFFFF)
        print(f"  VTBL 0x{np_vt_slot:08x}: 0x0007d060 -> hook_nowplaying_event @ 0x{t_np_ev:08x}")

    if "nowplaying" in selected or "live_fb" in selected:
        # Hook LCD_BlitRect function pointer at 0x000c8450 (0x000bd464 -> hook_lcd_blit)
        assert struct.unpack_from("<I", osos, 0x000C8450)[0] == 0x000BD464
        t_lcd = syms["hook_lcd_blit"]
        struct.pack_into("<I", osos, 0x000C8450, t_lcd)
        print(f"  PTR  0x000c8450: 0x000bd464 -> hook_lcd_blit @ 0x{t_lcd:08x}")

    if "nowplaying" in selected:

        # Expand Now Playing text container 0xff3d (31px -> 47px) so all 3 lines (Title/Artist/Album)
        # use the exact stock 15px height + 1px gap (15+1+15+1+15 = 47px, no clipped descenders),
        # centered with 3px margin below "X of Y"/star (y_local=16..63) and 3px above the progress bar.
        # Trims 12px of dead top whitespace from 0xff3e (41px -> 29px) and shifts its child overlays
        # up by the matching amount so progress bar, timestamps, scrubber, and volume bar stay at
        # their exact stock screen coordinates and 5-star rating fits cleanly with 3px margins.
        for loff, exp_v, new_v, desc in [
            (0x001B08FC, 0xFFFFFFFC, 0xFFFFFFF0, "0x3308/0x2624.right (-4 -> -16, shuffle icon clears top-right star)"),
            (0x001B0970, 0x29, 0x1D, "0x3308/0xff3e.height (41 -> 29)"),
            (0x001B09C0, 0x14, 0x10, "0x3308/0xff3d.top (20 -> 16, height=47)"),
            (0x001AEB9C, 0x0F, 0x03, "0x2634/0x3325.top (15 -> 3, progress bar y unchanged)"),
            (0x001AEDA4, 0x0F, 0x03, "0x2639/0x3325.top (15 -> 3, scrubber bar y unchanged)"),
            (0x001AEC50, 0x0D, 0x01, "0x2637/0x25b4.top (13 -> 1, volume low icon y unchanged)"),
            (0x001AECFC, 0x0D, 0x01, "0x2637/0x25b5.top (13 -> 1, volume high icon y unchanged)"),
            (0x001AEE58, 0x08, 0x03, "0x263a/0x3327.top (8 -> 3, 5-star rating 23px fits in 29px)"),
        ]:
            assert struct.unpack_from("<I", osos, loff)[0] == exp_v
            struct.pack_into("<I", osos, loff, new_v)
            print(f"  LYOT 0x{loff:08x}: 0x{exp_v:02x} -> 0x{new_v:02x}  ({desc})")

    # Patch GetResource entry ONLY when a Snappy feature patch is enabled (never on stock-only live_fb/battmon builds)
    if selected - {"live_fb", "battmon", "screendump"}:
        getres_addr = 0x00071C00
        assert struct.unpack_from("<I", osos, getres_addr)[0] == 0xE92D407C
        t_getres = syms["hook_get_resource"]
        b_word = 0xEA000000 | (((t_getres - (getres_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, getres_addr, b_word)
        print(f"  BRCH 0x{getres_addr:08x}: 0xe92d407c -> 0x{b_word:08x}  (b hook_get_resource @ 0x{t_getres:08x})")

        # B09 Step 1: Bound the 5 ARC USB reset/disconnect-path spin loops (10 ms + give-up)
        # 1) 0x110330 (4 loops: USB Bus Reset full-endpoint flush) -> b hook_usb_bus_reset_flush
        usb_rst_addr = 0x00110330
        assert struct.unpack_from("<I", osos, usb_rst_addr)[0] == 0xE590204C
        t_usb_rst = syms["hook_usb_bus_reset_flush"]
        b_ur = 0xEA000000 | (((t_usb_rst - (usb_rst_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, usb_rst_addr, b_ur)
        print(f"  BRCH 0x{usb_rst_addr:08x}: 0xe590204c -> 0x{b_ur:08x}  (b hook_usb_bus_reset_flush @ 0x{t_usb_rst:08x})")

        # 2) 0x116918..0x116924 (1 loop in 0x1168b4 when r2!=0: disconnect/suspend/reset EP flush wait)
        ep_wait_addr = 0x00116918
        assert struct.unpack_from("<4I", osos, ep_wait_addr) == (0xE594106C, 0xE5910000, 0xE3500000, 0x1AFFFFFC)
        t_ep_wait = syms["hook_usb_ep_flush_wait"]
        bl_ew = 0xEB000000 | (((t_ep_wait - (ep_wait_addr + 4 + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<4I", osos, ep_wait_addr, 0xE1A00004, bl_ew, 0xE8BD8038, 0xE1A00000)
        print(f"  USB9 0x{ep_wait_addr:08x}: mov r0,r4; bl hook_usb_ep_flush_wait @ 0x{t_ep_wait:08x}; pop {{r3,r4,r5,pc}}")

        # 3) 0x154c20 (1 loop: EP0 SETUP ENDPTFLUSH wait) -> bounded at 100 ms (100,000x measured max 1 us)
        ep0_setup_addr = 0x00154C20
        assert struct.unpack_from("<I", osos, ep0_setup_addr)[0] == 0xE590106C
        t_ep0 = syms["hook_usb_ep0_setup_flush_wait"]
        b_ep0 = 0xEA000000 | (((t_ep0 - (ep0_setup_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, ep0_setup_addr, b_ep0)
        print(f"  USB9 0x{ep0_setup_addr:08x}: b hook_usb_ep0_setup_flush_wait @ 0x{t_ep0:08x} (100ms bound)")

    if "usb_spin_inst" in selected:
        # B09 Step 2: Unbounded duration instrumentation for the 5 dQH-relocation loops ONLY (test build)
        dp1_addr = 0x0014E764
        assert struct.unpack_from("<I", osos, dp1_addr)[0] == 0xE590106C
        t_dp1 = syms["hook_usb_dp_14e764_inst"]
        b_dp1 = 0xEA000000 | (((t_dp1 - (dp1_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, dp1_addr, b_dp1)
        print(f"  INST 0x{dp1_addr:08x}: b hook_usb_dp_14e764_inst @ 0x{t_dp1:08x}")

        dp2_addr = 0x0014EFC0
        assert struct.unpack_from("<4I", osos, dp2_addr) == (0xE594106C, 0xE5910000, 0xE3500000, 0x1AFFFFFC)
        t_dp2 = syms["hook_usb_dp_14efc4_inst"]
        bl_dp2 = 0xEB000000 | (((t_dp2 - (dp2_addr + 4 + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<4I", osos, dp2_addr, 0xE1A00004, bl_dp2, 0xE1A00000, 0xE1A00000)
        print(f"  INST 0x{dp2_addr:08x}: mov r0,r4; bl hook_usb_dp_14efc4_inst @ 0x{t_dp2:08x}")

        dp3_addr = 0x0014F00C
        assert struct.unpack_from("<4I", osos, dp3_addr) == (0xE5941068, 0xE5910000, 0xE3500000, 0x1AFFFFFC)
        t_dp3 = syms["hook_usb_dp_14f010_inst"]
        bl_dp3 = 0xEB000000 | (((t_dp3 - (dp3_addr + 4 + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<4I", osos, dp3_addr, 0xE1A00004, bl_dp3, 0xE1A00000, 0xE1A00000)
        print(f"  INST 0x{dp3_addr:08x}: mov r0,r4; bl hook_usb_dp_14f010_inst @ 0x{t_dp3:08x}")

    if "shuffleliked" in selected or "holdselect" in selected or "crossfade" in selected or "radio" in selected or "compilations" in selected or "fastslide" in selected:
        # Tail-call branch at 0x000c43ac (b 0xc4358 -> b hook_set_menu_mask) to invert spare bits 22/24/25/27 on save
        setmask_addr = 0x000C43AC
        assert struct.unpack_from("<I", osos, setmask_addr)[0] == 0xEAFFFFE9
        t_setmask = syms["hook_set_menu_mask"]
        b_sm = 0xEA000000 | (((t_setmask - (setmask_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, setmask_addr, b_sm)
        print(f"  BRCH 0x{setmask_addr:08x}: 0xeaffffe9 -> 0x{b_sm:08x}  (b hook_set_menu_mask @ 0x{t_setmask:08x})")

        if "hook_reset_menus" in syms:
            # Reset Main Menu ends in b 0xc4358; keep Crossfade and Fast Slide.
            assert struct.unpack_from("<I", osos, 0xB8080)[0] == 0xEA000000 | (((0xC4358 - 0xB8088) >> 2) & 0xFFFFFF)
            b_rm = 0xEA000000 | (((syms["hook_reset_menus"] - 0xB8088) >> 2) & 0xFFFFFF)
            struct.pack_into("<I", osos, 0xB8080, b_rm)
            print(f"  BRCH 0x000b8080: b 0xc4358 -> 0x{b_rm:08x}  (b hook_reset_menus)")

            # Stock holds 2 MB back while the song cache takes every 256 KB
            # piece left, then frees it for everything else. Hold back 3.5 MB:
            # the crossfade arena (1.45 MB) must not come out of stock's share.
            assert struct.unpack_from("<I", osos, 0x31954)[0] == 0xE3A00980  # mov r0, #0x200000
            struct.pack_into("<I", osos, 0x31954, 0xE3A0070E)                # mov r0, #0x380000
            print("  WORD 0x00031954: mov r0, #0x200000 -> #0x380000  (free memory for the arena)")

        # Route custom Settings On/Off toggles (Shuffle Liked 0x7ff9, Hold Select 0x7feb)
        sv_addr = 0x0006FF24
        assert struct.unpack_from("<I", osos, sv_addr)[0] == 0xCA000073  # bgt 0x700f8
        t_sv = syms["hook_setting_val_ext"]
        b_sv = 0xCA000000 | (((t_sv - (sv_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, sv_addr, b_sv)
        print(f"  BRCH 0x{sv_addr:08x}: 0xca000073 -> 0x{b_sv:08x}  (bgt hook_setting_val_ext @ 0x{t_sv:08x})")

        sc_addr = 0x000C5260
        assert struct.unpack_from("<I", osos, sc_addr)[0] == 0xCA000051  # bgt 0xc53ac
        t_sc = syms["hook_setting_click_ext"]
        b_sc = 0xCA000000 | (((t_sc - (sc_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, sc_addr, b_sc)
        print(f"  BRCH 0x{sc_addr:08x}: 0xca000051 -> 0x{b_sc:08x}  (bgt hook_setting_click_ext @ 0x{t_sc:08x})")

    if "shuffleliked" in selected:
        # Hook VM native call dispatchers (0x9026c & 0x902b4: mov pc, ip) to mirror
        # Main Menu visibility updates for Shuffle Liked whenever Shuffle Songs is updated.
        t_vm = syms["hook_vm_native_call"]
        for vm_addr in (0x0009026C, 0x000902B4):
            assert struct.unpack_from("<I", osos, vm_addr)[0] == 0xE1A0F00C  # mov pc, ip
            b_vm = 0xEA000000 | (((t_vm - (vm_addr + 8)) >> 2) & 0xFFFFFF)
            struct.pack_into("<I", osos, vm_addr, b_vm)
            print(f"  BRCH 0x{vm_addr:08x}: 0xe1a0f00c -> 0x{b_vm:08x}  (b hook_vm_native_call @ 0x{t_vm:08x})")

    if "compilations" in selected or "liked" in selected:
        # Hook 0x0007eee4 (b 0x000c44b4 at end of MenuView::ReloadMenu) so Music menu (0x25ee)
        # can be reloaded whenever Preferences menu mask changes (boot load or Settings toggle).
        bm_addr = 0x0007EEE4
        assert struct.unpack_from("<I", osos, bm_addr)[0] == 0xEA011572  # b 0xc44b4
        t_bm = syms["hook_bind_menu"]
        b_bm = 0xEA000000 | (((t_bm - (bm_addr + 8)) >> 2) & 0xFFFFFF)
        struct.pack_into("<I", osos, bm_addr, b_bm)
        print(f"  BRCH 0x{bm_addr:08x}: 0xea011572 -> 0x{b_bm:08x}  (b hook_bind_menu @ 0x{t_bm:08x})")

    if "nootg" in selected:
        # Hide built-in "On-The-Go" entry at the bottom of the Playlists list (View 0x3306, 0x000c8358):
        # Stock calls db->playlists_count (0x6e68c) and subtracts 1 (Master), leaving trailing OTG visible.
        # Subtract 2 (Master + trailing OTG), clamping counts < 2 to 2 so empty Playlists stays 0.
        for addr, exp, new in [
            (0x000C8368, 0xE3500000, 0xE3500002),  # cmp r0, #0 -> cmp r0, #2
            (0x000C8374, 0x03A00001, 0xB3A00002),  # moveq r0, #1 -> movlt r0, #2
            (0x000C8378, 0xE2400001, 0xE2400002),  # sub r0, r0, #1 -> sub r0, r0, #2
        ]:
            assert struct.unpack_from("<I", osos, addr)[0] == exp
            struct.pack_into("<I", osos, addr, new)
        print("  NOOT 0x000c8368..0x000c8378: Playlists VMax count-1 -> count-2 (hide On-The-Go)")

    if args.tag_version:
        assert osos[0x1A0AA8 : 0x1A0AB0] == b"Version\x00"
        osos[0x1A0AA8 : 0x1A0AB0] = b"Gapless\x00"
        print("  TAG  0x001a0aa8: 'Version' -> 'Gapless'")

    # Trim trailing empty partition space past last section (aupd) and repack
    last_end = max(e["file_offset"] + e["length"] for e in entries)
    trimmed_orig = orig_data[: fw_tool.align_up(last_end)]
    repacked = fw_tool.repack_firmware(trimmed_orig, bytes(osos))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(repacked)

    # Save patched osos for disassembly verification
    patched_osos_path = out_path.with_suffix(".osos.bin")
    patched_osos_path.write_bytes(bytes(osos))

    new_entries = fw_tool.parse_directory(repacked)
    new_osos = next(e for e in new_entries if e["id_rev"] == "osos")
    print(f"\nBuilt {out_path} ({len(repacked):,} bytes)")
    print(f"  osos len=0x{new_osos['length']:x} chksum=0x{new_osos['checksum']:08x} ok={new_osos['checksum_ok']}")
    return 0 if new_osos["checksum_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
