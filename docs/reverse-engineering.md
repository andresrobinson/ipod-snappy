# Ghidra field notes

Start with a verified personal image. Create a private project under `local/`. Keep the project, memory maps, analysis databases, temporary binaries and exports there. Publish only addresses, behavior, assumptions and original patch code.

## Establish the address space

1. On Video and Mini, parse the firmware directory with `python3 firmware/fw_tool.py info "$VIDEO_STOCK"` or the equivalent Mini path. Check the OS entry's calculated sum. Use the reported file offset and length to isolate that section in your private workspace. Import the bytes as little-endian 32-bit ARM at virtual address zero. Do not include the partition header in the address arithmetic.
2. Both PortalPlayer models use aliases. For example, Video virtual `0x00735A00` corresponds to physical SDRAM at `0x10735A00`. Shared data also has an uncached alias. Compare physical ranges when checking overlaps. The patch linker scripts separate code, zero-initialized state and reserved diagnostic memory.
3. On Classic, use the verified decrypted OS. Map the main region starting at file offset `0xAED8` to `0x08000000`. Model internal RAM separately. Check `0x11CA58` → `0x08111B80` at the resource lookup entry. Do not apply that subtraction to low interrupt-vector offsets. Keep the separate boot IMG1 in its own address space.
4. Set the ARM or Thumb context at proven entry points. Trace branch exchange instructions and low pointer bits. Treat jump tables, literal pools and packed resources as data. Auto-analysis can invent plausible functions inside them.

## Reconstruct one path at a time

Start with a visible label, a menu ID, a timing constant or a queue call. Follow references in both directions. Rename the function only after checking how multiple callers use its arguments and return value. Record register ownership, stack offsets, condition flags, callback lifetime and whether execution is in a task or an interrupt.

- **Video.** Begin at SlideView `0x2023AC` and follow its timer setup at `0x2028C0`. Distinguish requested duration from LCD presentation time. Trace Now Playing layout constraints into the parent clip before touching the art resource. Half-open intervals explain why a correctly sized outline can lose its last row.
- **Classic.** Walk the tag directory at file offset `0x40B130`. Check that each offset plus size is inside the supplied OS. Parse variable-length event strings by length. Require decode followed by encode to reproduce the original bytes. Follow both the displayed row and the preference service it calls. A correct label alone does not prove a correct action.
- **Mini.** Follow the record buffer at `0xB02A4` through `0xB0470` to queue handoff. Then trace the play loop at `0x10CC4C`. The codec's decode, ready and EOF callbacks occupy slots +`0x0C`, +`0x10` and +`0x14`. Count actual PCM samples. Distinguish decoder priming from the delay reported by the database.

## Turn findings into checks

Write down the stock operation, expected instruction or pointer, replacement target and return point. Verify a proposed branch using ARM PC + 8 and the signed immediate range. Confirm each indirect call lands in executable space with the correct instruction set. Check displaced prologues, conditional returns and which registers the caller reads. Inspect the linked ELF separately from the source.

Use synthetic fixtures for host tests. Check positive and negative cases, especially stale selections, unexpected lengths and allocation failure. A host mock cannot establish IRQ timing, cache coherence or physical LCD behavior. Keep those claims separate in the [release checks](testing.md).
