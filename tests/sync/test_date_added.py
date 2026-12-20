#!/usr/bin/env python3
"""Unit tests for per-track date_added -> mhit.time_added support (offline only)."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402

MAC_EPOCH_DELTA = 2082844800


def _mtrack(
    *,
    artist: str,
    album: str,
    title: str,
    rel: str,
    date_added: str | None = None,
    include_date_added: bool = True,
) -> dict:
    item = {
        "cache_rel": rel,
        "master_rel": rel,
        "album_rel": str(Path(rel).parent),
        "cover_rel": None,
        "codec": "alac",
        "title": title,
        "artist": artist,
        "artists": [artist],
        "album": album,
        "albumartist": artist,
        "sort_albumartist": "",
        "sort_artist": "",
        "genre": "Indie",
        "year": 2023,
        "disc_nr": 1,
        "total_discs": 1,
        "track_nr": 1,
        "total_tracks": 1,
        "compilation": False,
        "dur_ms": 180000,
        "liked": False,
        "rating": 0,
        "vgm": False,
        "soundcheck": 1000,
    }
    if include_date_added:
        item["date_added"] = date_added
    return item


def _read_time_added_by_title(mount: str) -> dict[str, int]:
    libgpod, _ = sync_ipod.load_libgpod()
    err = ctypes.POINTER(sync_ipod.GError)()
    db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    assert db
    out: dict[str, int] = {}
    try:
        cur = ctypes.POINTER(sync_ipod.GList).from_address(db)
        while cur:
            tr = ctypes.cast(cur.contents.data, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            out[sync_ipod.cstr(tr.title)] = int(tr.time_added)
            cur = cur.contents.next
    finally:
        libgpod.itdb_free(db)
    return out


def _read_raw_mhit_time_added(itdb_path: Path) -> list[int]:
    """Read raw uint32 mhit.time_added (+0x68, Mac HFS+ epoch) from every mhit in iTunesDB."""
    data = itdb_path.read_bytes()
    vals: list[int] = []
    pos = 0
    while True:
        idx = data.find(b"mhit", pos)
        if idx < 0:
            break
        hdr_len = struct.unpack_from("<I", data, idx + 4)[0]
        if hdr_len >= 0x6C:
            vals.append(struct.unpack_from("<I", data, idx + 0x68)[0])
        pos = idx + 4
    return vals


def _run_sync(mount: str, manifest_path: str, cache_dir: str, backup_dir: str, *, dry_run: bool = False) -> str:
    args = argparse.Namespace(
        mount=mount,
        device="video",
        manifest=manifest_path,
        cache_dir=cache_dir,
        backup_dir=backup_dir,
        liked_tsv="",
        artwork=False,
        no_soundcheck=False,
        no_genre_update=False,
        clear_device_only_likes=False,
        preserve_device_rating=[],
        remove_loved_playlist=False,
        prune=False,
        dry_run=dry_run,
        init_model=None,
        ipod_name="Test",
    )
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        sync_ipod.sync_ipod(args)
    return buf.getvalue()


class TestDateAdded(unittest.TestCase):
    def test_parse_date_added_iso8601_and_validation(self):
        # 2023-08-15T12:34:56Z == 1692102896
        self.assertEqual(sync_ipod.parse_date_added("2023-08-15T12:34:56Z"), 1692102896)
        self.assertEqual(sync_ipod.parse_date_added("2023-08-15T12:34:56+00:00"), 1692102896)
        self.assertEqual(sync_ipod.parse_date_added("2023-08-15T08:34:56-04:00"), 1692102896)
        self.assertEqual(sync_ipod.parse_date_added("2023-08-15T12:34:56.789Z"), 1692102896)
        self.assertIsNone(sync_ipod.parse_date_added(None))
        self.assertIsNone(sync_ipod.parse_date_added(""))
        with self.assertRaises(ValueError):
            sync_ipod.parse_date_added("not-a-timestamp")
        with self.assertRaises(ValueError):
            sync_ipod.parse_date_added(True)

    def test_new_track_and_existing_track_date_added_and_stability(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / "ipod"
            cache = Path(td) / "cache"
            backup = Path(td) / "backups"
            mount.mkdir()
            cache.mkdir()
            backup.mkdir()

            # Initialize iPod with 2 pre-existing tracks having old copy timestamps
            libgpod, glib = sync_ipod.load_libgpod()
            err = ctypes.POINTER(sync_ipod.GError)()
            assert libgpod.itdb_init_ipod(str(mount).encode(), b"MA448", b"Test", ctypes.byref(err))
            db = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
            assert db
            music_dir = mount / "iPod_Control" / "Music" / "F00"
            music_dir.mkdir(parents=True, exist_ok=True)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                for title, fname, old_ts in (
                    ("Existing Backfill", "E1.m4a", 1700000100),
                    ("Existing No Manifest Date", "E2.m4a", 1700000200),
                ):
                    (music_dir / fname).write_bytes(b"FAKE" * 100)
                    tr_ptr = libgpod.itdb_track_new()
                    tr = ctypes.cast(tr_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                    tr.title = glib.g_strdup(title.encode())
                    tr.artist = glib.g_strdup(b"Artist")
                    tr.album = glib.g_strdup(b"Album")
                    tr.albumartist = glib.g_strdup(b"Artist")
                    tr.genre = glib.g_strdup(b"Indie")
                    tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{fname}".encode())
                    tr.cd_nr = 1
                    tr.cds = 1
                    tr.track_nr = 1
                    tr.tracks = 1
                    tr.tracklen = 180000
                    tr.soundcheck = 1000
                    tr.time_added = old_ts
                    libgpod.itdb_track_add(db, tr_ptr, -1)
                    libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)
                assert libgpod.itdb_write(db, ctypes.byref(err))
            finally:
                libgpod.itdb_free(db)

            # Create cache file for a brand-new track
            new_rel = "Artist/Album/03 New Track.m4a"
            new_cache = cache / new_rel
            new_cache.parent.mkdir(parents=True, exist_ok=True)
            new_cache.write_bytes(b"NEWFAKE" * 200)

            ts_new = 1692102896      # 2023-08-15T12:34:56Z
            ts_backfill = 1640995200  # 2022-01-01T00:00:00Z

            manifest = {
                "schema_version": 2,
                "tracks": [
                    _mtrack(
                        artist="Artist",
                        album="Album",
                        title="Existing Backfill",
                        rel="Artist/Album/01 Existing Backfill.m4a",
                        date_added="2022-01-01T00:00:00Z",
                    ),
                    _mtrack(
                        artist="Artist",
                        album="Album",
                        title="Existing No Manifest Date",
                        rel="Artist/Album/02 Existing No Manifest Date.m4a",
                        date_added=None,
                    ),
                    _mtrack(
                        artist="Artist",
                        album="Album",
                        title="New Track",
                        rel=new_rel,
                        date_added="2023-08-15T12:34:56Z",
                    ),
                ],
            }
            mpath = Path(td) / "manifest.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")

            # 1. Dry run: expects 1 add, 1 in-place date_added update
            dry_out = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=True)
            self.assertIn("Would add 1 track(s)", dry_out)
            self.assertIn("Date Added (time_added): would update 1 track(s)", dry_out)

            # 2. Live sync: writes date_added on new track and backfills existing track; keeps E2 untouched
            live_out = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=False)
            self.assertIn("Copying 1 missing track(s)", live_out)
            self.assertIn("Date Added (time_added): updated 1 track(s)", live_out)

            times = _read_time_added_by_title(str(mount))
            self.assertEqual(times["New Track"], ts_new)
            self.assertEqual(times["Existing Backfill"], ts_backfill)
            self.assertEqual(times["Existing No Manifest Date"], 1700000200)

            # Verify raw mhit +0x68 Mac HFS+ epoch values in binary iTunesDB (libgpod applies host tzoffset)
            raw_vals = sorted(_read_raw_mhit_time_added(mount / "iPod_Control" / "iTunes" / "iTunesDB"))
            self.assertEqual(len(raw_vals), 3)
            self.assertEqual(raw_vals[1] - raw_vals[0], ts_new - ts_backfill)
            self.assertEqual(raw_vals[2] - raw_vals[1], 1700000200 - ts_new)

            # 3. Second sync: completely stable (0 date_added updates, never overwritten with copy time)
            live_out2 = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=False)
            self.assertIn("Copying 0 missing track(s)", live_out2)
            self.assertIn("Date Added (time_added): updated 0 track(s)", live_out2)

            times2 = _read_time_added_by_title(str(mount))
            self.assertEqual(times2, times)


if __name__ == "__main__":
    unittest.main()
