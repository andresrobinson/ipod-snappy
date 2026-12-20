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

## Build and boot

Set [CLASSIC_OS and CLASSIC_NOR](how-it-works.md). Run `python3 firmware/classic/build.py`. Compare `build/classic/ram.bin` with [the release digest](../firmware/releases.sha256). This is the **129,024-byte decrypted body**. Neither it nor the intermediate IMG1 is a whole NOR backup. Do not flash either file directly.

The [build entry point](../firmware/classic/build.py) selects the unified bundle with menus-only, USB tools and the release boot guard. [builder.py](../firmware/classic/scripts/builder.py) repacks the EFI volume around a patched Bds boot path. The 404-byte stub runs bounded cache operations. The combined loader and payload use 18,404 bytes at body offsets `0x1A730–0x1EF13`. LZSS uses a 12-bit distance and a 4-bit length code. A canonical Huffman table packs two code lengths per byte. The host decodes both layers and checks equality.

The loader stages code in internal RAM and publishes the main hooks at `0x083E7000` and the extension at `0x0BF80000`. The heap limit at OS file offset `0x5631C` reserves 1 MiB for code, state and tools. Thumb code uses ARM bridges at `0x0BF80B2C` and `0x0BF80B4C`. Check both linked entry offsets and scratch ranges every time the extension moves. A branch into the wrong slot may look valid until a particular menu opens.

## Reading the release edits

The main table has 111 word entries. The following addresses are **decrypted OS file offsets** unless marked VA. For the main mapped region, VA = `0x08000000 + offset - 0xAED8`. The low interrupt region has a different mapping. Five more edits run in the early [Album Artist initializer](../firmware/classic/patch/album_artist.c).

### Views, actions and Settings

- Stock Settings uses serialized rows and named screen events. [formats.py](../firmware/classic/scripts/formats.py) indexes the 27 resource types at `0x40B130` directly in the verified OS. [resources.py](../firmware/classic/scripts/resources.py) splits ITEM 0x41 into groups, reuses native handlers and routes Volume Limit Done back one screen. Lookup at `0x11CA58` and name resolution at `0x29047C` see the overlay first. Main and Music share one Menus page. Getter `0x1ED15C`, comparisons `0x1ED258/2F8`, action `0x1DC2E8` and reset `0x1DC380` translate indices. Test both reset scopes and the last row of each group.
- Shorten the hold threshold at `0x117438`. Replace the context menu at `0x16CAA4` and restrict it at `0x134720` and `0x2394B4` to Now Playing and song lists. The label lookup at `0x27216C` follows the rating. Commit through `0x21D2AC` or `0x2193D8` according to the source. A stale list selection could rate the wrong track.
- PushScreen at `0x134394` routes Liked and Shuffle Liked. The query at `0xE2C0C` filters rating 100. Invert the visibility bit at `0x17271C`, `0x172610` and `0x1729BC` so new preferences show the rows. Reorder Main after capturing its controller at `0x22D918`. Recently Added uses the newest 15 album groups. SwitchLayout at `0x1345E0` selects the appropriate preview instead of leaving a radio panel on screen.
- Keep compilation sorting at `0x1EE008` but remove its menu row at `0x1ECE78` and adjust count, reset and lookup loops. Suppress On-The-Go loading and creation at VAs `0x08108FCC` and `0x08108924`. Hide Genius at VA `0x081695B4`. Existing saved playlists still need protection during sync.
- The native Artist and Album text flags at VAs `0x08823400` and `0x08823494` change from 1 to 5. Check both the resting and scrolling states. Screenshots taken during motion can tear.

### Library and playback

The reader resets its side tables at `0x952F8`, starts each track at `0x95B20`, captures MHOD 22 at `0x95C08` and commits at `0x96008`. Sort-key paths at `0x45720/30` and comparisons at `0x45628/F0` use Album Artist with track-artist fallback. Filter at `0xE29E4` uses the same identity. The artist album list at `0x53E80` sorts by year. Test duplicate names, missing tags and compilations after a database reload.

[Start Radio](../firmware/classic/patch/start_radio.c) replaces the Genius eligibility and start calls at `0x12CD08/68`. The preference uses inverted bit 13. The queue is local, so sparse libraries can yield short stations. At `0x17DEB8`, Sound Check chooses album gain in album order and track gain otherwise. Compare levels across both queue types.

[Crossfade](../firmware/classic/patch/crossfade.c) intercepts track open at `0x17DEA0`, PCM writes at `0x1973B0` and queue open/reset at `0x3818C/94`. The settings handler at `0x1ECC28` cycles four modes. A tag in Preferences + `0xB79` applies the four-second default once. AAC timestamps can include priming beyond nominal duration. Capture through decoded EOF with 250 ms of slack in a 1,200,000-byte buffer. Check short tracks, cancellation and the end of the outgoing song.

### What menus-only excludes

This profile isolates interface and playback changes from timing and memory experiments. The build rejects the performance bundle, artwork prefetch and acceleration, category cache, fast cache cleaning and heap bins. Clock scaling, disk waits, Cover Flow, wheel response, allocation and frame timing stay stock. This avoids imposing extra memory pressure or changing disk and display timing. Display exposes Backlight and Brightness. Offset `0x28E828` hides the old 60 fps row. Some fixed slots remain for binary compatibility.

### Recovery and tools

The heartbeat at `0x2921CC` observes UI progress without changing the stock interval. The timer gate at `0x30D4` distinguishes watchdog H from native F. The return at `0x30E4` restores routing. The Bds guard honors Menu at boot and bypasses patches after two failed starts. Fault handlers at `0x38BD4–0x38C48` save evidence before reset. Preserve the 64 bytes at VA `0x2203F800` and 16 bytes at `0x2203F900` before interpreting a fault. One earlier crash-record mismatch remains unexplained. A later zero record cannot clear that uncertainty. The final 12-hour soak remains pending.

SCSI at `0xF8880`, LCD completion at `0xDDDB8` and input at `0x9E568` support [USB testing](tools.md). Only use a trusted host. The image retains low-level diagnostic capabilities beyond the public reader.
