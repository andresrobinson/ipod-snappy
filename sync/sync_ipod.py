#!/usr/bin/env python3
"""
Local headless iPod sync via libgpod.so.4 (ctypes).

Reads only the local AAC/MP3 audio cache and a pre-built manifest.json
(schema_version 1) — no SSH, no Mac, and no master audio files required.

Features:
  - Backs up iTunesDB (and OTGPlaylistInfo* / Play Counts if present) before writing.
  - Incrementally copies missing delta tracks from the local cache onto the iPod.
  - Writes AAC gapless metadata (pregap, samplecount, postgap, gapless_data, flags)
    parsed from .m4a moov atoms, and backfills existing tracks missing gapless data.
  - Attaches album artwork thumbnails when --artwork is passed (Video 5G/5.5G, Classic 7G).
  - Signs Classic 7G iTunesDB with Hash58 automatically via libgpod when
    iPod_Control/Device/SysInfoExtended is present.
  - Updates artist, albumartist, compilation, genre, and per-track Sound Check in place
    on existing tracks (all three custom firmwares compute album gain on-device as a
    duration-weighted power-domain average of per-track Sound Check).
  - Sets 5-star / 100 ratings from manifest liked/rating (does not create or modify a Loved
    playlist; optional --remove-loved-playlist backs up and removes an existing Loved playlist),
    and syncs VGM in exact manifest order.
  - Backs up and removes On-The-Go playlists (both in iTunesDB and OTGPlaylistInfo*).
  - Re-parses iTunesDB after writing to verify integrity.
  - Supports --dry-run (strictly read-only: no writes to mount or backups).

Usage:
  python3 sync_ipod.py --mount local/mount --dry-run
  python3 sync_ipod.py --mount local/mount --artwork --dry-run
  python3 sync_ipod.py --mount local/mount --artwork --dry-run
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import glob
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

import liked
import likes_baseline
import playcounts
import generated_playlists

DEFAULT_MANIFEST = "local/manifest.json"
DEFAULT_CACHE_DIR = "local/cache"
DEFAULT_BACKUP_DIR = "local/backups"
DEFAULT_LIKES_INBOX = "local/likes_inbox"

TARGET_SAMPLE_RATE = 44100
SOXR_RESAMPLE_FILTER = (
    f"aresample=resampler=soxr:precision=28:osr={TARGET_SAMPLE_RATE}:osf=s16:dither_method=triangular"
)
ITUNSMPB_KEY = "----:com.apple.iTunes:iTunSMPB"

# Sound Check bounds required by iPod firmwares (Mini 2G / Video 5G read u16;
# 0 and 0xFFFF mean "no Sound Check").
SOUNDCHECK_MIN = 1
SOUNDCHECK_MAX = 65534

LIKED_TSV_HEADER = liked.HEADER
LIKED_TSV_REL_ON_IPOD = os.path.join("iPod_Control", "Snappy", liked.FILENAME)
TRACK_KEYS_REL_ON_IPOD = os.path.join("iPod_Control", "Snappy", "track_keys.json")

# Itdb_Track struct field offsets on x86_64 libgpod 0.8.3 (libgpod.so.4)
OFF_TYPE1 = 315             # uint8 (mhit +0x1c: 1 = VBR or Xing/Info header frame, 0 = plain CBR / AAC)
OFF_TYPE2 = 316             # uint8 (mhit +0x1d: 1 = MP3, 0 = AAC)
OFF_COMPILATION = 317       # uint8 (mhit +0x1e)
OFF_FILETYPE_MARKER = 352   # uint32 ('M4A ' = 0x4D344120, 'MP3 ' = 0x4D503320)
OFF_ARTWORK_COUNT = 356     # uint16
OFF_HAS_ARTWORK = 408       # uint8 (1 = has artwork, 2 = no artwork, 0 = unset)
OFF_DBID = 416              # uint64 (mhit +0x70 persistent 64-bit dbid)
OFF_PREGAP = 432            # uint32
OFF_SAMPLECOUNT = 440       # uint64
OFF_POSTGAP = 452           # uint32
OFF_GAPLESS_DATA = 500      # uint32
OFF_GAPLESS_TRACK_FLAG = 508  # uint16
OFF_GAPLESS_ALBUM_FLAG = 510  # uint16
OFF_MHII_LINK = 528         # uint32

_OTG_NAME_RE = re.compile(r"^(?:on-the-go|otg\s+playlist)(?:\s+\d+)?$", re.IGNORECASE)


# --------------------------------------------------------------------------- helpers

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return re.sub(r"[^\w]+|_", " ", s).strip()


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s or "")


def exact_key(album: str, title: str, cd_nr: int, track_nr: int) -> tuple[str, str, int, int]:
    return (norm(album), nfc(title).casefold(), int(cd_nr or 1), int(track_nr or 0))


def clamp_soundcheck(val: int | None) -> int | None:
    if val is None:
        return None
    iv = int(val)
    if iv <= 0:
        return None
    return max(SOUNDCHECK_MIN, min(SOUNDCHECK_MAX, iv))


def parse_date_added(val: object) -> int | None:
    """Parse an ISO-8601 UTC timestamp (or Unix epoch seconds) into int Unix seconds, or None if unset."""
    if val is None:
        return None
    if isinstance(val, bool):
        raise ValueError(f"Invalid date_added={val!r}: expected ISO-8601 UTC string")
    if isinstance(val, (int, float)):
        iv = int(val)
        return iv if iv > 0 else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError as e:
            raise ValueError(f"Invalid ISO-8601 date_added={val!r}: {e}") from e
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = int(dt.timestamp())
        return ts if ts > 0 else None
    raise ValueError(f"Invalid date_added={val!r}: expected ISO-8601 UTC string")


def is_otg_playlist_name(name: str) -> bool:
    return bool(_OTG_NAME_RE.match((name or "").strip()))


def _read_mp4_moov(path: str) -> bytes | None:
    """Locate and read the top-level MP4 'moov' atom anywhere in the file."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            file_size = f.tell()
            pos = 0
            while pos + 8 <= file_size:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                size32 = struct.unpack_from(">I", hdr, 0)[0]
                box_type = hdr[4:8]
                if size32 == 1:
                    if len(hdr) < 16:
                        break
                    box_size = struct.unpack_from(">Q", hdr, 8)[0]
                    hdr_size = 16
                elif size32 == 0:
                    box_size = file_size - pos
                    hdr_size = 8
                else:
                    box_size = size32
                    hdr_size = 8
                if box_size < hdr_size or pos + box_size > file_size:
                    break
                if box_type == b"moov":
                    f.seek(pos)
                    return f.read(box_size)
                pos += box_size
    except OSError:
        return None
    return None


def format_itunsmpb(pregap: int, postgap: int, samplecount: int) -> str:
    """Format Apple's 12-word iTunSMPB gapless string."""
    return (
        f" 00000000 {int(pregap):08X} {int(postgap):08X} {int(samplecount):016X}"
        " 00000000 00000000 00000000 00000000 00000000 00000000 00000000 00000000"
    )


def parse_itunsmpb(text: str) -> tuple[int, int, int] | None:
    """Parse (pregap, samplecount, postgap) from an iTunSMPB string."""
    words = (text or "").strip().split()
    if len(words) < 4:
        return None
    try:
        pregap = int(words[1], 16)
        postgap = int(words[2], 16)
        samplecount = int(words[3], 16)
    except ValueError:
        return None
    if pregap < 0 or postgap < 0 or samplecount <= 0:
        return None
    return (pregap, samplecount, postgap)


def _extract_itunsmpb_from_moov(moov: bytes) -> tuple[int, int, int] | None:
    """Extract (pregap, samplecount, postgap) from an iTunSMPB freeform atom inside moov."""
    search_from = 0
    while True:
        idx = moov.find(b"iTunSMPB", search_from)
        if idx < 0:
            return None
        search_from = idx + 8
        if idx < 12 or moov[idx - 8 : idx - 4] != b"name":
            continue
        name_size = struct.unpack_from(">I", moov, idx - 12)[0]
        data_pos = (idx - 12) + name_size
        if data_pos + 16 > len(moov) or moov[data_pos + 4 : data_pos + 8] != b"data":
            continue
        data_size = struct.unpack_from(">I", moov, data_pos)[0]
        if data_size < 16 or data_pos + data_size > len(moov):
            continue
        raw = moov[data_pos + 16 : data_pos + data_size].decode("ascii", "replace")
        parsed = parse_itunsmpb(raw)
        if parsed is not None:
            return parsed


def _parse_moov_stsz(moov: bytes) -> tuple[int, int, int]:
    """Return (sample_size, sample_count, gapless_data_last8) from stsz inside moov."""
    stsz_pos = moov.find(b"stsz")
    if stsz_pos < 4 or stsz_pos + 16 > len(moov):
        return (0, 0, 1)
    sample_size, sample_count = struct.unpack_from(">II", moov, stsz_pos + 8)
    gapless_data = 1
    if sample_size > 0:
        gapless_data = sample_size * min(8, sample_count)
    elif sample_count > 0:
        tbl_end = stsz_pos + 16 + sample_count * 4
        if tbl_end <= len(moov):
            n = min(8, sample_count)
            sizes = struct.unpack_from(f">{n}I", moov, tbl_end - n * 4)
            gapless_data = sum(sizes)
    return (int(sample_size), int(sample_count), int(gapless_data))


def _parse_moov_atoms_gapless(moov: bytes) -> tuple[int, int, int, int] | None:
    """Extract (pregap, samplecount, postgap, gapless_data) from mvhd/mdhd/elst/stsz in moov."""
    elst_pos = moov.find(b"elst")
    mdhd_pos = moov.find(b"mdhd")
    if elst_pos < 4 or mdhd_pos < 4:
        return None

    mdhd_ver = moov[mdhd_pos + 4]
    if mdhd_ver == 0 and mdhd_pos + 24 <= len(moov):
        timescale, total_samples = struct.unpack_from(">II", moov, mdhd_pos + 16)
    elif mdhd_ver == 1 and mdhd_pos + 36 <= len(moov):
        timescale = struct.unpack_from(">I", moov, mdhd_pos + 24)[0]
        total_samples = struct.unpack_from(">Q", moov, mdhd_pos + 28)[0]
    else:
        return None
    if timescale == 0 or total_samples == 0:
        return None

    mvhd_ts = timescale
    mvhd_pos = moov.find(b"mvhd")
    if mvhd_pos >= 4:
        mvhd_ver = moov[mvhd_pos + 4]
        if mvhd_ver == 0 and mvhd_pos + 20 <= len(moov):
            mvhd_ts = struct.unpack_from(">I", moov, mvhd_pos + 16)[0] or timescale
        elif mvhd_ver == 1 and mvhd_pos + 28 <= len(moov):
            mvhd_ts = struct.unpack_from(">I", moov, mvhd_pos + 24)[0] or timescale

    elst_ver = moov[elst_pos + 4]
    entry_count = struct.unpack_from(">I", moov, elst_pos + 8)[0]
    if entry_count < 1:
        return None
    if elst_ver == 0 and elst_pos + 24 <= len(moov):
        seg_dur, media_time = struct.unpack_from(">Ii", moov, elst_pos + 12)
    elif elst_ver == 1 and elst_pos + 32 <= len(moov):
        seg_dur, media_time = struct.unpack_from(">Qq", moov, elst_pos + 12)
    else:
        return None
    if media_time < 0 or seg_dur <= 0:
        return None

    pregap = int(media_time)
    samplecount = int(seg_dur) if mvhd_ts == timescale else int(round(seg_dur * timescale / mvhd_ts))
    if samplecount <= 0:
        return None

    sample_size, frame_count, gapless_data = _parse_moov_stsz(moov)
    if b"mp4a" in moov and sample_size == 0 and frame_count > 0:
        aac_pcm_total = frame_count * 1024
        if aac_pcm_total >= pregap + samplecount and abs(aac_pcm_total - int(total_samples)) <= 4096:
            postgap = aac_pcm_total - pregap - samplecount
        else:
            postgap = max(0, int(total_samples) - pregap - samplecount)
    else:
        postgap = max(0, int(total_samples) - pregap - samplecount)

    return (pregap, samplecount, postgap, gapless_data)


def parse_m4a_gapless(path: str) -> tuple[int, int, int, int] | None:
    """Extract (pregap, samplecount, postgap, gapless_data) from an AAC .m4a file."""
    moov = _read_mp4_moov(path)
    if not moov:
        return None
    _, _, gapless_data = _parse_moov_stsz(moov)
    smpb = _extract_itunsmpb_from_moov(moov)
    if smpb is not None:
        pregap, samplecount, postgap = smpb
        return (pregap, samplecount, postgap, gapless_data)
    return _parse_moov_atoms_gapless(moov)


def read_m4a_basic_tags(path: str) -> dict | None:
    """Read basic MP4 tags (title, artist, albumartist, album, disc_nr, track_nr) without external deps."""
    moov = _read_mp4_moov(path)
    if not moov:
        return None
    ilst_pos = moov.find(b"ilst")
    if ilst_pos < 4:
        return None
    ilst_start = ilst_pos - 4
    ilst_size = struct.unpack_from(">I", moov, ilst_start)[0]
    ilst_end = min(len(moov), ilst_start + ilst_size)
    out: dict[str, object] = {
        "title": "",
        "artist": "",
        "albumartist": "",
        "album": "",
        "disc_nr": 0,
        "track_nr": 0,
    }
    artists: list[str] = []
    aarts: list[str] = []
    p = ilst_start + 8
    while p + 8 <= ilst_end:
        csize = struct.unpack_from(">I", moov, p)[0]
        ctype = moov[p + 4 : p + 8]
        if csize < 8 or p + csize > ilst_end:
            break
        dp = p + 8
        cend = p + csize
        while dp + 16 <= cend:
            dsize = struct.unpack_from(">I", moov, dp)[0]
            dtype = moov[dp + 4 : dp + 8]
            if dsize < 16 or dp + dsize > cend:
                break
            if dtype == b"data":
                payload = moov[dp + 16 : dp + dsize]
                if ctype == b"\xa9nam":
                    out["title"] = payload.decode("utf-8", "replace")
                elif ctype == b"\xa9alb":
                    out["album"] = payload.decode("utf-8", "replace")
                elif ctype == b"\xa9ART":
                    v = payload.decode("utf-8", "replace")
                    if v and v not in artists:
                        artists.append(v)
                elif ctype == b"aART":
                    v = payload.decode("utf-8", "replace")
                    if v and v not in aarts:
                        aarts.append(v)
                elif ctype == b"trkn" and len(payload) >= 4:
                    out["track_nr"] = int(struct.unpack_from(">H", payload, 2)[0])
                elif ctype == b"disk" and len(payload) >= 4:
                    out["disc_nr"] = int(struct.unpack_from(">H", payload, 2)[0])
            dp += dsize
        p += csize
    out["artist"] = " & ".join(artists)
    out["albumartist"] = " & ".join(aarts) if aarts else out["artist"]
    return out


def _inject_itunsmpb_stdlib(path: str, smpb_str: str) -> None:
    """Fallback pure-stdlib MP4 writer to insert/replace ----:com.apple.iTunes:iTunSMPB in faststart .m4a."""
    raw = bytearray(Path(path).read_bytes())
    moov_pos = raw.find(b"moov")
    mdat_pos = raw.find(b"mdat")
    if moov_pos < 4:
        raise ValueError(f"Missing moov atom in {path}")
    moov_start = moov_pos - 4
    moov_size = struct.unpack_from(">I", raw, moov_start)[0]
    moov_end = moov_start + moov_size

    def _find_box(parent_start: int, parent_end: int, fourcc: bytes, header_len: int = 8) -> tuple[int, int] | None:
        cur = parent_start + header_len
        while cur + 8 <= parent_end:
            bsz = struct.unpack_from(">I", raw, cur)[0]
            btp = bytes(raw[cur + 4 : cur + 8])
            if bsz < 8 or cur + bsz > parent_end:
                break
            if btp == fourcc:
                return (cur, cur + bsz)
            cur += bsz
        return None

    udta = _find_box(moov_start, moov_end, b"udta", 8)
    if not udta:
        raise ValueError(f"Missing udta atom in {path}")
    meta = _find_box(udta[0], udta[1], b"meta", 8)
    if not meta:
        raise ValueError(f"Missing meta atom in {path}")
    ilst = _find_box(meta[0], meta[1], b"ilst", 12)
    if not ilst:
        raise ValueError(f"Missing ilst atom in {path}")

    mean_payload = b"com.apple.iTunes"
    name_payload = b"iTunSMPB"
    data_payload = smpb_str.encode("ascii")
    mean_box = struct.pack(">I4sI", 12 + len(mean_payload), b"mean", 0) + mean_payload
    name_box = struct.pack(">I4sI", 12 + len(name_payload), b"name", 0) + name_payload
    data_box = struct.pack(">I4sII", 16 + len(data_payload), b"data", 1, 0) + data_payload
    freeform_body = mean_box + name_box + data_box
    freeform_box = struct.pack(">I4s", 8 + len(freeform_body), b"----") + freeform_body
    delta = len(freeform_box)

    # Update chunk offsets in stco / co64 if moov precedes mdat
    if mdat_pos >= 4 and moov_start < (mdat_pos - 4):
        idx = moov_start
        while True:
            stco_p = raw.find(b"stco", idx, moov_end)
            if stco_p < 0:
                break
            idx = stco_p + 4
            box_st = stco_p - 4
            bsz = struct.unpack_from(">I", raw, box_st)[0]
            cnt = struct.unpack_from(">I", raw, stco_p + 8)[0]
            if box_st + bsz <= moov_end and stco_p + 12 + cnt * 4 <= box_st + bsz:
                for i in range(cnt):
                    off_p = stco_p + 12 + i * 4
                    val = struct.unpack_from(">I", raw, off_p)[0]
                    struct.pack_into(">I", raw, off_p, val + delta)
        idx = moov_start
        while True:
            co64_p = raw.find(b"co64", idx, moov_end)
            if co64_p < 0:
                break
            idx = co64_p + 4
            box_st = co64_p - 4
            bsz = struct.unpack_from(">I", raw, box_st)[0]
            cnt = struct.unpack_from(">I", raw, co64_p + 8)[0]
            if box_st + bsz <= moov_end and co64_p + 12 + cnt * 8 <= box_st + bsz:
                for i in range(cnt):
                    off_p = co64_p + 12 + i * 8
                    val = struct.unpack_from(">Q", raw, off_p)[0]
                    struct.pack_into(">Q", raw, off_p, val + delta)

    for box_s, _ in (moov_start, 0), udta, meta, ilst:
        cur_sz = struct.unpack_from(">I", raw, box_s)[0]
        struct.pack_into(">I", raw, box_s, cur_sz + delta)

    insert_at = ilst[1]
    updated = bytes(raw[:insert_at]) + freeform_box + bytes(raw[insert_at:])
    Path(path).write_bytes(updated)


def write_m4a_itunsmpb(
    path: str,
    pregap: int,
    postgap: int,
    samplecount: int,
    *,
    copy_tags_from: str | None = None,
) -> None:
    """Write Apple's iTunSMPB gapless atom (and optional preserved metadata tags) into an .m4a file."""
    smpb_str = format_itunsmpb(pregap, postgap, samplecount)
    try:
        from mutagen.mp4 import AtomDataType, MP4, MP4FreeForm
    except ImportError:
        _inject_itunsmpb_stdlib(path, smpb_str)
        return

    mp = MP4(path)
    if mp.tags is None:
        mp.add_tags()
    if copy_tags_from and os.path.isfile(copy_tags_from):
        src_mp = MP4(copy_tags_from)
        if src_mp.tags:
            for k, v in src_mp.tags.items():
                if k in ("\xa9too", ITUNSMPB_KEY, "covr"):
                    continue
                mp.tags[k] = v
    mp.tags[ITUNSMPB_KEY] = [MP4FreeForm(smpb_str.encode("ascii"), dataformat=AtomDataType.UTF8)]
    mp.save()


# --------------------------------------------------------------------------- libgpod bindings

class GList(ctypes.Structure):
    pass


GList._fields_ = [
    ("data", ctypes.c_void_p),
    ("next", ctypes.POINTER(GList)),
    ("prev", ctypes.POINTER(GList)),
]


class GError(ctypes.Structure):
    _fields_ = [
        ("domain", ctypes.c_uint32),
        ("code", ctypes.c_int),
        ("message", ctypes.c_char_p),
    ]


class Itdb_Track(ctypes.Structure):
    _fields_ = [
        ("itdb", ctypes.c_void_p), ("title", ctypes.c_void_p), ("ipod_path", ctypes.c_void_p),
        ("album", ctypes.c_void_p), ("artist", ctypes.c_void_p), ("genre", ctypes.c_void_p),
        ("filetype", ctypes.c_void_p), ("comment", ctypes.c_void_p), ("category", ctypes.c_void_p),
        ("composer", ctypes.c_void_p), ("grouping", ctypes.c_void_p), ("description", ctypes.c_void_p),
        ("podcasturl", ctypes.c_void_p), ("podcastrss", ctypes.c_void_p), ("chapterdata", ctypes.c_void_p),
        ("subtitle", ctypes.c_void_p), ("tvshow", ctypes.c_void_p), ("tvepisode", ctypes.c_void_p),
        ("tvnetwork", ctypes.c_void_p), ("albumartist", ctypes.c_void_p), ("keywords", ctypes.c_void_p),
        ("sort_artist", ctypes.c_void_p), ("sort_title", ctypes.c_void_p), ("sort_album", ctypes.c_void_p),
        ("sort_albumartist", ctypes.c_void_p), ("sort_composer", ctypes.c_void_p), ("sort_tvshow", ctypes.c_void_p),
        ("id", ctypes.c_uint32), ("size", ctypes.c_uint32), ("tracklen", ctypes.c_int32),
        ("cd_nr", ctypes.c_int32), ("cds", ctypes.c_int32), ("track_nr", ctypes.c_int32),
        ("tracks", ctypes.c_int32), ("bitrate", ctypes.c_int32), ("samplerate", ctypes.c_uint16),
        ("samplerate_low", ctypes.c_uint16), ("year", ctypes.c_int32), ("volume", ctypes.c_int32),
        ("soundcheck", ctypes.c_uint32), ("time_added", ctypes.c_int64), ("time_modified", ctypes.c_int64),
        ("time_played", ctypes.c_int64), ("bookmark_time", ctypes.c_uint32), ("rating", ctypes.c_uint32),
        ("playcount", ctypes.c_uint32), ("playcount2", ctypes.c_uint32), ("recent_playcount", ctypes.c_uint32),
    ]


class Itdb_Playlist(ctypes.Structure):
    _fields_ = [
        ("itdb", ctypes.c_void_p),
        ("name", ctypes.c_char_p),
        ("type", ctypes.c_uint8),
        ("flag1", ctypes.c_uint8),
        ("flag2", ctypes.c_uint8),
        ("flag3", ctypes.c_uint8),
        ("num", ctypes.c_int32),
        ("members", ctypes.POINTER(GList)),
    ]


def host_sync() -> None:
    # shortcut: Windows has no sync(); eject the iPod safely there, add a volume flush if not enough
    getattr(os, "sync", lambda: None)()


def db_backend() -> str:
    name = os.environ.get("SNAPPY_DB_BACKEND", "pygpod")
    if name not in ("pygpod", "libgpod"):
        raise SystemExit(f"SNAPPY_DB_BACKEND must be pygpod or libgpod, not {name!r}")
    return name


def load_libgpod():
    """The database library: pygpod (default) behind libgpod's interface, or libgpod itself."""
    if db_backend() == "pygpod":
        import pygpod_backend
        return pygpod_backend.load(sys.modules[__name__])
    libgpod = ctypes.CDLL("libgpod.so.4")
    glib = ctypes.CDLL("libglib-2.0.so.0")

    glib.g_strdup.argtypes = [ctypes.c_char_p]
    glib.g_strdup.restype = ctypes.c_void_p

    gerr_pp = ctypes.POINTER(ctypes.POINTER(GError))
    libgpod.itdb_init_ipod.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, gerr_pp]
    libgpod.itdb_init_ipod.restype = ctypes.c_int
    libgpod.itdb_parse.argtypes = [ctypes.c_char_p, gerr_pp]
    libgpod.itdb_parse.restype = ctypes.c_void_p
    libgpod.itdb_write.argtypes = [ctypes.c_void_p, gerr_pp]
    libgpod.itdb_write.restype = ctypes.c_int
    libgpod.itdb_free.argtypes = [ctypes.c_void_p]

    libgpod.itdb_track_new.restype = ctypes.c_void_p
    libgpod.itdb_track_add.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32]
    libgpod.itdb_track_remove.argtypes = [ctypes.c_void_p]
    libgpod.itdb_cp_track_to_ipod.argtypes = [ctypes.c_void_p, ctypes.c_char_p, gerr_pp]
    libgpod.itdb_cp_track_to_ipod.restype = ctypes.c_int
    libgpod.itdb_track_set_thumbnails.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    libgpod.itdb_track_set_thumbnails.restype = ctypes.c_int
    libgpod.itdb_tracks_number.argtypes = [ctypes.c_void_p]
    libgpod.itdb_tracks_number.restype = ctypes.c_uint32

    libgpod.itdb_playlists_number.argtypes = [ctypes.c_void_p]
    libgpod.itdb_playlists_number.restype = ctypes.c_uint32
    libgpod.itdb_playlist_by_nr.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    libgpod.itdb_playlist_by_nr.restype = ctypes.c_void_p
    libgpod.itdb_playlist_mpl.argtypes = [ctypes.c_void_p]
    libgpod.itdb_playlist_mpl.restype = ctypes.c_void_p
    libgpod.itdb_playlist_is_mpl.argtypes = [ctypes.c_void_p]
    libgpod.itdb_playlist_is_mpl.restype = ctypes.c_int
    libgpod.itdb_playlist_by_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    libgpod.itdb_playlist_by_name.restype = ctypes.c_void_p
    libgpod.itdb_playlist_new.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libgpod.itdb_playlist_new.restype = ctypes.c_void_p
    libgpod.itdb_playlist_add.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32]
    libgpod.itdb_playlist_remove.argtypes = [ctypes.c_void_p]
    libgpod.itdb_playlist_add_track.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32]
    libgpod.itdb_playlist_remove_track.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    libgpod.itdb_playlist_contains_track.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    libgpod.itdb_playlist_contains_track.restype = ctypes.c_int
    libgpod.itdb_playlist_tracks_number.argtypes = [ctypes.c_void_p]
    libgpod.itdb_playlist_tracks_number.restype = ctypes.c_uint32

    return libgpod, glib


def cstr(ptr: int | None) -> str:
    if not ptr:
        return ""
    return (ctypes.c_char_p(ptr).value or b"").decode("utf-8", "replace")


def gerr_msg(err: ctypes.POINTER(GError)) -> str:
    if err and err.contents.message:
        return err.contents.message.decode("utf-8", "replace")
    return "unknown"


# --------------------------------------------------------------------------- sync logic

def build_cache_lookup(cache_dir: str) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for root, _, files in os.walk(cache_dir):
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, cache_dir).replace(os.sep, "/")
            lookup[nfc(rel)] = full
    return lookup


def track_manifest_liked(item: dict, schema_version: int) -> bool:
    """Return validated liked bool for a manifest track (v2: liked bool, rating 100 if liked else 0)."""
    if schema_version >= 2:
        liked = item.get("liked")
        if not isinstance(liked, bool):
            raise ValueError(
                f"Invalid v2 liked={liked!r} on {item.get('cache_rel', item.get('title', '?'))!r} (expected bool)"
            )
        expected_r = 100 if liked else 0
        if "rating" in item:
            r = item["rating"]
            if isinstance(r, bool) or not isinstance(r, int) or r != expected_r:
                raise ValueError(
                    f"Inconsistent v2 rating={r!r} for liked={liked!r} on {item.get('cache_rel', '?')!r} "
                    f"(expected {expected_r})"
                )
        return liked
    return bool(item.get("liked")) or int(item.get("rating", 0)) == 100


def track_manifest_rating(item: dict, schema_version: int) -> int:
    """Return iPod rating (100 if liked else 0) for a manifest track."""
    return 100 if track_manifest_liked(item, schema_version) else 0


def copy_liked_tsv_to_ipod(src_tsv: str, mount: str) -> str:
    """Validate via liked.py and atomically copy liked.tsv to <mount>/iPod_Control/Snappy/liked.tsv (with .bak)."""
    payload = Path(src_tsv).read_bytes()
    rows = liked._parse(payload)
    after = liked._render(rows)

    dst_dir = Path(mount) / "iPod_Control" / "Snappy"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / liked.FILENAME
    before = dst.read_bytes() if dst.exists() else None
    liked._save_likes(dst_dir, before, after)
    return str(dst)


def ipod_path_to_fs(mount: str, ipod_path: str) -> str | None:
    """Convert an iTunesDB colon path (':iPod_Control:Music:F00:FILE.m4a') to a filesystem path."""
    if not ipod_path:
        return None
    parts = [p for p in ipod_path.split(":") if p]
    if not parts:
        return None
    return os.path.join(mount, *parts)


def load_track_keys(mount: str) -> dict[str, dict]:
    """Load stable key map (ipod_path -> {master_rel, cache_rel, audio_id}) from iPod_Control/Snappy/track_keys.json."""
    path = os.path.join(mount, TRACK_KEYS_REL_ON_IPOD)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            doc = json.load(f)
        by_path = doc.get("by_ipod_path")
        return by_path if isinstance(by_path, dict) else {}
    except (OSError, ValueError):
        return {}


def save_track_keys(mount: str, tracks: list[dict], find_ptr_fn) -> str:
    """Atomically write iPod_Control/Snappy/track_keys.json mapping ipod_path -> stable manifest keys."""
    by_ipod_path: dict[str, dict] = {}
    for item in tracks:
        ptr = find_ptr_fn(item)
        if not ptr:
            continue
        tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
        ip = cstr(tr.ipod_path)
        if not ip:
            continue
        by_ipod_path[ip] = {
            "master_rel": nfc(item.get("master_rel") or ""),
            "cache_rel": nfc(item.get("cache_rel") or ""),
            "audio_id": str(item.get("audio_id") or ""),
        }
    dst = os.path.join(mount, TRACK_KEYS_REL_ON_IPOD)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    payload = {"schema_version": 1, "by_ipod_path": dict(sorted(by_ipod_path.items()))}
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dst)
    return dst


def match_unmatched_by_fallback(
    unmatched_items: list[dict],
    unclaimed_dev: list[dict],
    cache_sizes: dict[int, int],
) -> dict[int, int]:
    """Match remaining unmatched manifest items to unclaimed device tracks 1-to-1.

    Used when a pre-existing iPod lacks track_keys.json and a track's album or title
    was renamed in the manifest. Never steals already-matched tracks and only matches
    strictly 1-to-1 unique candidates.

    unclaimed_dev entries: {ptr, artist, album, title, size, tracklen}.
    Returns {id(item): ptr}.
    """
    matched: dict[int, int] = {}
    rem_items = list(unmatched_items)
    rem_dev = list(unclaimed_dev)

    def _apply_unique_pairs(pairs: list[tuple[dict, dict]]) -> None:
        nonlocal rem_items, rem_dev
        by_item: dict[int, list[dict]] = {}
        by_ptr: dict[int, list[dict]] = {}
        for it, dv in pairs:
            by_item.setdefault(id(it), []).append(dv)
            by_ptr.setdefault(dv["ptr"], []).append(it)
        claimed_items: set[int] = set()
        claimed_ptrs: set[int] = set()
        for it, dv in pairs:
            iid = id(it)
            p = dv["ptr"]
            if len(by_item[iid]) == 1 and len(by_ptr[p]) == 1:
                matched[iid] = p
                claimed_items.add(iid)
                claimed_ptrs.add(p)
        if claimed_items:
            rem_items = [it for it in rem_items if id(it) not in claimed_items]
            rem_dev = [dv for dv in rem_dev if dv["ptr"] not in claimed_ptrs]

    def _art_key(s: str) -> tuple[str, ...]:
        return tuple(sorted(norm(s).split()))

    # Tier 1: exact (artist_tokens, file_size, duration_ms)
    dev_by_sig: dict[tuple[tuple[str, ...], int, int], list[dict]] = {}
    for dv in rem_dev:
        if dv["size"] > 0 and dv["tracklen"] > 0:
            dev_by_sig.setdefault((_art_key(dv["artist"]), dv["size"], dv["tracklen"]), []).append(dv)
    t1_pairs: list[tuple[dict, dict]] = []
    for it in rem_items:
        sz = cache_sizes.get(id(it), 0)
        dur = int(it.get("dur_ms") or 0)
        if sz > 0 and dur > 0:
            for dv in dev_by_sig.get((_art_key(it["artist"]), sz, dur), []):
                t1_pairs.append((it, dv))
    _apply_unique_pairs(t1_pairs)

    # Tier 2: (artist_tokens, norm(title)) with duration within 1000 ms (handles album '' -> X & 'X, The' -> 'The X')
    dev_by_at: dict[tuple[tuple[str, ...], str], list[dict]] = {}
    for dv in rem_dev:
        dev_by_at.setdefault((_art_key(dv["artist"]), norm(dv["title"])), []).append(dv)
    t2_pairs: list[tuple[dict, dict]] = []
    for it in rem_items:
        dur = int(it.get("dur_ms") or 0)
        for dv in dev_by_at.get((_art_key(it["artist"]), norm(it["title"])), []):
            if dur <= 0 or dv["tracklen"] <= 0 or abs(dv["tracklen"] - dur) <= 1000:
                t2_pairs.append((it, dv))
    _apply_unique_pairs(t2_pairs)

    # Tier 3: artist_tokens + duration within 1000 ms + related title (prefix/substring)
    # Handles simultaneous album '' -> X and title trim like 'On & On (Single)' -> 'On & On'.
    dev_by_art: dict[tuple[str, ...], list[dict]] = {}
    for dv in rem_dev:
        dev_by_art.setdefault(_art_key(dv["artist"]), []).append(dv)
    t3_pairs: list[tuple[dict, dict]] = []
    for it in rem_items:
        dur = int(it.get("dur_ms") or 0)
        nt_it = norm(it["title"])
        if dur <= 0 or not nt_it:
            continue
        for dv in dev_by_art.get(_art_key(it["artist"]), []):
            if dv["tracklen"] <= 0 or abs(dv["tracklen"] - dur) > 1000:
                continue
            nt_dv = norm(dv["title"])
            if nt_dv and (nt_it in nt_dv or nt_dv in nt_it):
                t3_pairs.append((it, dv))
    _apply_unique_pairs(t3_pairs)

    return matched


def plan_prune_candidates(
    all_device_ptrs: list[int],
    tracks: list[dict],
    find_ptrs_fn,
) -> list[dict]:
    """Identify on-device tracks to prune: unlisted tracks and same-entry duplicates.

    Returns a sorted list of dicts: {ptr, title, artist, album, ipod_path, rating, liked, why}.
    """
    # Map each manifest item to its candidate device pointers
    item_candidates: list[tuple[dict, list[int]]] = []
    candidate_union: set[int] = set()
    for it in tracks:
        ptrs = list(dict.fromkeys(find_ptrs_fn(it)))
        if ptrs:
            item_candidates.append((it, ptrs))
            candidate_union.update(ptrs)

    # Process 1-candidate items first so unique matches claim their pointer before multi-candidate items
    item_candidates.sort(key=lambda pair: len(pair[1]))
    kept_ptrs: set[int] = set()

    def keeper_score(ptr: int, item: dict) -> tuple:
        tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
        want_ms = int(item.get("dur_ms") or 0)
        dur_diff = abs(int(tr.tracklen) - want_ms) if want_ms > 0 else 0
        sc = ctypes.c_uint64.from_address(ptr + OFF_SAMPLECOUNT).value
        return (
            0 if ptr not in kept_ptrs else 1,  # prefer an unclaimed pointer
            dur_diff,                           # closest duration to manifest
            0 if int(tr.rating) == 100 else 1,  # prefer Liked copy
            -int(tr.playcount),                 # prefer played copy
            0 if sc > 0 else 1,                 # prefer gapless-populated copy
            int(tr.id),                         # deterministic tie-break
        )

    for it, ptrs in item_candidates:
        best = min(ptrs, key=lambda p: keeper_score(p, it))
        kept_ptrs.add(best)

    to_prune: list[dict] = []
    for ptr in all_device_ptrs:
        if ptr in kept_ptrs:
            continue
        tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
        why = "duplicate" if ptr in candidate_union else "unlisted"
        rating = int(tr.rating)
        to_prune.append({
            "ptr": ptr,
            "id": int(tr.id),
            "title": cstr(tr.title),
            "artist": cstr(tr.artist),
            "albumartist": cstr(tr.albumartist),
            "album": cstr(tr.album),
            "ipod_path": cstr(tr.ipod_path),
            "rating": rating,
            "liked": (rating == 100),
            "why": why,
        })

    to_prune.sort(key=lambda r: (r["why"], r["artist"].casefold(), r["album"].casefold(), r["title"].casefold(), r["ipod_path"]))
    return to_prune


def check_prune_guard(
    to_prune: list[dict],
    existing_cnt: int,
    expect_prune: int | None,
    expect_prune_albumartist: str,
) -> str | None:
    """Validate prune set against either explicit (--expect-prune + --expect-prune-albumartist) or the 1% cap.

    Returns None if pruning is authorized, or a refusal message string otherwise.
    """
    max_allowed = int(existing_cnt * 0.01)
    has_expect_cnt = expect_prune is not None
    has_expect_aa = bool((expect_prune_albumartist or "").strip())

    if has_expect_cnt or has_expect_aa:
        if not (has_expect_cnt and has_expect_aa):
            return "Refusing --prune: --expect-prune and --expect-prune-albumartist must be passed together."
        if len(to_prune) != expect_prune:
            return (
                f"Refusing --prune: expected exactly {expect_prune} track(s) "
                f"for albumartist {expect_prune_albumartist!r}, got {len(to_prune)}."
            )
        want_aa = nfc(expect_prune_albumartist.strip())
        bad = [r for r in to_prune if nfc(r.get("albumartist", "")) != want_aa]
        if bad:
            sample = ", ".join(
                f"{r['albumartist']!r}/{r['artist']!r} - {r['title']!r}" for r in bad[:3]
            )
            return (
                f"Refusing --prune: {len(bad)} of {len(to_prune)} candidate(s) do not match "
                f"--expect-prune-albumartist {expect_prune_albumartist!r} ({sample})."
            )
        return None

    if existing_cnt > 0 and len(to_prune) > max_allowed:
        return (
            f"Refusing --prune: {len(to_prune)} tracks exceeds 1% safety cap "
            f"({max_allowed} of {existing_cnt} existing tracks)."
        )
    return None


def move_pruned_file(mount: str, ipod_path: str, date_str: str) -> str | None:
    """Move a pruned track's file to <mount>/iPod_Control/Snappy/pruned/<date>/ instead of deleting."""
    src = ipod_path_to_fs(mount, ipod_path)
    if not src or not os.path.isfile(src):
        return None
    dst_dir = os.path.join(mount, "iPod_Control", "Snappy", "pruned", date_str)
    os.makedirs(dst_dir, exist_ok=True)
    base = os.path.basename(src)
    dst = os.path.join(dst_dir, base)
    if os.path.exists(dst):
        stem, ext = os.path.splitext(base)
        n = 1
        while os.path.exists(os.path.join(dst_dir, f"{stem}_{n}{ext}")):
            n += 1
        dst = os.path.join(dst_dir, f"{stem}_{n}{ext}")
    shutil.move(src, dst)
    return dst


def load_manifest(manifest_path: str) -> dict:
    with open(manifest_path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    ver = doc.get("schema_version")
    if ver not in (1, 2):
        raise SystemExit(f"Unsupported manifest schema_version={ver!r} (expected 1 or 2)")
    if ver == 2:
        for tr in doc.get("tracks", []):
            try:
                track_manifest_liked(tr, 2)
            except ValueError as e:
                raise SystemExit(str(e))
    for tr in doc.get("tracks", []):
        if "date_added" in tr and tr["date_added"] is not None:
            try:
                parse_date_added(tr["date_added"])
            except ValueError as e:
                raise SystemExit(f"Track {tr.get('cache_rel')!r}: {e}")
    return doc


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _copy_fsync_verified(src: str, dst: str) -> str:
    src_sha = sha256_file(src)
    shutil.copy2(src, dst)
    with open(dst, "rb+") as f:  # Windows cannot flush a read-only handle
        os.fsync(f.fileno())
    dst_sha = sha256_file(dst)
    if src_sha != dst_sha:
        raise SystemExit(
            f"Backup SHA-256 verification failed for {dst}: got {dst_sha}, expected {src_sha}"
        )
    return src_sha


def backup_itunes_dir(mount: str, backup_root: str, host_state_path=None, likes_host_path=None) -> str:
    itunes_dir = os.path.join(mount, "iPod_Control", "iTunes")
    label = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(os.path.normpath(mount)) or "ipod")
    os.makedirs(backup_root, exist_ok=True)
    bk_dir = tempfile.mkdtemp(prefix=f"{label}_{time.strftime('%Y%m%d_%H%M%S')}_", dir=backup_root)
    checksums: list[tuple[str, str]] = []
    for name in ("iTunesDB", "iTunesCDB", "iTunesSD", "Play Counts", "Play Counts.bak"):
        src = os.path.join(itunes_dir, name)
        if os.path.isfile(src):
            digest = _copy_fsync_verified(src, os.path.join(bk_dir, name))
            checksums.append((name, digest))
    for otg_file in sorted(glob.glob(os.path.join(itunes_dir, "OTGPlaylistInfo*"))):
        if os.path.isfile(otg_file):
            bname = os.path.basename(otg_file)
            digest = _copy_fsync_verified(otg_file, os.path.join(bk_dir, bname))
            checksums.append((bname, digest))
    artwork_dir = Path(mount) / "iPod_Control/Artwork"
    (Path(bk_dir) / "Artwork").mkdir()
    for src in sorted(artwork_dir.rglob("*")):
        if src.is_file():
            rel = (Path("Artwork") / src.relative_to(artwork_dir)).as_posix()
            dest = Path(bk_dir) / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            checksums.append((rel, _copy_fsync_verified(str(src), str(dest))))
    (Path(bk_dir) / 'Snappy').mkdir()
    for name in ('play_counts.json', 'track_keys.json', liked.FILENAME, 'generated_playlists.json'):
        src = Path(mount) / 'iPod_Control/Snappy' / name
        if src.is_file():
            rel = 'Snappy/' + name
            checksums.append((rel, _copy_fsync_verified(str(src), str(Path(bk_dir) / rel))))
    if host_state_path is not None:
        host = Path(host_state_path)
        playcounts.atomic_json(Path(bk_dir) / 'host_state.json', {'path': str(host), 'existed': host.exists()})
        checksums.append(('host_state.json', sha256_file(str(Path(bk_dir) / 'host_state.json'))))
        if host.exists():
            checksums.append(('host_play_counts.json', _copy_fsync_verified(str(host), str(Path(bk_dir) / 'host_play_counts.json'))))
    if likes_host_path is not None:
        host = Path(likes_host_path)
        playcounts.atomic_json(Path(bk_dir) / 'host_likes_meta.json', {'path': str(host), 'existed': host.exists()})
        checksums.append(('host_likes_meta.json', sha256_file(str(Path(bk_dir) / 'host_likes_meta.json'))))
        if host.exists():
            checksums.append(('host_likes.json', _copy_fsync_verified(str(host), str(Path(bk_dir) / 'host_likes.json'))))
    sums_path = os.path.join(bk_dir, "SHA256SUMS")
    with open(sums_path, "w", encoding="utf-8") as sf:
        for fname, digest in checksums:
            sf.write(f"{digest}  {fname}\n")
        sf.flush()
        os.fsync(sf.fileno())
    return bk_dir


def read_backup_checksums(bk_dir: str) -> dict[str, str]:
    sums_path = os.path.join(bk_dir, "SHA256SUMS")
    if not os.path.isfile(sums_path):
        raise SystemExit(f"Missing SHA256SUMS in backup dir {bk_dir}")
    out: dict[str, str] = {}
    with open(sums_path, "r", encoding="utf-8") as sf:
        for line in sf:
            line = line.strip()
            if not line:
                continue
            digest, fname = line.split("  ", 1)
            bk_file = os.path.join(bk_dir, fname)
            if not os.path.isfile(bk_file):
                raise SystemExit(f"Missing backup file {bk_file}")
            actual = sha256_file(bk_file)
            if actual != digest:
                raise SystemExit(f"Corrupt backup file {bk_file}: {actual} != {digest}")
            out[fname] = digest
    return out


def restore_itunes_backup(mount: str, bk_dir: str) -> dict[str, str]:
    """Restore iTunes files and the complete artwork set byte-for-byte with SHA checks."""
    itunes_dir = os.path.join(mount, "iPod_Control", "iTunes")
    checksums = read_backup_checksums(bk_dir)
    if (Path(bk_dir) / "Artwork").is_dir():
        artwork_files = {p.relative_to(bk_dir).as_posix() for p in (Path(bk_dir) / "Artwork").rglob("*") if p.is_file()}
        if artwork_files - checksums.keys():
            raise SystemExit("Artwork backup files lack SHA256 checksums; refusing restore")
        artwork_dir = Path(mount) / "iPod_Control/Artwork"
        if artwork_dir.exists():
            shutil.rmtree(artwork_dir)
        artwork_dir.mkdir(parents=True)
    if (Path(bk_dir) / 'Snappy').is_dir():
        (Path(mount) / playcounts.STATE_REL).with_suffix('.pending.json').unlink(missing_ok=True)
        (Path(mount) / generated_playlists.STATE_REL).with_suffix('.pending.json').unlink(missing_ok=True)
        for name in ('play_counts.json', 'track_keys.json', liked.FILENAME, 'generated_playlists.json'):
            if 'Snappy/' + name not in checksums:
                (Path(mount) / 'iPod_Control/Snappy' / name).unlink(missing_ok=True)
    if 'host_state.json' in checksums:
        meta = json.loads((Path(bk_dir) / 'host_state.json').read_text())
        host = Path(meta['path'])
        host.with_suffix('.pending.json').unlink(missing_ok=True)
        if meta['existed']:
            host.parent.mkdir(parents=True, exist_ok=True)
            _copy_fsync_verified(str(Path(bk_dir) / 'host_play_counts.json'), str(host) + '.restore.tmp')
            os.replace(str(host) + '.restore.tmp', host)
        else:
            host.unlink(missing_ok=True)
    if 'host_likes_meta.json' in checksums:
        meta = json.loads((Path(bk_dir) / 'host_likes_meta.json').read_text())
        host = Path(meta['path'])
        host.with_suffix('.pending.json').unlink(missing_ok=True)
        if meta['existed']:
            liked._atomic_write(host, (Path(bk_dir) / 'host_likes.json').read_bytes())
        else:
            host.unlink(missing_ok=True)
    for name in ('Play Counts', 'Play Counts.bak'):
        if name not in checksums:
            (Path(itunes_dir) / name).unlink(missing_ok=True)
    for fname, digest in checksums.items():
        if fname in ('host_state.json', 'host_play_counts.json', 'host_likes_meta.json', 'host_likes.json'):
            continue
        src = os.path.join(bk_dir, fname)
        dst = os.path.join(mount, "iPod_Control", fname) if fname.startswith(("Artwork/", "Snappy/")) else os.path.join(itunes_dir, fname)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + f".restore.{os.getpid()}.tmp"
        shutil.copy2(src, tmp)
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dst)
        actual = sha256_file(dst)
        if actual != digest:
            raise SystemExit(f"Failed to restore {dst} cleanly: {actual} != {digest}")
    host_sync()
    return checksums


def serialize_playlist(pl_ptr: int) -> dict:
    pl = ctypes.cast(pl_ptr, ctypes.POINTER(Itdb_Playlist)).contents
    name = pl.name.decode("utf-8", "replace") if pl.name else ""
    tracks = []
    cur = pl.members
    while cur:
        tr_ptr = cur.contents.data
        if tr_ptr:
            t = ctypes.cast(tr_ptr, ctypes.POINTER(Itdb_Track)).contents
            tracks.append({
                "id": int(t.id),
                "title": cstr(t.title),
                "artist": cstr(t.artist),
                "album": cstr(t.album),
                "ipod_path": cstr(t.ipod_path),
            })
        cur = cur.contents.next
    return {"name": name, "track_count": len(tracks), "tracks": tracks}


# MPEG Layer III tables for LAME/Xing MP3 gapless parsing
_MP3_SR_TABLE = {
    3: (44100, 48000, 32000),  # MPEG 1
    2: (22050, 24000, 16000),  # MPEG 2
    0: (11025, 12000, 8000),   # MPEG 2.5
}
_MP3_BR_L3_V1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MP3_BR_L3_V2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)


def _find_first_mp3_frame(data: bytes) -> int:
    n = len(data)
    pos = 0
    if n >= 10 and data[:3] == b"ID3":
        sz = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        pos = 10 + sz + (10 if (data[5] & 0x10) else 0)
    limit = min(n - 4, pos + 65536)
    for i in range(pos, limit):
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            ver = (data[i + 1] >> 3) & 3
            layer = (data[i + 1] >> 1) & 3
            br_idx = (data[i + 2] >> 4) & 0xF
            sr_idx = (data[i + 2] >> 2) & 3
            if ver != 1 and layer == 1 and 0 < br_idx < 15 and sr_idx < 3:
                return i
    return -1


def mp3_has_xing_or_info(path: str | None) -> bool:
    """Return True if an MP3's first MPEG frame carries a Xing or Info header frame.

    Stock iPod firmware only skips the leading Xing/Info header frame (1152 samples)
    when mhit.type1 == 1; setting type1 = 1 for both VBR (Xing) and LAME CBR (Info)
    files prevents a ~24-26 ms silence gap at track start.
    """
    if not path or not path.lower().endswith(".mp3"):
        return False
    try:
        with open(path, "rb") as f:
            hdr = f.read(10)
            if len(hdr) >= 10 and hdr[:3] == b"ID3":
                sz = ((hdr[6] & 0x7F) << 21) | ((hdr[7] & 0x7F) << 14) | ((hdr[8] & 0x7F) << 7) | (hdr[9] & 0x7F)
                f.seek(10 + sz + (10 if (hdr[5] & 0x10) else 0))
            else:
                f.seek(0)
            data = f.read(65536)
    except OSError:
        return False
    first_pos = _find_first_mp3_frame(data)
    if first_pos < 0:
        return False
    ver = (data[first_pos + 1] >> 3) & 3
    chan = (data[first_pos + 3] >> 6) & 3
    side_info = (17 if chan == 3 else 32) if ver == 3 else (9 if chan == 3 else 17)
    xing_off = first_pos + 4 + side_info
    return xing_off + 4 <= len(data) and data[xing_off:xing_off + 4] in (b"Xing", b"Info")


DEVICE_PROFILES = ("mini", "video", "classic")


def detect_ipod_device(mount: str) -> str:
    """Best-effort device detection from SysInfo/SysInfoExtended or mount name ('mini', 'video', 'classic')."""
    dev_dir = os.path.join(mount, "iPod_Control", "Device")
    for fname in ("SysInfoExtended", "SysInfo"):
        p = os.path.join(dev_dir, fname)
        if os.path.isfile(p):
            try:
                txt = open(p, "r", encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            # Classic 7G (MC293/MC297/MB565/MB562/PB/Classic)
            if any(tok in txt for tok in ("iPod Classic", "MC293", "MC297", "MB565", "MB562", "MB147", "MB029")):
                return "classic"
            # Video 5G / 5.5G (MA002/MA003/MA146/MA147/MA444/MA446/MA448/MA450/M9800)
            if any(tok in txt for tok in ("MA448", "MA450", "MA444", "MA446", "MA002", "MA003", "MA146", "MA147", "xB147")):
                return "video"
            # Mini 1G / 2G (M9160/M9434/M9800..M9807)
            if any(tok in txt for tok in ("M9800", "M9802", "M9804", "M9806", "M9160", "M9434", "iPod mini", "iPod Mini")):
                return "mini"
    base = os.path.basename(os.path.normpath(mount)).lower()
    if "5th" in base or "video" in base:
        return "video"
    if "7th" in base or "classic" in base:
        return "classic"
    if "mini" in base:
        return "mini"
    return "classic"


def parse_mp3_gapless(path: str, device: str = "classic") -> tuple[int, int, int, int] | None:
    """Extract (pregap, samplecount, postgap, gapless_data) from an MP3 with a LAME/Xing header.

    Per-device pregap rule:
      - 'video' (Video 5G/5.5G): stock 5G firmware plays the leading Xing/Info frame as audio,
        so pregap = enc_delay + spf (e.g. 576 + 1152 = 1728 for MPEG-1 Layer III);
        samplecount and postgap are unchanged.
      - 'mini' (Mini 2G): raw pregap = enc_delay (Mini's custom gapless.c adds frame_samples itself).
      - 'classic' (Classic 7G): raw pregap = enc_delay (pending Classic hardware measurement).
    Returns None (leaving mhit fields at 0) when no LAME/Lavc/Lavf header is present.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None

    n = len(data)
    first_pos = _find_first_mp3_frame(data)
    if first_pos < 0:
        return None

    ver = (data[first_pos + 1] >> 3) & 3
    chan = (data[first_pos + 3] >> 6) & 3
    spf = 1152 if ver == 3 else 576
    side_info = (17 if chan == 3 else 32) if ver == 3 else (9 if chan == 3 else 17)
    xing_off = first_pos + 4 + side_info
    if xing_off + 8 > n or data[xing_off:xing_off + 4] not in (b"Xing", b"Info"):
        return None

    flags = struct.unpack_from(">I", data, xing_off + 4)[0]
    p = xing_off + 8
    xing_frames = 0
    if flags & 1:
        if p + 4 > n:
            return None
        xing_frames = struct.unpack_from(">I", data, p)[0]
        p += 4
    if flags & 2:
        p += 4
    if flags & 4:
        p += 100
    if flags & 8:
        p += 4

    has_lame = p + 24 <= n and data[p:p + 4] in (b"LAME", b"Lavc", b"Lavf")
    if not has_lame and device != "video":
        return None

    if has_lame:
        d0, d1, d2 = data[p + 21], data[p + 22], data[p + 23]
        enc_delay = (d0 << 4) | (d1 >> 4)
        enc_padding = ((d1 & 0x0F) << 8) | d2
    else:
        enc_delay = 0
        enc_padding = 0

    # Walk MPEG frames from first_pos to compute exact gapless_data (bytes before last 8 frames)
    frame_sizes: list[int] = []
    cur = first_pos
    while cur + 4 <= n:
        if data[cur] != 0xFF or (data[cur + 1] & 0xE0) != 0xE0:
            break
        f_ver = (data[cur + 1] >> 3) & 3
        f_layer = (data[cur + 1] >> 1) & 3
        f_br_idx = (data[cur + 2] >> 4) & 0xF
        f_sr_idx = (data[cur + 2] >> 2) & 3
        f_pad = (data[cur + 2] >> 1) & 1
        if f_ver == 1 or f_layer != 1 or f_br_idx == 0 or f_br_idx == 15 or f_sr_idx == 3:
            break
        sr = _MP3_SR_TABLE[f_ver][f_sr_idx]
        br = (_MP3_BR_L3_V1 if f_ver == 3 else _MP3_BR_L3_V2)[f_br_idx] * 1000
        fsz = ((144 if f_ver == 3 else 72) * br) // sr + f_pad
        if cur + fsz > n:
            break
        frame_sizes.append(fsz)
        cur += fsz

    total_frames = xing_frames if xing_frames > 0 else max(0, len(frame_sizes) - 1)
    if total_frames <= 0:
        return None

    samplecount = total_frames * spf - enc_delay - enc_padding
    if samplecount <= 0:
        return None

    pregap = enc_delay + (spf if device == "video" else 0)
    postgap = enc_padding
    gapless_data = sum(frame_sizes[:-8]) if len(frame_sizes) > 8 else 1
    return (pregap, samplecount, postgap, gapless_data)


def track_has_artwork(ptr: int) -> bool:
    """Return True if an Itdb_Track has a linked ArtworkDB entry (has_artwork==1, mhii_link>0, or artwork_count>0)."""
    ac = ctypes.c_uint16.from_address(ptr + OFF_ARTWORK_COUNT).value
    ha = ctypes.c_uint8.from_address(ptr + OFF_HAS_ARTWORK).value
    ml = ctypes.c_uint32.from_address(ptr + OFF_MHII_LINK).value
    return (ha == 1) or (ml > 0) or (ac > 0)


def extract_embedded_artwork(audio_path: str, tmp_dir: str) -> str | None:
    """Extract embedded JPEG/PNG artwork from an .m4a (covr atom) or .mp3 (ID3v2 APIC) into tmp_dir."""
    if not audio_path or not os.path.isfile(audio_path):
        return None
    digest = hashlib.sha1(audio_path.encode("utf-8", "replace")).hexdigest()[:16]
    for ext in (".jpg", ".png"):
        cached = os.path.join(tmp_dir, f"emb_{digest}{ext}")
        if os.path.isfile(cached):
            return cached
    try:
        with open(audio_path, "rb") as f:
            head = f.read(4 * 1024 * 1024)
    except OSError:
        return None

    img_bytes: bytes | None = None
    ext = ".jpg"

    # MP4 covr -> data atom
    covr_pos = head.find(b"covr")
    if covr_pos >= 4:
        covr_size = struct.unpack_from(">I", head, covr_pos - 4)[0]
        covr_end = min(len(head), covr_pos - 4 + covr_size)
        data_pos = head.find(b"data", covr_pos + 4, covr_end)
        if data_pos >= 4 and data_pos + 12 <= covr_end:
            data_size = struct.unpack_from(">I", head, data_pos - 4)[0]
            payload_start = data_pos + 12  # 4('data') + 4(type/flags) + 4(locale)
            payload_end = min(covr_end, data_pos - 4 + data_size)
            if payload_end > payload_start:
                raw = head[payload_start:payload_end]
                if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    img_bytes, ext = raw, ".png"
                elif raw.startswith(b"\xff\xd8\xff"):
                    img_bytes, ext = raw, ".jpg"

    # ID3v2 APIC frame (MP3)
    if img_bytes is None and head.startswith(b"ID3"):
        apic_pos = head.find(b"APIC")
        if apic_pos >= 10 and apic_pos + 10 < len(head):
            ver = head[3]
            if ver == 4:
                b0, b1, b2, b3 = head[apic_pos + 4 : apic_pos + 8]
                fsize = ((b0 & 0x7F) << 21) | ((b1 & 0x7F) << 14) | ((b2 & 0x7F) << 7) | (b3 & 0x7F)
            else:
                fsize = struct.unpack_from(">I", head, apic_pos + 4)[0]
            frame_data = head[apic_pos + 10 : min(len(head), apic_pos + 10 + fsize)]
            for sig, sig_ext in ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png")):
                sig_pos = frame_data.find(sig)
                if sig_pos >= 0:
                    img_bytes, ext = frame_data[sig_pos:], sig_ext
                    break

    if not img_bytes:
        return None
    out_path = os.path.join(tmp_dir, f"emb_{digest}{ext}")
    with open(out_path, "wb") as f:
        f.write(img_bytes)
    return out_path


def square_cover(source: str, cache_dir: str) -> str:
    """Cache a deterministic RGB square; never modify the source artwork.

    Crop if max/min <= 1.15, otherwise pad with the mean perimeter RGB.
    PNG avoids adding JPEG loss. Version and source bytes invalidate the cache.
    """
    from PIL import Image, ImageOps
    data = Path(source).read_bytes()
    digest = hashlib.sha256(b'square-v1\0' + data).hexdigest()
    target = Path(cache_dir) / '.squared-art-v1' / (digest + '.png')
    if target.exists():
        return str(target)
    with Image.open(source) as original:
        image = ImageOps.exif_transpose(original).convert('RGB')
        w, h = image.size
        side = min(w, h)
        if max(w, h) * 100 <= side * 115:
            x, y = (w - side) // 2, (h - side) // 2
            result = image.crop((x, y, x + side, y + side))
        else:
            pixels = image.load()
            edge = [pixels[x, 0] for x in range(w)]
            if h > 1:
                edge += [pixels[x, h - 1] for x in range(w)]
            for y in range(1, h - 1):
                edge.append(pixels[0, y])
                if w > 1:
                    edge.append(pixels[w - 1, y])
            colour = tuple(sum(pixel[c] for pixel in edge) // len(edge) for c in range(3))
            side = max(w, h)
            result = Image.new('RGB', (side, side), colour)
            result.paste(image, ((side - w) // 2, (side - h) // 2))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.square-', suffix='.png', dir=target.parent)
    os.close(fd)
    try:
        result.save(temporary, format='PNG')
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return str(target)


def resolve_track_artwork(item: dict, cache_lookup: dict[str, str], tmp_dir: str, cache_dir: str | None = None) -> str | None:
    """Resolve artwork file path for a manifest track: cover_rel first, then embedded art in cached audio."""
    if item.get("cover_rel"):
        cov = cache_lookup.get(nfc(item["cover_rel"]))
        if cov and os.path.exists(cov):
            return square_cover(cov, cache_dir) if cache_dir else cov
    src_file = cache_lookup.get(nfc(item.get("cache_rel", "")))
    if src_file and os.path.exists(src_file):
        embedded = extract_embedded_artwork(src_file, tmp_dir)
        return square_cover(embedded, cache_dir) if embedded and cache_dir else embedded
    return None


def is_device_track_mp3(tr_ptr: int) -> bool:
    """Return True if an existing on-device Itdb_Track is actually an MP3 file."""
    tr = ctypes.cast(tr_ptr, ctypes.POINTER(Itdb_Track)).contents
    ip = cstr(tr.ipod_path).lower()
    if ip.endswith(".mp3"):
        return True
    if ip.endswith((".m4a", ".m4b", ".aac")):
        return False
    return ctypes.c_uint32.from_address(tr_ptr + OFF_FILETYPE_MARKER).value == 0x4D503320


def parse_track_gapless(path: str | None, device: str = "classic") -> tuple[int, int, int, int] | None:
    if not path:
        return None
    low = path.lower()
    if low.endswith(".m4a"):
        return parse_m4a_gapless(path)
    if low.endswith(".mp3"):
        return parse_mp3_gapless(path, device=device)
    return None


def set_track_gapless(tr_ptr: int, src_file: str | None, device: str = "classic") -> bool:
    info = parse_track_gapless(src_file, device=device)
    if not info:
        return False
    pregap, samplecount, postgap, gapless_data = info
    ctypes.c_uint32.from_address(tr_ptr + OFF_PREGAP).value = pregap
    ctypes.c_uint64.from_address(tr_ptr + OFF_SAMPLECOUNT).value = samplecount
    ctypes.c_uint32.from_address(tr_ptr + OFF_POSTGAP).value = postgap
    ctypes.c_uint32.from_address(tr_ptr + OFF_GAPLESS_DATA).value = gapless_data
    ctypes.c_uint16.from_address(tr_ptr + OFF_GAPLESS_TRACK_FLAG).value = 1
    ctypes.c_uint16.from_address(tr_ptr + OFF_GAPLESS_ALBUM_FLAG).value = 1
    return True


# --------------------------------------------------------------------------- 44.1 kHz transcode & sample-rate audit

def read_audio_sample_rate(path: str) -> int | None:
    """Fast read-only audio header sample-rate parser (returns None if unreadable/mock file)."""
    if not path or not os.path.isfile(path):
        return None
    low = path.lower()
    if low.endswith((".m4a", ".mp4", ".m4b")):
        moov = _read_mp4_moov(path)
        if not moov:
            return None
        mdhd_pos = moov.find(b"mdhd")
        if mdhd_pos < 4:
            return None
        ver = moov[mdhd_pos + 4]
        if ver == 0 and mdhd_pos + 20 <= len(moov):
            sr = int(struct.unpack_from(">I", moov, mdhd_pos + 16)[0])
            return sr if sr > 0 else None
        if ver == 1 and mdhd_pos + 28 <= len(moov):
            sr = int(struct.unpack_from(">I", moov, mdhd_pos + 24)[0])
            return sr if sr > 0 else None
        return None

    try:
        with open(path, "rb") as f:
            hdr = f.read(65536)
    except OSError:
        return None

    if low.endswith(".mp3"):
        if len(hdr) >= 10 and hdr[:3] == b"ID3":
            sz = ((hdr[6] & 0x7F) << 21) | ((hdr[7] & 0x7F) << 14) | ((hdr[8] & 0x7F) << 7) | (hdr[9] & 0x7F)
            off = 10 + sz + (10 if (hdr[5] & 0x10) else 0)
            if off > 0:
                try:
                    with open(path, "rb") as f:
                        f.seek(off)
                        hdr = f.read(65536)
                except OSError:
                    return None
        pos = _find_first_mp3_frame(hdr)
        if pos < 0:
            return None
        ver = (hdr[pos + 1] >> 3) & 3
        sr_idx = (hdr[pos + 2] >> 2) & 3
        return int(_MP3_SR_TABLE[ver][sr_idx])

    if low.endswith(".wav") and len(hdr) >= 36 and hdr[:4] == b"RIFF" and hdr[8:12] == b"WAVE":
        p = 12
        while p + 8 <= len(hdr):
            cid = hdr[p : p + 4]
            csz = struct.unpack_from("<I", hdr, p + 4)[0]
            if cid == b"fmt " and p + 16 <= len(hdr):
                sr = int(struct.unpack_from("<I", hdr, p + 12)[0])
                return sr if sr > 0 else None
            p += 8 + csz + (csz & 1)
        return None

    if low.endswith(".flac") and len(hdr) >= 26 and hdr[:4] == b"fLaC":
        sr = (hdr[18] << 12) | (hdr[19] << 4) | (hdr[20] >> 4)
        return int(sr) if sr > 0 else None

    try:
        from mutagen import File as MFile

        mf = MFile(path)
        if mf is not None and getattr(mf, "info", None) is not None:
            sr = int(getattr(mf.info, "sample_rate", 0) or 0)
            return sr if sr > 0 else None
    except Exception:
        pass
    return None


def probe_audio_stream(path: str, ffmpeg: str = "ffmpeg") -> tuple[int, str]:
    """Probe (sample_rate, codec) of any source audio file without modifying it."""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    low = path.lower()
    if low.endswith((".m4a", ".mp4", ".m4b")):
        moov = _read_mp4_moov(path)
        if moov:
            sr = read_audio_sample_rate(path) or 0
            if b"alac" in moov:
                codec = "alac"
            elif b"mp4a" in moov:
                codec = "mp4a.40.2"
            else:
                codec = "m4a"
            if sr > 0:
                return (sr, codec)

    try:
        from mutagen import File as MFile

        mf = MFile(path)
        if mf is not None and getattr(mf, "info", None) is not None:
            sr = int(getattr(mf.info, "sample_rate", 0) or 0)
            codec = str(getattr(mf.info, "codec", "") or type(mf).__name__)
            if sr > 0:
                return (sr, codec)
    except Exception:
        pass

    sr_fast = read_audio_sample_rate(path)
    if sr_fast:
        ext_codec = {".mp3": "MP3", ".wav": "pcm", ".flac": "flac"}.get(os.path.splitext(low)[1], "audio")
        return (sr_fast, ext_codec)

    ffprobe = os.path.join(os.path.dirname(ffmpeg), "ffprobe") if os.path.dirname(ffmpeg) else "ffprobe"
    if not shutil.which(ffprobe):
        ffprobe = "ffprobe"
    out = subprocess.check_output(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name,sample_rate",
            "-of",
            "json",
            path,
        ],
        text=True,
    )
    streams = json.loads(out).get("streams") or []
    if not streams:
        raise ValueError(f"No audio stream found in {path}")
    sr = int(streams[0].get("sample_rate") or 0)
    codec = str(streams[0].get("codec_name") or "")
    if sr <= 0:
        raise ValueError(f"Invalid sample_rate={sr!r} in {path}")
    return (sr, codec)


def is_lossless_entry(filetype: str | None) -> bool:
    """True for a device track the database lists as Apple Lossless.

    Finder leaves files below its target bit rate alone, so a near-silent
    lossless track can reach the iPod unconverted.
    """
    return "apple lossless" in (filetype or "").lower()


def cache_ext_for_source(src_path: str, sample_rate: int) -> str:
    """Return target cache extension: .mp3 only for 44.1 kHz MP3s; .m4a for everything else."""
    if src_path.lower().endswith(".mp3") and int(sample_rate) == TARGET_SAMPLE_RATE:
        return ".mp3"
    return ".m4a"


def build_transcode_command(
    src: str,
    dst: str,
    *,
    sample_rate: int,
    codec: str,
    ffmpeg: str = "ffmpeg",
    aac_encoder: str = "aac",
) -> list[str] | None:
    """Build the ffmpeg command for the 44.1 kHz iPod rule, or None when byte-copy applies.

    - 44.1 kHz .mp3 or mp4a*: None (caller copies source byte-identically).
    - 44.1 kHz lossless (ALAC/FLAC/WAV/AIFF): exact baseline 256k AAC command (byte-identical to today).
    - Non-44.1 kHz (any source, any rate e.g. 48/88.2/96/32 kHz): soxr VHQ precision=28 + 16-bit TPDF
      dither -> 256k AAC @ 44100 Hz with -movie_timescale 44100 and +faststart.
    """
    sr = int(sample_rate)
    if sr <= 0:
        raise ValueError(f"Invalid source sample_rate={sample_rate!r} for {src}")
    if sr == TARGET_SAMPLE_RATE:
        if src.lower().endswith(".mp3") or str(codec).lower().startswith("mp4a"):
            return None
        return [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-c:a",
            aac_encoder,
            "-b:a",
            "256k",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-movflags",
            "+faststart",
            str(dst),
        ]
    return [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(src),
        "-map",
        "0:a:0",
        "-af",
        SOXR_RESAMPLE_FILTER,
        "-c:a",
        aac_encoder,
        "-b:a",
        "256k",
        "-ar",
        str(TARGET_SAMPLE_RATE),
        "-movie_timescale",
        str(TARGET_SAMPLE_RATE),
        "-movflags",
        "+faststart",
        str(dst),
    ]


def transcode_audio_to_44k1(
    src: str | Path,
    dst: str | Path,
    *,
    sample_rate: int | None = None,
    codec: str | None = None,
    ffmpeg: str = "ffmpeg",
    aac_encoder: str = "aac",
    copy_tags_from: str | Path | None = None,
) -> dict:
    """Encode/copy `src` into `dst` enforcing 44.1 kHz output without modifying `src`."""
    src_p = Path(src)
    dst_p = Path(dst)
    if sample_rate is None or codec is None:
        probed_sr, probed_codec = probe_audio_stream(str(src_p), ffmpeg=ffmpeg)
        sr = int(sample_rate if sample_rate is not None else probed_sr)
        cdc = str(codec if codec is not None else probed_codec)
    else:
        sr = int(sample_rate)
        cdc = str(codec)

    dst_p.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_transcode_command(
        str(src_p),
        str(dst_p),
        sample_rate=sr,
        codec=cdc,
        ffmpeg=ffmpeg,
        aac_encoder=aac_encoder,
    )
    if cmd is None:
        shutil.copy2(src_p, dst_p)
        return {
            "mode": "copy_44k1",
            "resampled": False,
            "source_sample_rate": sr,
            "sample_rate": TARGET_SAMPLE_RATE,
            "gapless": parse_track_gapless(str(dst_p)),
        }

    if sr == TARGET_SAMPLE_RATE:
        subprocess.check_call(cmd)
        return {
            "mode": "encode_44k1",
            "resampled": False,
            "source_sample_rate": sr,
            "sample_rate": TARGET_SAMPLE_RATE,
            "gapless": parse_m4a_gapless(str(dst_p)),
        }

    tmp_dst = dst_p.with_name(f".{dst_p.stem}.tmp.{os.getpid()}.m4a")
    try:
        tmp_cmd = list(cmd)
        tmp_cmd[-1] = str(tmp_dst)
        subprocess.check_call(tmp_cmd)
        moov = _read_mp4_moov(str(tmp_dst))
        if not moov:
            raise RuntimeError(f"Encoded output missing moov atom: {tmp_dst}")
        gapless = _parse_moov_atoms_gapless(moov)
        if not gapless:
            raise RuntimeError(f"Encoded output missing gapless atoms: {tmp_dst}")
        pregap, samplecount, postgap, _ = gapless
        write_m4a_itunsmpb(
            str(tmp_dst),
            pregap,
            postgap,
            samplecount,
            copy_tags_from=str(copy_tags_from) if copy_tags_from else None,
        )
        out_sr = read_audio_sample_rate(str(tmp_dst))
        if out_sr != TARGET_SAMPLE_RATE:
            raise RuntimeError(f"Expected 44100 Hz output, got {out_sr} for {tmp_dst}")
        final_gapless = parse_m4a_gapless(str(tmp_dst))
        if not final_gapless or final_gapless[:3] != (pregap, samplecount, postgap):
            raise RuntimeError(f"Gapless verification mismatch on {tmp_dst}: {final_gapless} vs {gapless}")
        os.replace(tmp_dst, dst_p)
    finally:
        if tmp_dst.exists():
            tmp_dst.unlink(missing_ok=True)

    return {
        "mode": "resample_44k1",
        "resampled": True,
        "source_sample_rate": sr,
        "sample_rate": TARGET_SAMPLE_RATE,
        "gapless": final_gapless,
    }


def audit_manifest_sample_rates(manifest_or_path: dict | str, cache_dir: str = "") -> dict:
    """Read-only check: 0 tracks with sample_rate != 44100 in manifest (and optional cache_dir)."""
    doc = load_manifest(manifest_or_path) if isinstance(manifest_or_path, str) else manifest_or_path
    tracks = doc.get("tracks", [])
    lookup = build_cache_lookup(cache_dir) if (cache_dir and os.path.isdir(cache_dir)) else {}
    violations: list[dict] = []
    for tr in tracks:
        rel = nfc(tr.get("cache_rel") or "")
        if "sample_rate" in tr and tr["sample_rate"] is not None:
            m_sr = int(tr["sample_rate"])
            if m_sr != TARGET_SAMPLE_RATE:
                violations.append({
                    "cache_rel": rel,
                    "artist": tr.get("artist", ""),
                    "album": tr.get("album", ""),
                    "title": tr.get("title", ""),
                    "reason": "manifest_sample_rate",
                    "sample_rate": m_sr,
                })
                continue
        if lookup:
            fp = lookup.get(rel)
            if fp and os.path.isfile(fp):
                f_sr = read_audio_sample_rate(fp)
                if f_sr is not None and f_sr != TARGET_SAMPLE_RATE:
                    violations.append({
                        "cache_rel": rel,
                        "artist": tr.get("artist", ""),
                        "album": tr.get("album", ""),
                        "title": tr.get("title", ""),
                        "reason": "cache_file_sample_rate",
                        "sample_rate": f_sr,
                    })
    return {
        "total_tracks": len(tracks),
        "non_44100_count": len(violations),
        "violations": violations,
        "ok": len(violations) == 0,
    }


def audit_device_sample_rates(mount: str, *, verify_files: bool = True) -> dict:
    """Strictly read-only check: 0 tracks on device with sample_rate != 44100."""
    itdb_file = os.path.join(mount, "iPod_Control", "iTunes", "iTunesDB")
    if not os.path.isfile(itdb_file):
        raise SystemExit(f"No iTunesDB found at {itdb_file}")
    libgpod, _ = load_libgpod()
    err = ctypes.POINTER(GError)()
    db = libgpod.itdb_parse(mount.encode("utf-8"), ctypes.byref(err))
    if not db:
        raise SystemExit(f"itdb_parse failed: {gerr_msg(err)}")
    try:
        total = 0
        violations: list[dict] = []
        cur = ctypes.POINTER(GList).from_address(db)
        while cur:
            ptr = cur.contents.data
            if ptr:
                total += 1
                t = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                db_sr = int(t.samplerate)
                ip = cstr(t.ipod_path)
                file_sr: int | None = None
                if verify_files and ip:
                    fs_p = ipod_path_to_fs(mount, ip)
                    if fs_p and os.path.isfile(fs_p):
                        file_sr = read_audio_sample_rate(fs_p)
                if db_sr != TARGET_SAMPLE_RATE or (file_sr is not None and file_sr != TARGET_SAMPLE_RATE):
                    violations.append({
                        "id": int(t.id),
                        "dbid": int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value),
                        "artist": cstr(t.artist),
                        "album": cstr(t.album),
                        "title": cstr(t.title),
                        "ipod_path": ip,
                        "db_samplerate": db_sr,
                        "file_samplerate": file_sr,
                    })
            cur = cur.contents.next
        return {
            "total_tracks": total,
            "non_44100_count": len(violations),
            "violations": violations,
            "ok": len(violations) == 0,
        }
    finally:
        libgpod.itdb_free(db)


def snapshot_device_tracks(libgpod, db: int, generated_ids=()) -> dict[int, dict]:
    """Capture per-track id, dbid, rating/liked, playcount, time_played, samplerate, and playlists."""
    pl_membership: dict[int, list[tuple[bool, str]]] = {}
    npl = int(libgpod.itdb_playlists_number(db))
    for i in range(npl):
        pl_ptr = libgpod.itdb_playlist_by_nr(db, i)
        if not pl_ptr or generated_playlists.playlist_id(pl_ptr) in generated_ids:
            continue
        is_mpl = bool(libgpod.itdb_playlist_is_mpl(pl_ptr))
        pl = ctypes.cast(pl_ptr, ctypes.POINTER(Itdb_Playlist)).contents
        name = pl.name.decode("utf-8", "replace") if pl.name else ""
        c = pl.members
        while c:
            if c.contents.data:
                pl_membership.setdefault(c.contents.data, []).append((is_mpl, "" if is_mpl else name))
            c = c.contents.next

    snap: dict[int, dict] = {}
    cur = ctypes.POINTER(GList).from_address(db)
    while cur:
        ptr = cur.contents.data
        if ptr:
            t = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
            tid = int(t.id)
            rating = int(t.rating)
            snap[tid] = {
                "id": tid,
                "dbid": int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value),
                "rating": rating,
                "liked": rating == 100,
                "playcount": int(t.playcount),
                "time_played": int(t.time_played),
                "samplerate": int(t.samplerate),
                "ipod_path": cstr(t.ipod_path),
                "artist": cstr(t.artist),
                "album": cstr(t.album),
                "title": cstr(t.title),
                "playlists": tuple(pl_membership.get(ptr, [])),
            }
        cur = cur.contents.next
    return snap


def verify_preservation_audit(
    before: dict[int, dict],
    after: dict[int, dict],
    *,
    strict_all: bool,
    allowed_rating_changes: dict[int, int] | None = None,
    pruned_ids: set[int] | None = None,
    expected_plays: dict | None = None,
) -> list[str]:
    """Verify dbid, Likes/ratings, play counts, and (in strict mode) playlist membership did not drift."""
    errors: list[str] = []
    expected_plays = expected_plays or {}
    allowed_r = allowed_rating_changes or {}
    pruned = pruned_ids or set()

    # Numeric IDs are write-local sequence numbers, never track identities.
    indexes = {}
    for field in ("dbid", "ipod_path"):
        index = {}
        for key, row in after.items():
            value = row.get(field)
            if value:
                index.setdefault(value, []).append(key)
        indexes[field] = index
    matches = {}
    used = set()
    for tid, row in before.items():
        if tid in pruned:
            continue
        for field in ("dbid", "ipod_path"):
            candidates = indexes[field].get(row.get(field), [])
            if len(candidates) == 1 and candidates[0] not in used:
                matches[tid] = after[candidates[0]]
                used.add(candidates[0])
                break

    if strict_all:
        if len(matches) != len(before) or len(used) != len(after):
            missing = sorted(set(before) - set(matches))[:5]
            extra = sorted(set(after) - used)[:5]
            errors.append(f"Track identity set changed: missing={missing}, extra={extra}")
        before_liked = sum(1 for r in before.values() if r["liked"])
        after_liked = sum(1 for r in after.values() if r["liked"])
        if before_liked != after_liked:
            errors.append(f"Total Liked count changed: before={before_liked}, after={after_liked}")
        before_plays = sum(expected_plays.get(r["dbid"] or r["ipod_path"], (r["playcount"], r["time_played"]))[0] for r in before.values())
        after_plays = sum(r["playcount"] for r in after.values())
        if before_plays != after_plays:
            errors.append(f"Total play count changed: before={before_plays}, after={after_plays}")

    for tid, b in before.items():
        if tid in pruned:
            continue
        a = matches.get(tid)
        label = f"id={tid} ({b['artist']} - {b['album']} - {b['title']})"
        if a is None:
            errors.append(f"Missing track after write: {label}")
            continue
        if b["dbid"] != 0 and a["dbid"] != b["dbid"]:
            errors.append(f"dbid changed on {label}: 0x{b['dbid']:016x} -> 0x{a['dbid']:016x}")
        want_count, want_time = expected_plays.get(b["dbid"] or b["ipod_path"], (b["playcount"], b["time_played"]))
        if a["playcount"] != want_count:
            errors.append(f"playcount changed on {label}: {b['playcount']} -> {a['playcount']}")
        if a["time_played"] != want_time:
            errors.append(f"time_played changed on {label}: {b['time_played']} -> {a['time_played']}")
        want_rating = allowed_r.get(tid, b["rating"])
        if a["rating"] != want_rating or a["liked"] != (want_rating == 100):
            errors.append(f"rating/Like changed on {label}: {b['rating']} -> {a['rating']} (expected {want_rating})")
        if strict_all and a["playlists"] != b["playlists"]:
            errors.append(f"playlist membership changed on {label}: {b['playlists']} -> {a['playlists']}")

    after_by_identity = {r[field]: r for r in after.values() for field in ('dbid', 'ipod_path') if r[field]}
    for key, want in expected_plays.items():
        row = after_by_identity.get(key)
        if row is None or (row['playcount'], row['time_played']) != want:
            errors.append(f'Expected play history differs for identity {key}: expected {want}')
    return errors


def _build_m4a_tag_lookup(file_paths: list[str]) -> dict[str, dict[tuple, str]]:
    """Index .m4a files by exact_key, k3, and k1 so unlisted on-device tracks still match staged files."""
    by_exact: dict[tuple, str] = {}
    by_k3: dict[tuple, str] = {}
    by_k1: dict[tuple, str] = {}
    for fp in sorted(file_paths):
        if not fp.lower().endswith(".m4a"):
            continue
        tags = read_m4a_basic_tags(fp)
        if not tags or not tags.get("title"):
            continue
        alb = str(tags["album"])
        tit = str(tags["title"])
        art = str(tags["artist"])
        aa = str(tags["albumartist"])
        cd = int(tags["disc_nr"] or 1)
        tr = int(tags["track_nr"] or 0)
        by_exact.setdefault(exact_key(alb, tit, cd, tr), fp)
        by_k3.setdefault((norm(alb), norm(tit), cd, tr), fp)
        by_k1.setdefault((norm(aa or art), norm(alb), norm(tit)), fp)
    return {"by_exact": by_exact, "by_k3": by_k3, "by_k1": by_k1}


# On-disk mhit fields, per libgpod's itdb_itunesdb.c reader/writer.
ARTWORK_FIELDS = ((124, 2), (128, 4), (164, 1), (352, 4))


def artwork_records(data):
    """Walk real iTunesDB containers, retaining persistent dbids and absolute offsets."""
    records = {}
    def walk(start, end):
        pos = start
        while pos < end:
            tag = data[pos:pos + 4]
            header, size = struct.unpack_from('<II', data, pos + 4)
            if tag in (b'mhlt', b'mhlp'):
                walk(pos + header, end)
                return
            if header < 12 or size < header or pos + size > end:
                raise ValueError(f'Invalid DB record at {pos}')
            if tag == b'mhit':
                tid = struct.unpack_from('<Q', data, pos + 112)[0]
                if tid in records or header < 356:
                    raise ValueError('Unsupported mhit record')
                records[tid] = pos
            elif tag == b'mhbd' or (tag == b'mhsd' and struct.unpack_from('<I', data, pos + 12)[0] == 1):
                walk(pos + header, pos + size)
            pos += size
    walk(0, len(data))
    return records


def artwork_field_diff(before, after):
    if len(before) != len(after):
        raise ValueError('iTunesDB length changed')
    a, b = artwork_records(before), artwork_records(after)
    if a != b:
        raise ValueError('Track IDs/positions changed')
    masked = bytearray(after)
    changes = []
    for tid, pos in a.items():
        fields = []
        for off, size in ARTWORK_FIELDS:
            lo, hi = pos + off, pos + off + size
            if before[lo:hi] != after[lo:hi]:
                fields.append(off)
            masked[lo:hi] = before[lo:hi]
        if fields:
            changes.append({'id': tid, 'fields': fields})
    return {'changed_tracks': len(changes), 'fields': changes,
            'other_changed_bytes': sum(x != y for x, y in zip(before, masked))}


def artwork_entries(data):
    """Return image IDs and offsets from the ArtworkDB image list."""
    if data[:4] != b'mhfd':
        raise ValueError('Invalid ArtworkDB')
    pos = struct.unpack_from('<I', data, 4)[0]
    entries = {}
    while pos < len(data):
        if data[pos:pos + 4] != b'mhsd':
            raise ValueError('Invalid ArtworkDB section')
        header, size, index = struct.unpack_from('<III', data, pos + 4)
        if index == 1:
            q = pos + header
            if data[q:q + 4] != b'mhli':
                raise ValueError('Invalid ArtworkDB image list')
            h, count = struct.unpack_from('<II', data, q + 4)
            q += h
            for _ in range(count):
                if data[q:q + 4] != b'mhii':
                    raise ValueError('Invalid ArtworkDB image')
                total, image_id = struct.unpack_from('<I4xI', data, q + 8)
                if image_id in entries or total < 152 or q + total > pos + size:
                    raise ValueError('Invalid ArtworkDB image ID/size')
                entries[image_id] = q
                q += total
            return entries
        if size < header or size <= 0:
            raise ValueError('Invalid ArtworkDB section size')
        pos += size
    raise ValueError('Missing ArtworkDB image list')


def video_artwork_mismatches(mount):
    """Strict Video link check: each mhit must reference its own mhii song dbid."""
    root = Path(mount) / 'iPod_Control'
    data = (root / 'iTunes/iTunesDB').read_bytes()
    art_path = root / 'Artwork/ArtworkDB'
    art = art_path.read_bytes() if art_path.exists() else b''
    entries = artwork_entries(art) if art else {}
    bad = set()
    for dbid, pos in artwork_records(data).items():
        link = struct.unpack_from('<I', data, pos + 352)[0]
        if link not in entries or struct.unpack_from('<Q', art, entries[link] + 20)[0] != dbid:
            bad.add(dbid)
    return bad


def preserve_artwork_ids(original, generated, art_data, original_art):
    """Undo libgpod deduplication while retaining every existing track link."""
    old_records, new_records = artwork_records(original), artwork_records(generated)
    entries = artwork_entries(art_data)
    old_entries = artwork_entries(original_art) if original_art else {}
    used = {struct.unpack_from('<I', original, pos + 352)[0] for pos in old_records.values()}
    next_id = max(used, default=0) + 1
    targets, added = {}, {}
    for dbid, pos in old_records.items():
        old_id = struct.unpack_from('<I', original, pos + 352)[0]
        new_pos = new_records[dbid]
        new_id = struct.unpack_from('<I', generated, new_pos + 352)[0]
        if new_id not in entries:
            raise SystemExit('Generated artwork link is absent from ArtworkDB')
        if not old_id:
            if new_id not in added:
                added[new_id] = next_id
                next_id += 1
            old_id = added[new_id]
        if targets.setdefault(old_id, new_id) != new_id:
            raise SystemExit('Shared artwork refresh has divergent images; refusing write')
        struct.pack_into('<I', generated, new_pos + 352, old_id)
    section = struct.unpack_from('<I', art_data, 4)[0]
    while struct.unpack_from('<I', art_data, section + 12)[0] != 1:
        section += struct.unpack_from('<I', art_data, section + 8)[0]
    header, total = struct.unpack_from('<II', art_data, section + 4)
    listing = section + header
    list_header = struct.unpack_from('<I', art_data, listing + 4)[0]
    rebuilt = bytearray(art_data[section:listing + list_header])
    struct.pack_into('<I', rebuilt, header + 8, len(targets))
    for old_id, new_id in targets.items():
        pos = entries[new_id]
        record = bytearray(art_data[pos:pos + struct.unpack_from('<I', art_data, pos + 8)[0]])
        struct.pack_into('<I', record, 16, old_id)
        if old_id in old_entries:
            old_pos = old_entries[old_id]
            record[20:28] = original_art[old_pos + 20:old_pos + 28]
        rebuilt.extend(record)
    struct.pack_into('<I', rebuilt, 8, len(rebuilt))
    result = bytearray(art_data[:section] + rebuilt + art_data[section + total:])
    struct.pack_into('<I', result, 8, len(result))
    struct.pack_into('<I', result, 28, max(targets, default=0) + 1)
    artwork_entries(result)
    return result


def sync_artwork_only(args):
    """Generate artwork off-device, then patch only whitelisted on-disk fields."""
    if args.device not in ('video', 'classic'):
        raise SystemExit('--artwork-only requires --device video or classic')
    if args.dry_run:
        preview_args = argparse.Namespace(**vars(args))
        preview_args._artwork_stage = True
        return sync_ipod(preview_args)
    mount = Path(args.mount)
    original = (mount / 'iPod_Control/iTunes/iTunesDB').read_bytes()
    fwid = None
    if args.device == 'classic':
        import hash58
        fwid = hash58.firewire_id(mount)
        if hash58.sign(original, fwid) != original:
            raise SystemExit('Original Classic Hash58 invalid; refusing write')
    # Stage on the work volume, never copying audio or writing a baseline/key map.
    work = Path(args.backup_dir)
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='artwork-only-', dir=work) as td:
        stage = Path(td)
        for rel in ('Device', 'Artwork'):
            src = mount / 'iPod_Control' / rel
            if src.exists():
                shutil.copytree(src, stage / 'iPod_Control' / rel)
        keys_src = mount / 'iPod_Control/Snappy/track_keys.json'
        if keys_src.exists():
            keys_dest = stage / 'iPod_Control/Snappy/track_keys.json'
            keys_dest.parent.mkdir(parents=True)
            shutil.copy2(keys_src, keys_dest)
        dest = stage / 'iPod_Control/iTunes'
        dest.mkdir(parents=True)
        (dest / 'iTunesDB').write_bytes(original)
        staged_args = argparse.Namespace(**vars(args))
        staged_args.mount = str(stage)
        staged_args._artwork_stage = True
        planned_count = sync_ipod(staged_args)
        if not planned_count:
            return
        generated = bytearray((dest / 'iTunesDB').read_bytes())
        old_records, new_records = artwork_records(original), artwork_records(generated)
        if old_records.keys() != new_records.keys():
            raise SystemExit('Artwork-only track set changed')
        # libgpod may merge identical artwork from distinct existing IDs.
        # Recreate those records (sharing their generated pixels) and retain links.
        art_path = stage / 'iPod_Control/Artwork/ArtworkDB'
        old_art_path = mount / 'iPod_Control/Artwork/ArtworkDB'
        art_data = preserve_artwork_ids(original, generated, art_path.read_bytes(),
            old_art_path.read_bytes() if old_art_path.exists() else b'')
        art_path.write_bytes(art_data)
        patched = bytearray(original)
        for tid, pos in old_records.items():
            for off, size in ARTWORK_FIELDS:
                patched[pos + off:pos + off + size] = generated[new_records[tid] + off:new_records[tid] + off + size]
        report = artwork_field_diff(original, patched)
        changed_existing_art = any(
            struct.unpack_from('<I', original, old_records[r['id']] + 352)[0]
            for r in report['fields']
        )
        refresh = bool(getattr(args, 'refresh_artwork', False))
        count_mismatch = (report['changed_tracks'] > planned_count if refresh
                          else report['changed_tracks'] != planned_count)
        existing_link_changed = any(
            struct.unpack_from('<I', original, old_records[r['id']] + 352)[0]
            and 352 in r['fields'] for r in report['fields'])
        if (report['other_changed_bytes'] or count_mismatch or existing_link_changed
                or (changed_existing_art and not refresh)):
            raise SystemExit(f'Artwork-only field diff does not match plan: planned={planned_count}, changed={report["changed_tracks"]}, other={report["other_changed_bytes"]}')
        if (mount / 'iPod_Control/iTunes/iTunesDB').read_bytes() != original:
            raise SystemExit('Device DB changed during staging; refusing write')
        print('Artwork-only field diff: ' + json.dumps(report), flush=True)
        if fwid is not None:
            # Audit artwork bytes first; only the required signature may also change.
            patched = bytearray(hash58.sign(patched, fwid))
            report['hash58_resigned'] = True
        # Preserve the complete old artwork set for rollback as well as SHA-verified DB.
        if getattr(args, 'likes_inbox', ''):
            import pull_likes as _pull_likes
            likes = _pull_likes.pull_likes(str(mount), args.manifest)
            _pull_likes.write_likes_inbox(likes, args.likes_inbox, device_name=args.device, dry_run=False)
        backup = Path(backup_itunes_dir(str(mount), args.backup_dir))
        pre_sha = hashlib.sha256(original).hexdigest()
        print(f'Artwork-only pre-write backup SHA256={pre_sha}: {backup}', flush=True)
        (backup / 'artwork_field_diff.json').write_text(json.dumps(report, indent=2))
        try:
            shutil.copytree(stage / 'iPod_Control/Artwork', mount / 'iPod_Control/Artwork', dirs_exist_ok=True)
            (mount / 'iPod_Control/iTunes/iTunesDB').write_bytes(patched)
            host_sync()
            verify_artwork_only(mount, bytes(patched))
            if fwid is not None and hash58.sign(patched, fwid) != bytes(patched):
                raise RuntimeError('Classic Hash58 verification failed')
        except BaseException:
            restore_itunes_backup(str(mount), str(backup))
            host_sync()
            raise
        print(f'Artwork-only backup: {backup}; post SHA256={hashlib.sha256(patched).hexdigest()}', flush=True)


def verify_artwork_only(mount, expected):
    assert (mount / 'iPod_Control/iTunes/iTunesDB').read_bytes() == expected
    lib, _ = load_libgpod()
    err = ctypes.POINTER(GError)()
    db = lib.itdb_parse(str(mount).encode(), ctypes.byref(err))
    if not db:
        raise RuntimeError('Artwork-only re-parse FAILED')
    try:
        ids = artwork_entries((mount / 'iPod_Control/Artwork/ArtworkDB').read_bytes())
        cur = ctypes.POINTER(GList).from_address(db)
        missing = 0
        while cur:
            ptr = cur.contents.data
            image_id = ctypes.c_uint32.from_address(ptr + OFF_MHII_LINK).value
            missing += (not track_has_artwork(ptr) or image_id not in ids)
            cur = cur.contents.next
        print(f'VERIFIED re-parse OK: tracks={lib.itdb_tracks_number(db)}, playlists={lib.itdb_playlists_number(db)}', flush=True)
        print(f'VERIFIED artwork coverage: missing={missing}', flush=True)
        if missing:
            raise RuntimeError('Artwork coverage FAILED')
    finally:
        lib.itdb_free(db)


def finish_replacements(replaced: list[tuple[str, str | None, str | None]], ok: bool) -> None:
    """Each entry is (new file, original path, where the original audio is kept)."""
    for new, old, kept in replaced:
        if ok:
            if kept:
                Path(kept).unlink(missing_ok=True)
        elif kept == old:
            Path(new).unlink(missing_ok=True)
        elif os.path.exists(kept):
            os.replace(kept, old)


def sync_ipod(args: argparse.Namespace):
    """Run a sync, keeping replaced audio until the new database has passed every check."""
    replaced: list[tuple[str, str | None, str | None]] = []
    backup: list[str] = []
    try:
        result = _sync_ipod(args, replaced, backup)
    except BaseException:
        if replaced:
            # Database first: if it cannot be restored, leave both copies of the audio in place.
            restore_itunes_backup(args.mount, backup[0])
            finish_replacements(replaced, ok=False)
        raise
    finish_replacements(replaced, ok=True)
    return result


def _sync_ipod(args: argparse.Namespace, replaced: list, backup: list) -> None:
    artwork_only = bool(getattr(args, 'artwork_only', False))
    if getattr(args, 'refresh_artwork', False) and not artwork_only:
        raise SystemExit('--refresh-artwork requires --artwork-only')
    if artwork_only:
        if any(getattr(args, k, False) for k in ('prune', 'replace_only', 'remove_loved_playlist', 'clear_device_only_likes', 'init_model', 'staging_dir')):
            raise SystemExit('--artwork-only refuses prune/add/replace/playlist/rating/init/staging options')
        if not getattr(args, '_artwork_stage', False):
            return sync_artwork_only(args)

    mount = os.path.abspath(args.mount)
    dry_run = args.dry_run
    if getattr(args, "playlist_date", None):
        datetime.strptime(args.playlist_date, "%Y-%m-%d")
    replace_only = bool(getattr(args, "replace_only", False))
    staging_dir = getattr(args, "staging_dir", "") or ""
    mode = "DRY-RUN" if dry_run else "LIVE"
    dev_arg = getattr(args, "device", "auto") or "auto"
    device = detect_ipod_device(mount) if dev_arg == "auto" else dev_arg
    artwork_repair_dbids = set()
    if getattr(args, 'artwork', False) and device == 'video' and (Path(mount) / 'iPod_Control/iTunes/iTunesDB').exists():
        artwork_repair_dbids = video_artwork_mismatches(mount)
        print(f"[{mode}] Artwork link repairs required: {len(artwork_repair_dbids)}", flush=True)
    print(f"[{mode}] Device profile: {device} (arg={dev_arg})", flush=True)

    print(f"[{mode}] Manifest: {args.manifest}", flush=True)
    manifest = load_manifest(args.manifest)
    manifest_sr_audit = audit_manifest_sample_rates(manifest)
    if not manifest_sr_audit["ok"]:
        sample_bad = "; ".join(
            f"{v['cache_rel']} ({v['sample_rate']} Hz)" for v in manifest_sr_audit["violations"][:5]
        )
        raise SystemExit(
            f"Manifest sample-rate audit FAILED: {manifest_sr_audit['non_44100_count']} track(s) != "
            f"{TARGET_SAMPLE_RATE} Hz ({sample_bad})"
        )
    schema_ver = int(manifest["schema_version"])
    tracks: list[dict] = manifest["tracks"]
    for item in tracks:
        playcounts.merged(0, 0, 0, item)
    playlists_cfg: dict = manifest.get("playlists", {})
    by_manifest_cache_rel = {nfc(t["cache_rel"]): t for t in tracks}

    liked_pl_key = "Liked" if "Liked" in playlists_cfg else "Loved"
    liked_items = [by_manifest_cache_rel[nfc(p)] for p in playlists_cfg.get(liked_pl_key, []) if nfc(p) in by_manifest_cache_rel]
    vgm_items = [by_manifest_cache_rel[nfc(p)] for p in playlists_cfg.get("VGM", []) if nfc(p) in by_manifest_cache_rel]
    print(
        f"[{mode}] Loaded {len(tracks)} tracks (schema v{schema_ver}), "
        f"{liked_pl_key}={len(liked_items)}, VGM={len(vgm_items)}",
        flush=True,
    )

    print(f"[{mode}] Indexing cache: {args.cache_dir}", flush=True)
    cache_lookup = build_cache_lookup(args.cache_dir) if (args.cache_dir and os.path.isdir(args.cache_dir)) else {}
    print(f"[{mode}] Cache entries: {len(cache_lookup)}", flush=True)
    staging_lookup: dict[str, str] = {}
    if staging_dir:
        if not os.path.isdir(staging_dir):
            raise SystemExit(f"Staging directory does not exist: {staging_dir}")
        staging_lookup = build_cache_lookup(staging_dir)
        print(f"[{mode}] Staging overlay ({staging_dir}): {len(staging_lookup)} entries", flush=True)
    audio_lookup = {**cache_lookup, **staging_lookup}

    libgpod, glib = load_libgpod()

    def gstr(s: str | None):
        return glib.g_strdup((s or "").encode("utf-8")) if s else None

    itunes_dir = os.path.join(mount, "iPod_Control", "iTunes")
    itdb_file = os.path.join(itunes_dir, "iTunesDB")
    sysinfo_ext = os.path.join(mount, "iPod_Control", "Device", "SysInfoExtended")
    if os.path.isfile(sysinfo_ext):
        print(f"[{mode}] SysInfoExtended present (Hash58 signing enabled if Classic 7G).", flush=True)

    # 0. Pre-write read-only pull_likes -> likes_inbox (auto-queue added Likes; report unlikes without overwriting)
    baseline_rows = None
    baseline_idx = None
    likes_host = None
    if not artwork_only and not replace_only:
        baseline_rows, baseline_source, likes_host = likes_baseline.load(
            mount, getattr(args, "likes_baseline_dir", None),
            getattr(args, 'likes_baseline', '') or '')
        import pull_likes as _pull_likes
        baseline_idx = _pull_likes.build_liked_tsv_index(baseline_rows) if baseline_rows is not None else None
        print(f'[{mode}] Likes baseline: {baseline_source}', flush=True)
    unconfirmed_unlike_rels: set[str] = set()
    likes_inbox_dir = getattr(args, "likes_inbox", "") or ""
    if not artwork_only and not replace_only and os.path.isfile(itdb_file):
        import pull_likes as _pull_likes

        pl_rep = _pull_likes.pull_likes(mount, args.manifest, baseline_rows=baseline_rows, likes_baseline_dir=getattr(args, "likes_baseline_dir", None))
        inbox_res = _pull_likes.write_likes_inbox(
            pl_rep,
            likes_inbox_dir,
            device_name=device,
            dry_run=dry_run or not likes_inbox_dir,
        )
        for r in pl_rep.get("removed_likes", []):
            if r.get("cache_rel"):
                unconfirmed_unlike_rels.add(nfc(r["cache_rel"]))
            if r.get("master_rel"):
                unconfirmed_unlike_rels.add(nfc(r["master_rel"]))
        print(
            f"[{mode}] Likes inbox ({likes_inbox_dir}): "
            f"added={inbox_res['added_written']} (dup_skipped={inbox_res['added_skipped_dup']}), "
            f"unlikes_pending={inbox_res['removed_written']} (dup_skipped={inbox_res['removed_skipped_dup']})",
            flush=True,
        )
        if inbox_res["added_path"]:
            print(f"[{mode}] Wrote added Likes inbox: {inbox_res['added_path']}", flush=True)
        if inbox_res["removed_path"]:
            print(f"[{mode}] Wrote unlikes confirmation report: {inbox_res['removed_path']}", flush=True)

    play_device = play_host = None
    applied_plays = {}
    expected_plays = {}
    next_plays = {}
    play_transaction_started = False
    bk_dir: str | None = None
    if not os.path.exists(itdb_file):
        if dry_run or replace_only:
            raise SystemExit(f"[{mode}] No iTunesDB at {itdb_file}")
        if not args.init_model:
            raise SystemExit(f"No iTunesDB at {itdb_file}; pass --init-model (e.g. MA448 for 5th Gen)")
        i_err = ctypes.POINTER(GError)()
        ok = libgpod.itdb_init_ipod(mount.encode(), args.init_model.encode(), args.ipod_name.encode(), ctypes.byref(i_err))
        if not ok:
            raise SystemExit(f"itdb_init_ipod failed: {gerr_msg(i_err)}")
        print(f"Initialized fresh iTunesDB on {mount} (model={args.init_model}, name={args.ipod_name})", flush=True)
    if not replace_only and not artwork_only and any("play_count" in t or "last_played" in t for t in tracks):
        play_device, play_host = playcounts.state_paths(mount, getattr(args, "playcount_state_dir", "local/play-counts"))
        applied_plays = playcounts.load_state(play_device, play_host)

    if not dry_run and not artwork_only and not replace_only:
        source = getattr(args, 'liked_tsv', '') or os.path.join(os.path.dirname(os.path.abspath(args.manifest)), 'liked.tsv')
        if os.path.isfile(source) and likes_host is None:
            raise ValueError('Hardware identity required to persist host Likes baseline')

    if not dry_run and not artwork_only:
        bk_dir = backup_itunes_dir(mount, args.backup_dir, play_host, likes_host)
        backup.append(bk_dir)
        bk_sums = read_backup_checksums(bk_dir)
        sums_summary = ", ".join(f"{k}={v[:12]}" for k, v in sorted(bk_sums.items()))
        print(f"Backed up iTunesDB/Play Counts (SHA256 verified: {sums_summary}) to {bk_dir}", flush=True)

    err = ctypes.POINTER(GError)()
    db = libgpod.itdb_parse(mount.encode(), ctypes.byref(err))
    if not db:
        raise SystemExit(f"itdb_parse failed: {gerr_msg(err)}")

    Path("build").mkdir(exist_ok=True)
    art_tmp_dir = tempfile.mkdtemp(prefix="ipod_art_", dir="build")
    generated_result = None
    try:
        # Index existing tracks on iPod
        by_exact: dict[tuple, list[int]] = {}
        by_k3: dict[tuple, list[int]] = {}
        by_k1: dict[tuple, list[int]] = {}
        by_audio_id: dict[str, list[int]] = {}
        by_master_rel: dict[str, list[int]] = {}
        by_cache_rel: dict[str, list[int]] = {}
        by_fallback: dict[int, list[int]] = {}

        saved_keys = load_track_keys(mount)
        dev_records: list[dict] = []

        def index_track(
            ptr: int,
            album: str,
            title: str,
            artist: str,
            aa: str,
            cd_nr: int,
            track_nr: int,
            ipod_path: str = "",
            item_keys: dict | None = None,
        ) -> None:
            by_exact.setdefault(exact_key(album, title, cd_nr, track_nr), []).append(ptr)
            by_k3.setdefault((norm(album), norm(title), int(cd_nr or 1), int(track_nr or 0)), []).append(ptr)
            by_k1.setdefault((norm(aa or artist), norm(album), norm(title)), []).append(ptr)
            krec = item_keys if item_keys is not None else (saved_keys.get(ipod_path) if ipod_path else None)
            if krec:
                aid = str(krec.get("audio_id") or "")
                mrel = nfc(krec.get("master_rel") or "")
                crel = nfc(krec.get("cache_rel") or "")
                if aid:
                    by_audio_id.setdefault(aid, []).append(ptr)
                if mrel:
                    by_master_rel.setdefault(mrel, []).append(ptr)
                if crel:
                    by_cache_rel.setdefault(crel, []).append(ptr)

        cur = ctypes.POINTER(GList).from_address(db)
        while cur:
            ptr = cur.contents.data
            t = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
            alb = cstr(t.album)
            tit = cstr(t.title)
            art = cstr(t.artist)
            aa = cstr(t.albumartist)
            ip = cstr(t.ipod_path)
            index_track(ptr, alb, tit, art, aa, t.cd_nr, t.track_nr, ipod_path=ip)
            dev_records.append({
                "ptr": ptr,
                "artist": art,
                "album": alb,
                "title": tit,
                "size": int(t.size),
                "tracklen": int(t.tracklen),
            })
            cur = cur.contents.next

        existing_cnt = libgpod.itdb_tracks_number(db)
        existing_pl_cnt = libgpod.itdb_playlists_number(db)
        preserved_folder_fields = generated_playlists.folder_fields(Path(itdb_file).read_bytes())
        generated_state = generated_playlists.load_state(mount)
        generated_before_ids = set() if replace_only else {int(pid) for pid in generated_state['owned']}
        user_metadata_before = generated_playlists.user_metadata(Path(itdb_file).read_bytes(), generated_before_ids)
        before_snap = (snapshot_device_tracks(libgpod, db, generated_before_ids) if generated_before_ids else snapshot_device_tracks(libgpod, db))
        user_playlists_before = generated_playlists.playlists(libgpod, db, generated_before_ids)
        generated_result = None
        print(f"[{mode}] Existing iPod DB: tracks={existing_cnt}, playlists={existing_pl_cnt}", flush=True)

        def find_primary_ptrs(item: dict) -> list[int]:
            aid = str(item.get("audio_id") or "")
            if aid:
                ptrs = by_audio_id.get(aid)
                if ptrs:
                    return ptrs
            mrel = nfc(item.get("master_rel") or "")
            if mrel:
                ptrs = by_master_rel.get(mrel)
                if ptrs:
                    return ptrs
            crel = nfc(item.get("cache_rel") or "")
            if crel:
                ptrs = by_cache_rel.get(crel)
                if ptrs:
                    return ptrs
            ptrs = by_exact.get(exact_key(item["album"], item["title"], item["disc_nr"], item["track_nr"]))
            if ptrs:
                return ptrs
            ptrs = by_k3.get((norm(item["album"]), norm(item["title"]), int(item["disc_nr"] or 1), int(item["track_nr"] or 0)))
            if ptrs:
                return ptrs
            ptrs = by_k1.get((norm(item["albumartist"] or item["artist"]), norm(item["album"]), norm(item["title"])))
            return ptrs or []

        # Fallback matching for pre-existing tracks lacking track_keys.json whose album/title changed
        claimed_primary: set[int] = set()
        unmatched_primary: list[dict] = []
        for it in tracks:
            ptrs = find_primary_ptrs(it)
            if ptrs:
                claimed_primary.update(ptrs)
            else:
                unmatched_primary.append(it)
        if unmatched_primary:
            unclaimed_dev = [r for r in dev_records if r["ptr"] not in claimed_primary]
            if unclaimed_dev:
                cache_sizes: dict[int, int] = {}
                for it in unmatched_primary:
                    sf = cache_lookup.get(nfc(it["cache_rel"]))
                    if sf and os.path.exists(sf):
                        cache_sizes[id(it)] = os.path.getsize(sf)
                fb_hits = match_unmatched_by_fallback(unmatched_primary, unclaimed_dev, cache_sizes)
                for iid, ptr in fb_hits.items():
                    by_fallback[iid] = [ptr]

        def find_ptrs(item: dict) -> list[int]:
            ptrs = find_primary_ptrs(item)
            if ptrs:
                return ptrs
            return by_fallback.get(id(item), [])

        def find_ptr(item: dict) -> int | None:
            ptrs = find_ptrs(item)
            return ptrs[0] if ptrs else None

        if not artwork_only and not replace_only:
            host_additions = set()
            preserve = {nfc(r) for r in (getattr(args, 'preserve_device_rating', None) or [])}
            if baseline_idx is not None:
                for item in tracks:
                    if not track_manifest_liked(item, schema_ver) or _pull_likes.match_liked_tsv_row(item, baseline_idx)[0] is not None:
                        continue
                    if nfc(item['cache_rel']) in preserve or nfc(item.get('master_rel', '')) in preserve:
                        continue
                    pointers = find_ptrs(item)
                    for ptr in pointers:
                        if int(ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents.rating) != 100:
                            host_additions.add(ptr)
                    if not pointers and nfc(item['cache_rel']) in audio_lookup:
                        host_additions.add(('new', nfc(item['cache_rel'])))
            print(f'[{mode}] Host Like additions: {len(host_additions)}', flush=True)
            guard_error = likes_baseline.guard(len(host_additions), getattr(args, 'expect_host_like_additions', None))
            if not dry_run and guard_error:
                raise SystemExit(guard_error)

        if artwork_only:
            refresh = bool(getattr(args, 'refresh_artwork', False))
            plan = {}
            unresolved = []
            for item in tracks:
                for ptr in find_primary_ptrs(item):
                    if refresh or not track_has_artwork(ptr):
                        plan.setdefault(ptr, item)
            for rec in dev_records:
                ptr = rec['ptr']
                if (refresh or not track_has_artwork(ptr)) and ptr not in plan:
                    unresolved.append(rec['artist'] + ' / ' + rec['album'] + ' / ' + rec['title'])
            resolved = {}
            for ptr, item in plan.items():
                cover = resolve_track_artwork(item, cache_lookup, art_tmp_dir, args.cache_dir)
                if cover:
                    resolved[ptr] = cover
                else:
                    unresolved.append(item['cache_rel'])
            print(f'Artwork-only: refresh={refresh} backfills={len(resolved)} adds=0 prunes=0 ratings=0 other=0 unresolved={len(unresolved)}', flush=True)
            if unresolved:
                raise SystemExit('Unresolved artwork; no writes: ' + json.dumps(unresolved, ensure_ascii=False))
            if not dry_run and resolved:
                for ptr, cover in resolved.items():
                    if not libgpod.itdb_track_set_thumbnails(ptr, cover.encode()):
                        raise SystemExit('Artwork thumbnail generation failed')
                w_err = ctypes.POINTER(GError)()
                if not libgpod.itdb_write(db, ctypes.byref(w_err)):
                    raise SystemExit('Artwork staging write failed: ' + gerr_msg(w_err))
            return len(resolved)

        play_prune_plan = None
        # Parse has already merged pending firmware Play Counts exactly once.
        if play_device is not None:
            removed = set()
            if getattr(args, 'prune', False):
                play_prune_plan = plan_prune_candidates([r['ptr'] for r in dev_records], tracks, find_ptrs)
                removed = {r['ptr'] for r in play_prune_plan}
            changes = 0
            total_delta = 0
            seen_play_ptrs = set()
            for item in tracks:
                pointers = [p for p in find_ptrs(item) if p not in removed]
                if not pointers and not find_ptrs(item) and nfc(item['cache_rel']) in audio_lookup:
                    pointers = [None]
                for ptr in pointers:
                    if ptr and ptr in seen_play_ptrs:
                        continue
                    if ptr:
                        seen_play_ptrs.add(ptr)
                    tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents if ptr else None
                    old = (int(tr.playcount), int(tr.time_played)) if tr else (0, 0)
                    dbid = int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value) if ptr else 0
                    key = playcounts.identity(item, dbid)
                    want = playcounts.merged(*old, applied_plays.get(key, 0) if ptr else 0, item)
                    if want != old:
                        changes += 1
                        total_delta += want[0] - old[0]
                    if ptr and want != old:
                        dbid = int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value)
                        expected_plays[dbid or cstr(tr.ipod_path)] = want
                    if not dry_run and ptr:
                        tr.playcount, tr.time_played = want
            print(f'[{mode}] Play counts: tracks_changed={changes}, total_delta={total_delta:+d}', flush=True)
            guard_error = playcounts.guard(changes, getattr(args, 'expect_playcount_tracks', None))
            if guard_error and not dry_run:
                raise SystemExit(guard_error)
            if not dry_run:
                play_transaction_started = True
                for path in (play_device, play_host):
                    playcounts.atomic_json(path.with_suffix('.pending.json'), {'backup': bk_dir})

        # 0b. Plan & apply in-place 44.1 kHz audio replacements (preserves id, dbid, rating, playcount, playlists)
        ptr_to_item: dict[int, dict] = {}
        for it in tracks:
            for p_hit in find_ptrs(it):
                ptr_to_item.setdefault(p_hit, it)

        tag_lookup_cache: dict[str, dict[tuple, str]] | None = None

        def _lookup_unlisted_audio(alb: str, tit: str, art: str, aa: str, cd_nr: int, track_nr: int) -> str | None:
            nonlocal tag_lookup_cache
            if tag_lookup_cache is None:
                paths = list(staging_lookup.values())
                if not paths:
                    paths = list(cache_lookup.values())
                tag_lookup_cache = _build_m4a_tag_lookup(paths)
            ek = exact_key(alb, tit, cd_nr, track_nr)
            k3 = (norm(alb), norm(tit), int(cd_nr or 1), int(track_nr or 0))
            k1 = (norm(aa or art), norm(alb), norm(tit))
            hit = (
                tag_lookup_cache["by_exact"].get(ek)
                or tag_lookup_cache["by_k3"].get(k3)
                or tag_lookup_cache["by_k1"].get(k1)
            )
            if hit:
                return hit
            if staging_lookup and cache_lookup:
                full_idx = _build_m4a_tag_lookup(list(audio_lookup.values()))
                tag_lookup_cache = full_idx
                return (
                    full_idx["by_exact"].get(ek)
                    or full_idx["by_k3"].get(k3)
                    or full_idx["by_k1"].get(k1)
                )
            return None

        now = int(time.time())
        replaced_ptrs: set[int] = set()
        replacement_plan: list[dict] = []
        missing_replacements: list[str] = []
        missing_lossless: list[str] = []

        c_rep = ctypes.POINTER(GList).from_address(db)
        while c_rep:
            ptr = c_rep.contents.data
            c_rep = c_rep.contents.next
            if not ptr:
                continue
            tr_r = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
            cur_sr = int(tr_r.samplerate)
            it_match = ptr_to_item.get(ptr)
            staged_hit: str | None = None
            if staging_lookup:
                if it_match:
                    staged_hit = staging_lookup.get(nfc(it_match["cache_rel"]))
                if not staged_hit:
                    staged_hit = _lookup_unlisted_audio(
                        cstr(tr_r.album),
                        cstr(tr_r.title),
                        cstr(tr_r.artist),
                        cstr(tr_r.albumartist),
                        int(tr_r.cd_nr),
                        int(tr_r.track_nr),
                    )
                    if staged_hit and staged_hit not in staging_lookup.values():
                        staged_hit = None

            needs_rate_fix = (cur_sr > 0 and cur_sr != TARGET_SAMPLE_RATE) or (
                replace_only and cur_sr != TARGET_SAMPLE_RATE
            )
            # Only manifest tracks: other lossless files on the iPod are the user's.
            needs_codec_fix = bool(it_match) and is_lossless_entry(cstr(tr_r.filetype))
            needs_staged_swap = bool(
                staged_hit
                and os.path.isfile(staged_hit)
                and (cur_sr != TARGET_SAMPLE_RATE or int(tr_r.size) != os.path.getsize(staged_hit))
            )
            if not (needs_rate_fix or needs_staged_swap or needs_codec_fix):
                continue

            src_candidate = staged_hit
            if not src_candidate and it_match:
                src_candidate = audio_lookup.get(nfc(it_match["cache_rel"]))
            if not src_candidate:
                src_candidate = _lookup_unlisted_audio(
                    cstr(tr_r.album),
                    cstr(tr_r.title),
                    cstr(tr_r.artist),
                    cstr(tr_r.albumartist),
                    int(tr_r.cd_nr),
                    int(tr_r.track_nr),
                )

            cur_ip = cstr(tr_r.ipod_path)
            if not src_candidate or not os.path.isfile(src_candidate):
                label = f"{cstr(tr_r.artist)} - {cstr(tr_r.album)} - {cstr(tr_r.title)} (sr={cur_sr}, path={cur_ip})"
                # A 44.1 kHz lossless track still plays, so report it and go on.
                (missing_replacements if needs_rate_fix else missing_lossless).append(label)
                continue

            src_sr = read_audio_sample_rate(src_candidate)
            effective_src = src_candidate
            on_fly_transcode = False
            src_lossless = needs_codec_fix and probe_audio_stream(src_candidate)[1].lower().startswith(("alac", "flac", "pcm"))
            if src_lossless or (src_sr is not None and src_sr != TARGET_SAMPLE_RATE):
                on_fly_transcode = True
                if not dry_run:
                    conv_dst = os.path.join(art_tmp_dir, f"conv44k1_{int(tr_r.id)}.m4a")
                    transcode_audio_to_44k1(src_candidate, conv_dst)
                    effective_src = conv_dst

            new_ext = ".m4a" if on_fly_transcode else os.path.splitext(effective_src)[1].lower()
            new_ip = cur_ip if cur_ip.lower().endswith(new_ext) else (os.path.splitext(cur_ip)[0] + new_ext)
            new_gapless = None if (dry_run and on_fly_transcode) else parse_track_gapless(effective_src, device=device)
            new_size = 0 if (dry_run and on_fly_transcode) else os.path.getsize(effective_src)
            if new_gapless and new_gapless[1] > 0:
                new_tracklen = int(round(new_gapless[1] * 1000.0 / TARGET_SAMPLE_RATE))
            elif it_match and it_match.get("dur_ms"):
                new_tracklen = int(it_match["dur_ms"])
            else:
                new_tracklen = int(tr_r.tracklen)

            tid = int(tr_r.id)
            snap_entry = before_snap.get(tid, {})
            replacement_plan.append({
                "ptr": ptr,
                "id": tid,
                "dbid": int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value),
                "artist": cstr(tr_r.artist),
                "album": cstr(tr_r.album),
                "title": cstr(tr_r.title),
                "old_sr": cur_sr,
                "new_sr": TARGET_SAMPLE_RATE,
                "lossless": needs_codec_fix,
                "old_ipod_path": cur_ip,
                "new_ipod_path": new_ip,
                "same_path": cur_ip == new_ip,
                "src_file": effective_src,
                "old_size": int(tr_r.size),
                "new_size": new_size,
                "old_tracklen": int(tr_r.tracklen),
                "new_tracklen": new_tracklen,
                "new_gapless": new_gapless,
                "rating": int(tr_r.rating),
                "liked": int(tr_r.rating) == 100,
                "playcount": int(tr_r.playcount),
                "playlists": snap_entry.get("playlists", ()),
            })

        lossless_cnt = sum(1 for r in replacement_plan if r["lossless"])
        if lossless_cnt or missing_lossless:
            print(
                f"[{mode}] Apple Lossless on device: {lossless_cnt} to replace with the cached format, "
                f"{len(missing_lossless)} without a source (left as is)",
                flush=True,
            )
            for m_str in missing_lossless[:10]:
                print(f"[{mode}]   [lossless-no-source] {m_str}", flush=True)
        if replacement_plan or missing_replacements or replace_only:
            same_path_cnt = sum(1 for r in replacement_plan if r["same_path"])
            liked_rep_cnt = sum(1 for r in replacement_plan if r["liked"])
            played_rep_cnt = sum(1 for r in replacement_plan if r["playcount"] > 0)
            plays_rep_sum = sum(r["playcount"] for r in replacement_plan)
            act = "would replace" if dry_run else "replacing"
            print(
                f"[{mode}] In-place 44.1 kHz replacements: {act} {len(replacement_plan)} track(s) "
                f"(same_path={same_path_cnt}, liked={liked_rep_cnt}, played={played_rep_cnt}, "
                f"total_plays={plays_rep_sum}, missing_source={len(missing_replacements)})",
                flush=True,
            )
            if dry_run and replacement_plan:
                for r in replacement_plan:
                    gp = r["new_gapless"][:3] if r["new_gapless"] else "pending-transcode"
                    print(
                        f"[DRY-RUN]   [replace] {r['artist']} - {r['album']} - {r['title']} | "
                        f"sr {r['old_sr']}->{r['new_sr']} | path={r['new_ipod_path']} | "
                        f"dbid=0x{r['dbid']:016x} | size={r['old_size']}->{r['new_size']} | "
                        f"gapless={gp} | rating={r['rating']} | playcount={r['playcount']} | "
                        f"playlists={len(r['playlists'])}",
                        flush=True,
                    )
            if missing_replacements:
                for m_str in missing_replacements[:10]:
                    print(f"[{mode}]   [missing-44k1-source] {m_str}", flush=True)
                if not dry_run:
                    raise SystemExit(
                        f"Refusing live replacement: {len(missing_replacements)} non-44.1 kHz track(s) "
                        "have no 44.1 kHz replacement source."
                    )

        if not dry_run and replacement_plan:
            for r in replacement_plan:
                ptr = r["ptr"]
                tr_r = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                dst_fs = ipod_path_to_fs(mount, r["new_ipod_path"])
                if not dst_fs:
                    raise SystemExit(f"Invalid ipod_path={r['new_ipod_path']!r} on track id={r['id']}")
                os.makedirs(os.path.dirname(dst_fs), exist_ok=True)
                tmp_fs = f"{dst_fs}.tmp.{os.getpid()}"
                shutil.copy2(r["src_file"], tmp_fs)
                with open(tmp_fs, "rb+") as tf:
                    os.fsync(tf.fileno())
                old_fs = ipod_path_to_fs(mount, r["old_ipod_path"])
                kept_fs = old_fs
                if old_fs == dst_fs:
                    kept_fs = f"{dst_fs}.old"
                replaced.append((dst_fs, old_fs, kept_fs))
                # A leftover .old from an interrupted run is the real original: never overwrite it.
                if old_fs == dst_fs and os.path.isfile(dst_fs) and not os.path.exists(kept_fs):
                    os.replace(dst_fs, kept_fs)
                os.replace(tmp_fs, dst_fs)
                if not r["same_path"]:
                    tr_r.ipod_path = gstr(r["new_ipod_path"])

                is_mp3 = r["src_file"].lower().endswith(".mp3")
                tr_r.filetype = gstr("MPEG audio file" if is_mp3 else "AAC audio file")
                ctypes.c_uint32.from_address(ptr + OFF_FILETYPE_MARKER).value = (
                    0x4D503320 if is_mp3 else 0x4D344120
                )
                ctypes.c_uint8.from_address(ptr + OFF_TYPE1).value = (
                    1 if (is_mp3 and mp3_has_xing_or_info(r["src_file"])) else 0
                )
                ctypes.c_uint8.from_address(ptr + OFF_TYPE2).value = 1 if is_mp3 else 0
                tr_r.samplerate = TARGET_SAMPLE_RATE
                tr_r.samplerate_low = 0
                tr_r.bitrate = 256
                tr_r.size = r["new_size"]
                tr_r.tracklen = r["new_tracklen"]
                tr_r.time_modified = now
                set_track_gapless(ptr, r["src_file"], device=device)
                replaced_ptrs.add(ptr)
            print(f"Replaced {len(replacement_plan)} track(s) in place at 44100 Hz.", flush=True)

        if replace_only and dry_run:
            pre_non44 = sum(1 for s in before_snap.values() if s["samplerate"] != TARGET_SAMPLE_RATE)
            post_non44 = max(0, pre_non44 - sum(1 for r in replacement_plan if r["old_sr"] != TARGET_SAMPLE_RATE))
            tot_liked = sum(1 for s in before_snap.values() if s["liked"])
            tot_plays = sum(s["playcount"] for s in before_snap.values())
            print(
                f"[DRY-RUN] Sample-rate audit preview: before_non_44100={pre_non44}, "
                f"after_non_44100={post_non44}, missing_source={len(missing_replacements)}",
                flush=True,
            )
            print(
                f"[DRY-RUN] Preservation audit preview: tracks={len(before_snap)}, "
                f"liked={tot_liked}, total_plays={tot_plays} (dbid, ratings, playcounts, playlists preserved)",
                flush=True,
            )
            print("[DRY-RUN] Complete. No files were modified.", flush=True)
            return

        otg_ptrs: list[tuple[int, str, int]] = []
        added_cnt = 0
        pruned_ids: set[int] = set()
        allowed_rating_changes: dict[int, int] = {}
        loved_removed = False
        vgm_changed = False
        liked_tsv_src = ""

        if replace_only:
            w_err = ctypes.POINTER(GError)()
            ok = libgpod.itdb_write(db, ctypes.byref(w_err))
            if not ok:
                err_text = gerr_msg(w_err)
                if bk_dir:
                    restore_itunes_backup(mount, bk_dir)
                raise SystemExit(f"itdb_write failed (restored backup): {err_text}")
            print(
                f"itdb_write SUCCESS (replace-only): tracks={libgpod.itdb_tracks_number(db)}, "
                f"playlists={libgpod.itdb_playlists_number(db)}",
                flush=True,
            )
            generated_playlists.patch_folders(mount, preserved_folder_fields, device)
        else:
            pass

        # 1. On-The-Go playlists: detect, back up, remove
        npl = 0 if replace_only else libgpod.itdb_playlists_number(db)
        for i in range(npl):
            pl_ptr = libgpod.itdb_playlist_by_nr(db, i)
            if libgpod.itdb_playlist_is_mpl(pl_ptr):
                continue
            pl = ctypes.cast(pl_ptr, ctypes.POINTER(Itdb_Playlist)).contents
            name = pl.name.decode("utf-8", "replace") if pl.name else ""
            if is_otg_playlist_name(name):
                otg_ptrs.append((pl_ptr, name, int(libgpod.itdb_playlist_tracks_number(pl_ptr))))

        otg_disk_files = [] if replace_only else sorted(
            f for f in glob.glob(os.path.join(itunes_dir, "OTGPlaylistInfo*")) if os.path.isfile(f)
        )
        if replace_only:
            pass
        elif otg_ptrs or otg_disk_files:
            if dry_run:
                print(
                    f"[DRY-RUN] Would back up and remove {len(otg_ptrs)} On-The-Go playlist(s) from DB "
                    f"({', '.join(f'{n} ({c})' for _, n, c in otg_ptrs) or 'none'}) "
                    f"and {len(otg_disk_files)} OTGPlaylistInfo file(s).",
                    flush=True,
                )
            else:
                if otg_ptrs and bk_dir:
                    otg_dump = [serialize_playlist(p) for p, _, _ in otg_ptrs]
                    otg_json = os.path.join(bk_dir, "otg_playlists_backup.json")
                    with open(otg_json, "w", encoding="utf-8") as f:
                        json.dump(otg_dump, f, ensure_ascii=False, indent=2)
                    print(f"Backed up {len(otg_ptrs)} On-The-Go playlist(s) to {otg_json}", flush=True)
                for pl_ptr, name, cnt in otg_ptrs:
                    libgpod.itdb_playlist_remove(pl_ptr)
                    print(f"Removed On-The-Go playlist from DB: {name!r} ({cnt} tracks)", flush=True)
                for fpath in otg_disk_files:
                    os.unlink(fpath)
                    print(f"Removed OTG file: {os.path.basename(fpath)}", flush=True)
        else:
            print(f"[{mode}] On-The-Go playlists: none present.", flush=True)

        # 2. Delta tracks to add
        mpl = libgpod.itdb_playlist_mpl(db)
        now = int(time.time())
        delta = [] if replace_only else [it for it in tracks if not find_ptr(it)]
        missing_cache = 0
        added_cnt = 0
        artwork_attached = 0

        if replace_only:
            pass
        elif dry_run:
            for item in delta:
                src_file = audio_lookup.get(nfc(item["cache_rel"]))
                if not src_file or not os.path.exists(src_file):
                    missing_cache += 1
                elif args.artwork and resolve_track_artwork(item, audio_lookup, art_tmp_dir):
                    artwork_attached += 1
            print(
                f"[DRY-RUN] Would add {len(delta) - missing_cache} track(s) "
                f"(missing in cache: {missing_cache}, artwork: {artwork_attached if args.artwork else 'disabled'}).",
                flush=True,
            )
        else:
            print(f"Copying {len(delta)} missing track(s) from cache onto {mount}...", flush=True)
            for item in delta:
                src_file = audio_lookup.get(nfc(item["cache_rel"]))
                if not src_file or not os.path.exists(src_file):
                    missing_cache += 1
                    continue
                add_sr = read_audio_sample_rate(src_file)
                if add_sr is not None and add_sr != TARGET_SAMPLE_RATE:
                    conv_new = os.path.join(art_tmp_dir, f"new44k1_{added_cnt}.m4a")
                    transcode_audio_to_44k1(src_file, conv_new)
                    src_file = conv_new
                tr_ptr = libgpod.itdb_track_new()
                tr = ctypes.cast(tr_ptr, ctypes.POINTER(Itdb_Track)).contents
                if play_device is not None:
                    tr.playcount, tr.time_played = playcounts.merged(0, 0, 0, item)
                tr.title = gstr(item["title"])
                tr.artist = gstr(item["artist"])
                tr.album = gstr(item["album"])
                tr.albumartist = gstr(item["albumartist"])
                if item.get("sort_artist"):
                    tr.sort_artist = gstr(item["sort_artist"])
                if item.get("sort_albumartist"):
                    tr.sort_albumartist = gstr(item["sort_albumartist"])
                if item.get("genre"):
                    tr.genre = gstr(item["genre"])
                is_mp3 = src_file.lower().endswith(".mp3")
                tr.filetype = gstr("MPEG audio file" if is_mp3 else "AAC audio file")
                ctypes.c_uint32.from_address(tr_ptr + OFF_FILETYPE_MARKER).value = (
                    0x4D503320 if is_mp3 else 0x4D344120
                )
                ctypes.c_uint8.from_address(tr_ptr + OFF_TYPE1).value = (
                    1 if (is_mp3 and mp3_has_xing_or_info(src_file)) else 0
                )
                ctypes.c_uint8.from_address(tr_ptr + OFF_TYPE2).value = 1 if is_mp3 else 0
                tr.size = os.path.getsize(src_file)
                tr.tracklen = int(item["dur_ms"])
                tr.track_nr = int(item["track_nr"])
                tr.tracks = int(item["total_tracks"])
                tr.cd_nr = int(item["disc_nr"] or 1)
                tr.cds = int(item["total_discs"] or 1)
                tr.year = int(item["year"])
                tr.bitrate = 256
                tr.samplerate = 44100
                want_added = parse_date_added(item.get("date_added"))
                tr.time_added = want_added if want_added is not None else now
                tr.time_modified = now
                tr.rating = track_manifest_rating(item, schema_ver)
                if not args.no_soundcheck:
                    sc = clamp_soundcheck(item.get("soundcheck"))
                    if sc is not None:
                        tr.soundcheck = sc
                ctypes.c_uint8.from_address(tr_ptr + OFF_COMPILATION).value = 1 if item.get("compilation") else 0
                set_track_gapless(tr_ptr, src_file, device=device)

                libgpod.itdb_track_add(db, tr_ptr, -1)
                libgpod.itdb_playlist_add_track(mpl, tr_ptr, -1)

                cp_err = ctypes.POINTER(GError)()
                ok = libgpod.itdb_cp_track_to_ipod(tr_ptr, src_file.encode("utf-8"), ctypes.byref(cp_err))
                if not ok:
                    raise SystemExit(f"itdb_cp_track_to_ipod failed on {item['title']}: {gerr_msg(cp_err)}")

                if args.artwork:
                    cov = resolve_track_artwork(item, cache_lookup, art_tmp_dir, args.cache_dir)
                    if cov and libgpod.itdb_track_set_thumbnails(tr_ptr, cov.encode("utf-8")):
                        artwork_attached += 1

                index_track(
                    tr_ptr,
                    item["album"],
                    item["title"],
                    item["artist"],
                    item["albumartist"],
                    item["disc_nr"],
                    item["track_nr"],
                    item_keys={
                        "master_rel": item.get("master_rel") or "",
                        "cache_rel": item.get("cache_rel") or "",
                        "audio_id": item.get("audio_id") or "",
                    },
                )

                if play_device is not None:
                    dbid = int(ctypes.c_uint64.from_address(tr_ptr + OFF_DBID).value)
                    if tr.playcount or tr.time_played:
                        expected_plays[dbid or cstr(tr.ipod_path)] = (int(tr.playcount), int(tr.time_played))
                added_cnt += 1
                if added_cnt % 250 == 0 or added_cnt == len(delta):
                    print(f"  Copied {added_cnt}/{len(delta)} tracks to iPod...", flush=True)
            if missing_cache:
                print(f"WARN: {missing_cache} tracks not found in cache.", flush=True)

        # 3. Update existing tracks in place (gapless backfill, album/title, artist/albumartist/sort/compilation, disc, soundcheck, genre)
        gapless_updated = 0
        album_updated = 0
        title_updated = 0
        meta_updated = 0
        disc_updated = 0
        sc_updated = 0
        genre_updated = 0
        date_added_updated = 0
        artwork_backfilled = 0
        artwork_no_source = 0
        gapless_seen: set[int] = set(replaced_ptrs)
        meta_seen: set[int] = set()
        disc_seen: set[int] = set()
        sc_seen: set[int] = set()
        genre_seen: set[int] = set()
        date_added_seen: set[int] = set()
        art_seen: set[int] = set()

        for item in ([] if replace_only else tracks):
            ptrs = find_ptrs(item)
            if not ptrs:
                continue

            for ptr in ptrs:
                if ptr not in gapless_seen:
                    gapless_seen.add(ptr)
                    if is_device_track_mp3(ptr):
                        src_file = cache_lookup.get(nfc(item["cache_rel"]))
                        mp3_changed = False
                        if src_file and src_file.lower().endswith(".mp3"):
                            want_t1 = 1 if mp3_has_xing_or_info(src_file) else 0
                            cur_t1 = ctypes.c_uint8.from_address(ptr + OFF_TYPE1).value
                            cur_t2 = ctypes.c_uint8.from_address(ptr + OFF_TYPE2).value
                            if cur_t1 != want_t1 or cur_t2 != 1:
                                if not dry_run:
                                    ctypes.c_uint8.from_address(ptr + OFF_TYPE1).value = want_t1
                                    ctypes.c_uint8.from_address(ptr + OFF_TYPE2).value = 1
                                mp3_changed = True
                            info = parse_mp3_gapless(src_file, device=device)
                            if info:
                                want_pre, want_sc, want_post, want_gd = info
                                cur_pre = ctypes.c_uint32.from_address(ptr + OFF_PREGAP).value
                                cur_sc = ctypes.c_uint64.from_address(ptr + OFF_SAMPLECOUNT).value
                                cur_post = ctypes.c_uint32.from_address(ptr + OFF_POSTGAP).value
                                cur_gd = ctypes.c_uint32.from_address(ptr + OFF_GAPLESS_DATA).value
                                cur_gtf = ctypes.c_uint16.from_address(ptr + OFF_GAPLESS_TRACK_FLAG).value
                                cur_gaf = ctypes.c_uint16.from_address(ptr + OFF_GAPLESS_ALBUM_FLAG).value
                                if (cur_pre, cur_sc, cur_post, cur_gd, cur_gtf, cur_gaf) != (
                                    want_pre, want_sc, want_post, want_gd, 1, 1
                                ):
                                    if not dry_run:
                                        ctypes.c_uint32.from_address(ptr + OFF_PREGAP).value = want_pre
                                        ctypes.c_uint64.from_address(ptr + OFF_SAMPLECOUNT).value = want_sc
                                        ctypes.c_uint32.from_address(ptr + OFF_POSTGAP).value = want_post
                                        ctypes.c_uint32.from_address(ptr + OFF_GAPLESS_DATA).value = want_gd
                                        ctypes.c_uint16.from_address(ptr + OFF_GAPLESS_TRACK_FLAG).value = 1
                                        ctypes.c_uint16.from_address(ptr + OFF_GAPLESS_ALBUM_FLAG).value = 1
                                    mp3_changed = True
                        if mp3_changed:
                            gapless_updated += 1
                    elif ctypes.c_uint64.from_address(ptr + OFF_SAMPLECOUNT).value == 0:
                        src_file = cache_lookup.get(nfc(item["cache_rel"]))
                        if src_file and src_file.lower().endswith(".m4a"):
                            if dry_run:
                                if parse_m4a_gapless(src_file):
                                    gapless_updated += 1
                            else:
                                if set_track_gapless(ptr, src_file):
                                    gapless_updated += 1

                if ptr not in meta_seen:
                    meta_seen.add(ptr)
                    tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                    cur_alb = cstr(tr.album)
                    cur_tit = cstr(tr.title)
                    cur_art = cstr(tr.artist)
                    cur_aa = cstr(tr.albumartist)
                    cur_soar = cstr(tr.sort_artist)
                    cur_soaa = cstr(tr.sort_albumartist)
                    cur_comp = ctypes.c_uint8.from_address(ptr + OFF_COMPILATION).value
                    want_comp = 1 if item.get("compilation") else 0
                    want_soar = item.get("sort_artist") or ""
                    want_soaa = item.get("sort_albumartist") or ""
                    if cur_alb != item["album"]:
                        if not dry_run:
                            tr.album = gstr(item["album"])
                        album_updated += 1
                    if item["title"] and cur_tit != item["title"]:
                        if not dry_run:
                            tr.title = gstr(item["title"])
                        title_updated += 1
                    changed = False
                    if item["artist"] and cur_art != item["artist"]:
                        if not dry_run:
                            tr.artist = gstr(item["artist"])
                        changed = True
                    if item["albumartist"] and cur_aa != item["albumartist"]:
                        if not dry_run:
                            tr.albumartist = gstr(item["albumartist"])
                        changed = True
                    if want_soar and cur_soar != want_soar:
                        if not dry_run:
                            tr.sort_artist = gstr(want_soar)
                        changed = True
                    if want_soaa and cur_soaa != want_soaa:
                        if not dry_run:
                            tr.sort_albumartist = gstr(want_soaa)
                        changed = True
                    if cur_comp != want_comp:
                        if not dry_run:
                            ctypes.c_uint8.from_address(ptr + OFF_COMPILATION).value = want_comp
                        changed = True
                    if changed:
                        meta_updated += 1

                if ptr not in disc_seen:
                    want_cd = int(item.get("disc_nr") or 0)
                    want_cds = int(item.get("total_discs") or 0)
                    if want_cd > 0 or want_cds > 0:
                        disc_seen.add(ptr)
                        d_tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                        d_changed = False
                        if want_cd > 0 and int(d_tr.cd_nr) != want_cd:
                            if not dry_run:
                                d_tr.cd_nr = want_cd
                            d_changed = True
                        if want_cds > 0 and int(d_tr.cds) != want_cds:
                            if not dry_run:
                                d_tr.cds = want_cds
                            d_changed = True
                        if d_changed:
                            disc_updated += 1

                if not args.no_soundcheck and ptr not in sc_seen:
                    want_sc = clamp_soundcheck(item.get("soundcheck"))
                    if want_sc is not None:
                        sc_seen.add(ptr)
                        sc_tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                        if sc_tr.soundcheck != want_sc:
                            if not dry_run:
                                sc_tr.soundcheck = want_sc
                            sc_updated += 1

                if not args.no_genre_update and item.get("genre") and ptr not in genre_seen:
                    genre_seen.add(ptr)
                    g_tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                    cur_g = cstr(g_tr.genre)
                    if cur_g != item["genre"]:
                        if not dry_run:
                            g_tr.genre = gstr(item["genre"])
                        genre_updated += 1

                if ptr not in date_added_seen:
                    want_added = parse_date_added(item.get("date_added"))
                    if want_added is not None:
                        date_added_seen.add(ptr)
                        da_tr = ctypes.cast(ptr, ctypes.POINTER(Itdb_Track)).contents
                        if int(da_tr.time_added) != want_added:
                            if not dry_run:
                                da_tr.time_added = want_added
                            date_added_updated += 1

                if args.artwork and ptr not in art_seen:
                    art_seen.add(ptr)
                    track_dbid = int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value)
                    if not track_has_artwork(ptr) or track_dbid in artwork_repair_dbids:
                        cov = resolve_track_artwork(item, cache_lookup, art_tmp_dir, args.cache_dir)
                        if cov:
                            if dry_run:
                                artwork_backfilled += 1
                            elif libgpod.itdb_track_set_thumbnails(ptr, cov.encode("utf-8")):
                                artwork_backfilled += 1
                            else:
                                artwork_no_source += 1
                        else:
                            artwork_no_source += 1

        if not replace_only:
            verb = "Would update" if dry_run else "Updated"
            print(f"[{mode}] Gapless backfill: {gapless_updated} track(s)", flush=True)
            print(f"[{mode}] Album/Title: {verb.lower()} album={album_updated}, title={title_updated}", flush=True)
            print(f"[{mode}] Artist/AlbumArtist/Sort/Compilation: {verb.lower()} {meta_updated} track(s)", flush=True)
            print(f"[{mode}] Disc (cd_nr/cds): {verb.lower()} {disc_updated} track(s)", flush=True)
            if not args.no_soundcheck:
                print(f"[{mode}] Sound Check: {verb.lower()} {sc_updated} track(s)", flush=True)
            if not args.no_genre_update:
                print(f"[{mode}] Genre: {verb.lower()} {genre_updated} track(s)", flush=True)
            print(f"[{mode}] Date Added (time_added): {verb.lower()} {date_added_updated} track(s)", flush=True)
            if args.artwork:
                print(
                    f"[{mode}] Artwork backfill: {verb.lower()} {artwork_backfilled} track(s) "
                    f"(no_source_art={artwork_no_source})",
                    flush=True,
                )
                if dry_run and artwork_no_source > 0:
                    print(
                        f"[DRY-RUN] WARN: Art coverage gate: {artwork_no_source} track(s) would still lack artwork.",
                        flush=True,
                    )

        generated_excluded_ptrs = set()
        # 3b. Opt-in --prune: remove unlisted tracks and same-entry duplicates (moving files to Snappy/pruned/<date>/)
        if not replace_only and getattr(args, "prune", False):
            all_ptrs: list[int] = []
            c_p = ctypes.POINTER(GList).from_address(db)
            while c_p:
                if c_p.contents.data:
                    all_ptrs.append(c_p.contents.data)
                c_p = c_p.contents.next

            to_prune = play_prune_plan if play_prune_plan is not None else plan_prune_candidates(all_ptrs, tracks, find_ptrs)
            if dry_run:
                generated_excluded_ptrs = {r['ptr'] for r in to_prune}
            max_allowed = int(existing_cnt * 0.01)
            expect_prune = getattr(args, "expect_prune", None)
            expect_prune_aa = getattr(args, "expect_prune_albumartist", "") or ""
            guard_err = check_prune_guard(to_prune, existing_cnt, expect_prune, expect_prune_aa)
            liked_prunes = [r for r in to_prune if r["liked"]]
            unliked_prunes = [r for r in to_prune if not r["liked"]]

            guard_note = (
                f"expect={expect_prune} albumartist={expect_prune_aa!r} OK"
                if (expect_prune is not None and expect_prune_aa and guard_err is None)
                else f"1%-cap={max_allowed}"
            )
            print(
                f"[{mode}] Prune: {len(to_prune)} track(s) "
                f"(unlisted={sum(1 for r in to_prune if r['why'] == 'unlisted')}, "
                f"duplicate={sum(1 for r in to_prune if r['why'] == 'duplicate')}, "
                f"liked={len(liked_prunes)}, {guard_note})",
                flush=True,
            )
            if unliked_prunes:
                print(f"[{mode}] Prune candidates ({len(unliked_prunes)}):", flush=True)
                for r in unliked_prunes:
                    print(
                        f"[{mode}]   [{r['why']}] {r['artist']} - {r['album']} - {r['title']} ({r['ipod_path']})",
                        flush=True,
                    )
            if liked_prunes:
                print(f"[{mode}] LIKED tracks flagged for prune ({len(liked_prunes)}):", flush=True)
                for r in liked_prunes:
                    print(
                        f"[{mode}]   [LIKED/{r['why']}] {r['artist']} - {r['album']} - {r['title']} ({r['ipod_path']})",
                        flush=True,
                    )
            if guard_err:
                if dry_run:
                    print(f"[DRY-RUN] WARN: {guard_err}", flush=True)
                else:
                    raise SystemExit(guard_err)

            if not dry_run and to_prune:
                date_str = time.strftime("%Y-%m-%d")
                if bk_dir:
                    prune_json = os.path.join(bk_dir, "pruned_tracks_backup.json")
                    serial = [{k: v for k, v in r.items() if k != "ptr"} for r in to_prune]
                    with open(prune_json, "w", encoding="utf-8") as f:
                        json.dump(serial, f, ensure_ascii=False, indent=2)
                    print(f"Backed up prune manifest to {prune_json}", flush=True)

                npl_now = libgpod.itdb_playlists_number(db)
                pl_ptrs = [libgpod.itdb_playlist_by_nr(db, i) for i in range(npl_now)]
                moved_cnt = 0
                pruned_ptr_set = {r["ptr"] for r in to_prune}
                pruned_ids = {int(r["id"]) for r in to_prune}
                for r in to_prune:
                    ptr = r["ptr"]
                    for pl_p in pl_ptrs:
                        while libgpod.itdb_playlist_contains_track(pl_p, ptr):
                            libgpod.itdb_playlist_remove_track(pl_p, ptr)
                    libgpod.itdb_track_remove(ptr)
                    if move_pruned_file(mount, r["ipod_path"], date_str):
                        moved_cnt += 1

                # Remove pruned pointers from in-memory lookup indexes before sync_ratings / VGM
                for idx_map in (by_exact, by_k3, by_k1, by_audio_id, by_master_rel, by_cache_rel, by_fallback):
                    for k in list(idx_map.keys()):
                        kept = [p for p in idx_map[k] if p not in pruned_ptr_set]
                        if kept:
                            idx_map[k] = kept
                        else:
                            del idx_map[k]

                print(
                    f"Pruned {len(to_prune)} track(s) from DB; moved {moved_cnt} file(s) to "
                    f"iPod_Control/Snappy/pruned/{date_str}/",
                    flush=True,
                )

        # 4. Sync 5-star ratings (no Loved playlist creation/updates), optional --remove-loved-playlist, and VGM
        def playlist_members(pl_ptr: int | None) -> list[int]:
            if not pl_ptr:
                return []
            pl = ctypes.cast(pl_ptr, ctypes.POINTER(Itdb_Playlist)).contents
            out: list[int] = []
            c = pl.members
            while c:
                if c.contents.data:
                    out.append(c.contents.data)
                c = c.contents.next
            return out

        def sync_ratings() -> None:
            clear_dev = bool(
                getattr(args, "clear_device_only_likes", False)
                or getattr(args, "overwrite_device_ratings", False)
            )
            preserve_rels = {nfc(p) for p in (getattr(args, "preserve_device_rating", None) or []) if p}
            preserve_rels.update(unconfirmed_unlike_rels)
            manifest_liked_ptrs: set[int] = set()
            preserved_conflicts: list[tuple[str, str, str, int]] = []
            ratings_bumped = 0
            unmatched_liked = 0
            seen_bump: set[int] = set()
            protected_device_adds = set()
            host_resets = 0

            for it in tracks:
                is_liked = track_manifest_liked(it, schema_ver)
                ptrs = find_ptrs(it)
                if not ptrs:
                    if is_liked:
                        unmatched_liked += 1
                    continue
                is_preserved_conflict = (
                    nfc(it["cache_rel"]) in preserve_rels
                    or nfc(it.get("master_rel", "")) in preserve_rels
                )
                base = (_pull_likes.match_liked_tsv_row(it, baseline_idx)[0] is not None) if baseline_idx is not None else None
                for p in ptrs:
                    tr = ctypes.cast(p, ctypes.POINTER(Itdb_Track)).contents
                    direction = likes_baseline.action(base, is_liked, int(tr.rating))
                    if direction == 'device-add':
                        protected_device_adds.add(p)
                    if direction == 'host-unlike' and not is_preserved_conflict:
                        allowed_rating_changes[int(tr.id)] = 0
                        if not dry_run:
                            tr.rating = 0
                        host_resets += 1
                if is_liked:
                    for p in ptrs:
                        manifest_liked_ptrs.add(p)
                        if p not in seen_bump:
                            seen_bump.add(p)
                            tr = ctypes.cast(p, ctypes.POINTER(Itdb_Track)).contents
                            direction = likes_baseline.action(base, is_liked, int(tr.rating))
                            if is_preserved_conflict or direction in ('conflict', 'device-unlike'):
                                preserved_conflicts.append((it["artist"], it["album"], it["title"], int(tr.rating)))
                                continue
                            if int(tr.rating) != 100:
                                allowed_rating_changes[int(tr.id)] = 100
                                if not dry_run:
                                    tr.rating = 100
                                ratings_bumped += 1

            # On-device: rating == 100 is Liked; anything else (including 1-4 stars) is not Liked.
            device_only: list[tuple[int, str, str, str]] = []
            c_all = ctypes.POINTER(GList).from_address(db)
            while c_all:
                p = c_all.contents.data
                if p not in manifest_liked_ptrs:
                    tr = ctypes.cast(p, ctypes.POINTER(Itdb_Track)).contents
                    if int(tr.rating) == 100:
                        device_only.append((p, cstr(tr.artist), cstr(tr.album), cstr(tr.title)))
                c_all = c_all.contents.next

            ratings_reset = host_resets
            if clear_dev and device_only:
                for p, _, _, _ in device_only:
                    if p in protected_device_adds or baseline_idx is None:
                        continue
                    tr = ctypes.cast(p, ctypes.POINTER(Itdb_Track)).contents
                    if int(tr.rating) != 0:
                        allowed_rating_changes[int(tr.id)] = 0
                        if not dry_run:
                            tr.rating = 0
                        ratings_reset += 1

            parts = [f"ratings->100={ratings_bumped}"]
            if ratings_reset:
                parts.append(f"ratings_reset={ratings_reset}")
            elif device_only:
                parts.append(f"device_only_preserved={len(device_only)}")
            if unmatched_liked:
                parts.append(f"unmatched(not_on_ipod_yet)={unmatched_liked}")
            if preserved_conflicts:
                parts.append(f"conflicts_preserved={len(preserved_conflicts)}")
            print(f"[{mode}] Likes (rating==100 only): {', '.join(parts)}", flush=True)

            if preserved_conflicts:
                print(f"[{mode}] Conflicted ratings preserved unchanged ({len(preserved_conflicts)}):", flush=True)
                for art, alb, tit, cur_r in preserved_conflicts:
                    print(f"[{mode}]   {art} - {alb} - {tit} (device rating={cur_r})", flush=True)

            if device_only:
                device_only.sort(key=lambda x: (x[1], x[2], x[3]))
                action = "reset" if clear_dev else "preserved"
                print(f"[{mode}] Device-only Likes (rating==100) {action} ({len(device_only)}):", flush=True)
                for _, art, alb, tit in device_only:
                    print(f"[{mode}]   {art} - {alb} - {tit}", flush=True)

        def maybe_remove_loved_playlist() -> None:
            pl = libgpod.itdb_playlist_by_name(db, b"Loved")
            if not args.remove_loved_playlist:
                if pl:
                    cnt = int(libgpod.itdb_playlist_tracks_number(pl))
                    print(f"[{mode}] Playlist 'Loved': untouched ({cnt} entries; pass --remove-loved-playlist to remove)", flush=True)
                return
            if not pl:
                print(f"[{mode}] Playlist 'Loved': not present.", flush=True)
                return
            cnt = int(libgpod.itdb_playlist_tracks_number(pl))
            if dry_run:
                print(f"[DRY-RUN] Would back up and remove playlist 'Loved' ({cnt} entries).", flush=True)
            else:
                if bk_dir:
                    loved_json = os.path.join(bk_dir, "loved_playlist_backup.json")
                    with open(loved_json, "w", encoding="utf-8") as f:
                        json.dump(serialize_playlist(pl), f, ensure_ascii=False, indent=2)
                    print(f"Backed up playlist 'Loved' to {loved_json}", flush=True)
                libgpod.itdb_playlist_remove(pl)
                nonlocal loved_removed
                loved_removed = True
                print(f"Removed playlist 'Loved' from DB ({cnt} entries)", flush=True)

        def sync_vgm_playlist(items: list[dict]) -> None:
            nonlocal vgm_changed
            pl_name = "VGM"
            pl = libgpod.itdb_playlist_by_name(db, pl_name.encode("utf-8"))
            created = False
            if not pl:
                created = True
                if not dry_run:
                    pl = libgpod.itdb_playlist_new(pl_name.encode("utf-8"), 0)
                    libgpod.itdb_playlist_add(db, pl, -1)
                    vgm_changed = True

            existing_members = playlist_members(pl)
            desired: list[int] = []
            desired_set: set[int] = set()
            unmatched = 0
            for it in items:
                ptr = find_ptr(it)
                if not ptr:
                    unmatched += 1
                    continue
                if ptr not in desired_set:
                    desired_set.add(ptr)
                    desired.append(ptr)

            existing_set = set(existing_members)
            to_add = [p for p in desired if p not in existing_set]
            to_remove = [p for p in existing_members if p not in desired_set]
            dupes = len(existing_members) - len(existing_set)
            needs_rewrite = existing_members != desired

            if needs_rewrite and not dry_run and pl:
                vgm_changed = True
                for p in existing_members:
                    libgpod.itdb_playlist_remove_track(pl, p)
                for p in desired:
                    libgpod.itdb_playlist_add_track(pl, p, -1)

            parts = [f"add={len(to_add)}", f"remove={len(to_remove)}"]
            if dupes:
                parts.append(f"deduped={dupes}")
            if needs_rewrite and not to_add and not to_remove and not dupes:
                parts.append("reordered=yes")
            parts.append(f"total={len(desired)}")
            if unmatched:
                parts.append(f"unmatched(not_on_ipod_yet)={unmatched}")
            if created:
                parts.append("[new]")
            print(f"[{mode}] Playlist '{pl_name}': {', '.join(parts)}", flush=True)

        if not replace_only:
            sync_ratings()
            maybe_remove_loved_playlist()
            if "VGM" in playlists_cfg:
                sync_vgm_playlist(vgm_items)
            if not getattr(args, 'no_generated_playlists', False):
                generated_result, generated_fields, generated_expected = generated_playlists.sync_generated(
                    libgpod, db, mount, device, tracks,
                    lambda item: next((p for p in find_ptrs(item) if p not in generated_excluded_ptrs), None),
                    before_snap, applied_plays,
                    getattr(args, 'playlist_date', None) or datetime.now(timezone.utc).date().isoformat(), dry_run,
                    excluded=generated_excluded_ptrs, available_new=set(audio_lookup),
                    sync_time=None if getattr(args, 'playlist_date', None) else int(datetime.now(timezone.utc).timestamp()))

            liked_tsv_src = getattr(args, "liked_tsv", "") or ""
            if not liked_tsv_src:
                candidate = os.path.join(os.path.dirname(os.path.abspath(args.manifest)), "liked.tsv")
                if os.path.isfile(candidate):
                    liked_tsv_src = candidate

            if dry_run:
                if liked_tsv_src:
                    print(f"[DRY-RUN] Would copy liked.tsv baseline ({liked_tsv_src}) to {LIKED_TSV_REL_ON_IPOD}", flush=True)
                print("[DRY-RUN] Complete. No files were modified.", flush=True)
                return

            # 5. Write iTunesDB; publish Likes baselines only after verification.
            if likes_host is not None:
                playcounts.atomic_json(likes_host.with_suffix('.pending.json'), {'backup': bk_dir})
            if generated_result is not None:
                playcounts.atomic_json((Path(mount) / generated_playlists.STATE_REL).with_suffix('.pending.json'), {'backup': bk_dir})
            w_err = ctypes.POINTER(GError)()
            ok = libgpod.itdb_write(db, ctypes.byref(w_err))
            if not ok:
                err_text = gerr_msg(w_err)
                if bk_dir:
                    restore_itunes_backup(mount, bk_dir)
                raise SystemExit(f"itdb_write failed (restored backup): {err_text}")
            print(
                f"itdb_write SUCCESS: tracks={libgpod.itdb_tracks_number(db)}, "
                f"playlists={libgpod.itdb_playlists_number(db)}",
                flush=True,
            )
            generated_playlists.patch_folders(mount, generated_fields if generated_result is not None else preserved_folder_fields, device)
            if generated_result is not None:
                playcounts.atomic_json(Path(mount) / generated_playlists.STATE_REL, generated_result)
            if play_device is not None:
                for row in snapshot_device_tracks(libgpod, db).values():
                    key = playcounts.identity({}, row['dbid']) if row['dbid'] else None
                    if key in applied_plays:
                        next_plays[key] = applied_plays[key]
                for item in tracks:
                    for ptr in find_ptrs(item):
                        dbid = int(ctypes.c_uint64.from_address(ptr + OFF_DBID).value)
                        key = playcounts.identity(item, dbid)
                        if "play_count" in item or key in applied_plays:
                            next_plays[key] = item.get("play_count", applied_plays.get(key, 0))
            dst_keys = save_track_keys(mount, tracks, find_ptr)
            print(f"Saved track key map to {dst_keys}", flush=True)
    except BaseException:
        if bk_dir and (play_transaction_started or generated_result is not None):
            restore_itunes_backup(mount, bk_dir)
        raise
    finally:
        libgpod.itdb_free(db)
        shutil.rmtree(art_tmp_dir, ignore_errors=True)

    host_sync()

    v_err = ctypes.POINTER(GError)()
    db2 = libgpod.itdb_parse(mount.encode(), ctypes.byref(v_err))
    if not db2:
        err_text = gerr_msg(v_err)
        if bk_dir:
            restore_itunes_backup(mount, bk_dir)
        raise SystemExit(f"Verification re-parse failed (restored backup): {err_text}")
    try:
        nt2 = int(libgpod.itdb_tracks_number(db2))
        npl2 = int(libgpod.itdb_playlists_number(db2))
        print(
            f"VERIFIED re-parse OK: tracks={nt2}, playlists={npl2}",
            flush=True,
        )

        generated_after_ids = {int(pid) for pid in generated_result['owned']} if generated_result else generated_before_ids
        after_snap = (snapshot_device_tracks(libgpod, db2, generated_after_ids) if generated_after_ids else snapshot_device_tracks(libgpod, db2))
        user_after = generated_playlists.playlists(libgpod, db2, generated_after_ids)
        allowed_names = {'VGM'} if vgm_changed else set()
        if loved_removed:
            allowed_names.add('Loved')
        allowed_names.update(v[0] for v in user_playlists_before.values() if is_otg_playlist_name(v[0]))
        pruned_dbids = {before_snap[i]['dbid'] for i in pruned_ids}
        expected_user = {pid: value[:-1] + (tuple(k for k in value[-1] if k not in pruned_dbids),)
                         for pid, value in user_playlists_before.items() if value[0] not in allowed_names}
        actual_user = {pid:value for pid,value in user_after.items() if value[0] not in allowed_names}
        changed_user_ids = {pid for pid,v in user_playlists_before.items() if v[0] in allowed_names}
        user_metadata_after = generated_playlists.user_metadata(Path(itdb_file).read_bytes(), generated_after_ids)
        metadata_before = {k:v for k,v in user_metadata_before.items() if k[1] not in changed_user_ids}
        metadata_after = {k:v for k,v in user_metadata_after.items()
                          if k[1] not in changed_user_ids and k[1] in {pid for _,pid in metadata_before}}
        if expected_user != actual_user or metadata_before != metadata_after:
            if bk_dir:
                restore_itunes_backup(mount, bk_dir)
            raise SystemExit('User playlist preservation FAILED (restored backup)')
        if generated_result:
            actual_generated = generated_playlists.playlists(libgpod, db2)
            if any(pid not in actual_generated or actual_generated[pid][-1] != members
                   for pid,members in generated_expected.items()):
                if bk_dir:
                    restore_itunes_backup(mount, bk_dir)
                raise SystemExit('Generated playlist re-parse verification FAILED (restored backup)')
        strict_preserve = replace_only or (
            added_cnt == 0
            and not pruned_ids
            and not allowed_rating_changes
            and not otg_ptrs
            and not loved_removed
            and not vgm_changed
        )
        audit_errs = verify_preservation_audit(
            before_snap,
            after_snap,
            strict_all=strict_preserve,
            allowed_rating_changes=allowed_rating_changes,
            pruned_ids=pruned_ids,
            expected_plays=expected_plays,
        )
        if audit_errs:
            if bk_dir:
                restore_itunes_backup(mount, bk_dir)
            raise SystemExit(
                f"Likes/ratings/play-count preservation audit FAILED (restored backup): "
                f"{'; '.join(audit_errs[:5])}"
            )
        liked_after = sum(1 for r in after_snap.values() if r["liked"])
        plays_after = sum(r["playcount"] for r in after_snap.values())
        print(
            f"VERIFIED Likes/ratings/play-count audit OK: liked={liked_after}, total_plays={plays_after}",
            flush=True,
        )

        bad_sr_after: list[str] = []
        for r in after_snap.values():
            sr_val = int(r["samplerate"])
            if (replace_only and sr_val != TARGET_SAMPLE_RATE) or (sr_val > 0 and sr_val != TARGET_SAMPLE_RATE):
                bad_sr_after.append(f"{r['artist']} - {r['album']} - {r['title']} (db_sr={sr_val})")
        for rep in replacement_plan:
            rep_fs = ipod_path_to_fs(mount, rep["new_ipod_path"])
            f_sr = read_audio_sample_rate(rep_fs) if rep_fs else None
            if rep["lossless"] and rep_fs and probe_audio_stream(rep_fs)[1].lower().startswith("alac"):
                bad_sr_after.append(f"{rep['artist']} - {rep['album']} - {rep['title']} (still lossless)")
            if f_sr is not None and f_sr != TARGET_SAMPLE_RATE:
                bad_sr_after.append(f"{rep['artist']} - {rep['album']} - {rep['title']} (file_sr={f_sr})")
        if bad_sr_after:
            if bk_dir:
                restore_itunes_backup(mount, bk_dir)
            raise SystemExit(
                f"Sample-rate audit FAILED (restored backup): {len(bad_sr_after)} track(s) != "
                f"{TARGET_SAMPLE_RATE} Hz ({'; '.join(bad_sr_after[:5])})"
            )
        if replace_only or replacement_plan or any(r["samplerate"] > 0 for r in after_snap.values()):
            print(f"VERIFIED sample-rate audit OK: non_44100=0/{nt2}", flush=True)

        if args.artwork:
            missing_art_after: list[str] = []
            c2 = ctypes.POINTER(GList).from_address(db2)
            while c2:
                p2 = c2.contents.data
                if p2 and not track_has_artwork(p2):
                    tr2 = ctypes.cast(p2, ctypes.POINTER(Itdb_Track)).contents
                    missing_art_after.append(f"{cstr(tr2.artist)} - {cstr(tr2.album)} - {cstr(tr2.title)}")
                c2 = c2.contents.next
            print(
                f"VERIFIED artwork coverage: {nt2 - len(missing_art_after)}/{nt2} "
                f"(missing={len(missing_art_after)})",
                flush=True,
            )
            if missing_art_after:
                sample = "; ".join(missing_art_after[:5])
                if bk_dir:
                    restore_itunes_backup(mount, bk_dir)
                raise SystemExit(
                    f"Art coverage gate FAILED: {len(missing_art_after)} track(s) on iPod have no artwork entry ({sample})."
                )
        if args.artwork and device == 'video':
            link_errors = video_artwork_mismatches(mount)
            print(f"VERIFIED artwork link mismatches: {len(link_errors)}", flush=True)
            if link_errors:
                if bk_dir:
                    restore_itunes_backup(mount, bk_dir)
                raise SystemExit(f"Artwork link audit FAILED (restored backup): {len(link_errors)}")
    finally:
        libgpod.itdb_free(db2)

    if not replace_only and (liked_tsv_src or likes_host is not None):
        try:
            if liked_tsv_src:
                rows = liked._parse(Path(liked_tsv_src).read_bytes())
                dst_tsv = copy_liked_tsv_to_ipod(liked_tsv_src, mount)
            else:
                rows = [_pull_likes._track_from_manifest_item(it) for it in tracks if track_manifest_liked(it, schema_ver)]
                dst_tsv = str(Path(mount) / LIKED_TSV_REL_ON_IPOD)
                _pull_likes.write_liked_tsv_atomic(rows, dst_tsv)
            likes_baseline.save(likes_host, rows)
            print(f'Copied liked.tsv baseline to {dst_tsv} and host state', flush=True)
        except BaseException:
            if bk_dir:
                restore_itunes_backup(mount, bk_dir)
            raise

    if play_device is not None:
        payload = {'schema_version': 1, 'applied': next_plays}
        try:
            playcounts.atomic_json(play_device, payload)
            playcounts.atomic_json(play_host, payload)
            for path in (play_device, play_host):
                path.with_suffix(".pending.json").unlink(missing_ok=True)
        except BaseException:
            if bk_dir:
                restore_itunes_backup(mount, bk_dir)
            raise

    if likes_host is not None:
        likes_host.with_suffix('.pending.json').unlink(missing_ok=True)
    if generated_result is not None:
        (Path(mount) / generated_playlists.STATE_REL).with_suffix('.pending.json').unlink(missing_ok=True)


def run_sample_rate_audit_cli(args: argparse.Namespace) -> None:
    """Strictly read-only CLI check: 0 tracks != 44100 Hz on device and/or manifest."""
    failed = False
    if args.manifest:
        m_res = audit_manifest_sample_rates(args.manifest, cache_dir=args.cache_dir or "")
        status = "PASS" if m_res["ok"] else "FAIL"
        print(
            f"[AUDIT] Manifest ({args.manifest}): total={m_res['total_tracks']}, "
            f"non_44100={m_res['non_44100_count']} [{status}]",
            flush=True,
        )
        for v in m_res["violations"][:20]:
            print(
                f"[AUDIT]   [manifest/{v['reason']}] {v['artist']} - {v['album']} - {v['title']} "
                f"({v['cache_rel']}: {v['sample_rate']} Hz)",
                flush=True,
            )
        if not m_res["ok"]:
            failed = True

    if args.mount:
        d_res = audit_device_sample_rates(os.path.abspath(args.mount), verify_files=True)
        status = "PASS" if d_res["ok"] else "FAIL"
        print(
            f"[AUDIT] Device ({args.mount}): total={d_res['total_tracks']}, "
            f"non_44100={d_res['non_44100_count']} [{status}]",
            flush=True,
        )
        for v in d_res["violations"][:20]:
            print(
                f"[AUDIT]   [device] {v['artist']} - {v['album']} - {v['title']} "
                f"({v['ipod_path']}: db={v['db_samplerate']} Hz, file={v['file_samplerate']} Hz)",
                flush=True,
            )
        if not d_res["ok"]:
            failed = True

    if failed:
        raise SystemExit(1)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Local headless iPod sync using pre-built cache and manifest."
    )
    ap.add_argument("--mount", default="", help="Path to mounted iPod (or test copy root)")
    ap.add_argument("--db-backend", choices=("pygpod", "libgpod"),
                    help="Database library (default pygpod; libgpod is the legacy Linux one)")
    ap.add_argument(
        "--device",
        choices=("auto", *DEVICE_PROFILES),
        default="auto",
        help="Target iPod profile for per-device MP3 pregap ('video' adds Xing/Info frame_samples; 'mini'/'classic' use raw enc_delay)",
    )
    ap.add_argument("--manifest", default=DEFAULT_MANIFEST, help="Path to manifest.json (schema_version 1 or 2)")
    ap.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR, help="Path to local 256k AAC/MP3 audio cache")
    ap.add_argument(
        "--staging-dir",
        default="",
        help="Optional overlay directory of staged 44.1 kHz .m4a files searched before --cache-dir",
    )
    ap.add_argument("--backup-dir", default=DEFAULT_BACKUP_DIR, help="Directory for SHA-checked pre-write iTunes/artwork backups")
    ap.add_argument("--refresh-artwork", action="store_true", help="Regenerate existing art too; requires --artwork-only and a source for every device track")
    ap.add_argument("--artwork-only", action="store_true", help="Only backfill existing Video/Classic artwork; refuses prune/add and other edits")
    ap.add_argument("--artwork", action="store_true", help="Attach cover art thumbnails (Video 5G/5.5G, Classic 7G only)")
    ap.add_argument("--init-model", default="", help="Model string for itdb_init_ipod if iTunesDB is absent (e.g. MA448)")
    ap.add_argument("--ipod-name", default="iPod", help="iPod name when initializing a fresh iTunesDB")
    ap.add_argument("--no-genre-update", action="store_true", help="Skip updating genre on existing tracks")
    ap.add_argument("--no-soundcheck", action="store_true", help="Skip setting/updating Sound Check values")
    ap.add_argument(
        "--liked-tsv",
        default="",
        help="Path to liked.tsv to copy onto the iPod as iPod_Control/Snappy/liked.tsv (defaults to <manifest-dir>/liked.tsv if present)",
    )
    ap.add_argument(
        "--likes-inbox",
        default=DEFAULT_LIKES_INBOX,
        help="Directory for pre-write pull_likes inbox JSON files (pass '' to disable)",
    )
    ap.add_argument(
        "--clear-device-only-likes",
        action="store_true",
        help="Reset device-only 5-star Likes (rating==100) to 0 for tracks not liked in manifest",
    )
    ap.add_argument(
        "--preserve-device-rating",
        action="append",
        default=[],
        help="Repeatable cache_rel/master_rel whose on-device rating must be left unchanged (conflict)",
    )
    ap.add_argument(
        "--remove-loved-playlist",
        action="store_true",
        help="Back up and remove an existing 'Loved' playlist from iTunesDB",
    )
    ap.add_argument(
        "--prune",
        action="store_true",
        help="Remove unlisted tracks and same-entry duplicates (moves files to iPod_Control/Snappy/pruned/<date>/; refuses >1%% unless exact --expect-prune + --expect-prune-albumartist match)",
    )
    ap.add_argument(
        "--expect-prune",
        type=int,
        default=None,
        help="Authorize pruning >1%% ONLY when the prune set is exactly N tracks (must be paired with --expect-prune-albumartist)",
    )
    ap.add_argument(
        "--expect-prune-albumartist",
        default="",
        help="Require every pruned track to have this exact albumartist (must be paired with --expect-prune)",
    )
    ap.add_argument(
        "--replace-only",
        action="store_true",
        help="In-place 44.1 kHz audio replacement mode only (preserves dbid, Likes/ratings, play counts, and playlists)",
    )
    ap.add_argument(
        "--audit-sample-rates",
        action="store_true",
        help="Read-only check that 0 tracks have sample_rate != 44100 on device and/or manifest",
    )
    ap.add_argument("--playcount-state-dir", default="local/play-counts", help="Durable per-device host play history state")
    ap.add_argument('--likes-baseline', default='', help='Bootstrap liked.tsv used only when device and host baselines are absent')
    ap.add_argument('--likes-baseline-dir', default=None, help='Per-hardware host Likes baseline directory')
    ap.add_argument('--expect-host-like-additions', type=int, help='Require exact host Like addition count for a real write')
    ap.add_argument("--expect-playcount-tracks", type=int, help="Require this exact number of changed play count/time tracks")
    ap.add_argument("--dry-run", action="store_true", help="Read-only preview; do not write to mount or backup dir")
    ap.add_argument("--no-generated-playlists", action="store_true", help="Skip generated playlist updates (preserve existing lists and state)")
    ap.add_argument("--playlist-date", help="UTC YYYY-MM-DD for deterministic generated playlist rotation (default: sync date)")
    args = ap.parse_args()
    if args.db_backend:
        os.environ["SNAPPY_DB_BACKEND"] = args.db_backend
    if args.audit_sample_rates:
        run_sample_rate_audit_cli(args)
        return
    if not args.mount:
        ap.error("--mount is required unless --audit-sample-rates is passed")
    sync_ipod(args)


if __name__ == "__main__":
    main()
