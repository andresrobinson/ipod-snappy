# USB tools

Use only a matching Snappy build on a trusted Linux host. Run from the repository root with Python assertions enabled. Install the dependencies from the [README](../README.md). Create `local/` before capturing. Keep logs, images and identity values private.

Set `IPOD_SYSFS` to the root of your mounted sysfs and `IPOD_DEV_ROOT` to the device-node directory. Set only the needed target variable, `VIDEO_SERIAL`, `MINI_SERIAL` or `CLASSIC_SERIAL`, from your local inventory. These are required to identify the intended player. Use ordinary access to its SCSI generic node. Do not guess a node, override a failed identity check or run concurrent readers.

Stop sync and unmount the music filesystem before UI tests. Start at Main with no popup and the volume low. Take a ratings snapshot first. Confirm the actual display after each input. A timeout can mean a key already landed. Never send it again blindly.

## Video

```sh
python3 -m tools.video.read_ui_snapshot
python3 -m tools.video.safe_screenshot local/frame.png --crop 0,24,64,240
python3 -m tools.video.read_transition_trace --output local/trace
```

- **State** reads 25 halfwords at page `0x8200`. Use `--full` for pane evidence at `0x8000`. The UI publishes data on callbacks. Check stable, focus, selected row, popup flags, slide and dispatch depth. A stale or unstable view cannot authorize Select.
- **Screenshot** requires albpl11. Omit the crop for a 320 × 240 image. The crop excludes the final x and y. Each page latches up to 4,096 RGB565 pixels. A full read can take about 85 seconds and moving content can tear. The state and screenshot readers use zero-data `F7 42 K` requests with selector Y. The kernel's autosense bytes carry the result. The Video client refuses `F7 52`.
- **Keys** can send one short press with `python3 -m tools.video.key menu --menu-id 0x5e1e --row 0` when Main row zero is lit and stable. Substitute `select` only after checking the action. The other tools use `IPod.key` and `IPod.scroll` in [ipod_ctl.py](../tools/video/ipod_ctl.py). The K command sends down and up edges. W sends signed wheel ticks. [common.py](../tools/video/common.py) checks the selection before moving and rejects short Select on Now Playing. Prefer the guarded workflows below.
- **Trace** saves the bounded transition ring and a decoded report to a fresh directory. Reprocess a saved trace with `--offline local/trace/trace.bin --output local/review`. Position reads use X and check rollover. A clock sample alone cannot establish continuous sound.

The following commands **send input**. Set `ALBUM_ROWS` to the visible Albums count. For the cover test, `CONTROL_COPY` must identify a private offline copy of the corresponding iPod_Control tree. Use new output directories.

```sh
python3 -m tools.video.check_album_cover_rows "$CONTROL_COPY" --capture --out local/covers
python3 -m tools.video.burst_stress_v2 --seed 27 --layout release --albums "$ALBUM_ROWS" --out local/burst
python3 -m tools.video.visual_sweep --albums "$ALBUM_ROWS" --out local/screens
```

The cover walk and sweep require albpl11. Use `--layout albpl` for its stress run. Cover capture assumes zero-based Main row 10 unless `--albums-row` overrides it. The sweep starts stopped with no queue. It expects Music, Shuffle Liked, Recently Added, six generated shortcuts, Shuffle Songs, Albums and Settings in that order. It visits the fourth artist and expects multiple albums there. Check the layout before starting. It changes playback. The stress tool also exercises media keys and uses a seeded schedule. `VIDEO_CAMERA` optionally identifies a local camera frame to copy on failure. Review [the gates](testing.md) before starting.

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

The revised supervisor is awaiting supervised hang test. Use [the offline image check](mini.md#supervised-fault-injection--xhng) to verify the experimental file without connecting a player. It exits before any input or fault request.

Use only with manual recovery available and someone watching the Mini. Read `python3 tools/mini/mini_xf2_arm.py status` first. XF2S must show the expected test protocol, unarmed idle Main and no pending request. The tools-only image does not implement this protocol.

`mini_xf2_hang_test.py KIND` deliberately stalls one subsystem. Choose one case per supervised run. The runner records the original USB generation, requests ARME and requires an armed response before sending one XHNG. Cases are 1 for masked IRQ, 2 for worker wait, 3 for decoder, 4 for USB and 0x12 for coprocessor sleep. Allow 60 seconds for recovery. A pass requires a new enumeration, matching retained fault, unarmed state and idle Main. On failure stop, preserve evidence and use [manual recovery](how-it-works.md#usb-and-recovery). The previous reset did not establish reliable USB reattachment. Recovery with the stock REBT dispatcher is unverified. No unattended runs.
