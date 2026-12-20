#!/usr/bin/env python3
"""
PortalPlayer v3 firmware unpacker, inspector, repacker, and checksum verifier
for Apple iPod Mini 2G (Firmware-7.2.6.1) and iPod 5G Video (Firmware-13.6.3).
"""

import argparse
import hashlib
import json
import os
import struct
import sys
import zipfile
from pathlib import Path

DIR_OFFSET = 0x4200
ENTRY_SIZE = 40
DEV_OFFSET_BIAS = 0x200
SECTOR_SIZE = 512

# PortalPlayer v3 directory entry (40 bytes, little-endian):
#   0x00: type       (4s, e.g. b'!ATA')
#   0x04: id         (4s, e.g. b'soso', b'crsr', b'dpua')
#   0x08: id_pad     (I)
#   0x0C: dev_offset (I, relative to +0x200 in firmware file)
#   0x10: length     (I)
#   0x14: addr       (I, SDRAM load address, e.g. 0x10000000)
#   0x18: entry_off  (I)
#   0x1C: checksum   (I, 32-bit additive sum of bytes for osos/rsrc)
#   0x20: vers       (I)
#   0x24: load_addr  (I)
ENTRY_FMT = "<4s4sIIIIIIII"


def align_up(val: int, align: int = SECTOR_SIZE) -> int:
    return (val + align - 1) & ~(align - 1)


def load_firmware_bytes(path: Path) -> tuple[str, bytes]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            fw_names = [n for n in zf.namelist() if n.startswith("Firmware-")]
            if not fw_names:
                raise ValueError(f"No Firmware-* file found in IPSW: {path}")
            name = fw_names[0]
            return name, zf.read(name)
    return path.name, path.read_bytes()


def parse_directory(data: bytes) -> list[dict]:
    entries = []
    for i in range(16):
        off = DIR_OFFSET + i * ENTRY_SIZE
        raw = data[off : off + ENTRY_SIZE]
        if len(raw) < ENTRY_SIZE or raw[:4] == b"\x00\x00\x00\x00":
            break
        ftype, fid, id_pad, dev_off, length, addr, entry_off, chksum, vers, load_addr = struct.unpack(
            ENTRY_FMT, raw
        )
        if not all(32 <= b < 127 for b in fid):
            break
        file_off = dev_off + DEV_OFFSET_BIAS
        img = data[file_off : file_off + length]
        calc_sum = sum(img) & 0xFFFFFFFF
        entries.append(
            {
                "index": i,
                "dir_offset": off,
                "type": ftype.decode("ascii"),
                "id": fid.decode("ascii"),
                "id_rev": fid[::-1].decode("ascii"),
                "id_pad": id_pad,
                "dev_offset": dev_off,
                "file_offset": file_off,
                "length": length,
                "addr": addr,
                "entry_offset": entry_off,
                "checksum": chksum,
                "calc_checksum": calc_sum,
                "checksum_ok": calc_sum == chksum,
                "vers": vers,
                "load_addr": load_addr,
            }
        )
    return entries


def pack_entry(e: dict) -> bytes:
    return struct.pack(
        ENTRY_FMT,
        e["type"].encode("ascii"),
        e["id"].encode("ascii"),
        e["id_pad"],
        e["dev_offset"],
        e["length"],
        e["addr"],
        e["entry_offset"],
        e["checksum"],
        e["vers"],
        e["load_addr"],
    )


def cmd_info(args: argparse.Namespace) -> int:
    name, data = load_firmware_bytes(Path(args.input))
    entries = parse_directory(data)
    print(f"Firmware: {name} ({len(data)} bytes / 0x{len(data):x})")
    print(f"SHA-256:  {hashlib.sha256(data).hexdigest()}")
    print()
    for e in entries:
        status = "OK" if e["checksum_ok"] else f"MISMATCH (calc=0x{e['calc_checksum']:08x})"
        print(
            f"  [{e['index']}] {e['id_rev']} (raw {e['id']!r}, type {e['type']!r}): "
            f"fileOff=0x{e['file_offset']:06x} len=0x{e['length']:06x} ({e['length']:,} B) "
            f"addr=0x{e['addr']:08x} entry=0x{e['entry_offset']:x} "
            f"chksum=0x{e['checksum']:08x} [{status}]"
        )
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    in_path = Path(args.input)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    name, data = load_firmware_bytes(in_path)
    entries = parse_directory(data)

    # Save raw firmware image as well
    (out_dir / name).write_bytes(data)

    for e in entries:
        img = data[e["file_offset"] : e["file_offset"] + e["length"]]
        out_file = out_dir / f"{e['id_rev']}.bin"
        out_file.write_bytes(img)
        print(f"Wrote {out_file} ({len(img):,} bytes, checksum_ok={e['checksum_ok']})")

    manifest = {
        "firmware_name": name,
        "firmware_size": len(data),
        "firmware_sha256": hashlib.sha256(data).hexdigest(),
        "entries": entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {out_dir / 'manifest.json'}")
    return 0


def repack_firmware(orig_data: bytes, new_osos: bytes) -> bytes:
    entries = parse_directory(orig_data)
    osos_idx = next((i for i, e in enumerate(entries) if e["id_rev"] == "osos"), None)
    if osos_idx is None:
        raise ValueError("No 'osos' entry found in firmware directory")

    osos_e = entries[osos_idx]
    orig_start = osos_e["file_offset"]
    orig_end = orig_start + osos_e["length"]

    # Determine available room before next image
    following = [e for e in entries if e["file_offset"] >= orig_end]
    following.sort(key=lambda e: e["file_offset"])
    next_start = following[0]["file_offset"] if following else len(orig_data)

    new_end = orig_start + len(new_osos)
    new_checksum = sum(new_osos) & 0xFFFFFFFF

    if new_end <= next_start:
        # Fits in-place (preserving exact layout when size <= original slot)
        out = bytearray(orig_data)
        out[orig_start:new_end] = new_osos
        if new_end < orig_end:
            out[new_end:orig_end] = b"\x00" * (orig_end - new_end)
        osos_e["length"] = len(new_osos)
        osos_e["checksum"] = new_checksum
        out[osos_e["dir_offset"] : osos_e["dir_offset"] + ENTRY_SIZE] = pack_entry(osos_e)
        return bytes(out)

    # Needs to grow: shift following sections up by a 512-byte aligned delta
    delta = align_up(new_end - next_start, SECTOR_SIZE)
    new_total = align_up(len(orig_data) + delta, SECTOR_SIZE)
    out = bytearray(new_total)
    # Copy header/prefix up to osos start
    out[:orig_start] = orig_data[:orig_start]
    # Write new osos
    out[orig_start:new_end] = new_osos
    osos_e["length"] = len(new_osos)
    osos_e["checksum"] = new_checksum
    out[osos_e["dir_offset"] : osos_e["dir_offset"] + ENTRY_SIZE] = pack_entry(osos_e)

    # Relocate following images and update their directory entries
    for fe in following:
        old_off = fe["file_offset"]
        old_len = fe["length"]
        new_off = old_off + delta
        out[new_off : new_off + old_len] = orig_data[old_off : old_off + old_len]
        fe["dev_offset"] += delta
        fe["file_offset"] = new_off
        out[fe["dir_offset"] : fe["dir_offset"] + ENTRY_SIZE] = pack_entry(fe)

    return bytes(out)


def cmd_repack(args: argparse.Namespace) -> int:
    _, orig_data = load_firmware_bytes(Path(args.orig))
    new_osos = Path(args.osos).read_bytes()
    repacked = repack_firmware(orig_data, new_osos)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(repacked)

    entries = parse_directory(repacked)
    osos_e = next(e for e in entries if e["id_rev"] == "osos")
    print(
        f"Repacked {out_path} ({len(repacked):,} bytes) | "
        f"osos len=0x{osos_e['length']:x} chksum=0x{osos_e['checksum']:08x} "
        f"ok={osos_e['checksum_ok']}"
    )
    return 0 if osos_e["checksum_ok"] else 1


def cmd_test_roundtrip(args: argparse.Namespace) -> int:
    name, orig_data = load_firmware_bytes(Path(args.input))
    entries = parse_directory(orig_data)
    osos_e = next(e for e in entries if e["id_rev"] == "osos")
    osos_bytes = orig_data[osos_e["file_offset"] : osos_e["file_offset"] + osos_e["length"]]

    # 1. Exact byte-for-byte round-trip test
    repacked = repack_firmware(orig_data, osos_bytes)
    if repacked != orig_data:
        print("FAIL: Round-trip repack does not match original firmware byte-for-byte!", file=sys.stderr)
        return 1
    print(f"PASS [1/2]: Exact byte-for-byte round-trip for {name} (SHA-256={hashlib.sha256(repacked).hexdigest()[:16]}...)")

    # 2. Growth + relocation test (+64 KB appended to osos)
    grown_osos = osos_bytes + b"\x00" * 65536
    grown_fw = repack_firmware(orig_data, grown_osos)
    g_entries = parse_directory(grown_fw)
    g_osos = next(e for e in g_entries if e["id_rev"] == "osos")
    assert g_osos["checksum_ok"], "Grown osos checksum failed!"
    assert g_osos["length"] == len(grown_osos), "Grown osos length mismatch!"
    # Verify any relocated following sections retained exact bytes
    for orig_e in entries:
        if orig_e["id_rev"] == "osos":
            continue
        new_e = next(e for e in g_entries if e["id_rev"] == orig_e["id_rev"])
        old_slice = orig_data[orig_e["file_offset"] : orig_e["file_offset"] + orig_e["length"]]
        new_slice = grown_fw[new_e["file_offset"] : new_e["file_offset"] + new_e["length"]]
        assert old_slice == new_slice, f"Relocated section {orig_e['id_rev']} bytes differ!"
    print(f"PASS [2/2]: +64 KB osos growth & section relocation verified cleanly.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="PortalPlayer v3 iPod firmware tool")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Inspect firmware directory and checksums")
    p_info.add_argument("input", help="IPSW or raw Firmware-* file")
    p_info.set_defaults(func=cmd_info)

    p_unpack = sub.add_parser("unpack", help="Unpack firmware images to directory")
    p_unpack.add_argument("input", help="IPSW or raw Firmware-* file")
    p_unpack.add_argument("out_dir", help="Output directory")
    p_unpack.set_defaults(func=cmd_unpack)

    p_repack = sub.add_parser("repack", help="Repack modified osos into firmware image")
    p_repack.add_argument("orig", help="Original IPSW or raw Firmware-* file")
    p_repack.add_argument("osos", help="Modified osos.bin file")
    p_repack.add_argument("output", help="Output patched firmware file")
    p_repack.set_defaults(func=cmd_repack)

    p_rt = sub.add_parser("test-roundtrip", help="Verify byte-identical round-trip & growth relocation")
    p_rt.add_argument("input", help="IPSW or raw Firmware-* file")
    p_rt.set_defaults(func=cmd_test_roundtrip)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
