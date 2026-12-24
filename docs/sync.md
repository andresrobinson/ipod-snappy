# Sync a local library

Use Linux with FFmpeg with soxr, Mutagen, Pillow and [pygpod](https://pypi.org/project/pygpod/) 0.2.3 (`python3 -m pip install -r requirements.txt`).

pygpod reads and writes the iPod database by default. To use the previous library, install libgpod.so.4 and pass `--db-backend libgpod` (or set `SNAPPY_DB_BACKEND=libgpod`, which the other sync scripts also read). Its ctypes track layout assumes the tested 64-bit libgpod ABI. The pygpod path has passed the tests but not yet a physical iPod; its upstream reports hardware use on Classic 6G and 7G only. On a Classic it stores one cover copy per track (about 270 KB), where libgpod shares identical covers.

Windows support is experimental: a two-track sync to a test directory works, but no device has been tried. Python cannot flush a whole volume there, so use Safely Remove Hardware before unplugging.

 Use a disposable copy of the mounted filesystem for the first run. Include Device, iTunes, Music, Artwork and Snappy under `iPod_Control`. A database alone cannot exercise the file and identity checks.

## 1. Freeze the inputs

Close other library managers. Keep a matched backup of the source, master Likes, host baselines and player volume. Set `MUSIC_SOURCE` to the source directory and `MOUNT` to the root of the disposable copy. Keep the export destination separate. Run from the repository root. Keep all generated data private.

```mermaid
flowchart TD
    A[Back up volume and host state] --> B[Export cache and manifest]
    B --> C[Compare device and master Likes]
    C --> D{Conflicts or new ratings?}
    D -->|Yes| E[Review merge and export to a fresh directory]
    E --> C
    D -->|No| F[Dry-run matching and history merge]
    F --> G{Counts and proposed changes correct?}
    G -->|No| H[Stop and reconcile data]
    G -->|Yes| I[Back up metadata and write reviewed plan]
    I --> J[Reparse database and audit]
    J --> K{Repeat preview clean?}
    K -->|No| H
    K -->|Yes| L[Unmount and eject]
```

## 2. Prepare the cache

```sh
python3 sync/export_manifest.py --source "$MUSIC_SOURCE" --out local/library
```

Use a fresh destination outside the source. Supply `--liked-tsv local/liked.tsv` if you have a master list. The exporter reads tags and nearby cover.jpg, folder.jpg or cover.png files. It copies compatible 44.1 kHz MP3 and AAC files. It encodes other supported sources to 256 kbps AAC and resamples other rates to 44.1 kHz. It refuses path collisions and unknown Like paths. Inspect missing tags, artwork and totals before sync. Failed exports may leave a partial cache. Start again in a fresh directory.

The exporter creates no listening history or loudness measurements. Without a Likes file it marks every exported track unliked. **Do not use that as an authoritative replacement for an existing library.** Merge your ratings first. Use `--no-soundcheck` when the manifest lacks measured gain.

## 3. Inspect the manifest

UTF-8 JSON contains `schema_version` 2, a `tracks` array and optional `playlists`. Version 1 is accepted for older libraries. A minimal example for a tagged cache follows.

```json
{
  "schema_version": 2,
  "tracks": [{
    "master_rel": "Demo/01.flac", "cache_rel": "Demo/01.m4a",
    "album_rel": "Demo", "cover_rel": null, "codec": "flac",
    "artist": "Test", "artists": ["Test"], "albumartist": "Test",
    "album": "Demo", "title": "Tone", "genre": "Test", "year": 2026,
    "disc_nr": 1, "total_discs": 1, "track_nr": 1, "total_tracks": 1,
    "compilation": false, "dur_ms": 10000, "sample_rate": 44100,
    "liked": true, "rating": 100
  }],
  "playlists": {"Liked": ["Demo/01.m4a"]}
}
```

Paths are relative to the source or cache. Use unique NFC paths without parent traversal. Optional fields include `sort_artist`, `sort_albumartist`, `date_added`, `soundcheck`, `play_count`, `last_played`, `plays_last_30d` and `plays_by_year` (year strings mapped to counts). Supply UTC timestamps with a timezone. The rating must agree with the Boolean Like flag. Only 100 means liked. An explicit VGM array requests that playlist in cache-path order. Omit it to leave that playlist alone.

## 4. Reconcile ratings before writing

For an existing library, compare the player against the export and the saved baseline. With a master TSV, preview the three-way merge first.

```sh
python3 sync/pull_likes.py --mount "$MOUNT" \
  --manifest local/library/manifest.json --master-liked-tsv local/liked.tsv
```

Review both additions and removals. Stop on an ambiguous match or baseline disagreement. Only after review, repeat with `--apply` to update the host master. Export again with `--liked-tsv` into a fresh directory. Use the new paths throughout the remaining steps. See [ratings and play history](#ratings-and-play-history) for the merge rules.

## 5. Preview the exact write

This example assumes the reviewed export is at `local/library`.

```sh
python3 sync/pull_likes.py --mount "$MOUNT" --manifest local/library/manifest.json
python3 sync/sync_ipod.py --device video --mount "$MOUNT" \
  --manifest local/library/manifest.json --cache-dir local/library/cache \
  --no-soundcheck --artwork --dry-run
```

Choose `video`, `classic` or `mini` explicitly. Omit artwork on Mini. Run with `--audit-sample-rates` to check rates independently. Inspect every unmatched file, duplicate, planned addition, rating and history change. Close other library managers.

## 6. Check backups and authorize changes

Back up the full volume and matching host state. The writer also saves verified backups under `local/backups`. These cover metadata and selected side files. They do not replace a music backup. Normal sync backs up and removes On-The-Go lists. Removing Loved requires `--remove-loved-playlist`.

To write, remove `--dry-run` only after review. Supply the exact reviewed counts via `--expect-host-like-additions N` and `--expect-playcount-tracks N` for nonzero changes. A count mismatch stops the write. Avoid `--prune` unless you intend to remove unmatched tracks and duplicates. Above 1%, pruning also requires the exact count and a single matching album artist. Moved files go under Snappy/pruned on the device.

## 7. Follow the write and verification

The writer matches existing records, updates metadata in place, copies new files, writes gapless timing and optionally attaches thumbnails. It reparses the database and audits protected values. Classic needs a valid FireWireGUID for Hash58 signing. Do not substitute another device's identity. Use `--artwork-only` for a separate art repair or `--replace-only` for rate and lossless correction. Both normal and replacement syncs swap a manifest track listed as Apple Lossless for its cached copy. Finder leaves files below its target bit rate alone, so a near-silent lossless track can reach the player unconverted. Without a cached copy the track stays and is reported. The original audio stays on the player until the new database passes every check, so replacement needs free space for both copies. A failed run puts the database and audio back. An interrupted run can leave a `.old` file beside a track; it holds the original audio.

## 8. Audit and eject

Repeat the preview and Likes audit. Investigate unexplained changes before ejecting. If interrupted, preserve the failure state and restore the matching device and host backups together. Never delete a pending transaction marker just to make the next run proceed.

Confirm the expected track count, album grouping, art, generated playlists and newest ratings. A repeat preview should not import the same plays twice. Keep the backup until those checks pass. Close readers, unmount cleanly and eject only after pending writes finish.

## Ratings and play history

A master TSV starts with `#liked v1`. Each following row contains relative path, artist, album, disc number, track number, title and audio identity separated by tabs. Paths take precedence over fingerprints and unambiguous tag matches. The device and host baselines must agree. An explicit `--likes-baseline` can bootstrap missing baselines. With no known direction, differences remain conflicts.

Run `pull_likes.py` with `--master-liked-tsv` to preview a three-way merge. Add `--apply` only after review to replace the master atomically and retain a backup. Regenerate the manifest afterward. Preserve individual unresolved ratings with `--preserve-device-rating`. Keep the pre-write inbox in `local/likes_inbox` private.

[playcounts.py](../sync/playcounts.py) keys history by stable database ID when available. It computes `max(0, current − previously applied host count) + new host count`. For example, 17 current plays including 10 imported plays become 19 when the host reports 12. Repeating the sync still gives 19. Last played keeps the later UTC time. Missing history leaves the device value alone. A hardware-specific host mirror in `local/play-counts` must agree with the device copy.

## Generated playlists

[Selection and serialization](../sync/generated_playlists.py) use a UTC day. Pin it with `--playlist-date YYYY-MM-DD` for repeatable testing. Use `--no-generated-playlists` to preserve existing state. Ownership follows saved playlist IDs to protect user lists with similar names.

| List | Selection |
|---|---|
| On Repeat | Up to 30 by recent host and device plays |
| Repeat Rewind | Up to 30 favorites last played over six months ago |
| Top Songs | Up to 100 per year ranked by that year's plays |
| Time Capsule | Up to 50 older favorites with little recent listening |
| Daily Mixes | Six listening clusters with artist spacing and daily rotation |
| Deep Cuts | Up to 100 tracks with at most one play |

Annual lists and Time Capsule need actual yearly history. Lifetime counts cannot reconstruct it. Classic uses folder metadata. Flat profiles keep yearly lists in descending order.
