# Classic 7G · 2.0.5 · Snappy 0.7.6

> [!WARNING]
> Vibe-coded, experimental and unsupported. It can brick this iPod or corrupt its library. See the [disclaimer](../README.md).

| Patch | Effect | Default | Toggle |
|---|---|---|---|
| Menu cleanup, Genius off, no OTG | Compact music menus | On | Menus for visible rows |
| Grouped Settings | Playback, Display, Menus, General | On | Build |
| Hold Select | Song actions after 500 ms | On | Context-dependent |
| Liked, Shuffle Liked | Browse and shuffle five-star songs | On | Menus |
| Recently Added | Newest 15 albums | On | Menu visibility |
| Album Artist, collation | Group and order albums consistently | On | Build |
| Preview and marquee | Correct right pane, scroll long metadata | On | Build |
| Start Radio | Build a local station | On | Radio preference |
| Loudness | Album or track gain | Follows preference | Sound Check |
| Crossfade | Mix eligible joins | 4 s | Playback → Crossfade |
| USB and heartbeat | State, framebuffer and input | On | Build |
| Boot guard and fault handlers | Recover from repeated failures | On | Hold Menu for bypass |

## How this firmware is patched

Set [CLASSIC_OS and CLASSIC_NOR](how-it-works.md#inputs). Run `python3 firmware/classic/build.py`. Compare `build/classic/ram.bin` with [the release digest](../firmware/releases.sha256). The 129,024-byte decrypted body and the intermediate IMG1 are unsafe to flash directly.

The [builder](../firmware/classic/scripts/builder.py) repacks the EFI boot volume. Its Bds stub loads code at `0x083E7000` and an extension at `0x0BF80000`. Short branches reach local trampolines. Two bridges at `0x0BF80B2C` and `0x0BF80B4C` let Thumb functions call ARM services.

The tables list all 111 loader edits and five early runtime edits. Sites are decrypted OS file offsets unless marked VA. Add `0x08000000 − 0xAED8` for the main mapping or `0x22000000` for the low interrupt region. Words are hexadecimal. Entry addresses are virtual. Assembly labels in the tables live inside the builder. Constant edits come from `builder.py:main`.

### What menus-only leaves out

This profile keeps native clock scaling, disk waits, Cover Flow, wheel response, allocation and frame timing. The builder excludes art acceleration and prefetch, the category cache, accelerated cache cleaning and heap bins. That isolates the menu changes from extra memory pressure and timing changes. Performance results for those experiments do not describe this build.

## Boot payload and About

### What you see

About identifies Snappy 0.7.6.

### What the stock firmware does

The version format begins at `0x165B54`. The heap limit at `0x5631C` assumes all upper memory is available.

### What Snappy changes

Replace the version fields. Reserve 1 MiB for the extension, state and diagnostics.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x165B54` | `252E6425` → `70616E53` | About version tag |
| `0x165B58` | `64252E64` → `30207970` | About version tag |
| `0x165B5C` | `00000000` → `362E372E` | About version tag |
| `0x165B60` | `252E6425` → `00000000` | About version tag |
| `0x05631C` | `E5850000` → `EB0E70E9` | `0x083E77F0` · `builder.py:heap_limit_hook` |

### Settings / defaults

Fixed by the [release profile](../firmware/classic/build.py).

### Measured effect

The builder checked a 404-byte stub and placed 18,404 bytes at body offsets `0x1A730` through `0x1EF13`. It reported 1,532 bytes spare.

### Risks and limits

A larger payload can overlap the next boot structure. Recheck placement after linking.

## Music menu cleanup

### What you see

Compilations disappears as a separate row. Its albums stay grouped. Display retains Backlight and Brightness.

![Classic Music before and after, with Liked replacing Genius Mixes in the list](images/classic-music.png)

Both menu comparisons use stock captures and the 0.7.1 UI sweep. The preview panes were blank at capture time.

### What the stock firmware does

The predicate at `0x1EE008` consults a preference. Independent loops count, load, label and reset the rows.

### What Snappy changes

Force compilation sorting on. Compact the list and remap optional preference keys. Hide the unused frame-rate setting at `0x28E828`.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x28E828` | `E1A01004` → `E3A01000` | Settings > 60 fps hidden |
| `0x1EE008` | `E5901024` → `E3A00001` | IsCompilationsSortingEnabled → mov r0, #1 |
| `0x1EE00C` | `E59F2030` → `E12FFF1E` | IsCompilationsSortingEnabled → bx lr |
| `0x1ECD98` | `E3A04007` → `E3A04006` | MusicMenu Liked index 7 → 6 |
| `0x1ECE78` | `E8BD8070` → `EA081A7A` | `0x083E8990` · `builder.py:tramp_music_compact` |
| `0x1ECF84` | `E1A00009` → `EA081A39` | `0x083E8998` · `builder.py:tramp_music_hide_comp` |
| `0x1EB248` | `E3A0000D` → `E3A0000C` | ResetMusicMenu count 13->12 |
| `0x1EB250` | `E3A0600C` → `E3A0600B` | ResetMusicMenu loop 12->11 |
| `0x1EC194` | `E351000D` → `E351000C` | MusicMenu label cmp 13->12 |
| `0x1ECF34` | `E3A0000D` → `E3A0000C` | LoadMusicMenu count 13->12 |
| `0x1ECF40` | `E3A0800C` → `E3A0800B` | LoadMusicMenu loop 12->11 |
| `0x1ED30C` | `0350000C` → `0350000B` | Settings MusicMenu Reset highlight 12->11 |
| `0x1ED328` | `E356000D` → `E356000C` | Settings MusicMenu row count 13->12 |
| `0x1EDED4` | `E3A0300D` → `E3A0300C` | MusicMenu lookup count 13->12 |
| `0x1E77B0` | `E350000C` → `E350000B` | Settings MusicMenu Reset row 12->11 |
| `0x0D21F8` | `E2400902` → `EA0C8596` | `0x083E8980` · `builder.py:tramp_pkey_bit` |
| `0x0E2054` | `E2400902` → `EA0C4601` | `0x083E8988` · `builder.py:tramp_pkey_word` |

### Settings / defaults

Menus controls optional entries. Frame timing remains stock.

### Measured effect

The count edits reduce 13 entries to 12. No separate timing was recorded.

### Risks and limits

A mismatched index can select Reset instead of the last toggle.

## Genius visibility

### What you see

Genius Mixes and the Genius playlist row disappear.

### What the stock firmware does

The Music default at `0x1ECCB8` and the Playlists builder at VA `0x081695B4` use different paths.

### What Snappy changes

Clear the default, intercept visibility lookup and suppress the playlist row during initialization.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1ECCB8` | `E5CC3010` → `E1A00000` | Genius Mixes def_on = 0 |
| `0x2879B0` | `EAFC5F13` → `EA05AF68` | `0x083E8880` · `builder.py:tramp_hide_genius_vis` |
| VA `0x81695B4` | `E59D9028` → `E3A09000` | `album_artist.c:ui_reorder_main_menu_c` |

### Settings / defaults

Off in this build.

### Measured effect

The table shows three controls. No separate navigation timing was recorded.

### Risks and limits

The underlying service is still used by Start Radio.

## On-The-Go

### What you see

The player stops creating and loading its temporary playlist.

### What the stock firmware does

The loader at VA `0x08108FCC` and creation call at VA `0x08108924` normally maintain it.

### What Snappy changes

Return from the loader immediately. Skip the creation call when the main menu initializes.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| VA `0x8108FCC` | `E92D4038` → `E12FFF1E` | `album_artist.c:ui_reorder_main_menu_c` |
| VA `0x8108924` | `EBFD2491` → `E1A00000` | `album_artist.c:ui_reorder_main_menu_c` |

### Settings / defaults

Built in.

### Measured effect

Two runtime edits cover load and creation. No storage saving was measured.

### Risks and limits

Back up existing saved lists before [sync](sync.md).

## Grouped Settings

### What you see

Playback, Display, Menus and General replace a long list. Main and Music share a Menus page.

### What the stock firmware does

The native resource index at `0x40B130` contains 27 types. Settings uses ITEM `0x41` and named screen events.

### What Snappy changes

[Resource generation](../firmware/classic/scripts/resources.py) splits the supplied records. `overlay.S:grouped_resource_lookup` serves replacements first. `menus.S:grouped_menu_getter` maps visible rows back to native indices. Translate both highlights, actions and reset scopes. Return Volume Limit Done one screen.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x11CA58` | `E92D40F8` → `EA0B591E` | `0x083E8000` · `builder.py:grouped_resource_veneer` |
| `0x29047C` | `E1A01000` → `EA058A97` | `0x083E8008` · `builder.py:grouped_name_veneer` |
| `0x1ED15C` | `E92D4FF8` → `EA081761` | `0x083E8010` · `builder.py:grouped_extra_0` |
| `0x1ED258` | `E1560000` → `EB081724` | `0x083E8018` · `builder.py:grouped_extra_1` |
| `0x1ED2F8` | `E1560000` → `EB0816FC` | `0x083E8018` · `builder.py:grouped_extra_1` |
| `0x1DC2E8` | `E3500021` → `EA085B02` | `0x083E8020` · `builder.py:grouped_extra_2` |
| `0x1DC380` | `EB003B5B` → `EB085ADE` | `0x083E8028` · `builder.py:grouped_extra_3` |
| `0x1EBAC8` | `03A00022` → `03A0001D` | Combined Menus row count |

### Settings / defaults

Built in. Native services still save individual choices.

### Measured effect

The combined row limit changes from 34 to 29 in the loader table.

### Risks and limits

Check both reset scopes. Name resolution must fall back for unrelated screens.

## Hold Select

### What you see

A long Select opens song actions on Now Playing and song lists. Like changes to Unlike for a five-star song.

![Song options, the Liked track list and Recently Added albums](images/classic-screens.png)

From left to right, the bundle check shows Start Radio and the 0.7.1 sweep shows Liked and Recently Added.

### What the stock firmware does

The threshold at `0x117438` governs the gesture. Lists and Now Playing commit ratings through separate handlers.

### What Snappy changes

Shorten the hold. Limit the menu to supported contexts. Capture the list rating, resolve its label and commit through the matching handler.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x117438` | `E3A01FFA` → `E3A01F7D` | Hold-Select 500ms threshold |
| `0x16CAA4` | `E92D400E` → `EA0A1ADF` | `0x083E8750` · `builder.py:ctx_add_item_hook` |
| `0x27216C` | `E92D40F8` → `EA060565` | `0x083E8830` · `builder.py:tramp_res_lookup` |
| `0x21D2AC` | `E92D4010` → `EA075917` | `0x083E8838` · `builder.py:tramp_np_like` |
| `0x2A4574` | `E92D4010` → `EA053C67` | `0x083E8840` · `builder.py:tramp_songlist_ctx` |
| `0x134720` | `E92D407C` → `EA0AF81A` | `0x083E78B8` · `builder.py:tramp_show_ctx_menu_guard` |
| `0x2394B4` | `1A00004F` → `1A000066` | `0x0822E77C` · Suppress Hold-Select pop-up on non-song category branch in TrackList |
| `0x2193D8` | `E92D41F0` → `EA0768D0` | `0x083E8848` · `builder.py:tramp_list_like` |

### Settings / defaults

Available on eligible tracks. Release Select normally for a short click.

### Measured effect

The timer constant sets 500 ms. This excludes time to draw the menu.

### Risks and limits

A stale selection can rate the wrong song. Verify the active row.

## Liked

### What you see

Music → Liked shows the current five-star tracks.

### What the stock firmware does

The query at `0x0E2C0C` normally filters the original category. Menu settings and display use separate strings.

### What Snappy changes

Replace those strings and filter on rating 100. Invert key `0x8248` in both preference writers and the reader.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x28E840` | `1A000003` → `EA000003` | `0x0828397C` · Shuffle Liked & Liked obey Settings Main/Music Menu |
| `0x1ECED0` | `0DAD00AA` → `0DAD00AE` | Settings > Music Menu Liked string ID |
| `0x1EDF20` | `0DAD00AA` → `0DAD00AE` | Music Menu Liked pref lookup string ID |
| `0x1ED82C` | `0DAD00AA` → `0DAD00AE` | Settings > Music Menu Liked toggle string ID |
| `0x7EE238` | `0DAD00AA` → `0DAD00AE` | Music Menu Liked string ID |
| `0x743B74` | `52000000` → `4C000000` | Music Menu Liked screen name[0] |
| `0x743B78` | `6F696461` → `64656B69` | Music Menu Liked screen name[1] |
| `0x17271C` | `E92D4070` → `EA0A0401` | `0x083E8850` · `builder.py:tramp_prefs_get` |
| `0x172610` | `E92D41F0` → `EA0A0446` | `0x083E8858` · `builder.py:tramp_prefs_set_main` |
| `0x1729BC` | `E92D41F0` → `EA0A035D` | `0x083E8860` · `builder.py:tramp_prefs_set_music` |
| `0x0E2C0C` | `159000BC` → `EA0C42CD` | `0x083E8870` · `builder.py:tramp_dbquery_filter` |

### Settings / defaults

Visible by default. Use Menus to change it.

### Measured effect

The query tests the live rating. No separate list-open benchmark was recorded.

### Risks and limits

Removing a Like changes the current result. Check the highlight before the next action.

## Shuffle Liked

### What you see

A Main shortcut starts shuffled playback of the same five-star set.

![Classic Main before and after, with Shuffle Liked and Recently Added](images/classic-main.png)

### What the stock firmware does

PushScreen at `0x134394` normally opens a named view.

### What Snappy changes

Capture the controller. Route the new name to the Liked query and shuffle its results. `album_artist.c:ui_reorder_main_menu_c` shifts entries 1–32 in reverse by three slots at VA `0x08746018` with stride `0xA0`. It fills slots 1–3 and 36 with Shuffle Liked, Recently Added, Shuffle Songs and Settings.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x74335C` | `64615200` → `75685300` | Main Menu Shuffle Liked screen name[0] |
| `0x743360` | `535F6F69` → `535F4C66` | Main Menu Shuffle Liked screen name[1] |
| `0x134394` | `EB057038` → `EA0AFCE9` | `0x083E8868` · `builder.py:tramp_push_screen` |
| `0x22D918` | `E28F1E1B` → `EA07178C` | `0x083E8878` · `builder.py:tramp_main_menu_ctrl` |

### Settings / defaults

Shown by default. Main visibility uses the Liked preference hooks.

### Measured effect

The row positions come from the initializer. No start latency was recorded.

### Risks and limits

An empty Liked filter cannot supply a queue.

## Recently Added

### What you see

Main shows recently imported albums.

### What the stock firmware does

The Albums builder at `0x053E80` normally uses the ordinary category order.

### What Snappy changes

Reuse the PushScreen entry above. `builder.py:psh_recent_albums` selects recent mode. `album_artist.c:recent_ht_record` retains added times. `album_artist.c:cmp_album_entry_by_recent` orders the grouped result through the Album Artist hook below.

### Settings / defaults

The initializer marks this Main row visible.

### Measured effect

The result is limited to 15 album groups by the implementation.

### Risks and limits

Reimport dates may differ from original purchase dates.

## Album Artist

### What you see

An artist’s albums appear together by year. A guest credit need not split the album.

### What the stock firmware does

The reader starts a record at `0x095B20`. Native category and browse paths use track artist.

### What Snappy changes

Clear the side tables on load. Capture type 22 and commit at record end in `album_artist.c:aa_on_mhit_done`. Skip conflicting sort metadata for key 7. Share the effective artist across query, label and browse paths. Fall back to the track artist. `aa_build_albums_hook` sorts the artist’s albums.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0952F8` | `EB003569` → `EB0D74E6` | `0x083E77C0` · `builder.py:tramp_aa_rtl_start` |
| `0x095B20` | `EBFF78C5` → `EB0D72DE` | `0x083E77C8` · `builder.py:tramp_aa_mhit_start` |
| `0x095C08` | `EA0000EC` → `EA0D72A6` | `0x083E77D0` · `builder.py:tramp_aa_mhod22` |
| `0x096008` | `E59400BC` → `EB0D71A8` | `0x083E77D8` · `builder.py:tramp_aa_mhit_done` |
| `0x0BE2A0` | `E3570000` → `EB0CD104` | `0x083E77E0` · `builder.py:tramp_aa_skip_mhod52` |
| `0x0951DC` | `EB0105D9` → `EB0D7537` | `0x083E77E8` · `builder.py:tramp_aa_skip_mhod53` |
| `0x045720` | `EB004068` → `EB0EB402` | `0x083E7858` · `builder.py:tramp_aa_sort_ptrlen` |
| `0x045730` | `EB004064` → `EB0EB3FE` | `0x083E7858` · `builder.py:tramp_aa_sort_ptrlen` |
| `0x054398` | `EA00054A` → `EA0E78E6` | `0x083E7860` · `builder.py:tramp_aa_eff_ptrlen` |
| `0x08D3D4` | `0598102C` → `0B0D94D9` | `0x083E7868` · `builder.py:tramp_aa_eff_r8_r1` |
| `0x0D1B3C` | `E594002C` → `EB0C8301` | `0x083E7870` · `builder.py:tramp_aa_eff_r4_r0` |
| `0x0D1B44` | `E5940030` → `EB0C8339` | `0x083E7958` · `builder.py:tramp_aa_disp_r4_r0` |
| `0x0E29E4` | `EBFDCB50` → `EB0C3F53` | `0x083E7860` · `builder.py:tramp_aa_eff_ptrlen` |
| `0x0CA3CC` | `E594102C` → `EB0CA0DF` | `0x083E7878` · `builder.py:tramp_aa_eff_r4_r1` |
| `0x0CA414` | `E594002C` → `EB0CA0CB` | `0x083E7870` · `builder.py:tramp_aa_eff_r4_r0` |
| `0x0CA41C` | `E5940030` → `EB0CA103` | `0x083E7958` · `builder.py:tramp_aa_disp_r4_r0` |
| `0x222A4C` | `EB0204F0` → `EB073F79` | `0x083E7960` · `builder.py:tramp_aa_browse_art` |
| `0x225F00` | `EB01F7C3` → `EB07324C` | `0x083E7960` · `builder.py:tramp_aa_browse_art` |
| `0x2384B8` | `EB01AE55` → `EB06E8DE` | `0x083E7960` · `builder.py:tramp_aa_browse_art` |
| `0x053E80` | `EB00E40F` → `EB0E7A72` | `0x083E7978` · `builder.py:tramp_aa_build_albs` |

### Settings / defaults

Built in.

### Measured effect

No isolated category timing is available for menus-only.

### Risks and limits

Test duplicate titles, missing years and compilations after reload.

## Text order

### What you see

Artist labels and track ordering use consistent comparisons.

### What the stock firmware does

The record comparator reaches distinct four- and five-argument paths at the sites below.

### What Snappy changes

Send the sort key through the Unicode comparator. Use `album_artist.c:aa_collate_4arg` and `aa_collate_5arg` for the two calling conventions.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x045734` | `E5D50015` → `EAFFFFE7` | `0x0803A800` · AA CompareTrackRecords Unicode collator |
| `0x045628` | `EB025504` → `EB0EB484` | `0x083E7968` · `builder.py:tramp_aa_collate4` |
| `0x0456F0` | `EBFFFF55` → `EB0EB454` | `0x083E7970` · `builder.py:tramp_aa_collate5` |

### Settings / defaults

Built in.

### Measured effect

No separate sort benchmark was recorded for this profile.

### Risks and limits

Check accents, empty strings and equal prefixes.

## Right-hand preview

### What you see

Highlighting Shuffle Liked no longer leaves an FM Radio panel behind.

### What the stock firmware does

SwitchLayout at `0x1345E0` resolves the old screen identity.

### What Snappy changes

Route the highlight through `album_artist.c:ui_switch_layout_hook`. It can substitute a layout, skip the switch or call the native resolver.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x1345E0` | `EB056FA5` → `EA0AFC46` | `0x083E8828` · `builder.py:tramp_switch_layout` |

### Settings / defaults

Built in.

### Measured effect

The Classic 0.7.0 changelog reports a visual check of the stuck preview. It gives no frame time.

### Risks and limits

Captures taken during a change can mix two frames.

## Now Playing marquee

### What you see

Long Artist and Album lines scroll.

### What the stock firmware does

The native text flags at the two virtual addresses below are both 1.

### What Snappy changes

Set both flags to 5 during early menu initialization. The native views still animate the text.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| VA `0x8823400` | `00000001` → `00000005` | `album_artist.c:ui_reorder_main_menu_c` |
| VA `0x8823494` | `00000001` → `00000005` | `album_artist.c:ui_reorder_main_menu_c` |

### Settings / defaults

Built in.

### Measured effect

The two flag changes enable scrolling. No scroll speed was measured.

### Risks and limits

Check both the resting and moving text on the player.

## Start Radio

### What you see

Song actions can build a local station.

### What the stock firmware does

The calls at `0x12CD08` and `0x12CD68` ask Genius about eligibility and playback.

### What Snappy changes

Redirect both to [start_radio.c](../firmware/classic/patch/start_radio.c). `radio_can_start` checks eligibility. `radio_start_genius` ranks local tracks and spaces artists. Scratch starts at `0x0BF90100`.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x12CD08` | `E92D4010` → `EA0B1ACC` | `0x083E8968` · `builder.py:tramp_radio_can` |
| `0x12CD68` | `E92D41FC` → `EA0B1AB6` | `0x083E8970` · `builder.py:tramp_radio_start` |

### Settings / defaults

Radio uses inverted preference bit 13.

### Measured effect

The code considers a pool of up to 200 and targets 50 tracks. These are limits.

### Risks and limits

Sparse tags can shorten the station. Keep scratch clear of the extension.

## Sound Check

### What you see

An ordered album can retain intentional differences in volume.

### What the stock firmware does

The player updates Sound Check for each song at `0x17DEB8`.

### What Snappy changes

Choose album gain for album order and track gain for mixed playback through the trampoline below.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x17DEB8` | `E1D018B2` → `EB09D65E` | `0x083E8960` · `builder.py:tramp_loud_sc` |

### Settings / defaults

Follows Sound Check.

### Measured effect

No calibrated output comparison was recorded.

### Risks and limits

Inconsistent tags can create level jumps. Begin at low volume.

## Crossfade

### What you see

Eligible songs overlap. Consecutive album tracks can play continuously.

### What the stock firmware does

Track open at `0x17DEA0` and PCM write at `0x1973B0` follow separate paths. AAC timestamps can include priming beyond nominal duration.

### What Snappy changes

[Crossfade](../firmware/classic/patch/crossfade.c) uses `xfade_on_track_open` and `xfade_pcm_write` to retain the outgoing tail through decoded EOF. Allow 250 ms extra in a 1,200,000-byte buffer. Wrap queue open and reset. Reuse the setting handler to cycle modes.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x17DEA0` | `E5912020` → `EB09D4CA` | `0x083E82F8` · `builder.py:tramp_xfade_open` |
| `0x1973B0` | `EBFA8350` → `EB096F88` | `0x083E8300` · `builder.py:tramp_xfade_pcm` |
| `0x038194` | `220073B0` → `0BF82030` | `0x0BF82030` · `crossfade.c:xfade_entry_vector` |
| `0x03818C` | `220072CC` → `0BF82034` | `0x0BF82034` · `crossfade.c:xfade_entry_vector` |
| `0x1ECC28` | `E92D4010` → `EA08196C` | `0x083E8308` · `builder.py:tramp_xfade_toggle` |

### Settings / defaults

Playback → Crossfade offers Off, 2, 4 or 6 seconds. A tag at Preferences + `0xB79` migrates to 4 seconds once.

### Measured effect

The Classic 0.7.5 changelog reports that comparing decoded length with the old tail capacity exposed a possible loss of 1,883 frames, or 42.70 ms. This is the previous shortfall.

### Risks and limits

Verify skips, cancellation and short tracks. The final soak is pending.

## USB controls

### What you see

The host can read a frame, inspect state and send input.

### What the stock firmware does

Ordinary SCSI, LCD completion, preference writes and wheel events have separate entry points.

### What Snappy changes

Dispatch vendor commands. Record the framebuffer and preference pointer. Deliver input through the wheel handler. The boot service also retains a DFU path.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x160924` | `E285200F` → `EB0A456B` | `0x083E7000` · `builder.py:scsi_dfu_hook` |
| `0x0F8880` | `E5D00000` → `EB0BE714` | `0x083E7600` · `builder.py:read_debug_hook` |
| `0x0DDDB8` | `E1A00008` → `EB0C5206` | `0x083E7700` · `builder.py:lcd_frame_hook` |
| `0x05E66C` | `E3A01001` → `EA0E5481` | `0x083E89A0` · `builder.py:prefs_dirty_hook` |
| `0x09E568` | `E5D13000` → `EB0D505A` | `0x083E7800` · `builder.py:wheel_evt_hook` |

### Settings / defaults

Enabled in the release. See [Classic tools](tools.md#classic).

### Measured effect

The public reader caps transfers at 4,096 bytes. This is a transport limit.

### Risks and limits

A live frame can miss an overlay. Use a trusted host because the firmware exposes additional diagnostics.

## UI heartbeat

### What you see

The guard can detect a stalled interface while leaving animation timing alone.

### What the stock firmware does

The 100 ms governor tick at `0x2DB8` and UI timer start at `0x2921CC` run independently.

### What Snappy changes

Call the poll hook through internal RAM. Publish UI progress without changing its interval. The IRQ gate distinguishes watchdog timer H from native F. Restore routing on return.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x0030D4` | `EB0013F4` → `EB00000E` | `0x22003114` · Timer32 H IRQ expiry gate |
| `0x0030E4` | `E8BD0001` → `EA00000C` | `0x2200311C` · Timer32 IRQ completion |
| `0x003114` | `E3A01103` → `E51FF004` | resident .text IRQ dispatch veneer |
| `0x003118` | `EE110F10` → `083E7CA0` | `0x083E7CA0` · `builder.py:timer32_irq_dispatch` |
| `0x00311C` | `E1800001` → `E51FF004` | resident .text IRQ return veneer |
| `0x003120` | `EE010F10` → `083E7ACC` | `0x083E7ACC` · `builder.py:TIMER32_IRQ_RETURN_ASM` |
| `0x002DB8` | `EBFFFEFB` → `EB001FF0` | `0x2200AD80` · DVFS 100ms tick |
| `0x00AD80` | `00000000` → `E92D500F` | Save caller registers |
| `0x00AD84` | `00000000` → `E59FC008` | Load poll address |
| `0x00AD88` | `00000000` → `E12FFF3C` | Call poll hook |
| `0x00AD8C` | `00000000` → `E8BD500F` | Restore registers |
| `0x00AD90` | `00000000` → `EAFFDF05` | `0x220029AC` · Resume native tick |
| `0x00AD94` | `00000000` → `083E7980` | `0x083E7980` · `builder.py:poll_tick_hook` |
| `0x2921CC` | `EBFA675E` → `EB05857E` | `0x083E88F4` · `builder.py:ui_heartbeat_only_hook` |

### Settings / defaults

Built in. There is no frame-rate setting.

### Measured effect

The tick interval comes from the native timer. It does not measure recovery latency.

### Risks and limits

Interrupt routing faults can prevent the monitor itself from running.

## Boot guard and fault records

### What you see

Hold Menu during startup to bypass patches. Repeated failed starts can also select stock.

### What the stock firmware does

Bds normally launches the OS without a Snappy failure counter. The exception handlers below receive CPU faults.

### What Snappy changes

`builder.py:bds_nor_guard` checks Menu and the counter at VA `0x2203F900`. Record abort, undefined instruction, prefetch, data and fast-interrupt evidence before reset. Preserve 64 bytes at `0x2203F800` and 16 at `0x2203F900` for diagnosis.

| Site | Stock → patched word | Entry and source |
|---|---|---|
| `0x030F44` | `E3A01000` → `EA0F084B` | `0x083E81A0` · `builder.py:crash_abort_hook` |
| `0x038BD4` | `E92D5FFF` → `EA0EE930` | `0x083E81C4` · `builder.py:crash_exc_undef` |
| `0x038C00` | `E92D5FFF` → `EA0EE92F` | `0x083E81EC` · `builder.py:crash_exc_pabt` |
| `0x038C18` | `E92D5FFF` → `EA0EE933` | `0x083E8214` · `builder.py:crash_exc_dabt` |
| `0x038C48` | `E92D5FFF` → `EA0EE612` | `0x083E75C0` · `builder.py:fiq_timer32_gate` |

### Settings / defaults

Bypass after two failed starts. See [recovery](how-it-works.md#usb-and-recovery).

### Measured effect

The Classic 0.7.6 release record reports one installation with full NOR readback and a clean reboot. The final 12-hour soak remains pending.

### Risks and limits

An earlier crash-record mismatch is unexplained. A later empty record cannot resolve it.
