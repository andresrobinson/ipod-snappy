"""Read and reconcile the Mac masters' Liked list.

Set MUSIC_MASTERS_ROOT to the library directory. Importing this module does not
read or write the library. Seed and mirror I/O are explicit caller operations.
"""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import cached_property
from pathlib import Path, PurePosixPath
from xml.etree.ElementTree import Element

FILENAME = "liked.tsv"
HEADER = "#liked v1"
STATE = "liked.state.json"


def masters_root() -> Path:
    value = os.environ.get("MUSIC_MASTERS_ROOT")
    if not value:
        raise ValueError("Set MUSIC_MASTERS_ROOT to the masters directory")
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Masters directory does not exist: {root}")
    return root


def norm_path(value: str) -> str:
    path = PurePosixPath(unicodedata.normalize("NFC", value))
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError(f"Expected a relative master path, got {value!r}")
    return path.as_posix()


@dataclass(frozen=True)
class Track:
    relpath: str
    artist: str
    album: str
    disc: int
    track: int
    title: str
    audio_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "relpath", norm_path(self.relpath))
        if any(type(n) is not int or n < 0 for n in (self.disc, self.track)):
            raise ValueError("Disc and track must be nonnegative integers")

    @property
    def tag_key(self) -> tuple:
        artist, album, title = (unicodedata.normalize("NFC", text)
                                for text in (self.artist, self.album, self.title))
        return artist, album, self.disc, self.track, title

    def tsv_fields(self) -> tuple[str, ...]:
        fields = (self.relpath, self.artist, self.album, str(self.disc), str(self.track),
                  self.title, self.audio_id)
        if any(char in field for field in fields for char in "\t\r\n\0"):
            raise ValueError(f"Invalid tab, newline or NUL in Liked row for {self.relpath!r}")
        return fields


def audio_id(path: Path) -> str:
    """Use the retagger's exact sample hash, or its decoded stream hash for other containers."""
    from fingerprint import audio_fingerprint, decoded_audio_md5

    if path.suffix.casefold() == ".m4a":
        streams = audio_fingerprint(str(path))["tracks"]
        if len(streams) == 1 and "samples_sha256" in streams[0]:
            return "samples-sha256:" + streams[0]["samples_sha256"]
    decoded = decoded_audio_md5(str(path), ffmpeg=os.environ.get("MUSIC_FFMPEG", "ffmpeg"))
    if not re.fullmatch(r"MD5=[0-9a-f]{32}", decoded):
        raise ValueError(f"Cannot fingerprint {path}: {decoded}")
    return "decoded-md5:" + decoded[4:]


@dataclass(frozen=True)
class MatchNotice:
    source: str
    old_path: str
    new_path: str | None
    method: str


class Catalog:
    def __init__(self, entries: Iterable[tuple[Track, Path]]) -> None:
        self.tracks: dict[str, Track] = {}
        self.paths: dict[str, Path] = {}
        self.by_tags: dict[tuple, list[Track]] = defaultdict(list)
        self.ids: dict[str, str] = {}
        for track, path in entries:
            if track.relpath in self.tracks:
                raise ValueError(f"Duplicate normalized master path: {track.relpath}")
            self.tracks[track.relpath] = track
            self.paths[track.relpath] = path
            self.by_tags[track.tag_key].append(track)

    @classmethod
    def from_library(cls, root: Path, tracks: Iterable[dict]) -> Catalog:
        return cls(
            (Track(Path(t["path"]).relative_to(root).as_posix(), t["artist"], t["album"],
                   t["disc_nr"], t["track_nr"], t["title"]), Path(t["path"]))
            for t in tracks
        )

    def identify(self, track: Track) -> Track:
        key = track.relpath
        if key not in self.ids:
            self.ids[key] = track.audio_id or audio_id(self.paths[key])
        return replace(track, audio_id=self.ids[key])

    @cached_property
    def by_audio(self) -> dict[str, list[Track]]:
        tracks = defaultdict(list)
        for track in self.tracks.values():
            current = self.identify(track)
            tracks[current.audio_id].append(current)
        return tracks

    def match(self, record: Track) -> tuple[Track | None, str]:
        if record.relpath in self.tracks:
            return self.tracks[record.relpath], "path"
        if record.audio_id:
            candidates = self.by_audio.get(record.audio_id, [])
            if len(candidates) > 1:
                same_tags = [t for t in candidates if t.tag_key == record.tag_key]
                if len(same_tags) == 1:
                    return same_tags[0], "audio_id and tags"
                return None, "ambiguous audio_id"
            if candidates:
                return candidates[0], "audio_id"
        candidates = self.by_tags.get(record.tag_key, [])
        if len(candidates) == 1:
            return candidates[0], "tags"
        return None, "ambiguous tags" if len(candidates) > 1 else "unmatched"


def _match(catalog: Catalog, track: Track, source: str, notices: list[MatchNotice]) -> Track | None:
    current, method = catalog.match(track)
    if method != "path":
        notices.append(MatchNotice(source, track.relpath, current.relpath if current else None, method))
    return current


def _parse(payload: bytes) -> list[Track]:
    # Split only at the record separator, since other Unicode whitespace is valid text.
    lines = payload.decode("utf-8").replace("\r\n", "\n").split("\n")
    if lines[0] != HEADER:
        raise ValueError("Expected #liked v1 on the first line")
    tracks = []
    seen = set()
    for number, line in enumerate(lines[1:], 2):
        if not line and number == len(lines):
            continue
        try:
            relpath, artist, album, disc, track, title, identity = line.split("\t")
            row = Track(relpath, artist, album, int(disc), int(track), title, identity)
            row.tsv_fields()
            if row.relpath in seen:
                raise ValueError(f"Duplicate path: {row.relpath}")
            seen.add(row.relpath)
            tracks.append(row)
        except ValueError as exc:
            raise ValueError(f"{FILENAME} line {number}: {exc}") from exc
    return tracks


def _render(tracks: Iterable[Track]) -> bytes:
    lines = [HEADER]
    seen = set()
    for row in sorted(tracks, key=lambda t: t.relpath):
        if row.relpath in seen:
            raise ValueError(f"Duplicate path: {row.relpath}")
        seen.add(row.relpath)
        lines.append("\t".join(row.tsv_fields()))
    return ("\n".join(lines) + "\n").encode("utf-8")


def read_likes(root: Path, catalog: Catalog) -> tuple[set[str], list[MatchNotice]]:
    """Return current master paths and match notices without changing the library."""
    notices: list[MatchNotice] = []
    paths = set()
    for track in _parse((root / FILENAME).read_bytes()):
        current = _match(catalog, track, FILENAME, notices)
        if current:
            paths.add(current.relpath)
    return paths, notices


@contextmanager
def _writer(root: Path):
    with (root / f"{FILENAME}.lock").open("a") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        yield


def _atomic_write(path: Path, payload: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            os.replace(temp, path)
            if os.name != "nt":  # Windows cannot open a directory to flush it
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temp.unlink(missing_ok=True)


def _save_likes(root: Path, before: bytes | None, after: bytes) -> None:
    if before != after:
        if before is not None:
            _atomic_write(root / f"{FILENAME}.bak", before)
        _atomic_write(root / FILENAME, after)


def _save_state(root: Path, mirrors: dict, pending: dict | None = None) -> None:
    state = {"mirrors": mirrors}
    if pending is not None:
        state["pending"] = pending
    _atomic_write(root / STATE, (json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))


def _digest(payload: bytes | None) -> str | None:
    return hashlib.sha256(payload).hexdigest() if payload is not None else None


def _load_state(root: Path, payload: bytes | None) -> dict:
    path = root / STATE
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if pending := state.get("pending"):
        digest = _digest(payload)
        if digest == pending["after"]:
            state["mirrors"] = pending["mirrors"]
        elif digest != pending["before"]:
            raise ValueError("Liked list changed during an interrupted merge")
        _save_state(root, state["mirrors"])
    return state["mirrors"]


def write_likes(root: Path, tracks: Iterable[Track]) -> None:
    """Explicitly replace the Liked list, keeping one backup of the prior bytes."""
    after = _render(tracks)
    with _writer(root):
        path = root / FILENAME
        before = path.read_bytes() if path.exists() else None
        _load_state(root, before)
        _save_likes(root, before, after)


def seed_from_plex(root: Path, catalog: Catalog, get: Callable[[str], Element],
                   section: str = "1") -> tuple[list[Track], list[MatchNotice]]:
    """Use a read-only Plex GET adapter to prepare rows for a later, explicit write."""
    def plex_path(item: Element) -> str:
        part = item.find("./Media/Part")
        return part.get("file", "") if part is not None else ""

    tracks = get(f"/library/sections/{section}/all?type=10").findall("Track")
    by_id = {item.get("ratingKey"): item for item in tracks if item.get("ratingKey")}
    candidates = [item for item in tracks if float(item.get("userRating") or 0) == 10]
    for playlist in get("/playlists").findall("Playlist"):
        if playlist.get("title") == "Liked Tracks":
            items = get(f"/playlists/{playlist.attrib['ratingKey']}/items").findall("Track")
            candidates.extend(item if plex_path(item)
                              else by_id.get(item.get("ratingKey"), item) for item in items)

    found = {}
    notices: list[MatchNotice] = []
    base = Path(unicodedata.normalize("NFC", str(root)))
    for item in candidates:
        path = plex_path(item)
        local = Path(unicodedata.normalize("NFC", path))
        rel = norm_path(local.relative_to(base).as_posix()) if local != base and local.is_relative_to(base) else None
        if rel is None:
            notices.append(MatchNotice("Plex seed", path or item.get("ratingKey") or "(no Plex path)",
                                       None, "no master-relative path"))
            continue
        record = Track(rel, item.get("originalTitle") or item.get("grandparentTitle", ""),
                       item.get("parentTitle", ""), int(item.get("parentIndex") or 0),
                       int(item.get("index") or 0), item.get("title", ""))
        current = _match(catalog, record, "Plex seed", notices)
        if current:
            found[current.relpath] = catalog.identify(current)
    return [found[key] for key in sorted(found)], list(dict.fromkeys(notices))


def _saved_status(track: Track, value: bool) -> dict:
    if type(value) is not bool:
        raise ValueError("Mirror values must be booleans")
    return {"track": asdict(track), "liked": value}


def record_synced(root: Path, catalog: Catalog, mirror: str,
                  values: Mapping[str, bool]) -> list[MatchNotice]:
    """Record verified, shared values for Plex or one iPod serial after a mirror sync."""
    with _writer(root):
        payload = (root / FILENAME).read_bytes()
        mirrors = _load_state(root, payload)
        notices: list[MatchNotice] = []
        current = {}
        for track in _parse(payload):
            match = _match(catalog, track, FILENAME, notices)
            if match:
                current[match.relpath] = track
        shared = {}
        for path, value in values.items():
            key = norm_path(path)
            if (key in current) != value:
                raise ValueError(f"Mirror {mirror} differs from the Liked list at {key}")
            identity = current[key].audio_id if key in current else ""
            track = replace(catalog.tracks[key], audio_id=identity)
            shared[key] = _saved_status(track, value)
        previous = mirrors.get(mirror, {})
        baseline = {}
        for key, status in previous.items():
            match = _match(catalog, Track(**status["track"]), f"{mirror} baseline", notices)
            if not match or match.relpath not in shared:
                baseline[key] = status
        baseline.update(shared)
        if baseline != previous:
            mirrors[mirror] = baseline
            _save_state(root, mirrors)
        return notices


@dataclass(frozen=True)
class Conflict:
    reason: str
    file_liked: bool
    mirror_edits: dict[str, tuple[bool, bool]]


@dataclass
class MergeResult:
    changes: dict[str, bool]
    conflicts: dict[str, Conflict]
    notices: list[MatchNotice]
    without_baseline: list[tuple[str, str]]


def merge_back(root: Path, catalog: Catalog,
               observations: Mapping[str, Iterable[tuple[Track, bool]]]) -> MergeResult:
    """Merge observed mirror edits into the file. Omitted observations are unknown."""
    changes = {}
    conflicts = {}
    notices: list[MatchNotice] = []
    without_baseline = []
    with _writer(root):
        before = (root / FILENAME).read_bytes()
        mirrors = _load_state(root, before)
        previous_mirrors = json.dumps(mirrors, sort_keys=True)
        original_rows = {row.relpath: row for row in _parse(before)}
        rows = original_rows.copy()
        current_rows: dict[str, list[Track]] = defaultdict(list)
        for row in rows.values():
            current = _match(catalog, row, FILENAME, notices)
            if current:
                current_rows[current.relpath].append(row)

        edits: dict[str, dict[str, tuple[bool, bool]]] = defaultdict(dict)
        prior_keys: dict[tuple[str, str], str] = {}
        blocked = set()
        for mirror, statuses in observations.items():
            baseline = {}
            for key, status in mirrors.get(mirror, {}).items():
                current = _match(catalog, Track(**status["track"]), f"{mirror} baseline", notices)
                if current:
                    if current.relpath in baseline:
                        blocked.add(current.relpath)
                    baseline[current.relpath] = status["liked"]
                    prior_keys[(mirror, current.relpath)] = key
            seen = set()
            for record, value in statuses:
                if type(value) is not bool:
                    raise ValueError("Mirror values must be booleans")
                current = _match(catalog, record, mirror, notices)
                if not current:
                    continue
                key = current.relpath
                if key in seen:
                    blocked.add(key)
                seen.add(key)
                if key not in baseline:
                    without_baseline.append((mirror, key))
                elif value != baseline[key]:
                    edits[key][mirror] = (baseline[key], value)

        for key in sorted(current_rows.keys() | edits.keys() | blocked):
            old_rows = current_rows.get(key, [])
            proposals = edits.get(key, {})
            values = {value for _, value in proposals.values()}
            file_liked = bool(old_rows)
            reason = ""
            if key in blocked or len(old_rows) > 1:
                reason = "multiple records identify this track"
            elif len(values) > 1:
                reason = "mirror edits disagree"
            elif any(file_liked != baseline for baseline, _ in proposals.values()):
                reason = "the file and a mirror both changed"
            if reason:
                conflicts[key] = Conflict(reason, file_liked, proposals)
                continue
            desired = next(iter(values), file_liked)
            if desired != file_liked:
                changes[key] = desired
            if old_rows and (not desired or old_rows[0].relpath != key):
                del rows[old_rows[0].relpath]
            if desired and key not in rows:
                rows[key] = catalog.identify(catalog.tracks[key])
            for mirror in proposals:
                old_key = prior_keys[(mirror, key)]
                prior = mirrors[mirror].pop(old_key)
                track = rows.get(key) or replace(catalog.tracks[key], audio_id=prior["track"]["audio_id"])
                mirrors[mirror][key] = _saved_status(track, desired)

        after = _render(rows.values()) if rows != original_rows else before
        state_changed = json.dumps(mirrors, sort_keys=True) != previous_mirrors
        if before != after and state_changed:
            _save_state(root, json.loads(previous_mirrors),
                        {"before": _digest(before), "after": _digest(after), "mirrors": mirrors})
        _save_likes(root, before, after)
        if state_changed:
            _save_state(root, mirrors)
    return MergeResult(changes, conflicts, notices, without_baseline)
