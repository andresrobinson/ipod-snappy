# Release checks

## Offline first

Run `make test` from the repository root. Pytest uses a temporary tree below `build/`. The suite exercises synthetic databases through libgpod, playlist selection and serialization, metadata preservation, sample-rate conversion, gapless parsing, simulated UI navigation, the Mini mixer and hang runner, firmware packing and privacy rules. The host C tests compile the same headers used by the payload. No connected player or stock firmware is required.

With verified [inputs](how-it-works.md), run `scripts/build-all.sh` twice. Compare all five SHA-256 values with `firmware/releases.sha256`. For a new release compare expected changes against a separate rebuild. Inspect changed directory lengths, section sums, payload and writable memory bounds. On Classic, confirm both decompression checks, linked symbol checks, interrupt veneers and unused boot space. Refuse an unexpected difference even if the image boots.

## Supervised hardware gates

These are separate manual checks. Nothing in `make test` performs them. Only use hardware with verified backups, a known recovery path and a qualified image. Record the exact image digest, menu order, library revision, seed, start state and power conditions privately. Run one transport at a time. The [USB guide](tools.md) lists commands and prerequisites.

| Gate | Procedure | Pass condition |
|---|---|---|
| Recovery | Start cold and warm. Check About, Main, controls and Disk Mode. Save fault records before interpreting them. | Correct version, responsive UI, no unexplained resets or changed fault records |
| Ratings | Record every database ID and rating plus pending Play Counts ratings. Run the Likes preview before and after. | Zero unplanned changes, including non-five-star ratings. Explain normal listening increments separately. |
| Covers | On the Video test image, walk all Albums against a same-sync control copy. Inspect first, middle and last pages physically. | Every row covered, complete report, zero failures, correct selection and separators |
| Burst | Run the seeded stress tool with the matching layout. Exercise input bursts, skips, album lists, generated lists where present and play toggles. | No hang, wrong destination or unaccounted transport failure. Playback advances, then finishes paused on Main. |
| Visual sweep | Start with no queue. Capture idle and Shuffle Liked routes. Repeat with `--baseline local/screens` and a fresh output directory. | Inspect every flagged difference and every moving or masked region. Confirm long labels, highlights, artwork and overlays on the LCD. |
| Audio | Split a continuous tone, then test track ends, mixed codecs, short songs, seeks, pause, skips and crossfade off/on. | No missing onset, repeated tail, unexpected silence, clipping or stall |
| Soak | After the shorter gates, run a monitored 12-hour mixed queue with periodic progress, power and temperature checks. Repeat the data audit after a clean stop. | Sustained playback, no reset, no new faults and only expected database changes |

### Interpreting evidence

The Video cover checker reconstructs album order with the firmware C sorter. It selects each album's artwork from the copied database, reduces 100 × 100 RGB565 to 54 × 54 and compares four rows per crop. A cover needs zero mean pixel and edge error with the expected row among the best matches. A partial walk fails even if every captured row matches.

The sweep flags more than 0.5% changed unmasked pixels. Red marks changes outside masks. Blue-gray marks masked changes. A torn framebuffer can produce a false difference. Repeat at rest and confirm on the display. A repeated input can do real damage, so review refused commands separately from read retries.

To measure a Mini join, split a continuous 440 Hz tone at 10 seconds, preserve timing tags and disable overlap. Record the analog output at fixed gain. Align on the incoming signal, measure the low-energy interval and compare phase across the boundary with a sine fit to the preceding segment. The [example chart](mini.md) is a reference measurement, not a guarantee for a different encode.

Stop on lost USB, unexpected prompts, a stalled clock, a new fault, changed rating or storage error. Keep the last trace and captures under `local/`. Do not resume from an unknown state. The Classic final soak is pending. Mini XF2 is excluded from unattended testing.
