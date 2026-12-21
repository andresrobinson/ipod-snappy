# Glossary

## Builds and patches

- **`PATCHES`** is the comma-separated list of features selected at build time for Video and Mini. For example, the Mini tools-only build uses `PATCHES=live_fb` for USB controls and keeps stock playback.
- **Release and test images** are builds with different feature sets. A release is the version listed in the [model table](../README.md#models). A test image adds experimental features, such as the experimental Mini XF2 build. Both can have published hashes. Neither label guarantees safety.
- A **hook** redirects stock code to a patch. A **trampoline** is a short piece of code that can bridge a long jump or replay an instruction the hook replaced. See [how a hook returns](how-it-works.md#how-a-hook-returns).

## USB and recovery

- **[F7 commands](how-it-works.md#f7-vendor-commands)** are vendor-specific SCSI requests sent over USB. The first byte is `0xF7`. The model and build determine what the remaining bytes mean. Never use these controls during sync.
- **REBT** is the Classic and Mini reboot request (`F7 42 REBT`). On Mini it calls the stock reset routine without selecting Disk Mode.
- **[Disk Mode](how-it-works.md#usb-and-recovery)** exposes the player as USB storage even when the normal interface cannot start.
- **DFU** stands for Device Firmware Upgrade. It is a low-level USB recovery mode on supported models. It does not mount the music library. A restore can erase the player.

## Testing

- **[XF2](mini.md#experimental-mixer--xf2)** is the experimental Mini crossfade mixer. It can hang and requires supervised testing. It is separate from the release and tools-only builds.
- **[Gates](testing.md)** are checks that must pass before moving on. For example, two builds must match the published hashes, and a device test must leave ratings and settings intact.
