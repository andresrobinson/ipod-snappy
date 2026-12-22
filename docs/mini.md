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
| XF2 | Crossfade of 2, 4 or 6 seconds, grouped Settings, hang tests | 4 s | Settings → Playback → Crossfade, experimental build only |

## How this firmware is patched

Set [MINI_STOCK](how-it-works.md#inputs). Run `firmware/mini/build.sh` and check the [release and tools hashes](../firmware/releases.sha256). Both partition images are 4,558,336 bytes.

The [patcher](../firmware/mini/patch/apply_patch.py) checks PortalPlayer OS words and links [gapless.c](../firmware/mini/patch/gapless.c) at `0x33F000`. The 40,312-byte release payload ends in a sector padded to `0x348E00`. Boot clears writable state before callbacks run. Sites use the OS mapping at zero. Words are hexadecimal. In the release tables, a second line marked XF2 gives the replacement word and destination for the same hook in the experimental build. BL calls a hook, B redirects execution and ptr replaces a pointer. The Now Playing slot is relative to `0x26318`.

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

<details>
<summary>Gapless patch sites and XF2 destinations</summary>

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0B0470` | `EBFE3C13` → `EB0A4445`<br>XF2 `EB0A5E11` | BL `0x34158C` · `gapless.c:hook_mhit_parsed`<br>XF2 BL `0x347CBC` |
| `0x0B2104` | `EBFFD20C` → `EB0A3D75`<br>XF2 `EB0A5712` | BL `0x3416E0` · `gapless.c:hook_location_parsed`<br>XF2 BL `0x347D54` |
| `0x0D4BF0` | `EBFDC462` → `EB09B2EC`<br>XF2 `EB09CC8D` | BL `0x3417A8` · `gapless.c:hook_mfil_queue`<br>XF2 BL `0x347E2C` |
| `0x10CD14` | `EB00E6B6` → `EB08E46D`<br>XF2 `EB08EC63` | BL `0x345ED0` · `gapless.c:hook_set_vol`<br>XF2 BL `0x347EA8` |
| `0x10CF00` | `EBFFF421` → `EB08E404`<br>XF2 `EB08EBF6` | BL `0x345F18` · `gapless.c:hook_dma_reset`<br>XF2 BL `0x347EE0` |
| `0x10D304` | `EB00DA5D` → `EB08E316`<br>XF2 `EB08EB1C` | BL `0x345F64` · `gapless.c:hook_pcmq_reinit`<br>XF2 BL `0x347F7C` |
| `0x10D39C` | `EBFC4E21` → `EB08E346`<br>XF2 `EB08F196` | BL `0x3460BC` · `gapless.c:hook_decode_loop`<br>XF2 BL `0x3499FC` |
| `0x10D4B8` | `EB000234` → `EB08E2D8`<br>XF2 `EB08EABA` | BL `0x346020` · `gapless.c:hook_eof_drain`<br>XF2 BL `0x347FA8` |
| `0x10D4C0` | `EB000206` → `EB08E2E5`<br>XF2 `EB08F223` | BL `0x34605C` · `gapless.c:hook_eof_stop`<br>XF2 BL `0x349D54` |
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
| `0x10D548` | `EBFFC1F1` → `EB08E199`<br>XF2 `EB08F1EA` | BL `0x345BB4` · `gapless.c:hook_pre_advance`<br>XF2 BL `0x349CF8` |
| `0x10DBC8` | `EA00004E` → `EA08E088`<br>XF2 `EA08E8A8` | B `0x345DF0` · `gapless.c:hook_10dd08`<br>XF2 B `0x347E70` |
| `0x10DC68` | `0A000026` → `0A08E060`<br>XF2 `0A08E880` | B `0x345DF0` · `gapless.c:hook_10dd08`<br>XF2 B `0x347E70` |
| `0x10DCB8` | `EA000012` → `EA08E04C`<br>XF2 `EA08E86C` | B `0x345DF0` · `gapless.c:hook_10dd08`<br>XF2 B `0x347E70` |
| `0x10DCDC` | `EA000009` → `EA08E043`<br>XF2 `EA08E863` | B `0x345DF0` · `gapless.c:hook_10dd08`<br>XF2 B `0x347E70` |
| `0x11AEF8` | `EB0023B2` → `EB08ABD3`<br>XF2 `EB08B2E1` | BL `0x345E4C` · `gapless.c:hook_dma_is_stopped`<br>XF2 BL `0x347A84` |
| `0x141738` | `E3500008` → `E3500020` | `apply_patch.py:main` |
| `0x14173C` | `83A00008` → `83A00020` | `apply_patch.py:main` |
| `0x32DB18` | `0010DD08` → `00345DF0`<br>XF2 `00347E70` | ptr `0x345DF0` · `gapless.c:hook_10dd08`<br>XF2 ptr `0x347E70` |

</details>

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
| `0x049298` | `EB009900` → `EB0BE356`<br>XF2 `EB0BF5A4` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |
| `0x061920` | `EB00375E` → `EB0B81B4`<br>XF2 `EB0B9402` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |
| `0x061AE0` | `EB0036EE` → `EB0B8144`<br>XF2 `EB0B9392` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |
| `0x06862C` | `EB001C1B` → `EB0B6671`<br>XF2 `EB0B78BF` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |
| `0x0DC1E8` | `EBFE4D2C` → `EB099782`<br>XF2 `EB09A9D0` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |
| `0x0DC2D8` | `EBFE4CF0` → `EB099746`<br>XF2 `EB09A994` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |
| `0x0DC3E4` | `EBFE4CAD` → `EB099703`<br>XF2 `EB09A951` | BL `0x341FF8` · `gapless.c:hook_get_view_res`<br>XF2 BL `0x346930` |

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
| `0x059548` | `EB01C8E2` → `EB0BA222`<br>XF2 `EB0BB4F6` | BL `0x341DD8` · `gapless.c:hook_np_scroll_reset`<br>XF2 BL `0x346928` |
| `0x07CB10` | `EB013B70` → `EB0B14EA`<br>XF2 `EB0B2785` | BL `0x341EC0` · `gapless.c:hook_np_scroll_tick`<br>XF2 BL `0x34692C` |
| `0x0C8450` | `000BD464` → `003420B4`<br>XF2 `00346934` | ptr `0x3420B4` · `gapless.c:hook_lcd_blit`<br>XF2 ptr `0x346934` |
| `0x0C92E0` | `EB00097C` → `EB09E2BC`<br>XF2 `EB09F590` | BL `0x341DD8` · `gapless.c:hook_np_scroll_reset`<br>XF2 BL `0x346928` |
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
| `0x02633C` | `00056D48` → `0031C6C4`<br>XF2 `0032066C` | relative `0x3429DC` · `gapless.c:hook_nowplaying_event`<br>XF2 relative `0x345474` |
| `0x03C858` | `EB021DA5` → `EB0C16C6`<br>XF2 `EB0C2836` | BL `0x342378` · `gapless.c:hook_rating_commit`<br>XF2 BL `0x346938` |
| `0x071C00` | `E92D407C` → `EA0B44CC`<br>XF2 `EA0B540C` | B `0x342F38` · `gapless.c:hook_get_resource`<br>XF2 B `0x346C38` |
| `0x07EEE4` | `EA011572` → `EA0B0EF4`<br>XF2 `EA0B1EA7` | B `0x342ABC` · `gapless.c:hook_bind_menu`<br>XF2 B `0x346988` |
| `0x08C678` | `EB002D46` → `EB0ADB9A`<br>XF2 `EB0AE970` | BL `0x3434E8` · `gapless.c:hook_run_tcmd`<br>XF2 BL `0x346C40` |
| `0x09026C` | `E1A0F00C` → `EA0ACAD1`<br>XF2 `EA0ADA1E` | B `0x342DB8` · `gapless.c:hook_vm_native_call`<br>XF2 B `0x346AEC` |
| `0x0902B4` | `E1A0F00C` → `EA0ACABF`<br>XF2 `EA0ADA0C` | B `0x342DB8` · `gapless.c:hook_vm_native_call`<br>XF2 B `0x346AEC` |
| `0x091E2C` | `EB00501C` → `EB0AC199`<br>XF2 `EB0AD2C2` | BL `0x342498` · `gapless.c:hook_hold_post_event`<br>XF2 BL `0x34693C` |
| `0x0A8E28` | `EBFFF427` → `EB0A65C4`<br>XF2 `EB0A76C4` | BL `0x342540` · `gapless.c:hook_hw_key`<br>XF2 BL `0x346940` |
| `0x0A8EBC` | `EBFFC683` → `EB0A66B7`<br>XF2 `EB0A76A1` | BL `0x3429A0` · `gapless.c:hook_hold_timer_start`<br>XF2 BL `0x346948` |
| `0x168D8C` | `00091D70` → `003425E8`<br>XF2 `00346944` | ptr `0x3425E8` · `gapless.c:hook_ui_hold_event`<br>XF2 ptr `0x346944` |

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
| `0x048DC8` | `EB012B2A` → `EB0BEE4D`<br>XF2 `EB0BF79E` | BL `0x344704` · `gapless.c:hook_browse_begin`<br>XF2 BL `0x346C48` |
| `0x048E48` | `E1A0F00A` → `EB0BEF8D`<br>XF2 `EB0BF78A` | BL `0x344C84` · `gapless.c:hook_browse_get_str`<br>XF2 BL `0x346C78` |
| `0x048E78` | `EBFFDF97` → `EB0BEF83`<br>XF2 `EB0BF780` | BL `0x344C8C` · `gapless.c:hook_browse_adj_cmp`<br>XF2 BL `0x346C80` |
| `0x048F58` | `EB023C84` → `EB0BF1E6`<br>XF2 `EB0BF912` | BL `0x3456F8` · `gapless.c:hook_browse_end`<br>XF2 BL `0x3473A8` |
| `0x04C654` | `EBFFD1A0` → `EB0BE46B`<br>XF2 `EB0BEB5B` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci`<br>XF2 BL `0x3473C8` |
| `0x04C688` | `EB00A126` → `EB0BD0E4`<br>XF2 `EB0BE7B7` | BL `0x340A20` · `gapless.c:hook_tr_get_eff_artist`<br>XF2 BL `0x34656C` |
| `0x04C6A8` | `EBFFD18B` → `EB0BE456`<br>XF2 `EB0BEB46` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci`<br>XF2 BL `0x3473C8` |
| `0x04C6FC` | `EBFFD176` → `EB0BE441`<br>XF2 `EB0BEB31` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci`<br>XF2 BL `0x3473C8` |
| `0x04C750` | `EBFFD161` → `EB0BE42C`<br>XF2 `EB0BEB1C` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci`<br>XF2 BL `0x3473C8` |
| `0x04C7C8` | `EBFFD143` → `EB0BE40E`<br>XF2 `EB0BEAFE` | BL `0x345808` · `gapless.c:hook_utf16_cmp_ci`<br>XF2 BL `0x3473C8` |
| `0x06C408` | `EBFFFD04` → `EB0B64C1`<br>XF2 `EB0B6BED` | BL `0x345714` · `gapless.c:hook_get_artist_at_index`<br>XF2 BL `0x3473C4` |
| `0x06D308` | `EBFFFFF8` → `EB0B5600`<br>XF2 `EB0B65B9` | BL `0x342B10` · `gapless.c:hook_get_menu_mask`<br>XF2 BL `0x3469F4` |
| `0x06D314` | `EBFFED45` → `EB0B5636`<br>XF2 `EB0B65B8` | BL `0x342BF4` · `gapless.c:hook_get_menu_bit`<br>XF2 BL `0x3469FC` |
| `0x06FF24` | `CA000073` → `CA0B4BAD`<br>XF2 `CA0B5B1E` | B `0x342DE0` · `gapless.c:hook_setting_val_ext`<br>XF2 B `0x346BA4` |
| `0x086128` | `EBFF95BC` → `EB0AFD79`<br>XF2 `EB0B04A5` | BL `0x345714` · `gapless.c:hook_get_artist_at_index`<br>XF2 BL `0x3473C4` |
| `0x0B0750` | `EBFE3B5B` → `EB0A4115`<br>XF2 `EB0A5D1D` | BL `0x340BAC` · `gapless.c:hook_mhod_hdr`<br>XF2 BL `0x347BCC` |
| `0x0B0A30` | `EBFE0245` → `EB0A4097`<br>XF2 `EB0A576A` | BL `0x340C94` · `gapless.c:hook_mhod_skip`<br>XF2 BL `0x3467E0` |
| `0x0B2164` | `EBFE65DB` → `EB0A3AA4`<br>XF2 `EB0A519C` | BL `0x340BFC` · `gapless.c:hook_mhod_str_read`<br>XF2 BL `0x3467DC` |
| `0x0BEAD0` | `EBFEB352` → `EB0A1B0F`<br>XF2 `EB0A223B` | BL `0x345714` · `gapless.c:hook_get_artist_at_index`<br>XF2 BL `0x3473C4` |
| `0x0C4388` | `EBFEA3D8` → `EB09F9E0`<br>XF2 `EB0A0999` | BL `0x342B10` · `gapless.c:hook_get_menu_mask`<br>XF2 BL `0x3469F4` |
| `0x0C4394` | `EBFE9125` → `EB09FA16`<br>XF2 `EB0A0998` | BL `0x342BF4` · `gapless.c:hook_get_menu_bit`<br>XF2 BL `0x3469FC` |
| `0x0C43AC` | `EAFFFFE9` → `EA09F9F6`<br>XF2 `EA0A0991` | B `0x342B8C` · `gapless.c:hook_set_menu_mask`<br>XF2 B `0x3469F8` |
| `0x0C5260` | `CA000051` → `CA09F709`<br>XF2 `CA0A0667` | B `0x342E8C` · `gapless.c:hook_setting_click_ext`<br>XF2 B `0x346C04` |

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
| `0x046450` | `EB001865` → `EB0BFD0D`<br>XF2 `EB0C03FD` | BL `0x34588C` · `gapless.c:hook_filter_track`<br>XF2 BL `0x34744C` |
| `0x047A50` | `EB0012E5` → `EB0BF78D`<br>XF2 `EB0BFE7D` | BL `0x34588C` · `gapless.c:hook_filter_track`<br>XF2 BL `0x34744C` |
| `0x0482E0` | `EB0010C1` → `EB0BF569`<br>XF2 `EB0BFC59` | BL `0x34588C` · `gapless.c:hook_filter_track`<br>XF2 BL `0x34744C` |
| `0x048E2C` | `EB000DEE` → `EB0BF296`<br>XF2 `EB0BF986` | BL `0x34588C` · `gapless.c:hook_filter_track`<br>XF2 BL `0x34744C` |
| `0x04A7B8` | `EB00078B` → `EB0BEC33`<br>XF2 `EB0BF323` | BL `0x34588C` · `gapless.c:hook_filter_track`<br>XF2 BL `0x34744C` |
| `0x04C4B0` | `EB00004D` → `EB0BE4F5`<br>XF2 `EB0BEBE5` | BL `0x34588C` · `gapless.c:hook_filter_track`<br>XF2 BL `0x34744C` |
| `0x0BFEF8` | `EBFEB247` → `EB0A0D65`<br>XF2 `EB0A1B4F` | BL `0x343494` · `gapless.c:hook_is_same_queue`<br>XF2 BL `0x346C3C` |
| `0x0BFF98` | `EBFEB21F` → `EB0A0D3D`<br>XF2 `EB0A1B27` | BL `0x343494` · `gapless.c:hook_is_same_queue`<br>XF2 BL `0x346C3C` |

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
| `0x0A3ECC` | `EB00C5F9` → `EB0A74EE`<br>XF2 `EB0A8A45` | BL `0x34128C` · `gapless.c:hook_set_soundcheck`<br>XF2 BL `0x3467E8` |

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
| `0x0A3E9C` | `EB00C5ED` → `EB0A75B8`<br>XF2 `EB0A8A53` | BL `0x341584` · `gapless.c:hook_xfade_track_start`<br>XF2 BL `0x3467F0` |

### Settings / defaults

Settings → Crossfade defaults off. It uses bit 26. The XF2 build replaces this overlap and [reuses the bit](#settings-and-crossfade-lengths).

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
| `0x0D5ACC` | `EBFFFFA1` → `EB09B09D`<br>XF2 `EB09C369` | BL `0x341D48` · `gapless.c:hook_slide_to_view`<br>XF2 BL `0x346878` |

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
| `0x0887C4` | `EB004057` → `EB0AE54B`<br>XF2 `EB0B0129` | BL `0x341CF8` · `gapless.c:hook_boot_init`<br>XF2 BL `0x348C70` |
| `0x0A7984` | `EB01AD44` → `EB0A67C6`<br>XF2 `EB0A8BAA` | BL `0x3418A4` · `gapless.c:hook_scsi_exec`<br>XF2 BL `0x34A834` |
| `0x110330` | `E590204C` → `EA08DC1A`<br>XF2 `EA08DDD4` | B `0x3473A0` · `gapless.c:hook_usb_bus_reset_flush`<br>XF2 B `0x347A88` |
| `0x116918` | `E594106C` → `E1A00004` | `apply_patch.py:main` |
| `0x11691C` | `E5910000` → `EB08C2F6`<br>XF2 `EB08C45A` | BL `0x3474FC` · `gapless.c:hook_usb_ep_flush_wait`<br>XF2 BL `0x347A8C` |
| `0x116920` | `E3500000` → `E8BD8038` | `apply_patch.py:main` |
| `0x116924` | `1AFFFFFC` → `E1A00000` | `apply_patch.py:main` |
| `0x154C20` | `E590106C` → `EA07CA52`<br>XF2 `EA07CB9A` | B `0x347570` · `gapless.c:hook_usb_ep0_setup_flush_wait`<br>XF2 B `0x347A90` |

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

<details>
<summary>Tools-only hook destinations</summary>

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0887C4` | `EB004057` → `EB0ADB6B` | BL `0x33F578` · `gapless.c:hook_boot_init` |
| `0x0A7984` | `EB01AD44` → `EB0A5DCB` | BL `0x33F0B8` · `gapless.c:hook_scsi_exec` |
| `0x0C8450` | `000BD464` → `0033F6DC` | ptr `0x33F6DC` · `gapless.c:hook_lcd_blit` |
| `0x0D5ACC` | `EBFFFFA1` → `EB09A6CE` | BL `0x33F60C` · `gapless.c:hook_slide_to_view` |
| `0x168D8C` | `00091D70` → `0033F82C` | ptr `0x33F82C` · `gapless.c:hook_ui_hold_event` |

</details>

### Settings / defaults

Separate output at `build/mini/tools/image.img`.

### Measured effect

The build log reports a 4,572-byte blob and padded OS end `0x340200`. Comparing the stock OS prefix finds five changed words.

### Risks and limits

Track telemetry is limited. This image cannot arm XF2.

## Experimental mixer · XF2

### What you see

Unrelated songs fade into each other for 2, 4 or 6 seconds. Songs that follow each other on an album stay gapless. The build is experimental: a fault restarts the player.

### What the stock firmware does

The native setup at `0x10CC4C` and processor yield paths coordinate playback. IRQ dispatch starts at `0x1582E8`.

### What Snappy changes

Run `firmware/mini/build.sh xf2`. The linker places writable state at `0x34C800`. The interworking pass fixes ARM calls. Hook setup, processor handoff, queue access, mixing and clocks. Observe timer delivery and chain to `0x1582EC`. Bound the copied reset routine’s poll on the chip-ID 0x32 path. The table lists XF2-specific edits. The release tables above show the 77 shared hooks that move in XF2, including the [gapless hooks](#continuous-playback--gapless).

<details>
<summary>XF2-specific patch sites</summary>

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x001000` | `E1A00000` → `E3A02801` | `apply_patch.py:main` |
| `0x00101C` | `0AFFFFFC` → `0A000003` | `apply_patch.py:main` |
| `0x00102C` | `E1A00000` → `EA000006` | `apply_patch.py:main` |
| `0x001030` | `E1A00000` → `E2522001` | `apply_patch.py:main` |
| `0x001034` | `E1A00000` → `1AFFFFF6` | `apply_patch.py:main` |
| `0x001038` | `E1A00000` → `EAFFFFF8` | `apply_patch.py:main` |
| `0x031954` | `E3A00980` → `E3A0070E` | Memory kept from the song cache, 2 MB → 3.5 MB · `apply_patch.py:main` |
| `0x0642C8` | `E59F1010` → `EA0B8836` | B `0x3463A8` · `xfade2_watch.h:hook_xf2_cache` |
| `0x078F88` | `EBFFF8BB` → `EB0B42E8` | BL `0x349B30` · `gapless.c:hook_ui_receive` |
| `0x0949BC` | `EB00CB49` → `EB0AC78D` | BL `0x3467F8` · `gapless.c:hook_host_timer_init` |
| `0x0B8080` | `EA0030B4` → `EA0A3AAC` | B `0x346B38` · `xfade2_menus.h:hook_reset_menus` |
| `0x0D3FA0` | `EBFD32EE` → `EB09D45C` | BL `0x349118` · `xfade2_firmware.h:hook_xf2_keep_cache` |
| `0x10B15C` | `EBFDB326` → `EA08ECBE` | B `0x34645C` · `xfade2_watch.h:hook_xf2_cpu_yield` |
| `0x10B198` | `E580B004` → `EA08ECBA` | B `0x346488` · `xfade2_watch.h:hook_xf2_cop_yield` |
| `0x10B1AC` | `1AFFFFEC` → `EA08ECC6` | B `0x3464CC` · `xfade2_watch.h:hook_xf2_cop_resume` |
| `0x10CC4C` | `E92D4FF0` → `EA08F192` | B `0x34929C` · `xfade2_firmware.h:hook_xf2_setup` |
| `0x10CE60` | `EB010694` → `EB08F0A0` | BL `0x3490E8` · `xfade2_firmware.h:hook_xf2_codec_change` |
| `0x110930` | `E5940008` → `EA08E10D` | B `0x348D6C` · `xfade2_firmware.h:hook_xf2_cop_publish` |
| `0x11A640` | `E5901000` → `EB08BAC7` | BL `0x349164` · `xfade2_firmware.h:hook_xf2_parser_busy` |
| `0x11A724` | `E5901000` → `EB08BA8E` | BL `0x349164` · `xfade2_firmware.h:hook_xf2_parser_busy` |
| `0x129F30` | `EBFFC430` → `EB087CAE` | BL `0x3491F0` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A010` | `EBFFC3F8` → `EB087C76` | BL `0x3491F0` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A110` | `EBFFC3B8` → `EB087C36` | BL `0x3491F0` · `xfade2_firmware.h:hook_xf2_next` |
| `0x12A150` | `EBFFC391` → `EB087C29` | BL `0x3491FC` · `xfade2_firmware.h:hook_xf2_peek` |
| `0x141548` | `E59F3024` → `EA081E36` | B `0x348E28` · `xfade2_firmware.h:hook_xf2_sc_alt` |
| `0x14157C` | `E92D4070` → `EA081E21` | B `0x348E08` · `xfade2_firmware.h:hook_xf2_sc` |
| `0x146498` | `E1D110B0` → `EB080A76` | BL `0x348E78` · `xfade2_firmware.h:hook_xf2_alt_load` |
| `0x14E764` | `E590106C` → `EA07DF6E` | B `0x346524` · `xfade2_watch.h:hook_xf2_relocate` |
| `0x14EC48` | `EBFF4622` → `EB07E94B` | BL `0x34917C` · `xfade2_firmware.h:hook_xf2_release` |
| `0x14EFC4` | `E5910000` → `EB07DD48` | BL `0x3464EC` · `xfade2_watch.h:hook_xf2_flush` |
| `0x14F010` | `E5910000` → `EB07DD3C` | BL `0x346508` · `xfade2_watch.h:hook_xf2_prime` |
| `0x151324` | `E59400E0` → `EB07DEE3` | BL `0x348EB8` · `xfade2_firmware.h:hook_xf2_wait` |
| `0x151348` | `EBFB3E4E` → `EA07DF20` | B `0x348FD0` · `xfade2_firmware.h:hook_xf2_acquire` |
| `0x151360` | `EBFEEDBF` → `EB07DF24` | BL `0x348FF8` · `xfade2_firmware.h:hook_xf2_process` |
| `0x1513E4` | `EBFFD0B2` → `EB07DF90` | BL `0x34922C` · `xfade2_firmware.h:hook_xf2_aux` |
| `0x1513F8` | `EBFF241D` → `EB07DF82` | BL `0x349208` · `xfade2_firmware.h:hook_xf2_pack_format` |
| `0x151468` | `EBFF3C22` → `EB07DEE3` | BL `0x348FFC` · `xfade2_firmware.h:hook_xf2_clock` |
| `0x15146C` | `E3A00000` → `EA07DF16` | B `0x3490CC` · `xfade2_firmware.h:hook_xf2_done` |
| `0x1582E8` | `E24EE004` → `EA07B814` | B `0x346340` · `xfade2_watch.h:hook_xf2_irq` |
| `0x168DA4` | `000D20DC` → `00346848` | ptr `0x346848` · `gapless.c:hook_host_timer` |

</details>

### Settings / defaults

Experimental build only. Crossfade starts at 4 s.

#### Settings and crossfade lengths

Settings has the groups the Video uses:

| Group | Rows |
|---|---|
| Playback | Shuffle, Repeat, Crossfade, Sound Check, EQ, Audiobooks |
| Display | Backlight Timer, Contrast, Fast Slide |
| Menus | Main Menu items, Hold Select, Start Radio, Reset Menus |
| General | Date & Time, Language, Clicker, Contacts, Legal |

About and Reset Settings stay at the top level. The groups share the stock Settings → Main Menu screen (`0x278F`). That screen outlives a visit, so opening another group rebuilds its rows. Stock's reload (`0x07EE80`) frees the old rows first and then leaves the old row through them, which restarted the player. `menu_view_reload` selects the first row, binds the new rows and then frees the old ones.

Select steps Crossfade through Off, 2 s, 4 s and 6 s. `Preferences + 0xB34` holds it in bits 26 and 14:

| Bit 14 | Bit 26 | Length |
|---|---|---|
| 0 | 0 | 4 s, also after a reset |
| 0 | 1 | 2 s, the old On |
| 1 | 0 | 6 s |
| 1 | 1 | Off |

Reset Menus keeps Crossfade and Fast Slide. Like every stock setting, a change reaches the disk at the next disk activity or sleep, so a forced restart right after a change loses it.

Crossfade arms itself when Main is drawn with no song loaded. If it was Off when the current song started, a new length takes effect after that song is unloaded or the player restarts. Changing between lengths, or to Off, applies to the next fade. Off is stock gapless playback and returns the buffer. After a fault, crossfade stays off until the next restart or a change of the setting. A host `DSAR` keeps it off the same way.

#### Memory

The mixer buffer takes 1,517,056 bytes, 8.6 s of audio. It holds the fade plus 3 s, or 8 s in total for a 6 s fade. A song whose buffer is not full near its end, for example after a jump to its last seconds, gets a shorter fade.

Stock holds back 2 MB at startup (`0x031954`), lets the song cache take every 256 KB piece left, then frees the 2 MB for everything else. Shuffling a library of about 7,000 songs uses about 1 MB of it. With the buffer taken from the same 2 MB, a 256 KB decoder allocation failed and the player restarted. The XF2 build holds back 3.5 MB. The song cache is about 6% smaller, and 2.15 MB stays free with the buffer in use.

The supervisor requires recent timer activity before arming. It leaves the piezo timer alone.

### Measured effect

The supervisor enforces its limits only while an XF2 song is loaded or a test hang is pending. Most deadlines are three seconds. The UI has 15 seconds, and AAC frame publication one. A gap of five seconds between checks counts as sleep and restarts every deadline. Removing USB power cancels the active USB deadline.

### Risks and limits

Stage 1 established USB reattachment for four injected stalls on the previous build. A stopped CPU clock or blocked IRQ delivery can prevent detection. Do not run unattended.

## Supervised fault injection · XHNG

### What you see

The test can deliberately stall a subsystem to check recovery.

### What the stock firmware does

The SCSI call at `0x0A7984` normally has no deliberate hang command.

### What Snappy changes

`gapless.c:hook_scsi_exec` accepts a single pending case when armed. `xfade2_watch.h:xf2_trip` records the cause and clears authorization. See the XF2 entry at `0x0A7984` in [USB controls](#usb-controls--live_fb).

The supervisor masks interrupts, saves the fault, revokes authorization and calls the stock REBT dispatcher at `0x000F74`. The direct path writes DEV_RS at `0x000F88`. For chip ID byte `0x32`, `0x001064` leads to the copy of `0x000F9C..0x00139B` into `0x40000400..0x400007FF`. The relocated store from `0x001028` requests reset. If stock returns, the handler waits at `0x342C34`.

### Supervised Stage 1, December 20, 13:30–13:55

On `37b14d08cd1f7daf08aad43aed459b3255ed8e8ccba6cc99d513c191b04a2ff2`, **all four required stalls recovered hands-free**. Times are seconds from injection. The host followed USB enumeration and used `boot()` on the USB screen. Each run reached unarmed idle Main. The safety goal was met. Each strict diagnostic check failed.

| Case | USB drop | Reappeared | USB screen | Expected → reported cause |
|---|---:|---:|---:|---|
| 3 decoder | 3.23 | 24.15 | 26.47 | 3 → 0 |
| 1 IRQ mask | 3.26 | 24.17 | 26.53 | 1 → 0 |
| 2 worker wait | 3.22 | 24.13 | 26.20 | 2 → 0 |
| 4 USB | 3.02 | 23.94 | 26.24 | 4 → 0 |

### GAP A · Reset cause

The old store at `0x342930` put `0x5846E000 | cause` in uncached SDRAM at `0x1038EFE4`, shared with playback stages. NOLOAD only excludes the word from the linked image. OSOS ends at `0x34C800`, the patch clears `[0x34C800,0x379718)`, and the stock data copy at `0x02002C` starts at `0x10390004`. The linked test also seeds the old word and verifies that the stock scatter loader leaves it intact. The loss is bounded by the pre-REBT store and the post-boot XF2S read. The logs lack an intermediate RAM sample, so they cannot distinguish SDRAM loss, a loader overwrite or a later stage write.

The candidate writes the tag at `0x342C1C` through the stock IRAM mailbox accessor `0x000944`. Its chip check at `0x0005FC` selects `0x4001FF34` for ID byte `0x32` and `0x40017F34` otherwise. Stock writes boot mode at +0 and status at +8 (`0x00090C`, `0x00089C`), reads system information at +0x18 and settings at +0x20, clears events at +0x2C (`0x0DD6F0`) and writes +0x30 at `0x0B38C0`. No OSOS caller of that accessor uses +0x34. The reset copy is disjoint.

The boot hook at `0x0887C4` reads the IRAM mailbox once, unconditionally clears the slot to zero, and copies only a valid tagged cause (1–25) into `XF_BOOT_FAULT`. There is no polling, allocation, disk I/O or authorization from retained data. Invalid or absent data means zero, so a later crash without a recorded cause reads `0` rather than a stale value. The separate copy survives playback stage writes until the next successful arm or an explicit host `F7 42 CLRF` clear. XF2S word 11 (byte 44) uses bit 7 as the fault marker, bit 6 to distinguish a live current-boot fault (`1`) from a previous-boot cause (`0`), and bits 1–5 for the cause (1–25). Bit 0 and the upper counters remain intact. The host reports both `last_fault` and `prev_boot_fault`.

**GAP A closed on hardware.** On December 20 at 14:48–14:53, the lead ran case 3 on `fc5a24320a7ed4fa5a3d55cde70b25054a10fd7605b7c484bc6fea58f446abd4`. The Mini reset itself and reached unarmed Main in 38.5 seconds. XF2S retained cause 3 through REBT.

### GAP B · COP sleep and playback

At idle Main, `0x12` timed out with responsive UI, `armed=1` and arm stage 4. The lead used REBT to disarm. Idle needs no decoded frames. The request waits for the COP sleep store at `0x10B198`, where the hook publishes the start time before looping. The normal exit at `0x10B1AC` clears it. With no entry there is no deadline. A genuine stuck entry should still trip after three seconds. The idle result is compatible with an unused path and proves neither injection nor playback protection.

For active native AAC, the CPU needs the COP ready counter at `0x110938` to advance. Without it the producer stops receiving frames and queued audio drains. Test-only `0x16` waits for the real COP (ID `0xAA`) at `0x110930` with supervision live and the native source active. It stalls before cache writeback and ready publication. The CPU IRQ checks the uncached timestamp every 50 ms and trips cause 22 after one second, ahead of the general worker and decoder limits. A normal publication clears its timestamp. Worker and decoder checks only cover their respective ownership intervals. An idle or unsupported track cannot exercise this case.

On the same build, the lead requested `0x16` at Main and started AAC. Stage 7 remained visible with NP frozen at 66 ms. USB and the UI responded, XF2S stayed armed with no fault, and no reset occurred in 90 seconds. The lead recovered over USB with REBT and boot. Ratings and Likes were unchanged.

**What the host trace proves.** XHNG sets a request, without starting the one-second clock. Stock installs the AAC object at `0x01DC04`. Its vtable at `0x025CDC` dispatches slot +12 to `0x110778`. On CPU, the publication hook passes through and clears the stamp. On COP with both gates open it stalls before `0x110938`, so AAC Ready at `0x40008578` cannot consume that credit. A first-frame wedge there cannot produce the observed PCM. The hook now reads the processor byte as stock does at `0x000D68`.

Unicorn reproduces the timeout with CPU publications and a queued slot stuck in state 9. After decode returns, stock drain at `0x10DD90` repeatedly checks `0x1238D0` and `0x11A4AC`. Neither the publication clock nor the old task deadlines cover that wait after ownership ends. The test supplies PCM lengths, processor identity and queue state, and stubs the decoder body, OS services and hardware. **The device observations cannot establish which core published, the stamp value or the exact blocked instruction.** The trace demonstrates a coverage gap. It does not establish that the device reached EOF.

### Audio progress while armed

The CPU IRQ samples the same stock PCM position as F7 53 every 50 ms. The worker at `0x151468` calls `0x1204F8`, which advances engine +0x2E08 at `0x120534`. The watch follows `g_audio_engine` (falling back to `g_dev_ctl.cur_engine` while a track ID is active) through drain and does not gate on DMA started (+0x1940), DMA paused (+0x28) or `g_xf2_polling`, so any armed playing stall (state 0 at +0x2994) trips regardless of stage. Stock `0x1456E4` selects states 3 and 4 for scanning. Pause (1), stop (2), scans, the UI scrub flag, track setup (`g_xf2_opening`, separately bounded by `XF_OPEN` at 3 s) and disarm discard the interval. Seek messages 5 and 12, decode entry, a changed track ID or a changed sample count restart the interval.

More than 1.5 seconds frozen trips cause **23 (`0x17`)** even with live task timestamps. The IRQ cannot safely wait for the decoder, reclaim a DMA slot or transfer a pending COP write to stock. It revokes authorization and uses REBT. Playback does not automatically resume. Cause 23 is separate from the strict `0x16` publication test.

Previously, `xf2_worker_ready` busy-yielded on `IRAM_YIELD()` for 2 seconds during a post-launch publication gap (`n == 0` right after priming 3 slots, e.g. 960 + 1024 + 1024 = 3008 samples / 68 ms for 2112-sample pregap AAC tracks) and then called `xf2_abort_wait(XF_GAP)`. When `g_xf2_producing` was set, `xf2_abort_wait` disarmed XF2 and stopped supervision (`XF2_WATCH_LIVE = 0`) instead of rebooting, beating `0x17` whenever `g_audio_since` started or reset after the worker entered `retry:` and leaving stock playback frozen. `xf2_worker_ready` now sleeps immediately on the stock mailbox (`g_xf2_sleeping = 1`, returning `0`) when `n == 0`, `xf2_signal_ready()` checks `g_xf2_active && g_xf2_sleeping && xf_audio_available(&g_xf2, XF_AUDIO_BLOCK) != 0` under `xf2_irq()` so it does not spuriously wake the sleeping worker when `n == 0`, and `xf2_supervise()` refreshes `g_xf2_worker_at` while the worker is legitimately asleep (`g_xf2_active && !g_xf2_busy && g_xf2_sleeping`) so waiting on the producer cannot falsely trip `XF_WORKER` (while a woken/busy hung worker still trips `XF_WORKER` at 3 s and any real playing stall still trips `0x17` at 1.5 s). `xf2_abort_wait` always calls `xf2_trip(cause)` (REBT with the cause recorded in the IRAM mailbox) so no armed wait timeout can disarm into a frozen state, and `xf2_prepare_next` uses the stock 55-character (`0x37`, `0x000A696C`) path limit rather than 37 decimal, fixing gain-key mismatches on longer `libgpod` filenames.

Host `F7 42 DSAR` always applies immediately, even while stalled: it clears `g_xf2_host_state` to idle, reclaims session and COP gates, stops supervision (`XF2_WATCH_LIVE = 0`, preventing any delayed `XF_DETACH` or `XF_AUDIO_STALL` reboot), and returns playback control to stock without rebooting.

### Track-boundary fallback, runaway-skip guard and XHNG hygiene

On `0c168488`, `xf2_fallback_drain` returned `0` whenever `xf2_on()` was true and `xf2_native_ok()` was false (for example, missing gapless metadata or an unsupported format). `decode_body` then returned immediately without invoking `STOCK_DECODE_LOOP`. Stock `0x10D450` saw `codec_is_eof == 0`, branched past `hook_eof_drain` and `hook_eof_stop` (`xf2_session_end`), kept `g_xf2_policy` and `g_xf2_history.live` set, and advanced immediately to the next track (~2 tracks/s at `pos 0`, `last_play_stage 1`, `cov_seen` rising, audio watchdog inactive because DMA never started).

- **Fallback fix:** `xf2_fallback_drain` no longer returns `0` for non-native tracks; when `g_xf2_active` is set it drains XF2 and restores the stock DMA/pool state, then returns `1` so `decode_body` falls back to stock or legacy playback.
- **Runaway-skip guard:** `xf2_track` records genuine track advances in a wrap-safe 2-slot window. More than 2 advances within 3 seconds while armed disarms XF2 (handing playback back to stock) and writes cause **24 (`0x18`, `XF_RUNAWAY_SKIP`)** to the IRAM fault mailbox (`0x000944` via a non-tail-calling ARM wrapper that returns via `bx lr` to Thumb) and live `XF2S`.
- **Unused XHNG clearing:** an injected `XF_XHNG` that never fired is cleared on track change, session end and disarm so it cannot affect later tracks, while staying armed for the initial track started after idle injection.
- **Armed abort/undef capture (`0x19`):** in XF2 builds only, the stock Undefined Instruction (`0x0001B0`), Prefetch Abort (`0x0001C8`) and Data Abort (`0x0001E0`) calls to `0x03B1F8` branch through `hook_xf2_abort`. When unarmed it chains straight to `0x03B1F8`; when armed it records cause **25 (`0x19`, `XF_ABORT`)** in the IRAM mailbox (disarming CPU supervision to prevent recursion) before chaining to `0x03B1F8` (stock REBT on CPU, stock event/sleep on COP, preserved across any later `xf2_trip`). The detail words keep the abort type, its return address, the task's return address, `r0`, `r4` and up to four code addresses from the task's stack.

### Read-only diagnostic snapshot · XF2D

To capture on-device ground truth during stalls without altering playback or watchdog state, the XF2 build adds a read-only vendor read `F7 42 XF2D` returning a fixed 400-byte (100 × `uint32_t`, little-endian) version-tagged binary struct (`version = 3`). `xf2_diag_snapshot` takes no locks, writes a fresh snapshot with a monotonically increasing `seq` and end-of-copy `copied_at` timestamp, and `F7 42 XF2D` flushes the CPU cache (`STOCK_CACHE_FLUSH`) before `STOCK_USB_BOT_SEND` so USB DMA never reads stale or zero-magic cache lines. `xf2_watch_start`, `xf2_watch_stop`, and `XF2_COP[0]` publication also call `STOCK_CACHE_FLUSH` so COP cache writebacks on `xf2_watch_line` cannot overwrite `XF2_WATCH_LIVE`. During track open (`0x10CC4C..0x10D39C`), `xf2_before_setup` records `g_xf2_open_engine` so `XF2D` reports live engine/PCMQ fields before `hook_decode_loop`, and `xf2_open_mark` stamps open sub-steps `1..7` (`1` `xf2_track`, `2` `hook_mfil_queue`, `3` `xf2_before_setup`, `4` `hook_set_vol`, `5` `hook_dma_reset`, `6` `hook_pcmq_reinit`, `7` `hook_decode_loop`).

| Word(s) | Field | Source / meaning |
|---|---|---|
| `0` | `magic` | `0x58463244` (`"XF2D"`) |
| `1` | `version` | `3` |
| `2` | `size` | `400` (struct size in bytes) |
| `3` | `now_us` | Current `PP5020_USEC_TIMER` (µs) |
| `4` | `xf_writer` | `g_xf2.writer` (XF2 arena source writer index) |
| `5` | `xf_reader` | `g_xf2.reader` (XF2 arena source reader index) |
| `6` | `xf_used` | `g_xf2.produced - g_xf2.reclaimed` (buffered frames `n` in XF2 arena) |
| `7` | `xf_a_published` | Current reader source `published` frames |
| `8` | `xf_a_consumed` | Current reader source `consumed` frames |
| `9` | `xf_a_end` | Current reader source `end` frames |
| `10` | `xf_flags` | Bits: `0` `started`, `1` `paused`, `2` `cancelled`, `4..5` `starved`, `8` `a.eof`, `9` `a.eligible`, `10` `a.decided`, `11` `a.fading` |
| `11` | `pool_slot_bytes` | Stock PCMQ pool slot size `*(pool + 0x2c)` |
| `12` | `engine_slot_bytes` | Stock engine requested slot size `*(engine + 0x90c8)` |
| `13` | `pool_slots` | Stock PCMQ total pool slots `*(pool + 0x1c)` |
| `14` | `slots_primed` | Worker-committed primed slot count `*(engine + 0x1954)` |
| `15` | `pool_ready` | Count of stock pool slots in state `9` (READY) at `pool + 0x30` |
| `16` | `q_credit` | Stock PCMQ mailbox input credit `*(q + 0xe0)` |
| `17` | `dma_started` | Stock engine DMA started flag `*(engine + 0x1940)` |
| `18` | `dma_paused` | Stock engine DMA paused flag `*(engine + 0x28)` |
| `19` | `dma_commits` | `XF2_T.dma_commits` (worker block commits) |
| `20` | `dma_retire_count` | Uncached `XF2_DMA_DIAG[0]` (completed-buffer refills via `hook_xf2_next`) |
| `21` | `dma_last_retire_us` | Uncached `XF2_DMA_DIAG[1]` (timestamp of last `hook_xf2_next` refill, µs) |
| `22` | `dma_underruns` | `XF2_COP[4]` (placeholder refills while armed DMA gate is open) |
| `23` | `eng_2994` | Stock engine state `engine[0x2994]` (`0` playing, `1` paused, `2` stopped, `3/4` scan; `0xffffffff` if engine is null) |
| `24` | `eng_2e08` | Stock played sample counter `*(engine + 0x2e08)` |
| `25` | `cur_tid` | `g_dev_ctl.cur_tid` (active track ID) |
| `26` | `audio_engine` | `g_audio_engine` pointer |
| `27` | `cur_engine` | `g_dev_ctl.cur_engine` pointer |
| `28` | `host_overlay` | Raw `g_host_overlay` (bits `8..15` = scrub-armed flag checked by `xf2_audio_watch`) |
| `29` | `frames_decoded` | Producer cumulative frames decoded in `xf2_decode` |
| `30` | `bytes_read` | Producer latest decoded byte position (`to`, low 32 bits) |
| `31` | `last_read_off` | Producer latest decoded frame start offset (`from`, low 32 bits) |
| `32` | `file_chunk_idx` | Codec frame/chunk index (`*(codec + 0x2cd4)` for AAC, `0xffffffff` otherwise) |
| `33` | `error_codes` | Byte `0`: `g_xf2_host_scsi_code`, byte `1`: `XF2_T.fallback`, byte `2`: `g_xf2.emergencies`, byte `3`: `XF2_T.coverage.fault` |
| `34` | `prod_flags` | Bits: `0` `producing`, `1` `busy`, `2` `sleeping`, `3` `active`, `4` `polling`, `5` `disarming`, `6` `opening`, `7` `pool_wait`, `8..11` `host_state`, `12` `stock_track`, `13` `stock_loop != 0`, `14` `flight`, `15` `eof`, `16..23` `wr - rd`, `24..31` `g_xf2_policy` |
| `35` | `wake_count` | Producer worker-wake count (successful `xf2_signal` mailbox posts) |
| `36` | `watch_live` | `XF2_WATCH_LIVE` (uncached CPU IRQ supervisor live gate) |
| `37` | `cop_since` | `XF_COP_SINCE` (COP sleep entry stamp) |
| `38` | `timer_sample` | `XF_TIMER_SAMPLE` (last TIMER1 IRQ sample) |
| `39` | `xhng` | `XF_XHNG` (pending fault-injection code) |
| `40` | `publish_since` | `XF_PUBLISH_SINCE` (COP publish entry stamp) |
| `41` | `boot_fault` | `XF_BOOT_FAULT` (previous-boot fault word) |
| `42` | `audio_since` | `g_audio_since` (`0x17` audio-stall watchdog stamp) |
| `43` | `worker_at` | `g_xf2_worker_at` (`XF_WORKER` / `XF_POOL` stamp) |
| `44` | `decode_at` | `g_xf2_decode_at` (`XF_DECODER` stamp) |
| `45` | `open_at` | `g_xf2_open_at` (`XF_OPEN` stamp) |
| `46` | `ui_at` | `g_xf2_ui_at` (`XF_UI` stamp) |
| `47` | `usb_at` | `g_xf2_usb_at` (`XF_USB` stamp) |
| `48` | `tick_at` | `g_xf2_tick` (last `xf2_supervise` tick) |
| `49` | `disarm_since` | `g_xf2_disarm_since` (`XF_DETACH` stamp) |
| `50` | `cop0_gate` | `XF2_COP[0]` (CPU→COP active gate) |
| `51` | `cop1_frames` | `XF2_COP[1]` (COP publish counter / heartbeat) |
| `52` | `cop2_wrong_core` | `XF2_COP[2]` (non-COP publish count) |
| `53` | `cop3_dma_gate` | `XF2_COP[3]` (DMA run gate) |
| `54` | `cop7_starve` | `XF2_COP[7]` (starvation fence engine pointer) |
| `55` | `cop_last_publish_us` | Uncached `XF2_DMA_DIAG[2]` (timestamp of last `xf2_cop_publish`, µs) |
| `56` | `last_play_stage` | Raw `XF2_PLAY` (`0x58465000 \| stage` or fault tag) |
| `57` | `stage_ring_total` | Total `xf2_play()` transitions recorded since boot |
| `58..89` | `stage_ring[16]` | 16-entry ring of `{stage, usec}` transitions written by `xf2_play()` |
| `90` | `open_step` | Current open-path sub-step (`1..7`: `xf2_track`, `hook_mfil_queue`, `xf2_before_setup`, `hook_set_vol`, `hook_dma_reset`, `hook_pcmq_reinit`, `hook_decode_loop`) |
| `91` | `open_step_at` | `PP5020_USEC_TIMER` timestamp when `open_step` was recorded (µs) |
| `92` | `open_step_mask` | Bitmask of open sub-steps reached since step `1` (`1 << step`) |
| `93` | `seq` | Monotonically increasing snapshot sequence number (`++g_xf2_diag_seq`) |
| `94` | `copied_at` | `PP5020_USEC_TIMER` at end of snapshot copy, right before `STOCK_CACHE_FLUSH` (µs) |
| `95` | `q_mbox_empty` | Live TPCMQUEUE mailbox empty flag `*(q + 0x1fc0)` (`0` = pending, `!= 0` = empty, `0xffffffff` if null) |
| `96` | `worker_ready_cnt` | Monotonic count of `xf2_worker_ready` entries while armed and active |
| `97` | `worker_sleep_cnt` | Monotonic count of `xf2_worker_ready` returns with `n == 0` (`g_xf2_sleeping = 1`) |
| `98` | `worker_acquire_fail` | Monotonic count of `xf2_worker_acquire` `!slot` pool-backpressure returns |
| `99` | `signal_fail_cnt` | Monotonic count of `xf2_signal` failed mailbox posts (`0x111f48` returned 0) |
| `100` | `track_owner_info` | XF2D v4 (404 B): bits `0..7` track owner (`0` none, `1` native, `2` stock), bits `8..15` native decline reason (`0` none, `1` disarmed, `2` stock_track, `3` policy_off, `4` ring_unflushed, `5` no_entry, `6` no_scratch, `7` bad_packet, `8` unsupported_codec, `9` bad_channels, `10` bad_bits, `11` bad_rate, `12` no_pcmq_worker, `13` handback) |
| `101` | `decode_iters` | XF2D v5 (424 B): total `xf2_decode` main-loop iterations |
| `102` | `decode_yields` | Total `IRAM_YIELD()` calls inside `xf2_decode` |
| `103` | `decode_work_us` | Cumulative microseconds spent decoding/publishing in `xf2_decode` |
| `104` | `decode_wait_us` | Cumulative microseconds spent blocked in `IRAM_YIELD()` inside `xf2_decode` |
| `105` | `decode_wait_reason` | Last `xf2_decode` wait reason (`0` none, `1` cop_flight, `2` arena_full, `3` paused, `4` source_wait, `5` tail_drain, `6` idle_other, `7` pool, `8` usb_pace) |
| `106` | `worker_cpu_us` | XF2D v6 (448 B): cumulative microseconds spent inside `xf2_process()` |
| `107` | `wait_cop_flight_us` | Cumulative `xf2_decode` wait microseconds with reason `cop_flight` |
| `108` | `wait_pool_us` | Cumulative `xf2_decode` wait microseconds with reason `pool` |
| `109` | `wait_arena_full_us` | Cumulative `xf2_decode` wait microseconds with reason `arena_full` |
| `110` | `wait_other_us` | Cumulative `xf2_decode` wait microseconds with any other reason (`paused`/`source_wait`/`tail_drain`/`idle_other`) |
| `111` | `arena_target` | Target arena occupancy in frames (the fade plus 3 s, at most 8 s, at 44.1 kHz, `XF_AUDIO_CAP - XF_AUDIO_BLOCK` at other rates, `0` when inactive); compare against word `6` (`xf_used`) |
| `112` | `decode_exit_tag` | XF2D v7 (452 B): last decode-loop park or exit tag (`0` none, `1` enter, `2` capture_fail, `3` fallback_fail, `4` declined, `5` source_wait, `6` codec_decode, `7` cop_yield, `8` poll_cmd, `9` idle_yield, `10` seek_restart, `11` eof_seamless, `12` eof_tail, `13` stopped, `14` handback, `15` returned) |
| `113` | `usb_progress_at` | XF2D v8 (460 B): `PP5020_USEC_TIMER` timestamp of the last completed SCSI command in `hook_scsi_exec()` (µs) |
| `114` | `spin_loop_id` | Active XF2 wait/spin loop id (`0` none, `1` worker_acquire, `2` quiesce, `3` cancel_flush, `4` format_wait, `5` gain_wait, `6` source_wait, `7` decode_flight, `8` decode_idle, `9` decode_tail, `10` drain, `11` usb_pace, `12` worker_poll) |

Use `python3 tools/mini/mini_xf2_diag.py` for a single decoded JSON snapshot, or `python3 tools/mini/mini_xf2_diag.py --watch N` to sample `N` times every 100 ms into JSONL (retrying/skipping bad or empty reads with stderr logging and flagging `"stale": true` if `seq` fails to increase).

### Offline verification and limits

```sh
firmware/mini/build.sh xf2
python3 tools/mini/mini_xf2_hang_test.py --check-image build/mini/xf2/image.img
python3 tests/mini/check_xf2_reset.py
```

The previously device-tested candidate `cade7f32` (commit `6a60d5d`) fixed the REPO-055 start regression and handled the first two scrubs cleanly, but starved `USB MSC` (OSOS priority `51`) for 3.13 s after the 3rd scrub while audio kept running (`dma_commits` `209 → 344`, `published` `6,144 → 174,080`) until `XF_USB` (`4`) tripped REBT. Stock OSOS priorities (lower = higher: `TPCMQUEUE = 6`, `mp4_aacdec_sync = 7`, `ATAWorkLoop = 8`, `FSsimple = 9`, `USBHandler = 10`, `USB MSC = 51`, `UI = 51`) combined with `IRAM_YIELD()` (`0x4001b410 → 0x10b0ec → 0x77dfc` `PROC_SLEEP`, which halts CPU and resumes the same task without invoking the OSOS scheduler) let higher-priority XF2 loops starve `USB MSC` and `UI`. Every XF2 wait loop (`xf2_worker_acquire`, `xf2_quiesce`, `xf2_cancel`, `xf2_capture_decode_gain`, `xf2_decode_yield`, post-seek `xf2_decode`, `xf2_drain`) now blocks via `xf2_wait_sleep(loop_id)` using real OSOS `OS_TaskSleep(0, 1)` (`0x0009155c`, syscall `20`, 10 ms tick on CPU; `IRAM_YIELD()` fallback on COP), `xf2_decode()` paces decode when `g_xf2_usb_busy` ≥ 20 ms or `UI` ≥ 80 ms while buffered audio is safe, `XF2D` v8 (460 B) adds words `113` (`usb_progress_at`) and `114` (`spin_loop_id`), and generic REBT crumbs record `spin_loop_id` (plus `usb_progress_at` for `XF_USB`). Moving XF2-only helpers to Thumb under `#ifdef PATCH_XFADE2` keeps `.text` at `0x34C800 <= .bss 0x34C800`. The new XF2 candidate SHA-256 is `15831884506ba452ef36e78e2a1e8b18d3de8ac757db773fcb19fb776e872c00`. Both published images (`74c33059…` release, `85fa2435…` tools) are unchanged.

`15831884` was never installed. Its 10 ms sleep on every in-flight frame rounds a 14 ms decode up to two scheduler ticks: the timing model gives 44.4 frames/s against the 43.07 needed for real time. The starvation explanation is also unproven. The recorded `e8076552` run decoded at the same rate for 36 s while USB answered every 100 ms. The next candidate, `70fb0b2314725b455d7238580b7e0061a2acdb9de39f037165cd5928815853d3`, therefore differs as follows:

- An in-flight decode keeps the immediate COP/interrupt wake. It gives up a whole tick only while a USB command has been pending for 20 ms or the UI timer is 80 ms late. The model gives 58.5 frames/s, with USB answered within 94 ms.
- The `XF_USB` crumb stores when the command started, when `XF2D` began its reply, and when the UI last ran. `usb_phase` and `ui_age_us` separate a USB task that never ran from a reply that never finished.
- `mini_xf2_diag.py --watch` ends when the device clock restarts, so it can no longer poll a later boot.
- The USB model now reaches the end of the track, resumes a worker that slept inside a pool wait, and fails on any underrun across the track change.

An earlier build of this change, `0b20c5cd`, crashed on the first decoded frame in both device runs (`XF_ABORT`, `25`). GCC had turned the stock sleep call in the ARM wrapper into a jump. Stock returns with `LDM`/`MOV pc`, which cannot enter Thumb state, so it resumed Thumb code as ARM. `15831884` contains the same defect. The wrapper now keeps its own ARM frame, and `tests/mini/check_xf2_tail_calls.py` rejects this pattern in the linked image on every XF2 build. The Unicorn model cannot see it because its stock stubs return with `bx lr`.

`aedfc67f` played and restarted after three scrubs, then recorded `XF_DECODER` (`3`) after the fourth. The decoder was healthy: its stamp was 41 µs older than the crumb and newer than the supervisor's clock sample, so the unsigned age wrapped to about 71 minutes. Every supervisor deadline had this flaw. They now compare signed ages. USB had also stopped answering 2.4 s earlier, although the decoder yields when USB is overdue, so decoder starvation does not explain that silence. Its cause is still open.

Generic crumbs now store `usb_busy`, `usb_at`, `usb_send_at` and `ui_at` for every cause, in place of the source counters. Crumbs and `XF2D` also report which core each task has run on.

`70fb0b23` played one whole song through about 20 fast-forwards in each of two device runs, with no reboot and 51-56 decoded frames/s. The change to the next song failed both times: the next song stopped at open step 4, stock skipped ahead, and the runaway-skip guard (`24`) handed playback back to stock. The runs also showed that the decode loop runs on the COP, while the output worker, UI, USB and supervisor run on the CPU.

The next candidate, `bcf1d9d3e50621d2fdb647b1e114c0aaa4142c211f988cece79c8e67afb762ce`, differs as follows:

- `decode_body` closes the codec after a native track, as the stock loop does. Without this the first song kept its source open, which is the likely reason that the next one could not open.
- While XF2 is active the output worker polls every 10 ms tick instead of waiting for a wake from the producer. Masking interrupts on the COP does not exclude a CPU task, so a wake could be lost, and in one run the worker slept from the end of the song onwards. `xf2_pump_worker()` is gone.
- REPO-051 and REPO-053 now require exactly one codec close per native track. A separate check covers the polling worker.

`bcf1d9d3` froze after 9 s in its only device run, in a fast-forward and before any song change, and the watchdog rebooted it (`XF_AUDIO_STALL`, `23`). Two assumptions were wrong. The second argument of the stock sleep call is milliseconds, not 10 ms ticks, so the high-priority worker woke about 850 times a second and flushed the cache each time. Decoding fell from about 54 to 48 frames/s. The decoder never returned from the stock seek handler. The polling was suspected and later cleared: `619b1885` and a control run of `70fb0b23` hang the same way without it.

The next candidate, `619b1885587738a6cab6a77dffc9758b6607e9cfdf5db91101fd72969bf77c40`, keeps the codec close and changes the worker:

- While a song decodes, the worker blocks on the stock mailbox and the producer wakes it, as in `70fb0b23`.
- After the last frame, and until the next song decodes, it naps for a real 10 ms and probes again. A full output queue no longer sends it to a blocking wait that nobody ends, which is how `70fb0b23` lost the end of a song.
- A waiting stock message always goes before a nap.

`619b1885` hung in its 7th fast-forward (`23`). A lab build with the same playback code and longer limits (`XF2_FREEZE_DIAG`) then completed the first crossfade on a device: the first song played into its last 3.5 s, the second song faded in, and `cov_faded` rose to 1. This also proves the codec close.

The next candidate, `724caaab17dec30f338db719db3303ddfc177c020ac9553056e38c2a3c7c18a2`, changes the watchdog only:

- A paused player is idle, not stuck. No DMA interrupt arrives during a pause, so the decoder sleeps until resume, sometimes before the pause poll returns, and no heartbeat moves. Earlier builds rebooted about 3 s into a pause (`7`). An unread command still expires after 3 s. A disarm during a pause no longer counts as a dead producer (`17`).
- A stuck USB reply has 12 s before `XF_USB`. A lab run played through a 5.7 s stall that the host's 5 s timeout and reset cleared. Two resets of the preceding build match the old 3 s limit, but their fault codes were lost. The cause of the stall is still open.

On a device `724caaab` paused for 12 s, resumed, and disarmed without a fault. Its song-change run hung in the 4th fast-forward.

Candidate `ec3df2c3fa4dafd7bef375a2c91bb144b6ef95ba843b03216490088a28e5bfb9` fixes that hang and two song-ending faults:

- **Shared flags were cached on the COP.** Stock enables the COP cache at `0x1524D8` with base 0 and size 64 MB, and the mask from `0x1115D4` ignores address bits 28-31. `0x10000000` is therefore cached like `0`, while `0x14000000`, which stock uses for its own shared objects, is not. During a seek the COP could reread its own stale `busy` until the 100 ms quiesce limit (`10`). Watch, sync, COP-gate and mixer state now use `0x14000000`.
- **The COP cannot restart the player.** `0x0F74` does not reboot when the COP calls it, so that trip became a hang. The COP now records the cause and parks, and the CPU supervisor restarts.
- **A late next song shortens the fade.** The first song keeps playing until the next one has a block ready. The fade then covers what is left, at least 250 ms. The mixer used to replay up to 8 blocks and then stall. It holds only inside the last 250 ms.
- **A slightly short ending still fades.** Stock stops 30 AAC frames before the end of one test file, in encoded silence. A song may end up to 1 s before its declared length and keep its fade.
- Uncached mixer state cost about 3% of decode speed. Reading per-chunk constants once restores it.

Twelve device runs of three lab builds with the cache fix had no fast-forward hang; the previous lab build hung in 3 of 8. One run of the lab build of this code made 87 fast-forwards and all five song changes (three fades, two gapless joins) with no underrun or fault. The normal `ec3df2c3` image then passed on a device: a 12 s pause, resume and disarm, and four runs in a row of five song changes each (12 fades, 8 gapless joins, 359 fast-forwards) with no hang or fault. All four used the same six AAC songs. Still open: the host sometimes gets no USB reply for about 6 s, until its own timeout and reset. Playback continues through it. It was seen in five of the 13 runs with the telemetry recorder and in none of the four without it.

The candidate `06f74fac766afa44944301915330bb1f8320b9a62f74a9844091d1e0c625aa6b`, fixes what shuffle, skips and other formats turned up:

- **AAC to MP3 stopped the sound** (fault `23`). At `0x10CE60` stock flushes the queue and stops the channel when the codec changes, with seconds of the current song still queued. XF2 now keeps both running across a join.
- **MP3 was refused, then ran at 75% speed.** Its decoder class `0x20DD8` was missing from the accept list. Its opener (`0xD3F8C`) also switches off the COP cache, which made the copy loop about seven times slower. The cache now stays on while XF2 is armed.
- **A skip could move two songs.** Stock's file parser serves one song at a time (lock at `0x1451D654`). The next open could arrive before the last song's close, fail, and make the player skip again. While armed, an open now waits up to 300 ms for the close.
- **A song could start silent** (fault `23`, once in six shuffle starts). All 32 blocks were queued but DMA never started: the count of queued blocks was missed. The likely cause is a cached engine pointer the CPU still read as 0. Blocks are now counted in uncached memory through the queue's own pointer.
- The runaway-skip guard no longer counts the user's own skips.
- Sample conversion for 24 and 32-bit formats uses 32-bit arithmetic. It matches the old code for every input.

On a device this image passed with no fault or underrun:

| Test | Result |
|---|---|
| Shuffle | 20 silent-start checks, then 12 of 12 song changes faded |
| AAC and MP3 | AAC to MP3, MP3 to MP3, MP3 to AAC, AAC to AAC: 2 fades, 2 gapless joins |
| Apple Lossless | Gapless from and to AAC, skips in and out, pause and resume |
| Next, previous, pause and scrub during a fade | Each did what the key asked; the position held still while paused |
| Skips 4.5 s apart | 25 of 25 moved one song (2 of 14 moved two before the fix) |

The library has one Apple Lossless song, between two AAC songs of its album, so a fade into or out of Apple Lossless is untested.

Still open: the host sometimes gets no USB reply until its own timeout and reset. Reading telemetry about six times a second hit it in 5 of 12 runs of about 14 s, and it cut short 3 of 4 skip runs. Eight starts polled once a second had none. No fault was recorded, and playback was normal up to each timeout.

The current candidate, `4b8940b758e597af0f68e596f42f5c3e066d58f5a4363c0f63883c8c61c37338`, adds the [settings](#settings-and-crossfade-lengths), arms itself and has room for longer fades. On a device:

| Test | Result |
|---|---|
| Fade length from the audio counters | 4 s: 3.93, 3.97 and 3.99 s. 6 s: 6.00 s. Off: no fade, buffer returned |
| Shuffle of the whole library at 6 s | 5 of 5 changes faded |
| Next, previous, pause and scrub during a 6 s fade | Each did what the key asked |
| Apple Lossless at 6 s | Gapless from and to AAC, skips, pause and resume |
| AAC and MP3 at 4 s | Four of four changes, no fault |
| Skips 4.5 s apart at 4 s | 14 of 14 moved one song |
| Setting changed four times during a song | The song played on, no underrun |
| Every group and nested screen | Right rows, and back to the row it was opened from |
| Decoder hang | Recovered hands-free in 39 s |
| Four hours of shuffled playback at 4 s, on USB power | 71 of 71 changes faded, no underrun, fault or USB timeout |

The 6 s and two of the 4 s fade timings, Off, and the keys during a fade ran on `f2549adc`, which differs only in the memory kept from the song cache. Host USB timeouts under heavy polling remain and cut short three test runs. None recorded a fault. Not tested: use and sleep away from USB, and a fade into or out of Apple Lossless.

While armed, `F7 52` always serves the framebuffer. It serves other memory only when no XF2 song is loaded.

`XF2_FREEZE_DIAG` images let the host read all memory and must never be released. Both published images are unchanged.

The Unicorn 2.1 check executes both reset paths, scatter loading at `0x01FF64`, the event clear, boot hook and XF2S (including causes 24, 25, 26 and 27, `CLRF`, and a crash without a cause reading `0`). It checks timer wrap, controls, live task timestamps, first-track start with real stock code, non-native track fallback, unused `XHNG` clearing on track change and disarm, the 3-second runaway-skip guard, armed CPU/COP abort capture (`0x19`), stage-independent `0x17` audio-stall trips (`+0x1940 == 0`, `+0x28 == 1`, `g_xf2_polling == 1`, `cur_engine` fallback, and stock-owned `decode_body`/`STOCK_DECODE_LOOP` freezes), immediate `DSAR` while stalled returning control to stock with no reboot, real-song arm -> play -> seek -> `DSAR` seamless stock hand-back (both native and stock-owned wedged-pool revival, plus `XF_QUIESCE` REBT fallback when the worker is pinned), real-song start past 91 ms + mid-song seek + >10 s continuous production with `used >= 0` at every step and `0x1A` (`XF_ACCOUNT`) REBT guard on broken accounting, native seek at 2.2 s -> 15 s with `0x1B` (`XF_SEEK`) pre-written crumb during `xf2_cancel` and clear on completion + `0x1A`/`0x1B` reboot retention + ≥2× real-time decode headroom with 0 per-block CPU flushes, the exact device sequence (2.4 s native play + 6 scrubs every 1.2 s with 0 trips under a realistic PP5020 `IRAM_YIELD` `PROC_SLEEP` scheduler woken only by COP `0x60007000` clear, 10 ms TIMER1, or 23.22 ms DMA retire, reaching full 220,500-frame runway), a 4-byte-aligned SP sweep across all 8 `SP mod 32` offsets on `xf2_signal_ready()` plus a 5-state worker sleep/waker proof, a 1024-seed dual-core interleaving fuzz on compiled `xf2_check_account()` across the device scrub sequence (`2575, 1252, 13855, 26783` ms and beyond, with `0x1B` cleared: 0 trips) plus a headroom-to-target check verifying `pool_ready <= 6`, `xf_used` filling to `arena_target = 220,500`, 0 underruns, and XF2D v6 counters (`worker_cpu_us`, wait breakdown, `arena_target`), a REPO-045 post-seek restart and native `0x17` check (replaying 2.4 s play with `pool_wait = 1` + PP5020 dual-core 32-byte cache-line model + 4× 1.1 s scrubs + pause/resume and track change after a seek + native `0x17` firing on frozen new audio despite 1.1 s scrubs moving UI pos + bounded 50 ms worker sleep regardless of DMA state), a REPO-047 check (verifying `0x1A`/`0x17` persistent IRAM detail crumbs survive reboot into 88-byte `XF2S`, decode via `mini_xf2_arm`, and clear on `CLRF`; 20 ms / 2-consecutive same-gen `0x1A` debounce; 192 s track crossfade-window entry with `eligible = 1`, seek while eligible near the end, and B-side open with stale worker cache lines under the dual-core cache model with 0 false trips and 0 underruns; and post-seek DMA priming ≥ 4 blocks with ≤ 150 ms restart delay and 120 ms fallback cap), a REPO-049 per-instruction dual-core seek-invariant check (asserting `!(gen even && published < consumed)` at every instruction step on both cores across 1.4 s native play + 6× 1.1 s scrubs with alternating sleeping/awake worker states, failing on `f9cad80` at `stage = 3, published = 0, consumed > 0, gen even` and passing on `c412132c` across > 5.1M checked instructions with 0 underruns, plus `supervise_irq` stage 3/4 skip and persistent-fault `0x1A` debounce), a REPO-051 168 s scrub-replay, native `0x17` new-audio/underrun-burst, and dead-producer `DSAR` check (replaying real song `0x233a72d0` with 1.1 s scrubs up to ~168 s with 0 underruns and pending UI seeks serviced before `codec_decode_frame()`, verifying `0x17` trips at 1.55 s on frozen `dma_commits` even while `dma_retire_count` climbs and on underrun bursts `> 40` in 1.5 s with 10-word detail crumbs and no false trip while paused, and verifying `DSAR` with a dead native producer trips `XF_DETACH` `0x11` → REBT; failing on `1fdca21` and passing on `e8076552`), a REPO-053 track-end crossfade, gapless handover, and generic REBT crumb check (replaying real song `0x233a72d0` to EOF across the `eng[0x2994] = 2` + 500 ms inter-track open gap into Track B, asserting eligible decision, full 88,200-frame fade, complete A drain with `joins = 1`, Track B reaching `stage = 6` with 0 underruns and no REBT, non-eligible gapless handover, and 10-word detail crumbs for `0x11 XF_DETACH` and `0x03 XF_DECODER`; failing on `eb58b66` and passing on `2101228e`), a REPO-055 native start replay and `XF2D` v7 `decode_exit_tag` check (replaying real song `0x233a72d0` from frame 0 with concurrent 50 ms `hook_ui_receive` ticks and strict SPSC `0x111f48` mailbox ownership, verifying 0 UI-task mailbox calls, 0 underruns, steady commits, and non-zero `decode_exit_tag`; failing on `c9c6c85` at ~0.3 s and passing on `cade7f32`), a REPO-057 OSOS-priority USB-progress and wait-loop check (modeling real OSOS priorities `TPCMQUEUE = 6`, `AAC/AudioEngine = 7`, `USBHandler = 10`, `USB MSC = 51`, `UI = 51`, distinguishing `IRAM_YIELD` from `OS_TaskSleep`, enforcing USB progress ≤ 100 ms across the `run5v` 3-scrub sequence, full 32-slot pool, EOF drain, and fade, plus `XF2D` v8 and `XF_USB` detail crumbs; failing on `6a60d5d` and passing on `15831884`), cache-line isolation + real-song native ownership + stock-owned armed playback reaching the last 15 s with 32-slot scrub seeks and changing track cleanly, `xf2_abort_wait` always tripping REBT with the exact cause recorded, `F7 42 XF2D` v8 being read-only and reporting `track_owner`/`native_decline_reason`, decode/worker/wait profiling counters, `decode_exit_tag`, `usb_progress_at`, and `spin_loop_id`, and (when local fixtures are present) 41-char path gain-key binding and 68 ms publication-gap sleep without busy-yield or `XF_GAP` disarm. Pass a build directory containing the previous ELF and images as the optional argument to reproduce 90 seconds without a trip. With the new image the same stage 7 freeze reaches REBT at 1.55 seconds. The model omits the external loader.

### Settings and recovery

Arms itself at Main unless Crossfade is Off or the last restart was a fault. See the [supervised procedure](tools.md#experimental-xf2-and-xhng). Allow 60 seconds for injection and disconnect, then 90 seconds for recovery across up to three new generations. PASS requires hands-free return to ready idle Main with no authorization or pending request and the matching fault. For older images only, `--recovery-only` warns on a cause mismatch. A manual reset invalidates the run. Stop on failure and never retry automatically.
