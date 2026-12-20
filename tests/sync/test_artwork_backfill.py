#!/usr/bin/env python3
"""Unit tests for in-place artwork backfill and artwork coverage release gate (offline only)."""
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
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sync_ipod  # noqa: E402


def _make_1x1_png() -> bytes:
    """Build a valid 1x1 RGB PNG image in pure Python."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00\xff\x00\x00"  # filter=0, red pixel
    idat = zlib.compress(raw_scanline)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_m4a_with_covr(png_bytes: bytes) -> bytes:
    """Build a minimal synthetic MP4 blob containing a covr->data atom with embedded PNG."""
    data_atom_payload = struct.pack(">II", 14, 0) + png_bytes  # type 14 = PNG
    data_atom = struct.pack(">I", 8 + len(data_atom_payload)) + b"data" + data_atom_payload
    covr_atom = struct.pack(">I", 8 + len(data_atom)) + b"covr" + data_atom
    return b"\x00\x00\x00\x14ftypM4A \x00\x00\x00\x00M4A " + covr_atom


def _mtrack(title: str, track_nr: int, *, rel: str, cover_rel: str | None) -> dict:
    return {
        "cache_rel": rel,
        "master_rel": rel,
        "album_rel": str(Path(rel).parent),
        "cover_rel": cover_rel,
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
        "total_tracks": 2,
        "compilation": False,
        "dur_ms": 180000,
        "liked": False,
        "rating": 0,
        "vgm": False,
        "soundcheck": 1000,
    }


def _init_ipod_with_tracks(mount: Path, specs: list[tuple[str, int, str, int]]) -> dict[str, int]:
    """Build iPod DB with artwork-less tracks; return {title: track_id}."""
    libgpod, glib = sync_ipod.load_libgpod()
    err = ctypes.POINTER(sync_ipod.GError)()
    assert libgpod.itdb_init_ipod(str(mount).encode(), b"MA448", b"Test", ctypes.byref(err))
    db = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
    assert db
    music_dir = mount / "iPod_Control" / "Music" / "F00"
    music_dir.mkdir(parents=True, exist_ok=True)
    try:
        mpl = libgpod.itdb_playlist_mpl(db)
        for tit, tnr, fname, playcount in specs:
            (music_dir / fname).write_bytes(b"FAKE" * 30)
            p = libgpod.itdb_track_new()
            tr = ctypes.cast(p, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            tr.title = glib.g_strdup(tit.encode())
            tr.artist = glib.g_strdup(b"Artist")
            tr.album = glib.g_strdup(b"Album")
            tr.albumartist = glib.g_strdup(b"Artist")
            tr.genre = glib.g_strdup(b"Indie")
            tr.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:{fname}".encode())
            tr.cd_nr = 1
            tr.cds = 1
            tr.track_nr = tnr
            tr.tracks = len(specs)
            tr.tracklen = 180000
            tr.soundcheck = 1000
            tr.playcount = playcount
            libgpod.itdb_track_add(db, p, -1)
            libgpod.itdb_playlist_add_track(mpl, p, -1)
        assert libgpod.itdb_write(db, ctypes.byref(err))
    finally:
        libgpod.itdb_free(db)

    ids: dict[str, int] = {}
    db2 = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
    assert db2
    try:
        cur = ctypes.POINTER(sync_ipod.GList).from_address(db2)
        while cur:
            p = cur.contents.data
            tr = ctypes.cast(p, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            assert not sync_ipod.track_has_artwork(p)
            ids[sync_ipod.cstr(tr.title)] = int(tr.id)
            cur = cur.contents.next
    finally:
        libgpod.itdb_free(db2)
    return ids


def _run_sync(mount: Path, mpath: Path, cache: Path, backup: Path, *, dry_run: bool) -> str:
    args = argparse.Namespace(
        mount=str(mount),
        device="video",
        manifest=str(mpath),
        cache_dir=str(cache),
        backup_dir=str(backup),
        liked_tsv="",
        likes_inbox="",
        artwork=True,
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


class TestArtworkBackfillAndGate(unittest.TestCase):
    def test_inplace_backfill_from_cover_rel_and_embedded_covr_passes_gate(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / "ipod"
            cache = Path(td) / "cache"
            backup = Path(td) / "backups"
            mount.mkdir()
            cache.mkdir()
            backup.mkdir()

            png = _make_1x1_png()
            # Track 1 has loose cover.jpg; Track 2 has cover_rel=None but embedded covr PNG in cache .m4a
            cov_file = cache / "Artist" / "Album" / "cover.jpg"
            cov_file.parent.mkdir(parents=True, exist_ok=True)
            cov_file.write_bytes(png)

            emb_file = cache / "Artist" / "02 EmbeddedArt.m4a"
            emb_file.write_bytes(_make_m4a_with_covr(png))

            orig_ids = _init_ipod_with_tracks(
                mount,
                [
                    ("LooseCover", 1, "T1.m4a", 5),
                    ("EmbeddedCover", 2, "T2.m4a", 9),
                ],
            )

            mpath = Path(td) / "manifest.json"
            mpath.write_text(json.dumps({
                "schema_version": 2,
                "tracks": [
                    _mtrack("LooseCover", 1, rel="Artist/Album/01 LooseCover.m4a", cover_rel="Artist/Album/cover.jpg"),
                    _mtrack("EmbeddedCover", 2, rel="Artist/02 EmbeddedArt.m4a", cover_rel=None),
                ],
                "playlists": {"Liked": [], "VGM": []},
            }), encoding="utf-8")

            # Dry run reports 2 backfills, 0 no_source_art
            dry_out = _run_sync(mount, mpath, cache, backup, dry_run=True)
            self.assertIn("Artwork backfill: would update 2 track(s) (no_source_art=0)", dry_out)

            # Live run backfills both in place and passes art coverage gate (2/2, missing=0)
            live_out = _run_sync(mount, mpath, cache, backup, dry_run=False)
            self.assertIn("Artwork backfill: updated 2 track(s) (no_source_art=0)", live_out)
            self.assertIn("VERIFIED artwork coverage: 2/2 (missing=0)", live_out)

            # Verify IDs and playcounts preserved, and both tracks now have artwork
            libgpod, _ = sync_ipod.load_libgpod()
            err = ctypes.POINTER(sync_ipod.GError)()
            db = libgpod.itdb_parse(str(mount).encode(), ctypes.byref(err))
            assert db
            try:
                cur = ctypes.POINTER(sync_ipod.GList).from_address(db)
                seen = {}
                while cur:
                    p = cur.contents.data
                    tr = ctypes.cast(p, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
                    tit = sync_ipod.cstr(tr.title)
                    self.assertTrue(sync_ipod.track_has_artwork(p), f"Expected artwork on {tit}")
                    seen[tit] = (int(tr.id), int(tr.playcount))
                    cur = cur.contents.next
                self.assertEqual(seen["LooseCover"], (orig_ids["LooseCover"], 5))
                self.assertEqual(seen["EmbeddedCover"], (orig_ids["EmbeddedCover"], 9))
            finally:
                libgpod.itdb_free(db)

            # Second dry run: 0 backfills needed
            dry_out2 = _run_sync(mount, mpath, cache, backup, dry_run=True)
            self.assertIn("Artwork backfill: would update 0 track(s) (no_source_art=0)", dry_out2)

    def test_art_coverage_gate_fails_when_track_has_no_artwork_source(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / "ipod"
            cache = Path(td) / "cache"
            backup = Path(td) / "backups"
            mount.mkdir()
            cache.mkdir()
            backup.mkdir()

            _init_ipod_with_tracks(mount, [("NoArtAnywhere", 1, "T1.m4a", 0)])
            mpath = Path(td) / "manifest.json"
            mpath.write_text(json.dumps({
                "schema_version": 2,
                "tracks": [
                    _mtrack("NoArtAnywhere", 1, rel="Artist/01 NoArtAnywhere.m4a", cover_rel=None),
                ],
                "playlists": {"Liked": [], "VGM": []},
            }), encoding="utf-8")

            dry_out = _run_sync(mount, mpath, cache, backup, dry_run=True)
            self.assertIn("WARN: Art coverage gate: 1 track(s) would still lack artwork", dry_out)

            with self.assertRaises(SystemExit) as ctx:
                _run_sync(mount, mpath, cache, backup, dry_run=False)
            self.assertIn("Art coverage gate FAILED: 1 track(s)", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
