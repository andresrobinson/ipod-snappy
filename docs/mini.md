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

**Four Stage 1 cases recovered hands-free. Fault retention and the new AAC case await hardware review.** The test build separates decoding, buffering and rendering. It can hang.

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
| `0x0642C8` | `E59F1010` → `EA0B7D2E` | B `0x343788` · `xfade2_watch.h:hook_xf2_cache` |
| `0x078F88` | `EBFFF8BB` → `EB0B44EF` | BL `0x34A34C` · `gapless.c:hook_ui_receive` |
| `0x0949BC` | `EB00CB49` → `EB0ABEA6` | BL `0x34445C` · `gapless.c:hook_host_timer_init` |
| `0x10B15C` | `EBFDB326` → `EA08E1B8` | B `0x343844` · `xfade2_watch.h:hook_xf2_cpu_yield` |
| `0x10B198` | `E580B004` → `EA08E1B4` | B `0x343870` · `xfade2_watch.h:hook_xf2_cop_yield` |
| `0x10B1AC` | `1AFFFFEC` → `EA08E1BD` | B `0x3438A8` · `xfade2_watch.h:hook_xf2_cop_resume` |
| `0x10CC4C` | `E92D4FF0` → `EA08EE06` | B `0x34846C` · `xfade2_firmware.h:hook_xf2_setup` |
| `0x110930` | `E5940008` → `EA08DDE1` | B `0x3480BC` · `xfade2_firmware.h:hook_xf2_cop_publish` |
| `0x129F30` | `EBFFC430` → `EB087922` | BL `0x3483C0` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A010` | `EBFFC3F8` → `EB0878EA` | BL `0x3483C0` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A110` | `EBFFC3B8` → `EB0878AA` | BL `0x3483C0` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A150` | `EBFFC391` → `EB08789D` | BL `0x3483CC` · `xfade2_firmware.h:hook_xf2_peek` |
| `0x141548` | `E59F3024` → `EA081B16` | B `0x3481A8` · `xfade2_firmware.h:hook_xf2_sc_alt` |
| `0x14157C` | `E92D4070` → `EA081B01` | B `0x348188` · `xfade2_firmware.h:hook_xf2_sc` |
| `0x146498` | `E1D110B0` → `EB08075A` | BL `0x348208` · `xfade2_firmware.h:hook_xf2_alt_load` |
| `0x14E764` | `E590106C` → `EA07D465` | B `0x343900` · `xfade2_watch.h:hook_xf2_relocate` |
| `0x14EC48` | `EBFF4622` → `EB07E5C5` | BL `0x348364` · `xfade2_firmware.h:hook_xf2_release` |
| `0x14EFC4` | `E5910000` → `EB07D23F` | BL `0x3438C8` · `xfade2_watch.h:hook_xf2_flush` |
| `0x14F010` | `E5910000` → `EB07D233` | BL `0x3438E4` · `xfade2_watch.h:hook_xf2_prime` |
| `0x151324` | `E59400E0` → `EB07DBBF` | BL `0x348228` · `xfade2_firmware.h:hook_xf2_wait` |
| `0x151348` | `EBFB3E4E` → `EA07DBBC` | B `0x348240` · `xfade2_firmware.h:hook_xf2_acquire` |
| `0x151360` | `EBFEEDBF` → `EB07DBC3` | BL `0x348274` · `xfade2_firmware.h:hook_xf2_process` |
| `0x1513E4` | `EBFFD0B2` → `EB07DC04` | BL `0x3483FC` · `xfade2_firmware.h:hook_xf2_aux` |
| `0x1513F8` | `EBFF241D` → `EB07DBF6` | BL `0x3483D8` · `xfade2_firmware.h:hook_xf2_pack_format` |
| `0x151468` | `EBFF3C22` → `EB07DB82` | BL `0x348278` · `xfade2_firmware.h:hook_xf2_clock` |
| `0x15146C` | `E3A00000` → `EA07DBB6` | B `0x34834C` · `xfade2_firmware.h:hook_xf2_done` |
| `0x1582E8` | `E24EE004` → `EA07ACBD` | B `0x3435E4` · `xfade2_watch.h:hook_xf2_irq` |
| `0x168DA4` | `000D20DC` → `003444AC` | ptr `0x3444AC` · `gapless.c:hook_host_timer` |

### Settings / defaults

Experimental only. The supervisor requires recent timer activity before host arming. It leaves the piezo timer alone.

### Measured effect

The supervisor uses independent three-second deadlines and a one-second limit for AAC frame publication. Removing USB power cancels the active USB deadline.

### Risks and limits

Stage 1 established USB reattachment for four injected stalls on the previous build. A stopped CPU clock or blocked IRQ delivery can prevent detection. Do not run unattended.

## Supervised fault injection · XHNG

### What you see

The test can deliberately stall a subsystem to check recovery.

### What the stock firmware does

The SCSI call at `0x0A7984` normally has no deliberate hang command.

### What Snappy changes

`gapless.c:hook_scsi_exec` accepts a single pending case when armed. `xfade2_watch.h:xf2_trip` records the cause and clears authorization. The shared table gives the XF2 SCSI entry.

The supervisor masks interrupts, saves the fault, revokes authorization and calls the stock REBT dispatcher at `0x000F74`. The direct path writes DEV_RS at `0x000F88`. For chip ID byte `0x32`, `0x001064` leads to the copy of `0x000F9C..0x00139B` into `0x40000400..0x400007FF`. The relocated store from `0x001028` requests reset. If stock returns, the handler waits at `0x342958`.

### Supervised Stage 1, December 20, 13:30–13:55

On `37b14d08cd1f7daf08aad43aed459b3255ed8e8ccba6cc99d513c191b04a2ff2`, **all four required stalls recovered hands-free**. Times are seconds from injection. The host followed USB enumeration and used `boot()` on the USB screen. Each run reached unarmed idle Main. The safety goal was met. Each strict diagnostic check failed.

| Case | USB drop | Reappeared | USB screen | Expected → reported cause |
|---|---:|---:|---:|---|
| 3 decoder | 3.23 | 24.15 | 26.47 | 3 → 0 |
| 1 IRQ mask | 3.26 | 24.17 | 26.53 | 1 → 0 |
| 2 worker wait | 3.22 | 24.13 | 26.20 | 2 → 0 |
| 4 USB | 3.02 | 23.94 | 26.24 | 4 → 0 |

### GAP A · Reset cause

The old store at `0x342930` put `0x5846E000 | cause` in uncached SDRAM at `0x1038EFE4`, shared with playback stages. NOLOAD only excludes the word from the linked image. OSOS ends at `0x34C800`, the patch clears `[0x34C800,0x379708)`, and the stock data copy at `0x02002C` starts at `0x10390004`. The linked test also seeds the old word and verifies that the stock scatter loader leaves it intact. The loss is bounded by the pre-REBT store and the post-boot XF2S read. The logs lack an intermediate RAM sample, so they cannot distinguish SDRAM loss, a loader overwrite or a later stage write.

The candidate writes the tag at `0x342940` through the stock IRAM mailbox accessor `0x000944`. Its chip check at `0x0005FC` selects `0x4001FF34` for ID byte `0x32` and `0x40017F34` otherwise. Stock writes boot mode at +0 and status at +8 (`0x00090C`, `0x00089C`), reads system information at +0x18 and settings at +0x20, clears events at +0x2C (`0x0DD6F0`) and writes +0x30 at `0x0B38C0`. No OSOS caller of that accessor uses +0x34. The reset copy is disjoint.

The boot hook at `0x0887C4` reads once, accepts only the tag with causes 1–22, copies a valid word to `0x1034C7B4` and clears the consumed slot. There is no polling, allocation, disk I/O or authorization from retained data. Invalid or absent data means zero. The separate copy survives playback stage writes until the next successful arm. XF2S word 11 (byte 44) uses bit 7 as the fault marker and bits 1–6 for the cause. Bit 0 and the upper counters remain intact. The host always reports `last_fault`.

### GAP B · COP sleep and playback

At idle Main, `0x12` timed out with responsive UI, `armed=1` and arm stage 4. The lead used REBT to disarm. Idle needs no decoded frames. The request waits for the COP sleep store at `0x10B198`, where the hook publishes the start time before looping. The normal exit at `0x10B1AC` clears it. With no entry there is no deadline. A genuine stuck entry should still trip after three seconds. The idle result is compatible with an unused path and proves neither injection nor playback protection.

For active native AAC, the CPU needs the COP ready counter at `0x110938` to advance. Without it the producer stops receiving frames and queued audio drains. Test-only `0x16` waits for the real COP (ID `0xAA`) at `0x110930` with supervision live and the native source active. It stalls before cache writeback and ready publication. The CPU IRQ checks the uncached timestamp every 50 ms and trips cause 22 after one second, ahead of the general worker and decoder limits. A normal publication clears its timestamp. Earlier stalls remain covered by worker and decoder progress checks. An idle or unsupported track cannot exercise this case.

### Offline verification and limits

```sh
firmware/mini/build.sh xf2
python3 tools/mini/mini_xf2_hang_test.py --check-image build/mini/xf2/image.img
python3 tests/mini/check_xf2_reset.py
```

The candidate SHA-256 is `fc5a24320a7ed4fa5a3d55cde70b25054a10fd7605b7c484bc6fea58f446abd4`. The XF2 filter keeps its ARM entry and uses a Thumb body to fit the fixed slot. The payload ends at `0x34C7C0`, leaving 64 bytes. All 105 changed words before the payload are relocated hooks in the tables. The published images are unchanged.

The optional Unicorn 2.1 check executes both reset paths, stock scatter loading at `0x01FF64`, the event clear, boot hook and XF2S response with the old SDRAM word erased. It tests invalid tags, consumption on a second boot and the COP deadline across timer wrap. **The external loader is absent from this model.** Hardware preservation of +0x34 is still unverified. Require a supervised strict cause match before closing GAP A.

### Settings and recovery

Unarmed at boot. See the [supervised procedure](tools.md#experimental-xf2-and-xhng). Allow 60 seconds for injection and disconnect, then 90 seconds for recovery across up to three new generations. PASS requires hands-free return to ready idle Main with no authorization or pending request and the matching fault. For older images only, `--recovery-only` warns on a cause mismatch. A manual reset invalidates the run. Stop on failure and never retry automatically.

<details>
<summary>Shared hooks relocated in XF2</summary>

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x02633C` | `00056D48` → `0031EDC8` | relative `0x3450E0` · `gapless.c:hook_nowplaying_event` |
| `0x03C858` | `EB021DA5` → `EB0C20D4` | BL `0x344BB0` · `gapless.c:hook_rating_commit` |
| `0x046450` | `EB001865` → `EB0C03CB` | BL `0x347384` · `gapless.c:hook_filter_track` |
| `0x047A50` | `EB0012E5` → `EB0BFE4B` | BL `0x347384` · `gapless.c:hook_filter_track` |
| `0x0482E0` | `EB0010C1` → `EB0BFC27` | BL `0x347384` · `gapless.c:hook_filter_track` |
| `0x048DC8` | `EB012B2A` → `EB0BF5DC` | BL `0x346540` · `gapless.c:hook_browse_begin` |
| `0x048E2C` | `EB000DEE` → `EB0BF954` | BL `0x347384` · `gapless.c:hook_filter_track` |
| `0x048E48` | `E1A0F00A` → `EB0BF71C` | BL `0x346AC0` · `gapless.c:hook_browse_get_str` |
| `0x048E78` | `EBFFDF97` → `EB0BF712` | BL `0x346AC8` · `gapless.c:hook_browse_adj_cmp` |
| `0x048F58` | `EB023C84` → `EB0BF8A4` | BL `0x3471F0` · `gapless.c:hook_browse_end` |
| `0x049298` | `EB009900` → `EB0BED45` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x04A7B8` | `EB00078B` → `EB0BF2F1` | BL `0x347384` · `gapless.c:hook_filter_track` |
| `0x04C4B0` | `EB00004D` → `EB0BEBB3` | BL `0x347384` · `gapless.c:hook_filter_track` |
| `0x04C654` | `EBFFD1A0` → `EB0BEB29` | BL `0x347300` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C688` | `EB00A126` → `EB0BDCAE` | BL `0x343948` · `gapless.c:hook_tr_get_eff_artist` |
| `0x04C6A8` | `EBFFD18B` → `EB0BEB14` | BL `0x347300` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C6FC` | `EBFFD176` → `EB0BEAFF` | BL `0x347300` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C750` | `EBFFD161` → `EB0BEAEA` | BL `0x347300` · `gapless.c:hook_utf16_cmp_ci` |
| `0x04C7C8` | `EBFFD143` → `EB0BEACC` | BL `0x347300` · `gapless.c:hook_utf16_cmp_ci` |
| `0x059548` | `EB01C8E2` → `EB0BAC0F` | BL `0x34458C` · `gapless.c:hook_np_scroll_reset` |
| `0x061920` | `EB00375E` → `EB0B8BA3` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x061AE0` | `EB0036EE` → `EB0B8B33` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x06862C` | `EB001C1B` → `EB0B7060` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x06C408` | `EBFFFD04` → `EB0B6B7F` | BL `0x34720C` · `gapless.c:hook_get_artist_at_index` |
| `0x06D308` | `EBFFFFF8` → `EB0B5FC1` | BL `0x345214` · `gapless.c:hook_get_menu_mask` |
| `0x06D314` | `EBFFED45` → `EB0B5FF7` | BL `0x3452F8` · `gapless.c:hook_get_menu_bit` |
| `0x06FF24` | `CA000073` → `CA0B556E` | B `0x3454E4` · `gapless.c:hook_setting_val_ext` |
| `0x071C00` | `E92D407C` → `EA0B4E8D` | B `0x34563C` · `gapless.c:hook_get_resource` |
| `0x07CB10` | `EB013B70` → `EB0B1ED8` | BL `0x344678` · `gapless.c:hook_np_scroll_tick` |
| `0x07EEE4` | `EA011572` → `EA0B18B5` | B `0x3451C0` · `gapless.c:hook_bind_menu` |
| `0x086128` | `EBFF95BC` → `EB0B0437` | BL `0x34720C` · `gapless.c:hook_get_artist_at_index` |
| `0x0887C4` | `EB004057` → `EB0AFDDE` | BL `0x347F44` · `gapless.c:hook_boot_init` |
| `0x08C678` | `EB002D46` → `EB0AE55B` | BL `0x345BEC` · `gapless.c:hook_run_tcmd` |
| `0x09026C` | `E1A0F00C` → `EA0AD492` | B `0x3454BC` · `gapless.c:hook_vm_native_call` |
| `0x0902B4` | `E1A0F00C` → `EA0AD480` | B `0x3454BC` · `gapless.c:hook_vm_native_call` |
| `0x091E2C` | `EB00501C` → `EB0ACBA7` | BL `0x344CD0` · `gapless.c:hook_hold_post_event` |
| `0x0A3E9C` | `EB00C5ED` → `EB0A816C` | BL `0x344454` · `gapless.c:hook_xfade_track_start` |
| `0x0A3ECC` | `EB00C5F9` → `EB0A8095` | BL `0x344128` · `gapless.c:hook_set_soundcheck` |
| `0x0A7984` | `EB01AD44` → `EB0A8468` | BL `0x348B2C` · `gapless.c:hook_scsi_exec` |
| `0x0A8E28` | `EBFFF427` → `EB0A6FD2` | BL `0x344D78` · `gapless.c:hook_hw_key` |
| `0x0A8EBC` | `EBFFC683` → `EB0A7078` | BL `0x3450A4` · `gapless.c:hook_hold_timer_start` |
| `0x0B0470` | `EBFE3C13` → `EB0A5D5D` | BL `0x3479EC` · `gapless.c:hook_mhit_parsed` |
| `0x0B0750` | `EBFE3B5B` → `EB0A5C91` | BL `0x34799C` · `gapless.c:hook_mhod_hdr` |
| `0x0B0A30` | `EBFE0245` → `EB0A4CC8` | BL `0x343D58` · `gapless.c:hook_mhod_skip` |
| `0x0B2104` | `EBFFD20C` → `EB0A568F` | BL `0x347B48` · `gapless.c:hook_location_parsed` |
| `0x0B2164` | `EBFE65DB` → `EB0A46D5` | BL `0x343CC0` · `gapless.c:hook_mhod_str_read` |
| `0x0BEAD0` | `EBFEB352` → `EB0A21CD` | BL `0x34720C` · `gapless.c:hook_get_artist_at_index` |
| `0x0BFEF8` | `EBFEB247` → `EB0A1726` | BL `0x345B98` · `gapless.c:hook_is_same_queue` |
| `0x0BFF98` | `EBFEB21F` → `EB0A16FE` | BL `0x345B98` · `gapless.c:hook_is_same_queue` |
| `0x0C4388` | `EBFEA3D8` → `EB0A03A1` | BL `0x345214` · `gapless.c:hook_get_menu_mask` |
| `0x0C4394` | `EBFE9125` → `EB0A03D7` | BL `0x3452F8` · `gapless.c:hook_get_menu_bit` |
| `0x0C43AC` | `EAFFFFE9` → `EA0A03B7` | B `0x345290` · `gapless.c:hook_set_menu_mask` |
| `0x0C5260` | `CA000051` → `CA0A00CA` | B `0x345590` · `gapless.c:hook_setting_click_ext` |
| `0x0C8450` | `000BD464` → `00344870` | ptr `0x344870` · `gapless.c:hook_lcd_blit` |
| `0x0C92E0` | `EB00097C` → `EB09ECA9` | BL `0x34458C` · `gapless.c:hook_np_scroll_reset` |
| `0x0D4BF0` | `EBFDC462` → `EB09CC06` | BL `0x347C10` · `gapless.c:hook_mfil_queue` |
| `0x0D5ACC` | `EBFFFFA1` → `EB09BA82` | BL `0x3444DC` · `gapless.c:hook_slide_to_view` |
| `0x0DC1E8` | `EBFE4D2C` → `EB09A171` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x0DC2D8` | `EBFE4CF0` → `EB09A135` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x0DC3E4` | `EBFE4CAD` → `EB09A0F2` | BL `0x3447B4` · `gapless.c:hook_get_view_res` |
| `0x10CD14` | `EB00E6B6` → `EB08EC1D` | BL `0x347D90` · `gapless.c:hook_set_vol` |
| `0x10CF00` | `EBFFF421` → `EB08EBB4` | BL `0x347DD8` · `gapless.c:hook_dma_reset` |
| `0x10D304` | `EB00DA5D` → `EB08EAC6` | BL `0x347E24` · `gapless.c:hook_pcmq_reinit` |
| `0x10D39C` | `EBFC4E21` → `EB08F3A9` | BL `0x34A248` · `gapless.c:hook_decode_loop` |
| `0x10D4B8` | `EB000234` → `EB08EA92` | BL `0x347F08` · `gapless.c:hook_eof_drain` |
| `0x10D4C0` | `EB000206` → `EB08F514` | BL `0x34A918` · `gapless.c:hook_eof_stop` |
| `0x10D548` | `EBFFC1F1` → `EB08F453` | BL `0x34A69C` · `gapless.c:hook_pre_advance` |
| `0x10DBC8` | `EA00004E` → `EA08E859` | B `0x347D34` · `gapless.c:hook_10dd08` |
| `0x10DC68` | `0A000026` → `0A08E831` | B `0x347D34` · `gapless.c:hook_10dd08` |
| `0x10DCB8` | `EA000012` → `EA08E81D` | B `0x347D34` · `gapless.c:hook_10dd08` |
| `0x10DCDC` | `EA000009` → `EA08E814` | B `0x347D34` · `gapless.c:hook_10dd08` |
| `0x110330` | `E590204C` → `EA08DC8C` | B `0x347568` · `gapless.c:hook_usb_bus_reset_flush` |
| `0x11691C` | `E5910000` → `EB08C392` | BL `0x34776C` · `gapless.c:hook_usb_ep_flush_wait` |
| `0x11AEF8` | `EB0023B2` → `EB08B164` | BL `0x347490` · `gapless.c:hook_dma_is_stopped` |
| `0x154C20` | `E590106C` → `EA07CAF5` | B `0x3477FC` · `gapless.c:hook_usb_ep0_setup_flush_wait` |
| `0x168D8C` | `00091D70` → `00344E20` | ptr `0x344E20` · `gapless.c:hook_ui_hold_event` |
| `0x32DB18` | `0010DD08` → `00347D34` | ptr `0x347D34` · `gapless.c:hook_10dd08` |

</details>
