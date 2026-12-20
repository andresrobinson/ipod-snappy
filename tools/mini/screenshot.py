"""Read a Mini LCD frame through the live framebuffer service."""
import argparse
from pathlib import Path
import struct
import zlib

from ipod_ctl import find_mini_sg, sg_exec

LCD_FB_ADDR = 0x103CDC9C
LCD_WIDTH = 138
LCD_HEIGHT = 110
LCD_STRIDE = 36
FB_SIZE = LCD_HEIGHT * LCD_STRIDE  # 3,960 bytes (2-bpp packed grayscale)
CHUNK_SIZE = 64
PALETTE = (245, 170, 95, 15)

def png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def fb2bpp_to_png(raw: bytes, scale: int = 2) -> bytes:
    w = LCD_WIDTH * scale
    h = LCD_HEIGHT * scale
    rows = bytearray()
    for y in range(LCD_HEIGHT):
        row_base = y * LCD_STRIDE
        line = bytearray(w)
        for x in range(LCD_WIDTH):
            b = raw[row_base + (x >> 2)]
            val = PALETTE[(b >> ((3 - (x & 3)) * 2)) & 3]
            for sx in range(scale):
                line[x * scale + sx] = val
        for _ in range(scale):
            rows.append(0)  # PNG filter type 0 (None)
            rows.extend(line)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)  # 8-bit grayscale
    idat = zlib.compress(bytes(rows), 6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", idat)
        + png_chunk(b"IEND", b"")
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--scale", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args()
    sg = find_mini_sg()
    frame = bytearray()
    for i in range(0, FB_SIZE, CHUNK_SIZE):
        n = min(CHUNK_SIZE, FB_SIZE - i)
        command = struct.pack(">BBIHxx", 0xF7, 0x52, LCD_FB_ADDR + i, n)
        frame.extend(sg_exec(sg, command, rx_len=n))
    args.output.write_bytes(fb2bpp_to_png(frame, args.scale))


if __name__ == "__main__":
    main()
