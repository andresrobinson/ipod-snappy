# Release notes

## Documentation

- Check documentation in Git hooks and on each push and pull request. List all five [build output hashes](README.md#build-output-hashes) and distinguish Mini XF2 recovery from fault retention.

- Add a [reading guide](README.md#start-here), [glossary](docs/glossary.md) and [stock firmware checks](docs/how-it-works.md#inputs). Shorten the bench workflow and consolidate Mini release and XF2 hook tables.
- Show how to install the host test dependencies when `make test` cannot find pytest.

- Add the [bench photo and development process](docs/setup.md). Document independent review, device audits and measured release checks.
- Allow the reviewed bench JPEG by path and digest in the privacy checker’s size rule.

## Video 0.8.12

- Promote the albpl11 build to the 0.8.12 release and retire the separate albpl11 variant.
- Close the Now Playing artwork frame bottom edge at row 178 and align the frame flush with the progress bar at x=17.
- Include album cover rows, Main Menu playlist shortcuts and framebuffer screenshots in the release image.

## Video 0.8.12 TEST albpl11

- Add album rows, Main Menu playlist shortcuts and screenshot reads to the separate test image.

## Video 0.8.11

- Close the lower edge of the Now Playing artwork frame. Keep the picture at 136 × 136 and the time controls in place.
- Include grouped Settings, album browsing, crossfade and bounded USB diagnostics.

## Classic 0.7.6

- Keep menu, playback and USB features. Return artwork, clocks, scrolling, storage waits, allocation and frame pacing to stock behavior.
- Retain the AAC tail fix and remove the 60 fps setting.

## Mini 0.5.2

- Fix XF2 post-seek worker deadlock (`polling=1`/`pool_wait=1` stuck across scrubs) and native `0x17` (`XF_AUDIO_STALL`) blind spot: isolate `busy`, `sleeping`, `polling`, and `pool_wait` onto four disjoint 32-byte cache lines in `xf2_sync_t` (PP5020 caches `0x10000000` SDRAM, so worker dirty-line writebacks previously clobbered `xf2_cancel()`'s cleared `polling`/`pool_wait`); clear `pool_wait`, reset `XF2_DMA_DIAG[3..4]`, flush cache, and wake the worker (`xf2_signal(q)`) in `xf2_cancel()`; re-check `dma_started` and `XF2_A.gen` before every sleep, stamp `XF2_DMA_DIAG[4]`, clear `pool_wait` when `!dma_live`, and flush cache on `!ready && !playing` in `xf2_worker_ready()`; clear `pool_wait` immediately when `!dma_live` in `xf2_signal_ready()` so every worker sleep ends within 50 ms regardless of DMA state; make `xf2_audio_watch()` watch DMA retire count (`XF2_DMA_DIAG[0]`) instead of UI pos (`+0x2e08`) while native without suppressing on scrub overlay or `*seek`; and add the REPO-045 Unicorn replay test (2.4 s play with `pool_wait=1`, dual-core cache model, 1.1 s scrubs, pause/resume and track change after seek, native `0x17` DMA-stall check, and bounded 50 ms sleep check).
- Fix XF2 post-seek `0x1A` (`XF_ACCOUNT`) cross-core race, zero arena headroom with worker running, and host udev `EACCES`/`ENOENT` race: add an atomic `xf_audio.gen` generation seqlock (odd during cancel/init/begin, even when stable, checked by `xf_audio_account_ok()` and `xf2_process()`) plus uncached `g_xf2_sync_uc`/`g_xf2_prod_diag_uc`; cap DMA pool fill at 6 slots (`XF2_DMA_POOL_TARGET`), gate steady-state commits on full 1024-frame blocks (`xf2_block_ready()`), rate-limit lost-wake `q+0x1fc0` re-signals to 20 ms, and raise `XF2_WORKER_RENDER_CHUNK` to 256 so the arena fills to `arena_target` while playing; extend `F7 42 XF2D` to v6 (448 B) with `worker_cpu_us`, broken-down producer wait microseconds (`cop_flight`/`pool`/`arena_full`/`other`), and `arena_target`; retry `EACCES`/`ENOENT` for up to 5 s in `ipod_ctl.open_device_node()`, `mini_xf2_device_test.py`, and `mini_xf2_hang_test.py`; and add a 1024-seed dual-core seek-gen fuzz + headroom-to-target Unicorn check and host retry tests.
- Fix XF2 stage 4 → 6 worker-start deadlock on 4-byte-aligned stock OSOS stacks and harden pool-wait waker guarantees: unify `xf_audio_ready()`/`xf_audio_available()` into a stack-copy-free `xf_audio_probe()` (eliminating the 4-byte overflow of saved `r4` when `SP % 32 == 28` and removing the per-iteration 320-byte `memcpy` inside `xf2_irq()`), capture `XF2_DMA_DIAG[0]` before `IRAM_PCMQ_ACQUIRE()`, gate `g_xf2_pool_wait = 1` strictly on live running DMA (`*(eng + 0x1940) && !*(eng + 0x28)`), add a bounded 50 ms fallback timeout in `xf2_signal_ready()`, and add Unicorn coverage sweeping all 8 `SP mod 32` alignments plus all 5 worker sleep/waker states.
- Fix XF2 native-seek `0x1A` (`XF_ACCOUNT`) false-trip and PP5020 scheduler headroom pacing: fence `xf_audio_init()` (`cancelled = 1`, `writer = reader = 0` before zeroing) and skip `xf2_check_account()` while `XF2_A.cancelled` or the `0x1B` (`XF_SEEK`) crumb is active; wake CPU immediately from `IRAM_YIELD()` (`0x60007000` `PROC_SLEEP`) in `xf2_cop_publish()` on AAC frame completion with a bounded post-wake ready poll in `xf2_decode()`; sleep `TPCMQUEUE` on its mailbox (`0x151330`) when the 32-slot DMA pool is full until `XF2_DMA_DIAG[0]` advances on a DMA retire; and extend `F7 42 XF2D` to v5 (424 B) with `decode_iters`, `decode_yields`, `decode_work_us`, `decode_wait_us`, and `decode_wait_reason`.
- Fix XF2 silent reboot on native seek and restore ≥2× decoder headroom: access `g_xf2` through its uncached SDRAM alias `g_xf2_uc` (`g_xf2 + 0x10000000`, flushed once in `xf2_boot`) so stale cached `consumed` can never trip `0x1A` (`XF_ACCOUNT`) across a seek, remove per-block `STOCK_CACHE_FLUSH()` calls from `xf2_decode` publish and `xf2_process` render while raising `XF2_WORKER_RENDER_CHUNK` to 32, pre-write `0x1B` (`XF_SEEK`) in the IRAM fault mailbox during native seeks and clear on completion, and update `hook_boot_init`/`XF2S`/`CLRF` to retain all causes through `XF_FAULT_MAX` (`0x1B`).
- Fix XF2 dual-core cache-line clobbers of `XF2_WATCH_LIVE` (split COP-written `XF_COP_SINCE`/`XF_PUBLISH_SINCE` onto disjoint 32-byte `xf2_cop_watch`) and `g_xf2_policy` (isolate UI-written `g_xf2_ctl` from `g_xf2_open_step*` with `STOCK_CACHE_FLUSH` on `xf2_track`/`xf2_session_end` and armed `decode_body` entry), stop calling `xf2_cancel(pcmq)` on stock-owned seeks in `decode_body`, handle `g_xf2_need_handback` in-loop on stock-owned `DSAR` using live `*(q + 0x6c)` for `0x14eb78(tx)`, and extend `F7 42 XF2D` to v4 (404 B) with `track_owner` (`none`/`native`/`stock`) and `native_decline_reason` (`0..13`).
- Fix XF2 arena `used` u32 underflow (`-1024` at song start / `-1000` at seek) caused by PP5020 dual-core cache-line false sharing on `g_xf2.produced`/`g_xf2.reclaimed` and `sources[].published`/`consumed`: derive `xf_audio_used()` directly from active sources, isolate producer and consumer fields onto disjoint 32-byte cache lines with `STOCK_CACHE_FLUSH()` at block/lifecycle boundaries, make `xf_audio_available()` read-only, publish `writer` last in `xf_audio_begin()`, and add an armed accounting invariant guard (`0x1A` `XF_ACCOUNT` -> REBT).
- Make XF2 disarm (`F7 42 DSAR`, runaway-skip `0x18`, and format/fallback paths) hand playback back seamlessly to stock/release decode via `xf2_handback` (quiesce worker or REBT with `XF_QUIESCE` if pinned, reset DMA and reinitialize `TPCMQUEUE` to `engine+0x90c8`, pass live `decoded` byte position back to `decode_body`, and continue the same track from the current position without returning early to `0x10d3a0`), and re-read transient `'unknown'` Now Playing overlays for up to 1.5 s in `tools/mini/mini_xf2_device_test.py`.
- Fix XF2 worker lost-wake deadlock in `xf2_signal_ready` (wake whenever `!g_xf2_busy && (g_xf2_sleeping || *(q + 0x1fc0) != 0)` and audio is available, so an idle worker with an empty mailbox is never stranded by a cleared `g_xf2_sleeping` latch) and remove the redundant post-retire `IRAM_YIELD` in `xf2_decode` (`if (!did_work) IRAM_YIELD()`, matching the release gapless loop and lifting the ~50 frames/s double-yield ceiling).
- Fix `F7 42 XF2D` stale/zero-magic reads by calling `STOCK_CACHE_FLUSH` before `STOCK_USB_BOT_SEND`, extend `XF2D` to v3 (400-byte struct) with monotonic `seq`, `copied_at`, live `q_mbox_empty`, and worker/signal counters (`worker_ready_cnt`, `worker_sleep_cnt`, `worker_acquire_fail`, `signal_fail_cnt`), flush `XF2_WATCH_LIVE`/`XF2_COP[0]` in `xf2_watch_start`/`xf2_watch_stop`/`xf2_decode` so COP cannot clobber the watchdog gate, and make `mini_xf2_diag.py --watch` retry/skip bad reads and flag stale `seq` values.
- Extend `F7 42 XF2D` to v2 (372-byte struct) with open-path sub-step markers (`open_step`, `open_step_at`, `open_step_mask` across steps 1–7 from `xf2_track` through `hook_decode_loop`) and capture `g_xf2_open_engine` in `xf2_before_setup` so live engine/PCMQ state is visible during track open; move XF2-only `xf2_boot`, `xf2_host_try_arm` and `xf2_worker_acquire` to Thumb (96 bytes `.text` headroom).
- Add read-only `F7 42 XF2D` diagnostic snapshot (360-byte v1 binary struct with PCM queue, DMA, engine, producer/decoder, watchdog, COP, and 16-entry stage-transition ring) and `tools/mini/mini_xf2_diag.py` (`--watch N` JSONL sampler) to the experimental XF2 build.
- Gate `xf2_signal_ready` on `g_xf2_sleeping && xf_audio_available() != 0` so post-prime publication gaps do not spuriously wake the sleeping worker, and refresh `g_xf2_worker_at` in `xf2_supervise` during legitimate mailbox sleep (`!g_xf2_busy && g_xf2_sleeping`) so waiting on the producer does not falsely trip `XF_WORKER`.
- Fix the XF2 post-prime publication-gap freeze (`xf2_worker_ready` now sleeps on its stock mailbox instead of busy-yielding into `XF_GAP`), fix `xf2_prepare_next` path hashing to use the stock 55-char (`0x37`) limit for longer filenames, and make `xf2_abort_wait` always trigger REBT with the exact cause recorded so no armed stall can disarm into a frozen player.
- Make the XF2 audio-progress watchdog (`0x17`) fire for any armed playing stall after 1.5 s regardless of DMA-started, DMA-paused, polling or `g_audio_engine` gates, and make host `F7 42 DSAR` always disarm immediately without rebooting even while stalled.
- Unconditionally consume and clear the XF2 IRAM fault mailbox at boot, separate previous-boot (`prev_boot_fault`) from live faults in `XF2S`, add explicit host `F7 42 CLRF` clearing, hook armed Undefined/Prefetch/Data Abort vectors (`0x1b0`/`0x1c8`/`0x1e0`) to record cause `0x19` (`XF_ABORT`), and harden `xf2_fallback_drain` and runaway-skip state clearing.
- Fix armed XF2 runaway track skipping by letting non-native tracks fall back to stock playback instead of returning early from `decode_body`. Add a runaway-skip guard (>2 track advances in 3 s disarms XF2 and records cause `0x18`), clear unused `XHNG` on track change/disarm, and test all paths in Unicorn and host tests.
- Add an armed XF2 playback watchdog. A frozen PCM position during normal play triggers REBT with cause 23 after 1.5 seconds. Reproduce the earlier stage 7 timeout and check playback transitions in Unicorn.
- Default Mini discovery to `/sys` and `/dev` and read `local/mini/serial` when `MINI_SERIAL` is unset.

- Record four supervised hands-free recoveries and missing cause codes. Move experimental XF2 reset diagnostics to the stock IRAM mailbox and add an armed AAC coprocessor stall test. The later decoder test confirmed cause 3 survived REBT on hardware.
- Follow REBT generations, boot from the USB screen and require an unarmed idle Main and matching XF2S cause. Add the legacy `--recovery-only` option and supervised Mini maintenance and audit commands.

The release and tools-only images are unchanged by the separate [experimental supervisor reset](docs/mini.md#supervised-fault-injection--xhng).

- Join compatible tracks without draining the audio queue. Restore the first ALAC packet.
- Add Album Artist browsing, synchronized title scrolling, faster slides and a separate tools-only build.
