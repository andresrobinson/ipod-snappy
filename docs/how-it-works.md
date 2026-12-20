# How Snappy patches firmware

## Inputs

### Obtain and verify stock firmware

Start with your own backup of the unmodified Apple firmware for the [exact model and version](../README.md#models). Keep the files in the ignored `local/` directory.

- **Video or Mini** — Use the complete firmware partition from a stock disk backup, including its padding. A whole disk image, music partition or update archive will have a different hash.
- **Classic** — Use both decrypted components from your own stock backup. The boot file must include its IMG1 header. This project supplies neither the binaries nor decryption keys.

Set the [example variables](../README.md#quick-start) to your file paths. From the repository root, run the line for your model before building.

```sh
sha256sum "$VIDEO_STOCK"
sha256sum "$MINI_STOCK"
sha256sum "$CLASSIC_OS" "$CLASSIC_NOR"
```

Compare all 64 hexadecimal digits for each file with its row below. **Stop on any mismatch.** Check the revision, file format and length even if the version shown on screen matches. The [release hashes](../firmware/releases.sha256) apply only to build outputs.

| Variable | Required input | SHA-256 |
|---|---|---|
| VIDEO_STOCK | 96 MiB Video firmware partition | `3b71a461e2165b093885a4f8224c9840a581444cfea4f0ed6d5e9b081f2bf241` |
| MINI_STOCK | Mini firmware partition, build 7.2.6.1 | `68297a76cfde19473a3a04996fb88ccd6520b661dc279c1ddb3824d76a4d763a` |
| CLASSIC_OS | Decrypted Classic operating system | `178923a733182575dbdc9b874ff041ef218fc72a5cde76a4640783f5fff15b25` |
| CLASSIC_NOR | Decrypted 128 KiB Classic boot IMG1 | `3105dbaf13b73834871c2c6fa7fae7ade5378b00ecb13d9761033fbf2d24501a` |

## Build pipeline

```mermaid
flowchart LR
    A[Your stock files] --> B{Stock SHA-256 matches?}
    B -->|No| X[Stop]
    B -->|Yes| C[Link hooks and check sites]
    C --> D[Apply patches and repack]
    D --> E[Local image or boot body]
    E --> F{Release SHA-256 matches?}
    F -->|No| X
    F -->|Yes| G[Reproducible output]
```

[build-all.sh](../scripts/build-all.sh) runs the three builders and checks [five output hashes](../firmware/releases.sha256). Keep assertions enabled. A matching output proves byte identity only. The script does not install firmware. The experimental Mini XF2 build is separate.

## Containers

### Video 5.5G and Mini 2G

The [PortalPlayer v3 parser](../firmware/fw_tool.py) reads a directory at file offset `0x4200`. Each little-endian entry occupies 40 bytes. The type and reversed four-character ID come first. Add `0x200` to the device offset at entry + `0x0C` for the file position. Length is at + `0x10`, entry offset at + `0x18` and checksum at + `0x1C`. Sum section bytes modulo 2³². OS lengths round up to 512-byte sectors.

| Input | Stock layout | Repacking |
|---|---|---|
| [Video](video.md) | OS at `0x4600`, length `0x735A00`. Resources at `0x73A200`. Updater at `0xC3A400`. | Add `0x20000` bytes. Move resources to `0x75A200` and updater to `0xC5A400`. Keep partition size fixed. |
| [Mini](mini.md) | OS at `0x4600`, length `0x33EC40`. Updater at `0x34F800`. | Align code at OS offset `0x33F000`. Release and tools fit before the updater. XF2 needs more room. The repacker trims unused trailing partition space and adjusts placement when necessary. |

Both builders compile freestanding ARM7TDMI code. The linker fixes executable addresses and reserves writable state. The patcher reads the ELF symbol map, checks stock words, writes calls and pointers, appends the binary and updates the directory. A branch site in the model guides uses the OS coordinate system. The directory uses file positions.

### Classic 7G

[Classic](classic.md) needs a decrypted OS for site checks and resource extraction plus a decrypted boot IMG1. The 128 KiB IMG1 has a 2,048-byte header and a 129,024-byte body. The [builder](../firmware/classic/scripts/builder.py) repacks its EFI volume around the Bds boot path. It builds the Settings overlay from the supplied OS.

The payload includes triples of OS offset, expected word and replacement. A zero offset ends the table. LZSS uses a 12-bit distance and a 4-bit length code. Canonical Huffman coding packs two code lengths per byte. The host checks the decoded payload. The stub stages it in internal RAM. The loader checks and applies the edits in memory. The release digest covers the decrypted body alone. It is not a complete NOR image.

## How a hook returns

```mermaid
flowchart TD
    A[Stock caller] --> B{Edited site}
    B -->|BL| C[Save return address]
    B -->|B or pointer| D[Enter replacement or trampoline]
    C --> D
    D --> E[Preserve live registers and flags as needed]
    E --> F{Use original behavior?}
    F -->|Yes| G[Replay displaced work or call native routine]
    F -->|No| H[Supply replacement result]
    G --> I[Restore caller state]
    H --> I
    I --> J[Resume native code]
```

A constant edit needs no hook. An ARM branch encodes a signed displacement in words from the site plus eight bytes. BL sets the link register to the next instruction. B leaves it alone. A callback pointer can be absolute or relative to a table base. The Mini Now Playing slot at `0x2633C` stores the destination minus `0x26318`.

A trampoline is a small block of code between the original site and its destination. It can bridge a long distance or replay an overwritten instruction. For example, the Classic Settings getter branches through `0x083E8010`. The native fallback in [menus.S](../firmware/classic/scripts/menus.S) restores the displaced prologue and continues at `0x081E2288`. ARM and Thumb calls must agree on instruction mode and argument layout. Interrupt hooks must preserve interrupted state. On dual-processor players, publish shared state before the other processor can read it.

## F7 vendor commands

These are SCSI command bytes in hexadecimal. Letters denote ASCII selectors. The same byte can mean different things on each model. Compare the handlers in [Video](../firmware/video/patch/snappy.c), [Mini](../firmware/mini/patch/gapless.c) and [Classic](../firmware/classic/scripts/builder.py) with the [host tools](tools.md).

| Model | Command | Effect and response |
|---|---|---|
| Video | `F7 42 K` / `F7 42 W` | Post button edges or signed wheel ticks to the input mailbox. |
| Video | `F7 42 K`, selector Y | Read a halfword via autosense. Pages include compact UI at `0x8200`, full UI at `0x8000`, trace and test-only framebuffer data. |
| Video | `F7 42 K`, selector X | Read position fields. Check rollover between samples. |
| Video | `F7 52` | Firmware memory reader. The public Video client refuses it. |
| Video | `F7 42 R` | Set boot mode 1 and request a reboot into Disk Mode. |
| Classic | `F7 52` | Read mapped memory, including debug state and the framebuffer. The reader limits chunks to 4,096 bytes. |
| Classic | `F7 53` | Control or inject input. The host requires IACK for input. |
| Classic | `F7 42 REBT` | Flush dirty preferences and request reset. The tools build also contains low-level monitor services. |
| Mini | `F7 52` / `F7 53 01` | Read memory in chunks or request state. Track fields depend on the profile. |
| Mini | `F7 54` | Enable or disable framebuffer snapshots. |
| Mini | `F7 4B 01` / `F7 4B 02` | Send a key action or signed wheel ticks. |
| Mini | `F7 42 REBT` | Call the native reboot dispatcher. The handler sets no separate boot-mode flag. |
| Mini XF2 | `F7 42 XF2S` | Read the 48-byte supervisor status. |
| Mini XF2 | `F7 42 ARME` / `DSAR` | Request arm or disarm. Verify status before proceeding. |
| Mini XF2 | `F7 42 XHNG` | Intentionally stall one subsystem. Supervised testing only. |

Use one trusted host and one request at a time. Verify identity, response length, version and current screen. Transport success does not prove freshness. A timeout does not establish that an action failed. Do not repeat input blindly.

## USB and recovery

Back up music, database, preferences and original firmware independently. Verify the backups before testing. Close library managers and finish writes before any reset. Never use UI commands during sync.

```mermaid
flowchart TD
    A[Start player] --> B{Classic boot guard?}
    B -->|Yes| C{Menu held or two failed starts?}
    C -->|Yes| D[Bypass patches for this boot]
    C -->|No| E[Apply Classic RAM patches]
    B -->|No| F[Video or Mini startup]
    D --> G{Usable UI?}
    E --> G
    F --> G
    G -->|Yes| H[Check state before further tests]
    G -->|No| I[Unlock Hold and reset with Menu + Select]
    I --> J[At logo hold Select + Play/Pause]
    J --> K{Disk Mode enumerates?}
    K -->|Yes| L[Preserve data and assess recovery]
    K -->|No| M[Stop and seek model-specific recovery]
```

Classic records failures in retained memory. Bypass clears the counter and records why it ran. A bypass leaves the installed boot body in place. Video passes early reset through to stock and delays initialization until UI dispatch. Its software Disk Mode request needs a working USB path. Mini XF2 can request reset but cannot guarantee USB recovery.

For manual Disk Mode, unlock Hold and hold Menu and Select until the logo appears. Immediately hold Select and Play/Pause. Confirm that the intended player enumerates before touching its filesystem. If it fails, stop. Disk Mode cannot fix every boot failure. A restore can erase the library. Preserve evidence of interrupted writes and reconcile backups before retrying.
