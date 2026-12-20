# The Snappy test bench

[See the bench photo](images/setup.jpg)

The three iPods share one Ubuntu desktop.
It sends the inputs, reads the screens and records the sound.
A camera keeps watching even when an iPod drops off USB.

## The bench

The photo shows these players from left to right.

- A [Video 5.5G](video.md) in a red case, with an iFlash adapter.
- A [Classic 7G](classic.md) with flash storage.
- A [Mini 2G](mini.md) with flash storage.

All three have had their original drives replaced.
Each has a USB cable at the bottom and a headphone lead at the top.

```mermaid
flowchart LR
    H[Ubuntu desktop] <--> U[USB]
    U <--> V[Video 5.5G]
    U <--> C[Classic 7G]
    U <--> M[Mini 2G]
    V -->|Audio| L[Zoom LiveTrak L6]
    C -->|Audio| L
    M -->|Audio| L
    L -->|Recording| H
    W[Overhead webcam] -->|Stills and clips| H
```

The Zoom LiveTrak L6 on the left is both a mixer and an audio interface.
It records what comes out of the headphone jacks.
That lets us measure a gap, hear where a crossfade starts and compare levels.
The [Mini gapless chart](images/mini.png) shows one such recording.

The webcam sits on a stand above the screens.
It runs 24/7, refreshing a still image and saving short clips.
A clip shows how a highlight moves or whether a label flickers.
A still can answer a simpler question when USB goes away.
Is the player stuck at the logo, or has it already reached Main?

A udev rule lets the host cycle power on each USB port without root.
That leaves the other two players connected.
An iPod has its own battery, so cycling the port may leave it running.

## Hands-free control

Routine tests run over USB. Nobody has to press the buttons.
The tools look up each player by its USB serial on any port.
They check the target again after it reconnects.

The patched firmware handles vendor SCSI commands starting with `F7 xx`.
The available commands depend on the model and build.

- Send key presses and click wheel movement.
- Read a snapshot of the current menu, selection and playback state.
- Read the framebuffer for a screenshot on supported builds.
- Ask the Video to reboot into Disk Mode.
- Read diagnostics such as progress counters and fault records.

The Classic and Mini have their own reset commands.
A reset request alone does not select Disk Mode on the Mini.
See the [F7 table](how-it-works.md#f7-vendor-commands) and [USB tools](tools.md).

Before every key, read the screen and check the selection.
The same wheel movement that scrolls a list can change volume during playback.
Never adjust volume or settings during a test.
Stop if someone is using the player.
If a command times out, check the screen again.
The first press may already have worked.

## Who does what

This project is vibe-coded.

- One human owner chooses the work and approves every firmware flash.
  The owner judges the visuals and does the rare physical reset.
- Claude Code is the lead AI agent.
  It plans the work, writes briefs, runs device tests and checks results.
- AI coding agents write the patches. Most are written by OpenAI Codex.
- A different model reviews each patch before any device test.
  Reviewers include Cursor’s Composer and other models.
  The author and reviewer are always different models.

```mermaid
flowchart TD
    B[Brief] --> W[Write patch]
    W --> R[Independent review]
    R --> O[Offline checks]
    O --> T[Device test]
    T --> A[Audit]
    A --> L[Land change]
    R -->|Revise| W
    A -->|Unexpected change| B
```

### Before a flash

Start with the [stock code in Ghidra](reverse-engineering.md).
Follow the real path from the input to the routine that handles it.
Check what the caller expects when that routine returns.
For example, a drawing hook needs to know who owns the buffer
and when the stock code will reuse it.
Guessing at those details can cost a flash and a recovery.

Run selected stock routines in Unicorn or QEMU-style emulation models.
Host tests exercise the patch logic with controlled inputs.
Neither can tell us exactly what a real LCD or headphone jack will do.

Build twice from the same verified inputs.
The published builds must match their [SHA-256 values](../firmware/releases.sha256)
byte for byte on both runs.
Review any intended change to the image before accepting a new digest.
Only flash a reviewed image after the owner approves that flash.

Between experiments, the Mini’s resting image is the tools-only build.
It keeps stock playback and the USB controls needed for recovery.
That recovery path depends on the player answering over USB.

### Where the music comes from

Plex runs on a separate machine.
It exports a manifest with tracks, Likes and play history.
The Ubuntu desktop runs the [sync](sync.md) with libgpod.
Sync finishes before a device test starts.
This keeps a library update from obscuring a change made by the test.

## How testing happened

These examples come from different runs.
The [release checklist](testing.md) gives the pass conditions for each gate.

### Host tests and builds

`make test` runs without a player.
It uses synthetic libraries to check ratings, playlists and metadata.
Other tests exercise menu navigation, audio mixing and firmware packing.
The build check covers five outputs across the three models.
It includes the Video album test image and the Mini tools-only image.

### Before and after every device test

Record Likes, all ratings, pending rating changes and settings.
Repeat the audit after the run and compare the two snapshots.
A four-star song can lose a star without changing the Likes list.
That is why the audit checks every rating.
Account for normal playback increments separately.
Stop on any unexpected change to user data.

### Video release checks

- **Covers.** Walk every row in Albums and read the screen.
  Compare each thumbnail with the expected artwork from the same sync.
  On the albpl6 test build, 601 of 601 rows matched.
- **Burst stress.** Mix random wheel movements, skips and playback controls.
  Keep the seed so the sequence can be replayed.
  On albpl6, seed 119 produced 14,563 inputs in 2,410 seconds.
  That is just over 40 minutes without a hang.
  The queue refused 6,877 inputs. The runner counted those separately.
- **Visual sweep.** Capture 48 screens and compare them with a baseline.
  Check the differences, then have a person look at the display.
  Moving labels and masked areas need that second look.

### Audio and the final soak

For the Mini test, split a continuous 440 Hz tone into two ten-second AAC files.
Play them back to back with overlap off and record through the L6.
The stock Mini left a 199.5 ms gap.
The patched v80 run measured 0 ms at the same join.
The detector counted gaps longer than 5 ms.
See the [measurement details](mini.md#continuous-playback--gapless).

The final gate is a monitored 12-hour mixed queue.
Check progress, temperature and power along the way.
Stop cleanly and repeat the audit.
The Classic 0.7.6 soak is still pending.

## What went wrong

Some flashes needed recovery before testing could continue.
A software request for Disk Mode is little help if USB has already failed.
Check the [recovery path](how-it-works.md#usb-and-recovery) before a flash.

The experimental Mini crossfade hung and needed a physical reset.
In a recovery test the camera showed Main while USB was still down.
A working screen alone cannot confirm that the host has control again.
XF2 remains supervised.

The owner wanted the Classic menu changes without the performance experiments.
The [menus-only build](classic.md#what-menus-only-leaves-out) keeps playback fixes
and USB tools while returning clocks, artwork, allocation and frame timing
to stock behavior. That keeps extra memory pressure and timing changes
out of the menu tests.
