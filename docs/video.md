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

## How this firmware is patched

Run `firmware/video/build.sh` with [VIDEO_STOCK](how-it-works.md#inputs). The release uses [0.8.11](../firmware/video/VERSION). The [build script](../firmware/video/build.sh) labels the second image **0.8.12 TEST albpl11** and adds album rows, Main Menu playlist shortcuts and screenshots. Compare both images with [the release hashes](../firmware/releases.sha256). Only the 64 MB model is targeted.

The [patcher](../firmware/video/patch/apply_patch.py) grows the PortalPlayer OS from `0x735A00` to `0x755A00`. The extra 128 KiB holds the linked [code](../firmware/video/patch/snappy.c) and constants. Add `0x4600` to a site for its file position. Tables show hexadecimal words, branch targets and pointer destinations. BL calls a hook. B transfers control without setting a return address. Test lines give the replacement and entry for albpl11 when linking moves a hook. The release changes 154 sites and albpl11 changes 163.

### Screen gallery

![Main, Music, Settings, Liked, Recently Added, artist albums, Daily Mixes, Top Songs and On Repeat](images/video-screens.png)

These framebuffer captures come from the albpl10 test sweep. The Albums comparison also uses that sweep. Cover rows and the extra playlist shortcuts are test features. The Options example comes from the four-action Radio check.

### Measurement notes

These are earlier hardware comparisons. They cover different libraries and patch combinations. They do not benchmark the current image as a whole.

- **Art** comes from the Video 0.9 changelog, ArtworkLoadTask and Now Playing skip timings. The technical report *Menu benchmarks*, §1, also counted DMA starts during 11 joins and 45 skips.
- **Slides** comes from *Menu benchmarks*, §2, Main → Music on a flash-backed 64 MB Video. The profiler timed button release through the last LCD update before idle with a 1 MHz clock. Each transition had 18–20 samples.
- **Library** comes from the Video 0.4.0 changelog, Faster library browsing and track starts. It compares menu opens and queue selections on 6,988 songs, 585 albums and 313 artists. The reported deltas use unrounded timings.
- **Scroll** comes from the Video changelog’s Liked scrolling test during playback. The steady run counted list frames without USB polling.

![Warm and cold menu opens and three large-queue starts in seconds](images/video-results.png)

The Library comparison above supplies both panels.

![Uncached art took 690 then 143 ms. Main to Music ran at 32.8 then 41.9 fps.](images/video-display.png)

The upper panel uses Art. The lower panel uses Slides with all three animation patches.

## Startup and About

### What you see

About includes the build name.

### What the stock firmware does

The ATA task starts at the call at `0x186B84`. About formats the stock version at `0x09EEB8`.

### What Snappy changes

Keep the task call intact through a wrapper. Extend only the displayed version.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x186B84` | `EBFE571F` → `EB170157` | BL `0x7470E8` · `snappy.c:hook_boot_init`<br>Test `EB170CC8` · BL `0x749EAC` |
| `0x09EEB8` | `EBFFCEA2` → `EB1A95B7` | BL `0x74459C` · `snappy.c:hook_about_version`<br>Test `EB1AA095` · BL `0x747114` |

### Settings / defaults

Both builds include the label.

### Measured effect

The build map shows two shared calls. No startup timing was recorded for them.

### Risks and limits

A displayed version cannot verify an image digest.

## Disk waits · art_nowait

### What you see

A new cover can appear sooner after a skip.

### What the stock firmware does

The loader budgets 1,500 ms for spin-up at `0x205540`. Open, seek and read each add 25 ms.

### What Snappy changes

Pass zero at all four waits. The storage operations still run.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x205540` | `E59F0418` → `E3A00000` | `apply_patch.py:main` |
| `0x205804` | `E3A00019` → `E3A00000` | `apply_patch.py:main` |
| `0x205858` | `E3A00019` → `E3A00000` | `apply_patch.py:main` |
| `0x205930` | `E3A00019` → `E3A00000` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

Art reports an inter-read interval of 58 → 0.55 ms.

### Risks and limits

Check cold starts on rotating storage. Flash timing may not apply.

## Pending covers · art_fast_poll

### What you see

The placeholder disappears sooner when art is ready.

### What the stock firmware does

At `0x1EC51C` Now Playing waits 500 ms between checks.

### What Snappy changes

Request another check after 100 ms while the cover is pending.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1EC51C` | `E3A01F7D` → `E3A01064` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

Art reports 317 → 43–53 ms of redraw lag.

### Risks and limits

Extra timer callbacks compete with other UI work.

## Cover memory · art_cache

### What you see

More recently used covers can stay in memory.

### What the stock firmware does

The manager and constructor each assume a 1 MiB cache at the sites below.

### What Snappy changes

Raise both representations of the same budget to 4 MiB.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x206B84` | `E3A01601` → `E3A01501` | `apply_patch.py:main` |
| `0x206DC0` | `E3A00601` → `E3A00501` | `apply_patch.py:main` |

### Settings / defaults

On for the 64 MB build.

### Measured effect

The two constants confirm a 3 MiB increase. No separate hit rate was measured.

### Risks and limits

That memory is unavailable to other users of the pool.

## Cover scheduling · art_prio

### What you see

Uncached artwork loads sooner during playback.

### What the stock firmware does

The task creation call uses priority `0x20` at `0x205D28`.

### What Snappy changes

Raise the loader to `0x40`. The ATA task stays above it.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x205D28` | `E3A03020` → `E3A03040` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

Art reports 690 → 143 ms on uncached skips with the art patches. The DMA test saw no restarts.

### Risks and limits

That run cannot exclude starvation with other media or workloads.

## Row copies · fast_blit

### What you see

Menu slides spend less time copying pixels.

### What the stock firmware does

At `0x11DB68` the aligned copy loop transfers one word at a time.

### What Snappy changes

Copy eight words per burst. Branch around the old loop after the hook.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x11DB6C` | `B4961004` → `EA000002` | `apply_patch.py:main` |
| `0x11DB68` | `E150000A` → `EB188C1B` | BL `0x740BDC` · `snappy.c:hook_fast_bitblt_row`<br>Test `EB1896F3` · BL `0x74373C` |

### Settings / defaults

On at build time.

### Measured effect

Slides reports 32.8 → 41.1 fps with this and the pacing change at stock duration.

### Risks and limits

The result combines two patches. Check narrow rectangles and row ends.

## Fills and text · fast_draw

### What you see

Lists redraw faster with the same fonts.

### What the stock firmware does

The fill at `0x121268` handles masked edges. The glyph loops below combine packed text with RGB565 pixels.

### What Snappy changes

Reuse edge masks. Fill in bursts and process two pixels together. Skip transparent pairs.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x121268` | `E3550000` → `EA188E12` | B `0x744AB8` · `snappy.c:hook_fast_fillrect_copy`<br>Test `EA189931` · B `0x747734` |
| `0x109B24` | `E3550000` → `EA18EC1B` | B `0x744B98` · `snappy.c:hook_fast_glyph_or`<br>Test `EA18F73A` · B `0x747814` |
| `0x109C2C` | `E3550000` → `EA18EC2E` | B `0x744CEC` · `snappy.c:hook_fast_glyph_and`<br>Test `EA18F74D` · B `0x747968` |

### Settings / defaults

On at build time.

### Measured effect

Library reports 6.9 → 8.1 fps while scrolling. Frame comparisons found zero changed pixels on the tested screens.

### Risks and limits

Odd widths and the two text blend modes need separate checks.

## List scrolling · fast_scroll

### What you see

Moving the highlight reuses rows already on screen.

### What the stock firmware does

Window update at `0x141F04` clears the list. QuickNav can notify listeners even when visibility stays the same.

### What Snappy changes

Shift reusable rows in memory. Clip the three Paint callbacks to the exposed band. Ignore redundant QuickNav updates.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x141F04` | `EB033E83` → `EB180BEA` | BL `0x744EB4` · `snappy.c:hook_update_fillwhite`<br>Test `EB181709` · BL `0x747B30` |
| `0x66B6B0` | `0017F6A4` → `00744E50` | ptr `0x744E50` · `snappy.c:hook_quicknav_set`<br>Test `00747ACC` · ptr `0x747ACC` |
| `0x66B7F0` | `0017F6A4` → `00744E50` | ptr `0x744E50` · `snappy.c:hook_quicknav_set`<br>Test `00747ACC` · ptr `0x747ACC` |
| `0x6671E8` | `0023B024` → `0074514C` | ptr `0x74514C` · `snappy.c:hook_menulist_paint`<br>Test `0074BEAC` · ptr `0x74BEAC` |
| `0x6772FC` | `0023B024` → `0074514C` | ptr `0x74514C` · `snappy.c:hook_menulist_paint`<br>Test `0074BEAC` · ptr `0x74BEAC` |
| `0x677624` | `0023B024` → `0074514C` | ptr `0x74514C` · `snappy.c:hook_menulist_paint`<br>Test `0074BEAC` · ptr `0x74BEAC` |

### Settings / defaults

On at build time.

### Measured effect

Scroll reports 3.3 → 11.7 list fps on Liked at steady input.

### Risks and limits

A wrong dirty rectangle can leave the old highlight visible.

## Slide pacing · ui_60fps

### What you see

The menu moves in smaller steps.

### What the stock firmware does

SlideView sets a roughly 30 ms timer at `0x2028C0`.

### What Snappy changes

Request a frame every 14 ms.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x2028C0` | `E59D1044` → `E3A0100E` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

Slides measured 32.8 → 41.9 fps with burst copies and shorter slides.

### Risks and limits

The display transfer limits throughput. The option name does not promise 60 fps.

## Slide length · fast_slide

### What you see

A menu reaches its resting position sooner.

### What the stock firmware does

The animation duration at `0x2023AC` is 300 ms.

### What Snappy changes

Set the duration to 150 ms. Keep the native slide controller.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x2023AC` | `E59D7048` → `E3A07096` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

Slides measured a median of 552.0 → 404.1 ms for the whole transition with all three slide changes.

### Risks and limits

Database work can still delay the first frame.

## Large queues · fast_queue

### What you see

Starting a song from Songs or Shuffle Songs takes less time.

### What the stock firmware does

The builder at `0x0938BC` repeatedly clears a 48-slot cache as it links tracks at `0x0D671C`.

### What Snappy changes

Mark bulk entry, clear once and restore ordinary handling on exit.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0938BC` | `EB004E4F` → `EB1AC36B` | BL `0x744670` · `snappy.c:hook_fq_enter`<br>Test `EB1ACE49` · BL `0x7471E8` |
| `0x0D671C` | `EB00F428` → `EB19B7F1` | BL `0x7446E8` · `snappy.c:hook_fq_clear48`<br>Test `EB19C2CF` · BL `0x747260` |
| `0x093A18` | `EA009940` → `EA1AC324` | B `0x7446B0` · `snappy.c:hook_fq_exit`<br>Test `EA1ACE02` · B `0x747228` |

### Settings / defaults

On at build time.

### Measured effect

Library timed the first Songs pick at 1.72 → 1.26 s and the second at 2.17 → 1.72 s. Shuffle Songs took 2.00 → 1.51 s. Savings were 462, 458 and 485 ms.

### Risks and limits

An unmatched exit could leave later edits with stale queue state.

## Repeat Albums opens · albums_cache

### What you see

Returning to Albums can reuse the last list.

### What the stock firmware does

Playlist selection clears the result at `0x091574` even for the same library.

### What Snappy changes

Stamp the unfiltered query. Invalidate it on load, close, ratings, filter or preference changes.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x091574` | `EB0047B5` → `EB1ACCAC` | BL `0x74482C` · `snappy.c:hook_91574_clr_albums`<br>Test `EB1AD7CB` · BL `0x7474A8` |
| `0x09DEB0` | `EB00CA55` → `EB1A9E4B` | BL `0x7457E4` · `snappy.c:hook_9deb0_albums_query`<br>Test `EB1AA903` · BL `0x7482C4` |
| `0x09DF14` | `EB011997` → `EB1A9A0C` | BL `0x74474C` · `snappy.c:hook_alb_db_load`<br>Test `EB1AA4EA` · BL `0x7472C4` |
| `0x0B50BC` | `EBFFB8E3` → `EB1A3DB3` | BL `0x744790` · `snappy.c:hook_alb_db_close_clr`<br>Test `EB1A48D2` · BL `0x74740C` |
| `0x1670F0` | `EBFCF0D6` → `EB1775B7` | BL `0x7447D4` · `snappy.c:hook_alb_prefs_clr`<br>Test `EB1780D6` · BL `0x747450` |

### Settings / defaults

On at build time.

### Measured effect

Library timed warm opens at about 0.51 → 0.15 s.

### Risks and limits

A missed invalidation can show old rows after sync.

## Text comparison · collation

### What you see

Cold lists open sooner while retaining the native ordering.

### What the stock firmware does

The UTF-16 wrapper at `0x092454` looks up collation weights even for matching prefixes.

### What Snappy changes

Keep the hot values in registers. Skip equal prefixes and use the original weight table at `0x2542B0`.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x092454` | `E92D4030` → `EA1AC93E` | B `0x744954` · `snappy.c:hook_coll_cmp_092454`<br>Test `EA1AD45D` · B `0x7475D0` |

### Settings / defaults

On at build time.

### Measured effect

Library timed cold Artists at 0.48 → 0.32 s and Albums at 0.53 → 0.35 s. The three sorted lists matched byte for byte.

### Risks and limits

Check accents, punctuation, articles and equal keys in other locales.

## Artist grouping · album_artist

### What you see

Guest tracks stay under the album artist. An artist’s albums appear by year.

### What the stock firmware does

The database filters by track artist at `0x114354`. The reader encounters Album Artist in metadata type 22.

### What Snappy changes

Intern the extra string. Use it for both the artist index and the filter. Fall back to track artist. Separate equal album titles by artist while preserving compilations.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x09DED4` | `EB00CA4C` → `EB1AA296` | BL `0x746934` · `snappy_browse.h:hook_9ded4_artists_query`<br>Test `EB1AAE07` · BL `0x7496F8` |
| `0x114354` | `EBFE2D6A` → `EB18C3F6` | BL `0x745334` · `snappy.c:hook_tr_get_eff_artist`<br>Test `EB18CEAF` · BL `0x747E18` |
| `0x0D7EA0` | `EA0000D1` → `EA19B50F` | B `0x7452E4` · `snappy.c:hook_mhod22_parse`<br>Test `EA19BFC8` · B `0x747DC8` |

### Settings / defaults

Built in. Menu settings control visibility.

### Measured effect

No isolated grouping benchmark was recorded.

### Risks and limits

Missing artists or years can change group boundaries and order.

## Recently Added

### What you see

Main opens a list of the newest albums.

[See Recently Added in the middle of the screen gallery.](#screen-gallery)

### What the stock firmware does

Resource lookup at `0x21F254` supplies Main. The Albums query at `0x09DEB0` normally returns library order.

### What Snappy changes

Reuse the Hold Select resource and command hooks below. `snappy.c:hook_get_resource` adds the row. `snappy_browse.h:alb_sort_recently_added` ranks groups by added time. The alias hook at `0x673494` changes the heading.

### Settings / defaults

Shown on Main.

### Measured effect

The implementation caps the result at 15 albums. No independent open time was recorded.

### Risks and limits

Reimporting files can change their added dates.

## Song Options · holdselect

### What you see

Hold Select on a song or Now Playing for Like, Browse Artist, Browse Album and Start Radio.

![On-The-Go instructions before and the song Options popup after](images/video-options.png)

The left screen explains the original hold gesture. The right screen shows its replacement on a liked track.

### What the stock firmware does

The long press at `0x1AC04C` normally feeds On-The-Go. A release also reaches the key handler.

### What Snappy changes

Post the hold to the UI. Consume the release. Supply the menu and dispatch its command using the focused track. Filter the destination list and block insertion into the source library. The visibility accessors preserve the preference.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x190C44` | `E350000A` → `E350000D` | `apply_patch.py:main` |
| `0x191454` | `00005F91` → `00005F92` | `apply_patch.py:main` |
| `0x191AAC` | `EA00034C` → `EA00032B` | `apply_patch.py:main` |
| `0x1AC04C` | `EBFE960F` → `EB164D27` | BL `0x73F4F0` · `snappy.c:hook_hold_post_event`<br>Test `EB165763` · BL `0x741DE0` |
| `0x0ADB08` | `EB03F9A2` → `EB1A46BB` | BL `0x73F5FC` · `snappy.c:hook_hw_key`<br>Test `EB1A50F7` · BL `0x741EEC` |
| `0x104F30` | `EBFEC60E` → `EB18E8A9` | BL `0x73F1DC` · `snappy.c:hook_queue_track`<br>Test `EB18F2DF` · BL `0x741AB4` |
| `0x092C28` | `EB02059E` → `EB1AC9FD` | BL `0x745424` · `snappy.c:hook_filter_track`<br>Test `EB1AD4B6` · BL `0x747F08` |
| `0x093994` | `EB020243` → `EB1AC6A2` | BL `0x745424` · `snappy.c:hook_filter_track`<br>Test `EB1AD15B` · BL `0x747F08` |
| `0x0CC8C4` | `EB011E77` → `EB19E2D6` | BL `0x745424` · `snappy.c:hook_filter_track`<br>Test `EB19ED8F` · BL `0x747F08` |
| `0x0D0B20` | `EB010DE0` → `EB19D23F` | BL `0x745424` · `snappy.c:hook_filter_track`<br>Test `EB19DCF8` · BL `0x747F08` |
| `0x0E4644` | `EB00BF17` → `EB198376` | BL `0x745424` · `snappy.c:hook_filter_track`<br>Test `EB198E2F` · BL `0x747F08` |
| `0x21F254` | `E92D40F8` → `EA1482B9` | B `0x73FD40` · `snappy.c:hook_get_resource`<br>Test `EA148CF5` · B `0x742630` |
| `0x22D608` | `EAFC3FC5` → `EA1469D6` | B `0x747D68` · `snappy.c:hook_dispatch_cmd`<br>Test `EA1475CD` · B `0x74AD44` |
| `0x193470` | `E92D4070` → `EA16AFA9` | B `0x73F31C` · `snappy.c:hook_get_main_menu_vis`<br>Test `EA16B9DF` · B `0x741BF4` |
| `0x19351C` | `E92D41F0` → `EA16B103` | B `0x73F930` · `snappy.c:hook_set_main_menu_vis`<br>Test `EA16BB3F` · B `0x742220` |
| `0x670F84` | `001EEB54` → `0074758C` | ptr `0x74758C` · `snappy.c:hook_nowplaying_event`<br>Test `0074A398` · ptr `0x74A398` |
| `0x2A9BC8` | `0013D4F8` → `0073F758` | ptr `0x73F758` · `snappy.c:hook_kph_ui_handler`<br>Test `00742048` · ptr `0x742048` |
| `0x671544` | `001F17D8` → `0073F88C` | ptr `0x73F88C` · `snappy.c:hook_songlist_hold_select`<br>Test `0074217C` · ptr `0x74217C` |
| `0x671CE4` | `001F89B0` → `0073F218` | ptr `0x73F218` · `snappy.c:hook_nop_hold_select`<br>Test `00741AF0` · ptr `0x741AF0` |
| `0x670D68` | `001E2444` → `0073F218` | ptr `0x73F218` · `snappy.c:hook_nop_hold_select`<br>Test `00741AF0` · ptr `0x741AF0` |

### Settings / defaults

Hold Select defaults on. Bit 31 at Preferences + `0xB34` is inverted.

### Measured effect

The documented gesture is 500 ms. No separate popup latency was recorded.

### Risks and limits

Check focus before rating. A self-insertion would break the correspondence with Play Counts.

## Start Radio · radio

### What you see

Options starts a station from music already on the player.

### What the stock firmware does

The menu dispatcher at `0x22D608` has no local station action.

### What Snappy changes

Reuse `snappy.c:hook_get_resource` at `0x21F254` and `hook_dispatch_cmd` at `0x22D608`. The Hold Select table gives both entries. `snappy.c:start_radio_from_tr` scores candidates and spaces repeated artists.

### Settings / defaults

Enabled in the release. Start it from Options.

### Measured effect

The selection loop allows up to 50 tracks. No station build time was recorded.

### Risks and limits

Small libraries can yield short or repetitive stations.

## Five-star songs · liked

### What you see

Music → Liked follows the current ratings.

[See the Liked list in the second row of the gallery.](#screen-gallery)

### What the stock firmware does

Settings lacks the Liked setter at `0x191AA4`. Native aliases describe the original list.

### What Snappy changes

Enable the setting and replace the heading. The shared `hook_filter_track` calls in Hold Select include `0x0CC8C4`. They accept rating 100 in Liked mode.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x191AA4` | `EA00034E` → `EA00032D` | `apply_patch.py:main` |
| `0x673494` | `002070F0` → `00740B24` | ptr `0x740B24` · `snappy.c:hook_res_alias_set`<br>Test `00743684` · ptr `0x743684` |

### Settings / defaults

On by default. Menus stores the inverted choice in bit 30 at Preferences + `0xB34`.

### Measured effect

The Scroll test above measured list repainting. It did not time rating writes.

### Risks and limits

Changing a rating can remove the selected row. Audit ratings before sync.

## Shuffle Liked · shuffleliked

### What you see

Main starts playback from five-star tracks.

### What the stock firmware does

The settings dispatch at `0x190C28` and `0x191A40` lacks a switch for this action.

### What Snappy changes

Enable setting `0x5F7F`. The shared command hook at `0x22D608` selects the filtered queue and shuffles it.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x190C28` | `EA000340` → `EA00001E` | `apply_patch.py:main` |
| `0x191A40` | `EA000367` → `EA000346` | `apply_patch.py:main` |

### Settings / defaults

On by default. Menus uses inverted bit 29 at Preferences + `0xB34`.

### Measured effect

Library measured 0.98 → 0.84 s with fast_queue on the first Shuffle Liked start.

### Risks and limits

An empty filter leaves no songs to shuffle.

## On-The-Go · nootg

### What you see

The temporary playlist disappears.

### What the stock firmware does

The count at `0x1EA670` accounts for the master playlist alone.

### What Snappy changes

Clamp the count before subtracting both the master and trailing virtual row. The hold handlers suppress additions.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1EA670` | `E3500000` → `E3500002` | `apply_patch.py:main` |
| `0x1EA678` | `03A00001` → `B3A00002` | `apply_patch.py:main` |
| `0x1EA67C` | `E2400001` → `E2400002` | `apply_patch.py:main` |

### Settings / defaults

On at build time.

### Measured effect

The count calculation hides one extra row. No playback change was measured.

### Risks and limits

Existing saved lists remain a separate [sync concern](sync.md).

## Music menu · menu_cleanup

### What you see

Music hides Compilations and offers optional categories.

![Music before and after, with Liked below Songs](images/video-music.png)

### What the stock firmware does

The query at `0x0D0C24` couples compilation grouping to the visible preference.

### What Snappy changes

Keep grouping active. Report the row hidden and widen the getter and setter ranges for optional items.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0D0C24` | `0A000008` → `E1A00000` | `apply_patch.py:main` |
| `0x09C228` | `E5D00B50` → `E3A00000` | `apply_patch.py:main` |
| `0x190C98` | `E25CC099` → `E24CC099` | `apply_patch.py:main` |
| `0x190C9C` | `124ECC5F` → `E35C0005` | `apply_patch.py:main` |
| `0x190CA0` | `125CC09E` → `E1A00000` | `apply_patch.py:main` |
| `0x190CA4` | `1A000321` → `8A000321` | `apply_patch.py:main` |
| `0x191ADC` | `E25CC09E` → `E24CC09A` | `apply_patch.py:main` |
| `0x191AE0` | `1249CC5F` → `E35C0005` | `apply_patch.py:main` |
| `0x191AE4` | `125CC09F` → `E1A00000` | `apply_patch.py:main` |
| `0x191AE8` | `0A00031C` → `9A00031C` | `apply_patch.py:main` |

### Settings / defaults

Use Menus to restore categories such as Podcasts.

### Measured effect

No isolated menu timing was recorded.

### Risks and limits

Check the reset path as well as saved choices.

## Main defaults · hide_nonmusic

### What you see

Extras, Photos and Videos start hidden.

### What the stock firmware does

The default visibility mask at `0x0AF89C` includes nonmusic entries.

### What Snappy changes

Change the default mask used when preferences are initialized or reset.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0AF89C` | `0E180201` → `0A080001` | `apply_patch.py:main` |

### Settings / defaults

Use Menus to show individual rows.

### Measured effect

Three categories change in the mask. Existing preferences can differ.

### Risks and limits

A hidden item still exists. Reset can discard custom choices.

## Grouped Settings · group_settings

### What you see

Playback, Display, Menus and General organize the controls.

[See Settings at the top right of the gallery.](#screen-gallery)

### What the stock firmware does

Two view classes use the same stock visibility callback. Reset Menus at `0x6A0334` does not know the new groups.

### What Snappy changes

Route moved rows through both callbacks. Reuse the resource hook at `0x21F254`. Reset Main and Music together after confirmation.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x6A0334` | `00190A4C` → `0073FCA0` | ptr `0x73FCA0` · `snappy.c:hook_reset_menus`<br>Test `00742590` · ptr `0x742590` |
| `0x66D068` | `0019F058` → `0073FB84` | ptr `0x73FB84` · `snappy.c:hook_group_row_visibility`<br>Test `00742474` · ptr `0x742474` |
| `0x66FBF8` | `0019F058` → `0073FB84` | ptr `0x73FB84` · `snappy.c:hook_group_row_visibility`<br>Test `00742474` · ptr `0x742474` |

### Settings / defaults

Built in. Individual rows retain their own settings.

### Measured effect

No isolated navigation measurement was recorded.

### Risks and limits

Test the last row of each group and persistence after a restart.

## Now Playing · nowplaying_star

### What you see

A square cover sits beside title, artist, album, five stars for a Like and the queue position. Shuffle and Repeat move to the title bar.

![Now Playing layout comparison](images/video.png)

### What the stock firmware does

The lower panel at `0x4E3730` uses 73 pixels. Its clip cuts into the space needed for a larger picture.

### What Snappy changes

Reduce the panel to 61 pixels. Offset both time controls to keep the fill at y=197–216. Move both art boxes. Scale the 200-pixel thumbnail to 136 × 136. Native drawing supplies the frame. Keep text marquee and paint stars on the active surface.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x4E3730` | `00000049` → `0000003D` | `apply_patch.py:main` |
| `0x4DEF04` | `00000013` → `00000012` | `apply_patch.py:main` |
| `0x4DEF6C` | `00000013` → `00000012` | `apply_patch.py:main` |
| `0x4DEFDC` | `00000013` → `00000012` | `apply_patch.py:main` |
| `0x4DF4F4` | `00000013` → `00000012` | `apply_patch.py:main` |
| `0x4DF55C` | `00000013` → `00000012` | `apply_patch.py:main` |
| `0x4DF5CC` | `00000013` → `00000012` | `apply_patch.py:main` |
| `0x4E3790` | `00000025` → `0000000D` | `apply_patch.py:main` |
| `0x4E3BBC` | `00000003` → `00000004` | `apply_patch.py:main` |
| `0x4E3E84` | `00000003` → `00000004` | `apply_patch.py:main` |
| `0x4E3BC8` | `0000000F` → `00000011` | `apply_patch.py:main` |
| `0x4E3C1C` | `0000000F` → `00000015` | `apply_patch.py:main` |
| `0x4E3C28` | `0000000F` → `00000008` | `apply_patch.py:main` |
| `0x4E3C34` | `0000001C` → `00000017` | `apply_patch.py:main` |
| `0x4E3C40` | `FFFFFFF1` → `FFFFFFF6` | `apply_patch.py:main` |
| `0x4E3CA4` | `0000001C` → `00000015` | `apply_patch.py:main` |
| `0x4E3CBC` | `5E9E0000` → `5E970000` | `apply_patch.py:main` |
| `0x4E3D04` | `0000001C` → `00000015` | `apply_patch.py:main` |
| `0x4E3D1C` | `5E9E0000` → `5E970000` | `apply_patch.py:main` |
| `0x4E3E90` | `0000000F` → `00000011` | `apply_patch.py:main` |
| `0x4E3EF0` | `0000000F` → `0000000D` | `apply_patch.py:main` |
| `0x4E34B0` | `0000000D` → `00000078` | `apply_patch.py:main` |
| `0x4E34BC` | `0000000F` → `000000A3` | `apply_patch.py:main` |
| `0x4E34E0` | `5E9F0000` → `5E970000` | `apply_patch.py:main` |
| `0x4E35EC` | `FFFFFFF1` → `FFFFFE70` | `apply_patch.py:main` |
| `0x1EB320` | `E3A01007` → `E3A01008` | `apply_patch.py:main` |
| `0x141F2C` | `E895100E` → `EB17EFB4` | BL `0x73DE04` · `snappy.c:hook_np_window_paint`<br>Test `EB17F9CE` · BL `0x74066C` |
| `0x1EB464` | `EB006A06` → `EB153E11` | BL `0x73ACB0` · `snappy.c:hook_np_art_blit`<br>Test `EB1547D1` · BL `0x73D3B0` |
| `0x1EB58C` | `EBFD4037` → `EB153EB3` | BL `0x73B060` · `snappy.c:hook_np_art_placeholder`<br>Test `EB154873` · BL `0x73D760` |
| `0x17E7A4` | `E92D4070` → `EA16FD9E` | B `0x73DE24` · `snappy.c:hook_np_view_paint`<br>Test `EA1707B8` · B `0x74068C` |
| `0x17EF8C` | `0017EF98` → `00747740` | ptr `0x747740` · `snappy.c:hook_lcd_blit`<br>Test `0074A54C` · ptr `0x74A54C` |

### Settings / defaults

On at build time.

### Measured effect

The layout check places the frame at x=17–154 and y=41–178. The picture is inset one pixel. The comparison predates the bottom-edge fix.

### Risks and limits

Inspect long titles, scrub and rating overlays. A clip ending too early loses the last frame row.

## Sound Check · loudness

### What you see

Ordered albums keep their internal level differences.

### What the stock firmware does

At `0x10F428` the player updates gain from each track.

### What Snappy changes

Use duration-weighted album gain in album order. Keep per-track values for mixed queues.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x10F428` | `E92D4070` → `EA18C609` | B `0x740C54` · `snappy.c:hook_update_soundcheck`<br>Test `EA18D0E1` · B `0x7437B4` |

### Settings / defaults

Playback → Sound Check controls gain.

### Measured effect

No calibrated level comparison is available here.

### Risks and limits

Missing gain data and different masters can cause level jumps. Start quietly.

## Track overlap · crossfade

### What you see

Eligible transitions overlap. Continuous album joins stay together.

### What the stock firmware does

The queue caps descriptors at 32. The position code at `0x7338E4` assumes a fixed wrap distance. Track end can discard the outgoing tail.

### What Snappy changes

Raise the clamp to 64. Pass chunk size and queue identity into configuration. Compute wrap from the active buffer. Correct stale AAC length in memory. Capture the tail on natural advance, mix with equal-power gains and reclaim DMA slots. Keep the scrubber and time display on the same clock.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1C71A0` | `E3500020` → `E3500040` | `apply_patch.py:main` |
| `0x1C71AC` | `83A00020` → `83A00040` | `apply_patch.py:main` |
| `0x7338E4` | `159F22D8` → `E59F22D8` | `apply_patch.py:main` |
| `0x7338F0` | `03A02701` → `09121008` | `apply_patch.py:main` |
| `0x7338F4` | `E1500001` → `004C2003` | `apply_patch.py:main` |
| `0x7338F8` | `20400001` → `E1500001` | `apply_patch.py:main` |
| `0x7338FC` | `20420000` → `E0410000` | `apply_patch.py:main` |
| `0x733900` | `30410000` → `20800002` | `apply_patch.py:main` |
| `0x1C6E20` | `E584101C` → `E1A01007` | `apply_patch.py:main` |
| `0x1C6E24` | `E1A00220` → `E1A02004` | `apply_patch.py:main` |
| `0x1C6E38` | `E5841028` → `E1A00000` | `apply_patch.py:main` |
| `0x23FDFC` | `E5C400C8` → `E1A00000` | `apply_patch.py:main` |
| `0x0ACB00` | `EB018513` → `EB1A5733` | BL `0x7427D4` · `snappy.c:hook_native_gapless_count`<br>Test `EB1A6211` · BL `0x74534C` |
| `0x0AC228` | `EB0000A5` → `EB1A593B` | BL `0x74271C` · `snappy.c:hook_xfade_natural_next`<br>Test `EB1A6419` · BL `0x745294` |
| `0x23F918` | `EBFE1E07` → `EB1408DC` | BL `0x741C90` · `snappy.c:hook_pcmq_init`<br>Test `EB1413BA` · BL `0x744808` |
| `0x1C6E28` | `E1A01207` → `EB15EB9B` | BL `0x741C9C` · `snappy.c:hook_pcmq_set_slots`<br>Test `EB15F679` · BL `0x744814` |
| `0x1D6030` | `EBFAB945` → `EB15AF97` | BL `0x741E94` · `snappy.c:hook_xfade_dma_reclaim`<br>Test `EB15BA75` · BL `0x744A0C` |
| `0x24A280` | `EBFCB700` → `EB13E058` | BL `0x7423E8` · `snappy.c:hook_xfade_cross_codec`<br>Test `EB13EB36` · BL `0x744F60` |
| `0x24A9FC` | `EB00028F` → `EB13DDBA` | BL `0x7420EC` · `snappy.c:hook_xfade_audio_eof`<br>Test `EB13E898` · BL `0x744C64` |
| `0x24A774` | `EBFFD1E0` → `EB13DF3D` | BL `0x742470` · `snappy.c:hook_xfade_set_chunk`<br>Test `EB13EA1B` · BL `0x744FE8` |
| `0x23FD1C` | `EBF9121E` → `EB140B33` | BL `0x7429F0` · `snappy.c:hook_xfade_acquire_slot`<br>Test `EB141611` · BL `0x745568` |
| `0x23FD48` | `EB002B7E` → `EB140C82` | BL `0x742F58` · `snappy.c:hook_xfade_pcm`<br>Test `EB141760` · BL `0x745AD0` |
| `0x23FDC0` | `EBFFFD9F` → `EB14106C` | BL `0x743F78` · `snappy.c:hook_xfade_submit_dma`<br>Test `EB141B4A` · BL `0x746AF0` |
| `0x23FDF4` | `EB002703` → `EB1410D2` | BL `0x744144` · `snappy.c:hook_xfade_advance`<br>Test `EB141BB0` · BL `0x746CBC` |
| `0x24B530` | `EAFFCE71` → `EA13DBCE` | B `0x742470` · `snappy.c:hook_xfade_set_chunk`<br>Test `EA13E6AC` · B `0x744FE8` |
| `0x1E7748` | `E5D014F6` → `EA156934` | B `0x741C20` · `snappy.c:hook_np_position`<br>Test `EA157412` · B `0x744798` |
| `0x1E9BD4` | `E5D014F6` → `EA156011` | B `0x741C20` · `snappy.c:hook_np_position`<br>Test `EA156AEF` · B `0x744798` |
| `0x1E91F4` | `E590001C` → `EA156295` | B `0x741C50` · `snappy.c:hook_np_play_position`<br>Test `EA156D73` · B `0x7447C8` |

### Settings / defaults

Playback → Crossfade offers Off, 2, 4 or 6 seconds. A migration bit selects 4 seconds once. Off uses 16 slots.

### Measured effect

These are requested durations. The art burn test did not measure overlap.

### Risks and limits

Early skips, seeks and exhausted slots can interrupt mixing. [Bounds checks](../firmware/video/patch/snappy_xfade_guards.h) can disable it for the session.

## Startup and reset · boot_guard

### What you see

Initialization waits for the UI. A fatal coprocessor error can restart the player.

### What the stock firmware does

Reset and IRQ dispatch call native handlers. The fault path at `0x0F23B0` spins. USB reset can wait indefinitely.

### What Snappy changes

Forward reset and IRQ unchanged. Latch preferences in the event loop. Reboot on a fatal fault and bound the endpoint flush. Share SCSI dispatch with the tools.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0F23B0` | `EBFEB86E` → `EAFC3C9E` | `apply_patch.py:main` |
| `0x0002DC` | `EB000013` → `EB1D10DE` | BL `0x74465C` · `snappy.c:hook_boot_guard_early`<br>Test `EB1D1BBC` · BL `0x7471D4` |
| `0x151B08` | `EBFFFF60` → `EB17DB62` | BL `0x748898` · `snappy.c:hook_ui_dispatch_ev`<br>Test `EB17E7AF` · BL `0x74B9CC` |
| `0x289E94` | `EBFFB4A3` → `EB12E9F2` | BL `0x744664` · `snappy.c:hook_irq_dispatch`<br>Test `EB12F4D0` · BL `0x7471DC` |
| `0x18424C` | `EBFE91B9` → `EB16E8CC` | BL `0x73E584` · `snappy.c:hook_scsi_exec`<br>Test `EB16F2E6` · BL `0x740DEC` |
| `0x24D268` | `EAFF4F54` → `EA13C35A` | B `0x73DFD8` · `snappy.c:hook_usb_reset_flush`<br>Test `EA13CD74` · B `0x740840` |

### Settings / defaults

Always built in.

### Measured effect

The reset path sets a 10 ms bound. That is a code limit, not a measured recovery time.

### Risks and limits

There is no guaranteed early bypass. See [Disk Mode](how-it-works.md#usb-and-recovery).

## USB input · live_fb

### What you see

A host can inspect state and operate the wheel and buttons.

### What the stock firmware does

The hardware task waits at `0x2855BC` and composes button state at `0x0C9548`.

### What Snappy changes

Consume a mailbox in that task. Merge synthetic and physical masks. The boot guard table gives the shared SCSI call at `0x18424C`.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0C9548` | `E5964020` → `EB19D317` | BL `0x73E1AC` · `snappy.c:hook_input_buttons`<br>Test `EB19DD31` · BL `0x740A14` |
| `0x2855BC` | `EBF884D8` → `EB12E304` | BL `0x73E1D4` · `snappy.c:hook_input_wait`<br>Test `EB12ED1E` · BL `0x740A3C` |

### Settings / defaults

Both profiles include input. See [USB controls](tools.md#video).

### Measured effect

The compact reader requests 25 halfwords. No input latency is claimed.

### Risks and limits

Serialize commands. A timed-out key may already have landed.

## Event history · transition_trace

### What you see

A host can inspect recent navigation and audio waits after a stall.

### What the stock firmware does

Native dispatch, approval, rejection and timer paths do not expose a combined history.

### What Snappy changes

Record the requested focus, actual decision, screen push, event consumer and PCM wait in bounded memory. Resume the original paths.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1ED6AC` | `EBFFE8B6` → `EB15697C` | BL `0x747CA4` · `snappy_incident_impl.h:hook_incident_readiness`<br>Test `EB157571` · BL `0x74AC78` |
| `0x23FD00` | `EBFFD5AA` → `EB1411D0` | BL `0x744448` · `snappy.c:hook_transition_pcmq_wait`<br>Test `EB141CAE` · BL `0x746FC0` |
| `0x15184C` | `EBFF3D8A` → `EB17A4F9` | BL `0x73AC38` · `snappy_transition_trace.h:hook_transition_consumer`<br>Test `EB17ABE8` · BL `0x73C7F4` |
| `0x1EEBCC` | `EBFFF842` → `EB15419B` | BL `0x73F240` · `snappy.c:hook_transition_np_key`<br>Test `EB154BD1` · BL `0x741B18` |
| `0x13CE54` | `E92D4070` → `EA182F4A` | B `0x748B84` · `snappy_incident_impl.h:hook_incident_nav`<br>Test `EA183BA0` · B `0x74BCDC` |
| `0x13CEF8` | `E3500000` → `EA182B0C` | B `0x747B30` · `snappy_incident_impl.h:hook_incident_approval`<br>Test `EA183701` · B `0x74AB04` |
| `0x114428` | `E5C4601C` → `EA18CDD9` | B `0x747B94` · `snappy_incident_impl.h:hook_incident_reject1`<br>Test `EA18D9CE` · B `0x74AB68` |
| `0x1145B8` | `E5C4601C` → `EA18CD80` | B `0x747BC0` · `snappy_incident_impl.h:hook_incident_reject2`<br>Test `EA18D975` · B `0x74AB94` |
| `0x1F8D64` | `E92D4010` → `EA153BC8` | B `0x747C8C` · `snappy_incident_impl.h:hook_incident_push`<br>Test `EA1547BD` · B `0x74AC60` |
| `0x0BFDE8` | `E92D4070` → `EA19EAFA` | B `0x73A9D8` · `snappy_transition_trace.h:hook_transition_timer`<br>Test `EA19F1E9` · B `0x73C594` |

### Settings / defaults

Built into both profiles.

### Measured effect

The build table identifies ten sites. No separate overhead measurement is available.

### Risks and limits

The ring overwrites older events. It cannot prove that sound remained continuous.

## Album covers · album_rows

### What you see

Albums shows artwork and artist names alongside titles.

![Text rows before and rows with covers and artists after](images/video-albums.png)

### What the stock firmware does

The stock list binds text rows at `0x677384` and selects by visible index at `0x1E8E38`.

### What Snappy changes

Bind 54-pixel templates. Paint the cover and artist. Translate count, title and selection around the optional All row.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1E90E0` | `E2800001` → `EB158D2C` | BL `0x74C598` · `snappy.c:hook_albrows_count` |
| `0x1EC9CC` | `E1580000` → `EB157EF8` | BL `0x74C5B4` · `snappy.c:hook_albrows_title` |
| `0x1E8E38` | `E3550000` → `EB158DE4` | BL `0x74C5D0` · `snappy.c:hook_albrows_select` |
| `0x677384` | `00239AAC` → `0074C098` | ptr `0x74C098` · `snappy.c:hook_albums_bind` |
| `0x66B548` | `0017E7A4` → `0074C5E8` | ptr `0x74C5E8` · `snappy.c:hook_albrows_row_paint` |

### Settings / defaults

Test image only.

### Measured effect

The template sets row height. Use the [cover walk](testing.md) to compare individual thumbnails.

### Risks and limits

A translation error can select a neighboring album.

## Playlist shortcuts · main_playlists

### What you see

Generated playlists open directly from Main.

[See Main, Daily Mixes, Top Songs and On Repeat in the gallery.](#screen-gallery)

### What the stock firmware does

The playlist controller at `0x1EA66C` counts ordinary playlist rows.

### What Snappy changes

Mark the header, count matching prefixes and use the same mapping for labels and selection.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1E8604` | `11A03000` → `13803102` | `apply_patch.py:main` |
| `0x1EA66C` | `EBFACE65` → `EB15572D` | BL `0x740328` · `snappy.c:hook_mpl_count` |
| `0x1EC914` | `EBFAC19D` → `EB154E97` | BL `0x740378` · `snappy.c:hook_mpl_title` |
| `0x4FCD60` | `001E7E34` → `007403EC` | ptr `0x7403EC` · `snappy.c:hook_mpl_select` |

### Settings / defaults

Test image only. The [sync tool](sync.md) supplies the playlists.

### Measured effect

No isolated timing was recorded.

### Risks and limits

Changed names or absent lists can alter the visible order.

## Framebuffer reads · screenshot

### What you see

A host can save the visible screen.

### What the stock firmware does

SCSI at `0x18424C` has no paged screen reader.

### What Snappy changes

Enable the Y selector in `snappy.c:hook_scsi_exec`. The boot guard table gives the test entry. This adds no separate branch site.

### Settings / defaults

Only albpl11 enables screen reads.

### Measured effect

The [capture procedure](tools.md#video) reports about 85 seconds for a full 320 × 240 read in pages of up to 4,096 pixels.

### Risks and limits

A moving screen can change between pages. Never capture during sync.
