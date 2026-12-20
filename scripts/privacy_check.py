"""Check the Git index and tracked working files without printing matched data."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

RULES = {
    "email": rb"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    "home directory": rb"/(?:home|Users)/[^/\s]+",
    "private IPv4": rb"(?<![\d.])(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}(?![\d.])",
    "serial": rb"000A27[0-9a-f]{10}",
    "MAC address": rb"(?<![0-9a-f])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f])",
}
PATTERNS = [(name, re.compile(expr, re.I)) for name, expr in RULES.items()]
MAGIC = (b"!ATA", b"soso", b"aupd", b"osos", b"87021.0")


def findings(path, data, terms):
    if Path(path).name in {".privacy-terms", "iTunesDB", "Play Counts", "manifest.json",
                           "liked.tsv", "play_counts.json", "ArtworkDB"}:
        yield 1, "local data"
    if Path(path).suffix.lower() in {".bin", ".img", ".ipsw", ".elf", ".raw"}:
        yield 1, "firmware or raw binary extension"
    png = (path.endswith(".png") and data.startswith(b"\x89PNG\r\n\x1a\n")
           and data.endswith(b"IEND\xaeB\x60\x82"))
    # Only the reviewed, metadata-free bench photo passes the size rule.
    bench_photo = (
        path == "docs/images/setup.jpg"
        and hashlib.sha256(data).hexdigest()
        == "4e1c8d53de6aa20288452491af4ef090e69f2c3dc05a2621a5f066c6243f2c5e"
    )
    if len(data) >= 65536 and not (png or bench_photo) and (b"\0" in data or not is_text(data)):
        yield 1, "large binary"
    # Check stand-alone headers and the PortalPlayer partition directory.
    for offset in (0, 0x100, 0x200, 0x4200, 0x4204):
        if data.startswith(MAGIC, offset):
            yield data.count(b"\n", 0, offset) + 1, "firmware header"
            break
    for number, line in enumerate([os.fsencode(path), *data.split(b"\n")]):
        for name, pattern in PATTERNS:
            if pattern.search(line):
                yield max(number, 1), name
        if terms and any(t in line.lower() for t in terms):
            yield max(number, 1), "private term"


def is_text(data):
    try:
        data.decode()
        return True
    except UnicodeDecodeError:
        return False


def git(*args):
    return subprocess.check_output(["git", *args])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terms", type=Path, help="additional private terms file")
    args = parser.parse_args()
    if args.terms:
        args.terms = args.terms.resolve()
    os.chdir(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n")))
    terms = set()
    for src in (Path(".privacy-terms"), args.terms):
        if src and (src == args.terms or src.exists()):
            terms.update(t.strip().lower() for t in src.read_bytes().splitlines()
                         if t.strip() and not t.lstrip().startswith(b"#"))
    hits = set()
    for entry in git("ls-files", "--stage", "-z").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, oid, stage = meta.split()
        path = os.fsdecode(name)
        if mode not in (b"100644", b"100755") or stage != b"0":
            hits.add((path, 1, "nonregular or conflicted entry"))
            continue
        indexed = git("cat-file", "blob", oid.decode())
        versions = [indexed]
        file = Path(path)
        if file.is_symlink():
            hits.add((path, 1, "symlink"))
        elif file.is_file():
            current = file.read_bytes()
            if current != indexed:
                versions.append(current)
        for data in versions:
            hits.update((path, n, kind) for n, kind in findings(path, data, terms))
    for path, number, kind in sorted(hits):
        print(f"{path}:{number}: {kind}", file=sys.stderr)
    print(f"Privacy check: {len(hits)} hits")
    return int(bool(hits))


if __name__ == "__main__":
    sys.exit(main())
