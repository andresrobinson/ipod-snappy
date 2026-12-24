# USB tools

Use only a matching Snappy build on a trusted Linux host. Run from the repository root with Python assertions enabled. Install the dependencies from the [README](../README.md). Create `local/` before capturing. Keep logs, images and identity values private.

For Video and Classic, set `IPOD_SYSFS` to the root of your mounted sysfs and `IPOD_DEV_ROOT` to the device-node directory. Set only the needed target variable, `VIDEO_SERIAL`, `MINI_SERIAL` or `CLASSIC_SERIAL`, from your local inventory. These are required to identify the intended player. Use ordinary access to its SCSI generic node. Do not guess a node, override a failed identity check or run concurrent readers.

Mini tools default to `IPOD_SYSFS=/sys` and `IPOD_DEV_ROOT=/dev`. Override either for a different mount. When `MINI_SERIAL` is unset, the tools read one serial from the repository’s gitignored `local/mini/serial`, trimming surrounding whitespace. This path stays fixed if `MINI_STATE` changes. An explicitly empty variable disables the fallback. Missing or empty identity still blocks discovery.

Stop sync and unmount the music filesystem before UI tests. Start at Main with no popup and the volume low. Take a ratings snapshot first. Confirm the actual display after each input. A timeout can mean a key already landed. Never send it again blindly.

## Video

```sh
python3 -m tools.video.read_ui_snapshot
python3 -m tools.video.safe_screenshot local/frame.png --crop 0,24,64,240
python3 -m tools.video.read_transition_trace --output local/trace
```

- **State** reads 25 halfwords at page `0x8200`. Use `--full` for pane evidence at `0x8000`. The UI publishes data on callbacks. Check stable, focus, selected row, popup flags, slide and dispatch depth. A stale or unstable view cannot authorize Select.
- **Screenshot** is included in Video 0.8.12. Omit the crop for a 320 × 240 image. The crop excludes the final x and y. Each page latches up to 4,096 RGB565 pixels. A full read can take about 85 seconds and moving content can tear. The state and screenshot readers use zero-data `F7 42 K` requests with selector Y. The kernel's autosense bytes carry the result. The Video client refuses `F7 52`.
- **Keys** can send one short press with `python3 -m tools.video.key menu --menu-id 0x5e1e --row 0` when Main row zero is lit and stable. Substitute `select` only after checking the action. The other tools use `IPod.key` and `IPod.scroll` in [ipod_ctl.py](../tools/video/ipod_ctl.py). The K command sends down and up edges. W sends signed wheel ticks. [common.py](../tools/video/common.py) checks the selection before moving and rejects short Select on Now Playing. Prefer the guarded workflows below.
- **Trace** saves the bounded transition ring and a decoded report to a fresh directory. Reprocess a saved trace with `--offline local/trace/trace.bin --output local/review`. Position reads use X and check rollover. A clock sample alone cannot establish continuous sound.

The following commands **send input**. Set `ALBUM_ROWS` to the visible Albums count. For the cover test, `CONTROL_COPY` must identify a private offline copy of the corresponding iPod_Control tree. Use new output directories.

```sh
python3 -m tools.video.check_album_cover_rows "$CONTROL_COPY" --capture --out local/covers
python3 -m tools.video.burst_stress_v2 --seed 27 --layout release --albums "$ALBUM_ROWS" --out local/burst
python3 -m tools.video.visual_sweep --albums "$ALBUM_ROWS" --out local/screens
```

The cover walk and sweep use Video 0.8.12. Use `--layout albpl` for its stress run. Cover capture assumes zero-based Main row 10 unless `--albums-row` overrides it. The sweep starts stopped with no queue. It expects Music, Shuffle Liked, Recently Added, six generated shortcuts, Shuffle Songs, Albums and Settings in that order. It visits the fourth artist and expects multiple albums there. Check the layout before starting. It changes playback. The stress tool also exercises media keys and uses a seeded schedule. `VIDEO_CAMERA` optionally identifies a local camera frame to copy on failure. Review [the gates](testing.md) before starting.

## Classic

```sh
python3 tools/classic/read_debug.py
python3 tools/classic/read_debug.py --screenshot local/classic.png
python3 tools/classic/read_debug.py --input menu
```

The reader takes a per-device lock, checks USB ancestry and SCSI inquiry, and validates the ABDB header. It reads mapped memory in chunks up to 4,096 bytes via `F7 52`. Live frames use the framebuffer pointer. A capture can miss an overlay or span two frames. Check the physical screen. `F7 53` input requires an IACK reply. Avoid Select and select-hold unless you know which row or track has focus. This reader does not install firmware.

## Mini

```sh
python3 tools/mini/ipod_ctl.py state
python3 tools/mini/screenshot.py local/mini.png --scale 2
```

State uses `F7 53`. Screenshot reads 3,960 bytes at `0x103CDC9C` via `F7 52` in 64-byte chunks. Each row uses 36 bytes for 138 two-bit pixels. The tools-only image supports UI evidence with limited track fields.

`ipod_ctl.py key menu`, `wheel 5` and `goto 0` are active examples. The ratings wrapper uses Disk Mode, read-only mounts, unmount and eject before and after the command. It needs udisksctl, findmnt and eject. Keep the filesystem free of other activity. A wheel or Select action on Now Playing can change a rating. The guard requires a verified scrub overlay. Never simulate its session token.

### Experimental XF2 and XHNG

Use [the offline image check](mini.md#supervised-fault-injection--xhng) first. It cannot identify the running image or authorize a flash. Follow the [review and audit gates](testing.md#supervised-hardware-gates). Keep manual recovery available and run one transport at a time.

`python3 tools/mini/mini_xf2_device_test.py` accepts `disk`, `boot`, `audit FILE`, `audit-compare BEFORE AFTER`, `flash IMAGE` and `restore --dry-run`. Omitting `--dry-run` from restore writes the verified recovery partition. Disk may send REBT. Boot requires unmounted partitions and ejects to Main. Audit mounts read-only and runs the in-tree Likes preview. Use a fresh private output path for each audit. Compare before and after every run, including failures.

State defaults to `local/mini`. The lead can reference the existing state in place with `export MINI_STATE="$HOME/ipod-mini-gapless/work/task077/local"`. Do not copy it into the repository. Maintenance commands write locks, audit tokens and backups there. Set `MINI_MANIFEST` and `MINI_LIKES_DIR` to the matching private sync files if they differ from `$MINI_STATE/manifest.json` and `$MINI_STATE/likes-baseline`. Set `MINI_DATABASE_SHA256` to the independently reviewed library digest. Flash also checks the current Disk Mode audit, existing crossfade and shuffle settings, the pinned candidate and a separate owner-approved digest line in `$MINI_STATE/allowlist.sha256`. It preserves the verified full recovery copy, checks partition identity and verifies the written bytes before boot.

For each supervised run, check `python3 tools/mini/mini_xf2_arm.py status` and the screen. Start at idle Main without a pending request. Crossfade must not be Off: the player arms itself, and the test accepts that. Tools-only lacks XF2S. Run `python3 tools/mini/mini_xf2_hang_test.py KIND` once. Cases 1–4 cover IRQ mask, worker, decoder and USB. Case `0x12` requires the COP sleep path. For `0x16`, wait for the prompt after XHNG and start the reviewed native AAC track on the player. Check the screen before each key. Leave volume and settings alone.

The host arms once if the player has not, sends one XHNG, waits up to 60 seconds for disconnect and follows up to three new USB generations for 90 seconds. It calls the shared boot routine once per USB screen generation. Require hands-free recovery to ready unarmed idle Main and a matching cause. Audio stall cause `0x17` indicates a frozen PCM clock and fails the strict `0x16` match. Only `--recovery-only` permits a cause warning on older builds. Stop on failure, preserve evidence and use [manual recovery](how-it-works.md#usb-and-recovery). Never count manual intervention as a pass.

## Installer

`install.py` checks the programs and Python packages Snappy needs and asks before installing each missing group. `--check` only reports.

```sh
python3 install.py
```

On Windows, run `install.cmd`. It checks Windows (for sync) and then WSL (for firmware builds). Linux packages are installed with `apt-get`; other distributions get a list. Python packages go into `local/venv-linux` or `local/venv-win32`, so run sync with that environment's Python.

## Firmware builder page

Build firmware images from a browser. In Linux or WSL, from the repository root:

```sh
python3 tools/webui/server.py
```

Open `http://localhost:8765`. On Windows, `start.cmd` does both steps.

1. Choose Video 5.5G, mini 2G or Classic 7G.
2. Add your [stock firmware](how-it-works.md#inputs). Each file must match its SHA-256, and is kept in the ignored `local/webui/` directory.
3. Keep **Release**, or choose **Custom** to leave features out (Video and Mini only). Features the source cannot compile without are locked. Custom builds go to `build/webui/`, have no published hash and are untested.
4. Build. A release image is offered only if it matches the release hash.

**Check for updates** asks GitHub whether `origin` has a newer `main`. It downloads and changes nothing.

The server listens on this computer only and never writes to a device. Do not write an image to an iPod directly; read [USB and recovery](how-it-works.md#usb-and-recovery).
