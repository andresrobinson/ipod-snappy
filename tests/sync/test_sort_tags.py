#!/usr/bin/env python3
"""Unit tests for sort_artist (mhod 23) and sort_albumartist (mhod 28) in sync_ipod.py."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402


def _read_binary_mhods(itdb_path: str) -> dict[str, dict[int, str]]:
    """Parse binary iTunesDB and return {title: {mhod_type: value}} for types 1, 4, 22, 23, 28."""
    raw = Path(itdb_path).read_bytes()
    out: dict[str, dict[int, str]] = {}
    pos = 0
    while True:
        idx = raw.find(b"mhit", pos)
        if idx < 0:
            break
        hdr_len = struct.unpack_from("<I", raw, idx + 4)[0]
        total_len = struct.unpack_from("<I", raw, idx + 8)[0]
        p = idx + hdr_len
        end = idx + total_len
        fields: dict[int, str] = {}
        while p + 24 <= end and raw[p:p + 4] == b"mhod":
            mlen = struct.unpack_from("<I", raw, p + 8)[0]
            mtype = struct.unpack_from("<I", raw, p + 12)[0]
            if mtype in (1, 4, 22, 23, 29):
                slen = struct.unpack_from("<I", raw, p + 28)[0]
                fields[mtype] = raw[p + 40:p + 40 + slen].decode("utf-16le", "replace")
            p += mlen
        out[fields.get(1, "")] = fields
        pos = idx + 4
    return out


class TestSortTags(unittest.TestCase):
    def test_sort_artist_and_sort_albumartist_new_and_in_place(self):
        libgpod, glib = sync_ipod.load_libgpod()
        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(os.path.join(cache, "The Strokes", "Is This It"))
            # Dummy audio file for the new track copy
            Path(cache, "The Strokes", "Is This It", "02 The Modern Age.m4a").write_bytes(b"\x00" * 64)

            # Seed an existing track with old 'Strokes, The' artist/albumartist and NO sort tags,
            # plus a second existing track with an existing sort_artist that must stay untouched when manifest omits sort_artist.
            err = ctypes.POINTER(sync_ipod.GError)()
            self.assertTrue(libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err)))
            db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            self.assertTrue(db)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)

                tr1_ptr = libgpod.itdb_track_new()
                tr1 = ctypes.cast(tr1_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr1.title = glib.g_strdup(b"Is This It")
                tr1.artist = glib.g_strdup(b"Strokes, The")
                tr1.album = glib.g_strdup(b"Is This It")
                tr1.albumartist = glib.g_strdup(b"Strokes, The")
                tr1.ipod_path = glib.g_strdup(b":iPod_Control:Music:F00:T001.m4a")
                tr1.cd_nr = 1
                tr1.track_nr = 1
                libgpod.itdb_track_add(db, tr1_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr1_ptr, -1)

                tr2_ptr = libgpod.itdb_track_new()
                tr2 = ctypes.cast(tr2_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr2.title = glib.g_strdup(b"KeepSort")
                tr2.artist = glib.g_strdup(b"The Shins")
                tr2.album = glib.g_strdup(b"Oh, Inverted World")
                tr2.albumartist = glib.g_strdup(b"The Shins")
                tr2.sort_artist = glib.g_strdup(b"Shins, The")
                tr2.ipod_path = glib.g_strdup(b":iPod_Control:Music:F00:T002.m4a")
                tr2.cd_nr = 1
                tr2.track_nr = 1
                libgpod.itdb_track_add(db, tr2_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr2_ptr, -1)

                self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
            finally:
                libgpod.itdb_free(db)

            manifest_path = os.path.join(td, "manifest.json")
            Path(manifest_path).write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-03T16:00:00-0500",
                "loudness_policy": {},
                "tracks": [
                    {
                        "cache_rel": "The Strokes/Is This It/01 Is This It.m4a",
                        "master_rel": "The Strokes/Is This It/01 Is This It.m4a",
                        "album_rel": "The Strokes/Is This It",
                        "cover_rel": None,
                        "codec": "alac",
                        "title": "Is This It",
                        "artist": "The Strokes",
                        "artists": ["The Strokes"],
                        "album": "Is This It",
                        "albumartist": "The Strokes",
                        "sort_artist": "Strokes, The",
                        "sort_albumartist": "Strokes, The",
                        "genre": "Rock",
                        "year": 2001,
                        "disc_nr": 1,
                        "total_discs": 1,
                        "track_nr": 1,
                        "total_tracks": 11,
                        "compilation": False,
                        "dur_ms": 154000,
                        "liked": False,
                        "rating": 0,
                        "vgm": False,
                        "soundcheck": None,
                    },
                    {
                        "cache_rel": "The Strokes/Is This It/02 The Modern Age.m4a",
                        "master_rel": "The Strokes/Is This It/02 The Modern Age.m4a",
                        "album_rel": "The Strokes/Is This It",
                        "cover_rel": None,
                        "codec": "alac",
                        "title": "The Modern Age",
                        "artist": "The Strokes",
                        "artists": ["The Strokes"],
                        "album": "Is This It",
                        "albumartist": "The Strokes",
                        "sort_artist": "Strokes, The",
                        "sort_albumartist": "Strokes, The",
                        "genre": "Rock",
                        "year": 2001,
                        "disc_nr": 1,
                        "total_discs": 1,
                        "track_nr": 2,
                        "total_tracks": 11,
                        "compilation": False,
                        "dur_ms": 208000,
                        "liked": False,
                        "rating": 0,
                        "vgm": False,
                        "soundcheck": None,
                    },
                    {
                        "cache_rel": "The Shins/Oh, Inverted World/01 KeepSort.m4a",
                        "master_rel": "The Shins/Oh, Inverted World/01 KeepSort.m4a",
                        "album_rel": "The Shins/Oh, Inverted World",
                        "cover_rel": None,
                        "codec": "alac",
                        "title": "KeepSort",
                        "artist": "The Shins",
                        "artists": ["The Shins"],
                        "album": "Oh, Inverted World",
                        "albumartist": "The Shins",
                        "sort_albumartist": "",  # sort_artist omitted, empty sort_albumartist -> preserve existing
                        "genre": "Indie",
                        "year": 2001,
                        "disc_nr": 1,
                        "total_discs": 1,
                        "track_nr": 1,
                        "total_tracks": 11,
                        "compilation": False,
                        "dur_ms": 200000,
                        "liked": False,
                        "rating": 0,
                        "vgm": False,
                        "soundcheck": None,
                    },
                ],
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
                prune=False,
                dry_run=False,
            )
            sync_ipod.sync_ipod(args)

            mhods = _read_binary_mhods(os.path.join(mount, "iPod_Control", "iTunes", "iTunesDB"))
            # Existing track updated in place: natural display names + ', The' in mhod 23 & 29
            self.assertEqual(mhods["Is This It"][4], "The Strokes")
            self.assertEqual(mhods["Is This It"][22], "The Strokes")
            self.assertEqual(mhods["Is This It"][23], "Strokes, The")
            self.assertEqual(mhods["Is This It"][29], "Strokes, The")

            # New track added with natural display names + ', The' in mhod 23 & 29
            self.assertEqual(mhods["The Modern Age"][4], "The Strokes")
            self.assertEqual(mhods["The Modern Age"][22], "The Strokes")
            self.assertEqual(mhods["The Modern Age"][23], "Strokes, The")
            self.assertEqual(mhods["The Modern Age"][29], "Strokes, The")

            # Existing track whose manifest omits sort_artist keeps its existing mhod 23
            self.assertEqual(mhods["KeepSort"][23], "Shins, The")

    def test_in_place_disc_nr_and_total_discs_update(self):
        libgpod, glib = sync_ipod.load_libgpod()
        with tempfile.TemporaryDirectory() as td:
            mount = os.path.join(td, "ipod")
            cache = os.path.join(td, "cache")
            bk = os.path.join(td, "backups")
            os.makedirs(mount)
            os.makedirs(cache)

            err = ctypes.POINTER(sync_ipod.GError)()
            self.assertTrue(libgpod.itdb_init_ipod(mount.encode(), b"MA448", b"Test", ctypes.byref(err)))
            db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
            self.assertTrue(db)
            try:
                mpl = libgpod.itdb_playlist_mpl(db)
                tr_ptr = libgpod.itdb_track_new()
                tr = ctypes.cast(tr_ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                tr.title = glib.g_strdup(b"Reflektor")
                tr.artist = glib.g_strdup(b"Arcade Fire")
                tr.album = glib.g_strdup(b"Reflektor")
                tr.albumartist = glib.g_strdup(b"Arcade Fire")
                tr.ipod_path = glib.g_strdup(b":iPod_Control:Music:F00:T001.m4a")
                tr.cd_nr = 1
                tr.cds = 1
                tr.track_nr = 1
                libgpod.itdb_track_add(db, tr_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)
                self.assertTrue(libgpod.itdb_write(db, ctypes.byref(err)))
            finally:
                libgpod.itdb_free(db)

            manifest_path = os.path.join(td, "manifest.json")
            Path(manifest_path).write_text(json.dumps({
                "schema_version": 2,
                "generated_at": "2026-12-04T06:57:00-0500",
                "loudness_policy": {},
                "tracks": [{
                    "cache_rel": "Arcade Fire/Reflektor/01 Reflektor.m4a",
                    "master_rel": "Arcade Fire/Reflektor/01 Reflektor.m4a",
                    "album_rel": "Arcade Fire/Reflektor",
                    "cover_rel": None,
                    "codec": "alac",
                    "title": "Reflektor",
                    "artist": "Arcade Fire",
                    "artists": ["Arcade Fire"],
                    "album": "Reflektor",
                    "albumartist": "Arcade Fire",
                    "sort_albumartist": "",
                    "genre": "",
                    "year": 2013,
                    "disc_nr": 1,
                    "total_discs": 2,
                    "track_nr": 1,
                    "total_tracks": 7,
                    "compilation": False,
                    "dur_ms": 454000,
                    "liked": False,
                    "rating": 0,
                    "vgm": False,
                    "soundcheck": None,
                }],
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
                prune=False,
                dry_run=False,
            )
            sync_ipod.sync_ipod(args)

            raw = Path(mount, "iPod_Control", "iTunes", "iTunesDB").read_bytes()
            idx = raw.find(b"mhit")
            self.assertGreaterEqual(idx, 0)
            self.assertEqual(struct.unpack_from("<I", raw, idx + 0x5C)[0], 1)  # cd_nr
            self.assertEqual(struct.unpack_from("<I", raw, idx + 0x60)[0], 2)  # cds


if __name__ == "__main__":
    unittest.main(verbosity=2)
