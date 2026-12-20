import struct
from pathlib import Path
import subprocess
import sys

from firmware import fw_tool


def test_synthetic_directory():
    raw = bytearray(0x4800)
    struct.pack_into(fw_tool.ENTRY_FMT, raw, 0x4200, b"TEST", b"abcd", 0,
                     0x4400, 3, 0, 0, 6, 0, 0)
    raw[0x4600:0x4603] = bytes([1, 2, 3])
    entry, = fw_tool.parse_directory(raw)
    assert entry["checksum_ok"] and entry["file_offset"] == 0x4600
    raw[0x4601] = 0
    assert not fw_tool.parse_directory(raw)[0]["checksum_ok"]


def test_classic_packing_roundtrip():
    sys.path.insert(0, str(Path("firmware/classic/scripts").resolve()))
    try:
        import compact_huffman as codec
        data = bytes(range(256)) * 4 + b"music" * 35
        assert codec._huffman_unpack_rd(codec.pack(data)) == data
    finally:
        sys.path.pop(0)


def test_video_reducer_build(tmp_path):
    subprocess.run(["cc", "-shared", "-O2", "-fPIC", "-fno-strict-aliasing",
                    "tools/video/album_cover_host.c", "-o", tmp_path / "album.so"], check=True)
