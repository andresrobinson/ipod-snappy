#!/usr/bin/env python3
"""Unit tests for pre-write pull_likes -> likes_inbox workflow (offline only)."""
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

import liked  # noqa: E402
import pull_likes  # noqa: E402
import sync_ipod  # noqa: E402


def _mtrack(title: str, track_nr: int, *, liked_flag: bool, audio_id: str) -> dict:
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
        "sort_artist": "",
        "genre": "Indie",
        "year": 2024,
        "disc_nr": 1,
        "total_discs": 1,
        "track_nr": track_nr,
        "total_tracks": 3,
        "compilation": False,
        "dur_ms": 180000,
        "liked": liked_flag,
        "rating": 100 if liked_flag else 0,
        "vgm": False,
        "soundcheck": 1000,
        "audio_id": audio_id,
    }


def _read_ratings_by_title(mount: str) -> dict[str, int]:
    libgpod, _ = sync_ipod.load_libgpod()
    err = ctypes.POINTER(sync_ipod.GError)()
    db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    assert db
    out: dict[str, int] = {}
    try:
        cur = ctypes.POINTER(sync_ipod.GList).from_address(db)
        while cur:
            tr = ctypes.cast(cur.contents.data, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            out[sync_ipod.cstr(tr.title)] = int(tr.rating)
            cur = cur.contents.next
    finally:
        libgpod.itdb_free(db)
    return out


class TestLikesInbox(unittest.TestCase):
    def test_added_like_to_inbox_unlike_report_only_and_dedup_on_rerun(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / "ipod"
            cache = Path(td) / "cache"
            backup = Path(td) / "backups"
            inbox = Path(td) / "likes_inbox"
            mount.mkdir()
            cache.mkdir()
            backup.mkdir()

            # Manifest: Track1 unliked (device will Like it), Track2 liked (device will Unlike it), Track3 liked (unchanged)
            t1 = _mtrack("Device Added Like", 1, liked_flag=False, audio_id="aid-1")
            t2 = _mtrack("Device Unliked Track", 2, liked_flag=True, audio_id="aid-2")
            t3 = _mtrack("Still Liked", 3, liked_flag=True, audio_id="aid-3")

            mpath = Path(td) / "manifest.json"
            mpath.write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-05T09:30:00-0500",
                "loudness_policy": {},
                "tracks": [t1, t2, t3],
                "playlists": {"Liked": [t2["cache_rel"], t3["cache_rel"]], "VGM": []},
            }), encoding="utf-8")

            # Write baseline liked.tsv onto iPod (Track2 and Track3 were Liked at last sync)
            ipod_tsv = mount / sync_ipod.LIKED_TSV_REL_ON_IPOD
            pull_likes.write_liked_tsv_atomic([
                liked.Track(t2["master_rel"], "Artist", "Album", 1, 2, "Device Unliked Track", "aid-2"),
                liked.Track(t3["master_rel"], "Artist", "Album", 1, 3, "Still Liked", "aid-3"),
            ], str(ipod_tsv))

            # Build iPod DB: Track1 rating=100 (added Like), Track2 rating=0 (unliked), Track3 rating=100 (unchanged)
            libgpod, glib = sync_ipod.load_libgpod()
            err = ctypes.POINTER(sync_ipod.GError)()
            assert libgpod.itdb_init_ipod(str(mount).encode(), b"MA448", b"Test", ctypes.byref(err))
            db = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
            assert db
            music_dir = mount / "iPod_Control" / "Music" / "F00"
            music_dir.mkdir(parents=True, exist_ok=True)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                for idx, (tit, rat) in enumerate([
                    ("Device Added Like", 100),
                    ("Device Unliked Track", 0),
                    ("Still Liked", 100),
                ], start=1):
                    (music_dir / f"T{idx}.m4a").write_bytes(b"FAKE" * 20)
                    p = libgpod.itdb_track_new()
                    tr = ctypes.cast(p, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                    tr.title = glib.g_strdup(tit.encode())
                    tr.artist = glib.g_strdup(b"Artist")
                    tr.album = glib.g_strdup(b"Album")
                    tr.albumartist = glib.g_strdup(b"Artist")
                    tr.genre = glib.g_strdup(b"Indie")
                    tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:T{idx}.m4a".encode())
                    tr.cd_nr = 1
                    tr.cds = 1
                    tr.track_nr = idx
                    tr.tracks = 3
                    tr.tracklen = 180000
                    tr.soundcheck = 1000
                    tr.rating = rat
                    libgpod.itdb_track_add(db, p, -1)
                    libgpod.itdb_playlist_add_track(mpl, p, -1)
                assert libgpod.itdb_write(db, ctypes.byref(err))
            finally:
                libgpod.itdb_free(db)

            def _run(dry_run: bool) -> str:
                args = argparse.Namespace(
                    mount=str(mount),
                    device="video",
                    manifest=str(mpath),
                    cache_dir=str(cache),
                    backup_dir=str(backup),
                    liked_tsv="",
                    likes_inbox=str(inbox),
                    artwork=False,
                    init_model="",
                    ipod_name="Test",
                    no_genre_update=True,
                    no_soundcheck=True,
                    clear_device_only_likes=False,
                    preserve_device_rating=[],
                    remove_loved_playlist=False,
                    prune=False,
                    dry_run=dry_run,
                )
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    sync_ipod.sync_ipod(args)
                return buf.getvalue()

            # 1. Dry run: reports 1 added + 1 unlike pending, writes NO files
            dry_out = _run(dry_run=True)
            self.assertIn("added=1 (dup_skipped=0), unlikes_pending=1 (dup_skipped=0)", dry_out)
            self.assertFalse(inbox.exists())

            # 2. First live sync: writes 1 added-likes JSON and 1 unlikes JSON, preserves BOTH sides
            live_out1 = _run(dry_run=False)
            self.assertIn("added=1 (dup_skipped=0), unlikes_pending=1 (dup_skipped=0)", live_out1)

            files1 = sorted(inbox.glob("*.json"))
            self.assertEqual(len(files1), 2)
            added_files = [f for f in files1 if not f.name.endswith("_unlikes.json")]
            unlike_files = [f for f in files1 if f.name.endswith("_unlikes.json")]
            self.assertEqual(len(added_files), 1)
            self.assertEqual(len(unlike_files), 1)
            self.assertTrue(added_files[0].name.startswith("video_"))
            self.assertTrue(unlike_files[0].name.startswith("video_"))

            added_doc = json.loads(added_files[0].read_text(encoding="utf-8"))
            self.assertEqual(len(added_doc["added_likes"]), 1)
            rec = added_doc["added_likes"][0]
            self.assertEqual(rec["relpath"], t1["master_rel"])
            self.assertEqual(rec["artist"], "Artist")
            self.assertEqual(rec["album"], "Album")
            self.assertEqual(rec["title"], "Device Added Like")
            self.assertEqual(rec["audio_id"], "aid-1")
            self.assertEqual(rec["device"], "video")
            self.assertTrue(rec["first_seen"].endswith("Z"))

            unlike_doc = json.loads(unlike_files[0].read_text(encoding="utf-8"))
            self.assertTrue(unlike_doc["needs_user_confirmation"])
            self.assertEqual(len(unlike_doc["removed_likes"]), 1)
            urec = unlike_doc["removed_likes"][0]
            self.assertEqual(urec["relpath"], t2["master_rel"])
            self.assertEqual(urec["device"], "video")
            self.assertTrue(urec["needs_user_confirmation"])

            # Verify device ratings: Track1 kept at 100, Track2 NOT overwritten back to 100 (stays 0), Track3 stays 100
            ratings1 = _read_ratings_by_title(str(mount))
            self.assertEqual(ratings1["Device Added Like"], 100)
            self.assertEqual(ratings1["Device Unliked Track"], 0)
            self.assertEqual(ratings1["Still Liked"], 100)

            # 3. Second live sync with identical state: NO duplicate files written, ratings unchanged
            live_out2 = _run(dry_run=False)
            self.assertIn("added=0 (dup_skipped=1), unlikes_pending=0 (dup_skipped=1)", live_out2)
            files2 = sorted(inbox.glob("*.json"))
            self.assertEqual(files2, files1)

            ratings2 = _read_ratings_by_title(str(mount))
            self.assertEqual(ratings2, ratings1)


if __name__ == "__main__":
    unittest.main()
