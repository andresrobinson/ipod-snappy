# Mini 2G · 1.4.1 · Snappy 0.5.2

> [!WARNING]
> Vibe-coded, experimental and unsupported. It can brick this iPod or corrupt its library. See the [disclaimer](../README.md).

| Patch | Effect | Default | Toggle |
|---|---|---|---|
| gapless | Keep compatible audio continuous | On | Build |
| nowplaying | Album line, synchronized scroll and Like star | On | Build |
| holdselect | Options after 500 ms | On | Hold Select |
| compilations | Album Artist, chronological albums, compact menus | On | Settings for hidden items |
| nootg | Hide On-The-Go | On | Build |
| liked | Live five-star list | On | Build |
| shuffleliked | Shuffle Liked and Recently Added | On | Main Menu |
| loudness | Album or track gain | Follows preference | Sound Check |
| crossfade | Legacy two-second overlap | Off | Crossfade |
| radio | Local station | On | Start Radio |
| fastslide | Shorter slides and fewer flushes | On | Fast Slide |
| live_fb, overlay identity | USB state, keys and screenshots | On | Build |
| Tools only | Stock playback with USB controls | Separate image | Build |
| XF2 and XHNG | Experimental mixer and hang tests | Unarmed | Experimental build and host arm |

## How this firmware is patched

Set [MINI_STOCK](how-it-works.md). Run `firmware/mini/build.sh` and check the [release and tools hashes](../firmware/releases.sha256). Both partition images are 4,558,336 bytes.

The [patcher](../firmware/mini/patch/apply_patch.py) checks PortalPlayer OS words and links [gapless.c](../firmware/mini/patch/gapless.c) at `0x33F000`. The 40,312-byte release payload ends in a sector padded to `0x348E00`. Boot clears writable state before callbacks run. Sites use the OS mapping at zero. Words are hexadecimal. BL calls a hook, B redirects execution and ptr replaces a pointer. The Now Playing slot is relative to `0x26318`.

Measurements below identify earlier hardware runs by release. Code limits and build sizes describe the implementation. They do not establish playback quality.

The screen pairs compare the stock interface on tools-only firmware with 0.5.2 release frames. The songs and queue lengths differ.

![Warm menu timings and the measured gap between two AAC files](images/mini-results.png)

Menu times come from the Mini 0.5.2 changelog’s warm settled sweep of 7,022 tracks. The dropout comes from the split-tone recording described below. These were separate tests.

## Continuous playback · gapless

### What you see

Compatible tracks can join without a pause.

![Headphone recording across a split test tone](images/mini.png)

### What the stock firmware does

The database parser at `0x0B0470` reads a track header but the decoder sees a virtual filename. The playback loop at `0x10D39C` can finish with a partial buffer. Drain and stop at `0x10D4B8` and `0x10D4C0` interrupt output.

### What Snappy changes

1. Read pregap, sample count and postgap from record offsets `0xB8`, `0xBC` and `0xC8`. Associate the real path with the queued file object before it becomes a virtual name.

2. Trim decoded frames to the valid interval. AAC already omits 1,024 priming samples. Subtract those with a floor of zero. MP3 adds 528 decoder samples and accounts for a Xing frame when present.

3. ALAC Open at `0x0D4A34` starts at packet zero. Decode at `0x04D8CC` increments before fetching. Set codec + `0x8050` to −1 only on a fresh zero-time start. This recovers the first packet.

4. Pack frames up to 16 KiB into a 32 KiB FIFO. Increase the queue clamp from 8 to 32. Wait for coprocessor work. Preserve the partial tail for the next compatible song.

5. Check natural advance before bypassing volume, DMA reset and queue initialization. Move the close sequence into `hook_eof_stop`. Redirect four branches and the internal RAM veneer to the same stop decision.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0B0470` | `EBFE3C13` → `EB0A4445` | BL `0x34158C` · `gapless.c:hook_mhit_parsed` |
| `0x0B2104` | `EBFFD20C` → `EB0A3D75` | BL `0x3416E0` · `gapless.c:hook_location_parsed` |
| `0x0D4BF0` | `EBFDC462` → `EB09B2EC` | BL `0x3417A8` · `gapless.c:hook_mfil_queue` |
| `0x10CD14` | `EB00E6B6` → `EB08E46D` | BL `0x345ED0` · `gapless.c:hook_set_vol` |
| `0x10CF00` | `EBFFF421` → `EB08E404` | BL `0x345F18` · `gapless.c:hook_dma_reset` |
| `0x10D304` | `EB00DA5D` → `EB08E316` | BL `0x345F64` · `gapless.c:hook_pcmq_reinit` |
| `0x10D39C` | `EBFC4E21` → `EB08E346` | BL `0x3460BC` · `gapless.c:hook_decode_loop` |
| `0x10D4B8` | `EB000234` → `EB08E2D8` | BL `0x346020` · `gapless.c:hook_eof_drain` |
| `0x10D4C0` | `EB000206` → `EB08E2E5` | BL `0x34605C` · `gapless.c:hook_eof_stop` |
| `0x10D4C4` | `E59600BC` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4C8` | `E28FE00C` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4CC` | `E5901000` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4D0` | `E5912008` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4D4` | `E0821001` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4D8` | `E1A0F001` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4DC` | `E59600C0` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4E0` | `E28FE00C` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4E4` | `E5901000` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4E8` | `E5912008` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4EC` | `E0821001` → `E1A00000` | `apply_patch.py:main` |
| `0x10D4F0` | `E1A0F001` → `E1A00000` | `apply_patch.py:main` |
| `0x10D548` | `EBFFC1F1` → `EB08E199` | BL `0x345BB4` · `gapless.c:hook_pre_advance` |
| `0x10DBC8` | `EA00004E` → `EA08E088` | B `0x345DF0` · `gapless.c:hook_10dd08` |
| `0x10DC68` | `0A000026` → `0A08E060` | B `0x345DF0` · `gapless.c:hook_10dd08` |
| `0x10DCB8` | `EA000012` → `EA08E04C` | B `0x345DF0` · `gapless.c:hook_10dd08` |
| `0x10DCDC` | `EA000009` → `EA08E043` | B `0x345DF0` · `gapless.c:hook_10dd08` |
| `0x11AEF8` | `EB0023B2` → `EB08ABD3` | BL `0x345E4C` · `gapless.c:hook_dma_is_stopped` |
| `0x141738` | `E3500008` → `E3500020` | `apply_patch.py:main` |
| `0x14173C` | `83A00008` → `83A00020` | `apply_patch.py:main` |
| `0x32DB18` | `0010DD08` → `00345DF0` | ptr `0x345DF0` · `gapless.c:hook_10dd08` |

### Settings / defaults

Built in. Turn Crossfade off when checking the gap.

### Measured effect

The Mini technical walkthrough, §1 Hardware Verification Results, reports a 440 Hz stereo AAC tone at 44.1 kHz split into two 10-second files. A headphone capture found a 199.5 ms dropout on stock and 0 ms detected on the patched v80 run. The detector counted gaps longer than 5 ms.

### Risks and limits

This is one join. Bad timing tags can trim music. Test seeks, skips, rate changes and the final track separately.

## About and view resources

### What you see

About shows the build. Now Playing has room for an album line.

### What the stock firmware does

The view callers below ask for the native About and metadata children.

### What Snappy changes

Call the original lookup first. After boot, substitute view `0x2633` for About and children `0x3312` for Now Playing. Return other results unchanged.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x049298` | `EB009900` → `EB0BE356` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |
| `0x061920` | `EB00375E` → `EB0B81B4` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |
| `0x061AE0` | `EB0036EE` → `EB0B8144` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |
| `0x06862C` | `EB001C1B` → `EB0B6671` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |
| `0x0DC1E8` | `EBFE4D2C` → `EB099782` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |
| `0x0DC2D8` | `EBFE4CF0` → `EB099746` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |
| `0x0DC3E4` | `EBFE4CAD` → `EB099703` | BL `0x341FF8` · `gapless.c:hook_get_view_res` |

### Settings / defaults

Release and XF2. Tools-only retains stock views.

### Measured effect

Seven calls share one entry in the release map.

### Risks and limits

The substitution depends on the supplied resource revision.

## Now Playing · nowplaying

### What you see

Title, artist and album scroll together. A liked song shows a star.

![Two metadata lines before and three lines plus a star after](images/mini-playing.png)

### What the stock firmware does

The native pane fits two lines. The lower panel at `0x1B0970` takes 41 pixels.

### What Snappy changes

Move the metadata top to 16. Reduce the lower panel to 29 pixels. Place three 15-pixel lines with one-pixel gaps. Compensate the progress, scrubber, volume and rating controls. Synchronize marquee reset and tick. Draw the nine-pixel star only on the active view.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x059548` | `EB01C8E2` → `EB0BA222` | BL `0x341DD8` · `gapless.c:hook_np_scroll_reset` |
| `0x07CB10` | `EB013B70` → `EB0B14EA` | BL `0x341EC0` · `gapless.c:hook_np_scroll_tick` |
| `0x0C8450` | `000BD464` → `003420B4` | ptr `0x3420B4` · `gapless.c:hook_lcd_blit` |
| `0x0C92E0` | `EB00097C` → `EB09E2BC` | BL `0x341DD8` · `gapless.c:hook_np_scroll_reset` |
| `0x1AEB9C` | `0000000F` → `00000003` | `apply_patch.py:main` |
| `0x1AEC50` | `0000000D` → `00000001` | `apply_patch.py:main` |
| `0x1AECFC` | `0000000D` → `00000001` | `apply_patch.py:main` |
| `0x1AEDA4` | `0000000F` → `00000003` | `apply_patch.py:main` |
| `0x1AEE58` | `00000008` → `00000003` | `apply_patch.py:main` |
| `0x1B08FC` | `FFFFFFFC` → `FFFFFFF0` | `apply_patch.py:main` |
| `0x1B0970` | `00000029` → `0000001D` | `apply_patch.py:main` |
| `0x1B09C0` | `00000014` → `00000010` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

The Mini 0.5.0 changelog reports 177 post-blit frames and 234 matching mid-scroll steps with zero pixel differences.

### Risks and limits

Check long titles, the shuffle icon and rating overlays. A stale star can leak into menus.

## Song Options · holdselect

### What you see

Hold Select for Like or Unlike, Browse Artist, Browse Album and Start Radio.

### What the stock firmware does

The timer at `0x0A8EBC` normally waits two seconds. The UI receives hold and release separately.

### What Snappy changes

Specialize the timer for Select. Post the hold and swallow its matching release. Bind the menu and resolve its resources. Route commands through the native event and script handlers. Refresh the rating after commit.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x02633C` | `00056D48` → `0031C6C4` | relative `0x3429DC` · `gapless.c:hook_nowplaying_event` |
| `0x03C858` | `EB021DA5` → `EB0C16C6` | BL `0x342378` · `gapless.c:hook_rating_commit` |
| `0x071C00` | `E92D407C` → `EA0B44CC` | B `0x342F38` · `gapless.c:hook_get_resource` |
| `0x07EEE4` | `EA011572` → `EA0B0EF4` | B `0x342ABC` · `gapless.c:hook_bind_menu` |
| `0x08C678` | `EB002D46` → `EB0ADB9A` | BL `0x3434E8` · `gapless.c:hook_run_tcmd` |
| `0x09026C` | `E1A0F00C` → `EA0ACAD1` | B `0x342DB8` · `gapless.c:hook_vm_native_call` |
| `0x0902B4` | `E1A0F00C` → `EA0ACABF` | B `0x342DB8` · `gapless.c:hook_vm_native_call` |
| `0x091E2C` | `EB00501C` → `EB0AC199` | BL `0x342498` · `gapless.c:hook_hold_post_event` |
| `0x0A8E28` | `EBFFF427` → `EB0A65C4` | BL `0x342540` · `gapless.c:hook_hw_key` |
| `0x0A8EBC` | `EBFFC683` → `EB0A66B7` | BL `0x3429A0` · `gapless.c:hook_hold_timer_start` |
| `0x168D8C` | `00091D70` → `003425E8` | ptr `0x3425E8` · `gapless.c:hook_ui_hold_event` |

### Settings / defaults

Settings → Hold Select defaults on. It uses bit 25 at Preferences + `0xB34`.

### Measured effect

The Select timeout is 500 ms in the hook. Drawing adds time.

### Risks and limits

Verify focus first. Short clicks must still start playback.

## Artist grouping and menu preferences · compilations

### What you see

Featured performers stay with the album artist. Albums within an artist sort by year. Optional categories start hidden.

### What the stock firmware does

The browse builder at `0x048DC8` rebuilds category lists. The native artist lookup uses track artist. The menu writer at `0x0C43AC` can discard extra bits.

### What Snappy changes

Capture metadata type 22 and fall back to track artist. Share the effective artist across comparisons and labels. Fold case and accents. Break year ties by album name. Cache unfiltered root lists until invalidation. Preserve extension bits and route new setting reads and clicks.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x048DC8` | `EB012B2A` → `EB0BEE4D` | BL `0x344704` · `gapless.c:hook_browse_begin` |
| `0x048E48` | `E1A0F00A` → `EB0BEF8D` | BL `0x344C84` · `gapless.c:hook_browse_get_str` |
| `0x048E78` | `EBFFDF97` → `EB0BEF83` | BL `0x344C8C` · `gapless.c:hook_browse_adj_cmp` |
| `0x048F58` | `EB023C84` → `EB0BF1E6` | BL `0x3456F8` · `gapless.c:hook_browse_end` |
| `0x04C654` | `EBFFD1A0` → `EB0BE46B` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C688` | `EB00A126` → `EB0BD0E4` | BL `0x340A20` · `gapless.c:hook_tr_get_eff_artist` |
| `0x04C6A8` | `EBFFD18B` → `EB0BE456` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C6FC` | `EBFFD176` → `EB0BE441` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C750` | `EBFFD161` → `EB0BE42C` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C7C8` | `EBFFD143` → `EB0BE40E` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci` |
| `0x06C408` | `EBFFFD04` → `EB0B64C1` | BL `0x345714` · `gapless.c:hook_get_artist_at_index` |
| `0x06D308` | `EBFFFFF8` → `EB0B5600` | BL `0x342B10` · `gapless.c:hook_get_menu_mask` |
| `0x06D314` | `EBFFED45` → `EB0B5636` | BL `0x342BF4` · `gapless.c:hook_get_menu_bit` |
| `0x06FF24` | `CA000073` → `CA0B4BAD` | B `0x342DE0` · `gapless.c:hook_setting_val_ext` |
| `0x086128` | `EBFF95BC` → `EB0AFD79` | BL `0x345714` · `gapless.c:hook_get_artist_at_index` |
| `0x0B0750` | `EBFE3B5B` → `EB0A4115` | BL `0x340BAC` · `gapless.c:hook_mhod_hdr` |
| `0x0B0A30` | `EBFE0245` → `EB0A4097` | BL `0x340C94` · `gapless.c:hook_mhod_skip` |
| `0x0B2164` | `EBFE65DB` → `EB0A3AA4` | BL `0x340BFC` · `gapless.c:hook_mhod_str_read` |
| `0x0BEAD0` | `EBFEB352` → `EB0A1B0F` | BL `0x345714` · `gapless.c:hook_get_artist_at_index` |
| `0x0C4388` | `EBFEA3D8` → `EB09F9E0` | BL `0x342B10` · `gapless.c:hook_get_menu_mask` |
| `0x0C4394` | `EBFE9125` → `EB09FA16` | BL `0x342BF4` · `gapless.c:hook_get_menu_bit` |
| `0x0C43AC` | `EAFFFFE9` → `EA09F9F6` | B `0x342B8C` · `gapless.c:hook_set_menu_mask` |
| `0x0C5260` | `CA000051` → `CA09F709` | B `0x342E8C` · `gapless.c:hook_setting_click_ext` |

### Settings / defaults

Podcasts, Composers and Audiobooks start hidden. Restore them in Settings.

### Measured effect

The Mini 0.5.0 changelog reports 308 → 262 artists after grouping. The 0.5.1 browse timer on 7,022 tracks measured 154–276 → 0.0–0.3 ms for warm list construction alone.

### Risks and limits

A stale cache can mix filtered and root rows. Check equal titles, missing years and compilations after reload.

## On-The-Go · nootg

### What you see

Playlists hides the temporary row.

### What the stock firmware does

The count at `0x0C8368` excludes the master playlist.

### What Snappy changes

Clamp before subtracting both hidden rows. Hold Select handles the gesture separately.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0C8368` | `E3500000` → `E3500002` | `apply_patch.py:main` |
| `0x0C8374` | `03A00001` → `B3A00002` | `apply_patch.py:main` |
| `0x0C8378` | `E2400001` → `E2400002` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

The count removes one additional row. No files are removed by this edit.

### Risks and limits

Back up saved playlists before sync.

## Five-star filter · liked

### What you see

Music → Liked tracks current five-star ratings.

### What the stock firmware does

The native query calls the same filter from several paths. Queue comparisons at `0x0BFEF8` and `0x0BFF98` do not distinguish the new mode.

### What Snappy changes

Filter on rating 100 at all six callers. Keep the filtered queue distinct. The shared resource hook at `0x071C00` supplies the Liked heading.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x046450` | `EB001865` → `EB0BFD0D` | BL `0x34588C` · `gapless.c:hook_filter_track` |
| `0x047A50` | `EB0012E5` → `EB0BF78D` | BL `0x34588C` · `gapless.c:hook_filter_track` |
| `0x0482E0` | `EB0010C1` → `EB0BF569` | BL `0x34588C` · `gapless.c:hook_filter_track` |
| `0x048E2C` | `EB000DEE` → `EB0BF296` | BL `0x34588C` · `gapless.c:hook_filter_track` |
| `0x04A7B8` | `EB00078B` → `EB0BEC33` | BL `0x34588C` · `gapless.c:hook_filter_track` |
| `0x04C4B0` | `EB00004D` → `EB0BE4F5` | BL `0x34588C` · `gapless.c:hook_filter_track` |
| `0x0BFEF8` | `EBFEB247` → `EB0A0D65` | BL `0x343494` · `gapless.c:hook_is_same_queue` |
| `0x0BFF98` | `EBFEB21F` → `EB0A0D3D` | BL `0x343494` · `gapless.c:hook_is_same_queue` |

### Settings / defaults

Built in.

### Measured effect

The Mini 0.5.1 changelog records a 52-frame idle and playing sweep with no star leaks.

### Risks and limits

Unliking a song can change the current row. Recheck before another action.

## Shuffle Liked · shuffleliked

### What you see

Main starts a shuffled queue of five-star songs.

![Mini Main before and after, with Shuffle Liked and Recently Added](images/mini-main.png)

### What the stock firmware does

Command `0x1C06` shuffles the full library through the dispatcher at `0x08C678`.

### What Snappy changes

`gapless.c:hook_run_tcmd` sets the Liked filter, invalidates browse caches and reuses Shuffle Songs. The Hold Select table gives its entry and the resource lookup at `0x071C00`.

### Settings / defaults

Available from Main. Use Settings → Main Menu for visibility.

### Measured effect

No isolated start time was recorded.

### Risks and limits

An empty Liked list cannot supply tracks.

## Recently Added

### What you see

Main lists newly imported albums.

### What the stock firmware does

The normal Albums command at `0x08C678` uses library order.

### What Snappy changes

`gapless.c:hook_run_tcmd` selects recent mode and calls command `0x1E56`. The browse completion hook at `0x048F58` ranks albums by their newest track date at record + `0x68`. Use album order for ties and keep 15 groups.

### Settings / defaults

On by default. Settings → Main Menu uses bit 31.

### Measured effect

The Mini 0.5.2 changelog reports 148.8 ms for a warm settled Main → Recently Added transition on 7,022 tracks.

### Risks and limits

Reimporting a track can move the entire album.

## Sound Check · loudness

### What you see

Ordered album tracks retain their relative levels.

### What the stock firmware does

The player applies track gain at `0x0A3ECC`.

### What Snappy changes

Use duration-weighted album power for album order. Keep track gain for mixed playback. Check Shuffle separately from Repeat.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0A3ECC` | `EB00C5F9` → `EB0A74EE` | BL `0x34128C` · `gapless.c:hook_set_soundcheck` |

### Settings / defaults

Follows Settings → Sound Check.

### Measured effect

The Mini 0.5.0 playback check read 1 at preference offset `0xB16`. It verified enablement only.

### Risks and limits

Missing or inconsistent gain data can cause volume jumps.

## Legacy overlap · crossfade

### What you see

Unrelated songs can overlap for two seconds.

### What the stock firmware does

The track start at `0x0A3E9C` has no overlap decision.

### What Snappy changes

Evaluate the next item. Skip continuous album joins. Allocate up to 384,000 bytes for stereo PCM and mix with equal-power gains.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0A3E9C` | `EB00C5ED` → `EB0A75B8` | BL `0x341584` · `gapless.c:hook_xfade_track_start` |

### Settings / defaults

Settings → Crossfade defaults off. It uses bit 26.

### Measured effect

The Mini 0.5.0 live counters recorded one capture and one mix for a noncontinuous pair. The album test recorded zero captures and zero mixes.

### Risks and limits

Try short tracks and early skips at low volume. This path is separate from XF2.

## Start Radio · radio

### What you see

Options can start a station from the library.

### What the stock firmware does

The resource lookup at `0x071C00` and event path at `0x168D8C` have no local station command.

### What Snappy changes

Reuse the Hold Select hooks. `gapless.c:radio_start_from_tr` scores candidates from the seed track and spaces artists.

### Settings / defaults

Settings → Start Radio defaults on. It uses bit 27.

### Measured effect

The queue target is 50 tracks. No selection latency was recorded.

### Risks and limits

A small library or missing tags can limit variety.

## Menu motion · fastslide

### What you see

Menus settle sooner.

### What the stock firmware does

The call at `0x0D5ACC` passes slide timing to `0x0D5958`. The LCD can receive identical frames.

### What Snappy changes

Cap the interval at 15 ms and duration at 60 ms. The Now Playing LCD hook at `0x0C8450` skips offscreen work and hashes full body updates to avoid redundant transfers.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0D5ACC` | `EBFFFFA1` → `EB09B09D` | BL `0x341D48` · `gapless.c:hook_slide_to_view` |

### Settings / defaults

Settings → Fast Slide defaults on. It uses bit 22.

### Measured effect

The Mini 0.5.2 changelog timed warm settled opens on 7,022 tracks excluding battery blink. Main → Music took 507.3 → 131.6 ms. Music → Albums took 914.1 → 144.4 ms including browse caching.

### Risks and limits

Check rapid reversals and transient highlights. These times include other patches.

## USB controls · live_fb

### What you see

A host can read the screen, inspect state and send keys.

### What the stock firmware does

Boot creates a task at `0x0887C4`. SCSI at `0x0A7984` normally handles storage. Endpoint flush loops can stall.

### What Snappy changes

Initialize state before forwarding task creation. Intercept vendor requests. Share the UI and LCD pointers listed above. Bound bus reset, endpoint wait and setup handling in the full image.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0887C4` | `EB004057` → `EB0AE54B` | BL `0x341CF8` · `gapless.c:hook_boot_init` |
| `0x0A7984` | `EB01AD44` → `EB0A67C6` | BL `0x3418A4` · `gapless.c:hook_scsi_exec` |
| `0x110330` | `E590204C` → `EA08DC1A` | B `0x3473A0` · `gapless.c:hook_usb_bus_reset_flush` |
| `0x116918` | `E594106C` → `E1A00004` | `apply_patch.py:main` |
| `0x11691C` | `E5910000` → `EB08C2F6` | BL `0x3474FC` · `gapless.c:hook_usb_ep_flush_wait` |
| `0x116920` | `E3500000` → `E8BD8038` | `apply_patch.py:main` |
| `0x116924` | `1AFFFFFC` → `E1A00000` | `apply_patch.py:main` |
| `0x154C20` | `E590106C` → `EA07CA52` | B `0x347570` · `gapless.c:hook_usb_ep0_setup_flush_wait` |

### Settings / defaults

Enabled by the build script. Use [Mini tools](tools.md#mini) on a trusted host.

### Measured effect

The reader collects 3,960 bytes in chunks up to 64 bytes. No recovery time is guaranteed.

### Risks and limits

Never send input during sync. A timeout leaves the command outcome uncertain.

## Overlay identity

### What you see

The host can distinguish scrub from volume and rating controls.

### What the stock firmware does

The same Now Playing pane can have different focused children. The handler at `0x0A7984` has no overlay report.

### What Snappy changes

Compile `overlay_snapshot.inc` into `gapless.c:hook_scsi_exec`. Check focus, pending input and the active view before publishing identity. XF2 also refreshes state in `host_refresh_overlay`. This uses the existing SCSI site.

### Settings / defaults

Enabled in the three profiles.

### Measured effect

The snapshot uses 255 for unknown mode. It is a state check, not a latency measurement.

### Risks and limits

Unknown or stale state cannot authorize a wheel action.

## Tools-only image

### What you see

The native menus and playback remain available with USB controls.

### What the stock firmware does

The five sites below start tasks, handle storage, schedule a slide, receive UI events and submit LCD updates.

### What Snappy changes

Build with live_fb and overlay identity alone. Observe slide timing without shortening it. Keep the stock About screen and decoder.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0887C4` | `EB004057` → `EB0ADB6B` | BL `0x33F578` · `gapless.c:hook_boot_init` |
| `0x0A7984` | `EB01AD44` → `EB0A5DCB` | BL `0x33F0B8` · `gapless.c:hook_scsi_exec` |
| `0x0C8450` | `000BD464` → `0033F6DC` | ptr `0x33F6DC` · `gapless.c:hook_lcd_blit` |
| `0x0D5ACC` | `EBFFFFA1` → `EB09A6CE` | BL `0x33F60C` · `gapless.c:hook_slide_to_view` |
| `0x168D8C` | `00091D70` → `0033F82C` | ptr `0x33F82C` · `gapless.c:hook_ui_hold_event` |

### Settings / defaults

Separate output at `build/mini/tools/image.img`.

### Measured effect

The build log reports a 4,572-byte blob and padded OS end `0x340200`. Comparing the stock OS prefix finds five changed words.

### Risks and limits

Track telemetry is limited. This image cannot arm XF2.

## Experimental mixer · XF2

### What you see

**Status — awaiting supervised hang test.** The test build separates decoding, buffering and rendering. It can hang.

### What the stock firmware does

The native setup at `0x10CC4C` and processor yield paths coordinate playback. IRQ dispatch starts at `0x1582E8`.

### What Snappy changes

Run `firmware/mini/build.sh xf2`. The linker places writable state at `0x34C800`. The interworking pass fixes ARM calls. Hook setup, processor handoff, queue access, mixing and clocks. Observe timer delivery and chain to `0x1582EC`. Bound the copied reset routine’s poll on the chip-ID 0x32 path. The table lists additional edits. Relocated shared hooks follow below.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x001000` | `E1A00000` → `E3A02801` | `apply_patch.py:main` |
| `0x00101C` | `0AFFFFFC` → `0A000003` | `apply_patch.py:main` |
| `0x00102C` | `E1A00000` → `EA000006` | `apply_patch.py:main` |
| `0x001030` | `E1A00000` → `E2522001` | `apply_patch.py:main` |
| `0x001034` | `E1A00000` → `1AFFFFF6` | `apply_patch.py:main` |
| `0x001038` | `E1A00000` → `EAFFFFF8` | `apply_patch.py:main` |
| `0x0642C8` | `E59F1010` → `EA0B7D23` | B `0x34375C` · `xfade2_watch.h:hook_xf2_cache` |
| `0x078F88` | `EBFFF8BB` → `EB0B4504` | BL `0x34A3A0` · `gapless.c:hook_ui_receive` |
| `0x0949BC` | `EB00CB49` → `EB0ABE20` | BL `0x344244` · `gapless.c:hook_host_timer_init` |
| `0x10B15C` | `EBFDB326` → `EA08E1AD` | B `0x343818` · `xfade2_watch.h:hook_xf2_cpu_yield` |
| `0x10B198` | `E580B004` → `EA08E1A9` | B `0x343844` · `xfade2_watch.h:hook_xf2_cop_yield` |
| `0x10B1AC` | `1AFFFFEC` → `EA08E1B2` | B `0x34387C` · `xfade2_watch.h:hook_xf2_cop_resume` |
| `0x10CC4C` | `E92D4FF0` → `EA08EE1E` | B `0x3484CC` · `xfade2_firmware.h:hook_xf2_setup` |
| `0x110930` | `E5940008` → `EA08DDF9` | B `0x34811C` · `xfade2_firmware.h:hook_xf2_cop_publish` |
| `0x129F30` | `EBFFC430` → `EB08793A` | BL `0x348420` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A010` | `EBFFC3F8` → `EB087902` | BL `0x348420` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A110` | `EBFFC3B8` → `EB0878C2` | BL `0x348420` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A150` | `EBFFC391` → `EB0878B5` | BL `0x34842C` · `xfade2_firmware.h:hook_xf2_peek` |
| `0x141548` | `E59F3024` → `EA081B2E` | B `0x348208` · `xfade2_firmware.h:hook_xf2_sc_alt` |
| `0x14157C` | `E92D4070` → `EA081B19` | B `0x3481E8` · `xfade2_firmware.h:hook_xf2_sc` |
| `0x146498` | `E1D110B0` → `EB080772` | BL `0x348268` · `xfade2_firmware.h:hook_xf2_alt_load` |
| `0x14E764` | `E590106C` → `EA07D45A` | B `0x3438D4` · `xfade2_watch.h:hook_xf2_relocate` |
| `0x14EC48` | `EBFF4622` → `EB07E5DD` | BL `0x3483C4` · `xfade2_firmware.h:hook_xf2_release` |
| `0x14EFC4` | `E5910000` → `EB07D234` | BL `0x34389C` · `xfade2_watch.h:hook_xf2_flush` |
| `0x14F010` | `E5910000` → `EB07D228` | BL `0x3438B8` · `xfade2_watch.h:hook_xf2_prime` |
| `0x151324` | `E59400E0` → `EB07DBD7` | BL `0x348288` · `xfade2_firmware.h:hook_xf2_wait` |
| `0x151348` | `EBFB3E4E` → `EA07DBD4` | B `0x3482A0` · `xfade2_firmware.h:hook_xf2_acquire` |
| `0x151360` | `EBFEEDBF` → `EB07DBDB` | BL `0x3482D4` · `xfade2_firmware.h:hook_xf2_process` |
| `0x1513E4` | `EBFFD0B2` → `EB07DC1C` | BL `0x34845C` · `xfade2_firmware.h:hook_xf2_aux` |
| `0x1513F8` | `EBFF241D` → `EB07DC0E` | BL `0x348438` · `xfade2_firmware.h:hook_xf2_pack_format` |
| `0x151468` | `EBFF3C22` → `EB07DB9A` | BL `0x3482D8` · `xfade2_firmware.h:hook_xf2_clock` |
| `0x15146C` | `E3A00000` → `EA07DBCE` | B `0x3483AC` · `xfade2_firmware.h:hook_xf2_done` |
| `0x1582E8` | `E24EE004` → `EA07ACBA` | B `0x3435D8` · `xfade2_watch.h:hook_xf2_irq` |
| `0x168DA4` | `000D20DC` → `00344294` | ptr `0x344294` · `gapless.c:hook_host_timer` |

### Settings / defaults

Experimental only. The supervisor requires recent timer activity before host arming. It leaves the piezo timer alone.

### Measured effect

The supervisor uses independent three-second deadlines. Removing USB power cancels the active USB deadline.

### Risks and limits

An earlier supervisor reset the player but USB reattachment remained unresolved. The revised reset path has only been checked offline. Do not run unattended.

## Supervised fault injection · XHNG

### What you see

The test can deliberately stall a subsystem to check recovery.

### What the stock firmware does

The SCSI call at `0x0A7984` normally has no deliberate hang command.

### What Snappy changes

`gapless.c:hook_scsi_exec` accepts a single pending case when armed. `xfade2_watch.h:xf2_trip` records the cause and clears authorization. The shared table gives the XF2 SCSI entry.

The supervisor now uses the same `STOCK_REBOOT` dispatcher at `0x000F74` as REBT. The old path wrote the reset register and could restart the resident OS at address zero while hardware reset was pending. The new path masks interrupts, saves the fault and clears authorization before calling stock. The stock dispatcher selects the reset sequence by chip ID. If it returns, the linked image waits at `0x34294C`. There is no jump to zero.

Check the candidate without opening USB.

```sh
python3 tools/mini/mini_xf2_hang_test.py --check-image build/mini/xf2/image.img
```

The expected SHA-256 is `37b14d08cd1f7daf08aad43aed459b3255ed8e8ccba6cc99d513c191b04a2ff2`. This checks a local file only. It cannot identify the running image or authorize a hardware test.

### Settings / defaults

Unarmed at boot. See the [supervised procedure](tools.md#experimental-xf2-and-xhng).

### Measured effect

The host allows 60 seconds for a new USB generation, matching retained fault and unarmed idle Main. A logo alone does not pass.

### Risks and limits

A failed reset may require manual recovery. Never retry automatically.

<details>
<summary>Shared hooks relocated in XF2</summary>

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x02633C` | `00056D48` → `0031EBA8` | relative `0x344EC0` · `gapless.c:hook_nowplaying_event` |
| `0x03C858` | `EB021DA5` → `EB0C204E` | BL `0x344998` · `gapless.c:hook_rating_commit` |
| `0x046450` | `EB001865` → `EB0C0340` | BL `0x347158` · `gapless.c:hook_filter_track` |
| `0x047A50` | `EB0012E5` → `EB0BFDC0` | BL `0x347158` · `gapless.c:hook_filter_track` |
| `0x0482E0` | `EB0010C1` → `EB0BFB9C` | BL `0x347158` · `gapless.c:hook_filter_track` |
| `0x048DC8` | `EB012B2A` → `EB0BF54F` | BL `0x34630C` · `gapless.c:hook_browse_begin` |
| `0x048E2C` | `EB000DEE` → `EB0BF8C9` | BL `0x347158` · `gapless.c:hook_filter_track` |
| `0x048E48` | `E1A0F00A` → `EB0BF68F` | BL `0x34688C` · `gapless.c:hook_browse_get_str` |
| `0x048E78` | `EBFFDF97` → `EB0BF685` | BL `0x346894` · `gapless.c:hook_browse_adj_cmp` |
| `0x048F58` | `EB023C84` → `EB0BF819` | BL `0x346FC4` · `gapless.c:hook_browse_end` |
| `0x049298` | `EB009900` → `EB0BECBF` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x04A7B8` | `EB00078B` → `EB0BF266` | BL `0x347158` · `gapless.c:hook_filter_track` |
| `0x04C4B0` | `EB00004D` → `EB0BEB28` | BL `0x347158` · `gapless.c:hook_filter_track` |
| `0x04C654` | `EBFFD1A0` → `EB0BEA9E` | BL `0x3470D4` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C688` | `EB00A126` → `EB0BDCA3` | BL `0x34391C` · `gapless.c:hook_tr_get_eff_artist` |
| `0x04C6A8` | `EBFFD18B` → `EB0BEA89` | BL `0x3470D4` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C6FC` | `EBFFD176` → `EB0BEA74` | BL `0x3470D4` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C750` | `EBFFD161` → `EB0BEA5F` | BL `0x3470D4` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C7C8` | `EBFFD143` → `EB0BEA41` | BL `0x3470D4` · `gapless.c:hook_utf16_cmp_ci` |
| `0x059548` | `EB01C8E2` → `EB0BAB89` | BL `0x344374` · `gapless.c:hook_np_scroll_reset` |
| `0x061920` | `EB00375E` → `EB0B8B1D` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x061AE0` | `EB0036EE` → `EB0B8AAD` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x06862C` | `EB001C1B` → `EB0B6FDA` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x06C408` | `EBFFFD04` → `EB0B6AF4` | BL `0x346FE0` · `gapless.c:hook_get_artist_at_index` |
| `0x06D308` | `EBFFFFF8` → `EB0B5F39` | BL `0x344FF4` · `gapless.c:hook_get_menu_mask` |
| `0x06D314` | `EBFFED45` → `EB0B5F6F` | BL `0x3450D8` · `gapless.c:hook_get_menu_bit` |
| `0x06FF24` | `CA000073` → `CA0B54E6` | B `0x3452C4` · `gapless.c:hook_setting_val_ext` |
| `0x071C00` | `E92D407C` → `EA0B4E05` | B `0x34541C` · `gapless.c:hook_get_resource` |
| `0x07CB10` | `EB013B70` → `EB0B1E52` | BL `0x344460` · `gapless.c:hook_np_scroll_tick` |
| `0x07EEE4` | `EA011572` → `EA0B182D` | B `0x344FA0` · `gapless.c:hook_bind_menu` |
| `0x086128` | `EBFF95BC` → `EB0B03AC` | BL `0x346FE0` · `gapless.c:hook_get_artist_at_index` |
| `0x0887C4` | `EB004057` → `EB0AFE1C` | BL `0x34803C` · `gapless.c:hook_boot_init` |
| `0x08C678` | `EB002D46` → `EB0AE4D2` | BL `0x3459C8` · `gapless.c:hook_run_tcmd` |
| `0x09026C` | `E1A0F00C` → `EA0AD40A` | B `0x34529C` · `gapless.c:hook_vm_native_call` |
| `0x0902B4` | `E1A0F00C` → `EA0AD3F8` | B `0x34529C` · `gapless.c:hook_vm_native_call` |
| `0x091E2C` | `EB00501C` → `EB0ACB21` | BL `0x344AB8` · `gapless.c:hook_hold_post_event` |
| `0x0A3E9C` | `EB00C5ED` → `EB0A80E6` | BL `0x34423C` · `gapless.c:hook_xfade_track_start` |
| `0x0A3ECC` | `EB00C5F9` → `EB0A800F` | BL `0x343F10` · `gapless.c:hook_set_soundcheck` |
| `0x0A7984` | `EB01AD44` → `EB0A847F` | BL `0x348B88` · `gapless.c:hook_scsi_exec` |
| `0x0A8E28` | `EBFFF427` → `EB0A6F4C` | BL `0x344B60` · `gapless.c:hook_hw_key` |
| `0x0A8EBC` | `EBFFC683` → `EB0A6FF0` | BL `0x344E84` · `gapless.c:hook_hold_timer_start` |
| `0x0B0470` | `EBFE3C13` → `EB0A5D9B` | BL `0x347AE4` · `gapless.c:hook_mhit_parsed` |
| `0x0B0750` | `EBFE3B5B` → `EB0A5CCF` | BL `0x347A94` · `gapless.c:hook_mhod_hdr` |
| `0x0B0A30` | `EBFE0245` → `EB0A4C42` | BL `0x343B40` · `gapless.c:hook_mhod_skip` |
| `0x0B2104` | `EBFFD20C` → `EB0A56CD` | BL `0x347C40` · `gapless.c:hook_location_parsed` |
| `0x0B2164` | `EBFE65DB` → `EB0A464F` | BL `0x343AA8` · `gapless.c:hook_mhod_str_read` |
| `0x0BEAD0` | `EBFEB352` → `EB0A2142` | BL `0x346FE0` · `gapless.c:hook_get_artist_at_index` |
| `0x0BFEF8` | `EBFEB247` → `EB0A169D` | BL `0x345974` · `gapless.c:hook_is_same_queue` |
| `0x0BFF98` | `EBFEB21F` → `EB0A1675` | BL `0x345974` · `gapless.c:hook_is_same_queue` |
| `0x0C4388` | `EBFEA3D8` → `EB0A0319` | BL `0x344FF4` · `gapless.c:hook_get_menu_mask` |
| `0x0C4394` | `EBFE9125` → `EB0A034F` | BL `0x3450D8` · `gapless.c:hook_get_menu_bit` |
| `0x0C43AC` | `EAFFFFE9` → `EA0A032F` | B `0x345070` · `gapless.c:hook_set_menu_mask` |
| `0x0C5260` | `CA000051` → `CA0A0042` | B `0x345370` · `gapless.c:hook_setting_click_ext` |
| `0x0C8450` | `000BD464` → `00344658` | ptr `0x344658` · `gapless.c:hook_lcd_blit` |
| `0x0C92E0` | `EB00097C` → `EB09EC23` | BL `0x344374` · `gapless.c:hook_np_scroll_reset` |
| `0x0D4BF0` | `EBFDC462` → `EB09CC44` | BL `0x347D08` · `gapless.c:hook_mfil_queue` |
| `0x0D5ACC` | `EBFFFFA1` → `EB09B9FC` | BL `0x3442C4` · `gapless.c:hook_slide_to_view` |
| `0x0DC1E8` | `EBFE4D2C` → `EB09A0EB` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x0DC2D8` | `EBFE4CF0` → `EB09A0AF` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x0DC3E4` | `EBFE4CAD` → `EB09A06C` | BL `0x34459C` · `gapless.c:hook_get_view_res` |
| `0x10CD14` | `EB00E6B6` → `EB08EC5B` | BL `0x347E88` · `gapless.c:hook_set_vol` |
| `0x10CF00` | `EBFFF421` → `EB08EBF2` | BL `0x347ED0` · `gapless.c:hook_dma_reset` |
| `0x10D304` | `EB00DA5D` → `EB08EB04` | BL `0x347F1C` · `gapless.c:hook_pcmq_reinit` |
| `0x10D39C` | `EBFC4E21` → `EB08F3BE` | BL `0x34A29C` · `gapless.c:hook_decode_loop` |
| `0x10D4B8` | `EB000234` → `EB08EAD0` | BL `0x348000` · `gapless.c:hook_eof_drain` |
| `0x10D4C0` | `EB000206` → `EB08F52B` | BL `0x34A974` · `gapless.c:hook_eof_stop` |
| `0x10D548` | `EBFFC1F1` → `EB08F468` | BL `0x34A6F0` · `gapless.c:hook_pre_advance` |
| `0x10DBC8` | `EA00004E` → `EA08E897` | B `0x347E2C` · `gapless.c:hook_10dd08` |
| `0x10DC68` | `0A000026` → `0A08E86F` | B `0x347E2C` · `gapless.c:hook_10dd08` |
| `0x10DCB8` | `EA000012` → `EA08E85B` | B `0x347E2C` · `gapless.c:hook_10dd08` |
| `0x10DCDC` | `EA000009` → `EA08E852` | B `0x347E2C` · `gapless.c:hook_10dd08` |
| `0x110330` | `E590204C` → `EA08DCCA` | B `0x347660` · `gapless.c:hook_usb_bus_reset_flush` |
| `0x11691C` | `E5910000` → `EB08C3D0` | BL `0x347864` · `gapless.c:hook_usb_ep_flush_wait` |
| `0x11AEF8` | `EB0023B2` → `EB08B1A2` | BL `0x347588` · `gapless.c:hook_dma_is_stopped` |
| `0x154C20` | `E590106C` → `EA07CB33` | B `0x3478F4` · `gapless.c:hook_usb_ep0_setup_flush_wait` |
| `0x168D8C` | `00091D70` → `00344C08` | ptr `0x344C08` · `gapless.c:hook_ui_hold_event` |
| `0x32DB18` | `0010DD08` → `00347E2C` | ptr `0x347E2C` · `gapless.c:hook_10dd08` |

</details>
