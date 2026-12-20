"""Locate the iPod Video 5.5G on whatever USB port it is plugged into (vendor/product/serial; no traffic)."""
import glob, os
from pathlib import Path

SERIAL = os.getenv("VIDEO_SERIAL")


def video_usb_dir(root=None):
    if not SERIAL:
        raise RuntimeError("Set VIDEO_SERIAL")
    root = root or str(Path(os.environ["IPOD_SYSFS"]) / "bus/usb/devices")
    hits = []
    for u in sorted(glob.glob(root + "/*")):
        p = Path(u)
        try:
            if (p / "idVendor").read_text().strip() == "05ac" and (p / "idProduct").read_text().strip() == "1209" \
                    and (p / "serial").read_text().strip() == SERIAL:
                hits.append(p)
        except OSError:
            continue
    if len(hits) != 1:
        raise RuntimeError(f"iPod Video 5.5G {SERIAL}: expected exactly one USB device, found {len(hits)}")
    return hits[0]
