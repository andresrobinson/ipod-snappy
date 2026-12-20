#!/usr/bin/env python3
"""Fail the XFADE2 link if injected .text overlaps the patch .bss VMA."""
from __future__ import annotations

import re
import sys
from pathlib import Path

PATCH_TEXT_ORIGIN = 0x0033F000
PATCH_BSS_ORIGIN = 0x0034C800


def parse_map(path: Path) -> tuple[int, int]:
    text = path.read_text()
    m_text = re.search(
        r"^\.text\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)",
        text,
        re.M | re.I,
    )
    m_bss = re.search(
        r"^\.bss\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)",
        text,
        re.M | re.I,
    )
    if not m_text or not m_bss:
        raise SystemExit(f"ERROR: missing .text/.bss in {path}")
    text_base = int(m_text.group(1), 16)
    text_size = int(m_text.group(2), 16)
    bss_base = int(m_bss.group(1), 16)
    if text_base != PATCH_TEXT_ORIGIN:
        raise SystemExit(
            f"ERROR: .text origin 0x{text_base:x} (want 0x{PATCH_TEXT_ORIGIN:x})"
        )
    if bss_base != PATCH_BSS_ORIGIN:
        raise SystemExit(
            f"ERROR: .bss origin 0x{bss_base:x} (want 0x{PATCH_BSS_ORIGIN:x})"
        )
    return text_base + text_size, bss_base


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "patch/build/gapless.map")
    text_end, bss_start = parse_map(path)
    if text_end > bss_start:
        overlap = text_end - bss_start
        raise SystemExit(
            f"ERROR: .text ends 0x{text_end:x}, .bss @ 0x{bss_start:x} "
            f"({overlap} B overlap)"
        )
    print(f"ok: .text end 0x{text_end:x} <= .bss 0x{bss_start:x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
