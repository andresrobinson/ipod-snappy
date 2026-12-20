#!/usr/bin/env python3
"""Unit tests for stable-key & fallback in-place album/title/albumartist updates (offline only)."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402


def _mtrack(
    *,
    artist: str,
    album: str,
    title: str,
    rel: str,
    dur_ms: int,
    albumartist: str | None = None,
    liked: bool = True,
    audio_id: str = "",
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
        "albumartist": albumartist if albumartist is not None else artist,
        "sort_albumartist": "",
        "sort_artist": "",
        "genre": "Indie",
        "year": 2020,
        "disc_nr": 0,
        "total_discs": 0,
        "track_nr": 0,
        "total_tracks": 0,
        "compilation": False,
        "dur_ms": dur_ms,
        "liked": liked,
        "rating": 100 if liked else 0,
        "vgm": False,
        "soundcheck": 2000,
    }
    if audio_id:
        item["audio_id"] = audio_id
    return item


def _build_ipod(mount: str, specs: list[dict]) -> dict[str, int]:
    """Create a test iTunesDB + dummy files and return {ipod_path: track_id}."""
    libgpod, glib = sync_ipod.load_libgpod()
    err = ctypes.POINTER(sync_ipod.GError)()
    assert libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err))
    db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    assert db
    music_dir = Path(mount) / "iPod_Control" / "Music" / "F00"
    music_dir.mkdir(parents=True, exist_ok=True)
    try:
        mpl = libgpod.itdb_playlist_mpl(db)
        for sp in specs:
            fpath = music_dir / sp["fname"]
            fpath.write_bytes(b"X" * sp["size"])
            tr_ptr = libgpod.itdb_track_new()
            tr = ctypes.cast(tr_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            tr.title = glib.g_strdup(sp["title"].encode())
            tr.artist = glib.g_strdup(sp["artist"].encode())
            tr.album = glib.g_strdup(sp["album"].encode())
            tr.albumartist = glib.g_strdup(sp.get("albumartist", sp["artist"]).encode())
            tr.genre = glib.g_strdup(b"Indie")
            tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{sp['fname']}".encode())
            tr.size = sp["size"]
            tr.tracklen = sp["tracklen"]
            tr.rating = sp["rating"]
            tr.playcount = sp["playcount"]
            tr.time_played = sp.get("time_played", 1700000000)
            tr.soundcheck = 2000
            libgpod.itdb_track_add(db, tr_ptr, -1)
            libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)
        assert libgpod.itdb_write(db, ctypes.byref(err))
    finally:
        libgpod.itdb_free(db)

    # Re-parse to get assigned track IDs
    ids: dict[str, int] = {}
    db2 = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    assert db2
    try:
        cur = ctypes.POINTER(sync_ipod.GList).from_address(db2)
        while cur:
            tr = ctypes.cast(cur.contents.data, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            ids[sync_ipod.cstr(tr.ipod_path)] = int(tr.id)
            cur = cur.contents.next
    finally:
        libgpod.itdb_free(db2)
    return ids


def _read_tracks(mount: str) -> dict[str, dict]:
    libgpod, _ = sync_ipod.load_libgpod()
    err = ctypes.POINTER(sync_ipod.GError)()
    db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    assert db
    out: dict[str, dict] = {}
    try:
        cur = ctypes.POINTER(sync_ipod.GList).from_address(db)
        while cur:
            tr = ctypes.cast(cur.contents.data, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            ip = sync_ipod.cstr(tr.ipod_path)
            out[ip] = {
                "id": int(tr.id),
                "artist": sync_ipod.cstr(tr.artist),
                "albumartist": sync_ipod.cstr(tr.albumartist),
                "album": sync_ipod.cstr(tr.album),
                "title": sync_ipod.cstr(tr.title),
                "rating": int(tr.rating),
                "playcount": int(tr.playcount),
                "time_played": int(tr.time_played),
            }
            cur = cur.contents.next
    finally:
        libgpod.itdb_free(db)
    return out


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
        remove_loved_playlist=True,
        prune=True,
        dry_run=dry_run,
        init_model=None,
        ipod_name="Test",
    )
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        sync_ipod.sync_ipod(args)
    return buf.getvalue()


class TestInplaceMetadataUpdate(unittest.TestCase):
    def test_album_empty_to_single_and_title_rename_preserves_playcount_and_no_prune(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / "ipod"
            cache = Path(td) / "cache"
            backup = Path(td) / "backups"
            mount.mkdir()
            cache.mkdir()
            backup.mkdir()

            # Create cache files (note: track 2 has different file size + 25ms duration diff like Classic)
            c1 = cache / "Bedroom" / "BEDROOM - In my Head.m4a"
            c1.parent.mkdir(parents=True, exist_ok=True)
            c1.write_bytes(b"A" * 12345)

            c2 = cache / "PLTS" / "PLTS - On & On (Single).m4a"
            c2.parent.mkdir(parents=True, exist_ok=True)
            c2.write_bytes(b"B" * 22222)

            orig_ids = _build_ipod(
                str(mount),
                [
                    {
                        "artist": "BEDROOM",
                        "album": "",
                        "title": "In my Head",
                        "fname": "F1.m4a",
                        "size": 12345,
                        "tracklen": 359212,
                        "rating": 100,
                        "playcount": 7,
                        "time_played": 1700001111,
                    },
                    {
                        "artist": "PLTS",
                        "album": "",
                        "title": "On & On (Single)",
                        "fname": "F2.m4a",
                        "size": 25000,  # different size from cache (re-encoded)
                        "tracklen": 246198,  # +25 ms from manifest
                        "rating": 100,
                        "playcount": 4,
                        "time_played": 1700002222,
                    },
                ],
            )

            manifest = {
                "schema_version": 2,
                "tracks": [
                    _mtrack(
                        artist="BEDROOM",
                        album="In my Head - Single",
                        title="In my Head",
                        rel="Bedroom/BEDROOM - In my Head.m4a",
                        dur_ms=359212,
                        liked=True,
                        audio_id="aid-bedroom-1",
                    ),
                    _mtrack(
                        artist="PLTS",
                        album="On & On - Single",
                        title="On & On",
                        rel="PLTS/PLTS - On & On (Single).m4a",
                        dur_ms=246173,
                        liked=True,
                        audio_id="aid-plts-1",
                    ),
                ],
            }
            mpath = Path(td) / "manifest.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")

            # 1. Dry run: expect 0 add, 0 prune, album=2, title=1
            dry_out = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=True)
            self.assertIn("Would add 0 track(s)", dry_out)
            self.assertIn("Album/Title: would update album=2, title=1", dry_out)
            self.assertIn("Prune: 0 track(s)", dry_out)

            # 2. Live sync: updates in place, writes track_keys.json
            live_out = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=False)
            self.assertIn("Copying 0 missing track(s)", live_out)
            self.assertIn("Album/Title: updated album=2, title=1", live_out)
            self.assertIn("Prune: 0 track(s)", live_out)

            after = _read_tracks(str(mount))
            self.assertEqual(len(after), 2)
            t1 = after[":iPod_Control:Music:F00:F1.m4a"]
            t2 = after[":iPod_Control:Music:F00:F2.m4a"]

            self.assertEqual(t1["id"], orig_ids[":iPod_Control:Music:F00:F1.m4a"])
            self.assertEqual(t1["album"], "In my Head - Single")
            self.assertEqual(t1["title"], "In my Head")
            self.assertEqual(t1["playcount"], 7)
            self.assertEqual(t1["time_played"], 1700001111)
            self.assertEqual(t1["rating"], 100)

            self.assertEqual(t2["id"], orig_ids[":iPod_Control:Music:F00:F2.m4a"])
            self.assertEqual(t2["album"], "On & On - Single")
            self.assertEqual(t2["title"], "On & On")
            self.assertEqual(t2["playcount"], 4)
            self.assertEqual(t2["time_played"], 1700002222)
            self.assertEqual(t2["rating"], 100)

            # Original files untouched, no pruned dir created
            self.assertTrue((mount / "iPod_Control" / "Music" / "F00" / "F1.m4a").is_file())
            self.assertTrue((mount / "iPod_Control" / "Music" / "F00" / "F2.m4a").is_file())
            self.assertFalse((mount / "iPod_Control" / "Snappy" / "pruned").exists())
            self.assertTrue((mount / sync_ipod.TRACK_KEYS_REL_ON_IPOD).is_file())

            # 3. Subsequent sync with completely unrelated album + title + albumartist rename:
            #    matches via stable key (track_keys.json) without pruning or re-adding!
            manifest["tracks"][1]["album"] = "Completely Different Album"
            manifest["tracks"][1]["title"] = "Completely Different Title"
            manifest["tracks"][1]["albumartist"] = "PLTS (Band)"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")

            live_out2 = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=False)
            self.assertIn("Copying 0 missing track(s)", live_out2)
            self.assertIn("Album/Title: updated album=1, title=1", live_out2)
            self.assertIn("Prune: 0 track(s)", live_out2)

            after2 = _read_tracks(str(mount))
            t2b = after2[":iPod_Control:Music:F00:F2.m4a"]
            self.assertEqual(t2b["id"], orig_ids[":iPod_Control:Music:F00:F2.m4a"])
            self.assertEqual(t2b["album"], "Completely Different Album")
            self.assertEqual(t2b["title"], "Completely Different Title")
            self.assertEqual(t2b["albumartist"], "PLTS (Band)")
            self.assertEqual(t2b["playcount"], 4)
            self.assertEqual(t2b["rating"], 100)

    def test_artist_the_reorder_plus_album_rename_matches_in_place(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / "ipod"
            cache = Path(td) / "cache"
            backup = Path(td) / "backups"
            mount.mkdir()
            cache.mkdir()
            backup.mkdir()

            c1 = cache / "The Arcs" / "Lake Superior.m4a"
            c1.parent.mkdir(parents=True, exist_ok=True)
            c1.write_bytes(b"C" * 15000)

            orig_ids = _build_ipod(
                str(mount),
                [
                    {
                        "artist": "Arcs, The",
                        "album": "Lake Superior",
                        "title": "Lake Superior",
                        "fname": "RTOO.m4a",
                        "size": 16000,
                        "tracklen": 210000,
                        "rating": 100,
                        "playcount": 3,
                    }
                ],
            )
            manifest = {
                "schema_version": 2,
                "tracks": [
                    _mtrack(
                        artist="The Arcs",
                        album="Lake Superior - Single",
                        title="Lake Superior",
                        rel="The Arcs/Lake Superior.m4a",
                        dur_ms=210010,
                        liked=True,
                    )
                ],
            }
            mpath = Path(td) / "manifest.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")

            out = _run_sync(str(mount), str(mpath), str(cache), str(backup), dry_run=False)
            self.assertIn("Copying 0 missing track(s)", out)
            self.assertIn("Album/Title: updated album=1, title=0", out)
            self.assertIn("Prune: 0 track(s)", out)
            after = _read_tracks(str(mount))
            t = after[":iPod_Control:Music:F00:RTOO.m4a"]
            self.assertEqual(t["id"], orig_ids[":iPod_Control:Music:F00:RTOO.m4a"])
            self.assertEqual(t["artist"], "The Arcs")
            self.assertEqual(t["album"], "Lake Superior - Single")
            self.assertEqual(t["playcount"], 3)


if __name__ == "__main__":
    unittest.main()
