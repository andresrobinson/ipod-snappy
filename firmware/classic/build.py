"""Build the menus-only decrypted boot body from two verified stock inputs."""
import hashlib
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
out = HERE.parents[1] / "build/classic"
out.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(out)
if not __debug__:
    sys.exit("Build assertions must be enabled")
for key, digest in {
    "CLASSIC_OS": "178923a733182575dbdc9b874ff041ef218fc72a5cde76a4640783f5fff15b25",
    "CLASSIC_NOR": "3105dbaf13b73834871c2c6fa7fae7ade5378b00ecb13d9761033fbf2d24501a",
}.items():
    if not os.getenv(key):
        sys.exit(f"Set {key} to your decrypted stock image")
    path = Path(os.environ[key]).resolve()
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        sys.exit(f"Wrong {key} SHA-256")
    os.environ[key] = str(path)

sys.path.insert(0, str(HERE / "scripts"))
import grouped
import builder

grouped.prepare(out)
sys.argv = ["builder", "--bundle", "unified", "--ab-harness", "--menus-only",
            "--with-usb-tools", "--nor-release", "--with-liked", "--with-genius-off",
            "--with-menu-cleanup", "--with-loudness", "--with-radio", "--with-crossfade",
            "--with-album-artist", "--with-np-marquee", "--rc2", "--rc4",
            "--with-recently-added", "--in-nor", os.environ["CLASSIC_NOR"],
            "--out-ram-img", str(out / "ram.img"), "--out-wtf-bin", str(out / "ram.bin"),
            "--emit-elf-dir", str(out / "elf")]
builder.main()
