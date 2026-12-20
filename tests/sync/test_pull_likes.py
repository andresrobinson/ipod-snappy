#!/usr/bin/env python3
"""Unit and integration tests for pull_likes.py, liked.tsv, and v2 sync_ipod.py Likes."""
from __future__ import annotations

import argparse
import csv
import ctypes
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import liked  # noqa: E402
import pull_likes  # noqa: E402
import sync_ipod  # noqa: E402



def _manifest_track(
    title: str,
    *,
    artist: str = "Artist",
    albumartist: str = "Artist",
    album: str = "Album",
    disc_nr: int = 1,
    track_nr: int = 1,
    liked: bool = False,
    audio_id: str = "",
) -> dict:
    slug = f"{artist}/{album}/{track_nr:02d} {title}.m4a"
    return {
        "cache_rel": slug,
        "master_rel": slug,
        "album_rel": f"{artist}/{album}",
        "cover_rel": None,
        "codec": "alac",
        "artist": artist,
        "artists": [artist],
        "albumartist": albumartist,
        "album": album,
        "title": title,
        "sort_albumartist": "",
        "genre": "",
        "year": 2020,
        "disc_nr": disc_nr,
        "total_discs": 1,
        "track_nr": track_nr,
        "total_tracks": 10,
        "compilation": False,
        "dur_ms": 1000,
        "liked": liked,
        "rating": 100 if liked else 0,
        "vgm": False,
        "soundcheck": None,
        "audio_id": audio_id,
    }


def _device_track(
    ptr: int,
    title: str,
    *,
    artist: str = "Artist",
    albumartist: str = "Artist",
    album: str = "Album",
    disc_nr: int = 1,
    track_nr: int = 1,
    rating: int = 0,
    playcount: int = 0,
) -> dict:
    return {
        "ptr": ptr,
        "title": title,
        "artist": artist,
        "album": album,
        "albumartist": albumartist,
        "disc_nr": disc_nr,
        "track_nr": track_nr,
        "rating": rating,
        "playcount": playcount,
        "ipod_path": f":iPod_Control:Music:F00:TRK{ptr}.m4a",
    }


class TestLikedTsvAndV2Validation(unittest.TestCase):
    def test_v2_manifest_liked_validation(self):
        self.assertTrue(sync_ipod.track_manifest_liked({"liked": True, "rating": 100}, 2))
        self.assertFalse(sync_ipod.track_manifest_liked({"liked": False, "rating": 0}, 2))
        self.assertEqual(sync_ipod.track_manifest_rating({"liked": True, "rating": 100}, 2), 100)
        self.assertEqual(sync_ipod.track_manifest_rating({"liked": False, "rating": 0}, 2), 0)

        for bad in (
            {"liked": "yes", "rating": 100},
            {"liked": True, "rating": 80},
            {"liked": False, "rating": 60},
            {"liked": False, "rating": 100},
            {"rating": 100},  # missing liked bool
        ):
            with self.assertRaises(ValueError):
                sync_ipod.track_manifest_liked(bad, 2)

    def test_liked_tsv_format_sorted_validation_and_atomic_bak(self):
        rows = [
            liked.Track("Z/Alb/02 Two.m4a", "Z", "Alb", 1, 2, "Two", "sha2"),
            liked.Track("A/Alb/01 One.m4a", "A", "Alb", 1, 1, "One", "sha1"),
        ]
        tsv = pull_likes.dump_liked_tsv(rows)
        lines = tsv.splitlines()
        self.assertEqual(lines[0], "#liked v1")
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[1].startswith("A/Alb/01 One.m4a\t"))
        self.assertTrue(lines[2].startswith("Z/Alb/02 Two.m4a\t"))

        parsed = pull_likes.parse_liked_tsv(tsv)
        self.assertEqual([r.relpath for r in parsed], ["A/Alb/01 One.m4a", "Z/Alb/02 Two.m4a"])
        self.assertEqual(parsed[0].audio_id, "sha1")

        # Forbidden tab/newline in field rejected
        with self.assertRaises(ValueError):
            pull_likes.dump_liked_tsv([liked.Track("a.m4a", "A\tB", "X", 1, 1, "T", "")])
        with self.assertRaises(ValueError):
            pull_likes.dump_liked_tsv([liked.Track("a.m4a", "A", "X\nY", 1, 1, "T", "")])

        # Atomic write + .bak
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "liked.tsv")
            pull_likes.write_liked_tsv_atomic([rows[1]], p)
            self.assertFalse(os.path.exists(p + ".bak"))
            pull_likes.write_liked_tsv_atomic(rows, p)
            self.assertTrue(os.path.isfile(p + ".bak"))
            self.assertEqual(len(pull_likes.load_liked_tsv(p + ".bak")), 1)
            self.assertEqual(len(pull_likes.load_liked_tsv(p)), 2)

    def test_otg_playlist_name_matching(self):
        for name in ("On-The-Go", "On-The-Go 1", "on-the-go 12", "OTG Playlist", "OTG Playlist 1", "otg playlist 3"):
            self.assertTrue(sync_ipod.is_otg_playlist_name(name), f"Expected OTG match: {name!r}")
        for name in ("VGM", "Loved", "Liked", "OTG Mix", "My On-The-Go"):
            self.assertFalse(sync_ipod.is_otg_playlist_name(name), f"Unexpected OTG match: {name!r}")

class TestPullLikesDiffAnd3WayMerge(unittest.TestCase):
    def test_rating_100_only_is_liked_and_1_to_4_stars_are_not_liked(self):
        manifest = {
            "schema_version": 2,
            "generated_at": "2026-12-03T14:40:00-0500",
            "tracks": [
                _manifest_track("Liked By 5Star", track_nr=1, liked=False),
                _manifest_track("Stock 4Star Not Liked", track_nr=2, liked=False),
                _manifest_track("Unliked To 0", track_nr=3, liked=True),
                _manifest_track("Downgraded To 3Star Is Unliked", track_nr=4, liked=True),
                _manifest_track("Missing From Device", track_nr=5, liked=True),
                _manifest_track("Duplicate Mixed", track_nr=6, liked=True),
                _manifest_track("Unchanged Liked", track_nr=7, liked=True),
            ],
        }
        device = [
            _device_track(1, "Liked By 5Star", track_nr=1, rating=100, playcount=4),
            _device_track(2, "Stock 4Star Not Liked", track_nr=2, rating=80),   # 4 stars -> NOT Liked
            _device_track(3, "Unliked To 0", track_nr=3, rating=0),
            _device_track(4, "Downgraded To 3Star Is Unliked", track_nr=4, rating=60),  # 3 stars -> NOT Liked
            # Track 5 absent -> must NOT appear in removed_likes
            _device_track(6, "Duplicate Mixed", track_nr=6, rating=100),
            _device_track(60, "Duplicate Mixed", track_nr=6, rating=0),
            _device_track(7, "Unchanged Liked", track_nr=7, rating=100),
            _device_track(99, "Orphan 5Star", album="Old Album", track_nr=1, rating=100),
            _device_track(100, "Orphan 4Star", album="Old Album", track_nr=2, rating=80),  # ignored (not Liked)
        ]

        rep = pull_likes.diff_likes(device, manifest, mount="local/test", play_counts_present=True)
        self.assertEqual(rep["schema_version"], 2)
        self.assertEqual(rep["baseline_source"], "manifest")
        self.assertEqual([r["title"] for r in rep["added_likes"]], ["Liked By 5Star"])
        self.assertEqual(
            {r["title"] for r in rep["removed_likes"]},
            {"Unliked To 0", "Downgraded To 3Star Is Unliked"},
        )
        self.assertEqual([r["title"] for r in rep["unmatched_device_liked"]], ["Orphan 5Star"])

        # JSON & CSV export
        with tempfile.TemporaryDirectory() as td:
            jp = os.path.join(td, "report.json")
            cp = os.path.join(td, "report.csv")
            pull_likes.write_json_report(rep, jp)
            pull_likes.write_csv_report(rep, cp)
            loaded = json.loads(Path(jp).read_text(encoding="utf-8"))
            self.assertNotIn("_device_state_by_rel", loaded)
            self.assertEqual(loaded["summary"]["added_likes"], 1)
            self.assertEqual(loaded["summary"]["removed_likes"], 2)
            with open(cp, "r", encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 4)

    def test_three_way_merge_conflicts_and_non_path_rewrite(self):
        t1 = _manifest_track("DeviceLiked", track_nr=1, liked=False, audio_id="id1")
        t2 = _manifest_track("DeviceUnliked", track_nr=2, liked=True, audio_id="id2")
        t3 = _manifest_track("MasterOnlyLiked", track_nr=3, liked=False, audio_id="id3")
        t4 = _manifest_track("ConflictBothChanged", track_nr=4, liked=False, audio_id="id4")
        t5 = _manifest_track("ConvergedLiked", track_nr=5, liked=False, audio_id="id5")
        t6 = _manifest_track("RenamedMatchedByAudioId", track_nr=6, liked=True, audio_id="id6")

        # Base (iPod_Control/Snappy/liked.tsv at last sync): t2, t6
        base_rows = [
            liked.Track(t2["master_rel"], "Artist", "Album", 1, 2, t2["title"], "id2"),
            liked.Track(t6["master_rel"], "Artist", "Album", 1, 6, t6["title"], "id6"),
        ]

        master_rows = [
            liked.Track(t2["master_rel"], "Artist", "Album", 1, 2, t2["title"], "id2"),
            liked.Track(t3["master_rel"], "Artist", "Album", 1, 3, t3["title"], "id3"),
            liked.Track(t5["master_rel"], "Artist", "Album", 1, 5, t5["title"], "id5"),
            liked.Track("OldDir/06 OldName.m4a", "Artist", "Album", 1, 6, t6["title"], "id6"),
        ]

        manifest = {"schema_version": 2, "tracks": [t1, t2, t3, t4, t5, t6]}
        device = [
            _device_track(1, t1["title"], track_nr=1, rating=100),  # device liked (0->1)
            _device_track(2, t2["title"], track_nr=2, rating=0),    # device unliked (1->0)
            _device_track(3, t3["title"], track_nr=3, rating=0),    # unchanged on device; master liked
            _device_track(4, t4["title"], track_nr=4, rating=0),    # unchanged
            _device_track(5, t5["title"], track_nr=5, rating=100),  # both liked (converged)
            _device_track(6, t6["title"], track_nr=6, rating=100),  # unchanged; master had old path
        ]

        rep = pull_likes.diff_likes(device, manifest, mount="local/test", play_counts_present=True, baseline_liked_rows=base_rows)
        self.assertEqual(rep["baseline_source"], "ipod_liked_tsv")
        merged, applied, conflicts, warnings = pull_likes.merge_liked_3way(rep["_device_state_by_rel"], master_rows)

        self.assertEqual([(c["relpath"], c["action"]) for c in applied], [
            (t1["master_rel"], "like"),
            (t2["master_rel"], "unlike"),
        ])
        self.assertEqual(conflicts, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("audio_id", warnings[0])
        merged_rels = {r.relpath for r in merged}
        self.assertEqual(merged_rels, {t1["master_rel"], t3["master_rel"], t5["master_rel"], t6["master_rel"]})


class TestSyncAndPullLikesIntegration(unittest.TestCase):
    def test_sync_copies_liked_tsv_to_ipod_and_pull_uses_it(self):
        libgpod, glib = sync_ipod.load_libgpod()
        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(cache)

            t1 = _manifest_track("SongOne", track_nr=1, liked=True, audio_id="a1")
            t2 = _manifest_track("SongTwo", track_nr=2, liked=False, audio_id="a2")
            manifest_path = os.path.join(td, "manifest.json")
            Path(manifest_path).write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-03T14:40:00-0500",
                "loudness_policy": {},
                "tracks": [t1, t2],
                "playlists": {"Liked": [t1["cache_rel"]], "VGM": []},
            }), encoding="utf-8")

            src_tsv = os.path.join(td, "liked.tsv")
            pull_likes.write_liked_tsv_atomic([
                liked.Track(t1["master_rel"], "Artist", "Album", 1, 1, "SongOne", "a1")
            ], src_tsv)

            err = ctypes.POINTER(sync_ipod.GError)()
            self.assertTrue(libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err)))
            db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            self.assertTrue(db)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                for idx, tit in enumerate(["SongOne", "SongTwo"], start=1):
                    tr_ptr = libgpod.itdb_track_new()
                    tr = ctypes.cast(tr_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                    tr.title = glib.g_strdup(tit.encode())
                    tr.artist = glib.g_strdup(b"Artist")
                    tr.album = glib.g_strdup(b"Album")
                    tr.albumartist = glib.g_strdup(b"Artist")
                    tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:T{idx:03d}.m4a".encode())
                    tr.cd_nr = 1
                    tr.track_nr = idx
                    tr.rating = 0
                    libgpod.itdb_track_add(db, tr_ptr, -1)
                    libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)
                self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
            finally:
                libgpod.itdb_free(db)

            # Establish an empty last-received baseline for this host addition.
            Path(mount, 'iPod_Control/Device/SysInfo').write_text('SerialNumber: fixture-likes\n')
            baseline = Path(td) / 'bootstrap.tsv'
            baseline.write_bytes(liked._render([]))
            args = argparse.Namespace(
                device='video',
                likes_baseline=str(baseline),
                likes_baseline_dir=str(Path(td) / 'host-likes'),
                expect_host_like_additions=1,
                mount=mount,
                manifest=manifest_path,
                cache_dir=cache,
                backup_dir=bk,
                liked_tsv=src_tsv,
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

            ipod_tsv = os.path.join(mount, sync_ipod.LIKED_TSV_REL_ON_IPOD)
            self.assertTrue(os.path.isfile(ipod_tsv))
            self.assertEqual(Path(ipod_tsv).read_text(encoding="utf-8"), Path(src_tsv).read_text(encoding="utf-8"))

            rep = pull_likes.pull_likes(mount, manifest_path)
            self.assertEqual(rep["baseline_source"], "ipod_liked_tsv")
            self.assertEqual(rep["summary"]["added_likes"], 0)
            self.assertEqual(rep["summary"]["removed_likes"], 0)
