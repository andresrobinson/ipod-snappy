#!/usr/bin/env python3
"""
Convert 320x240 RGB565 (little-endian) raw LCD framebuffer dumps from the
iPod Classic 7G (e.g. iPod_Control/Debug/frame_*.raw) into standard PNG files.
Zero external dependencies (uses Python stdlib struct + zlib).
"""

import argparse
import struct
import zlib
from pathlib import Path

WIDTH = 320
HEIGHT = 240
EXPECTED_BYTES = WIDTH * HEIGHT * 2
EXPECTED_BGRA_BYTES = WIDTH * HEIGHT * 4


def _encode_rgb_png(rows: bytes, width: int = WIDTH, height: int = HEIGHT) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    idat = zlib.compress(rows, level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def bgra8888_to_png(raw: bytes, width: int = WIDTH, height: int = HEIGHT) -> bytes:
    if len(raw) < width * height * 4:
        raise ValueError(f"Expected at least {width*height*4} bytes, got {len(raw)}")
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # PNG filter type 0 (None)
        row_off = y * width * 4
        for x in range(width):
            p = row_off + x * 4
            b, g, r, a = raw[p], raw[p + 1], raw[p + 2], raw[p + 3]
            inv = 255 - a  # premultiplied BGRA over compositor white background (0x38900024)
            rows.extend((min(255, r + inv), min(255, g + inv), min(255, b + inv)))
    return _encode_rgb_png(bytes(rows), width, height)


def composite_bgra_over_rgb565_to_png(
    l0_bgra: bytes,
    l1_rgb565: bytes,
    l1_w: int,
    l1_h: int,
    l1_x: int = 0,
    l1_y: int = 0,
    l1_stride_bytes: int = 0,
    width: int = WIDTH,
    height: int = HEIGHT,
) -> bytes:
    if len(l0_bgra) < width * height * 4:
        raise ValueError(f"Expected at least {width*height*4} bytes for Layer 0, got {len(l0_bgra)}")
    if l1_stride_bytes <= 0:
        l1_stride_bytes = l1_w * 2
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # PNG filter type 0 (None)
        row_off = y * width * 4
        in_y = (l1_y <= y < l1_y + l1_h)
        l1_row = (y - l1_y) * l1_stride_bytes if in_y else -1
        for x in range(width):
            p0 = row_off + x * 4
            fb, fg, fr, fa = l0_bgra[p0], l0_bgra[p0 + 1], l0_bgra[p0 + 2], l0_bgra[p0 + 3]
            if fa == 255:
                rows.extend((fr, fg, fb))
                continue
            if in_y and l1_x <= x < l1_x + l1_w:
                p1 = l1_row + (x - l1_x) * 2
                if p1 + 2 <= len(l1_rgb565):
                    px = struct.unpack_from("<H", l1_rgb565, p1)[0]
                    br = ((px >> 11) & 0x1F) * 255 // 31
                    bg = ((px >> 5) & 0x3F) * 255 // 63
                    bb = (px & 0x1F) * 255 // 31
                else:
                    br = bg = bb = 255
            else:
                br = bg = bb = 255
            inv = 255 - fa
            rows.extend((
                min(255, fr + (br * inv) // 255),
                min(255, fg + (bg * inv) // 255),
                min(255, fb + (bb * inv) // 255),
            ))
    return _encode_rgb_png(bytes(rows), width, height)


def rgb565_to_png(raw: bytes, width: int = WIDTH, height: int = HEIGHT) -> bytes:
    if len(raw) < width * height * 2:
        raise ValueError(f"Expected at least {width*height*2} bytes, got {len(raw)}")
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # PNG filter type 0 (None)
        row_off = y * width * 2
        for x in range(width):
            px = struct.unpack_from("<H", raw, row_off + x * 2)[0]
            r = ((px >> 11) & 0x1F) * 255 // 31
            g = ((px >> 5) & 0x3F) * 255 // 63
            b = (px & 0x1F) * 255 // 31
            rows.extend((r, g, b))
    return _encode_rgb_png(bytes(rows), width, height)


def main():
    ap = argparse.ArgumentParser(description="Convert iPod Classic 7G 320x240 RGB565 raw framebuffers to PNG")
    ap.add_argument("inputs", nargs="+", type=Path, help="Input .raw file(s) or directory")
    ap.add_argument("-o", "--out-dir", type=Path, default=None, help="Output directory (default: alongside input)")
    args = ap.parse_args()

    files = []
    for p in args.inputs:
        if p.is_dir():
            files.extend(sorted(p.glob("*.raw")))
        else:
            files.append(p)

    for f in files:
        raw = f.read_bytes()
        png = rgb565_to_png(raw)
        out = (args.out_dir / (f.stem + ".png")) if args.out_dir else f.with_suffix(".png")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
        print(f"Wrote {out} ({len(png):,} bytes)")


if __name__ == "__main__":
    main()
