from pathlib import Path
import fcntl
import io
import json
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import replace
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, fromstring, tostring

import pytest
from mutagen.mp4 import MP4

import liked


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "masters"
    root.mkdir()
    return root


@pytest.fixture
def make_track(library):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required for the fixture audio")
    count = 0

    def make(relpath, *, title=None, frequency=None, track=1):
        nonlocal count
        count += 1
        path = library / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
             f"sine=frequency={frequency or 400 + count}:duration=0.04",
             "-c:a", "alac", str(path)], check=True,
        )
        record = liked.Track(relpath, "Artist", "Album", 1, track, title or path.stem)
        media = MP4(path)
        media.tags.update({"©nam": [record.title], "©ART": [record.artist], "©alb": [record.album],
                           "trkn": [(record.track, 3)], "disk": [(record.disc, 1)]})
        media.save()
        return record, path

    return make


def identified(catalog, entry):
    return catalog.identify(entry[0])


def test_tsv_nfc_sorted_atomic_backup_and_validation(library, make_track):
    first = make_track("Z/Cafe\u0301.m4a")
    second = make_track("A/First.m4a")
    catalog = liked.Catalog([first, second])
    rows = [identified(catalog, entry) for entry in (first, second)]
    liked.write_likes(library, rows)
    path = library / liked.FILENAME
    contents = path.read_bytes()
    header, row_a, row_z = contents.decode("utf-8").splitlines()
    assert header == "#liked v1"
    assert row_a.split("\t")[0] == "A/First.m4a"
    assert row_z.split("\t")[0] == "Z/Café.m4a"
    assert len(row_z.split("\t")) == 7
    assert unicodedata.is_normalized("NFC", row_z.split("\t")[0])
    assert liked.read_likes(library, catalog) == ({"A/First.m4a", "Z/Café.m4a"}, [])
    with pytest.raises(ValueError, match="tab, newline"):
        liked.write_likes(library, [replace(rows[0], title="Invalid\tTitle\n")])
    assert path.read_bytes() == contents
    assert not (library / "liked.tsv.bak").exists()
    liked.write_likes(library, rows[:1])
    assert (library / "liked.tsv.bak").read_bytes() == contents
    assert liked.read_likes(library, catalog)[0] == {"Z/Café.m4a"}
    assert not list(library.glob(".liked.tsv.*"))


def test_writer_holds_exclusive_lock(library):
    with liked._writer(library), (library / "liked.tsv.lock").open("a") as competing_writer:
        with pytest.raises(BlockingIOError):
            fcntl.flock(competing_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with (library / "liked.tsv.lock").open("a") as competing_writer:
        fcntl.flock(competing_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("path", ["../outside.m4a", str(Path.cwd() / "outside.m4a"), "Album/../outside.m4a"])
def test_invalid_paths(path):
    with pytest.raises(ValueError, match="relative master path"):
        liked.norm_path(path)


def test_path_precedes_audio_id_and_tags(library, make_track):
    current = make_track("Path.m4a")
    other = make_track("Different.m4a")
    catalog = liked.Catalog([current, other])
    record = replace(identified(catalog, other), relpath="Path.m4a")
    assert catalog.match(record) == (current[0], "path")
    assert liked.audio_id(current[1]) != liked.audio_id(other[1])


def test_renamed_retagged_audio_and_tag_fallback_reported_and_rewritten(library, make_track):
    old = make_track("Old.m4a")
    tags_only = make_track("Tags.m4a", track=2)
    catalog = liked.Catalog([old, tags_only])
    liked.write_likes(library, [identified(catalog, old), tags_only[0]])
    before = (library / liked.FILENAME).read_bytes()

    renamed = library / "New.m4a"
    old[1].rename(renamed)
    media = MP4(renamed)
    media.tags["©nam"] = ["Retagged"]
    media.save()
    moved = library / "Tags moved.m4a"
    tags_only[1].rename(moved)
    catalog = liked.Catalog([
        (replace(old[0], relpath=renamed.name, title="Retagged"), renamed),
        (replace(tags_only[0], relpath=moved.name), moved),
    ])
    matched, notices = liked.read_likes(library, catalog)
    assert matched == {renamed.name, moved.name}
    assert [(notice.old_path, notice.new_path, notice.method) for notice in notices] == [
        ("Old.m4a", "New.m4a", "audio_id"), ("Tags.m4a", "Tags moved.m4a", "tags"),
    ]
    assert (library / liked.FILENAME).read_bytes() == before
    result = liked.merge_back(library, catalog, {})
    assert not result.conflicts
    assert result.notices == notices
    assert liked.read_likes(library, catalog) == (matched, [])
    assert (library / "liked.tsv.bak").read_bytes() == before


def test_ambiguous_metadata_stays_unmatched(library, make_track):
    first = make_track("First.m4a", title="Same")
    second = make_track("Second.m4a", title="Same")
    catalog = liked.Catalog([first, second])
    old = replace(first[0], relpath="Missing.m4a")
    liked.write_likes(library, [old])
    before = (library / liked.FILENAME).read_bytes()
    result = liked.merge_back(library, catalog, {})
    assert result.notices == [liked.MatchNotice(liked.FILENAME, old.relpath, None, "ambiguous tags")]
    assert (library / liked.FILENAME).read_bytes() == before


def test_plex_seed_is_a_read_only_union(library, make_track):
    rated = make_track("Rated.m4a")
    listed = make_track("Listed.m4a")
    partial = make_track("Partial.m4a")
    catalog = liked.Catalog([rated, listed, partial])
    section = Element("MediaContainer")
    for key, entry, rating in (("1", rated, "10.0"), ("2", listed, "0"), ("3", partial, "8")):
        track, path = entry
        item = SubElement(section, "Track", ratingKey=key, userRating=rating, title=track.title,
                          grandparentTitle=track.artist, parentTitle=track.album,
                          parentIndex=str(track.disc), index=str(track.track))
        stale_path = library / "Old.m4a" if key == "1" else path
        SubElement(SubElement(item, "Media"), "Part", file=str(stale_path))
    replies = {
        "/library/sections/1/all?type=10": section,
        "/playlists": fromstring('<MediaContainer><Playlist title="Liked Tracks" ratingKey="42"/></MediaContainer>'),
        "/playlists/42/items": fromstring('<MediaContainer><Track ratingKey="1"/><Track ratingKey="2"/>'
                                          '<Track ratingKey="999"/></MediaContainer>'),
    }
    calls = []

    def plex_get(path):
        calls.append(path)
        return replies[path]

    rows, notices = liked.seed_from_plex(library, catalog, plex_get)
    assert [row.relpath for row in rows] == ["Listed.m4a", "Rated.m4a"]
    assert all(row.audio_id.startswith("samples-sha256:") for row in rows)
    assert notices == [
        liked.MatchNotice("Plex seed", "Old.m4a", "Rated.m4a", "tags"),
        liked.MatchNotice("Plex seed", "999", None, "no master-relative path"),
    ]
    assert calls == list(replies)
    assert not (library / liked.FILENAME).exists()
    assert not (library / liked.STATE).exists()


def test_merge_like_unlike_and_missing_observation(library, make_track):
    entry = make_track("Song.m4a")
    song = entry[0]
    catalog = liked.Catalog([entry])
    liked.write_likes(library, [])
    liked.record_synced(library, catalog, "plex", {song.relpath: False})
    liked.record_synced(library, catalog, "ipod:serial-A", {song.relpath: False})
    result = liked.merge_back(library, catalog, {"plex": [(song, True)], "ipod:serial-A": []})
    assert result.changes == {song.relpath: True}
    assert liked.read_likes(library, catalog)[0] == {song.relpath}
    again = liked.merge_back(library, catalog, {"plex": [(song, True)]})
    assert not again.conflicts and not again.changes
    assert liked.merge_back(library, catalog, {"plex": [(song, False)]}).changes == {song.relpath: False}
    assert liked.read_likes(library, catalog)[0] == set()


def test_conflicts_leave_file_and_baselines_unchanged(library, make_track):
    entry = make_track("Song.m4a")
    song = entry[0]
    catalog = liked.Catalog([entry])
    liked.write_likes(library, [])
    liked.record_synced(library, catalog, "plex", {song.relpath: False})
    liked.write_likes(library, [identified(catalog, entry)])
    liked.record_synced(library, catalog, "ipod:serial-B", {song.relpath: True})
    paths = [library / name for name in (liked.FILENAME, liked.STATE, "liked.tsv.bak")]
    before = [path.read_bytes() for path in paths]

    result = liked.merge_back(library, catalog, {"plex": [(song, True)]})
    assert result.conflicts[song.relpath].reason == "the file and a mirror both changed"
    assert not result.changes
    result = liked.merge_back(library, catalog, {"plex": [(song, True)], "ipod:serial-B": [(song, False)]})
    assert result.conflicts[song.relpath].reason == "mirror edits disagree"
    assert result.conflicts[song.relpath].mirror_edits == {"plex": (False, True), "ipod:serial-B": (True, False)}
    assert not result.changes
    assert [path.read_bytes() for path in paths] == before


def test_uninitialized_mirror_does_not_invent_an_edit(library, make_track):
    entry = make_track("Song.m4a")
    catalog = liked.Catalog([entry])
    liked.write_likes(library, [])
    result = liked.merge_back(library, catalog, {"ipod:uninitialized": [(entry[0], True)]})
    assert result.without_baseline == [("ipod:uninitialized", entry[0].relpath)]
    assert not result.changes
    assert not (library / liked.STATE).exists()


def test_pending_merge_recovers_after_file_rename(library, make_track, monkeypatch):
    entry = make_track("Song.m4a")
    song = entry[0]
    catalog = liked.Catalog([entry])
    liked.write_likes(library, [])
    liked.record_synced(library, catalog, "plex", {song.relpath: False})
    real_save = liked._save_state

    def fail_finalization(root, mirrors, pending=None):
        if pending is None:
            raise OSError("simulated interruption")
        real_save(root, mirrors, pending)

    with monkeypatch.context() as patch:
        patch.setattr(liked, "_save_state", fail_finalization)
        with pytest.raises(OSError, match="simulated interruption"):
            liked.merge_back(library, catalog, {"plex": [(song, True)]})
    assert liked.read_likes(library, catalog)[0] == {song.relpath}
    retry = liked.merge_back(library, catalog, {"plex": [(song, True)]})
    assert not retry.conflicts and not retry.changes
    state = json.loads((library / liked.STATE).read_text())
    assert "pending" not in state
    assert state["mirrors"]["plex"][song.relpath]["liked"] is True
