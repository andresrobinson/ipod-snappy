# Video 5.5G · 1.3 · Snappy 0.8.11

> [!WARNING]
> Vibe-coded, experimental and unsupported. It can brick this iPod or corrupt its library. See the [disclaimer](../README.md).

| Patch | Effect | Default | Toggle |
|---|---|---|---|
| art_nowait, art_fast_poll | Remove disk sleeps, poll sooner | On | Build |
| art_cache, art_prio | Enlarge cache, raise loader priority | On | Build |
| fast_blit, fast_draw, fast_scroll | Burst copies, text and delta rows | On | Build |
| ui_60fps, fast_slide | 14 ms ticks, 150 ms slides | On | Build |
| fast_queue, albums_cache, collation | Reduce repeated database work | On | Build |
| album_artist | Group artists, sort albums, add Recently Added | On | Menus for visibility |
| holdselect, radio | Options and local stations | On | Menus |
| liked, shuffleliked | Live five-star lists | On | Menus |
| nootg | Suppress On-The-Go | On | Build |
| menu_cleanup, hide_nonmusic | Compact menus | On | Menus for optional items |
| group_settings | Organize native preferences | On | Build |
| nowplaying_star | Square cover, metadata and stars | On | Build |
| loudness | Album or track gain | On | Playback → Sound Check |
| crossfade | Overlap eligible tracks | 4 s | Playback → Crossfade |
| boot_guard | Defer initialization and bound USB waits | On | Build |
| live_fb, transition_trace | Input, state and event log | On | Build |
| album_rows, main_playlists, screenshot | Cover rows, playlist shortcuts and screen reads | Test only | Build |

## Build and address map

Set [VIDEO_STOCK](how-it-works.md) and run `firmware/video/build.sh`. Check `build/video/release/image.img` and `build/video/albpl11/image.img` against [the hashes](../firmware/releases.sha256). Only the 64 MB configuration is targeted. Build toggles require recompilation. Treat combinations outside these two profiles as untested.

Addresses below are OS offsets. Add `0x4600` for the stock file position. [apply_patch.py](../firmware/video/patch/apply_patch.py) lists each expected word and dispatches word, call, branch and pointer edits. [snappy.c](../firmware/video/patch/snappy.c) implements the hooks. The OS grows from `0x735A00` to `0x755A00`. A 128 KiB extension holds code and constants. The release applies 154 edits and the test profile applies 163. The About call at `0x09EEB8` adds the build label.

## Artwork and drawing

- **Loader waits.** Stock waits 1,500 ms for disk spin-up at `0x205540` and 25 ms at `0x205804`, `0x205858`, `0x205930`. Skip these four sleeps. Change the pending-art timer at `0x1EC51C` from 500 to 100 ms. This reduces blank time on fast storage. Test cold disk wake and repeated skips for missed covers.
- **Memory and scheduling.** The constructor at `0x206DC0` and manager at `0x206B84` must agree. Raise both budgets from 1 to 4 MiB. Raise the artwork thread from priority `0x20` to `0x40` at `0x205D28`. The extra memory and CPU time can compete with decoding. Check playback during long scrolls.
- **Pixels.** Replace the aligned single-word BitBlt path at `0x11DB68/6C` with eight-word transfers. At `0x121268`, batch solid fills while preserving edge masks. At `0x109B24` and `0x109C2C`, process packed glyph pixels in pairs for OR and AND modes. Exercise odd edges and transparent text.
- **Scroll.** Stock invalidates whole lists and repeatedly hides QuickNav. At `0x141F04`, move reusable rows and dirty the exposed band. Three Paint slots including `0x6671E8` clip the redraw. Two setters at `0x66B6B0` and `0x66B7F0` skip redundant notifications. Stale highlights are the main visual risk. SlideView uses 14 ms instead of about 30 at `0x2028C0` and 150 instead of 300 at `0x2023AC`. LCD throughput still limits actual frame rate.

## Browsing and controls

- **Queues.** A bulk build at `0x0938BC` used to clear a 48-slot cache on each insert. Wrap the build, deduplicate clears at `0x0D671C` and restore normal handling at `0x093A18`. The append hook at `0x104F30` prevents self-insertion that would desynchronize Play Counts.
- **Albums.** Preserve the unfiltered result at `0x091574` only when its stamp matches the query at `0x09DEB0`. Invalidate on database load, close and preference changes at `0x09DF14`, `0x0B50BC` and `0x1670F0`. A bad stamp can return old rows after sync. The UTF-16 comparison at `0x092454` keeps hot values in registers. Check punctuation, accents and equal keys.
- **Album Artist.** The type-22 metadata hook at `0x0D7EA0` interns Album Artist. The artist query at `0x09DED4` and filter at `0x114354` use it, falling back to track artist. Separate equal album names by artist while preserving compilations. Sort an artist's albums by year. Recently Added uses the newest 15 albums. Check split albums and missing tags against [the browse implementation](../firmware/video/patch/snappy_browse.h).
- **Options.** Stock long Select adds to On-The-Go. Forward the hold at `0x1AC04C` and consume the matching release at `0x0ADB08`. Resource lookup at `0x21F254` supplies Like/Unlike, Browse Artist, Browse Album and Start Radio. Radio builds a local queue of up to 50 tracks with artist spacing. A wrong focus could rate the wrong track. Check both lists and Now Playing.
- **Ratings and menus.** Extend the settings handler at `0x190C44`, `0x191AA4` and `0x191AAC`. Visibility hooks at `0x193470/51C` persist the choices. Rating filters including `0x0CC8C4` feed Liked and Shuffle Liked. The alias slot at `0x673494` supplies list headings. The playlist edits at `0x1EA670–7C` remove the virtual On-The-Go row. Existing saved lists require a separate backup before cleanup.
- **Settings.** Hide Compilations at `0x0D0C24` without splitting compilation albums. The new mask at `0x0AF89C` hides Extras, Photos and Videos on reset. Optional Music rows remain configurable. Route moved rows through `0x66D068` and `0x66FBF8`. Reset Menus at `0x6A0334` updates both Main and Music. Test persistence and both reset scopes on disposable preferences.

## Now Playing and audio

![Now Playing layout comparison](images/video.png)

The lower panel originally occupied 73 pixels. At `0x4E3730` set it to 61 so the middle clip ends at y=179 exclusive. Both art constraints place the frame at x=17–154, y=41–178. The original Draw object paints its outline. The image occupies x=18–153, y=42–177. Compensate the time panels so the fill stays at y=197–216. Native text views handle marquee. The row painter at `0x17E7A4` and LCD slot at `0x17EF8C` separate star painting from title-bar icons. Inspect the last frame row, long titles, scrub and rating overlays.

At `0x10F428`, replace the stock per-track Sound Check update with a duration-weighted album value during ordered album playback. Mixed queues use track gain. Missing tags and very different masters can produce level changes. Start at low volume.

The PCM queue clamp at `0x1C71A0/AC` grows from 32 to 64. The configure path at `0x1C6E20–38` passes chunk size and queue identity to the slot hook. Off keeps 16 slots. The AAC count hook at `0x0ACB00` corrects stale length in memory. Preserve the outgoing tail, combine eligible tracks with equal-power gains and skip continuous album joins. A migration bit selects 4 seconds once. Later choices are Off, 2, 4 or 6 seconds. Check early skips, seeks and queue exhaustion. [Bounds checks](../firmware/video/patch/snappy_xfade_guards.h) can disable mixing for the session.

## Startup, diagnostics and test image

Reset at `0x0002DC` and IRQ dispatch at `0x289E94` call stock. The event loop at `0x151B08` commits state after UI startup. A fatal coprocessor fault at `0x0F23B0` reboots instead of spinning. The reset flush at `0x24D268` has a 10 ms bound. There is no guaranteed early Disk Mode rescue.

The SCSI handler at `0x18424C` exposes controls. Input joins hardware processing at `0x0C9548` and `0x2855BC`. Transition hooks include dispatch at `0x1ED6AC` and timer scheduling at `0x0BFDE8`. Keep all reads serialized. The test image enables paged RGB565 screenshots. It binds 54-pixel album rows at `0x677384`, paints at `0x66B548` and translates count, title and selection at `0x1E90E0`, `0x1EC9CC` and `0x1E8E38`. Playlist count at `0x1EA66C` and selection at `0x4FCD60` map generated lists into Main. Wrong row translation can open a different album. Run the [cover and navigation checks](testing.md).
