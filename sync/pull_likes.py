#!/usr/bin/env python3
"""
Read-only pre-sync "Pull Likes" tool for local iPod sync (DATA_CONTRACT.md §5.4).

Parses a mounted iPod's iTunesDB together with iPod_Control/iTunes/Play Counts
(via libgpod.so.4, which merges Play Counts ratings and play counts on
itdb_parse()), compares on-device Likes (rating == 100; anything else including
1-4 stars is not Liked) against the iPod's last-synced baseline
(iPod_Control/Snappy/liked.tsv, falling back to manifest.json if absent), and
prints a summary plus optional JSON/CSV reports.

Optionally performs a 3-way merge into the master liked.tsv (--master-liked-tsv),
printing a dry-run diff by default (--apply writes atomically with .bak).
Device edits win only when the master has not changed since the last sync;
conflicts are reported without modifying either side.

Strictly read-only on the iPod mount.

Usage:
  python3 pull_likes.py --mount local/mount
  python3 pull_likes.py --mount local/mount --master-liked-tsv local/liked.tsv
  python3 pull_likes.py --mount local/mount --master-liked-tsv local/liked.tsv --apply
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import datetime
import json
import os
import re
from pathlib import Path

import liked
import likes_baseline
import sync_ipod

SCHEMA_VERSION = 2
LIKED_TSV_HEADER = liked.HEADER
DEFAULT_LIKES_INBOX = "local/likes_inbox"

CSV_FIELDS = [
    "action",
    "cache_rel",
    "master_rel",
    "artist",
    "albumartist",
    "album",
    "title",
    "disc_nr",
    "track_nr",
    "base_liked",
    "device_liked",
    "device_rating",
    "playcount",
    "ipod_path",
]


# --------------------------------------------------------------------------- liked.tsv I/O (delegated to liked.py)

def parse_liked_tsv(text: str) -> list[liked.Track]:
    """Parse a #liked v1 TSV string using liked.py (single source of truth for format)."""
    return liked._parse(text.encode("utf-8"))


def load_liked_tsv(path: str) -> list[liked.Track]:
    return liked._parse(Path(path).read_bytes())


def dump_liked_tsv(tracks: list[liked.Track]) -> str:
    """Serialize liked.Track rows using liked.py's canonical renderer."""
    return liked._render(tracks).decode("utf-8")


def write_liked_tsv_atomic(tracks: list[liked.Track], path: str) -> None:
    """Atomically write liked.tsv (locked, fsync'd, with .bak) via liked.py."""
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.name == liked.FILENAME:
        liked.write_likes(target.parent, tracks)
    else:
        before = target.read_bytes() if target.exists() else None
        after = liked._render(tracks)
        if before != after:
            if before is not None:
                liked._atomic_write(target.with_name(target.name + ".bak"), before)
            liked._atomic_write(target, after)


def _tag_key(artist: str, album: str, disc: int, track: int, title: str) -> tuple[str, str, int, int, str]:
    return (sync_ipod.norm(artist), sync_ipod.norm(album), int(disc or 0), int(track or 0), sync_ipod.norm(title))


def build_liked_tsv_index(rows: list[liked.Track]) -> dict:
    by_path: dict[str, liked.Track] = {}
    by_audio_id: dict[str, liked.Track] = {}
    by_tags: dict[tuple, liked.Track] = {}
    for r in rows:
        by_path[r.relpath] = r
        if r.audio_id:
            by_audio_id[r.audio_id] = r
        tk = _tag_key(r.artist, r.album, r.disc, r.track, r.title)
        by_tags[tk] = r
    return {"by_path": by_path, "by_audio_id": by_audio_id, "by_tags": by_tags}


def match_liked_tsv_row(item: dict, idx: dict) -> tuple[liked.Track | None, str]:
    """Match a manifest track against a liked.tsv index: relpath -> audio_id -> tags."""
    rel = liked.norm_path(item.get("master_rel") or item["cache_rel"])
    row = idx["by_path"].get(rel)
    if row is not None:
        return row, "path"
    aid = item.get("audio_id", "")
    if aid:
        row = idx["by_audio_id"].get(aid)
        if row is not None:
            return row, "audio_id"
    tk = _tag_key(
        item["artist"],
        item["album"],
        int(item.get("disc_nr") or 0),
        int(item.get("track_nr") or 0),
        item["title"],
    )
    row = idx["by_tags"].get(tk)
    if row is not None:
        return row, "tags"
    return None, "none"


def _track_from_manifest_item(item: dict) -> liked.Track:
    return liked.Track(
        relpath=liked.norm_path(item.get("master_rel") or item["cache_rel"]),
        artist=re.sub(r"[\t\r\n\0]+", " ", item.get("artist", "")).strip(),
        album=re.sub(r"[\t\r\n\0]+", " ", item.get("album", "")).strip(),
        disc=int(item.get("disc_nr") or 0),
        track=int(item.get("track_nr") or 0),
        title=re.sub(r"[\t\r\n\0]+", " ", item.get("title", "")).strip(),
        audio_id=re.sub(r"[\t\r\n\0]+", " ", item.get("audio_id", "")).strip(),
    )


# --------------------------------------------------------------------------- device reading & diff

def _device_label(mount: str) -> str:
    base = os.path.basename(os.path.normpath(mount)) or "ipod"
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base)


def _read_device_tracks(mount: str) -> tuple[list[dict], bool]:
    """Parse iTunesDB (+ Play Counts) read-only via libgpod and return track records."""
    itunes_dir = os.path.join(mount, "iPod_Control", "iTunes")
    itdb_file = os.path.join(itunes_dir, "iTunesDB")
    if not os.path.isfile(itdb_file):
        raise SystemExit(f"No iTunesDB found at {itdb_file}")

    play_counts_present = os.path.isfile(os.path.join(itunes_dir, "Play Counts"))
    libgpod, _ = sync_ipod.load_libgpod()

    err = ctypes.POINTER(sync_ipod.GError)()
    db = libgpod.itdb_parse(mount.encode("utf-8"), ctypes.byref(err))
    if not db:
        raise SystemExit(f"itdb_parse failed: {sync_ipod.gerr_msg(err)}")

    try:
        records: list[dict] = []
        cur = ctypes.POINTER(sync_ipod.GList).from_address(db)
        while cur:
            ptr = cur.contents.data
            t = ctypes.cast(ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
            records.append({
                "ptr": ptr,
                "title": sync_ipod.cstr(t.title),
                "artist": sync_ipod.cstr(t.artist),
                "album": sync_ipod.cstr(t.album),
                "albumartist": sync_ipod.cstr(t.albumartist),
                "disc_nr": int(t.cd_nr or 1),
                "track_nr": int(t.track_nr or 0),
                "rating": int(t.rating),
                "playcount": int(t.playcount),
                "ipod_path": sync_ipod.cstr(t.ipod_path),
            })
            cur = cur.contents.next
        return records, play_counts_present
    finally:
        libgpod.itdb_free(db)


def diff_likes(
    device_tracks: list[dict],
    manifest: dict,
    *,
    mount: str,
    play_counts_present: bool,
    baseline_liked_rows: list[dict] | None = None,
) -> dict:
    """Compare on-device Likes (rating == 100 only) against last-synced baseline (liked.tsv or manifest)."""
    schema_ver = int(manifest.get("schema_version", 1))
    manifest_tracks: list[dict] = manifest["tracks"]
    base_idx = build_liked_tsv_index(baseline_liked_rows) if baseline_liked_rows is not None else None
    baseline_source = "ipod_liked_tsv" if base_idx is not None else "manifest"

    by_exact: dict[tuple, list[dict]] = {}
    by_k3: dict[tuple, list[dict]] = {}
    by_k1: dict[tuple, list[dict]] = {}

    for rec in device_tracks:
        alb, tit, art, aa = rec["album"], rec["title"], rec["artist"], rec["albumartist"]
        cd, tr = rec["disc_nr"], rec["track_nr"]
        by_exact.setdefault(sync_ipod.exact_key(alb, tit, cd, tr), []).append(rec)
        by_k3.setdefault((sync_ipod.norm(alb), sync_ipod.norm(tit), int(cd or 1), int(tr or 0)), []).append(rec)
        by_k1.setdefault((sync_ipod.norm(aa or art), sync_ipod.norm(alb), sync_ipod.norm(tit)), []).append(rec)

    def find_matches(item: dict) -> list[dict]:
        m = by_exact.get(sync_ipod.exact_key(item["album"], item["title"], item["disc_nr"], item["track_nr"]))
        if m:
            return m
        m = by_k3.get((
            sync_ipod.norm(item["album"]),
            sync_ipod.norm(item["title"]),
            int(item["disc_nr"] or 1),
            int(item["track_nr"] or 0),
        ))
        if m:
            return m
        m = by_k1.get((
            sync_ipod.norm(item["albumartist"] or item["artist"]),
            sync_ipod.norm(item["album"]),
            sync_ipod.norm(item["title"]),
        ))
        return m or []

    matched_device_ptrs: set[int] = set()
    matched_manifest_cnt = 0
    unmatched_manifest_cnt = 0
    baseline_liked_total = 0

    added_likes: list[dict] = []
    removed_likes: list[dict] = []
    device_state_by_rel: dict[str, tuple[bool, bool, dict]] = {}  # rel -> (base_liked, device_liked, item)

    for item in manifest_tracks:
        if base_idx is not None:
            matched_row, _ = match_liked_tsv_row(item, base_idx)
            base_liked = matched_row is not None
        else:
            base_liked = sync_ipod.track_manifest_liked(item, schema_ver)

        if base_liked:
            baseline_liked_total += 1

        matches = find_matches(item)
        if not matches:
            unmatched_manifest_cnt += 1
            continue

        matched_manifest_cnt += 1
        for rec in matches:
            matched_device_ptrs.add(rec["ptr"])

        # On-device rule: rating == 100 is Liked; anything else (0, 20, 40, 60, 80) is not Liked.
        device_liked = any(int(rec["rating"]) == 100 for rec in matches)
        best_rating = max(int(rec["rating"]) for rec in matches)
        total_playcount = sum(int(rec.get("playcount", 0)) for rec in matches)
        rep = max(matches, key=lambda r: (int(r["rating"]) == 100, int(r["rating"]), int(r.get("playcount", 0))))

        rel = sync_ipod.nfc(item.get("master_rel") or item["cache_rel"])
        device_state_by_rel[rel] = (base_liked, device_liked, item)

        if not base_liked and device_liked:
            added_likes.append({
                "action": "like",
                "cache_rel": item["cache_rel"],
                "master_rel": item.get("master_rel", ""),
                "audio_id": item.get("audio_id", ""),
                "artist": item["artist"],
                "albumartist": item.get("albumartist", ""),
                "album": item["album"],
                "title": item["title"],
                "disc_nr": int(item.get("disc_nr") or 1),
                "track_nr": int(item.get("track_nr") or 0),
                "base_liked": False,
                "device_liked": True,
                "device_rating": best_rating,
                "playcount": total_playcount,
                "ipod_path": rep["ipod_path"],
            })
        elif base_liked and not device_liked:
            removed_likes.append({
                "action": "unlike",
                "cache_rel": item["cache_rel"],
                "master_rel": item.get("master_rel", ""),
                "audio_id": item.get("audio_id", ""),
                "artist": item["artist"],
                "albumartist": item.get("albumartist", ""),
                "album": item["album"],
                "title": item["title"],
                "disc_nr": int(item.get("disc_nr") or 1),
                "track_nr": int(item.get("track_nr") or 0),
                "base_liked": True,
                "device_liked": False,
                "device_rating": best_rating,
                "playcount": total_playcount,
                "ipod_path": rep["ipod_path"],
            })

    unmatched_device_liked: list[dict] = []
    device_liked_total = 0
    for rec in device_tracks:
        if int(rec["rating"]) == 100:
            device_liked_total += 1
            if rec["ptr"] not in matched_device_ptrs:
                unmatched_device_liked.append({
                    "action": "unmatched_like",
                    "cache_rel": "",
                    "master_rel": "",
                    "artist": rec["artist"],
                    "albumartist": rec["albumartist"],
                    "album": rec["album"],
                    "title": rec["title"],
                    "disc_nr": rec["disc_nr"],
                    "track_nr": rec["track_nr"],
                    "base_liked": False,
                    "device_liked": True,
                    "device_rating": int(rec["rating"]),
                    "playcount": int(rec.get("playcount", 0)),
                    "ipod_path": rec["ipod_path"],
                })

    sort_key = lambda r: (r["artist"].casefold(), r["album"].casefold(), r["disc_nr"], r["track_nr"], r["title"].casefold())
    added_likes.sort(key=sort_key)
    removed_likes.sort(key=sort_key)
    unmatched_device_liked.sort(key=sort_key)

    now_iso = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso,
        "mount": os.path.abspath(mount),
        "device_label": _device_label(mount),
        "baseline_source": baseline_source,
        "manifest_schema_version": schema_ver,
        "manifest_generated_at": manifest.get("generated_at", ""),
        "play_counts_present": play_counts_present,
        "summary": {
            "device_tracks": len(device_tracks),
            "manifest_tracks": len(manifest_tracks),
            "matched_manifest_tracks": matched_manifest_cnt,
            "unmatched_manifest_tracks": unmatched_manifest_cnt,
            "device_liked_total": device_liked_total,
            "baseline_liked_total": baseline_liked_total,
            "added_likes": len(added_likes),
            "removed_likes": len(removed_likes),
            "unmatched_device_liked": len(unmatched_device_liked),
        },
        "added_likes": added_likes,
        "removed_likes": removed_likes,
        "unmatched_device_liked": unmatched_device_liked,
        "_device_state_by_rel": device_state_by_rel,
    }


def merge_liked_3way(
    device_state_by_rel: dict[str, tuple[bool, bool, dict]],
    master_rows: list[liked.Track],
) -> tuple[list[liked.Track], list[dict], list[dict], list[str]]:
    """3-way merge of device Liked edits into master liked.tsv rows (liked.Track).

    Returns (merged_rows, applied_changes, conflicts, path_rewrite_warnings).
    - Match order in master_rows: relpath -> audio_id -> tags (rewriting relpath on non-path match).
    - Device edit wins only when master == base; true conflicts leave master unchanged.
    """
    from dataclasses import replace

    master_idx = build_liked_tsv_index(master_rows)
    merged_by_rel: dict[str, liked.Track] = {r.relpath: r for r in master_rows}

    applied: list[dict] = []
    conflicts: list[dict] = []
    warnings: list[str] = []

    for rel in sorted(device_state_by_rel):
        base_liked, dev_liked, item = device_state_by_rel[rel]
        m_row, match_kind = match_liked_tsv_row(item, master_idx)
        master_liked = m_row is not None

        if m_row is not None and match_kind != "path":
            old_rel = m_row.relpath
            warnings.append(f"Matched master liked.tsv by {match_kind}: rewriting relpath {old_rel!r} -> {rel!r}")
            merged_by_rel.pop(old_rel, None)
            merged_by_rel[rel] = replace(m_row, relpath=rel)

        if dev_liked == base_liked:
            continue  # no device edit -> keep master
        if master_liked == dev_liked:
            continue  # both sides converged
        if master_liked == base_liked:
            # Device edited, master unchanged -> device wins
            applied.append({
                "relpath": rel,
                "action": "like" if dev_liked else "unlike",
                "base_liked": base_liked,
                "device_liked": dev_liked,
                "master_liked": master_liked,
            })
            if dev_liked:
                merged_by_rel[rel] = _track_from_manifest_item(item)
            else:
                merged_by_rel.pop(rel, None)
        else:
            # Both sides changed differently -> conflict, change neither
            conflicts.append({
                "relpath": rel,
                "base_liked": base_liked,
                "device_liked": dev_liked,
                "master_liked": master_liked,
            })

    merged_rows = sorted(merged_by_rel.values(), key=lambda x: x.relpath)
    return merged_rows, applied, conflicts, warnings


def write_json_report(report: dict, path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    clean = {k: v for k, v in report.items() if not k.startswith("_")}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(clean, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _write_json_atomic(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path
    if target.exists():
        stem, suffix = target.stem, target.suffix
        n = 1
        while target.exists():
            target = path.with_name(f"{stem}_{n}{suffix}")
            n += 1
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    return target


def _existing_inbox_keys(inbox_dir: Path) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Return (added_keys, removed_keys) of (device, NFC relpath) already present in inbox_dir."""
    added_keys: set[tuple[str, str]] = set()
    removed_keys: set[tuple[str, str]] = set()
    if not inbox_dir.is_dir():
        return added_keys, removed_keys
    for p in sorted(inbox_dir.glob("*.json")):
        if p.name.startswith("."):
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        is_unlikes = p.name.endswith("_unlikes.json")
        if is_unlikes:
            recs = doc.get("removed_likes", []) if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
            for r in recs:
                if isinstance(r, dict) and r.get("relpath"):
                    removed_keys.add((str(r.get("device") or ""), sync_ipod.nfc(str(r["relpath"]))))
        else:
            recs = doc.get("added_likes", []) if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
            for r in recs:
                if isinstance(r, dict) and r.get("relpath"):
                    added_keys.add((str(r.get("device") or ""), sync_ipod.nfc(str(r["relpath"]))))
    return added_keys, removed_keys


def write_likes_inbox(
    report: dict,
    inbox_dir: str,
    *,
    device_name: str = "",
    dry_run: bool = False,
    now_utc: datetime.datetime | None = None,
) -> dict:
    """Write deduplicated added Likes and unconfirmed Unlikes from a pull_likes report to likes_inbox/.

    Added Likes -> <inbox_dir>/<device>_<YYYYMMDDTHHMMSSZ>.json (auto-merged by master).
    Removed Likes -> <inbox_dir>/<device>_<YYYYMMDDTHHMMSSZ>_unlikes.json (needs_user_confirmation=True).
    """
    dev = re.sub(r"[^A-Za-z0-9._-]+", "_", (device_name or report.get("device_label") or "ipod").strip()).lower()
    dt = now_utc or datetime.datetime.now(datetime.timezone.utc)
    ts_file = dt.strftime("%Y%m%dT%H%M%SZ")
    first_seen = dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    inbox_path = Path(inbox_dir)
    existing_added, existing_removed = _existing_inbox_keys(inbox_path)

    new_added: list[dict] = []
    added_dup = 0
    seen_added_now: set[tuple[str, str]] = set()
    for r in report.get("added_likes", []):
        rel = sync_ipod.nfc(r.get("master_rel") or r.get("cache_rel") or "")
        key = (dev, rel)
        if key in existing_added or key in seen_added_now:
            added_dup += 1
            continue
        seen_added_now.add(key)
        new_added.append({
            "relpath": rel,
            "artist": r.get("artist", ""),
            "album": r.get("album", ""),
            "title": r.get("title", ""),
            "audio_id": r.get("audio_id", ""),
            "device": dev,
            "first_seen": first_seen,
        })

    new_removed: list[dict] = []
    removed_dup = 0
    seen_removed_now: set[tuple[str, str]] = set()
    for r in report.get("removed_likes", []):
        rel = sync_ipod.nfc(r.get("master_rel") or r.get("cache_rel") or "")
        key = (dev, rel)
        if key in existing_removed or key in seen_removed_now:
            removed_dup += 1
            continue
        seen_removed_now.add(key)
        new_removed.append({
            "relpath": rel,
            "artist": r.get("artist", ""),
            "album": r.get("album", ""),
            "title": r.get("title", ""),
            "audio_id": r.get("audio_id", ""),
            "device": dev,
            "device_rating": int(r.get("device_rating", 0)),
            "first_seen": first_seen,
            "needs_user_confirmation": True,
        })

    added_path: str | None = None
    removed_path: str | None = None
    if not dry_run:
        if new_added:
            p = _write_json_atomic(
                inbox_path / f"{dev}_{ts_file}.json",
                {
                    "schema_version": 1,
                    "device": dev,
                    "created_at": first_seen,
                    "added_likes": new_added,
                },
            )
            added_path = str(p)
        if new_removed:
            p = _write_json_atomic(
                inbox_path / f"{dev}_{ts_file}_unlikes.json",
                {
                    "schema_version": 1,
                    "device": dev,
                    "created_at": first_seen,
                    "needs_user_confirmation": True,
                    "removed_likes": new_removed,
                },
            )
            removed_path = str(p)

    return {
        "device": dev,
        "added_written": len(new_added),
        "added_skipped_dup": added_dup,
        "added_path": added_path,
        "removed_written": len(new_removed),
        "removed_skipped_dup": removed_dup,
        "removed_path": removed_path,
    }


def write_csv_report(report: dict, path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    rows = report["added_likes"] + report["removed_likes"] + report["unmatched_device_liked"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)


def print_summary(report: dict) -> None:
    s = report["summary"]
    print(
        f"[PULL-LIKES] {report['device_label']}: "
        f"device_tracks={s['device_tracks']}, matched_manifest={s['matched_manifest_tracks']}/{s['manifest_tracks']}, "
        f"baseline={report['baseline_source']}, "
        f"play_counts={'yes' if report['play_counts_present'] else 'no'}",
        flush=True,
    )
    print(
        f"[PULL-LIKES] Diff: added_likes={s['added_likes']}, removed_likes={s['removed_likes']}, "
        f"unmatched_device_liked={s['unmatched_device_liked']} "
        f"(device_liked={s['device_liked_total']}, baseline_liked={s['baseline_liked_total']})",
        flush=True,
    )
    if report["added_likes"]:
        print(f"[PULL-LIKES] New Likes on device ({len(report['added_likes'])}):", flush=True)
        for r in report["added_likes"]:
            print(f"  + {r['artist']} - {r['album']} - {r['title']} ({r['master_rel']})", flush=True)
    if report["removed_likes"]:
        print(f"[PULL-LIKES] Unliked on device ({len(report['removed_likes'])}):", flush=True)
        for r in report["removed_likes"]:
            print(f"  - {r['artist']} - {r['album']} - {r['title']} ({r['master_rel']})", flush=True)
    if report["unmatched_device_liked"]:
        print(f"[PULL-LIKES] Unmatched device Likes ({len(report['unmatched_device_liked'])}):", flush=True)
        for r in report["unmatched_device_liked"]:
            print(f"  ? {r['artist']} - {r['album']} - {r['title']}", flush=True)


def pull_likes(mount: str, manifest_path: str, *, baseline_rows=None, likes_baseline_file='', likes_baseline_dir=None) -> dict:
    manifest = sync_ipod.load_manifest(manifest_path)
    device_tracks, play_counts_present = _read_device_tracks(mount)
    if baseline_rows is None:
        baseline_rows, _, _ = likes_baseline.load(mount, likes_baseline_dir, likes_baseline_file)
    return diff_likes(
        device_tracks,
        manifest,
        mount=mount,
        play_counts_present=play_counts_present,
        baseline_liked_rows=baseline_rows,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Read-only pre-sync Pull Likes tool: diff iPod iTunesDB (+ Play Counts) Likes against last-synced liked.tsv baseline."
    )
    ap.add_argument("--mount", required=True, help="Path to mounted iPod (or offline DB copy root)")
    ap.add_argument("--manifest", default=sync_ipod.DEFAULT_MANIFEST, help="Path to manifest.json (schema_version 1 or 2)")
    ap.add_argument('--likes-baseline', default='', help='Bootstrap liked.tsv when device and host baselines are absent')
    ap.add_argument('--likes-baseline-dir', default=None)
    ap.add_argument("--master-liked-tsv", default="", help="Optional path to master liked.tsv for 3-way merge (dry-run unless --apply)")
    ap.add_argument("--apply", action="store_true", help="Write 3-way merged changes to --master-liked-tsv (atomic + .bak)")
    ap.add_argument("--out-json", default="", help="Optional path to write machine-readable JSON report")
    ap.add_argument("--out-csv", default="", help="Optional path to write flat CSV report")
    ap.add_argument("--quiet", action="store_true", help="Suppress stdout summary")
    args = ap.parse_args(argv)

    report = pull_likes(args.mount, args.manifest, likes_baseline_file=args.likes_baseline, likes_baseline_dir=args.likes_baseline_dir)
    if not args.quiet:
        print_summary(report)

    if args.master_liked_tsv:
        master_rows = load_liked_tsv(args.master_liked_tsv) if os.path.isfile(args.master_liked_tsv) else []
        merged_rows, applied, conflicts, warnings = merge_liked_3way(report["_device_state_by_rel"], master_rows)
        report["merge"] = {
            "master_liked_tsv": os.path.abspath(args.master_liked_tsv),
            "applied_mode": "apply" if args.apply else "dry_run",
            "changes": applied,
            "conflicts": conflicts,
            "warnings": warnings,
        }
        if not args.quiet:
            mode = "APPLY" if args.apply else "DRY-RUN"
            for w in warnings:
                print(f"[PULL-LIKES] WARN: {w}", flush=True)
            print(
                f"[PULL-LIKES] Merge ({mode}): changes={len(applied)}, conflicts={len(conflicts)}",
                flush=True,
            )
            for c in applied:
                sym = "+" if c["action"] == "like" else "-"
                print(f"  {sym} {c['relpath']}", flush=True)
            for cf in conflicts:
                print(
                    f"  ! CONFLICT {cf['relpath']} "
                    f"(base={cf['base_liked']}, device={cf['device_liked']}, master={cf['master_liked']}) — unchanged",
                    flush=True,
                )
        if args.apply and (applied or warnings):
            write_liked_tsv_atomic(merged_rows, args.master_liked_tsv)
            if not args.quiet:
                print(f"[PULL-LIKES] Updated {args.master_liked_tsv} (atomic + .bak)", flush=True)

    if args.out_json:
        write_json_report(report, args.out_json)
        if not args.quiet:
            print(f"[PULL-LIKES] Wrote JSON report: {args.out_json}", flush=True)
    if args.out_csv:
        write_csv_report(report, args.out_csv)
        if not args.quiet:
            print(f"[PULL-LIKES] Wrote CSV report: {args.out_csv}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
