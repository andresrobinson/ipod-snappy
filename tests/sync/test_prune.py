#!/usr/bin/env python3
"""Unit tests for opt-in --prune in sync_ipod.py (offline only)."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402


def _mtrack(title: str, track_nr: int, *, dur_ms: int = 160000, liked: bool = False) -> dict:
    rel = f"Artist/Album/{track_nr:02d} {title}.m4a"
    return {
        "cache_rel": rel,
        "master_rel": rel,
        "album_rel": "Artist/Album",
        "cover_rel": None,
        "codec": "alac",
        "title": title,
        "artist": "Artist",
        "artists": ["Artist"],
        "album": "Album",
        "albumartist": "Artist",
        "sort_albumartist": "",
        "genre": "",
        "year": 2020,
        "disc_nr": 1,
        "total_discs": 1,
        "track_nr": track_nr,
        "total_tracks": 200,
        "compilation": False,
        "dur_ms": dur_ms,
        "liked": liked,
        "rating": 100 if liked else 0,
        "vgm": False,
        "soundcheck": None,
    }


def _build_test_ipod(mount: str, device_specs: list[tuple[str, int, int, int, str]]) -> None:
    """Create a minimal iTunesDB + dummy audio files on mount.

    device_specs: list of (title, track_nr, dur_ms, rating, filename)
    """
    libgpod, glib = sync_ipod.load_libgpod()
    err = ctypes.POINTER(sync_ipod.GError)()
    assert libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err))
    db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    assert db
    music_dir = Path(mount) / "iPod_Control" / "Music" / "F00"
    music_dir.mkdir(parents=True, exist_ok=True)
    try:
        mpl = libgpod.itdb_playlist_mpl(db)
        for tit, tnr, dur, rat, fname in device_specs:
            fpath = music_dir / fname
            fpath.write_bytes(b"FAKEAUDIO:" + fname.encode())
            tr_ptr = libgpod.itdb_track_new()
            tr = ctypes.cast(tr_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            tr.title = glib.g_strdup(tit.encode())
            tr.artist = glib.g_strdup(b"Artist")
            tr.album = glib.g_strdup(b"Album")
            tr.albumartist = glib.g_strdup(b"Artist")
            tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{fname}".encode())
            tr.cd_nr = 1
            tr.track_nr = tnr
            tr.tracklen = dur
            tr.rating = rat
            libgpod.itdb_track_add(db, tr_ptr, -1)
            libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)
        assert libgpod.itdb_write(db, ctypes.byref(err))
    finally:
        libgpod.itdb_free(db)


class TestPrune(unittest.TestCase):
    def test_prune_unlisted_and_duplicate_moves_files_and_separates_liked(self):
        # 250 tracks so 2 prunes (0.8%) is under the 1% safety cap (cap = 2)
        manifest_tracks = [_mtrack(f"Track{i:03d}", i, dur_ms=160000) for i in range(1, 249)]
        # Make Track001 have dur_ms=161560 (like TOPS Chlorine)
        manifest_tracks[0]["dur_ms"] = 161560
        manifest_tracks[0]["liked"] = True
        manifest_tracks[0]["rating"] = 100

        device_specs = [(f"Track{i:03d}", i, 160000, 0, f"T{i:03d}.m4a") for i in range(2, 249)]
        # Track001 has 2 copies: album copy (161560 ms, liked) + removed single (161429 ms, liked)
        device_specs.append(("Track001", 1, 161560, 100, "CHLOR_ALB.m4a"))
        device_specs.append(("Track001", 1, 161429, 100, "CHLOR_SNG.m4a"))
        # Plus 1 unlisted orphan track (not in manifest)
        device_specs.append(("OrphanSong", 250, 180000, 0, "ORPHAN.m4a"))

        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(cache)
            _build_test_ipod(mount, device_specs)

            manifest_path = os.path.join(td, "manifest.json")
            Path(manifest_path).write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-03T15:10:00-0500",
                "loudness_policy": {},
                "tracks": manifest_tracks,
                "playlists": {"Liked": [manifest_tracks[0]["cache_rel"]], "VGM": []},
            }), encoding="utf-8")

            base_args = dict(
                mount=mount,
                manifest=manifest_path,
                cache_dir=cache,
                backup_dir=bk,
                liked_tsv="",
                artwork=False,
                init_model="",
                ipod_name="Test",
                no_genre_update=True,
                no_soundcheck=True,
                clear_device_only_likes=False,
                remove_loved_playlist=False,
                prune=True,
            )

            # 1. Dry-run lists both tracks and separates the Liked duplicate
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sync_ipod.sync_ipod(argparse.Namespace(dry_run=True, **base_args))
            out = buf.getvalue()
            self.assertIn("[unlisted] Artist - Album - OrphanSong (:iPod_Control:Music:F00:ORPHAN.m4a)", out)
            self.assertIn("LIKED tracks flagged for prune (1):", out)
            self.assertIn("[LIKED/duplicate] Artist - Album - Track001 (:iPod_Control:Music:F00:CHLOR_SNG.m4a)", out)
            # Dry-run moved nothing
            self.assertTrue((Path(mount) / "iPod_Control/Music/F00/ORPHAN.m4a").is_file())
            self.assertTrue((Path(mount) / "iPod_Control/Music/F00/CHLOR_SNG.m4a").is_file())

            # 2. Live --prune removes from DB, writes backup JSON, and moves files to Snappy/pruned/<date>/
            sync_ipod.sync_ipod(argparse.Namespace(dry_run=False, **base_args))

            date_str = time.strftime("%Y-%m-%d")
            pruned_dir = Path(mount) / "iPod_Control" / "Snappy" / "pruned" / date_str
            self.assertTrue((pruned_dir / "ORPHAN.m4a").is_file())
            self.assertTrue((pruned_dir / "CHLOR_SNG.m4a").is_file())
            self.assertFalse((Path(mount) / "iPod_Control/Music/F00/ORPHAN.m4a").exists())
            self.assertFalse((Path(mount) / "iPod_Control/Music/F00/CHLOR_SNG.m4a").exists())
            # Album copy kept!
            self.assertTrue((Path(mount) / "iPod_Control/Music/F00/CHLOR_ALB.m4a").is_file())

            # Backup dir contains iTunesDB and pruned_tracks_backup.json
            bk_dirs = list(Path(bk).iterdir())
            self.assertEqual(len(bk_dirs), 1)
            self.assertTrue((bk_dirs[0] / "iTunesDB").is_file())
            pruned_bk = json.loads((bk_dirs[0] / "pruned_tracks_backup.json").read_text(encoding="utf-8"))
            self.assertEqual(len(pruned_bk), 2)

            # Re-parse DB: 250 - 2 = 248 tracks
            libgpod, _ = sync_ipod.load_libgpod()
            err = ctypes.POINTER(sync_ipod.GError)()
            db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            self.assertTrue(db)
            try:
                self.assertEqual(libgpod.itdb_tracks_number(db), 248)
            finally:
                libgpod.itdb_free(db)

    def test_prune_refuses_above_one_percent_cap(self):
        # 50 tracks on device, 2 unlisted (4% > 1% cap of 0) -> must refuse!
        manifest_tracks = [_mtrack(f"Track{i:02d}", i) for i in range(1, 49)]
        device_specs = [(f"Track{i:02d}", i, 160000, 0, f"T{i:02d}.m4a") for i in range(1, 51)]

        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(cache)
            _build_test_ipod(mount, device_specs)

            manifest_path = os.path.join(td, "manifest.json")
            Path(manifest_path).write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-03T15:10:00-0500",
                "loudness_policy": {},
                "tracks": manifest_tracks,
                "playlists": {"Liked": [], "VGM": []},
            }), encoding="utf-8")

            args = argparse.Namespace(
                mount=mount,
                manifest=manifest_path,
                cache_dir=cache,
                backup_dir=bk,
                liked_tsv="",
                artwork=False,
                init_model="",
                ipod_name="Test",
                no_genre_update=True,
                no_soundcheck=True,
                clear_device_only_likes=False,
                remove_loved_playlist=False,
                prune=True,
                dry_run=False,
            )
            with self.assertRaises(SystemExit) as ctx:
                sync_ipod.sync_ipod(args)
            self.assertIn("1% safety cap", str(ctx.exception))
            # No files moved
            self.assertTrue((Path(mount) / "iPod_Control/Music/F00/T49.m4a").is_file())
            self.assertTrue((Path(mount) / "iPod_Control/Music/F00/T50.m4a").is_file())

    def test_expect_prune_and_albumartist_allows_exact_match_above_cap(self):
        # 50 tracks on device: 45 kept ("Artist") + 5 unlisted ("Arpy G.", 10% > 1% cap)
        manifest_tracks = [_mtrack(f"Track{i:02d}", i) for i in range(1, 46)]
        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(cache)

            libgpod, glib = sync_ipod.load_libgpod()
            err = ctypes.POINTER(sync_ipod.GError)()
            assert libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err))
            db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            assert db
            music_dir = Path(mount) / "iPod_Control" / "Music" / "F00"
            music_dir.mkdir(parents=True, exist_ok=True)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                for i in range(1, 46):
                    fname = f"T{i:02d}.m4a"
                    (music_dir / fname).write_bytes(b"KEEP" + fname.encode())
                    p = libgpod.itdb_track_new()
                    tr = ctypes.cast(p, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                    tr.title = glib.g_strdup(f"Track{i:02d}".encode())
                    tr.artist = glib.g_strdup(b"Artist")
                    tr.album = glib.g_strdup(b"Album")
                    tr.albumartist = glib.g_strdup(b"Artist")
                    tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{fname}".encode())
                    tr.cd_nr = 1
                    tr.track_nr = i
                    tr.tracklen = 160000
                    libgpod.itdb_track_add(db, p, -1)
                    libgpod.itdb_playlist_add_track(mpl, p, -1)
                for j in range(1, 6):
                    fname = f"ARPY{j:02d}.m4a"
                    (music_dir / fname).write_bytes(b"ARPY" + fname.encode())
                    p = libgpod.itdb_track_new()
                    tr = ctypes.cast(p, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                    tr.title = glib.g_strdup(f"ArpySong{j:02d}".encode())
                    tr.artist = glib.g_strdup(b"Arpy G.")
                    tr.album = glib.g_strdup(b"Vault")
                    tr.albumartist = glib.g_strdup(b"Arpy G.")
                    tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{fname}".encode())
                    tr.cd_nr = 1
                    tr.track_nr = j
                    tr.tracklen = 160000
                    libgpod.itdb_track_add(db, p, -1)
                    libgpod.itdb_playlist_add_track(mpl, p, -1)
                assert libgpod.itdb_write(db, ctypes.byref(err))
            finally:
                libgpod.itdb_free(db)

            manifest_path = os.path.join(td, "manifest.json")
            Path(manifest_path).write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-05T09:23:20-0500",
                "loudness_policy": {},
                "tracks": manifest_tracks,
                "playlists": {"Liked": [], "VGM": []},
            }), encoding="utf-8")

            def _make_args(**kw):
                base = dict(
                    mount=mount,
                    manifest=manifest_path,
                    cache_dir=cache,
                    backup_dir=bk,
                    liked_tsv="",
                    artwork=False,
                    init_model="",
                    ipod_name="Test",
                    no_genre_update=True,
                    no_soundcheck=True,
                    clear_device_only_likes=False,
                    remove_loved_playlist=False,
                    prune=True,
                    expect_prune=None,
                    expect_prune_albumartist="",
                    dry_run=False,
                )
                base.update(kw)
                return argparse.Namespace(**base)

            # Refuse: wrong count
            with self.assertRaises(SystemExit) as ctx:
                sync_ipod.sync_ipod(_make_args(expect_prune=4, expect_prune_albumartist="Arpy G."))
            self.assertIn("expected exactly 4", str(ctx.exception))

            # Refuse: wrong albumartist
            with self.assertRaises(SystemExit) as ctx:
                sync_ipod.sync_ipod(_make_args(expect_prune=5, expect_prune_albumartist="Someone Else"))
            self.assertIn("do not match --expect-prune-albumartist", str(ctx.exception))

            # Refuse: missing pair
            with self.assertRaises(SystemExit) as ctx:
                sync_ipod.sync_ipod(_make_args(expect_prune=5, expect_prune_albumartist=""))
            self.assertIn("must be passed together", str(ctx.exception))

            # Files still untouched after refusals
            for j in range(1, 6):
                self.assertTrue((music_dir / f"ARPY{j:02d}.m4a").is_file())

            # Pass: exact count=5 AND exact albumartist="Arpy G."
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sync_ipod.sync_ipod(_make_args(expect_prune=5, expect_prune_albumartist="Arpy G."))
            out = buf.getvalue()
            self.assertIn("expect=5 albumartist='Arpy G.' OK", out)
            self.assertIn("Pruned 5 track(s) from DB; moved 5 file(s)", out)

            for j in range(1, 6):
                self.assertFalse((music_dir / f"ARPY{j:02d}.m4a").exists())
            db2 = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            self.assertTrue(db2)
            try:
                self.assertEqual(libgpod.itdb_tracks_number(db2), 45)
            finally:
                libgpod.itdb_free(db2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
