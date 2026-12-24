#!/usr/bin/env python3
"""Unit tests for the 44.1 kHz sample-rate rule, gapless resampling, dry-run, and audits."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402


def _write_sine_wav(
    path: Path,
    *,
    sample_rate: int,
    num_samples: int,
    freq_hz: float = 440.0,
    phase_offset_samples: int = 0,
    channels: int = 2,
    amp: int = 16000,
) -> None:
    frames = bytearray(num_samples * channels * 2)
    w = 2.0 * math.pi * freq_hz / float(sample_rate)
    for i in range(num_samples):
        s = int(round(amp * math.sin(w * (i + phase_offset_samples))))
        if channels == 2:
            struct.pack_into("<hh", frames, i * 4, s, -s)
        else:
            struct.pack_into("<h", frames, i * 2, s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


def _encode_fixture(wav_path: Path, dst: Path, *, codec: str, extra: list[str] | None = None) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(wav_path), "-c:a", codec, *(extra or []), str(dst)]
    subprocess.check_call(cmd)


def _manifest_item(
    *,
    artist: str,
    album: str,
    title: str,
    cache_rel: str,
    dur_ms: int,
    track_nr: int,
    liked: bool = False,
    vgm: bool = False,
    sample_rate: int = 44100,
) -> dict:
    return {
        "cache_rel": cache_rel,
        "master_rel": cache_rel,
        "album_rel": str(Path(cache_rel).parent),
        "cover_rel": None,
        "codec": "alac",
        "sample_rate": sample_rate,
        "title": title,
        "artist": artist,
        "artists": [artist],
        "album": album,
        "albumartist": artist,
        "sort_albumartist": "",
        "sort_artist": "",
        "genre": "Indie",
        "year": 2024,
        "disc_nr": 1,
        "total_discs": 1,
        "track_nr": track_nr,
        "total_tracks": 3,
        "compilation": False,
        "dur_ms": dur_ms,
        "liked": liked,
        "rating": 100 if liked else 0,
        "vgm": vgm,
        "soundcheck": 1500,
    }


def _make_play_counts_mhdp(entries: list[tuple[int, int, int]]) -> bytes:
    """Build a minimal valid libgpod Play Counts ('mhdp') file: [(playcount, time_played_mac, rating)]."""
    hdr_len = 96
    entry_len = 28
    hdr = bytearray(hdr_len)
    struct.pack_into("<4sIII", hdr, 0, b"mhdp", hdr_len, entry_len, len(entries))
    body = bytearray(entry_len * len(entries))
    for idx, (plays, mac_time, rating) in enumerate(entries):
        off = idx * entry_len
        struct.pack_into("<IIII", body, off, plays, mac_time, 0, rating)
    return bytes(hdr + body)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestSampleRateRuleAndGapless(unittest.TestCase):
    def test_rate_rule_all_non_44k1_rates_and_codecs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = [
                ("src_48k_alac.m4a", 48000, "alac", []),
                ("src_88k2.wav", 88200, "pcm_s16le", []),
                ("src_96k.flac", 96000, "flac", []),
                ("src_32k.mp3", 32000, "libmp3lame", ["-b:a", "192k"]),
                ("src_48k_aac.m4a", 48000, "aac", ["-b:a", "256k"]),
            ]
            for fname, sr, enc, extra in cases:
                w = root / f"raw_{fname}.wav"
                _write_sine_wav(w, sample_rate=sr, num_samples=sr // 2)  # 0.5 s exact
                src = root / fname
                if fname.endswith(".wav"):
                    shutil.copy2(w, src)
                else:
                    _encode_fixture(w, src, codec=enc, extra=extra)

                src_sha_before = sync_ipod.sha256_file(str(src))
                self.assertEqual(sync_ipod.cache_ext_for_source(str(src), sr), ".m4a")

                probed_sr, probed_codec = sync_ipod.probe_audio_stream(str(src))
                self.assertEqual(probed_sr, sr)
                cmd = sync_ipod.build_transcode_command(
                    str(src),
                    str(root / "out.m4a"),
                    sample_rate=probed_sr,
                    codec=probed_codec,
                    aac_encoder="aac",
                )
                self.assertIsNotNone(cmd)
                self.assertIn("-af", cmd)
                self.assertIn("resampler=soxr:precision=28", cmd[cmd.index("-af") + 1])
                self.assertIn("osf=s16:dither_method=triangular", cmd[cmd.index("-af") + 1])

                dst = root / f"conv_{Path(fname).stem}.m4a"
                res = sync_ipod.transcode_audio_to_44k1(src, dst, aac_encoder="aac")
                self.assertTrue(res["resampled"])
                self.assertEqual(res["source_sample_rate"], sr)
                self.assertEqual(res["sample_rate"], 44100)
                self.assertEqual(sync_ipod.read_audio_sample_rate(str(dst)), 44100)
                self.assertEqual(sync_ipod.sha256_file(str(src)), src_sha_before)

                gapless = sync_ipod.parse_m4a_gapless(str(dst))
                self.assertIsNotNone(gapless)
                pre, sc, post, gd = gapless
                self.assertGreater(pre, 0)
                self.assertGreaterEqual(post, 0)
                self.assertGreater(gd, 0)
                if not fname.endswith(".mp3") and enc != "aac":
                    # Lossless 0.5 s input -> exact 22050 resampled samples at 44.1 kHz
                    self.assertEqual(sc, 22050)
                self.assertEqual((pre + sc + post) % 1024, 0)

                # Verify faststart layout (moov precedes mdat) and iTunSMPB presence
                raw = dst.read_bytes()
                self.assertLess(raw.find(b"moov"), raw.find(b"mdat"))
                self.assertIn(b"iTunSMPB", raw)

    def test_existing_44k1_encodes_byte_identically_to_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            w44 = root / "master44.wav"
            _write_sine_wav(w44, sample_rate=44100, num_samples=44100)

            alac44 = root / "master44_alac.m4a"
            _encode_fixture(w44, alac44, codec="alac", extra=["-movflags", "+faststart"])
            mp3_44 = root / "master44.mp3"
            _encode_fixture(w44, mp3_44, codec="libmp3lame", extra=["-b:a", "256k"])
            aac44 = root / "master44_aac.m4a"
            _encode_fixture(w44, aac44, codec="aac", extra=["-b:a", "256k", "-movflags", "+faststart"])

            # 1. Lossless 44.1 kHz ALAC -> byte-identical to pre-change baseline ffmpeg command
            baseline_out = root / "baseline_44.m4a"
            subprocess.check_call(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(alac44),
                    "-map",
                    "0:a:0",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "256k",
                    "-ar",
                    "44100",
                    "-movflags",
                    "+faststart",
                    str(baseline_out),
                ]
            )
            rule_out = root / "rule_44.m4a"
            res = sync_ipod.transcode_audio_to_44k1(alac44, rule_out, aac_encoder="aac")
            self.assertFalse(res["resampled"])
            self.assertEqual(res["mode"], "encode_44k1")
            self.assertEqual(baseline_out.read_bytes(), rule_out.read_bytes())

            # 2. 44.1 kHz MP3 and 44.1 kHz AAC -> byte-identical copy
            self.assertEqual(sync_ipod.cache_ext_for_source(str(mp3_44), 44100), ".mp3")
            mp3_dst = root / "copy44.mp3"
            sync_ipod.transcode_audio_to_44k1(mp3_44, mp3_dst, aac_encoder="aac")
            self.assertEqual(mp3_44.read_bytes(), mp3_dst.read_bytes())

            aac_dst = root / "copy44_aac.m4a"
            sync_ipod.transcode_audio_to_44k1(aac44, aac_dst, aac_encoder="aac")
            self.assertEqual(aac44.read_bytes(), aac_dst.read_bytes())

            # 3. Verify pure-stdlib iTunSMPB injector fallback roundtrips cleanly
            stdlib_m4a = root / "stdlib_smpb.m4a"
            shutil.copy2(baseline_out, stdlib_m4a)
            sync_ipod._inject_itunsmpb_stdlib(str(stdlib_m4a), sync_ipod.format_itunsmpb(1024, 956, 44100))
            self.assertEqual(sync_ipod.parse_m4a_gapless(str(stdlib_m4a))[:3], (1024, 44100, 956))

    def test_gapless_split_48khz_tone_joins_sample_exact_after_decoding(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 48 kHz tone split across 2 files: 48000 + 37120 = 85120 samples at 48 kHz
            # Exact resampled lengths at 44.1 kHz (ratio 147/160): 44100 + 34104 = 78204 samples
            sr_in = 48000
            n1, n2 = 48000, 37120
            freq = 440.0

            w_full = root / "full48.wav"
            w_p1 = root / "p1_48.wav"
            w_p2 = root / "p2_48.wav"
            _write_sine_wav(w_full, sample_rate=sr_in, num_samples=n1 + n2, freq_hz=freq, phase_offset_samples=0)
            _write_sine_wav(w_p1, sample_rate=sr_in, num_samples=n1, freq_hz=freq, phase_offset_samples=0)
            _write_sine_wav(w_p2, sample_rate=sr_in, num_samples=n2, freq_hz=freq, phase_offset_samples=n1)

            alac_full = root / "full48.m4a"
            alac_p1 = root / "p1_48.m4a"
            alac_p2 = root / "p2_48.m4a"
            for w, a in ((w_full, alac_full), (w_p1, alac_p1), (w_p2, alac_p2)):
                _encode_fixture(w, a, codec="alac")

            out_full = root / "full44.m4a"
            out_p1 = root / "p1_44.m4a"
            out_p2 = root / "p2_44.m4a"
            for src, dst in ((alac_full, out_full), (alac_p1, out_p1), (alac_p2, out_p2)):
                sync_ipod.transcode_audio_to_44k1(src, dst, aac_encoder="aac")

            g_full = sync_ipod.parse_m4a_gapless(str(out_full))
            g_p1 = sync_ipod.parse_m4a_gapless(str(out_p1))
            g_p2 = sync_ipod.parse_m4a_gapless(str(out_p2))
            self.assertIsNotNone(g_full)
            self.assertIsNotNone(g_p1)
            self.assertIsNotNone(g_p2)

            self.assertEqual(g_p1[1], 44100)
            self.assertEqual(g_p2[1], 34104)
            self.assertEqual(g_full[1], 44100 + 34104)

            def _decode_gapless_pcm_s16le(m4a_path: Path, gapless: tuple[int, int, int, int]) -> bytes:
                pregap, samplecount, postgap, _ = gapless
                # 1) Raw ADTS bitstream decode (exact iPod hardware AAC frame decoder model):
                adts_path = m4a_path.with_suffix(".adts.aac")
                subprocess.check_call(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(m4a_path), "-c:a", "copy", "-f", "adts", str(adts_path)]
                )
                raw_adts = subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-i", str(adts_path), "-f", "s16le", "-"]
                )
                total_frames = len(raw_adts) // 4  # stereo 16-bit = 4 bytes/sample
                self.assertEqual(pregap + samplecount + postgap, total_frames)
                trimmed = raw_adts[pregap * 4 : (pregap + samplecount) * 4]

                # 2) MP4 container decode (verifies iTunSMPB/elst pregap skip matches raw pregap slice):
                mp4_dec = subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-i", str(m4a_path), "-f", "s16le", "-"]
                )
                self.assertEqual(len(mp4_dec) // 4, samplecount + postgap)
                self.assertEqual(mp4_dec[: samplecount * 4], trimmed)
                return trimmed

            pcm_full = _decode_gapless_pcm_s16le(out_full, g_full)
            pcm_p1 = _decode_gapless_pcm_s16le(out_p1, g_p1)
            pcm_p2 = _decode_gapless_pcm_s16le(out_p2, g_p2)
            pcm_joined = pcm_p1 + pcm_p2

            # 1. Sample-exact total sample count across the join
            self.assertEqual(len(pcm_p1) // 4, 44100)
            self.assertEqual(len(pcm_p2) // 4, 34104)
            self.assertEqual(len(pcm_joined), len(pcm_full))
            self.assertEqual(len(pcm_joined) // 4, 78204)

            # 2. Prove sample-exact 0-sample phase lock across the join:
            #    Compare post-join region [44300..78000] at lag 0 vs +/-1 sample shifts against unsplit reference.
            seam = 44100
            sf = [struct.unpack_from("<h", pcm_full, i * 4)[0] for i in range(len(pcm_full) // 4)]
            sj = [struct.unpack_from("<h", pcm_joined, i * 4)[0] for i in range(len(pcm_joined) // 4)]
            span = range(seam + 200, len(sf) - 200)
            rms_lag0 = math.sqrt(sum((sf[i] - sj[i]) ** 2 for i in span) / len(span))
            rms_plus1 = math.sqrt(sum((sf[i] - sj[i - 1]) ** 2 for i in span) / len(span))
            rms_minus1 = math.sqrt(sum((sf[i] - sj[i + 1]) ** 2 for i in span) / len(span))
            self.assertLess(rms_lag0, 150.0, f"Post-join waveform drifted from reference: rms_lag0={rms_lag0:.2f}")
            self.assertLess(
                rms_lag0,
                0.25 * min(rms_plus1, rms_minus1),
                f"Join is not sample-exact (lag0={rms_lag0:.1f}, +1={rms_plus1:.1f}, -1={rms_minus1:.1f})",
            )

            # 3. Waveform continuity right across the boundary sample (index 44099 -> 44100)
            win_full = sf[seam - 64 : seam + 64]
            win_join = sj[seam - 64 : seam + 64]
            rms_err = math.sqrt(sum((a - b) ** 2 for a, b in zip(win_full, win_join)) / len(win_full))
            self.assertLess(rms_err, 500.0, f"Excessive seam error against unsplit reference: rms={rms_err:.1f}")

            ref_step = win_full[64] - win_full[63]
            join_step = win_join[64] - win_join[63]
            self.assertLess(abs(join_step - ref_step), 500, f"Discontinuity at seam: {join_step} vs {ref_step}")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestInplaceReplacementDryRunAndAudits(unittest.TestCase):
    def _setup_ipod_with_48k_and_44k(self, root: Path) -> dict:
        mount = root / "ipod"
        cache = root / "cache"
        staging = root / "staging"
        backups = root / "backups"
        for d in (mount, cache, staging, backups):
            d.mkdir(parents=True, exist_ok=True)

        # Build 2 source 48kHz files + 1 44.1kHz file
        w48_1 = root / "w48_1.wav"
        w48_2 = root / "w48_2.wav"
        w44_3 = root / "w44_3.wav"
        _write_sine_wav(w48_1, sample_rate=48000, num_samples=48000)
        _write_sine_wav(w48_2, sample_rate=48000, num_samples=36000)
        _write_sine_wav(w44_3, sample_rate=44100, num_samples=44100)

        dev_48_1 = root / "dev_48_1.m4a"
        dev_48_2 = root / "dev_48_2.m4a"
        dev_44_3 = root / "dev_44_3.m4a"
        _encode_fixture(w48_1, dev_48_1, codec="aac", extra=["-b:a", "256k", "-movflags", "+faststart"])
        _encode_fixture(w48_2, dev_48_2, codec="aac", extra=["-b:a", "256k", "-movflags", "+faststart"])
        _encode_fixture(w44_3, dev_44_3, codec="aac", extra=["-b:a", "256k", "-movflags", "+faststart"])

        rel1 = "Alpha/Album One/01 Song One.m4a"
        rel2 = "Alpha/Album One/02 Song Two.m4a"
        rel3 = "Beta/Album Two/01 Steady 44k.m4a"

        # Stage converted 44.1 kHz versions for tracks 1 & 2, and put track 3 in cache
        sync_ipod.transcode_audio_to_44k1(w48_1, staging / rel1, aac_encoder="aac")
        sync_ipod.transcode_audio_to_44k1(w48_2, staging / rel2, aac_encoder="aac")
        (cache / rel3).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dev_44_3, cache / rel3)
        # Also populate cache for manifest sample-rate audit when staging is merged
        (cache / rel1).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(staging / rel1, cache / rel1)
        shutil.copy2(staging / rel2, cache / rel2)

        libgpod, glib = sync_ipod.load_libgpod()
        err = ctypes.POINTER(sync_ipod.GError)()
        self.assertTrue(libgpod.itdb_init_ipod(str(mount).encode(), b"MA448", b"TestPod", ctypes.byref(err)))
        db = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
        self.assertTrue(db)

        music_dir = mount / "iPod_Control" / "Music" / "F00"
        music_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dev_48_1, music_dir / "AA01.m4a")
        shutil.copy2(dev_48_2, music_dir / "AA02.m4a")
        shutil.copy2(dev_44_3, music_dir / "BB03.m4a")

        try:
            mpl = libgpod.itdb_playlist_mpl(db)
            vgm_pl = libgpod.itdb_playlist_new(b"VGM", 0)
            libgpod.itdb_playlist_add(db, vgm_pl, -1)

            specs = [
                ("Song One", "Alpha", "Album One", "AA01.m4a", dev_48_1, 48000, 1000, 1, 100, 9, 1700001234, True),
                ("Song Two", "Alpha", "Album One", "AA02.m4a", dev_48_2, 48000, 750, 2, 0, 3, 1700005678, False),
                ("Steady 44k", "Beta", "Album Two", "BB03.m4a", dev_44_3, 44100, 1000, 1, 100, 12, 1700009999, True),
            ]
            for title, art, alb, fn, fp, sr, dms, tnr, rat, plays, tplayed, in_vgm in specs:
                ptr = libgpod.itdb_track_new()
                tr = ctypes.cast(ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr.title = glib.g_strdup(title.encode())
                tr.artist = glib.g_strdup(art.encode())
                tr.albumartist = glib.g_strdup(art.encode())
                tr.album = glib.g_strdup(alb.encode())
                tr.genre = glib.g_strdup(b"Indie")
                tr.filetype = glib.g_strdup(b"AAC audio file")
                tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{fn}".encode())
                ctypes.c_uint32.from_address(ptr + sync_ipod.OFF_FILETYPE_MARKER).value = 0x4D344120
                tr.size = fp.stat().st_size
                tr.tracklen = dms
                tr.cd_nr = 1
                tr.cds = 1
                tr.track_nr = tnr
                tr.tracks = 3
                tr.bitrate = 256
                tr.samplerate = sr
                tr.rating = rat
                tr.playcount = plays
                tr.time_played = tplayed
                tr.soundcheck = 1500
                libgpod.itdb_track_add(db, ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, ptr, -1)
                if in_vgm:
                    libgpod.itdb_playlist_add_track(vgm_pl, ptr, -1)
            self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
        finally:
            libgpod.itdb_free(db)

        # Add a Play Counts file adding +2 recent plays on Track 1 (preserving rating=100)
        pc_path = mount / "iPod_Control" / "iTunes" / "Play Counts"
        pc_path.write_bytes(
            _make_play_counts_mhdp(
                [
                    (2, 3784300000, 100),  # +2 plays on Track 1 -> total 11
                    (0, 0, 0),
                    (0, 0, 100),
                ]
            )
        )

        manifest = {
            "schema_version": 2,
            "generated_at": "2026-12-06T09:00:00Z",
            "loudness_policy": {},
            "tracks": [
                _manifest_item(
                    artist="Alpha",
                    album="Album One",
                    title="Song One",
                    cache_rel=rel1,
                    dur_ms=1000,
                    track_nr=1,
                    liked=True,
                    vgm=True,
                ),
                _manifest_item(
                    artist="Alpha",
                    album="Album One",
                    title="Song Two",
                    cache_rel=rel2,
                    dur_ms=750,
                    track_nr=2,
                    liked=False,
                    vgm=False,
                ),
                _manifest_item(
                    artist="Beta",
                    album="Album Two",
                    title="Steady 44k",
                    cache_rel=rel3,
                    dur_ms=1000,
                    track_nr=1,
                    liked=True,
                    vgm=True,
                ),
            ],
            "playlists": {"Liked": [rel1, rel3], "VGM": [rel1, rel3]},
        }
        manifest_path = root / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return {
            "mount": mount,
            "cache": cache,
            "staging": staging,
            "backups": backups,
            "manifest": manifest_path,
        }

    def test_dry_run_and_live_inplace_replacement_preserves_dbid_likes_playcounts_and_playlists(self):
        with tempfile.TemporaryDirectory() as td:
            env = self._setup_ipod_with_48k_and_44k(Path(td))
            mount = env["mount"]
            itdb_path = mount / "iPod_Control" / "iTunes" / "iTunesDB"
            pc_path = mount / "iPod_Control" / "iTunes" / "Play Counts"
            f1 = mount / "iPod_Control" / "Music" / "F00" / "AA01.m4a"
            f2 = mount / "iPod_Control" / "Music" / "F00" / "AA02.m4a"
            f3 = mount / "iPod_Control" / "Music" / "F00" / "BB03.m4a"

            # Pre-replacement device audit fails with 2 tracks != 44100 Hz
            pre_audit = sync_ipod.audit_device_sample_rates(str(mount))
            self.assertFalse(pre_audit["ok"])
            self.assertEqual(pre_audit["non_44100_count"], 2)

            # Capture pre-dry-run checksums + snapshot (including dbids and merged playcounts)
            sha_itdb_pre = sync_ipod.sha256_file(str(itdb_path))
            sha_pc_pre = sync_ipod.sha256_file(str(pc_path))
            sha_f1_pre = sync_ipod.sha256_file(str(f1))
            sha_f3_pre = sync_ipod.sha256_file(str(f3))

            libgpod, _ = sync_ipod.load_libgpod()
            err = ctypes.POINTER(sync_ipod.GError)()
            db_pre = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
            snap_before = sync_ipod.snapshot_device_tracks(libgpod, db_pre)
            libgpod.itdb_free(db_pre)
            self.assertTrue(all(v["dbid"] != 0 for v in snap_before.values()))

            # 1. Dry-run (--replace-only --dry-run): lists both changes and touches nothing
            dry_args = argparse.Namespace(
                mount=str(mount),
                device="video",
                manifest=str(env["manifest"]),
                cache_dir=str(env["cache"]),
                staging_dir=str(env["staging"]),
                backup_dir=str(env["backups"]),
                artwork=False,
                init_model="",
                ipod_name="TestPod",
                no_genre_update=False,
                no_soundcheck=False,
                liked_tsv="",
                likes_inbox="",
                clear_device_only_likes=False,
                preserve_device_rating=[],
                remove_loved_playlist=False,
                prune=False,
                replace_only=True,
                dry_run=True,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sync_ipod.sync_ipod(dry_args)
            dry_out = buf.getvalue()

            self.assertIn("In-place 44.1 kHz replacements: would replace 2 track(s)", dry_out)
            self.assertIn("[replace] Alpha - Album One - Song One | sr 48000->44100 | path=:iPod_Control:Music:F00:AA01.m4a", dry_out)
            self.assertIn("[replace] Alpha - Album One - Song Two | sr 48000->44100 | path=:iPod_Control:Music:F00:AA02.m4a", dry_out)
            self.assertNotIn("Steady 44k", dry_out)
            self.assertIn("before_non_44100=2, after_non_44100=0", dry_out)
            self.assertEqual(sync_ipod.sha256_file(str(itdb_path)), sha_itdb_pre)
            self.assertEqual(sync_ipod.sha256_file(str(pc_path)), sha_pc_pre)
            self.assertEqual(sync_ipod.sha256_file(str(f1)), sha_f1_pre)
            self.assertEqual(list(env["backups"].iterdir()), [])

            # 2. Live in-place replacement (--replace-only)
            live_args = argparse.Namespace(**{**vars(dry_args), "dry_run": False})
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                sync_ipod.sync_ipod(live_args)
            live_out = buf2.getvalue()

            self.assertIn("Replaced 2 track(s) in place at 44100 Hz.", live_out)
            self.assertIn("VERIFIED Likes/ratings/play-count audit OK: liked=2, total_plays=26", live_out)
            self.assertIn("VERIFIED sample-rate audit OK: non_44100=0/3", live_out)

            # Verify SHA-checked backup directory contains verified iTunesDB + Play Counts + SHA256SUMS
            bk_dirs = list(env["backups"].iterdir())
            self.assertEqual(len(bk_dirs), 1)
            bk_sums = sync_ipod.read_backup_checksums(str(bk_dirs[0]))
            self.assertEqual(bk_sums["iTunesDB"], sha_itdb_pre)
            self.assertEqual(bk_sums["Play Counts"], sha_pc_pre)

            # Verify replaced files at exact same ipod_path are 44100 Hz while Track 3 was untouched
            self.assertEqual(sync_ipod.read_audio_sample_rate(str(f1)), 44100)
            self.assertEqual(sync_ipod.read_audio_sample_rate(str(f2)), 44100)
            self.assertEqual(sync_ipod.sha256_file(str(f3)), sha_f3_pre)

            # Verify every track's id, dbid, rating, playcount, and playlist membership matches snap_before
            db_post = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
            snap_after = sync_ipod.snapshot_device_tracks(libgpod, db_post)
            libgpod.itdb_free(db_post)
            self.assertEqual(sync_ipod.verify_preservation_audit(snap_before, snap_after, strict_all=True), [])
            for tid, b in snap_before.items():
                a = snap_after[tid]
                self.assertEqual(a["dbid"], b["dbid"])
                self.assertEqual(a["rating"], b["rating"])
                self.assertEqual(a["playcount"], b["playcount"])
                self.assertEqual(a["playlists"], b["playlists"])
                self.assertEqual(a["ipod_path"], b["ipod_path"])
                self.assertEqual(a["samplerate"], 44100)

            # Post-replacement read-only device & manifest sample-rate audits both PASS (0 != 44100)
            post_dev_audit = sync_ipod.audit_device_sample_rates(str(mount))
            post_man_audit = sync_ipod.audit_manifest_sample_rates(str(env["manifest"]), cache_dir=str(env["cache"]))
            self.assertTrue(post_dev_audit["ok"])
            self.assertEqual(post_dev_audit["non_44100_count"], 0)
            self.assertTrue(post_man_audit["ok"])
            self.assertEqual(post_man_audit["non_44100_count"], 0)

    def _make_track3_lossless(self, env: dict, *, title: str | None = None) -> Path:
        """Swap Steady 44k on the iPod for an Apple Lossless file, as Finder leaves a quiet one."""
        dev = env["mount"] / "iPod_Control" / "Music" / "F00" / "BB03.m4a"
        wav = env["mount"].parent / "w44_3.wav"
        _encode_fixture(wav, dev, codec="alac")
        libgpod, glib = sync_ipod.load_libgpod()
        err = ctypes.POINTER(sync_ipod.GError)()
        db = libgpod.itdb_parse(str(env["mount"]).encode(), ctypes.byref(err))
        try:
            node = ctypes.POINTER(sync_ipod.GList).from_address(db)
            while node:
                tr = ctypes.cast(node.contents.data, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                if sync_ipod.cstr(tr.title) == "Steady 44k":
                    tr.filetype = glib.g_strdup(b"Apple Lossless audio file")
                    tr.size = dev.stat().st_size
                    tr.bitrate = 75
                    if title:
                        tr.title = glib.g_strdup(title.encode())
                node = node.contents.next
            self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
        finally:
            libgpod.itdb_free(db)
        return dev

    def _run(self, env: dict, **over) -> str:
        args = dict(
            mount=str(env["mount"]), device="video", manifest=str(env["manifest"]),
            cache_dir=str(env["cache"]), staging_dir="", backup_dir=str(env["backups"]),
            artwork=False, init_model="", ipod_name="TestPod", no_genre_update=False,
            no_soundcheck=False, liked_tsv="", likes_inbox="", clear_device_only_likes=False,
            preserve_device_rating=[], remove_loved_playlist=False, prune=False,
            no_generated_playlists=True, replace_only=True, dry_run=False,
            playcount_state_dir=str(env["mount"].parent / "plays"),
            likes_baseline_dir=str(env["mount"].parent / "likes"),
        )
        args.update(over)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sync_ipod.sync_ipod(argparse.Namespace(**args))
        return buf.getvalue()

    def _tracks(self, env: dict) -> tuple[dict, dict]:
        libgpod, _ = sync_ipod.load_libgpod()
        err = ctypes.POINTER(sync_ipod.GError)()
        db = libgpod.itdb_parse(str(env["mount"]).encode(), ctypes.byref(err))
        types = {}
        node = ctypes.POINTER(sync_ipod.GList).from_address(db)
        while node:
            tr = ctypes.cast(node.contents.data, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            types[sync_ipod.cstr(tr.title)] = sync_ipod.cstr(tr.filetype)
            node = node.contents.next
        snap = sync_ipod.snapshot_device_tracks(libgpod, db)
        libgpod.itdb_free(db)
        return snap, types

    def test_lossless_track_is_replaced_from_the_cache(self):
        # A normal sync and a replacement-only sync, from an AAC or a lossless cached copy.
        for replace_only, lossless_cache in ((True, False), (False, False), (True, True)):
            with self.subTest(replace_only=replace_only, lossless_cache=lossless_cache), \
                    tempfile.TemporaryDirectory() as td:
                env = self._setup_ipod_with_48k_and_44k(Path(td))
                dev = self._make_track3_lossless(env)
                cached = env["cache"] / "Beta/Album Two/01 Steady 44k.m4a"
                if lossless_cache:
                    shutil.copy2(dev, cached)
                before, types = self._tracks(env)
                self.assertEqual(types["Steady 44k"], "Apple Lossless audio file")
                sha = sync_ipod.sha256_file(str(dev))

                dry = self._run(env, replace_only=replace_only, dry_run=True)
                self.assertIn("Apple Lossless on device: 1 to replace", dry)
                self.assertEqual(sync_ipod.sha256_file(str(dev)), sha)

                self._run(env, replace_only=replace_only)
                after, types = self._tracks(env)
                self.assertEqual(types["Steady 44k"], "AAC audio file")
                self.assertTrue(sync_ipod.probe_audio_stream(str(dev))[1].startswith("mp4a"))
                if not lossless_cache:
                    self.assertEqual(sync_ipod.sha256_file(str(dev)), sync_ipod.sha256_file(str(cached)))
                self.assertEqual(sync_ipod.verify_preservation_audit(before, after, strict_all=replace_only), [])
                key = next(k for k, v in before.items() if v["title"] == "Steady 44k")
                for field in ("dbid", "rating", "playcount", "playlists", "ipod_path"):
                    self.assertEqual(after[key][field], before[key][field], field)

                again = self._run(env, replace_only=replace_only, dry_run=True)
                self.assertNotIn("Apple Lossless on device", again)

    def test_lossless_track_without_a_source_or_outside_the_manifest_is_left_alone(self):
        for title in (None, "Only On The iPod"):
            with self.subTest(title=title), tempfile.TemporaryDirectory() as td:
                env = self._setup_ipod_with_48k_and_44k(Path(td))
                dev = self._make_track3_lossless(env, title=title)
                sha = sync_ipod.sha256_file(str(dev))
                if title is None:
                    (env["cache"] / "Beta/Album Two/01 Steady 44k.m4a").unlink()
                out = self._run(env)
                self.assertEqual("1 without a source (left as is)" in out, title is None)
                self.assertIn("Replaced 2 track(s)", out)
                self.assertEqual(sync_ipod.sha256_file(str(dev)), sha)
                self.assertEqual(self._tracks(env)[1][title or "Steady 44k"], "Apple Lossless audio file")

    def test_preservation_audit_fails_and_restores_backup_on_rating_or_playcount_drift(self):
        with tempfile.TemporaryDirectory() as td:
            env = self._setup_ipod_with_48k_and_44k(Path(td))
            mount = env["mount"]
            itdb_path = mount / "iPod_Control" / "iTunes" / "iTunesDB"
            pc_path = mount / "iPod_Control" / "iTunes" / "Play Counts"
            sha_itdb_pre = sync_ipod.sha256_file(str(itdb_path))
            sha_pc_pre = sync_ipod.sha256_file(str(pc_path))
            music = mount / "iPod_Control" / "Music" / "F00"
            audio_pre = {p.name: sync_ipod.sha256_file(str(p)) for p in music.iterdir()}

            orig_snapshot = sync_ipod.snapshot_device_tracks
            call_count = 0

            def _tampered_after_snapshot(libgpod, db):
                nonlocal call_count
                call_count += 1
                snap = orig_snapshot(libgpod, db)
                if call_count >= 2:
                    first_tid = sorted(snap.keys())[0]
                    snap[first_tid]["playcount"] += 1
                return snap

            live_args = argparse.Namespace(
                mount=str(mount),
                device="video",
                manifest=str(env["manifest"]),
                cache_dir=str(env["cache"]),
                staging_dir=str(env["staging"]),
                backup_dir=str(env["backups"]),
                artwork=False,
                init_model="",
                ipod_name="TestPod",
                no_genre_update=False,
                no_soundcheck=False,
                liked_tsv="",
                likes_inbox="",
                clear_device_only_likes=False,
                preserve_device_rating=[],
                remove_loved_playlist=False,
                prune=False,
                replace_only=True,
                dry_run=False,
            )
            with mock.patch.object(sync_ipod, "snapshot_device_tracks", side_effect=_tampered_after_snapshot):
                with self.assertRaises(SystemExit) as ctx:
                    with contextlib.redirect_stdout(io.StringIO()):
                        sync_ipod.sync_ipod(live_args)
            self.assertIn("preservation audit FAILED (restored backup)", str(ctx.exception))

            # Both iTunesDB and Play Counts must be restored byte-for-byte!
            self.assertEqual(sync_ipod.sha256_file(str(itdb_path)), sha_itdb_pre)
            self.assertTrue(pc_path.is_file())
            self.assertEqual(sync_ipod.sha256_file(str(pc_path)), sha_pc_pre)
            # The original audio must survive too, with no leftovers.
            self.assertEqual({p.name: sync_ipod.sha256_file(str(p)) for p in music.iterdir()}, audio_pre)

    def test_replaced_audio_survives_until_success(self):
        for ok in (True, False):
            for same_path in (True, False):
                with self.subTest(ok=ok, same_path=same_path), tempfile.TemporaryDirectory() as td:
                    old = Path(td) / "a.m4a"
                    new = old if same_path else Path(td) / "a.mp3"
                    kept = Path(f"{old}.old") if same_path else old
                    kept.write_text("original")
                    new.write_text("replacement")
                    sync_ipod.finish_replacements([(str(new), str(old), str(kept))], ok)
                    want = {new.name: "replacement"} if ok else {old.name: "original"}
                    self.assertEqual({p.name: p.read_text() for p in Path(td).iterdir()}, want)

    def test_audit_sample_rates_detects_manifest_and_device_violations_readonly(self):
        with tempfile.TemporaryDirectory() as td:
            env = self._setup_ipod_with_48k_and_44k(Path(td))
            bad_manifest = Path(td) / "bad_manifest.json"
            doc = json.loads(env["manifest"].read_text(encoding="utf-8"))
            doc["tracks"][0]["sample_rate"] = 48000
            bad_manifest.write_text(json.dumps(doc), encoding="utf-8")

            m_res = sync_ipod.audit_manifest_sample_rates(str(bad_manifest))
            self.assertFalse(m_res["ok"])
            self.assertEqual(m_res["non_44100_count"], 1)

            cli_args = argparse.Namespace(
                mount=str(env["mount"]),
                manifest=str(bad_manifest),
                cache_dir=str(env["cache"]),
                audit_sample_rates=True,
            )
            with self.assertRaises(SystemExit) as ctx:
                with contextlib.redirect_stdout(io.StringIO()):
                    sync_ipod.run_sample_rate_audit_cli(cli_args)
            self.assertEqual(ctx.exception.code, 1)
