# How Snappy patches firmware

## Inputs

The paths come from environment variables. SHA-256 covers every byte, including padding. A different region, revision, archive or truncated partition can have the same display version. Stop on mismatch.

| Variable | Required input | SHA-256 |
|---|---|---|
| VIDEO_STOCK | 96 MiB Video firmware partition | `3b71a461e2165b093885a4f8224c9840a581444cfea4f0ed6d5e9b081f2bf241` |
| MINI_STOCK | Mini firmware partition, build 7.2.6.1 | `68297a76cfde19473a3a04996fb88ccd6520b661dc279c1ddb3824d76a4d763a` |
| CLASSIC_OS | Decrypted Classic operating system | `178923a733182575dbdc9b874ff041ef218fc72a5cde76a4640783f5fff15b25` |
| CLASSIC_NOR | Decrypted 128 KiB Classic boot IMG1 | `3105dbaf13b73834871c2c6fa7fae7ade5378b00ecb13d9761033fbf2d24501a` |

## Two build paths

The [PortalPlayer parser](../firmware/fw_tool.py) reads 40-byte little-endian entries at file offset `0x4200`. Add `0x200` to the device offset to find each section. The four-character IDs appear reversed on disk. The OS entry points to executable code. The other entries include resources and an updater. The checksum is the sum of section bytes modulo 2³².

For [Video](video.md) and [Mini](mini.md), GCC builds freestanding ARM7TDMI code. A linker script fixes code addresses and reserves writable memory. The patcher reads symbol addresses from the ELF, verifies the original words, appends the payload and updates the directory. The OS length is sector aligned. The Mini repacker trims unused partition padding. Video moves the following sections forward in a fixed-size partition.

[Classic](classic.md) uses a different boot path. The builder extracts selected Settings records from the supplied OS, links an overlay and compresses it with the runtime hooks. It repacks the boot firmware volume. The loader applies address-checked changes in memory. The output excludes the IMG1 header. A partition writer for the other two models cannot install it.

## Reading the code

A word edit changes a constant or an instruction. A hook redirects a call or a function pointer. An ARM branch encodes a signed word displacement relative to the instruction address plus eight. A branch with link also sets the return address. A trampoline saves the required registers, replays displaced work and resumes at the first untouched instruction. Thumb entry points on Classic need the correct mode and calling convention.

Check the original operation, its callers and the return value together. A sound replacement can still corrupt state if an interrupt sees half-written data or a second processor reads stale cache lines. Startup code must initialize writable state before any callback uses it.

## USB and recovery

Snappy extends the stock SCSI handler with vendor opcode `F7`. The next bytes select a model-specific service. A successful transport alone does not prove that a reply is fresh. Check the model, response size, version and UI state. [Tool details](tools.md) cover the differences.

Back up the library, preferences and original firmware independently. Confirm you can restore them. On click-wheel models, unlock Hold, then hold Menu and Select until the logo appears. Immediately hold Select and Play/Pause for Disk Mode. Stop if the device fails to enumerate. Disk Mode cannot repair every boot failure. Classic has an additional boot bypass. The Video reset hook passes through to stock. The Mini XF2 supervisor is experimental. Never assume a reset makes an interrupted write safe to repeat.
