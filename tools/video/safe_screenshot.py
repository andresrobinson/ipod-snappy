#!/usr/bin/env python3
"""Capture a Video TEST screenshot via zero-data K/Y autosense.

Requires the screenshot patch and Pillow. The framebuffer is live, so
moving content can tear during a full read (about 85 seconds).
"""
import argparse
import fcntl
from pathlib import Path
import sys

from PIL import Image

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.video.read_ui_snapshot import _half
from tools.video.video_port import video_usb_dir
from tools.video.ipod_ctl import IPod

WIDTH, HEIGHT = 320, 240
FULL = (0, 0, WIDTH, HEIGHT)


def parse_crop(value):
    try:
        x0, y0, x1, y1 = map(int, value.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("expected x0,y0,x1,y1") from None
    if not (0 <= x0 < x1 <= WIDTH and 0 <= y0 < y1 <= HEIGHT):
        raise argparse.ArgumentTypeError("crop must be nonempty and inside 320x240")
    return x0, y0, x1, y1


def latch(ip, page):
    if _half(ip, 0xcf00 + page) != page:
        raise RuntimeError(f"screenshot page {page} refused (check TEST build and UI)")


def capture(ip, crop=FULL):
    x0, y0, x1, y1 = crop
    rgb = bytearray()
    with open("local/video-snapshot.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        latch(ip, 0)
        current = 0
        for y in range(y0, y1):
            for x in range(x0, x1):
                page, index = divmod(y * WIDTH + x, 4096)
                if page != current:
                    latch(ip, page)
                    current = page
                pixel = _half(ip, 0xd000 + index)
                rgb.extend(((pixel >> 11) * 255 // 31,
                            ((pixel >> 5) & 63) * 255 // 63,
                            (pixel & 31) * 255 // 31))
    return Image.frombytes("RGB", (x1 - x0, y1 - y0), bytes(rgb))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--crop", type=parse_crop, default=FULL, metavar="x0,y0,x1,y1",
                        help="read only this rectangle, excluding x1 and y1")
    args = parser.parse_args()
    try:
        video_usb_dir()  # Require exactly one matching Video before opening SG.
        with IPod() as ip:
            image = capture(ip, args.crop)
        image.save(args.output, format="PNG")
    except (RuntimeError, OSError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
