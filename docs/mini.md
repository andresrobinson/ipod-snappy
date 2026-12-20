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

## Build

Set [MINI_STOCK](how-it-works.md). Run `firmware/mini/build.sh`. The [release hashes](../firmware/releases.sha256) cover `build/mini/release/image.img` and `build/mini/tools/image.img`. Both are 4,558,336 bytes. OS offsets below use the virtual mapping at zero. [apply_patch.py](../firmware/mini/patch/apply_patch.py) checks the original sites and adds code at `0x33F000`. The release blob is 40,312 bytes. The OS ends at `0x348E00` after padding. Boot at `0x887C4` clears writable state before hooks use it.

## Where the gap went

![A continuous test tone split between tracks with and without gapless playback](images/mini.png)

The measured dropout in this split-tone test fell from **199.5 ms to 0 ms**. This measures one join. It does not guarantee every codec, file or sample-rate change is seamless.

1. **Read timing.** The stock parser reads the first `0xF4` bytes of a track record but discards timing needed by the player. Hook `0xB0470` to capture pregap at +`0xB8`, sample count at +`0xBC` and postgap at +`0xC8`. Location parsing at `0xB2104` and queueing at `0xD4BF0` carry the identity into playback. Stale or wrong metadata can cut audible samples.
2. **Decode and trim.** Replace the decode-loop call at `0x10D39C`. The [player](../firmware/mini/patch/gapless.c) retains codec callbacks. AAC already omits 1,024 priming samples, so subtract them from pregap with a floor of zero. MP3 adds 528 decoder samples and accounts for a Xing frame when present. ALAC Open at `0xD4A34` starts packet index zero. Decode at `0x4D8CC` increments before fetching. Set codec + `0x8050` to −1 only at a fresh zero-time start. This restores packet zero, or about 93 ms at 44.1 kHz.
3. **Pack PCM.** Trim to the valid sample interval and accumulate bytes in a 32 KiB FIFO. The largest supported decoded frame is 16 KiB. Raise the queue cap at `0x141738/3C` from 8 to 32. Publish complete buffers. Preserve the partial tail so the next track can fill the same buffer. Wait for outstanding coprocessor work before declaring EOF.
4. **Keep output running.** At `0x10D548`, check the next item. Intercept the stop query at `0x11AEF8`, volume at `0x10CD14`, DMA reset at `0x10CF00` and queue initialization at `0x10D304`. The drain and stop calls at `0x10D4B8/C0` keep the pipeline alive only on a compatible natural advance. A veneer at `0x32DB18` routes branches targeting `0x10DD08`. Stop, seek, skip, incompatible format and end of queue need their own cleanup. Listen for stale PCM, clicks or lost final samples.

## Screen and library

- The native metadata area fits only two lines. Move its top to 16 at `0x1B09C0` and reduce the lower panel from 41 to 29 pixels at `0x1B0970`. Three 15-pixel lines now fit with two one-pixel gaps. Compensate progress, volume and rating positions at `0x1AEB9C–0x1AEE58`. Reset and tick marquee together at `0x59548`, `0xC92E0` and `0x7CB10`. The LCD slot at `0xC8450` draws a nine-pixel star only on the active view. Check the shuffle icon and every overlay.
- Stock uses a two-second hold timer. Specialize Select at `0xA8EBC`, post the hold at `0x91E2C` and suppress the trailing release at `0xA8E28`. Resource lookup at `0x71C00` and menu binding at `0x7EEE4` supply Like/Unlike, Browse Artist, Browse Album and Start Radio. Rating commit at `0x3C858` refreshes the list. Test short clicks separately to avoid accidental ratings.
- The filter at `0x46450` and five sibling callers select five-star songs. Queue comparisons at `0xBFEF8/FF98` distinguish filtered playback. The row count at `0xC8368–78` excludes On-The-Go. Radio chooses up to 50 local tracks and spaces artists. Shuffle Liked randomizes the filtered queue. Recently Added ranks the newest 15 albums.
- Capture Album Artist through metadata hooks at `0xB0750`, `0xB2164` and `0xB0A30`. The browse hooks at `0x48DC8–0x48F58` reuse unfiltered results and compare effective artists. The comparator at `0x4C654` and artist lookup at `0x4C688` keep grouping and labels consistent. Check compilations, equivalent accents and missing years after reload.
- At `0xC43AC`, preserve extension bits in the menu mask. Read and click handlers at `0x6FF24` and `0xC5260` expose Fast Slide, Hold Select, Crossfade and Radio on bits 22, 25, 26 and 27 respectively. Podcasts, Composers and Audiobooks start hidden. At `0xD5ACC`, cap the native tick at 15 ms and duration at 60 ms. Check rapid reversals for missed redraws.

## Playback options and tools-only

At `0xA3ECC`, Sound Check applies album gain for ordered albums and track gain elsewhere. The legacy hook at `0xA3E9C` evaluates the next track and conditionally allocates up to 384,000 bytes for two seconds of stereo PCM. Continuous album joins bypass overlap. Leave Crossfade off for gapless measurements. Low memory and impatient skips are useful stress cases.

The tools-only OS ends at `0x340200`. It changes five stock sites for boot, SCSI (`0xA7984`), slide timing observation, UI input (`0x168D8C`) and LCD capture. It leaves playback and About stock. It cannot report the release's track telemetry or arm XF2. The full image also bounds USB flush paths at `0x110330`, `0x116918` and `0x154C20`.

## XF2 is experimental

Run `firmware/mini/build.sh xf2` to compile the separate test image. Its linker script moves writable state to `0x34C800`. The interworking pass fixes ARM calls before linking. The mixer separates decoding, buffering and rendering. Setup at `0x10CC4C` and yield paths at `0x10B15C/198/1AC` coordinate processors. The [supervisor](../firmware/mini/patch/xfade2_watch.h) samples stock IRQ delivery at `0x1582E8` and chains to `0x1582EC`. It requires recent timer activity before arming. It leaves the piezo timer alone. Independent three-second deadlines catch stalled work. Loss of USB power cancels the active USB deadline.

**Supervised hang testing only.** Self-reset works. USB re-attachment after reset remains unresolved. A boot logo alone is insufficient evidence of recovery. Do not run an unattended soak. See the [XHNG procedure](tools.md#mini) before considering any hardware test.
