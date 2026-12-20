#!/usr/bin/env python3
"""
Modular firmware patcher for iPod Video 5G/5.5G v1.3 (Firmware-13.6.3, vers=0x0000b012).

Applies selected PATCHES= options (word patches and/or compiled C/ARM hooks at 0x00735A00)
to osos inside the supplied partition, verifies every original instruction before patching,
updates the PortalPlayer 32-bit additive checksum, and writes a rebuilt image.
"""

import argparse
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT.parent))
import fw_tool  # noqa: E402

PATCH_BASE = 0x00735A00
PATCH_MAX_LEN = 0x00020000
OSOS_GROW_BYTES = 0x00020000  # +128 KB appended to osos; rsrc & aupd shifted forward by +128 KB

# Word patches: (osos_offset, orig_word, new_word, description)
WORD_PATCHES: dict[str, list[tuple[int, int, int, str]]] = {
    "main_playlists": [
        # Str 0x63ac passes the saved DB row to Str 0x6425. Tag it through
        # the provider's row+1 so hook_mpl_title skips visible-row mapping.
        (0x1E8604, 0x11A03000, 0x13803102, "Playlist header: orrne r3, r0, #0x80000000"),
    ],
    "art_nowait": [
        (
            0x205540,
            0xE59F0418,  # ldr r0, [pc, #0x418] (=0x5dc = 1500 ms)
            0xE3A00000,  # mov r0, #0 (cooperative yield)
            "ArtworkLoadTask: remove 1500 ms cold-disk spin-up sleep",
        ),
        (
            0x205804,
            0xE3A00019,  # mov r0, #0x19 (25 ms)
            0xE3A00000,  # mov r0, #0
            "ArtworkLoadTask: remove 25 ms post-open sleep",
        ),
        (
            0x205858,
            0xE3A00019,  # mov r0, #0x19 (25 ms)
            0xE3A00000,  # mov r0, #0
            "ArtworkLoadTask: remove 25 ms post-seek sleep",
        ),
        (
            0x205930,
            0xE3A00019,  # mov r0, #0x19 (25 ms)
            0xE3A00000,  # mov r0, #0
            "ArtworkLoadTask: remove 25 ms post-read sleep",
        ),
    ],
    "art_fast_poll": [
        (
            0x1EC51C,
            0xE3A01F7D,  # mov r1, #0x1f4 (500 ms)
            0xE3A01064,  # mov r1, #0x64 (100 ms)
            "NowPlaying: shorten periodic artwork-pending poll timer 500 ms -> 100 ms",
        ),
    ],
    "art_cache": [
        (
            0x206B84,
            0xE3A01601,  # mov r1, #0x100000 (1 MB)
            0xE3A01501,  # mov r1, #0x400000 (4 MB)
            "ArtworkManager::Start: bump cache budget 1 MB -> 4 MB (64 MB 5.5G)",
        ),
        (
            0x206DC0,
            0xE3A00601,  # mov r0, #0x100000 (1 MB)
            0xE3A00501,  # mov r0, #0x400000 (4 MB)
            "ArtworkManager::ctor: bump cache pool reservation 1 MB -> 4 MB (64 MB 5.5G)",
        ),
    ],
    "art_prio": [
        (
            0x205D28,
            0xE3A03020,  # mov r3, #0x20 (RTOS level 4)
            0xE3A03040,  # mov r3, #0x40 (RTOS level 5, below ATA 0xc0)
            "ArtworkLoadTask: raise RTOS priority 0x20 (level 4) -> 0x40 (level 5)",
        ),
    ],
    "nootg": [
        (
            0x1EA670,
            0xE3500000,  # cmp r0, #0
            0xE3500002,  # cmp r0, #2
            "Playlists VMax (View 0x6387): clamp count < 2 to hide Master + On-The-Go",
        ),
        (
            0x1EA678,
            0x03A00001,  # moveq r0, #1
            0xB3A00002,  # movlt r0, #2
            "Playlists VMax (View 0x6387): movlt r0, #2",
        ),
        (
            0x1EA67C,
            0xE2400001,  # sub r0, r0, #1
            0xE2400002,  # sub r0, r0, #2
            "Playlists VMax (View 0x6387): subtract 2 (Master + trailing On-The-Go)",
        ),
    ],
    "fast_blit": [
        (
            0x11DB6C,
            0xB4961004,  # ldrlt r1, [r6], #4
            0xEA000002,  # b 0x11db7c (skip replaced single-word loop after BL)
            "BitBlt aligned row copy: branch past replaced 1-word loop",
        ),
    ],
    "boot_guard": [
        (
            0x0F23B0,
            0xEBFEB86E,  # bl 0xa0570 (COP fault infinite spin)
            0xEAFC3C9E,  # b 0x1630 (STOCK_REBOOT -> Disk Mode when armed)
            "COP fatal fault handler: soft-reboot instead of infinite spin",
        ),
    ],
    "menu_cleanup": [
        (
            0x0D0C24,
            0x0A000008,  # beq 0xd0c4c (skip compilation grouping when prefs+0xb50==0)
            0xE1A00000,  # nop (keep compilation grouping always active)
            "DB Artists query: keep compilation grouping active regardless of Compilations menu item",
        ),
        (
            0x09C228,
            0xE5D00B50,  # ldrb r0, [r0, #0xb50] (Preferences::GetCompilations)
            0xE3A00000,  # mov r0, #0 (keep Music > Compilations menu item permanently hidden)
            "Preferences::GetCompilations: return 0 so stock never unhides Music > Compilations",
        ),
        (
            0x190C98,
            0xE25CC099,  # subs ip, ip, #0x99
            0xE24CC099,  # sub ip, ip, #0x99
            "SettingsHandler::GetValue: enable setting IDs 0x5f9a..0x5f9d (Podcasts/Composers)",
        ),
        (
            0x190C9C,
            0x124ECC5F,  # subne ip, lr, #0x5f00
            0xE35C0005,  # cmp ip, #5 (0x5f99..0x5f9e)
            "SettingsHandler::GetValue: range check 0x5f99..0x5f9e",
        ),
        (
            0x190CA0,
            0x125CC09E,  # subsne ip, ip, #0x9e
            0xE1A00000,  # nop
            "SettingsHandler::GetValue: nop",
        ),
        (
            0x190CA4,
            0x1A000321,  # bne 0x191930
            0x8A000321,  # bhi 0x191930
            "SettingsHandler::GetValue: branch if > 0x5f9e",
        ),
        (
            0x191ADC,
            0xE25CC09E,  # subs ip, ip, #0x9e
            0xE24CC09A,  # sub ip, ip, #0x9a
            "SettingsHandler::SetValue: enable setting IDs 0x5f9a..0x5f9d (Podcasts/Composers)",
        ),
        (
            0x191AE0,
            0x1249CC5F,  # subne ip, r9, #0x5f00
            0xE35C0005,  # cmp ip, #5 (0x5f9a..0x5f9f)
            "SettingsHandler::SetValue: range check 0x5f9a..0x5f9f",
        ),
        (
            0x191AE4,
            0x125CC09F,  # subsne ip, ip, #0x9f
            0xE1A00000,  # nop
            "SettingsHandler::SetValue: nop",
        ),
        (
            0x191AE8,
            0x0A00031C,  # beq 0x192760
            0x9A00031C,  # bls 0x192760
            "SettingsHandler::SetValue: dispatch 0x5f9a..0x5f9f to SetMainMenuItemVis",
        ),
    ],
    "hide_nonmusic": [
        (
            0x0AF89C,
            0x0E180201,  # stock default prefs+0xb34 (Music, Extras, Shuffle Songs, Photos, Search, Videos, internal)
            0x0A080001,  # clear Extras (bit 9), Photos (bit 20), Videos (bit 26) in fresh/reset Preferences
            "Preferences default Main Menu mask: hide Extras, Photos, and Videos by default",
        ),
    ],
    "ui_60fps": [
        (
            0x2028C0,
            0xE59D1044,  # ldr r1, [sp, #68] (stock ~30 ms slide timer)
            0xE3A0100E,  # mov r1, #14 (14 ms frame pacing -> ~41 fps hardware ceiling)
            "SlideView::Start: lower slide frame-pacing timer to 14 ms (1 LCD refresh)",
        ),
    ],
    "fast_slide": [
        (
            0x2023AC,
            0xE59D7048,  # ldr r7, [sp, #72] (stock 300 ms slide duration)
            0xE3A07096,  # mov r7, #150 (150 ms slide duration)
            "SlideView::Start: shorten menu slide animation duration 300 ms -> 150 ms",
        ),
    ],
    "pcm_ring64": [
        (0x1C71A0, 0xE3500020, 0xE3500040, "PCMQueue::Init: raise descriptor clamp 32 -> 64"),
        (0x1C71AC, 0x83A00020, 0x83A00040, "PCMQueue::Init: movhi r0, #64"),
        (0x1C6E14, 0xE3A01010, 0xE3A01040, "PCMQueue::Configure: raise active_slots 16 -> 64"),
        (0x1C6E24, 0xE1A00220, 0xE1A00320, "PCMQueue::Configure: slot_stride = 262144 >> 6 (4096 B, 64*4096 = 256 KB)"),
        (0x1C6E28, 0xE1A01207, 0xE1A01307, "PCMQueue::Configure: total_bytes = chunk_size << 6 (chunk_size * 64)"),
    ],
    "crossfade": [
        (0x1C71A0, 0xE3500020, 0xE3500040, "PCMQueue::Init: raise descriptor clamp 32 -> 64"),
        (0x1C71AC, 0x83A00020, 0x83A00040, "PCMQueue::Init: movhi r0, #64"),
        (0x7338E4, 0x159F22D8, 0xE59F22D8, "GetPlayPositionSamples (IRAM 0x4001db18): ldr r2, [pc, #0x2d8] (0x14937148)"),
        (0x7338F0, 0x03A02701, 0x09121008, "GetPlayPositionSamples (IRAM 0x4001db24): ldmdbeq r2, {r3, ip} (buf_start, buf_end)"),
        (0x7338F4, 0xE1500001, 0x004C2003, "GetPlayPositionSamples (IRAM 0x4001db28): subeq r2, ip, r3 (dynamic wrap modulus)"),
        (0x7338F8, 0x20400001, 0xE1500001, "GetPlayPositionSamples (IRAM 0x4001db2c): cmp r0, r1"),
        (0x7338FC, 0x20420000, 0xE0410000, "GetPlayPositionSamples (IRAM 0x4001db30): sub r0, r1, r0"),
        (0x733900, 0x30410000, 0x20800002, "GetPlayPositionSamples (IRAM 0x4001db34): addhs r0, r0, r2"),
        (0x1C6E20, 0xE584101C, 0xE1A01007, "PCMQueue::Configure: mov r1, r7 (chunk_size arg for hook_pcmq_set_slots)"),
        (0x1C6E24, 0xE1A00220, 0xE1A02004, "PCMQueue::Configure: mov r2, r4 (pcmq arg for hook_pcmq_set_slots)"),
        (0x1C6E38, 0xE5841028, 0xE1A00000, "PCMQueue::Configure: nop (total_bytes written inside hook_pcmq_set_slots)"),
        (0x23FDFC, 0xE5C400C8, 0xE1A00000, "TPCMQUEUE: nop unconditional strb #0, [tpcmq+0xc8] (managed by hook_xfade_advance)"),
    ],
    "liked": [
        (
            0x190C44,
            0xE350000A,  # cmp r0, #10 (0x5f85..0x5f8f)
            0xE350000D,  # cmp r0, #13 (extend to include 0x5f90 Liked & 0x5f92 Hold Select)
            "SettingsHandler::GetValue: enable setting ID 0x5f90 (Liked On/Off)",
        ),
        (
            0x191AA4,
            0xEA00034E,  # b 0x1927e4 (unused)
            0xEA00032D,  # b 0x192760 (Main Menu bool toggle handler)
            "SettingsHandler::SetValue: enable setting ID 0x5f90 (Liked On/Off)",
        ),
    ],
    "holdselect": [
        (
            0x190C44,
            0xE350000A,  # cmp r0, #10 (0x5f85..0x5f8f)
            0xE350000D,  # cmp r0, #13 (extend to include 0x5f90 Liked & 0x5f91 stock)
            "SettingsHandler::GetValue: enable setting ID 0x5f90..0x5f92",
        ),
        (
            0x191454,
            0x00005F91,  # binary search pivot 0x5f91 -> 0x5f92 so 0x5f92 hits beq 0x190ca8 (and 0x5f91 hits 0x190c3c<=13)
            0x00005F92,
            "SettingsHandler::GetValue: raise pivot 0x5f91 -> 0x5f92 (Hold Select On/Off)",
        ),
        (
            0x191AAC,
            0xEA00034C,  # b 0x1927e4 (unused)
            0xEA00032B,  # b 0x192760 (Main Menu bool toggle handler)
            "SettingsHandler::SetValue: enable setting ID 0x5f92 (Hold Select On/Off)",
        ),
    ],
    "shuffleliked": [
        (
            0x190C28,
            0xEA000340,  # b 0x191930 (unused)
            0xEA00001E,  # b 0x190ca8 (Main Menu bool getter)
            "SettingsHandler::GetValue: enable setting ID 0x5f7f (Shuffle Liked On/Off)",
        ),
        (
            0x191A40,
            0xEA000367,  # b 0x1927e4 (unused)
            0xEA000346,  # b 0x192760 (Main Menu bool toggle handler)
            "SettingsHandler::SetValue: enable setting ID 0x5f7f (Shuffle Liked On/Off)",
        ),
    ],
    "nowplaying_star": [
        # The middle body ends at the bottom container's top (exclusive).
        # Leave row 178 for the native frame and keep both song bars at y=197.
        (0x4E3730, 73, 61, "NowPlaying 0xfea8 bottom container height: 73 -> 61 [179,240)"),
        (0x4DEF04, 19, 18, "NowPlaying 0x5fdd left cap top"),
        (0x4DEF6C, 19, 18, "NowPlaying 0x5fdd fill top"),
        (0x4DEFDC, 19, 18, "NowPlaying 0x5fdd right cap top"),
        (0x4DF4F4, 19, 18, "NowPlaying 0x5fe3 left cap top"),
        (0x4DF55C, 19, 18, "NowPlaying 0x5fe3 fill top"),
        (0x4DF5CC, 19, 18, "NowPlaying 0x5fe3 right cap top"),
        (0x4E3790, 37, 13, "NowPlaying 0xfea9 middle body top: 37 -> 13 [37,179)"),
        (0x4E3BBC, 3, 4, "NowPlaying 0xfe9c ArtBox top: 3 -> 4 [41,179)"),
        (0x4E3E84, 3, 4, "NowPlaying 0x63b6 alternate ArtBox top: 3 -> 4 [41,179)"),
        # Both normal ArtBoxes own Draw 0x63c7. Offset each sibling gap to keep text fixed.
        (0x4E3BC8, 0x0000000F, 0x00000011, "NowPlaying 0xfe9c ArtBox frame left: 15 -> 17"),
        (0x4E3C1C, 0x0000000F, 0x00000015, "NowPlaying 0x63bd Title top: 15 -> 21 (y=58..80, text block centered on art)"),
        (0x4E3C28, 0x0000000F, 0x00000008, "NowPlaying 0x63bd Title left gap: 15 -> 8 (native 138px ArtBox, text x=163)"),
        (0x4E3C34, 0x0000001C, 0x00000017, "NowPlaying 0x63bd Title height: 28 -> 23 (y=58..80)"),
        (0x4E3C40, 0xFFFFFFF1, 0xFFFFFFF6, "NowPlaying 0x63bd Title right margin: -15 -> -10 (x=163..310)"),
        (0x4E3CA4, 0x0000001C, 0x00000015, "NowPlaying 0x63be Artist height: 28 -> 21 (y=81..101)"),
        (0x4E3CBC, 0x5E9E0000, 0x5E970000, "NowPlaying 0x63be Artist font: 18px 0x5e9e -> 14px 0x5e97"),
        (0x4E3D04, 0x0000001C, 0x00000015, "NowPlaying 0x63bf Album height: 28 -> 21 (y=102..122)"),
        (0x4E3D1C, 0x5E9E0000, 0x5E970000, "NowPlaying 0x63bf Album font: 18px 0x5e9e -> 14px 0x5e97"),
        (0x4E3E90, 0x0000000F, 0x00000011, "NowPlaying 0x63b6 alternate ArtBox frame left: 15 -> 17"),
        (0x4E3EF0, 0x0000000F, 0x0000000D, "NowPlaying 0x5a01 alternate title left gap: 15 -> 13"),
        (0x4E34B0, 0x0000000D, 0x00000078, "NowPlaying 0x63c3 N-of-M top: 13 -> 120 (y=147..157, even pitch below stars)"),
        (0x4E34BC, 0x0000000F, 0x000000A3, "NowPlaying 0x63c3 N-of-M left: 15 -> 163 (x=163)"),
        (0x4E34E0, 0x5E9F0000, 0x5E970000, "NowPlaying 0x63c3 N-of-M font: 18px 0x5e9f -> 14px 0x5e97"),
        (0x4E35EC, 0xFFFFFFF1, 0xFFFFFE70, "NowPlaying 0x5fcc body Shuffle right margin: -15 -> -400 (moved to title bar)"),
        (0x1EB320, 0xE3A01007, 0xE3A01008, "NowPlaying art fetch: mov r1, #7 -> mov r1, #8 (200x200 ithmb)"),
    ],
}

# Required boot hook whenever any C/ARM patch is active
COMMON_BL_HOOKS: list[tuple[int, int, str, str]] = [
    (0x186B84, 0xEBFE571F, "hook_boot_init", "Boot init (ATAWorkLoopTask): pure pass-through to stock 0x11c808"),
    (0x09EEB8, 0xEBFFCEA2, "hook_about_version", "Settings > About: append Snappy version tag to stock 1.3 string"),
]

# BL hook patches: (osos_offset, orig_word, symbol_name, description)
BL_HOOKS: dict[str, list[tuple[int, int, str, str]]] = {
    "album_rows": [
        (0x1E90E0, 0xE2800001, "hook_albrows_count", "Albums model: conditional All before count notification"),
        (0x1EC9CC, 0xE1580000, "hook_albrows_title", "Album title and QuickNav: translate visible row"),
        (0x1E8E38, 0xE3550000, "hook_albrows_select", "Albums Select: translate after saving visible row"),
    ],
    "main_playlists": [
        (0x1EA66C, 0xEBFACE65, "hook_mpl_count", "Playlists VMax: count prefix matches"),
        (0x1EC914, 0xEBFAC19D, "hook_mpl_title", "Playlists title: map prefix row"),
    ],
    "input_legacy_control": [],
    "live_fb": [
        (0x0C9548, 0xE5964020, "hook_input_buttons", "Compose synthetic and physical button masks before stock edge detection"),
        (0x2855BC, 0xEBF884D8, "hook_input_wait", "USB mailbox: consume in stock hardware input task after its semaphore wait"),
        (0x18424C, 0xEBFE91B9, "hook_scsi_exec", "USB SCSI: read-only vendor F7 52 SDRAM dump (live screenshots)"),
    ],
    "vrec": [
        (0x18424C, 0xEBFE91B9, "hook_scsi_exec", "USB SCSI: test-only VREC SDRAM video recorder + F7 52 dump"),
        (0x1ECC58, 0xEBFFF358, "hook_vrec_utf16_to_utf8", "VREC micro-profile: time UTF-16->UTF-8 conversion inside GetRowText"),
    ],
    "batprof": [
        (0x18424C, 0xEBFE91B9, "hook_scsi_exec", "USB SCSI: test-only battery-impact profiler (F7 42 B) + F7 52 dump"),
    ],
    "pcm_ring64": [
        (0x23FD48, 0xEB002B7E, "hook_ring_probe_pcm", "TPCMQUEUE: passive Stage-1 64-slot ring timing probe (crossfade Off)"),
    ],
    "crossfade": [
        (0x0ACB00, 0xEB018513, "hook_native_gapless_count", "Player native gapless command: replace stale AAC frame count without database writes"),
        (0x0AC228, 0xEB0000A5, "hook_xfade_natural_next", "Natural playlist advance: scope tail ownership independently of tply"),
        (0x151B08, 0xEBFFFF60, "hook_ui_dispatch_ev", "UI EventManager loop: real UI-up gate before crossfade activation"),
        (0x23F918, 0xEBFE1E07, "hook_pcmq_init", "TPCMQueue::Init: inert stock wrapper (zero pre-UI-up allocations)"),
        (0x1C6E28, 0xE1A01207, "hook_pcmq_set_slots", "PCMQueue::Configure: 16 slots when Crossfade Off, 64 slots when On"),
        (0x1D6030, 0xEBFAB945, "hook_xfade_dma_reclaim", "I2S completion callback: reclaim hardware slot + contiguous SW-captured slots"),
        (0x24A280, 0xEBFCB700, "hook_xfade_cross_codec", "Audio::PlayWithCodec: seamless cross-codec crossfade without StopAndDrain"),
        (0x24A9FC, 0xEB00028F, "hook_xfade_audio_eof", "Audio::OnTrackDecodeEnd: latch exact remaining Track A slots/bytes in PCMQueue"),
        (0x24A774, 0xEBFFD1E0, "hook_xfade_set_chunk", "Audio::PlayWithCodec: restore cross-codec state after Track B chunk config"),
        (0x23FD1C, 0xEBF9121E, "hook_xfade_acquire_slot", "TPCMQUEUE: guard empty-slot wakeups & track exact Track A -> Track B slot boundary"),
        (0x23FD48, 0xEB002B7E, "hook_xfade_pcm", "TPCMQUEUE: non-blocking sliding-window crossfade capture & equal-power mix"),
        (0x23FDC0, 0xEBFFFD9F, "hook_xfade_submit_dma", "TPCMQUEUE: retire SW-captured tail slots without DMA submission"),
        (0x23FDF4, 0xEB002703, "hook_xfade_advance", "TPCMQUEUE: per-chunk sample-counter advance & continuous I2S DMA top-up"),
    ],
    "harness": [
        (0x0C9548, 0xE5964020, "hook_input_buttons", "Compose synthetic and physical button masks before stock edge detection"),
        (0x2855BC, 0xEBF884D8, "hook_input_wait", "USB mailbox: stock hardware input task consumer"),
        (0x18424C, 0xEBFE91B9, "hook_scsi_exec", "USB SCSI: read-only vendor F7 52 SDRAM dump"),
        (0x1EB340, 0xEB0067EA, "hook_art_req", "NowPlaying: log artwork request miss/hit"),
        (0x205544, 0xEBFC5D2C, "hook_art_spinwait", "ArtworkLoadTask: log cold-disk spin-up sleep"),
        (0x205890, 0xEB007F3F, "hook_art_read", "ArtworkLoadTask: log .ithmb read timing"),
        (0x1EB464, 0xEB006A06, "hook_art_drawn", "NowPlaying: log artwork blit to LCD"),
        (0x2054FC, 0xEB0004D7, "hook_art_wake", "ArtworkLoadTask: log wake + ArtworkDB drain"),
        (0x24AB20, 0xEBFFD66D, "hook_audio_start", "AudioEngine: log StartDMAPlayback"),
    ],
    "holdselect": [
        (0x1AC04C, 0xEBFE960F, "hook_hold_post_event", "Key-hold: allow Select kP&H to UI thread for pop-up menu"),
        (0x0ADB08, 0xEB03F9A2, "hook_hw_key", "HW key: consume Select release after hold-Select"),
        (0x104F30, 0xEBFEC60E, "hook_queue_track", "Queue append: never duplicate a track into its own library (Play Counts row mismatch)"),
        (0x092C28, 0xEB02059E, "hook_filter_track", "DB FilterTrack caller 1 (Browse Artist/Album filter)"),
        (0x093994, 0xEB020243, "hook_filter_track", "DB FilterTrack caller 2"),
        (0x0CC8C4, 0xEB011E77, "hook_filter_track", "DB FilterTrack caller 3"),
        (0x0D0B20, 0xEB010DE0, "hook_filter_track", "DB FilterTrack caller 4"),
        (0x0E4644, 0xEB00BF17, "hook_filter_track", "DB FilterTrack caller 5"),
    ],
    "nootg": [
        (0x1AC04C, 0xEBFE960F, "hook_hold_post_event", "Key-hold: suppress Select kP&H (no OTG creation)"),
        (0x0ADB08, 0xEB03F9A2, "hook_hw_key", "HW key: consume Select release after hold-Select"),
    ],
    "liked": [
        (0x092C28, 0xEB02059E, "hook_filter_track", "DB FilterTrack caller 1 (Music > Liked live 5-star filter)"),
        (0x093994, 0xEB020243, "hook_filter_track", "DB FilterTrack caller 2"),
        (0x0CC8C4, 0xEB011E77, "hook_filter_track", "DB FilterTrack caller 3"),
        (0x0D0B20, 0xEB010DE0, "hook_filter_track", "DB FilterTrack caller 4"),
        (0x0E4644, 0xEB00BF17, "hook_filter_track", "DB FilterTrack caller 5"),
    ],
    "shuffleliked": [
        (0x092C28, 0xEB02059E, "hook_filter_track", "DB FilterTrack caller 1 (Shuffle Liked live 5-star filter)"),
        (0x093994, 0xEB020243, "hook_filter_track", "DB FilterTrack caller 2"),
        (0x0CC8C4, 0xEB011E77, "hook_filter_track", "DB FilterTrack caller 3"),
        (0x0D0B20, 0xEB010DE0, "hook_filter_track", "DB FilterTrack caller 4"),
        (0x0E4644, 0xEB00BF17, "hook_filter_track", "DB FilterTrack caller 5"),
    ],
    "fast_blit": [
        (0x11DB68, 0xE150000A, "hook_fast_bitblt_row", "BitBlt aligned row copy: 8-word LDMIA/STMIA burst loop"),
    ],
    "boot_guard": [
        (0x0002DC, 0xEB000013, "hook_boot_guard_early", "Reset: pure pass-through to stock 0x000330"),
        (0x151B08, 0xEBFFFF60, "hook_ui_dispatch_ev", "UI EventManager loop: post-UI latch & RAM Preferences Crossfade sync"),
        (0x289E94, 0xEBFFB4A3, "hook_irq_dispatch", "CPU IRQ dispatch: pure pass-through to stock 0x277128"),
        (0x18424C, 0xEBFE91B9, "hook_scsi_exec", "USB SCSI: software Disk Mode reboot (F7 42 R) always available in releases"),
    ],
    "nowplaying_star": [
        (0x141F2C, 0xE895100E, "hook_np_window_paint", "Window Update: native NP paint transaction including non-container paths"),
        (0x1EB464, 0xEB006A06, "hook_np_art_blit", "NowPlaying: downscale 200x200 ithmb to 136x136 for Classic layout"),
        (0x1EB58C, 0xEBFD4037, "hook_np_art_placeholder", "NowPlaying: size artwork placeholder to 136x136"),
    ],
    "fast_queue": [
        (0x0938BC, 0xEB004E4F, "hook_fq_enter", "DB_BuildQueue: enter bulk queue build (defer per-insert 48-slot cache clear)"),
        (0x0D671C, 0xEB00F428, "hook_fq_clear48", "PlaylistItem::Link: clear 48-slot cache once per bulk build; untouched for single adds"),
    ],
    "albums_cache": [
        (0x091574, 0xEB0047B5, "hook_91574_clr_albums", "DB::SelectPlaylist (same playlist): preserve All-Albums cache (db+0xc60) when stamp matches"),
        (0x09DEB0, 0xEB00CA55, "hook_9deb0_albums_query", "DB::GetAlbumCount: record explicit invalidation stamp after All-Albums query"),
        (0x09DF14, 0xEB011997, "hook_alb_db_load", "DB_LoadITunesDB: bump monotonic DB load-generation counter and invalidate stamp"),
        (0x0B50BC, 0xEBFFB8E3, "hook_alb_db_close_clr", "DB_Close: bump monotonic DB load-generation counter and clear Albums cache"),
        (0x1670F0, 0xEBFCF0D6, "hook_alb_prefs_clr", "Prefs/Menu/Compilations/Sort change: bump prefs-generation counter and clear Albums cache"),
    ],
    "album_artist": [
        (0x09DEB0, 0xEB00CA55, "hook_9deb0_albums_query", "DB::GetAlbumCount: unified collation for top-level Albums + year sort for Artist->Albums"),
        (0x09DED4, 0xEB00CA4C, "hook_9ded4_artists_query", "DB::GetArtistCount: build Artists from distinct album_artist (fallback to artist), unified collation"),
        (0x114354, 0xEBFE2D6A, "hook_tr_get_eff_artist", "DB_FilterTrack (Artist filter): match effective album_artist (MHOD 22 -> fallback MHOD 4)"),
    ],
    "fast_scroll": [
        (0x141F04, 0xEB033E83, "hook_update_fillwhite", "Window::Update: delta-row SDRAM shift + partial FillWhite on list scroll"),
    ],
}

# Unconditional ARM branch (B) hooks: (osos_offset, orig_word, symbol_name, description)
B_HOOKS: dict[str, list[tuple[int, int, str, str]]] = {
    "nowplaying_star": [
        (0x17E7A4, 0xE92D4070, "hook_np_view_paint", "Container Paint: native NP surface stars after traversal"),
    ],
    "holdselect": [
        (0x21F254, 0xE92D40F8, "hook_get_resource", "ResourceMgr::GetResource: inject Hold-Select 3-item pop-up menu, strings & Settings toggle"),
        (0x22D608, 0xEAFC3FC5, "hook_dispatch_cmd", "Menu command dispatch: handle Like/Unlike, Browse Artist, Browse Album"),
        (0x193470, 0xE92D4070, "hook_get_main_menu_vis", "SettingsHandler::GetMainMenuItemVis: bit 31 (default On) for Hold Select"),
        (0x19351C, 0xE92D41F0, "hook_set_main_menu_vis", "SettingsHandler::SetMainMenuItemVis: persist Hold Select On/Off in Preferences"),
    ],
    "liked": [
        (0x21F254, 0xE92D40F8, "hook_get_resource", "ResourceMgr::GetResource: inject Music > Liked & Settings > Liked toggle"),
        (0x22D608, 0xEAFC3FC5, "hook_dispatch_cmd", "Menu command dispatch: toggle 5-star filter & clear DB caches"),
        (0x193470, 0xE92D4070, "hook_get_main_menu_vis", "SettingsHandler::GetMainMenuItemVis: bit 30 (default On) for Liked"),
        (0x19351C, 0xE92D41F0, "hook_set_main_menu_vis", "SettingsHandler::SetMainMenuItemVis: persist Liked On/Off in Preferences"),
    ],
    "shuffleliked": [
        (0x21F254, 0xE92D40F8, "hook_get_resource", "ResourceMgr::GetResource: inject Main Menu > Shuffle Liked & Settings > Main Menu toggle"),
        (0x22D608, 0xEAFC3FC5, "hook_dispatch_cmd", "Menu command dispatch: toggle 5-star filter & clear DB caches"),
        (0x193470, 0xE92D4070, "hook_get_main_menu_vis", "SettingsHandler::GetMainMenuItemVis: bit 29 (default On) for Shuffle Liked"),
        (0x19351C, 0xE92D41F0, "hook_set_main_menu_vis", "SettingsHandler::SetMainMenuItemVis: persist Shuffle Liked On/Off in Preferences"),
    ],
    "loudness": [
        (0x10F428, 0xE92D4070, "hook_update_soundcheck", "Player::UpdateSoundCheck: automatic album gain in album order, track gain otherwise"),
    ],
    "menu_cleanup": [
        (0x21F254, 0xE92D40F8, "hook_get_resource", "ResourceMgr::GetResource: remove Compilations, hide Podcasts/Composers by default + Settings toggles"),
        (0x193470, 0xE92D4070, "hook_get_main_menu_vis", "SettingsHandler::GetMainMenuItemVis: bits 27/28 (default Off) for Composers/Podcasts"),
        (0x19351C, 0xE92D41F0, "hook_set_main_menu_vis", "SettingsHandler::SetMainMenuItemVis: persist Podcasts/Composers On/Off + live Music menu update"),
    ],
    "hide_nonmusic": [
        (0x21F254, 0xE92D40F8, "hook_get_resource", "ResourceMgr::GetResource: hide Music > Audiobooks by default"),
        (0x193470, 0xE92D4070, "hook_get_main_menu_vis", "SettingsHandler::GetMainMenuItemVis: one-time default-Off migration for non-music items"),
        (0x19351C, 0xE92D41F0, "hook_set_main_menu_vis", "SettingsHandler::SetMainMenuItemVis: sync Settings > Main Menu > Audiobooks with Music > Audiobooks"),
    ],
    "radio": [
        (0x21F254, 0xE92D40F8, "hook_get_resource", "ResourceMgr::GetResource: inject Start Radio in Hold-Select pop-up & Settings"),
        (0x22D608, 0xE92D41F0, "hook_dispatch_cmd", "Menu command dispatch: handle Start Radio"),
        (0x193470, 0xE92D4070, "hook_get_main_menu_vis", "SettingsHandler::GetMainMenuItemVis: bit 3 inverted (default On) for Start Radio"),
        (0x19351C, 0xE92D41F0, "hook_set_main_menu_vis", "SettingsHandler::SetMainMenuItemVis: persist Start Radio On/Off in Preferences"),
    ],
    "fast_queue": [
        (0x093A18, 0xEA009940, "hook_fq_exit", "DB_BuildQueue: exit bulk queue build"),
    ],
    "collation": [
        (0x092454, 0xE92D4030, "hook_coll_cmp_092454", "UTF-16 collation fast-path: register-resident leaf compare with inlined 0x2542b0"),
    ],
    "fast_draw": [
        (0x121268, 0xE3550000, "hook_fast_fillrect_copy", "FillRect copy mode (0/4): 8-word STMIA burst fill + hoisted edge masks"),
        (0x109B24, 0xE3550000, "hook_fast_glyph_or", "4bpp->RGB565 glyph blit OR mode (1): zero-spill pair loop + transparent skip"),
        (0x109C2C, 0xE3550000, "hook_fast_glyph_and", "4bpp->RGB565 glyph blit AND mode (2): zero-spill pair loop + transparent skip"),
    ],
    "album_artist": [
        (0x0D7EA0, 0xEA0000D1, "hook_mhod22_parse", "iTunesDB mhod type 22: intern Album Artist into track+0x30 / pool+0xe0"),
    ],
    "boot_guard": [
        (0x24D268, 0xEAFF4F54, "hook_usb_reset_flush", "VID-12: bound USB reset ENDPTFLUSH/STAT/PRIME spins to 10 ms + give-up fallback"),
    ],
    "crossfade": [
        (0x24B530, 0xEAFFCE71, "hook_xfade_set_chunk", "Audio::StartFreshTrack: wrap TPCMQueue::SetFormatAndChunk"),
        (0x1E7748, 0xE5D014F6, "hook_np_position", "NowPlaying: bounded UI time during tail capture and overlap"),
        (0x1E9BD4, 0xE5D014F6, "hook_np_position", "NowPlaying scrubber: use the same bounded UI time"),
        (0x1E91F4, 0xE590001C, "hook_np_play_position", "NowPlaying playback property: use the same bounded UI time"),
    ],
    "vrec": [],
    "batprof": [
        (0x0A058C, 0xE59F1010, "hook_bat_cpu_sleep", "Battery profiler: time PP5022 CPU_Sleep (0x60007000) idle loop"),
    ],
}

# Absolute function pointer patches (vtable slots): (osos_offset, orig_ptr, symbol_name, description)
PTR_HOOKS: dict[str, list[tuple[int, int, str, str]]] = {
    "holdselect": [
        (0x670F84, 0x001EEB54, "hook_nowplaying_event", "NowPlaying vtable +0x30: open Hold-Select pop-up menu"),
        (0x2A9BC8, 0x0013D4F8, "hook_kph_ui_handler", "UI-thread 'kP&H' table entry: Music > Songs 500 ms Hold-Select pop-up"),
        (0x671544, 0x001F17D8, "hook_songlist_hold_select", "SongListView vtable +0x124: open Hold-Select pop-up menu"),
        (0x671CE4, 0x001F89B0, "hook_nop_hold_select", "AlbumListView vtable +0x124: suppress On-The-Go add"),
        (0x670D68, 0x001E2444, "hook_nop_hold_select", "SearchResultsView vtable +0x124: suppress On-The-Go add"),
    ],
    "nowplaying_star": [
        (0x17EF8C, 0x0017EF98, "hook_lcd_blit", "LCD_BlitRect ptr: stock submission and existing titlebar icons; stars belong to native paint"),
    ],
    "liked": [
        (0x673494, 0x002070F0, "hook_res_alias_set", "ResMgr::SetAlias (vtable +0x6c): map header slot 0x5fbc -> STR_LIKED_ID / STR_RECENTLY_ADDED_ID only"),
    ],
    "album_artist": [],
    "main_playlists": [
        (0x4FCD60, 0x001E7E34, "hook_mpl_select", "Playlists script: select mapped row"),
    ],
    "fast_scroll": [
        (0x66B6B0, 0x0017F6A4, "hook_quicknav_set", "QuickNav: skip redundant 4x NotifyChanged broadcasts when overlay is already hidden"),
        (0x66B7F0, 0x0017F6A4, "hook_quicknav_set", "QuickNav: skip redundant 4x NotifyChanged broadcasts when overlay is already hidden"),
        (0x6671E8, 0x0023B024, "hook_menulist_paint", "PixoMenuList::Paint: clip to delta-row dirty band on scroll"),
        (0x6772FC, 0x0023B024, "hook_menulist_paint", "PixoMenuList::Paint: clip to delta-row dirty band on scroll"),
        (0x677624, 0x0023B024, "hook_menulist_paint", "PixoMenuList::Paint: clip to delta-row dirty band on scroll"),
    ],
    "live_fb": [],
    "album_rows": [
        (0x677384, 0x00239AAC, "hook_albums_bind", "Albums list (0x7802 under 0x5fae) +0xf4: 54 px row templates"),
        (0x66B548, 0x0017E7A4, "hook_albrows_row_paint", "List row template class 0x1780 +0x6c: album-artist line (0x6382 guarded)"),
    ],
    "boot_guard": [],
    "vrec": [
        (0x670FC8, 0x001EC614, "hook_vrec_get_row_text", "VREC micro-profile: time GetRowText (DB lookup + string fetch)"),
        (0x2A9BF8, 0x0013CFCC, "hook_vrec_wheel_ev", "VREC micro-profile: timestamp 'Weel' scroll handler arrival"),
        (0x4F380C, 0x00202C88, "hook_vrec_wupd_ev", "VREC micro-profile: timestamp 'wUpd' paint handler arrival"),
    ],
}

# Grouped Settings retains the stock Main reset confirmation/property route.
PTR_HOOKS["group_settings"] = [
    (0x6a0334, 0x00190a4c, "hook_reset_menus", "Confirmed Reset Menus: stock Main mask plus Music flags"),
    (0x66d068, 0x0019f058, "hook_group_row_visibility", "MMV: route stock Settings script visibility to moved rows"),
    (0x66fbf8, 0x0019f058, "hook_group_row_visibility", "MMV subclass: route stock Settings script visibility to moved rows"),
]

B_HOOKS["transition_trace"] = [
    (0x13ce54, 0xe92d4070, "hook_incident_nav", "Browse incident: requested focus, original prologue"),
    (0x13cef8, 0xe3500000, "hook_incident_approval", "Browse incident: actual approval return, flags replay"),
    (0x114428, 0xe5c4601c, "hook_incident_reject1", "Browse incident: native rejection branch 1"),
    (0x1145b8, 0xe5c4601c, "hook_incident_reject2", "Browse incident: native rejection branch 2"),
    (0x1f8d64, 0xe92d4010, "hook_incident_push", "Incident: capture before native screen push"),
    (0x0bfde8, 0xe92d4070, "hook_transition_timer", "DIAGNOSTIC: stock timer scheduling, displaced prologue replay"),
]
BL_HOOKS["transition_trace"] = [
    (0x1ed6ac, 0xebffe8b6, "hook_incident_readiness", "Stall incident: actual native readiness result"),
    (0x23fd00, 0xebffd5aa, "hook_transition_pcmq_wait", "DIAGNOSTIC: TPCMQueue wait and wake return"),
    (0x15184c, 0xebff3d8a, "hook_transition_consumer", "DIAGNOSTIC: event consuming controller and return"),
    (0x1eebcc, 0xebfff842, "hook_transition_np_key", "DIAGNOSTIC: native NowPlaying key/Back entry and return"),
]
BL_HOOKS["settings_trace"] = [
    (0x1b4, 0xeb0240b6, "hook_settings_fault", "TEST: saved undefined register frame"),
    (0x1cc, 0xeb0240b0, "hook_settings_fault", "TEST: saved prefetch abort register frame"),
    (0x1e4, 0xeb0240aa, "hook_settings_fault", "TEST: saved data abort register frame"),
]

VALID_PATCHES = {"group_settings", "transition_trace", "screenshot"} | set(WORD_PATCHES.keys()) | set(BL_HOOKS.keys()) | set(B_HOOKS.keys()) | set(PTR_HOOKS.keys())


def load_symbols(elf_path: Path) -> dict[str, int]:
    nm_bin = shutil.which("arm-none-eabi-nm")
    if not nm_bin:
        raise SystemExit("ERROR: arm-none-eabi-nm not found in PATH")
    out = subprocess.check_output([nm_bin, str(elf_path)], text=True)
    syms = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    return syms


def encode_arm_b(src_addr: int, dst_addr: int) -> int:
    diff = dst_addr - (src_addr + 8)
    if diff % 4 != 0 or not (-0x2000000 <= diff <= 0x1FFFFFC):
        raise ValueError(f"B out of range: 0x{src_addr:08x} -> 0x{dst_addr:08x}")
    imm24 = (diff >> 2) & 0xFFFFFF
    return 0xEA000000 | imm24


def encode_arm_bl(src_addr: int, dst_addr: int) -> int:
    diff = dst_addr - (src_addr + 8)
    if diff % 4 != 0 or not (-0x2000000 <= diff <= 0x1FFFFFC):
        raise ValueError(f"BL out of range: 0x{src_addr:08x} -> 0x{dst_addr:08x}")
    imm24 = (diff >> 2) & 0xFFFFFF
    return 0xEB000000 | imm24


def parse_patches(raw: str) -> list[str]:
    selected = [p.strip() for p in raw.split(",") if p.strip()]
    unknown = set(selected) - VALID_PATCHES
    if unknown or not selected:
        raise SystemExit(
            f"ERROR: invalid PATCHES={raw!r}; valid options: {', '.join(sorted(VALID_PATCHES))}"
        )
    seen = set()
    ordered = []
    for p in selected:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    return ordered


def main() -> int:
    default_patches = os.environ.get("PATCHES", "art_nowait,art_fast_poll,art_cache")
    ap = argparse.ArgumentParser(description="Apply modular patches to iPod 5G v1.3 firmware")
    ap.add_argument("--orig", required=True)
    ap.add_argument("--elf", default="")
    ap.add_argument("--bin", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--patches", default=default_patches, help="Comma-separated PATCHES= list")
    args = ap.parse_args()
    import hashlib
    if hashlib.sha256(Path(args.orig).read_bytes()).hexdigest() != "3b71a461e2165b093885a4f8224c9840a581444cfea4f0ed6d5e9b081f2bf241":
        raise SystemExit("Wrong stock video SHA-256")

    selected = parse_patches(args.patches)
    print(f"Selected patches: {', '.join(selected)}")

    orig_path = Path(args.orig)
    if not orig_path.exists():
        raise SystemExit(f"ERROR: stock backup not found: {orig_path}")

    fw = bytearray(orig_path.read_bytes())
    entries = fw_tool.parse_directory(bytes(fw))
    osos_entry = next((e for e in entries if e["id_rev"] == "osos"), None)
    if osos_entry is None:
        raise SystemExit("ERROR: osos entry not found in firmware directory")
    if not osos_entry["checksum_ok"]:
        raise SystemExit("ERROR: stock osos checksum mismatch — refusing to patch")

    osos_off = osos_entry["file_offset"]
    osos_len = osos_entry["length"]
    osos = bytearray(fw[osos_off : osos_off + osos_len])

    needs_code = any(p in BL_HOOKS or p in B_HOOKS or p in PTR_HOOKS for p in selected)
    syms: dict[str, int] = {}
    if needs_code:
        if not args.elf or not args.bin:
            raise SystemExit("ERROR: selected patches require --elf and --bin")
        # Grow osos by +128 KB and shift all subsequent firmware directory partitions (rsrc, aupd)
        # forward by +128 KB (highest offset first to avoid overlap).
        subsequent = sorted(
            [e for e in entries if e["file_offset"] > osos_off],
            key=lambda e: e["file_offset"],
            reverse=True,
        )
        for e in subsequent:
            old_off = e["file_offset"]
            new_off = old_off + OSOS_GROW_BYTES
            elen = e["length"]
            if new_off + elen > len(fw):
                raise SystemExit(f"ERROR: shifting {e['id_rev']} exceeds firmware image size!")
            fw[new_off : new_off + elen] = fw[old_off : old_off + elen]
            e["dev_offset"] += OSOS_GROW_BYTES
            e["file_offset"] = new_off
            fw[e["dir_offset"] : e["dir_offset"] + fw_tool.ENTRY_SIZE] = fw_tool.pack_entry(e)
            print(f"  [shift] {e['id_rev']}: fileOff 0x{old_off:06x} -> 0x{new_off:06x} (+0x{OSOS_GROW_BYTES:x})")
        osos.extend(bytes(OSOS_GROW_BYTES))
        osos_len = len(osos)
        osos_entry["length"] = osos_len

        syms = load_symbols(Path(args.elf))
        blob = Path(args.bin).read_bytes()
        if len(blob) > PATCH_MAX_LEN:
            raise SystemExit(f"ERROR: patch blob ({len(blob)} B) exceeds {PATCH_MAX_LEN} B cave!")
        # Verify target cave is all zeros
        if any(osos[PATCH_BASE : PATCH_BASE + len(blob)]):
            raise SystemExit(f"ERROR: target code cave 0x{PATCH_BASE:06x} is not all zeros!")
        osos[PATCH_BASE : PATCH_BASE + len(blob)] = blob
        print(f"  [blob] injected {len(blob)} bytes @ 0x{PATCH_BASE:06x} (free: {PATCH_MAX_LEN - len(blob)} B)")

    applied = 0
    if needs_code:
        for off, orig_word, sym_name, desc in COMMON_BL_HOOKS:
            actual = struct.unpack_from("<I", osos, off)[0]
            if actual != orig_word:
                raise SystemExit(
                    f"ERROR [common] @ osos+0x{off:06x}: expected 0x{orig_word:08x}, found 0x{actual:08x}"
                )
            dst = syms[sym_name]
            struct.pack_into("<I", osos, off, encode_arm_bl(off, dst))
            print(f"  [common] 0x{off:06x}: bl {sym_name} (0x{dst:06x})  ({desc})")
            applied += 1

    patched_bl_offs: set[int] = set()
    patched_b_offs: set[int] = set()
    for pname in selected:
        for off, orig_word, new_word, desc in WORD_PATCHES.get(pname, []):
            actual = struct.unpack_from("<I", osos, off)[0]
            if actual == new_word:
                continue
            if actual != orig_word:
                raise SystemExit(
                    f"ERROR [{pname}] @ osos+0x{off:06x}: expected 0x{orig_word:08x}, found 0x{actual:08x}"
                )
            struct.pack_into("<I", osos, off, new_word)
            print(f"  [{pname}] 0x{off:06x}: 0x{orig_word:08x} -> 0x{new_word:08x}  ({desc})")
            applied += 1

        for off, orig_word, sym_name, desc in BL_HOOKS.get(pname, []):
            if off in patched_bl_offs:
                continue
            if sym_name not in syms:
                raise SystemExit(f"ERROR [{pname}]: symbol {sym_name!r} not found in {args.elf}")
            actual = struct.unpack_from("<I", osos, off)[0]
            if actual != orig_word:
                raise SystemExit(
                    f"ERROR [{pname}] @ osos+0x{off:06x}: expected 0x{orig_word:08x}, found 0x{actual:08x}"
                )
            dst = syms[sym_name]
            bl_word = encode_arm_bl(off, dst)
            struct.pack_into("<I", osos, off, bl_word)
            patched_bl_offs.add(off)
            print(f"  [{pname}] 0x{off:06x}: bl {sym_name} (0x{dst:06x})  ({desc})")
            applied += 1

        for off, orig_word, sym_name, desc in B_HOOKS.get(pname, []):
            if off in patched_b_offs:
                continue
            if sym_name not in syms:
                raise SystemExit(f"ERROR [{pname}]: symbol {sym_name!r} not found in {args.elf}")
            actual = struct.unpack_from("<I", osos, off)[0]
            if actual != orig_word:
                raise SystemExit(
                    f"ERROR [{pname}] @ osos+0x{off:06x}: expected 0x{orig_word:08x}, found 0x{actual:08x}"
                )
            dst = syms[sym_name]
            b_word = encode_arm_b(off, dst)
            struct.pack_into("<I", osos, off, b_word)
            patched_b_offs.add(off)
            print(f"  [{pname}] 0x{off:06x}: b {sym_name} (0x{dst:06x})  ({desc})")
            applied += 1

        for off, orig_ptr, sym_name, desc in PTR_HOOKS.get(pname, []):
            if sym_name not in syms:
                raise SystemExit(f"ERROR [{pname}]: symbol {sym_name!r} not found in {args.elf}")
            actual = struct.unpack_from("<I", osos, off)[0]
            if actual != orig_ptr:
                raise SystemExit(
                    f"ERROR [{pname}] @ osos+0x{off:06x}: expected 0x{orig_ptr:08x}, found 0x{actual:08x}"
                )
            dst = syms[sym_name]
            struct.pack_into("<I", osos, off, dst)
            print(f"  [{pname}] 0x{off:06x}: ptr 0x{orig_ptr:08x} -> {sym_name} (0x{dst:06x})  ({desc})")
            applied += 1

    if "vrec" in selected and "fast_scroll" not in selected and "hook_vrec_menulist_paint" in syms:
        dst = syms["hook_vrec_menulist_paint"]
        for off in (0x6671E8, 0x6772FC, 0x677624):
            actual = struct.unpack_from("<I", osos, off)[0]
            if actual != 0x0023B024:
                raise SystemExit(f"ERROR [vrec] @ osos+0x{off:06x}: expected 0x0023b024, found 0x{actual:08x}")
            struct.pack_into("<I", osos, off, dst)
            print(f"  [vrec] 0x{off:06x}: ptr 0x0023b024 -> hook_vrec_menulist_paint (0x{dst:06x})  (VREC read-only sel_row observer)")
            applied += 1

    # Write patched osos back and update checksum in directory entry
    fw[osos_off : osos_off + osos_len] = osos
    new_sum = sum(osos) & 0xFFFFFFFF
    osos_entry["checksum"] = new_sum
    dir_off = osos_entry["dir_offset"]
    fw[dir_off : dir_off + fw_tool.ENTRY_SIZE] = fw_tool.pack_entry(osos_entry)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(fw)

    verify_entries = fw_tool.parse_directory(bytes(fw))
    v_osos = next(e for e in verify_entries if e["id_rev"] == "osos")
    if not v_osos["checksum_ok"]:
        raise SystemExit("ERROR: repacked osos checksum verification failed!")

    print(f"\nApplied {applied} patches -> {out_path}")
    print(f"osos checksum: 0x{v_osos['checksum']:08x} [OK]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
