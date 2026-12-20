"""Prepare a new local 44.1 kHz cache and v2 manifest from tagged audio."""
import argparse
import json
from pathlib import Path
import shutil

from mutagen import File

import liked
import sync_ipod as sync


def numbers(text):
    index, _, total = text.partition("/")
    return int(index or 1), int(total or index or 1)


def prepare(source, output, likes=None):
    source, output = source.resolve(), output.resolve()
    if not source.is_dir() or output.is_relative_to(source):
        raise ValueError("Choose a library and a separate new output directory")
    paths = sorted(p for p in source.rglob("*") if p.is_file()
                   and p.suffix.lower() in {".m4a", ".mp3", ".flac", ".wav", ".aiff"})
    if not paths:
        raise ValueError("No supported audio files")
    rows = liked._parse(likes.read_bytes()) if likes else []
    favorites = {row.relpath for row in rows}
    missing = favorites - {liked.norm_path(p.relative_to(source).as_posix()) for p in paths}
    if missing:
        raise ValueError(f"{len(missing)} Likes do not match a source file")
    output.mkdir(parents=True, exist_ok=False)
    cache = output / "cache"
    tracks, used = [], set()
    for path in paths:
        rel = Path(liked.norm_path(path.relative_to(source).as_posix()))
        audio = File(path, easy=True)
        if audio is None:
            raise ValueError(f"Cannot read {rel}")
        tags = audio.tags or {}

        def tag(key, fallback=""):
            return str(tags.get(key, [fallback])[0])

        rate, codec = sync.probe_audio_stream(str(path))
        target = rel.with_suffix(sync.cache_ext_for_source(str(path), rate))
        key = target.as_posix().casefold()
        if key in used:
            raise ValueError(f"Cache path collision at {target}")
        used.add(key)
        sync.transcode_audio_to_44k1(path, cache / target, sample_rate=rate, codec=codec)
        disc, discs = numbers(tag("discnumber"))
        track, count = numbers(tag("tracknumber"))
        cover = None
        for name in ("cover.jpg", "folder.jpg", "cover.png"):
            candidate = path.with_name(name)
            if candidate.is_file():
                cover = rel.with_name(name).as_posix()
                if not (cache / cover).exists():
                    shutil.copyfile(candidate, cache / cover)
                break
        favorite = rel.as_posix() in favorites
        artist = tag("artist", "Unknown Artist")
        year = tag("date")[:4]
        tracks.append(dict(
            cache_rel=target.as_posix(), master_rel=rel.as_posix(),
            album_rel=rel.parent.as_posix(), cover_rel=cover,
            title=tag("title", path.stem), artist=artist, artists=[artist],
            album=tag("album", path.parent.name), albumartist=tag("albumartist", artist),
            sort_artist=tag("artistsort"), sort_albumartist=tag("albumartistsort"),
            track_nr=track, total_tracks=count, disc_nr=disc, total_discs=discs,
            year=int(year) if year.isdigit() else 0, genre=tag("genre"),
            dur_ms=round(audio.info.length * 1000), compilation=tag("compilation") == "1",
            liked=favorite, rating=100 if favorite else 0, codec=codec, sample_rate=44100))
    if likes:
        (output / "liked.tsv").write_bytes(liked._render(rows))
    doc = dict(schema_version=2, tracks=tracks,
               playlists={"Liked": [t["cache_rel"] for t in tracks if t["liked"]]})
    (output / "manifest.json").write_text(json.dumps(doc, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--liked-tsv", type=Path)
    args = parser.parse_args()
    prepare(args.source, args.out, args.liked_tsv)
