#!/usr/bin/env python3
"""Unit tests for LAME/Xing MP3 gapless parsing in sync_ipod.py."""
from __future__ import annotations

import ctypes
import glob
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402



def _make_mpeg1_l3_frame(br_idx: int = 9, sr_idx: int = 0, pad: int = 0) -> bytes:
    """Build a minimal valid MPEG-1 Layer III stereo frame (default 128 kbps 44.1 kHz = 417 bytes)."""
    sr = (44100, 48000, 32000)[sr_idx]
    br = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)[br_idx] * 1000
    fsz = (144 * br) // sr + pad
    hdr = bytes([0xFF, 0xFB, (br_idx << 4) | (sr_idx << 2) | (pad << 1), 0x00])
    return hdr + b"\x00" * (fsz - 4)


def _make_synthetic_mp3(
    num_audio_frames: int = 20,
    xing_tag: bytes | None = b"Info",
    lame_tag: bytes | None = b"LAME3.99r",
    delay: int = 576,
    padding: int = 1200,
) -> bytes:
    frame0 = bytearray(_make_mpeg1_l3_frame(br_idx=9, sr_idx=0, pad=0))
    audio_frame = _make_mpeg1_l3_frame(br_idx=9, sr_idx=0, pad=0)
    if xing_tag is not None:
        xo = 4 + 32  # MPEG-1 stereo side info
        frame0[xo:xo + 4] = xing_tag
        struct.pack_into(">I", frame0, xo + 4, 0x00000003)  # frames + bytes flags
        struct.pack_into(">I", frame0, xo + 8, num_audio_frames)
        struct.pack_into(">I", frame0, xo + 12, len(frame0) + num_audio_frames * len(audio_frame))
        if lame_tag is not None:
            p = xo + 16
            frame0[p:p + len(lame_tag)] = lame_tag
            frame0[p + 21] = (delay >> 4) & 0xFF
            frame0[p + 22] = ((delay & 0x0F) << 4) | ((padding >> 8) & 0x0F)
            frame0[p + 23] = padding & 0xFF
    return bytes(frame0) + audio_frame * num_audio_frames


class TestMp3Gapless(unittest.TestCase):
    def test_synthetic_lame_info(self):
        raw = _make_synthetic_mp3(num_audio_frames=20, xing_tag=b"Info", lame_tag=b"LAME3.99r", delay=576, padding=1200)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(raw)
            path = f.name
        try:
            self.assertTrue(sync_ipod.mp3_has_xing_or_info(path))
            res = sync_ipod.parse_mp3_gapless(path)
            self.assertIsNotNone(res)
            pregap, samplecount, postgap, gapless_data = res
            self.assertEqual(pregap, 576)
            self.assertEqual(postgap, 1200)
            self.assertEqual(samplecount, 20 * 1152 - 576 - 1200)
            self.assertEqual(pregap + samplecount + postgap, 20 * 1152)
            # 21 total frames (frame0 + 20 audio) * 417 B, minus last 8 frames
            self.assertEqual(gapless_data, (21 - 8) * 417)
        finally:
            os.unlink(path)

    def test_synthetic_xing_without_lame_returns_none(self):
        raw = _make_synthetic_mp3(num_audio_frames=20, xing_tag=b"Xing", lame_tag=None)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(raw)
            path = f.name
        try:
            self.assertTrue(sync_ipod.mp3_has_xing_or_info(path))
            # Mini & Classic: no LAME header -> None (fields stay 0)
            for dev in ("mini", "classic"):
                self.assertIsNone(sync_ipod.parse_mp3_gapless(path, device=dev))
            # Video 5.5G: skips the 1152-sample Xing header frame only
            self.assertEqual(
                sync_ipod.parse_mp3_gapless(path, device="video"),
                (1152, 20 * 1152, 0, (21 - 8) * 417),
            )
            buf = (ctypes.c_ubyte * 520)()
            ptr = ctypes.addressof(buf)
            self.assertFalse(sync_ipod.set_track_gapless(ptr, path, device="classic"))
            self.assertEqual(ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_PREGAP).value, 0)
            self.assertEqual(ctypes.c_uint64.from_address(ptr + sync_ipod.OFF_SAMPLECOUNT).value, 0)
            self.assertEqual(ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_POSTGAP).value, 0)
            self.assertEqual(ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_GAPLESS_DATA).value, 0)
            self.assertEqual(ctypes.c_uint16.from_address(ptr + sync_ipod.OFF_GAPLESS_TRACK_FLAG).value, 0)
            self.assertEqual(ctypes.c_uint16.from_address(ptr + sync_ipod.OFF_GAPLESS_ALBUM_FLAG).value, 0)
        finally:
            os.unlink(path)

    def test_synthetic_no_xing_returns_none(self):
        raw = _make_synthetic_mp3(num_audio_frames=20, xing_tag=None, lame_tag=None)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(raw)
            path = f.name
        try:
            self.assertFalse(sync_ipod.mp3_has_xing_or_info(path))
            for dev in ("mini", "video", "classic"):
                self.assertIsNone(sync_ipod.parse_mp3_gapless(path, device=dev))
        finally:
            os.unlink(path)

    def test_per_device_mp3_pregap_rules(self):
        raw = _make_synthetic_mp3(num_audio_frames=20, xing_tag=b"Info", lame_tag=b"LAME3.99r", delay=576, padding=1200)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(raw)
            path = f.name
        try:
            expected_sc = 20 * 1152 - 576 - 1200
            expected_gd = (21 - 8) * 417

            # Video 5.5G: pregap = enc_delay + frame_samples (576 + 1152 = 1728); samplecount & postgap unchanged
            self.assertEqual(
                sync_ipod.parse_mp3_gapless(path, device="video"),
                (576 + 1152, expected_sc, 1200, expected_gd),
            )
            # Mini 2G: raw enc_delay (Mini firmware gapless.c adds frame_samples itself)
            self.assertEqual(
                sync_ipod.parse_mp3_gapless(path, device="mini"),
                (576, expected_sc, 1200, expected_gd),
            )
            # Classic 7G: raw enc_delay (pending Classic hardware measurement)
            self.assertEqual(
                sync_ipod.parse_mp3_gapless(path, device="classic"),
                (576, expected_sc, 1200, expected_gd),
            )
        finally:
            os.unlink(path)

        # Device auto-detection from mount basename
        self.assertEqual(sync_ipod.detect_ipod_device("local/5TH"), "video")
        self.assertEqual(sync_ipod.detect_ipod_device("local/MINI"), "mini")
        self.assertEqual(sync_ipod.detect_ipod_device("local/7TH"), "classic")

    def test_set_track_gapless_writes_mhit_offsets(self):
        raw = _make_synthetic_mp3(num_audio_frames=20, xing_tag=b"Xing", lame_tag=b"LAME3.99r", delay=576, padding=1000)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(raw)
            path = f.name
        try:
            buf = (ctypes.c_ubyte * 520)()
            ptr = ctypes.addressof(buf)
            self.assertTrue(sync_ipod.set_track_gapless(ptr, path))
            self.assertEqual(ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_PREGAP).value, 576)
            self.assertEqual(ctypes.c_uint64.from_address(ptr + sync_ipod.OFF_SAMPLECOUNT).value, 20 * 1152 - 576 - 1000)
            self.assertEqual(ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_POSTGAP).value, 1000)
            self.assertEqual(ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_GAPLESS_DATA).value, 13 * 417)
            self.assertEqual(ctypes.c_uint16.from_address(ptr + sync_ipod.OFF_GAPLESS_TRACK_FLAG).value, 1)
            self.assertEqual(ctypes.c_uint16.from_address(ptr + sync_ipod.OFF_GAPLESS_ALBUM_FLAG).value, 1)
        finally:
            os.unlink(path)

    def test_libgpod_mhit_type1_type2_and_gapless_roundtrip(self):
        raw = _make_synthetic_mp3(num_audio_frames=20, xing_tag=b"Info", lame_tag=b"LAME3.99r", delay=576, padding=1440)
        libgpod, glib = sync_ipod.load_libgpod()
        with tempfile.TemporaryDirectory() as td:
            mp3_path = os.path.join(td, "cbr_info.mp3")
            Path(mp3_path).write_bytes(raw)
            err = ctypes.POINTER(sync_ipod.GError)()
            self.assertTrue(libgpod.itdb_init_ipod(td.encode(), b"MA448", b"Test", ctypes.byref(err)))
            db = libgpod.itdb_parse(td.encode(), ctypes.byref(err))
            self.assertTrue(db)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                tr_ptr = libgpod.itdb_track_new()
                tr = ctypes.cast(tr_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr.title = glib.g_strdup(b"CBR Info")
                ctypes.c_uint32.from_address(tr_ptr + sync_ipod.OFF_FILETYPE_MARKER).value = 0x4D503320
                ctypes.c_uint8.from_address(tr_ptr + sync_ipod.OFF_TYPE1).value = (
                    1 if sync_ipod.mp3_has_xing_or_info(mp3_path) else 0
                )
                ctypes.c_uint8.from_address(tr_ptr + sync_ipod.OFF_TYPE2).value = 1
                self.assertTrue(sync_ipod.set_track_gapless(tr_ptr, mp3_path))
                libgpod.itdb_track_add(db, tr_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)
                self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
            finally:
                libgpod.itdb_free(db)

            itdb_raw = Path(td, "iPod_Control", "iTunes", "iTunesDB").read_bytes()
            idx = itdb_raw.find(b"mhit")
            self.assertGreaterEqual(idx, 0)
            self.assertEqual(itdb_raw[idx + 0x1C], 1)  # type1 = 1 (Info header skip)
            self.assertEqual(itdb_raw[idx + 0x1D], 1)  # type2 = 1 (MP3)
            self.assertEqual(struct.unpack_from("<I", itdb_raw, idx + 0xB8)[0], 576)
            self.assertEqual(struct.unpack_from("<Q", itdb_raw, idx + 0xBC)[0], 20 * 1152 - 576 - 1440)
            self.assertEqual(struct.unpack_from("<I", itdb_raw, idx + 0xC8)[0], 1440)
            self.assertEqual(struct.unpack_from("<I", itdb_raw, idx + 0xF8)[0], 13 * 417)

    def test_manifest_mp3_does_not_overwrite_on_device_m4a(self):
        """A track that is .mp3 in manifest/cache but .m4a on-device must keep AAC flags & gapless."""
        import argparse
        import json

        raw_mp3 = _make_synthetic_mp3(num_audio_frames=20, xing_tag=b"Info", lame_tag=b"LAME3.99r", delay=576, padding=1440)
        libgpod, glib = sync_ipod.load_libgpod()
        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(os.path.join(cache, "Artist", "Album"))
            Path(cache, "Artist", "Album", "01 OnDeviceM4A.mp3").write_bytes(raw_mp3)
            Path(cache, "Artist", "Album", "02 OnDeviceMP3.mp3").write_bytes(raw_mp3)

            manifest_path = os.path.join(td, "manifest.json")
            manifest = {
                "schema_version": 1,
                "generated_at": "2026-12-03T12:00:00-0500",
                "loudness_policy": {},
                "tracks": [
                    {
                        "cache_rel": "Artist/Album/01 OnDeviceM4A.mp3",
                        "master_rel": "Artist/Album/01 OnDeviceM4A.mp3",
                        "album_rel": "Artist/Album",
                        "cover_rel": None,
                        "codec": "MP3Info",
                        "title": "OnDeviceM4A",
                        "artist": "Artist",
                        "artists": ["Artist"],
                        "album": "Album",
                        "albumartist": "Artist",
                        "sort_albumartist": "",
                        "genre": "",
                        "year": 2020,
                        "disc_nr": 1,
                        "total_discs": 1,
                        "track_nr": 1,
                        "total_tracks": 2,
                        "compilation": False,
                        "dur_ms": 1000,
                        "liked": False,
                        "rating": 0,
                        "vgm": False,
                        "soundcheck": None,
                    },
                    {
                        "cache_rel": "Artist/Album/02 OnDeviceMP3.mp3",
                        "master_rel": "Artist/Album/02 OnDeviceMP3.mp3",
                        "album_rel": "Artist/Album",
                        "cover_rel": None,
                        "codec": "MP3Info",
                        "title": "OnDeviceMP3",
                        "artist": "Artist",
                        "artists": ["Artist"],
                        "album": "Album",
                        "albumartist": "Artist",
                        "sort_albumartist": "",
                        "genre": "",
                        "year": 2020,
                        "disc_nr": 1,
                        "total_discs": 1,
                        "track_nr": 2,
                        "total_tracks": 2,
                        "compilation": False,
                        "dur_ms": 1000,
                        "liked": False,
                        "rating": 0,
                        "vgm": False,
                        "soundcheck": None,
                    },
                ],
                "playlists": {"Loved": [], "VGM": []},
            }
            Path(manifest_path).write_text(json.dumps(manifest), encoding="utf-8")

            err = ctypes.POINTER(sync_ipod.GError)()
            self.assertTrue(libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err)))
            db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            self.assertTrue(db)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                # Track 1: .m4a on device with AAC gapless
                tr1_ptr = libgpod.itdb_track_new()
                tr1 = ctypes.cast(tr1_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr1.title = glib.g_strdup(b"OnDeviceM4A")
                tr1.artist = glib.g_strdup(b"Artist")
                tr1.album = glib.g_strdup(b"Album")
                tr1.albumartist = glib.g_strdup(b"Artist")
                tr1.ipod_path = glib.g_strdup(b":iPod_Control:Music:F00:ABCD.m4a")
                tr1.cd_nr = 1
                tr1.track_nr = 1
                ctypes.c_uint32.from_address(tr1_ptr + sync_ipod.OFF_FILETYPE_MARKER).value = 0x4D344120
                ctypes.c_uint8.from_address(tr1_ptr + sync_ipod.OFF_TYPE1).value = 0
                ctypes.c_uint8.from_address(tr1_ptr + sync_ipod.OFF_TYPE2).value = 0
                ctypes.c_uint32.from_address(tr1_ptr + sync_ipod.OFF_PREGAP).value = 2112
                ctypes.c_uint64.from_address(tr1_ptr + sync_ipod.OFF_SAMPLECOUNT).value = 100000
                ctypes.c_uint32.from_address(tr1_ptr + sync_ipod.OFF_POSTGAP).value = 500
                libgpod.itdb_track_add(db, tr1_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr1_ptr, -1)

                # Track 2: .mp3 on device with empty gapless & type1=0
                tr2_ptr = libgpod.itdb_track_new()
                tr2 = ctypes.cast(tr2_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr2.title = glib.g_strdup(b"OnDeviceMP3")
                tr2.artist = glib.g_strdup(b"Artist")
                tr2.album = glib.g_strdup(b"Album")
                tr2.albumartist = glib.g_strdup(b"Artist")
                tr2.ipod_path = glib.g_strdup(b":iPod_Control:Music:F00:EFGH.mp3")
                tr2.cd_nr = 1
                tr2.track_nr = 2
                ctypes.c_uint32.from_address(tr2_ptr + sync_ipod.OFF_FILETYPE_MARKER).value = 0x4D503320
                ctypes.c_uint8.from_address(tr2_ptr + sync_ipod.OFF_TYPE1).value = 0
                ctypes.c_uint8.from_address(tr2_ptr + sync_ipod.OFF_TYPE2).value = 1
                libgpod.itdb_track_add(db, tr2_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr2_ptr, -1)

                self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
            finally:
                libgpod.itdb_free(db)

            args = argparse.Namespace(
                mount=mount,
                manifest=manifest_path,
                cache_dir=cache,
                backup_dir=bk,
                artwork=False,
                init_model="",
                ipod_name="Test",
                no_genre_update=True,
                no_soundcheck=True,
                clear_device_only_likes=False,
                remove_loved_playlist=False,
                dry_run=False,
            )
            sync_ipod.sync_ipod(args)

            # Re-parse binary mhits and verify Track 1 stayed AAC while Track 2 got MP3 gapless + type1=1
            itdb_raw = Path(mount, "iPod_Control", "iTunes", "iTunesDB").read_bytes()
            by_title = {}
            pos = 0
            while True:
                idx = itdb_raw.find(b"mhit", pos)
                if idx < 0:
                    break
                hdr_len = struct.unpack_from("<I", itdb_raw, idx + 4)[0]
                total_len = struct.unpack_from("<I", itdb_raw, idx + 8)[0]
                p = idx + hdr_len
                title = ""
                while p + 24 <= idx + total_len and itdb_raw[p:p + 4] == b"mhod":
                    mlen = struct.unpack_from("<I", itdb_raw, p + 8)[0]
                    if struct.unpack_from("<I", itdb_raw, p + 12)[0] == 1:
                        slen = struct.unpack_from("<I", itdb_raw, p + 28)[0]
                        title = itdb_raw[p + 40:p + 40 + slen].decode("utf-16le", "replace")
                        break
                    p += mlen
                by_title[title] = (
                    itdb_raw[idx + 0x1C],
                    itdb_raw[idx + 0x1D],
                    struct.unpack_from("<I", itdb_raw, idx + 0xB8)[0],
                    struct.unpack_from("<Q", itdb_raw, idx + 0xBC)[0],
                    struct.unpack_from("<I", itdb_raw, idx + 0xC8)[0],
                )
                pos = idx + 4

            self.assertEqual(by_title["OnDeviceM4A"], (0, 0, 2112, 100000, 500))
            # Test iPod was initialized as MA448 (Video 5.5G), so auto-detected profile adds +1152 frame_samples
            self.assertEqual(by_title["OnDeviceMP3"], (1, 1, 576 + 1152, 20 * 1152 - 576 - 1440, 1440))
