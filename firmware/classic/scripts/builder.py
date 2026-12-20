"""Classic 7G menus-only boot-body compiler. Use firmware/classic/build.py."""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
from abdb_map import (  # noqa: E402
    ABDB_DEFAULT_WDTCON_CFG,
    ABDB_HDR_ADDR,
    ABDB_L1_DESC_SIZE,
    ABDB_OFF_DISK_MODE,
    ABDB_OFF_FLASH_GUARD,
    ABDB_OFF_L1_DESC,
    ABDB_OFF_RESERVED_9C,
    ABDB_OFF_WDT_ARMED,
    ABDB_OFF_WDTCON_CFG,
    EXT_CODE_START_OFF,
    abdb_offsets_dict,
    compute_builder_git_commit,
    compute_builder_inputs_sha256,
    compute_in_nor_sha256,
    query_arm_gcc_version,
    validate_abdb_header_map,
)

WIND3X_DIR = REPO_ROOT / "tools" / "wInd3x"
GOTMP_DIR = REPO_ROOT / "tools" / ".gotmp"

# Pinned SHA-256 digests for cached repacked NOR-EFI FV templates (used when tools/wInd3x is absent).
# Any stale, corrupted, or cross-flavour-swapped template fails the build hard.
CACHED_EFI_TEMPLATES: dict[bool, tuple[Path, str]] = {
    True: (
        REPO_ROOT / "dumps/nor_boot_snappy_ab_nor_ram.img",
        "58b45fdd169d66c37f9ba35df44a81a2ffc69b42a2a05cea622958db67916eff",
    ),
    False: (
        REPO_ROOT / "dumps/nor_boot_snappy_ab_mon_ram.img",
        "5b43b290dd2b5371a05e26e44c77272ca8874e4790762c5deb71ec9e6ab55b32",
    ),
}


def write_efi_image(path: Path, image: bytes) -> None:
    """Validate pinned cache destinations before opening them for writing."""
    for cached_path, expected_sha in CACHED_EFI_TEMPLATES.values():
        if path.resolve() == cached_path.resolve():
            actual_sha = hashlib.sha256(image).hexdigest()
            if actual_sha != expected_sha:
                raise SystemExit(
                    f"ERROR: refusing to overwrite pinned cached EFI template {path}: "
                    f"SHA-256 mismatch (expected {expected_sha}, got {actual_sha}); "
                    "use --out-ram-img with a separate output path"
                )
    path.write_bytes(image)


def load_cached_efi_template(nor_release: bool, template_path: Path | None = None) -> tuple[Path, bytes, str]:
    default_tpl, expected_sha = CACHED_EFI_TEMPLATES[bool(nor_release)]
    tpl = template_path if template_path is not None else default_tpl
    if not tpl.is_file():
        raise SystemExit(f"ERROR: {WIND3X_DIR} absent and cached repacked EFI template missing: {tpl}")
    raw = tpl.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != expected_sha:
        raise SystemExit(
            f"ERROR: cached repacked EFI template SHA-256 mismatch for {tpl}: "
            f"got {actual_sha}, expected {expected_sha} (refusing stale/swapped build input)"
        )
    return tpl, raw, actual_sha


BDS_FILE_GUID_STR = "2ed6d875-3da4-462c-b201-7c557027a5ba"
CRC32_SECTION_GUID_STR = "fc1bcdb0-7d31-49aa-936a-a4600d9dd083"


def _build_tiano_huff_lens(freqs: list[int], max_sym: int, max_len: int = 16) -> tuple[list[int], int]:
    nz = [(f, s) for s, f in enumerate(freqs[:max_sym]) if f > 0]
    lens = [0] * max_sym
    if not nz:
        return lens, 0
    if len(nz) == 1:
        return lens, nz[0][1]
    nz_sorted = sorted(nz, key=lambda x: (x[0], x[1]))
    curr: list[tuple[int, list[int]]] = []
    for level in range(max_len):
        items = [(f, [s]) for f, s in nz_sorted]
        merged: list[tuple[int, list[int]]] = []
        i = j = 0
        while i < len(items) or j < len(curr):
            if j >= len(curr) or (i < len(items) and items[i][0] <= curr[j][0]):
                merged.append(items[i])
                i += 1
            else:
                merged.append(curr[j])
                j += 1
        if level == max_len - 1:
            for _w, syms in merged[: 2 * len(nz_sorted) - 2]:
                for s in syms:
                    lens[s] += 1
        else:
            curr = [
                (merged[k][0] + merged[k + 1][0], merged[k][1] + merged[k + 1][1])
                for k in range(0, len(merged) - 1, 2)
            ]
    return lens, -1


def _canonical_tiano_codes(lens: list[int]) -> list[int]:
    count = [0] * 17
    for l_v in lens:
        if l_v > 0:
            count[l_v] += 1
    start = [0] * 18
    for i in range(1, 17):
        start[i + 1] = start[i] + (count[i] << (16 - i))
    codes = [0] * len(lens)
    for ch, l_v in enumerate(lens):
        if l_v > 0:
            codes[ch] = start[l_v] >> (16 - l_v)
            start[l_v] += 1 << (16 - l_v)
    return codes


def _efi_tiano_decompress(src: bytes) -> bytes:
    """Pure-Python UEFI Tiano (EFI_STANDARD_COMPRESSION, pbit=5, NT=19, NP=30, NC=510) decompressor."""
    if len(src) < 8:
        raise SystemExit(f"BDS EFI GATE FAILED: truncated Tiano stream ({len(src)} B)")
    comp_size, orig_size = struct.unpack_from("<II", src, 0)
    if comp_size != len(src) - 8:
        raise SystemExit(f"BDS EFI GATE FAILED: Tiano comp_size={comp_size} != {len(src) - 8}")
    if orig_size == 0:
        return b""
    bit_pos = 64
    total_bits = len(src) * 8

    def peek_bits(n: int) -> int:
        val = 0
        bp = bit_pos
        for _ in range(n):
            val = (val << 1) | (((src[bp >> 3] >> (7 - (bp & 7))) & 1) if bp < total_bits else 0)
            bp += 1
        return val

    def get_bits(n: int) -> int:
        nonlocal bit_pos
        v = peek_bits(n)
        bit_pos += n
        return v

    def make_table(nchar: int, bitlen: list[int], tablebits: int):
        count = [0] * 17
        for b in bitlen[:nchar]:
            count[b] += 1
        start = [0] * 18
        for i in range(1, 17):
            start[i + 1] = start[i] + (count[i] << (16 - i))
        if (start[17] & 0xFFFF) != 0:
            raise SystemExit(f"BDS EFI GATE FAILED: bad Tiano Huffman table (start[17]=0x{start[17]:X})")
        jutbits = 16 - tablebits
        weight = [0] * 17
        for i in range(1, tablebits + 1):
            start[i] >>= jutbits
            weight[i] = 1 << (tablebits - i)
        for i in range(tablebits + 1, 17):
            weight[i] = 1 << (16 - i)
        table = [0] * (1 << tablebits)
        avail = nchar
        left = [0] * (2 * nchar)
        right = [0] * (2 * nchar)
        for ch in range(nchar):
            ln = bitlen[ch]
            if ln == 0:
                continue
            nextcode = start[ln] + weight[ln]
            if ln <= tablebits:
                for idx in range(start[ln], nextcode):
                    table[idx] = ch
            else:
                k = start[ln]
                p_is_table = True
                p_idx = k >> jutbits
                p_side = 0
                k <<= tablebits
                for _ in range(ln - tablebits):
                    if p_is_table:
                        cur = table[p_idx]
                        if cur == 0:
                            table[p_idx] = avail
                            cur = avail
                            avail += 1
                    else:
                        arr = left if p_side == 0 else right
                        cur = arr[p_idx]
                        if cur == 0:
                            arr[p_idx] = avail
                            cur = avail
                            avail += 1
                    p_is_table = False
                    p_idx = cur
                    p_side = 1 if (k & 0x8000) else 0
                    k = (k << 1) & 0xFFFF
                if p_is_table:
                    table[p_idx] = ch
                elif p_side == 0:
                    left[p_idx] = ch
                else:
                    right[p_idx] = ch
            start[ln] = nextcode
        return table, left, right

    NC, NT, TBIT, CBIT, NP, PBIT = 510, 19, 5, 9, 30, 5
    out = bytearray()
    blocksize = 0
    pt_len = [0] * NP
    c_len = [0] * NC
    pt_table = pt_left = pt_right = None
    c_table = c_left = c_right = None

    def read_pt_len(nn: int, nbit: int, i_special: int) -> None:
        nonlocal pt_table, pt_left, pt_right
        n = get_bits(nbit)
        if n == 0:
            c = get_bits(nbit)
            for i in range(nn):
                pt_len[i] = 0
            pt_table = [c] * 256
            pt_left = [0] * (2 * nn)
            pt_right = [0] * (2 * nn)
        else:
            i = 0
            while i < min(n, nn):
                c = peek_bits(3)
                if c == 7:
                    mask = 1 << 12
                    x = peek_bits(16)
                    while x & mask:
                        mask >>= 1
                        c += 1
                    get_bits(c - 3)
                else:
                    get_bits(3)
                pt_len[i] = c
                i += 1
                if i == i_special:
                    for _ in range(get_bits(2)):
                        if i < nn:
                            pt_len[i] = 0
                            i += 1
            while i < nn:
                pt_len[i] = 0
                i += 1
            pt_table, pt_left, pt_right = make_table(nn, pt_len, 8)

    def read_c_len() -> None:
        nonlocal c_table, c_left, c_right
        n = get_bits(CBIT)
        if n == 0:
            c = get_bits(CBIT)
            for i in range(NC):
                c_len[i] = 0
            c_table = [c] * 4096
            c_left = [0] * (2 * NC)
            c_right = [0] * (2 * NC)
        else:
            i = 0
            while i < min(n, NC):
                h = pt_table[peek_bits(8)]
                if h >= NT:
                    mask = 1 << 7
                    x = peek_bits(16)
                    while h >= NT:
                        h = pt_right[h] if (x & mask) else pt_left[h]
                        mask >>= 1
                get_bits(pt_len[h])
                if h <= 2:
                    cnt = 1 if h == 0 else (get_bits(4) + 3 if h == 1 else get_bits(CBIT) + 20)
                    for _ in range(cnt):
                        if i < NC:
                            c_len[i] = 0
                            i += 1
                else:
                    c_len[i] = h - 2
                    i += 1
            while i < NC:
                c_len[i] = 0
                i += 1
            c_table, c_left, c_right = make_table(NC, c_len, 12)

    while len(out) < orig_size:
        if blocksize == 0:
            blocksize = get_bits(16)
            read_pt_len(NT, TBIT, 3)
            read_c_len()
            read_pt_len(NP, PBIT, -1)
        blocksize -= 1
        j = c_table[peek_bits(12)]
        if j >= NC:
            mask = 1 << 3
            x = peek_bits(16)
            while j >= NC:
                j = c_right[j] if (x & mask) else c_left[j]
                mask >>= 1
        get_bits(c_len[j])
        if j < 256:
            out.append(j)
        else:
            mlen = j - 256 + 3
            p = pt_table[peek_bits(8)]
            if p >= NP:
                mask = 1 << 7
                x = peek_bits(16)
                while p >= NP:
                    p = pt_right[p] if (x & mask) else pt_left[p]
                    mask >>= 1
            get_bits(pt_len[p])
            if p > 1:
                p = (1 << (p - 1)) + get_bits(p - 1)
            dist = p + 1
            for _ in range(mlen):
                if len(out) >= orig_size:
                    break
                out.append(out[-dist])
    return bytes(out)


def _efi_tiano_parse_dp(src: bytes) -> list[tuple[int, int, int]]:
    n = len(src)
    best_l = [0] * n
    best_d = [0] * n
    for i in range(n):
        max_l = min(256, n - i)
        if max_l < 3:
            continue
        key = src[i : i + 3]
        pos = src.rfind(key, 0, i)
        bl = 0
        bd = 0
        while pos != -1:
            l_v = 3
            while l_v < max_l and src[pos + l_v] == src[i + l_v]:
                l_v += 1
            if l_v > bl:
                bl = l_v
                bd = i - pos
                if l_v == max_l:
                    break
            pos = src.rfind(key, 0, pos)
        best_l[i] = bl
        best_d[i] = bd
    c_cost = [9.0] * 510
    p_cost = [4.0 + max(0, p - 1) for p in range(30)]
    parsed: list[tuple[int, int, int]] = []
    for _pass in range(2):
        dp = [0.0] * (n + 1)
        choice = [1] * n
        choice_d = [0] * n
        for i in range(n - 1, -1, -1):
            best_c = c_cost[src[i]] + dp[i + 1]
            ch_l = 1
            ch_d = 0
            bl = best_l[i]
            if bl >= 3:
                dm1 = best_d[i] - 1
                ps = dm1 if dm1 <= 1 else dm1.bit_length()
                pc = p_cost[ps]
                for l_v in range(3, bl + 1):
                    cand = c_cost[256 + l_v - 3] + pc + dp[i + l_v]
                    if cand < best_c:
                        best_c = cand
                        ch_l = l_v
                        ch_d = dm1
            dp[i] = best_c
            choice[i] = ch_l
            choice_d[i] = ch_d
        parsed = []
        i = 0
        c_freq = [0] * 510
        p_freq = [0] * 30
        while i < n:
            l_v = choice[i]
            if l_v >= 3:
                dm1 = choice_d[i]
                parsed.append((i, l_v, dm1))
                c_freq[256 + l_v - 3] += 1
                p_freq[dm1 if dm1 <= 1 else dm1.bit_length()] += 1
                i += l_v
            else:
                parsed.append((i, 1, -1))
                c_freq[src[i]] += 1
                i += 1
        c_lens, _ = _build_tiano_huff_lens(c_freq, 510, 16)
        p_lens, _ = _build_tiano_huff_lens(p_freq, 30, 16)
        c_cost = [(float(c_lens[s]) if c_lens[s] > 0 else 15.0) for s in range(510)]
        p_cost = [((float(p_lens[p]) if p_lens[p] > 0 else 10.0) + max(0, p - 1)) for p in range(30)]
    return parsed


def _efi_tiano_encode(src: bytes, parsed: list[tuple[int, int, int]], unroll_short: int = 0) -> bytes:
    tokens: list[tuple[int, int]] = []
    rem = unroll_short
    for pos, l_v, dm1 in parsed:
        if dm1 >= 0 and l_v <= 5 and rem > 0:
            rem -= 1
            for k in range(l_v):
                tokens.append((src[pos + k], -1))
        elif dm1 >= 0:
            tokens.append((256 + l_v - 3, dm1))
        else:
            tokens.append((src[pos], -1))
    NC, NT, NP, TBIT, CBIT, PBIT = 510, 19, 30, 5, 9, 5
    out_bytes = bytearray()
    bit_buf = 0
    bit_cnt = 0

    def put_bits(nb: int, val: int) -> None:
        nonlocal bit_buf, bit_cnt
        if nb == 0:
            return
        bit_buf = (bit_buf << nb) | (val & ((1 << nb) - 1))
        bit_cnt += nb
        while bit_cnt >= 8:
            bit_cnt -= 8
            out_bytes.append((bit_buf >> bit_cnt) & 0xFF)

    def write_pt_len(lens: list[int], single_sym: int, nn: int, nbit: int, i_special: int) -> None:
        if single_sym >= 0:
            put_bits(nbit, 0)
            put_bits(nbit, single_sym)
            return
        cnt = max((idx for idx, l_x in enumerate(lens[:nn]) if l_x > 0), default=-1) + 1
        put_bits(nbit, cnt)
        idx = 0
        while idx < cnt:
            l_x = lens[idx]
            if l_x < 7:
                put_bits(3, l_x)
            else:
                put_bits(3, 7)
                put_bits(l_x - 7, (1 << (l_x - 7)) - 1)
                put_bits(1, 0)
            idx += 1
            if idx == i_special and idx < cnt:
                z = 0
                while z < 3 and (idx + z) < cnt and lens[idx + z] == 0:
                    z += 1
                put_bits(2, z)
                idx += z

    c_freq = [0] * NC
    p_freq = [0] * NP
    p_parsed: list[tuple[int, int, int]] = []
    for cs, dm1 in tokens:
        c_freq[cs] += 1
        if dm1 >= 0:
            ps = dm1 if dm1 <= 1 else dm1.bit_length()
            ebn = 0 if dm1 <= 1 else ps - 1
            ebv = 0 if dm1 <= 1 else dm1 - (1 << ebn)
            p_freq[ps] += 1
            p_parsed.append((ps, ebn, ebv))
    c_lens, c_single = _build_tiano_huff_lens(c_freq, NC, 16)
    c_codes = _canonical_tiano_codes(c_lens)
    p_lens, p_single = _build_tiano_huff_lens(p_freq, NP, 16)
    p_codes = _canonical_tiano_codes(p_lens)
    t_items: list[tuple[int, int, int]] = []
    t_freq = [0] * NT
    c_last = max((idx for idx, l_x in enumerate(c_lens) if l_x > 0), default=0)
    if c_single < 0:
        ci = 0
        while ci <= c_last:
            if c_lens[ci] == 0:
                z = 0
                while (ci + z) <= c_last and c_lens[ci + z] == 0:
                    z += 1
                ci += z
                while z >= 20:
                    take = min(z, 531)
                    t_items.append((2, CBIT, take - 20))
                    t_freq[2] += 1
                    z -= take
                while z >= 3:
                    take = min(z, 18)
                    t_items.append((1, 4, take - 3))
                    t_freq[1] += 1
                    z -= take
                while z >= 1:
                    t_items.append((0, 0, 0))
                    t_freq[0] += 1
                    z -= 1
            else:
                ts = c_lens[ci] + 2
                t_items.append((ts, 0, 0))
                t_freq[ts] += 1
                ci += 1
    t_lens, t_single = _build_tiano_huff_lens(t_freq, NT, 16)
    t_codes = _canonical_tiano_codes(t_lens)
    put_bits(16, len(tokens))
    write_pt_len(t_lens, t_single, NT, TBIT, 3)
    if c_single >= 0:
        put_bits(CBIT, 0)
        put_bits(CBIT, c_single)
    else:
        put_bits(CBIT, c_last + 1)
        for ts, ebn, ebv in t_items:
            if t_single < 0:
                put_bits(t_lens[ts], t_codes[ts])
            if ebn > 0:
                put_bits(ebn, ebv)
    write_pt_len(p_lens, p_single, NP, PBIT, -1)
    pi = 0
    for cs, dm1 in tokens:
        if c_single < 0:
            put_bits(c_lens[cs], c_codes[cs])
        if dm1 >= 0:
            ps, ebn, ebv = p_parsed[pi]
            pi += 1
            if p_single < 0:
                put_bits(p_lens[ps], p_codes[ps])
            if ebn > 0:
                put_bits(ebn, ebv)
    if bit_cnt > 0:
        put_bits(8 - bit_cnt, 0)
    return struct.pack("<II", len(out_bytes), len(src)) + bytes(out_bytes)


def _locate_bds_in_fv(body: bytes) -> tuple[int, int, bytes, int]:
    """Walk the EFI Firmware Volume at body[0x100:], verify FV/FFS/CRC32 integrity, and return
    (bds_ffs_body_off, next_ffs_body_off, decompressed_guid_sec, pe32_off_in_dec)."""
    if len(body) != 0x1F800:
        raise SystemExit(f"BDS EFI GATE FAILED: expected 0x1F800 body, got 0x{len(body):X}")
    fv = body[0x100:]
    fv_len, sig, _attrs, hdr_len, _csum = struct.unpack_from("<Q4sIHH", fv, 32)
    if sig != b"_FVH" or fv_len != 0x1F700 or hdr_len != 0x48:
        raise SystemExit(f"BDS EFI GATE FAILED: invalid FV header (sig={sig!r}, len=0x{fv_len:X}, hdr=0x{hdr_len:X})")
    if (sum(struct.unpack_from("<36H", fv, 0)) & 0xFFFF) != 0:
        raise SystemExit("BDS EFI GATE FAILED: FV header 16-bit checksum mismatch")

    bds_guid = uuid.UUID(BDS_FILE_GUID_STR)
    crc_guid = uuid.UUID(CRC32_SECTION_GUID_STR)
    pos = hdr_len
    while pos + 24 <= fv_len:
        pos = (pos + 7) & ~7
        if pos + 24 > fv_len or fv[pos : pos + 24] == b"\xff" * 24:
            break
        fguid = uuid.UUID(bytes_le=fv[pos : pos + 16])
        ic_hdr, ic_file, ftype, fattr = struct.unpack_from("<BBBB", fv, pos + 16)
        fsize = int.from_bytes(fv[pos + 20 : pos + 23], "little")
        if fsize < 24 or pos + fsize > fv_len:
            raise SystemExit(f"BDS EFI GATE FAILED: corrupt FFS file size 0x{fsize:X} @ 0x{0x100 + pos:X}")
        if ftype == 0xF0 and (0x100 + pos) == 0x1A718:
            break
        hdr_wo = bytearray(fv[pos : pos + 24])
        hdr_wo[16] = 0
        hdr_wo[17] = 0
        hdr_wo[23] = 0
        if ic_hdr != ((-sum(hdr_wo)) & 0xFF):
            raise SystemExit(f"BDS EFI GATE FAILED: FFS header checksum mismatch for {fguid}")
        fbody = fv[pos + 24 : pos + fsize]
        if (fattr & 0x40) and ic_file != ((-sum(fbody)) & 0xFF):
            raise SystemExit(f"BDS EFI GATE FAILED: FFS file checksum mismatch for {fguid}")
        if fguid == bds_guid:
            ssize = int.from_bytes(fbody[:3], "little")
            stype = fbody[3]
            uncomp_len, comp_type = struct.unpack_from("<IB", fbody, 4)
            if stype != 0x01 or comp_type != 0x01:
                raise SystemExit(f"BDS EFI GATE FAILED: unexpected Bds compression section ({stype}, {comp_type})")
            dec = _efi_tiano_decompress(fbody[9:ssize])
            if len(dec) != uncomp_len:
                raise SystemExit(f"BDS EFI GATE FAILED: Bds decompressed len 0x{len(dec):X} != 0x{uncomp_len:X}")
            g_ssize = int.from_bytes(dec[:3], "little")
            if dec[3] != 0x02 or uuid.UUID(bytes_le=dec[4:20]) != crc_guid:
                raise SystemExit("BDS EFI GATE FAILED: missing CRC32 guided section inside Bds")
            doff, sattr, crc_stored = struct.unpack_from("<HHI", dec, 20)
            if (doff, sattr) != (0x1C, 0x02):
                raise SystemExit(f"BDS EFI GATE FAILED: unexpected CRC32 section header ({doff}, {sattr})")
            if (zlib.crc32(dec[doff:g_ssize]) & 0xFFFFFFFF) != crc_stored:
                raise SystemExit("BDS EFI GATE FAILED: Bds CRC32 section checksum mismatch")
            ipos = doff
            while ipos + 4 <= g_ssize:
                ipos = (ipos + 3) & ~3
                if ipos + 4 > g_ssize:
                    break
                isz = int.from_bytes(dec[ipos : ipos + 3], "little")
                ist = dec[ipos + 3]
                if ist == 0x10:
                    next_pos = (pos + fsize + 7) & ~7
                    return 0x100 + pos, 0x100 + next_pos, dec, ipos + 4
                ipos += isz
            raise SystemExit("BDS EFI GATE FAILED: PE32 section not found inside Bds")
        pos += fsize
    raise SystemExit(f"BDS EFI GATE FAILED: Bds FFS ({BDS_FILE_GUID_STR}) not found in EFI FV")


def extract_efi_bds_pe32(raw_img: bytes) -> bytes:
    """Extract and verify the Bds PE32 (GUID 2ed6d875-...) from a 0x1F800 WTF image or 0x20000 IMG1."""
    if len(raw_img) == 0x20000 and raw_img[:7] == b"87021.0":
        body = raw_img[0x800:]
    elif len(raw_img) == 0x1F800:
        body = raw_img
    else:
        raise SystemExit(f"BDS EFI GATE FAILED: invalid image length {len(raw_img)} B")
    _bds_off, _next_off, dec, pe_off = _locate_bds_in_fv(body)
    pe_sec_sz = int.from_bytes(dec[pe_off - 4 : pe_off - 1], "little")
    return dec[pe_off : pe_off - 4 + pe_sec_sz]


def repack_efi_bds_pe32(in_nor_img: bytes, bds_blx: bytes, bds_stub: bytes, *, stage_markers: bool = False) -> bytes:
    """Deterministically repack the stock decrypted 0x20000 NOR IMG1 in pure Python (zero external
    tools, zero network), embedding `bds_blx` at Bds PE32 +0x04CE and `bds_stub` at +0x0F34 with
    exact 0-byte PreEfi.stripped XIP alignment."""
    if len(in_nor_img) != 0x20000 or in_nor_img[:7] != b"87021.0":
        raise SystemExit(f"BDS REPACK FAILED: expected 0x20000 decrypted 8702 IMG1, got {len(in_nor_img)} B")
    if len(bds_blx) != 4 or not (0 < len(bds_stub) <= (0x10D0 - 0x0F34)) or (len(bds_stub) % 4) != 0:
        raise SystemExit(f"BDS REPACK FAILED: invalid bds_blx ({len(bds_blx)} B) or bds_stub ({len(bds_stub)} B)")

    orig_body = in_nor_img[0x800:]
    bds_off, next_off, orig_dec, pe_off = _locate_bds_in_fv(orig_body)
    slot_span = next_ffs_span = next_off - bds_off
    target_lo = slot_span - 7
    target_hi = slot_span

    patched_dec = bytearray(orig_dec)
    patched_dec[pe_off + 0x04CE : pe_off + 0x04D2] = bds_blx
    patched_dec[pe_off + 0x0F34 : pe_off + 0x10D0] = b"\x00" * (0x10D0 - 0x0F34)
    patched_dec[pe_off + 0x0F34 : pe_off + 0x0F34 + len(bds_stub)] = bds_stub
    if stage_markers:
        # The stock cache helper had exactly one caller, replaced at +0x04CE.
        veneer = assemble_arm(".arm\npush {r0, lr}\nmov r0, pc\nldr pc, [pc, #-4]\n.word 0x22029D50")
        patched_dec[pe_off + 0x121C:pe_off + 0x122C] = veneer
        for site, expected in ((0x944, "fff7a3fc"), (0x806, "04980168"), (0x354, "19b0f0bd")):
            assert patched_dec[pe_off + site:pe_off + site + 4] == bytes.fromhex(expected)
            delta = 0x121C - ((site + 4) & ~3)
            patched_dec[pe_off + site:pe_off + site + 4] = struct.pack("<HH", 0xF000 | ((delta >> 12) & 0x7FF), 0xE800 | ((delta >> 1) & 0x7FE))
    g_ssize = int.from_bytes(patched_dec[:3], "little")
    new_crc = zlib.crc32(patched_dec[0x1C:g_ssize]) & 0xFFFFFFFF
    struct.pack_into("<I", patched_dec, 0x18, new_crc)
    patched_dec_b = bytes(patched_dec)

    parsed = _efi_tiano_parse_dp(patched_dec_b)
    n_short = sum(1 for (_p, l_v, dm1) in parsed if dm1 >= 0 and l_v <= 5)
    chosen_comp: bytes | None = None
    comp0 = _efi_tiano_encode(patched_dec_b, parsed, 0)
    fsz0 = 24 + 9 + len(comp0)
    if target_lo <= fsz0 <= target_hi:
        chosen_comp = comp0
    elif fsz0 < target_lo:
        lo, hi = 1, n_short
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = _efi_tiano_encode(patched_dec_b, parsed, mid)
            cand_fsz = 24 + 9 + len(cand)
            if target_lo <= cand_fsz <= target_hi:
                chosen_comp = cand
                break
            if cand_fsz < target_lo:
                lo = mid + 1
            else:
                hi = mid - 1
    if chosen_comp is None:
        raise SystemExit(
            f"BDS REPACK FAILED: could not fit Bds FFS slot [0x{target_lo:X}..0x{target_hi:X}] "
            f"(fsz0=0x{fsz0:X}, next_ffs_span=0x{next_ffs_span:X})"
        )
    if _efi_tiano_decompress(chosen_comp) != patched_dec_b:
        raise SystemExit("BDS REPACK FAILED: Tiano round-trip verification mismatch!")

    ssize = 9 + len(chosen_comp)
    sec_bytes = ssize.to_bytes(3, "little") + b"\x01" + struct.pack("<IB", len(patched_dec_b), 1) + chosen_comp
    new_fsize = 24 + len(sec_bytes)
    new_hdr = bytearray(orig_body[bds_off : bds_off + 24])
    new_hdr[20:23] = new_fsize.to_bytes(3, "little")
    hdr_wo = bytearray(new_hdr)
    hdr_wo[16] = 0
    hdr_wo[17] = 0
    hdr_wo[23] = 0
    new_hdr[16] = (-sum(hdr_wo)) & 0xFF
    new_hdr[17] = (-sum(sec_bytes)) & 0xFF

    new_body = bytearray(orig_body)
    new_body[bds_off:next_off] = b"\xff" * slot_span
    new_body[bds_off : bds_off + 24] = new_hdr
    new_body[bds_off + 24 : bds_off + new_fsize] = sec_bytes
    if new_body.find(b"PreEfi.stripped") != orig_body.find(b"PreEfi.stripped"):
        raise SystemExit("BDS REPACK FAILED: PreEfi.stripped XIP offset shifted!")
    return in_nor_img[:0x800] + bytes(new_body)


def verify_embedded_bds_stub(final_img: bytes, expected_blx: bytes, expected_stub: bytes) -> None:
    """Build gate (Task 010): Extract Bds PE32 from final output image bytes, fail loudly if the
    embedded bytes differ from `expected_blx`/`expected_stub`, and scan every backward branch in Bds
    PE32 to prove zero unbounded CP15/MMIO status waits remain."""
    pe = extract_efi_bds_pe32(final_img)
    got_blx = pe[0x04CE:0x04D2]
    if got_blx != expected_blx:
        raise SystemExit(
            f"BDS EMBED GATE FAILED: embedded Bds PE32 @ 0x04CE ({got_blx.hex()}) != expected blx ({expected_blx.hex()})"
        )
    got_stub = pe[0x0F34 : 0x0F34 + len(expected_stub)]
    if got_stub != expected_stub:
        raise SystemExit(
            f"BDS EMBED GATE FAILED: embedded Bds PE32 @ 0x0F34..0x{0x0F34 + len(expected_stub):X} "
            "differs from freshly assembled bds_stub!"
        )
    dead_tail = pe[0x0F34 + len(expected_stub) : 0x10D0]
    if any(b != 0 for b in dead_tail):
        raise SystemExit("BDS EMBED GATE FAILED: non-zero bytes in Bds dead-zone tail after bds_stub!")

    # Disassemble Bds ARM stub and verify every backward CP15/MMIO loop has a countdown + reset branch
    with tempfile.NamedTemporaryFile(suffix=".bin") as tf:
        tf.write(got_stub)
        tf.flush()
        dis_txt = subprocess.check_output(
            ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm", "--adjust-vma=0xF34", tf.name],
            text=True,
        )
    insns: list[tuple[int, str, str]] = []
    pool_pcs: set[int] = set()
    for ln in dis_txt.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+(\S+)\s*(.*)$", ln)
        if not m:
            continue
        pc_v = int(m.group(1), 16)
        mn = m.group(3).lower()
        ops_full = m.group(4).strip()
        ops = ops_full.split("@")[0].split(";")[0].strip()
        m_lp = re.search(r"\[pc[^\]]*\]\s*(?:@|;)\s*0x([0-9a-fA-F]+)", ops_full)
        if mn.startswith("ldr") and m_lp:
            pool_pcs.add(int(m_lp.group(1), 16))
        insns.append((pc_v, mn, ops))
    code_insns = [(p, m, o) for (p, m, o) in insns if p not in pool_pcs]
    b_pat = re.compile(r"^b(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)?$")
    mrc_loops = 0
    for pc_v, mn, ops in code_insns:
        if b_pat.match(mn) and ops.startswith("0x"):
            tgt = int(ops.split()[0], 16)
            if 0xF34 <= tgt < pc_v:
                body = [(p, m, o) for (p, m, o) in code_insns if tgt <= p <= pc_v]
                if any(m == "mrc" for (_p, m, _o) in body):
                    mrc_loops += 1
                    if len(body) < 3 or body[-2][1] != "subs":
                        raise SystemExit(
                            f"BDS EMBED GATE FAILED: unbounded CP15 wait in embedded Bds PE32 [0x{tgt:X}<-0x{pc_v:X}]!"
                        )
    if mrc_loops < 2:
        raise SystemExit(f"BDS EMBED GATE FAILED: expected 2 bounded CP15 clean loops in embedded Bds, found {mrc_loops}!")
    print(
        f"Embedded Bds PE32 gate OK: GUID {BDS_FILE_GUID_STR} matches assembled bds_stub ({len(expected_stub)} B) "
        f"byte-for-byte, {mrc_loops} bounded CP15 loops verified"
    )

# Verified RetailOS v2.0.5 hook sites
SCSI_DFU_FILE_OFF = 0x160924   # VA 0x08155A4C: add r2, r5, #0xf (0xE285200F)
SCSI_DFU_VA = 0x08155A4C
SCSI_DFU_ORIG = 0xE285200F

SCSI_EXEC_FILE_OFF = 0x0F8880  # VA 0x080ED9A8: ldrb r0, [r0] (0xE5D00000)
SCSI_EXEC_VA = 0x080ED9A8
SCSI_EXEC_ORIG = 0xE5D00000

LCD_DRAW_FILE_OFF = 0x0DDDB8   # VA 0x080D2EE0: mov r0, r8 (0xE1A00008) - end of lcd_update() (catches ALL partial + full draws!)
LCD_DRAW_VA = 0x080D2EE0
LCD_DRAW_ORIG = 0xE1A00008

HEAP_LIMIT_FILE_OFF = 0x05631C # VA 0x0804B444: str r0, [r5] (0xE5850000) - cap heap_size -= 1 MB while MMU maps 64 MB
HEAP_LIMIT_VA = 0x0804B444
HEAP_LIMIT_ORIG = 0xE5850000

WHEEL_FILE_OFF = 0x09E568      # VA 0x08093690: ldrb r3, [r1] (0xE5D13000)
WHEEL_VA = 0x08093690
WHEEL_ORIG = 0xE5D13000

ART_REQ_FILE_OFF = 0x21147C    # VA 0x082065A4: mov r2, #0 (0xE3A02000)
ART_REQ_VA = 0x082065A4
ART_REQ_ORIG = 0xE3A02000

ART_DONE_FILE_OFF = 0x2114BC   # VA 0x082065E4: add r1, sp, #4 (0xE28D1004) - per-album decode completion
ART_DONE_VA = 0x082065E4
ART_DONE_ORIG = 0xE28D1004

SCREEN_RESOURCE_VA = 0x0813C500
SCREEN_RESOURCE_FILE_OFF = SCREEN_RESOURCE_VA - 0x08000000 + 0xAED8
SCREEN_RESOURCE_ORIG = 0xE92D41FF
SCREEN_RESOURCE_HOOK_OFF = 0xEE0

DVFS_TICK_FILE_OFF = 0x002DB8  # VA 0x22002DB8: bl #0x220029ac (0xEBFFFEFB) - 100ms DVFS governor loop
DVFS_TICK_VA = 0x22002DB8
DVFS_TICK_ORIG = 0xEBFFFEFB
IRAM_TRAMP_OFF = 0x00AD80      # VA 0x2200AD80: verified all-zero 128B cave at end of IRAM kernel
IRAM_TRAMP_VA = 0x2200AD80

# Built-in IRAM PC-sampling profiler (16 words @ 0x2200ADA0, off by default via [0x0BF60000]=0)
IRQ_DISP_FILE_OFF = 0x0030D4   # VA 0x220030D4: bl #0x220080ac (0xEB0013F4)
IRQ_DISP_VA = 0x220030D4
IRQ_DISP_ORIG = 0xEB0013F4
IRAM_PROF_OFF = 0x00ADA0
IRAM_PROF_VA = 0x2200ADA0

# Global UI frame-pacing timer (5A, Dynamic 14 ms ON by default via [0x0BF000A4], switchable to 33 ms)
UI_TIMER_START_VA = 0x082872F4
UI_TIMER_START_FILE_OFF = UI_TIMER_START_VA - 0x08000000 + 0xAED8
UI_TIMER_START_ORIG = 0xEBFA675E  # bl 0x08121074
# TBitmapShowcaseView::OnTick (Ken Burns split-screen pan) 28 ms stock-rate gate
PAN_TICK_VA = 0x081D0C58
PAN_TICK_FILE_OFF = PAN_TICK_VA - 0x08000000 + 0xAED8
PAN_TICK_ORIG = 0xE92D4010        # push {r4, lr}

# Hold-Select (0.5 s) Pop-Up Menu: Like/Unlike first, Browse Artist before Browse Album, hide Genius
HOLD_SELECT_MS_VA = 0x0810C560
HOLD_SELECT_MS_OFF = HOLD_SELECT_MS_VA - 0x08000000 + 0xAED8
HOLD_SELECT_MS_ORIG = 0xE3A01FFA  # mov r1, #1000
CTX_ADD_ITEM_VA = 0x08161BCC
CTX_ADD_ITEM_OFF = CTX_ADD_ITEM_VA - 0x08000000 + 0xAED8
CTX_ADD_ITEM_ORIG = 0xE92D400E    # push {r1, r2, r3, lr}
RES_LOOKUP_VA = 0x08267294
RES_LOOKUP_OFF = RES_LOOKUP_VA - 0x08000000 + 0xAED8
RES_LOOKUP_ORIG = 0xE92D40F8      # push {r3, r4, r5, r6, r7, lr}
NP_ADD_OTG_VA = 0x082123D4
NP_ADD_OTG_OFF = NP_ADD_OTG_VA - 0x08000000 + 0xAED8
NP_ADD_OTG_ORIG = 0xE92D4010      # push {r4, lr}
SONGLIST_CTX_VA = 0x0829969C
SONGLIST_CTX_OFF = SONGLIST_CTX_VA - 0x08000000 + 0xAED8
SONGLIST_CTX_ORIG = 0xE92D4010    # push {r4, lr} in TrackObj::IsPodcast (called by all 3 song-list ctx builders)
LIST_ADD_OTG_VA = 0x0820E500
LIST_ADD_OTG_OFF = LIST_ADD_OTG_VA - 0x08000000 + 0xAED8
LIST_ADD_OTG_ORIG = 0xE92D41F0    # push {r4, r5, r6, r7, r8, lr}

# Hide Genius Mixes by default in Music Menu (remaps 0x8241 from bit 12 -> unused bit 13; toggleable back On in Settings > Music Menu)
GENIUS_BIT_REMAP_VA = 0x080C74CC
GENIUS_BIT_REMAP_OFF = GENIUS_BIT_REMAP_VA - 0x08000000 + 0xAED8
GENIUS_BIT_REMAP_ORIG = 0xE3A00A01  # mov r0, #0x1000 -> mov r0, #0x2000 (0xE3A00A02)
GENIUS_MIX_DEF_VA = 0x081E1DE0
GENIUS_MIX_DEF_OFF = GENIUS_MIX_DEF_VA - 0x08000000 + 0xAED8
GENIUS_MIX_DEF_ORIG = 0xE5CC3010  # strb r3, [ip, #16] -> nop (def_on = 0)

# No On-The-Go: suppress virtual OTG + saved OTG 1, 2... loading at DB open
OTG_BOOT_LOAD_VA = 0x0805E098
OTG_BOOT_LOAD_OFF = OTG_BOOT_LOAD_VA - 0x08000000 + 0xAED8
OTG_BOOT_LOAD_ORIG = 0xEB02ABCB   # bl 0x08108FCC -> nop

# Music > Liked, Main Menu > Shuffle Liked, Settings > Main/Music Menu toggles, and Settings > 60 fps (Dynamic / Always 60)
# Uses the 3 hidden 2006 FM Radio Remote accessory slots (0x0DAD075E, 0x0DAD079C, 0x0DAD0C38) with native Apple Preferences!
RADIO_SHOW_60FPS_VA = 0x08283950
RADIO_SHOW_60FPS_OFF = RADIO_SHOW_60FPS_VA - 0x08000000 + 0xAED8
RADIO_SHOW_60FPS_ORIG = 0xE1A01004   # mov r1, r4 -> mov r1, #1 (0xE3A01001)
RADIO_UNHIDE_MENUS_VA = 0x08283968
RADIO_UNHIDE_MENUS_OFF = RADIO_UNHIDE_MENUS_VA - 0x08000000 + 0xAED8
RADIO_UNHIDE_MENUS_ORIG = 0x1A000003 # bne 0x828397c -> b 0x828397c (0xEA000003)
MUSIC_LIKED_STR_INIT_VA = 0x081E1FF8
MUSIC_LIKED_STR_INIT_OFF = MUSIC_LIKED_STR_INIT_VA - 0x08000000 + 0xAED8
MUSIC_LIKED_STR_INIT_ORIG = 0x0DAD00AA
MUSIC_LIKED_LOOKUP_VA = 0x081E3048   # 0x081E2FF4 MusicMenu_Radio pref lookup -> 0x0DAD00AE
MUSIC_LIKED_LOOKUP_OFF = MUSIC_LIKED_LOOKUP_VA - 0x08000000 + 0xAED8
MUSIC_LIKED_LOOKUP_ORIG = 0x0DAD00AA
MUSIC_LIKED_TOGGLE_VA = 0x081E2954   # SetMusicMenuItemVisible Radio check -> 0x0DAD00AE
MUSIC_LIKED_TOGGLE_OFF = MUSIC_LIKED_TOGGLE_VA - 0x08000000 + 0xAED8
MUSIC_LIKED_TOGGLE_ORIG = 0x0DAD00AA
MUSIC_LIKED_CROS_OFF = 0x7EE238      # MusicMenu_Radio CROS string ID -> 0x0DAD00AE ("Liked")
MUSIC_LIKED_CROS_ORIG = 0x0DAD00AA
MAIN_RADIO_STR0_OFF = 0x08738484 - 0x08000000 + 0xAED8  # "\x00Rad" -> "\x00Shu" ("ShufL_Screen")
MAIN_RADIO_STR0_ORIG = 0x64615200
MAIN_RADIO_STR1_OFF = 0x08738488 - 0x08000000 + 0xAED8  # "io_S" -> "fL_S"
MAIN_RADIO_STR1_ORIG = 0x535F6F69
MUSIC_RADIO_STR0_OFF = 0x08738C9C - 0x08000000 + 0xAED8 # "\x00\x00\x00R" -> "\x00\x00\x00L" ("Liked_Screen")
MUSIC_RADIO_STR0_ORIG = 0x52000000
MUSIC_RADIO_STR1_OFF = 0x08738CA0 - 0x08000000 + 0xAED8 # "adio" -> "iked"
MUSIC_RADIO_STR1_ORIG = 0x6F696461
PREFS_GET_BOOL_VA = 0x08167844
PREFS_GET_BOOL_OFF = PREFS_GET_BOOL_VA - 0x08000000 + 0xAED8
PREFS_GET_BOOL_ORIG = 0xE92D4070     # push {r4, r5, r6, lr}
PREFS_SET_MAIN_VA = 0x08167738
PREFS_SET_MAIN_OFF = PREFS_SET_MAIN_VA - 0x08000000 + 0xAED8
PREFS_SET_MAIN_ORIG = 0xE92D41F0     # push {r4, r5, r6, r7, r8, lr}
PREFS_SET_MUSIC_VA = 0x08167AE4
PREFS_SET_MUSIC_OFF = PREFS_SET_MUSIC_VA - 0x08000000 + 0xAED8
PREFS_SET_MUSIC_ORIG = 0xE92D41F0    # push {r4, r5, r6, r7, r8, lr}
PUSH_SCREEN_VA = 0x081294BC
PUSH_SCREEN_OFF = PUSH_SCREEN_VA - 0x08000000 + 0xAED8
PUSH_SCREEN_ORIG = 0xEB057038        # bl 0x082855A4 (navigator.PushScreen arg0 std::string* -> ID)
DBQUERY_FILTER_VA = 0x080D7D34
DBQUERY_FILTER_OFF = DBQUERY_FILTER_VA - 0x08000000 + 0xAED8
DBQUERY_FILTER_ORIG = 0x159000BC     # ldrne r0, [r0, #0xbc]
MAIN_MENU_CTRL_CAP_VA = 0x08222A40
MAIN_MENU_CTRL_CAP_OFF = MAIN_MENU_CTRL_CAP_VA - 0x08000000 + 0xAED8
MAIN_MENU_CTRL_CAP_ORIG = 0xE28F1E1B # add r1, pc, #432

# Crash breadcrumb hooks -> high IRAM 0x2203F800 (survives warm reboot)
ABORT_VA = 0x0802606C
ABORT_FILE_OFF = ABORT_VA - 0x08000000 + 0xAED8
ABORT_ORIG = 0xE3A01000           # mov r1, #0
EXC_UNDEF_PTR_OFF = 0x00342C      # VA 0x2200342C -> 0x0802DCFC
EXC_PABT_PTR_OFF = 0x00343C       # VA 0x2200343C -> 0x0802DD28
EXC_DABT_PTR_OFF = 0x003444       # VA 0x22003444 -> 0x0802DD40

PREFS_DIRTY_VA = 0x08053794       # mov r1, #1 (0xE3A01001) in SetPrefsDirty(prefs_buf)
PREFS_DIRTY_FILE_OFF = 0x5E66C
PREFS_DIRTY_ORIG = 0xE3A01001

# Automatic Loudness hook @ 0x08172FE0 (ldrh r1, [r0, #0x82] inside UpdateSoundCheck 0x08172FB4)
LOUD_SC_VA = 0x08172FE0           # ldrh r1, [r0, #0x82] (0xE1D018B2)
LOUD_SC_FILE_OFF = LOUD_SC_VA - 0x08000000 + 0xAED8
LOUD_SC_ORIG = 0xE1D018B2

# Start Radio hooks @ 0x08121E30 (CanStartGenius) and 0x08121E90 (StartGenius)
RADIO_CAN_VA = 0x08121E30         # push {r4, lr} (0xE92D4010)
RADIO_CAN_FILE_OFF = RADIO_CAN_VA - 0x08000000 + 0xAED8
RADIO_CAN_ORIG = 0xE92D4010
RADIO_START_VA = 0x08121E90       # push {r2, r3, r4, r5, r6, r7, r8, lr} (0xE92D41FC)
RADIO_START_FILE_OFF = RADIO_START_VA - 0x08000000 + 0xAED8
RADIO_START_ORIG = 0xE92D41FC

# Segregated size-binned skip-table heap hooks (ON by default via [0x0BF000A0]=2 -> auto-rebuild on 1st main_heap malloc)
HEAP_MALLOC_VA = 0x08191F6C       # add r2, r5, #0xd0 (0xE28520D0)
HEAP_MALLOC_OFF = HEAP_MALLOC_VA - 0x08000000 + 0xAED8
HEAP_MALLOC_ORIG = 0xE28520D0
HEAP_UNLINK1_VA = 0x08191FCC      # ldr r0, [r2, #8] (0xE5920008) in malloc
HEAP_UNLINK1_OFF = HEAP_UNLINK1_VA - 0x08000000 + 0xAED8
HEAP_UNLINK1_ORIG = 0xE5920008
HEAP_UNLINK2_VA = 0x0819248C      # ldr r3, [r2, #4] (0xE5923004) in free coalesce-next
HEAP_UNLINK2_OFF = HEAP_UNLINK2_VA - 0x08000000 + 0xAED8
HEAP_UNLINK2_ORIG = 0xE5923004
HEAP_UNLINK3_VA = 0x081924F4      # ldr r1, [r1] (0xE5911000) in free coalesce-prev (before [r2] modified!)
HEAP_UNLINK3_OFF = HEAP_UNLINK3_VA - 0x08000000 + 0xAED8
HEAP_UNLINK3_ORIG = 0xE5911000
HEAP_UNLINK4_VA = 0x08192288      # ldr r1, [r0, #8] (0xE5901008) in realloc in-place grow
HEAP_UNLINK4_OFF = HEAP_UNLINK4_VA - 0x08000000 + 0xAED8
HEAP_UNLINK4_ORIG = 0xE5901008
HEAP_INSERT_VA = 0x08192558       # adds r2, r0, #0xd0 (0xE29020D0) in free insert
HEAP_INSERT_OFF = HEAP_INSERT_VA - 0x08000000 + 0xAED8
HEAP_INSERT_ORIG = 0xE29020D0

# Unreferenced 6.5 KB zero cave in RetailOS DRAM (ends at +0x19D4; keep <= 0x19C0)
CAVE_FILE_OFF = 0x3F1ED8
CAVE_VA = 0x083E7000
IRAM_STAGE_ADDR = 0x22028E00     # Safe high IRAM staging for CAVE_VA payload (<= 0x2000 B)
# 512 KB reserved RWX high DRAM patch home (0x0BF80000..0x0BFFFFFF, excluded from heap by HEAP_LIMIT_VA)
EXT_DRAM_VA = 0x0BF80000
EXT_IRAM_STAGE_ADDR = 0x2202B000 # Safe high IRAM staging for EXT_DRAM_VA payload (<= 0x14000 B, below 0x2203F800 crash log)

SNAPPY_PATCHES = [
    (0x002D30, 0x12400001, 0xE3A00000, "1A: DVFS instant boost -> 192/96 MHz"),
    (0x002D94, 0xE3500003, 0xE3500001, "1B: DVFS awake floor -> 96/48 MHz"),
    (0x002D98, 0x12800001, 0x32800001, "1B: DVFS floor step-down"),
    (0x002D9C, 0x03A00003, 0x23A00001, "1B: DVFS floor clamp"),
    (0x36CCB8, 0x0000041A, 0x00000032, "2A: ATA spin-up wait 1050ms -> 50ms"),
    (0x21139C, 0xE3A03032, 0xE3A03018, "3A: ArtworkLoadTask prio 50 -> 24"),
    (0x06A4F8, 0x03A00006, 0x03A00002, "4A: Click Wheel deadzone 6 -> 2"),
    (0x0BD950, 0x000F4240, 0x0003D090, "4C: Click Wheel velocity window 1.0s -> 0.25s"),
]

# Combined payload staged at 0x22028E00 and copied by Bds to VA 0x083E7000:
#   +0x000 : scsi_dfu_hook      (called from 0x08155A4C)
#   +0x040 : enter_bootrom_dfu  (called from scsi_dfu_hook or Bds fallback @ 0x22028E40)
#   +0x400 : read_debug_hook    (called from 0x080ED9A8)
#   +0x4C0 : lcd_frame_hook     (called from 0x080A4838)
#   +0x580 : wheel_evt_hook     (called from 0x08093690)
#   +0x600 : art_req_hook       (called from 0x082065A4)
#   +0x640 : art_done_hook      (called from 0x082065F8)
#   +0x680 : log_event_fn       (internal helper: r0=type, r1=arg0, r2=arg1)
TIMER32_FIQ_GATE_ASM = r"""/* Timer32 is shared on 7G: only enabled H INT0 is our watchdog.
 * Banked r8/r9 preserve all interrupted registers, SPSR and LR. */
fiq_timer32_gate:
    ldr r8, =0x3C700100
    ldr r9, [r8, #0x18]
    tst r9, #1
    beq ftg_irq
    ldr r9, [r8]
    tst r9, #0x1000
    beq ftg_irq
    ldr pc, =0x083E891C
ftg_irq:
    ldr r8, =0x38E00000
    ldr r9, [r8, #0x0C]
    bic r9, r9, #0x80
    str r9, [r8, #0x0C]
    subs pc, lr, #4
.ltorg
"""

TIMER32_ARM_ROUTE_ASM = r"""
timer32_arm_route:
    ldr r2, [r3, #0x10]
    tst r2, #0x80
    bne 1f
    /* No IRQ_TIMER32 owner: retire EFI F interrupt, preserve its free counter. */
    ldr r2, [r1, #-0x40]
    bic r2, r2, #0x7000
    str r2, [r1, #-0x40]
    mov r2, #0x70000
    str r2, [r1, #0x18]
1:  ldr r2, [r1, #-0x40]
    tst r2, #0x7000
    ldr r2, [r3, #0x0C]
    bicne r2, r2, #0x80
    orreq r2, r2, #0x80
    str r2, [r3, #0x0C]
    mov r2, #0x80
    str r2, [r3, #0x10]
    /* Initialize buffered compares while stopped, then retire initialization
     * flags BEFORE enabling counting. CLR|EN together can expose an old compare. */
    str r0, [r1, #0x0C]       /* DATA1 deterministic too (INT1 remains disabled) */
    mov r2, #2
    str r2, [r1, #4]          /* CLR only: latch DATA0/1 and reset CNT */
    mov r2, #7
    str r2, [r1, #0x18]       /* W1C AFTER initialization, H only */
    mov r2, #1
    str r2, [r1, #4]          /* start freshly initialized counter */
    bx lr
    .ltorg
    .space 0x80 - (. - timer32_arm_route)
timer32_disarm:
    ldr r1, =0x38E00000
    ldr r2, [r1, #0x0C]
    bic r2, r2, #0x80
    str r2, [r1, #0x0C]
    bx lr
    .ltorg
    .space 0xA0 - (. - timer32_arm_route)
timer32_irq_dispatch:
    /* r0 alone is the stock dispatch argument; r1/r2 are caller-saved. */
    ldr r1, =0x3C700100
    ldr r2, [r1]
    tst r2, #0x1000
    ldrne r2, [r1, #0x18]
    tstne r2, #1
    ldrne pc, =0x083E891C      /* H expiry still resets when F owns the IRQ line */
    ldr pc, =0xbf84d00
    .ltorg
"""

TIMER32_IRQ_RETURN_ASM = r"""
.syntax unified
.arm
    ldr r1, =0x3C700100
    ldr r2, [r1, #0x18]
    bics r2, r2, #7
    bne 1f
    ldr r2, [r1, #-0x40]
    tst r2, #0x7000
    bne 1f
    ldr r2, [r1]
    tst r2, #0x1000
    beq 1f
    ldr r1, =0x38E00000
    ldr r2, [r1, #0x0C]
    orr r2, r2, #0x80
    str r2, [r1, #0x0C]
1:  pop {r0}
    ldr pc, =0x220030E8
.ltorg
"""

PAYLOAD_ASM = r"""
.syntax unified
.arm
.text
.global _start
_start:

/* === +0x000: scsi_dfu_hook (VA 0x083E7000, called from 0x08155A4C) === */
scsi_dfu_hook:
    ldrb    r2, [r5, #0x0F]
    cmp     r2, #0xF7
    bne     normal_scsi
    ldrb    r2, [r5, #0x10]
    cmp     r2, #0x44               /* 'D' */
    bne     normal_scsi
    ldrb    r2, [r5, #0x11]
    cmp     r2, #0x46               /* 'F' */
    bne     normal_scsi
    ldrb    r2, [r5, #0x12]
    cmp     r2, #0x55               /* 'U' */
    bne     normal_scsi
    ldrb    r2, [r5, #0x13]
    cmp     r2, #0x21               /* '!' */
    bne     normal_scsi
    ldrb    r2, [r5, #0x14]
    cmp     r2, #0x55
    beq     trampoline_to_iram
normal_scsi:
    add     r2, r5, #0x0F           /* Original instruction @ 0x08155A4C */
    bx      lr

/* Copy enter_bootrom_dfu (0x480 B) into IRAM 0x2203E000 before touching caches/PWRCON0 */
trampoline_to_iram:
    mov     r0, #0xD3
    msr     cpsr_fsxc, r0
__DFU_DMA_CALL__
    adr     r0, enter_bootrom_dfu
    ldr     r1, =0x2203E000
    mov     r2, #0x580
tramp_copy:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bne     tramp_copy
tramp_dc:
    bl      tramp_dc_bounded
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0
    ldr     pc, =0x2203E000
.ltorg

/* === +0x040: enter_bootrom_dfu (VA 0x083E7040 / IRAM 0x22028E40) ===
 * Writes 64-byte breadcrumb log at IRAM 0x2203F000:
 *   +0x00: magic 0x42524344 ('DCRB')
 *   +0x04: stage (1..9)
 *   +0x08: GAHBCFG (0x38400008) post-0x20009D14
 *   +0x0C: DCTL    (0x38400804) post-0x20009D14
 *   +0x10: GINTSTS (0x38400014) post-0x20009D14
 *   +0x14: GINTMSK (0x38400018) post-0x20009D14
 *   +0x18: VIC0RAW (0x38E00008) post-0x20009D14
 *   +0x1C: VIC0EN  (0x38E00010) post-0x20009D14
 *   +0x20: g_State+0xEC
 *   +0x24: OPHYPWR (0x3C400000)
 */
.org 0x0A0
enter_bootrom_dfu:
    /* Stage 1: Disable IRQ/FIQ, WDT, mask & drain PL192 VIC0/VIC1 */
    mov     r0, #0xD3
    msr     cpsr_fsxc, r0
    ldr     r6, =0x2203F000         /* Breadcrumb base in high IRAM */
    ldr     r0, =0x42524344         /* 'DCRB' */
    str     r0, [r6, #0]
    mov     r0, #1
    str     r0, [r6, #4]

    /* Keep Layer 2 HW WDT (0x3C800000) ARMED through Stages 1..9 so any quiesce/PLL/SDRAM
     * wedge auto-resets to NOR! Pet WDTCNT = 0x7F8 here; disarm only right before dfu_loop(). */
    mov     r0, #0x3C800000
    mov     r1, #0x7F0              /* single ARM imm (0x7F<<4, 99.3% of 0x7FF) -> fresh full quiesce window */
    str     r1, [r0, #0x04]         /* pet Layer 2 WDTCNT */
    /* Temporarily ungate PWRCON0/1 so quiesce writes never stall on a gated clock */
    mov     r1, #0
    mov     r4, #0x38000000
    mov     r5, #0x3C000000
    add     r0, r5, #0x00500000     /* 0x3C500000 CLK_PLL */
    str     r1, [r0, #0x48]         /* PWRCON0 = 0 (all clocks on) */
    str     r1, [r0, #0x4C]         /* PWRCON1 = 0 (all clocks on) */
    /* Stop I2S0 (0x3CA00000: TXCOM, RXCOM, CLKCON) before halting audio DMA */
    add     r0, r5, #0x00A00000
    str     r1, [r0, #0x08]         /* I2STXCOM = 0 */
    str     r1, [r0, #0x34]         /* I2SRXCOM = 0 */
    str     r1, [r0, #0x00]         /* I2SCLKCON = 0 */
    /* Halt PL080 DMAC0 (0x38200000) & DMAC1 (0x39900000): all 8 ch CConfig, IRQ clear, DMACConfig=0 */
    add     r0, r4, #0x00200000
    add     r3, r4, #0x01900000
    add     r0, r0, #0x110
    add     r3, r3, #0x110
    mov     r2, #8
dfu_dma_ch:
    str     r1, [r0], #0x20
    str     r1, [r3], #0x20
    subs    r2, r2, #1
    bne     dfu_dma_ch
    mov     r2, #0xFF
    add     r0, r4, #0x00200000
    str     r2, [r0, #0x08]         /* DMAC0 IntTCClear */
    str     r2, [r0, #0x10]         /* DMAC0 IntErrClr */
    str     r1, [r0, #0x30]         /* DMAC0 Configuration = 0 */
    add     r0, r4, #0x01900000
    str     r2, [r0, #0x08]         /* DMAC1 IntTCClear */
    str     r2, [r0, #0x10]         /* DMAC1 IntErrClr */
    str     r1, [r0, #0x30]         /* DMAC1 Configuration = 0 */
    /* Halt USB OTG DMA + mask IRQs + soft-disconnect D+ before PHY power-off */
    add     r0, r4, #0x00400000
    str     r1, [r0, #0x08]         /* GAHBCFG = 0 */
    str     r1, [r0, #0x18]         /* GINTMSK = 0 */
    mov     r2, #2
    str     r2, [r0, #0x804]        /* DCTL = 2 (SftDiscon) */
    /* Stop CLCD DMA + all 8 Timers A..D (0x00..0x60) and E..H (0xA0..0x100) */
    add     r0, r4, #0x00900000     /* 0x38900000 CLCD VIDCON0/1 */
    str     r1, [r0, #0]
    str     r1, [r0, #4]
    add     r0, r5, #0x00700000     /* 0x3C700000 Timers A..D + E..H */
    mov     r2, #8
dfu_tmr_all:
    str     r1, [r0, #4]            /* CMD = 0 */
    str     r1, [r0], #0x20         /* CON = 0 */
    cmp     r2, #5
    addeq   r0, r0, #0x20           /* skip 0x80..0x9F (TICNT) -> 0xA0 Timers E..H */
    subs    r2, r2, #1
    bne     dfu_tmr_all
    mov     r2, #0x4000             /* brief drain delay for in-flight AHB DMA */
dfu_dma_drain:
    subs    r2, r2, #1
    bne     dfu_dma_drain
    mvn     r0, #0
    ldr     r1, =0x38E00000
    add     r2, r1, #0x1000
    str     r0, [r1, #0x14]
    str     r0, [r2, #0x14]
    mov     r3, #16
vic_drain:
    str     r0, [r1, #0xF00]
    str     r0, [r2, #0xF00]
    subs    r3, r3, #1
    bne     vic_drain
    add     r1, r2, #0x1000
    str     r0, [r1, #8]
    str     r0, [r1, #0x0C]

    /* Stage 2: Power off USB PHY + ~300 ms disconnect pulse */
    mov     r0, #2
    str     r0, [r6, #4]
    mov     r1, #0x3C400000
    mov     r0, #0xFF
    str     r0, [r1]                /* OPHYPWR = 0xFF */
    str     r0, [r1, #8]            /* ORSTCON = 0xFF */
    mov     r0, #0x400
    str     r0, [r1, #0x18]
    mov     r2, #0x800000           /* ~300 ms @ 192 MHz */
delay_disc:
    subs    r2, r2, #1
    bne     delay_disc

    /* Stage 3: Clean+inv D-cache, drain WB, inv I-cache, disable MMU/caches/V-bit */
    mov     r0, #3
    str     r0, [r6, #4]
    mov     r2, #0x10000
dfu_dc:
    mrc     p15, 0, r15, c7, c14, 3
    beq     dfu_dc_done
    subs    r2, r2, #1
    bne     dfu_dc
    beq     dfu_timeout_reset
dfu_dc_done:
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0
    mrc     p15, 0, r0, c1, c0, 0
    bic     r0, r0, #0x2000
    bic     r0, r0, #0x1000
    bic     r0, r0, #0x0005
    mcr     p15, 0, r0, c1, c0, 0
    mov     r0, #0
    mcr     p15, 0, r0, c8, c7, 0
    nop
    nop

    /* Stage 4: Reset MIU_CON to exact BootROM default (0x00000800), restore EXACT BootROM clocks & PLL0 */
    mov     r0, #4
    str     r0, [r6, #4]
    mov     r2, #0x38000000
    add     r1, r2, #0x00100000
    mov     r0, #0x00000800         /* Exact button-press DFU MIU_CON (SDRAM off, 0x0 -> BootROM) */
    str     r0, [r1]
    ldr     r1, =0x3C500000
    ldr     r0, =0x2007FBE2         /* Exact button-DFU PWRCON0 (from hw_clk.bin) */
    str     r0, [r1, #0x48]
    ldr     r0, =0x00018FF7         /* Exact button-DFU PWRCON1 (from hw_clk.bin) */
    str     r0, [r1, #0x4C]
    mov     r0, #0
    str     r0, [r2, #0x00]         /* SHA1_CTRL = 0 */
    str     r0, [r2, #0x80]         /* SHA1_CONFIG = 0 (PIO mode; BootROM DMA SHA-1 leaves = 1!) */
    str     r0, [r1, #0x60]         /* 0x3C500060 = 0 (PLLMOD2) */
    /* Switch CLKCON0 to OSC bypass BEFORE disabling PLL0/1/2! */
    mov     r0, #0x80000000
    str     r0, [r1]                /* 0x3C500000 = 0x80000000 (OSC bypass) */
    nop
    nop
    nop
    mov     r0, #0x10
    str     r0, [r1, #0x44]         /* 0x3C500044 = 0x10 (PLL0/1/2 off) */
    nop
    nop
    nop
    /* Exact BootROM 0x20000150..0x20000280 PLL0 + CLKCON0..5 sequence */
    ldr     r2, =0x3CF00060
    ldr     r0, [r2]
    bic     r0, r0, #0x00F00000
    str     r0, [r2]
    ldr     r0, [r2, #4]            /* 0x3CF00064 */
    tst     r0, #0x20
    ldreq   r0, =0x01002402
    ldrne   r0, =0x01001202
    str     r0, [r1, #0x20]         /* PLL0PMS */
    mov     r0, #0x0E10
    movne   r0, r0, lsl #1          /* 0x0E10 (24 MHz) or 0x1C20 (12 MHz) */
    str     r0, [r1, #0x30]         /* PLL0LCNT */
    mov     r0, #0x11
    str     r0, [r1, #0x44]         /* Enable PLL0 */
    mov     r3, #0x100000
pll_lock:
    ldr     r0, [r1, #0x40]
    tst     r0, #0x11
    bne     pll_locked
    subs    r3, r3, #1
    bne     pll_lock
    beq     dfu_timeout_reset
pll_locked:
    mov     r0, #0x11
    orr     r0, r0, #0x00010000
    str     r0, [r1, #0x44]
    mov     r0, #0x8000
    orr     r0, r0, #0x80000000
    str     r0, [r1, #0x08]         /* CLKCON2 */
    str     r0, [r1, #0x0C]         /* CLKCON3 */
    str     r0, [r1, #0x10]         /* CLKCON4 */
    mov     r0, #0x8000
    str     r0, [r1, #0x14]         /* CLKCON5 */
    ldr     r0, =0x00404101
    str     r0, [r1, #0x04]         /* CLKCON1 */
    mov     r0, #0x80000000
    orr     r0, r0, #0x00001000
    str     r0, [r1, #0x00]         /* CLKCON0 -> locked PLL0! */
    nop
    nop
    nop
    mov     r0, #0x20000000
    mov     r1, #0x22000000
    mov     r2, #0x100
vec_copy:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bne     vec_copy
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0

    /* Stage 5: BootROM stacks & zero BootROM .bss (0x22020800..0x22026C80) */
    mov     r0, #5
    str     r0, [r6, #4]
    mov     r0, #0xD2
    msr     cpsr_c, r0
    ldr     sp, =0x22022C60
    mov     r0, #0xD1
    msr     cpsr_c, r0
    ldr     sp, =0x22022C80
    mov     r0, #0xD3
    msr     cpsr_c, r0
    ldr     sp, =0x22026C80
    ldr     r1, =0x22020800
    ldr     r3, =0x22026C80
    mov     r2, #0
bss_zero:
    str     r2, [r1], #4
    cmp     r1, r3
    blo     bss_zero

    /* Stage 6: BootROM main() init */
    mov     r0, #6
    str     r0, [r6, #4]
    sub     sp, sp, #0x740
    add     r4, sp, #4
    ldr     r1, =0x0000073C
    mov     r0, r4
    ldr     r3, =0x2000AE38
    blx     r3
    str     r4, [r6, #0xFF8]        /* [0x2203FFF8] = r4 (r6 = 0x2203F000) */
    ldr     r3, =0x200017AC
    blx     r3
    ldr     r3, =0x200011BC
    blx     r3
    ldr     r5, =0x2000147C
    mov     r0, #0x0A
    blx     r5
    mov     r0, #0x00
    blx     r5
    mov     r0, #0x2D
    blx     r5
    mov     r0, #0x23
    blx     r5

    /* Stage 7: Build DFU descriptor struct on stack */
    mov     r0, #7
    str     r0, [r6, #4]
    sub     sp, sp, #0x3C
    ldr     r0, =0x2000BBB8
    str     r0, [sp, #0x08]
    add     r0, r0, #0x12
    str     r0, [sp, #0x0C]
    sub     r0, r0, #0x16
    str     r0, [sp, #0x10]
    add     r0, r0, #0x31
    str     r0, [sp, #0x14]
    add     r0, r0, #0x2A
    str     r0, [sp, #0x18]
    add     r0, r0, #0x1E
    str     r0, [sp, #0x1C]
    add     r0, r0, #0x1E
    str     r0, [sp, #0x20]
    add     r0, r0, #0x1E
    str     r0, [sp, #0x24]
    mov     r2, #0x22000000
    add     r2, r2, #0x28000        /* 0x22028000 */
    str     r4, [sp, #0x00]
    str     r2, [sp, #0x04]
    ldr     r1, [r4, #0x624]
    str     r1, [sp, #0x30]
    mov     r0, #1
    mov     r1, #0
    strb    r0, [sp, #0x34]
    strb    r0, [sp, #0x35]
    strb    r0, [sp, #0x36]
    strb    r1, [sp, #0x37]
    strb    r0, [sp, #0x38]
    mov     r1, #0x22000000
    str     r1, [sp, #0x2C]
    mov     r1, #0x20000
    str     r1, [sp, #0x28]
    str     r2, [r6, #0xFFC]        /* [0x2203FFFC] = 0x22028000 */
    str     sp, [r4, #0x738]

    /* Stage 8: Exact BootROM 0x200033B8 DFU sequence (NO duplicate phy_on/otg_start!) */
    mov     r0, #8
    str     r0, [r6, #4]
    ldr     r7, =0x20003780
    add     r1, r7, #0x10           /* 0x20003790 */
    mov     r0, #0x13
    ldr     r3, =0x2000106C
    blx     r3
    add     r2, r7, #0x18           /* 0x20003798 */
    mov     r1, #2
    mov     r0, #0
    ldr     r3, =0x20001198
    blx     r3
    mov     r0, sp
    blx     r7                      /* 0x20003780 dfu_setup(): calls clk_on(0x23,2), phy_on(), otg_start() */
    ldr     r5, =0x20000EF0
    mov     r0, #0x13
    blx     r5
    mov     r0, #0x21
    blx     r5
    mov     r1, #2
    mov     r0, #0
    ldr     r3, =0x20000FD4
    blx     r3
    ldr     r3, =0x200090E8
    blx     r3

    /* __DFU_STAGE9_BEGIN__ */
    /* Stage 9: Snapshot USB + VIC registers to breadcrumbs @ 0x2203F008..0x2203F024 */
    mov     r0, #9
    str     r0, [r6, #4]
    mov     r1, #0x38400000
    ldr     r0, [r1, #0x08]         /* GAHBCFG */
    str     r0, [r6, #0x08]
    ldr     r0, [r1, #0x804]        /* DCTL */
    str     r0, [r6, #0x0C]
    ldr     r0, [r1, #0x14]         /* GINTSTS */
    str     r0, [r6, #0x10]
    ldr     r0, [r1, #0x18]         /* GINTMSK */
    str     r0, [r6, #0x14]
    ldr     r1, =0x38E00000
    ldr     r0, [r1, #0x08]         /* VIC0RAW */
    str     r0, [r6, #0x18]
    ldr     r0, [r1, #0x10]         /* VIC0ENABLE */
    str     r0, [r6, #0x1C]
    /* __DFU_STAGE9_END__ */

    /* All quiesce, USB PHY, cache/MMU, SDRAM-off, PLL0, and BootROM DFU init succeeded:
     * disarm Layer 2 HW WDT (WDTCON = 0) ONLY right before entering BootROM dfu_loop()! */
    mov     r0, #0x3C800000
    mov     r1, #0
    str     r1, [r0]
    /* Enable IRQs (SVC mode), run BootROM dfu_loop(), then jump to downloaded image @ 0x22000000 */
    mov     r0, #0x13
    msr     cpsr_c, r0
    add     r3, r7, #0x08           /* 0x20003788 */
    blx     r3                      /* dfu_loop() returns once DFU upload completes */
    mov     r0, #0x22000000
    ldr     pc, =0x200034A0         /* BootROM jump_to_image(0x22000000) -> launches Defanged WTF! */
tramp_dc_bounded:
    mov     r2, #0x10000
tdcb_loop:
    mrc     p15, 0, r15, c7, c14, 3
    bxeq    lr
    subs    r2, r2, #1
    bne     tdcb_loop
dfu_timeout_reset:
    mov     r0, #0x3C800000
    mov     r1, #0
    str     r1, [r0]
    sub     r2, r0, #0x00300000
    mov     r1, #0x0AA0
    orr     r1, r1, #0x05
    str     r1, [r2, #0x50]
    mov     r1, #0x00100000
    str     r1, [r0]
dfu_reset_spin:
    b       dfu_reset_spin
.ltorg

/* === +0x400: read_debug_hook (VA 0x083E7400, called from 0x080ED9A8) ===
 * r0 = cdb_ptr, r4 = ret_status, r5 = req_obj
 * Vendor SCSI READ_DEBUG: F7 52 <u32_be addr> <u16_be len>
 * Also supports F7 53 <u8 action> (0=clear log, 1=arm UI script, 2=capture live FB now) */
.org 0x600
read_debug_hook:
rd_read_dispatch:
    ldrb    r1, [r0, #0]
    cmp     r1, #0xF7
    bne     rd_normal
    ldrb    r1, [r0, #1]
    cmp     r1, #0x52               /* 'R' = READ_DEBUG */
    beq     rd_read_mem
    cmp     r1, #0x53               /* 'S' = CTRL_DEBUG */
    beq     rd_ctrl
__DEBUG_MONITOR_DISPATCH__
rd_normal:
    ldr     ip, =0x0BF81804         /* ext_rd_msc_guard (disarms WDT on READ10/WRITE10/SYNC_CACHE, re-arms on eject) */
    bx      ip

rd_ctrl:
    ldrb    r1, [r0, #2]
    ldr     r2, =0x0BF00000
    cmp     r1, #5
    bhs     rd_ctrl_input
    cmp     r1, #0                  /* 0 = reset timing log */
    moveq   r3, #0
    streq   r3, [r2, #4]
    cmp     r1, #1                  /* 1 = arm synthetic UI script */
    bne     rd_ctrl_chk2
    ldr     r3, [r2, #0x38]
    cmp     r3, #0                  /* Leave a queued input sequence alone. */
    bne     rd_ctrl_ret
    mov     r3, #1
    str     r3, [r2, #0x14]         /* script_state = 1 */
    mov     r3, #0
    str     r3, [r2, #0x24]         /* script_ticks = 0 */
    str     r3, [r2, #0x28]         /* script_angle = 0 */
rd_ctrl_chk2:
    cmp     r1, #2                  /* 2 = request immediate FB capture to slot 0 */
    moveq   r3, #1
    streq   r3, [r2, #0x18]
    cmp     r1, #3                  /* 3 = ab=stock, 4 = ab=snappy */
    bhs     rd_ctrl_ab
rd_ctrl_ret:
    /* Return 4 bytes (debug header magic) via proven Data-In path so CSW always completes cleanly */
    mov     r1, r2                  /* addr = 0x0BF00000 */
    mov     r2, #4                  /* len  = 4 */
    b       rd_send_iovec

rd_read_mem:
    /* Parse big-endian u32 addr from cdb[2..5] and u16 len from cdb[6..7] */
    ldrb    r1, [r0, #2]
    ldrb    r2, [r0, #3]
    orr     r1, r2, r1, lsl #8
    ldrb    r2, [r0, #4]
    orr     r1, r2, r1, lsl #8
    ldrb    r2, [r0, #5]
    orr     r1, r2, r1, lsl #8      /* r1 = addr */

    ldrb    r2, [r0, #6]
    ldrb    r3, [r0, #7]
    orr     r2, r3, r2, lsl #8      /* r2 = len */
    cmp     r2, #0x1000
    movhi   r2, #0x1000             /* clamp <= 4096 B per transfer */
    __RD_ADDR_GUARD__

    /* Call req_obj->vtable[+0x10](req_obj, len, &iovec{addr, len}) */
rd_send_iovec:
    sub     sp, sp, #8
    str     r1, [sp, #0]            /* iovec.base = addr */
    str     r2, [sp, #4]            /* iovec.len  = len  */
    mov     r1, r2                  /* arg1 = len */
    mov     r2, sp                  /* arg2 = &iovec */
    mov     r0, r5                  /* arg0 = req_obj */
    ldr     r3, [r5]
    ldr     r3, [r3, #0x10]
    blx     r3
    add     sp, sp, #8
    mov     r0, #0
    str     r0, [sp, #8]            /* GOOD status */
    ldr     pc, =0x080EDCB4
.ltorg

/* === +0x700: lcd_frame_hook (VA 0x083E7700, called from 0x080D2EE0 at end of lcd_update) ===
 * Original instruction @ 0x080D2EE0: mov r0, r8 */
.org 0x700
lcd_frame_hook:
    push    {r1, r2, r3, r4, r5, lr}
    ldr     r4, =0x0BF00000
    /* Scan display compositor layer source slots 0x38900060 + k*0x18 (k=0..4) for active DRAM FB */
    ldr     r2, =0x38900060
    mov     r3, #5
lcd_fb_scan:
    ldr     r1, [r2], #0x18
    sub     r0, r1, #0x08000000
    cmp     r0, #0x04000000
    blo     lcd_fb_found
    subs    r3, r3, #1
    bne     lcd_fb_scan
    mov     r1, #0
lcd_fb_found:
    str     r1, [r4, #0x0C]
    /* Snapshot Layer 1 descriptor (0x38900078..0x38900084: addr, dim, stride_w, pos) -> 0x0BF000D0..0x0BF000DF */
    ldr     r2, =0x38900078
    ldmia   r2, {r0, r1, r3, r5}
    add     r2, r4, #0xD0
    stmia   r2, {r0, r1, r3, r5}
    /* Increment frame_seq at header+0x08 and log EVT_FRAME (3) */
    ldr     r2, [r4, #0x08]
    add     r2, r2, #1
    str     r2, [r4, #0x08]
    mov     r0, #3                  /* EVT_FRAME */
    mov     r1, r2
    mov     r2, #0
    bl      log_event_fn
    /* Check capture_req at header+0x18 (1 -> slot 0 @ 0x0BF10100, 2 -> slot 1 @ 0x0BF35900) */
    ldr     r0, [r4, #0x18]
    cmp     r0, #0
    beq     lcd_done
    mov     r2, #0
    str     r2, [r4, #0x18]         /* clear capture_req */
    ldr     r1, [r4, #0x0C]         /* src = live FB */
    cmp     r1, #0x08000000
    blo     lcd_done
    ldr     r2, =0x0BF10100
    cmp     r0, #2
    ldreq   r2, =0x0BF35900
    ldr     r3, =153600             /* 320 * 240 * 2 */
fb_copy:
    ldr     r5, [r1], #4
    str     r5, [r2], #4
    subs    r3, r3, #4
    bne     fb_copy
    ldr     r0, [r4, #0x10]
    add     r0, r0, #1
    str     r0, [r4, #0x10]         /* fb_capture_count++ */
lcd_done:
    mov     r0, r8                  /* Original instruction @ 0x080D2EE0 */
__PROF_VIDREC_EXIT__
.ltorg

/* === +0x7F0: heap_limit_hook (VA 0x083E77F0, called from 0x0804B444) ===
 * Original instruction @ 0x0804B444: str r0, [r5] (out_heap_size)
 * Keeps full 64 MB mapped RW in MMU while provably excluding 0x0BF00000..0x0BFFFFFF from heap! */
.org 0x7C0
tramp_aa_rtl_start:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CA0              /* wrap_rtl_start */
tramp_aa_mhit_start:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CA4              /* wrap_mhit_start */
tramp_aa_mhod22:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CA8              /* wrap_mhod22 */
tramp_aa_mhit_done:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CAC              /* wrap_mhit_done */
tramp_aa_skip_mhod52:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CB0              /* wrap_skip_mhod52 */
tramp_aa_skip_mhod53:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CB4              /* wrap_skip_mhod53 */

.org 0x7F0
heap_limit_hook:
    sub     r0, r0, #__HEAP_LIMIT_SUB__
    str     r0, [r5]
__HEAP_LIMIT_TAIL__

/* === +0x580: wheel_evt_hook (VA 0x083E7580, called from 0x08093690) ===
 * Original instruction @ 0x08093690: ldrb r3, [r1]
 * Logs EVT_WHEEL (1) only when wheel angle or button state actually changes. */
.org 0x800
wheel_evt_hook:
    push    {r0, r1, r2, r3, r4, lr}
    ldr     r3, =0x089CA550
    ldr     r1, [r3, #0x20]         /* wheel angle / touch */
    ldr     r2, [r3, #0x1C]         /* buttons */
    ldr     r4, =0x0BF00000
    ldr     r0, [r4, #0x2C]         /* prev angle */
    ldr     r3, [r4, #0x30]         /* prev buttons */
    cmp     r1, r0
    cmpeq   r2, r3
    beq     wheel_skip
    str     r1, [r4, #0x2C]
    str     r2, [r4, #0x30]
    cmp     r1, #0
    cmpeq   r2, #0
    beq     wheel_skip              /* ignore pure lift/release transitions for latency start */
    mov     r0, #1                  /* EVT_WHEEL */
    bl      log_event_fn
wheel_skip:
    pop     {r0, r1, r2, r3, r4, lr}
    ldrb    r3, [r1]                /* Original instruction @ 0x08093690 */
    bx      lr
.ltorg

/* === +0x880: art_req_hook (VA 0x083E7880, called from 0x082065A4) ===
 * Caller [sp, #4] holds per-album request pointer; after push {r0..r3, lr} (20 B), it is at [sp, #0x18]. */
.org 0x858
tramp_aa_sort_ptrlen:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CB8              /* aa_sort_ptrlen */
tramp_aa_eff_ptrlen:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CBC              /* aa_eff_ptrlen */
tramp_aa_eff_r8_r1:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CC0              /* wrap_eff_r8_r1 */
tramp_aa_eff_r4_r0:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CC4              /* wrap_eff_r4_r0 */
tramp_aa_eff_r4_r1:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CC8              /* wrap_eff_r4_r1 */

.org 0x880
/* __TELEM_ART_REQ_BEGIN__ */
art_req_hook:
    push    {r0, r1, r2, r3, lr}
    ldr     r1, [sp, #0x18]         /* album req_ptr */
    mov     r0, #4                  /* EVT_ART_REQ */
    mov     r2, #0
    bl      log_event_fn
    pop     {r0, r1, r2, r3, lr}
    mov     r2, #0                  /* Original instruction @ 0x082065A4 */
    bx      lr
/* __TELEM_ART_REQ_END__ */
__PROF_VIDREC_TRAMPS__
.org 0x8B0
tramp_rd_addr_guard:
    ldr     pc, [pc, #-4]
    .word   0x0BF801A0              /* rd_addr_guard_high (+0x08B0 = 0x083E78B0) */
tramp_show_ctx_menu_guard:
    ldr     pc, [pc, #-4]
    .word   0x0BF80998              /* show_ctx_menu_guard (+0x08B8 = 0x083E78B8) */

/* === +0x8C0: art_done_hook (VA 0x083E78C0, called from 0x082065E4) ===
 * Runs after each album decode; skips initial loop entry when caller [sp, #4] == 0. */
.org 0x8C0
/* __TELEM_ART_DONE_BEGIN__ */
art_done_hook:
    push    {r0, r1, r2, r3, lr}
    ldr     r1, [sp, #0x18]         /* album req_ptr */
    cmp     r1, #0
    beq     art_done_skip
    mov     r0, #5                  /* EVT_ART_DRAWN */
    mov     r2, #0
    bl      log_event_fn
art_done_skip:
    pop     {r0, r1, r2, r3, lr}
    add     r1, sp, #4              /* Original instruction @ 0x082065E4 */
    bx      lr
/* __TELEM_ART_DONE_END__ */
__PROF_VIDREC_FRAME_TRAMP__

/* === +0x680: log_event_fn (r0=type, r1=arg0, r2=arg1) ===
 * Appends 16-byte record (ts_us, type, 0, arg0, arg1) into 0x0BF00100 (4096 entries) */
.org 0x900
/* __TELEM_LOG_EVT_BEGIN__ */
log_event_fn:
    push    {r4, r5, r6, lr}
    ldr     r4, =0x0BF00000
    ldr     r5, [r4, #0]
    ldr     r6, =0x42444241         /* 'ABDB' */
    cmp     r5, r6
    bne     log_done
    ldr     r5, [r4, #4]            /* write_idx */
    cmp     r5, #4096
    bhs     log_done
    add     r6, r5, #1
    str     r6, [r4, #4]
    add     r4, r4, #0x100          /* ring buffer base 0x0BF00100 */
    add     r4, r4, r5, lsl #4      /* + idx * 16 */
    ldr     r6, =0x3C7000B4         /* S5L8702 hardware 1 MHz timer */
    ldr     r6, [r6]
    str     r6, [r4, #0]            /* ts_us */
    str     r0, [r4, #4]            /* type (u16) | flags=0 (u16) */
    str     r1, [r4, #8]            /* arg0 */
    str     r2, [r4, #12]           /* arg1 */
log_done:
    pop     {r4, r5, r6, pc}
.ltorg
/* __TELEM_LOG_EVT_END__ */

/* === +0x980: poll_tick_hook (VA 0x083E7980, called every 100ms from DVFS governor via 0x2200AD80) ===
 * 1) Polls live DVFS state [0x2200AED0] (0..3) and logs EVT_DVFS (6) on every change.
 * 2) If scripted UI driver is armed ([0x0BF00014] == 1), injects deterministic
 *    click-wheel scroll + Select + submenu scroll into [0x089CA550] and wakes SEMA_5 (KS_signal(5)). */
.org 0x958
tramp_aa_disp_r4_r0:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CCC              /* wrap_disp_r4_r0 */
tramp_aa_browse_art:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CD0              /* aa_trackobj_get_aa */
tramp_aa_collate4:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CD4              /* aa_collate_4arg */
tramp_aa_collate5:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CD8              /* aa_collate_5arg */
tramp_aa_build_albs:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CDC              /* aa_build_albums_hook */

.org 0x980
poll_tick_hook:
    push    {r0, r1, r2, r3, r4, r5, r6, lr}
    ldr     r4, =0x0BF00000
    ldr     r5, =0x089CA550         /* wheel/button state struct */
    /* 0. Boot-hang software watchdog (auto-disarms at frame_seq >= 2) */
    bl      boot_wdt_check
    /* 1. Check DVFS state [0x2200AED0] */
    ldr     r1, =0x2200AED0
    ldr     r1, [r1]
    ldr     r2, [r4, #0x20]         /* last_dvfs */
    cmp     r1, r2
    beq     pt_script
    str     r1, [r4, #0x20]
    mov     r0, #6                  /* EVT_DVFS */
    mov     r2, #0
    bl      log_event_fn

pt_script:
    ldr     r0, [r4, #0x38]
    cmp     r0, #0
    bne     pt_input
    /* __AB_SCRIPT_BEGIN__ */
    ldr     r0, [r4, #0x14]         /* script_state */
    cmp     r0, #1
    bne     pt_done
    ldr     r6, [r4, #0x24]         /* r6 = script_ticks (100 ms each) */
    add     r1, r6, #1
    str     r1, [r4, #0x24]

    /* === Extended A/B Workload (35.8s total, reboot-free from Main Menu -> Main Menu) ===
     * Setup (0.5s..3.0s): Select Music -> scroll 4 items CW (+6 break, +4 x3) -> Select static list (Songs/Albums)
     * Phase 1 (3.5s..21.1s): 10.0s idle (stock DVFS drops to State 2/3) -> STEP 1 -> 36 wheel steps @ 200ms (18 down, 18 up) -> STEP 2
     * Phase 2 (21.6s..34.3s): Menu -> scroll up to Cover Flow (item 0) -> Select -> 2.0s settle -> STEP 3 -> 26 fast spins (+12 @ 100ms) -> 2.5s art drain -> STEP 4
     * Cleanup (34.8s..35.8s): Menu x2 -> back to Main Menu (Music highlighted) -> STEP 5 (done) */

    /* --- Setup: enter Music (tick 5..7) --- */
    cmp     r6, #5
    bne     pt_s_mus_up
    mov     r0, #1                  /* Select down */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_s_mus_up:
    cmp     r6, #7
    bne     pt_s_nav_t
    mov     r0, #0                  /* Select up */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel

    /* --- Setup: navigate 4 items down in Music (Cover Flow -> Playlists -> Artists -> Albums -> Songs) --- */
pt_s_nav_t:
    cmp     r6, #15
    bne     pt_s_nav_steps
    mov     r0, #0
    str     r0, [r4, #0x28]
    mov     r0, #0x40000000
    str     r0, [r5, #0x20]         /* touch wheel */
    b       pt_wake_wheel
pt_s_nav_steps:
    cmp     r6, #17
    blo     pt_done
    cmp     r6, #23
    bhi     pt_s_nav_lift
    tst     r6, #1
    beq     pt_done                 /* odd ticks 17, 19, 21, 23 (4 steps) */
    ldr     r0, [r4, #0x28]
    cmp     r6, #17
    addeq   r0, r0, #6              /* +6 on first step so both stock & snappy break deadzone identically */
    addne   r0, r0, #4
    str     r0, [r4, #0x28]
    orr     r0, r0, #0x40000000
    str     r0, [r5, #0x20]
    b       pt_wake_wheel
pt_s_nav_lift:
    cmp     r6, #25
    bne     pt_s_list_dn
    mov     r0, #0
    str     r0, [r5, #0x20]         /* lift finger */
    b       pt_wake_wheel
pt_s_list_dn:
    cmp     r6, #28
    bne     pt_s_list_up
    mov     r0, #1                  /* Select down -> enter Songs/static list */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_s_list_up:
    cmp     r6, #30
    bne     pt_p1_start
    mov     r0, #0                  /* Select up */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel

    /* --- Phase 1: 10.0s idle (ticks 31..134), then 36 static-list scroll steps @ 200ms (ticks 137..207) --- */
pt_p1_start:
    cmp     r6, #135
    bne     pt_p1_steps
    mov     r0, #0
    str     r0, [r4, #0x28]
    mov     r0, #0x40000000
    str     r0, [r5, #0x20]         /* touch wheel */
    mov     r0, #7                  /* EVT_STEP 1 = start static-list scroll */
    mov     r1, #1
    mov     r2, #0
    bl      log_event_fn
    b       pt_wake_wheel
pt_p1_steps:
    cmp     r6, #137
    blo     pt_done
    cmp     r6, #207
    bhi     pt_p1_end
    tst     r6, #1
    beq     pt_done                 /* odd ticks 137..207 -> 36 steps @ 200ms */
    sub     r1, r6, #137
    lsr     r1, r1, #1              /* step_idx = 0..35 */
    ldr     r0, [r4, #0x28]
    cmp     r1, #18                 /* 18 steps CW (+4), then 18 steps CCW (-4) */
    addlo   r0, r0, #4
    subhs   r0, r0, #4
    cmp     r0, #96
    subge   r0, r0, #96
    cmp     r0, #0
    addlt   r0, r0, #96
    str     r0, [r4, #0x28]
    orr     r0, r0, #0x40000000
    str     r0, [r5, #0x20]
    b       pt_wake_wheel
pt_p1_end:
    cmp     r6, #211
    bne     pt_p2_menu_dn
    mov     r0, #0
    str     r0, [r5, #0x20]         /* lift finger */
    mov     r0, #7                  /* EVT_STEP 2 = end static-list scroll */
    mov     r1, #2
    mov     r2, #0
    bl      log_event_fn
    b       pt_wake_wheel

    /* --- Phase 2: Menu back to Music -> scroll up to Cover Flow (item 0) -> Select -> fast spins --- */
pt_p2_menu_dn:
    cmp     r6, #216
    bne     pt_p2_menu_up
    mov     r0, #0x10               /* Menu down (bit 4) */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_p2_menu_up:
    cmp     r6, #218
    bne     pt_p2_up_t
    mov     r0, #0                  /* Menu up */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_p2_up_t:
    cmp     r6, #224
    bne     pt_p2_up_steps
    mov     r0, #48
    str     r0, [r4, #0x28]
    orr     r0, r0, #0x40000000
    str     r0, [r5, #0x20]
    b       pt_wake_wheel
pt_p2_up_steps:
    cmp     r6, #226
    blo     pt_done
    cmp     r6, #233
    bhi     pt_p2_up_lift
    ldr     r0, [r4, #0x28]         /* 8 steps CCW (-6) to guarantee top of Music (Cover Flow) */
    sub     r0, r0, #6
    cmp     r0, #0
    addlt   r0, r0, #96
    str     r0, [r4, #0x28]
    orr     r0, r0, #0x40000000
    str     r0, [r5, #0x20]
    b       pt_wake_wheel
pt_p2_up_lift:
    cmp     r6, #235
    bne     pt_p2_cf_dn
    mov     r0, #0
    str     r0, [r5, #0x20]
    b       pt_wake_wheel
pt_p2_cf_dn:
    cmp     r6, #240
    bne     pt_p2_cf_up
    mov     r0, #1                  /* Select down -> enter Cover Flow */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_p2_cf_up:
    cmp     r6, #242
    bne     pt_p2_spin_start
    mov     r0, #0                  /* Select up */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_p2_spin_start:
    cmp     r6, #260                /* 2.0s settle in Cover Flow (valid ARM imm: 0x104) */
    bne     pt_p2_spins
    mov     r0, #0
    str     r0, [r4, #0x28]
    mov     r0, #0x40000000
    str     r0, [r5, #0x20]
    mov     r0, #7                  /* EVT_STEP 3 = start Cover Flow fast spins */
    mov     r1, #3
    mov     r2, #0
    bl      log_event_fn
    b       pt_wake_wheel
pt_p2_spins:
    cmp     r6, #264
    blo     pt_done
    cmp     r6, #296                /* 33 fast spins @ 100ms (+12 per tick = rapid Cover Flow sweep) */
    bhi     pt_p2_spin_lift
    ldr     r0, [r4, #0x28]
    add     r0, r0, #12
    cmp     r0, #96
    subge   r0, r0, #96
    str     r0, [r4, #0x28]
    orr     r0, r0, #0x40000000
    str     r0, [r5, #0x20]
    b       pt_wake_wheel
pt_p2_spin_lift:
    cmp     r6, #300
    bne     pt_p2_end
    mov     r0, #0
    str     r0, [r5, #0x20]         /* lift finger, let ArtworkLoadTask drain 2.8s */
    b       pt_wake_wheel
pt_p2_end:
    cmp     r6, #328
    bne     pt_clean_m1_dn
    mov     r0, #7                  /* EVT_STEP 4 = end Cover Flow */
    mov     r1, #4
    mov     r2, #0
    bl      log_event_fn
    b       pt_done

    /* --- Cleanup: Menu x2 -> back to Main Menu (Music highlighted) --- */
pt_clean_m1_dn:
    cmp     r6, #332
    bne     pt_clean_m1_up
    mov     r0, #0x10               /* Menu down (Cover Flow -> Music) */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_clean_m1_up:
    cmp     r6, #336
    bne     pt_clean_m2_dn
    mov     r0, #0
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_clean_m2_dn:
    cmp     r6, #344
    bne     pt_clean_m2_up
    mov     r0, #0x10               /* Menu down (Music -> Main Menu) */
    str     r0, [r5, #0x1C]
    b       pt_wake_wheel
pt_clean_m2_up:
    cmp     r6, #348
    bne     pt_done
    mov     r0, #0
    str     r0, [r5, #0x1C]
    str     r0, [r4, #0x14]         /* script_state = 0 (done) */
    mov     r0, #7                  /* EVT_STEP 5 = back on Main Menu */
    mov     r1, #5
    mov     r2, #0
    bl      log_event_fn
    b       pt_wake_wheel
    /* __AB_SCRIPT_END__ */

pt_wake_wheel:
    mov     r0, #0
    strb    r0, [r5, #1]            /* ensure wheel handler runs (don't skip) */
    mov     r0, #5                  /* SEMA_5 = Click Wheel thread */
    ldr     ip, =0x0802CFA8         /* KS_signal(5) */
    blx     ip

pt_done:
    pop     {r0, r1, r2, r3, r4, r5, r6, pc}
.ltorg

/* === rd_ctrl_ab: out-of-line handler for CTRL_DEBUG actions 3 (ab=stock) & 4 (ab=snappy) === */
/* __AB_TOGGLE_BEGIN__ */
rd_ctrl_ab:
    cmp     r1, #4
    bhi     rd_ctrl_ret
    push    {r0, r1, r2, r3, r4, r5, lr}
    sub     r0, r1, #3              /* 3 -> 0 (stock), 4 -> 1 (snappy) */
    bl      ab_apply_mode
    pop     {r0, r1, r2, r3, r4, r5, lr}
    b       rd_ctrl_ret

/* === ab_apply_mode(r0 = 0 for stock, 1 for snappy) ===
 * Live-rewrites all 8 Snappy words in IRAM/DRAM atomically (IRQ+FIQ masked)
 * and executes ARM926EJ-S SMC cache sync (D-cache clean, WB drain, I-cache inv).
 * Updates header+0x34 (ab_mode) and wheel deadzone [0x089CA550+4] (6 vs 2). */
ab_apply_mode:
    push    {r1, r2, r3, r4, r5, r6, lr}
    mrs     r4, cpsr
    orr     r5, r4, #0xC0           /* mask IRQ + FIQ during SMC */
    msr     cpsr_c, r5

    adr     r1, ab_patch_table
ab_loop:
    ldr     r2, [r1], #4            /* target VA (0 = end) */
    cmp     r2, #0
    beq     ab_sync
    ldr     r3, [r1], #4            /* stock word */
    ldr     r6, [r1], #4            /* snappy word */
    cmp     r0, #0
    strne   r6, [r2]
    streq   r3, [r2]
    b       ab_loop

ab_sync:
    /* Also update live click-wheel deadzone [0x089CA550 + 4] when finger lifted */
    ldr     r2, =0x089CA550
    ldr     r3, [r2, #0x20]
    tst     r3, #0x40000000
    bne     ab_flush
    cmp     r0, #0
    moveq   r3, #6
    movne   r3, #2
    str     r3, [r2, #4]

ab_flush:
    /* Record active mode at debug header + 0x34 */
    ldr     r2, =0x0BF00000
    str     r0, [r2, #0x34]
    /* Clean entire D-cache (bounded 0x10000), drain write buffer, invalidate entire I-cache */
ab_dc:
    push    {r7, lr}
    bl      cave_dcache_clean_bounded
    pop     {r7, lr}
    mov     r5, #0
    mcr     p15, 0, r5, c7, c10, 4
    mcr     p15, 0, r5, c7, c5, 0

    msr     cpsr_c, r4              /* restore IRQ + FIQ */
    pop     {r1, r2, r3, r4, r5, r6, pc}
.ltorg

.balign 4
ab_patch_table:
    .word   0x22002D30, 0x12400001, 0xE3A00000  /* 1A: DVFS instant boost */
    .word   0x22002D94, 0xE3500003, 0xE3500001  /* 1B: DVFS floor cmp */
    .word   0x22002D98, 0x12800001, 0x32800001  /* 1B: DVFS floor step */
    .word   0x22002D9C, 0x03A00003, 0x23A00001  /* 1B: DVFS floor clamp */
    .word   0x08361DE0, 0x0000041A, 0x00000032  /* 2A: ATA spin-up wait */
    .word   0x082064C4, 0xE3A03032, 0xE3A03018  /* 3A: ArtworkLoadTask prio */
    .word   0x0805F620, 0x03A00006, 0x03A00002  /* 4A: Click Wheel deadzone */
    .word   0x080B2A78, 0x000F4240, 0x0003D090  /* 4C: Click Wheel velocity window */
    .word   0
/* __AB_TOGGLE_END__ */

/* Input controls use a single-entry mailbox. Publish the action last.
 * 5 = Menu x4, 6..10 = one button tap, 11 = wheel lift,
 * 16..111 = touch at absolute wheel angle 0..95. */
rd_ctrl_input:
    cmp     r1, #13
    blo     rd_input_check_idle
    cmp     r1, #16
    blo     rd_input_reject
    cmp     r1, #111
    bhi     rd_input_reject
rd_input_check_idle:
    ldr     r3, [r2, #0x14]
    cmp     r3, #0
    ldreq   r3, [r2, #0x38]
    cmpeq   r3, #0
    bne     rd_input_reject
    cmp     r1, #5
    cmpne   r1, #12
    moveq   r3, #8
    movne   r3, #2
    str     r3, [r2, #0x3C]
    str     r1, [r2, #0x38]
    add     r1, r2, #0x44          /* Dedicated input acknowledgement. */
    mov     r2, #4
    b       rd_send_iovec
rd_input_reject:
    /* A permanent zero word distinguishes rejection from queued input. */
    add     r1, r2, #0x40
    mov     r2, #4
    b       rd_send_iovec

pt_input:
    ldr     r1, [r4, #0x3C]
    cmp     r0, #12
    beq     pt_input_sel_hold
    cmp     r0, #11
    bhs     pt_input_wheel
    sub     r2, r0, #6
    mov     r0, #1
    cmp     r2, #0
    movlt   r0, #0x10               /* Action 5 is Menu x4. */
    movge   r0, r0, lsl r2
    tst     r1, #1
    movne   r0, #0                  /* Alternate press and release. */
    str     r0, [r5, #0x1C]
    /* Log button press (a0=1, a1=btn) and release (a0=2, a1=0) for 1us transition timing. */
    push    {r0, r1, r2, r3}
    cmp     r0, #0
    movne   r1, #1
    moveq   r1, #2
    mov     r2, r0
    mov     r0, #1
    bl      log_event_fn
    pop     {r0, r1, r2, r3}
    subs    r1, r1, #1
    b       pt_input_update
pt_input_wheel:
    cmp     r0, #11
    moveq   r0, #0
    subne   r0, r0, #16
    orrne   r0, r0, #0x40000000
    str     r0, [r5, #0x20]
    mov     r1, #0                  /* Wheel stays touched until explicitly lifted. */
pt_input_update:
    str     r1, [r4, #0x3C]
    cmp     r1, #0
    streq   r1, [r4, #0x38]
    b       pt_wake_wheel


/* Trace requests for the named screen resources. A resource request is
 * evidence that initialization reached the loader, not that it rendered. */
.org 0xEE0
/* __TELEM_SCR_RES_BEGIN__ */
screen_resource_hook:
    push    {r0, r1, r2, r3, r4, r5, ip, lr}
    mrs     r4, cpsr
    ldr     r0, =0x0DAD07B5        /* MediaLists_Songs_Screen */
    cmp     r1, r0
    ldrne   r0, =0x0DAD05B8        /* CoverFlow_Screen */
    cmpne   r1, r0
    ldrne   r0, =0x0DAD0B35        /* SettingsMenu_About_Screen */
    cmpne   r1, r0
    bne     screen_resource_resume
    mov     r0, #8                 /* EVT_SCREEN_RESOURCE */
    mov     r2, lr
    bl      log_event_fn
screen_resource_resume:
    msr     cpsr_f, r4
    pop     {r0, r1, r2, r3, r4, r5, ip, lr}
    push    {r0, r1, r2, r3, r4, r5, r6, r7, r8, lr}
    ldr     pc, =0x0813C504
.ltorg
/* __TELEM_SCR_RES_END__ */
__DEBUG_MONITOR_BODY__
/* === +0x1180: select-hold helper (action 12: 700 ms Select down -> release) === */
.org 0x1000
grouped_resource_veneer:
 ldr pc,[pc,#-4]
 .word 0xbf84d48
grouped_name_veneer:
 ldr pc,[pc,#-4]
 .word 0xbf84dfc
grouped_extra_0:
 ldr pc,[pc,#-4]
 .word 0xbf85240
grouped_extra_1:
 ldr pc,[pc,#-4]
 .word 0xbf852a0
grouped_extra_2:
 ldr pc,[pc,#-4]
 .word 0xbf852c8
grouped_extra_3:
 ldr pc,[pc,#-4]
 .word 0xbf852f0
.org 0x1180
pt_input_sel_hold:
    cmp     r1, #1
    movne   r0, #1
    moveq   r0, #0
    str     r0, [r5, #0x1C]
    subs    r1, r1, #1
    b       pt_input_update

/* === +0x11A0: Warm-reboot-surviving crash breadcrumbs -> 0x2203F800 + BootROM DFU fallback === */
.org 0x11A0
crash_abort_hook:
    push    {r0, r1, r2, r3, r4, lr}
    mov     r2, #1                  /* kind = 1 (ABORT 0x0802606C) */
    mov     r3, lr                  /* caller PC */
    mov     r4, sp
    bl      crash_record_fn
    b       __CRASH_RECOVERY_TARGET__

.org 0x11C4
crash_exc_undef:
    ldr     sp, =0x2203FF00         /* guaranteed-valid IRAM stack (never trust sp_und) */
    mov     r2, #2                  /* kind = 2 (UNDEF) */
    mov     r3, lr
    mrs     r4, spsr
    bl      crash_record_fn
    b       __CRASH_RECOVERY_TARGET__

.org 0x11EC
crash_exc_pabt:
    ldr     sp, =0x2203FF00         /* guaranteed-valid IRAM stack (never trust sp_abt) */
    mov     r2, #3                  /* kind = 3 (PABT) */
    mov     r3, lr
    mrs     r4, spsr
    bl      crash_record_fn
    b       __CRASH_RECOVERY_TARGET__

.org 0x1214
crash_exc_dabt:
    ldr     sp, =0x2203FF00         /* guaranteed-valid IRAM stack (never trust sp_abt) */
    mov     r2, #4                  /* kind = 4 (DABT) */
    mov     r3, lr
    mrs     r4, spsr
    bl      crash_record_fn
    b       __CRASH_RECOVERY_TARGET__

/* crash_record_fn(r0, r1, r2=kind, r3=pc_or_lr, r4=sp_or_spsr) -> writes 0x2203F800 + D-clean */
crash_record_fn:
    push    {r5, r6, r7, lr}
    ldr     r5, =0x2203F800
    ldr     r6, =0x48535243         /* 'CRSH' */
    str     r6, [r5, #0x00]
    str     r2, [r5, #0x04]         /* kind */
    str     r3, [r5, #0x08]         /* pc / lr */
    str     r4, [r5, #0x0C]         /* sp / spsr */
    str     r0, [r5, #0x10]         /* r0 */
    str     r1, [r5, #0x14]         /* r1 */
    /* Snapshot last logged debug event (ts_us, type) if ring is valid */
    ldr     r6, =0x0BF00000
    ldr     r7, [r6, #4]            /* write_idx */
    cmp     r7, #0
    beq     cr_no_evt
    cmp     r7, #4096
    bhi     cr_no_evt
    sub     r7, r7, #1
    add     r6, r6, #0x100
    add     r6, r6, r7, lsl #4
    ldr     r7, [r6, #0]            /* last ts_us */
    str     r7, [r5, #0x18]
    ldr     r7, [r6, #4]            /* last type */
    str     r7, [r5, #0x1C]
    b       cr_flush
cr_no_evt:
    mov     r7, #0
    str     r7, [r5, #0x18]
    str     r7, [r5, #0x1C]
cr_flush:
    /* Task 010 (3): both cr_flush timeout (cave_dcache_clean_bounded -> swrcon_reboot) and normal abort return
     * (crash_*_hook -> swrcon_reboot) enter ext_swrcon_reboot (0x0BF817D4), which disarms both WDT layers and
     * spins via ext_swrcon_guard without resetting whenever 'ABDB' magic is valid and flash_guard_active != 0. */
    bl      cave_dcache_clean_bounded
    mov     r7, #0
    mcr     p15, 0, r7, c7, c10, 4
    pop     {r5, r6, r7, pc}

/* Common hardware SoC reset: branch to ext_swrcon_reboot (0x0BF817D4) in base EXT_PAYLOAD_ASM */
swrcon_reboot:
    ldr     pc, [pc, #-4]
    .word   0x0BF817D4              /* ext_swrcon_reboot (hw_wdt_disarm + SWRCON=0xAA5 + WDTCON=0x100000) */
__DEBUG_MONITOR_HANG_CHK__
.ltorg

.org 0x12E8
tramp_aa_build_artists:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CE8              /* aa_build_artists_hook */
tramp_cf_calc_window:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CEC              /* cf_calc_window_hook */

.org 0x12F8
tramp_xfade_open:
    ldr     pc, [pc, #-4]
    .word   0x0BF813B0              /* xfade_open_hook */
tramp_xfade_pcm:
    ldr     pc, [pc, #-4]
    .word   0x0BF813D0              /* xfade_pcm_hook */
tramp_xfade_toggle:
    ldr     pc, [pc, #-4]
    .word   0x0BF81420              /* xfade_toggle_hook */

/* === +0x12C0: Segregated size-binned skip-table heap allocator (ON by default) ===
 * Maintains 32 power-of-2 finger pointers at 0x0BF5B200..0x0BF5B27F into Apple's exact
 * ascending size-sorted doubly-linked free list ([main_heap + 0xD0]).
 * Preserves 100% stock best-fit allocation choices & fragmentation; O(1) toggleable.
 * State [0x0BF000A0]: 0=OFF, 1=ON, 2=auto-rebuild on first main_heap malloc. */
.org 0x1320
/* Hook @ 0x08191F6C (malloc search): r5=heap, r1=req_size, r0=0 */
heap_malloc_hook:
    ldr     r3, =0x0BF000A0
    ldr     r3, [r3]
    cmp     r3, #1
    blo     hm_stock                /* 0 -> OFF (stock) */
    bhi     hm_auto_init            /* 2 -> auto-rebuild on first main_heap malloc */
    ldr     r2, =0x089CA638
    ldr     r2, [r2]
    cmp     r5, r2
    bne     hm_stock
hm_lookup:
    clz     r3, r1
    rsb     r3, r3, #31             /* b = 31 - clz(req_size) */
    ldr     r0, =0x0BF5B200
hm_scan:
    ldr     r2, [r0, r3, lsl #2]
    cmp     r2, #0
    bne     hm_found
    add     r3, r3, #1
    cmp     r3, #32
    blo     hm_scan
    mov     r0, #0
    ldr     pc, =0x08192084         /* no block fits -> return NULL */
hm_found:
    mov     r0, #0
    ldr     pc, =0x08191F74         /* enter stock search loop at finger[k]! */
hm_stock:
    add     r2, r5, #0xD0           /* orig @ 0x08191F6C */
    ldr     pc, =0x08191F88

/* Shared O(1) finger-table unlink update: r0=heap, r2=node (header [r2] intact, [r2,#4]=next) */
heap_unlink_fn:
    push    {r1, r3, r4, r5, lr}
    ldr     r3, =0x0BF000A0
    ldr     r3, [r3]
    cmp     r3, #1
    bne     hu_done
    ldr     r3, =0x089CA638
    ldr     r3, [r3]
    cmp     r0, r3
    bne     hu_done
    ldr     r3, [r2]
    bic     r3, r3, #0xC0000003
    clz     r4, r3
    rsb     r4, r4, #31             /* b = bucket(node->size) */
    ldr     r5, =0x0BF5B200
    ldr     r1, [r5, r4, lsl #2]
    cmp     r1, r2
    bne     hu_done                 /* node was not the bucket head */
    ldr     r1, [r2, #4]            /* next */
    cmp     r1, #0
    beq     hu_clear
    ldr     r3, [r1]
    bic     r3, r3, #0xC0000003
    clz     r3, r3
    rsb     r3, r3, #31
    cmp     r3, r4
    streq   r1, [r5, r4, lsl #2]    /* next is in same bucket -> new bucket head */
    beq     hu_done
hu_clear:
    mov     r1, #0
    str     r1, [r5, r4, lsl #2]
hu_done:
    pop     {r1, r3, r4, r5, pc}

/* Site U1 @ 0x08191FCC (malloc unlink): r5=heap, r2=node */
.org 0x1400
heap_unlink1_hook:
    push    {r0, lr}
    mov     r0, r5
    bl      heap_unlink_fn
    pop     {r0, lr}
    ldr     r0, [r2, #8]            /* orig @ 0x08191FCC */
    bx      lr

/* Site U2 @ 0x0819248C (free coalesce-next unlink): r0=heap, r2=node */
.org 0x1418
heap_unlink2_hook:
    push    {lr}
    bl      heap_unlink_fn
    pop     {lr}
    ldr     r3, [r2, #4]            /* orig @ 0x0819248C */
    bx      lr

/* Site U3 @ 0x081924F4 (free coalesce-prev unlink, before [r2] modified!): r0=heap, r2=node */
.org 0x142C
heap_unlink3_hook:
    push    {lr}
    bl      heap_unlink_fn
    pop     {lr}
    ldr     r1, [r1]                /* orig @ 0x081924F4 */
    bx      lr

/* Site U4 @ 0x08192288 (realloc in-place grow unlink): r6=heap, r0=node */
.org 0x1440
heap_unlink4_hook:
    push    {r0, r2, lr}
    mov     r2, r0
    mov     r0, r6
    bl      heap_unlink_fn
    pop     {r0, r2, lr}
    ldr     r1, [r0, #8]            /* orig @ 0x08192288 */
    bx      lr

/* Hook @ 0x08192558 (free sorted insert): r0=heap, r1=node ([r1] has final coalesced size) */
.org 0x1460
heap_insert_hook:
    ldr     r3, =0x0BF000A0
    ldr     r3, [r3]
    cmp     r3, #1
    bne     hi_stock
    ldr     r3, =0x089CA638
    ldr     r3, [r3]
    cmp     r0, r3
    bne     hi_stock

    push    {r4, r5, r6}
    ldr     r3, [r1]
    bic     ip, r3, #0xC0000003     /* ip = node_size */
    clz     r4, ip
    rsb     r4, r4, #31             /* r4 = b = bucket(node_size) */
    ldr     r5, =0x0BF5B200
    ldr     r2, [r5, r4, lsl #2]    /* r2 = finger[b] */
    cmp     r2, #0
    beq     hi_empty_bucket

    /* Bucket b is non-empty: check if node_size <= finger[b]->size (new bucket head!) */
    ldr     r3, [r2]
    bic     r3, r3, #0xC0000003
    cmp     r3, ip
    bhs     hi_new_head
    /* Walk within bucket b (starting from finger[b]) until r2->size >= ip or end of list */
hi_walk:
    ldr     r6, [r2, #4]            /* next */
    cmp     r6, #0
    beq     hi_append_tail          /* r2 is last node in entire list */
    mov     r2, r6
    ldr     r3, [r2]
    bic     r3, r3, #0xC0000003
    cmp     r3, ip
    blo     hi_walk
    /* Insert r1 BEFORE r2 */
    b       hi_insert_before

hi_new_head:
    str     r1, [r5, r4, lsl #2]    /* finger[b] = r1 */
    b       hi_insert_before

hi_empty_bucket:
    str     r1, [r5, r4, lsl #2]    /* finger[b] = r1 */
    /* Find first non-NULL finger[k] for k = b+1 .. 31 -> insert directly BEFORE it in O(1)! */
    add     r6, r4, #1
hi_scan_hi:
    cmp     r6, #32
    bhs     hi_is_largest
    ldr     r2, [r5, r6, lsl #2]
    cmp     r2, #0
    bne     hi_insert_before
    add     r6, r6, #1
    b       hi_scan_hi

hi_is_largest:
    /* r1 is larger than all existing blocks: find last non-NULL finger[k] for k = b-1 .. 0 */
    sub     r6, r4, #1
hi_scan_lo:
    cmp     r6, #0
    blt     hi_list_empty
    ldr     r2, [r5, r6, lsl #2]
    cmp     r2, #0
    bne     hi_walk_tail
    sub     r6, r6, #1
    b       hi_scan_lo

hi_walk_tail:
    ldr     r3, [r2, #4]
    cmp     r3, #0
    movne   r2, r3
    bne     hi_walk_tail
    b       hi_append_tail

hi_list_empty:
    add     r2, r0, #0xD0           /* append right after sentinel [r0 + 0xD0] */
hi_append_tail:
    /* Append r1 after r2 (r2->next == 0) */
    mov     r3, #0
    str     r3, [r1, #4]            /* r1->next = 0 */
    str     r1, [r2, #4]            /* r2->next = r1 */
    str     r2, [r1, #8]            /* r1->prev = r2 */
    pop     {r4, r5, r6}
    ldr     pc, =0x081925E8

hi_insert_before:
    /* Insert r1 immediately before r2 (r2 != 0, r2->prev != 0 because sentinel is head) */
    str     r2, [r1, #4]            /* r1->next = r2 */
    ldr     r3, [r2, #8]            /* r3 = r2->prev */
    str     r3, [r1, #8]            /* r1->prev = r3 */
    cmp     r3, #0
    strne   r1, [r3, #4]            /* r3->next = r1 */
    str     r1, [r2, #8]            /* r2->prev = r1 */
    pop     {r4, r5, r6}
    ldr     pc, =0x081925E8

hi_stock:
    adds    r2, r0, #0xD0           /* orig @ 0x08192558 */
    ldr     pc, =0x0819255C

/* === +0x1480: heap_bins_rebuild() — callable via MON_CALL to populate finger[0..31] & enable ===
 * Returns total free-block count in r0 (and writes [0x0BF5B280]=count, [0x0BF5B284]=max_block). */
.org 0x1580
heap_bins_rebuild:
    push    {r1, r2, r3, r4, r5, r6, r7, lr}
    mrs     r7, cpsr
    orr     r1, r7, #0xC0           /* mask IRQ + FIQ while scanning/enabling */
    msr     cpsr_c, r1

    ldr     r4, =0x0BF5B200
    mov     r1, #0
    mov     r2, #32
hbr_zero:
    str     r1, [r4], #4
    subs    r2, r2, #1
    bne     hbr_zero

    ldr     r4, =0x0BF5B200
    ldr     r0, =0x089CA638
    ldr     r0, [r0]                /* main_heap */
    ldr     r2, [r0, #0xD4]         /* first free block */
    mov     r5, #0                  /* count */
    mov     r6, #0                  /* max_size */
hbr_loop:
    cmp     r2, #0
    beq     hbr_done
    add     r5, r5, #1
    ldr     r3, [r2]
    bic     r3, r3, #0xC0000003
    cmp     r3, r6
    movhi   r6, r3
    clz     r1, r3
    rsb     r1, r1, #31
    ldr     r3, [r4, r1, lsl #2]
    cmp     r3, #0
    streq   r2, [r4, r1, lsl #2]    /* record FIRST node in each bucket */
    ldr     r2, [r2, #4]
    b       hbr_loop

hbr_done:
    str     r5, [r4, #0x80]         /* [0x0BF5B280] = free_block_count */
    str     r6, [r4, #0x84]         /* [0x0BF5B284] = max_free_block */
    ldr     r1, =0x0BF000A0
    mov     r2, #1
    str     r2, [r1]                /* enable size-binned skip table! */
    msr     cpsr_c, r7              /* restore IRQ + FIQ */
    /* Log EVT_HEAP_HEALTH (11, count, max_block) */
    mov     r0, #11
    mov     r1, r5
    mov     r2, r6
    bl      log_event_fn
    mov     r0, r5                  /* return free_block_count */
    pop     {r1, r2, r3, r4, r5, r6, r7, pc}
.ltorg

/* === +0x1650: Dynamic 5A / Always-60 UI frame-pacing hook (display-off guarded via [0x089CA5E8]) === */
.org 0x1650
ui_frame_timer_hook:
    push    {r1, r2, r3, r4}
    ldr     r4, =0x0BF00000
    /* Post-boot UI-hang watchdog heartbeat: mark UI thread alive */
    mov     r1, #1
    str     r1, [r4, #0xB8]
    /* Only touch 30/60 fps UI animation timers ([r0, #4] <= 34 ms); never clobber slow timers! */
    ldr     r2, [r0, #4]
    cmp     r2, #34
    bhi     u5a_orig
    ldr     r1, [r4, #0xA4]         /* cfg_ms (14=60fps, 33=stock) */
    cmp     r1, #33
    movhs   r1, #33
    bhs     u5a_use                 /* 30 fps mode -> restore stock 33 ms */
    /* Never speed up timers when display is off/asleep ([0x089CA5E8] != 0) */
    ldr     r2, =0x089CA5E8
    ldr     r2, [r2]
    cmp     r2, #0
    movne   r1, #33
    bne     u5a_use
    /* If Always-60 option ([0x0BF000B4] != 0) is enabled, stay at cfg_ms (14 ms) */
    ldr     r2, [r4, #0xB4]
    cmp     r2, #0
    bne     u5a_use
    /* Dynamic 5A (default): 14 ms for 700 ms after wheel movement, stock 33 ms idle */
    ldr     r2, =0x3C7000B4         /* S5L8702 Timer E 1 MHz up-counter (TECNT) */
    ldr     r2, [r2]                /* now_us */
    ldr     r3, =0x089CA550
    ldr     r3, [r3, #0x20]         /* wheel */
    ldr     ip, [r4, #0xAC]         /* last_wheel */
    cmp     r3, ip
    beq     u5a_check
    str     r3, [r4, #0xAC]
    str     r2, [r4, #0xA8]         /* last_input_us = now_us */
u5a_check:
    ldr     r3, [r4, #0xA8]
    sub     r2, r2, r3              /* elapsed_us */
    ldr     r3, =700000             /* 700 ms burst window */
    cmp     r2, r3
    movhs   r1, #33                 /* idle -> restore stock 33 ms */
u5a_use:
    str     r1, [r0, #4]
u5a_orig:
    pop     {r1, r2, r3, r4}
    ldr     pc, =0x08121074
.ltorg

/* === +0x16F8: TBitmapShowcaseView::OnTick 28 ms stock-rate gate (prevents Ken Burns lurch/speedup) === */
.org 0x16F8
pan_tick_gate_hook:
    push    {r1, r2, r3}
    ldr     r1, =0x3C7000B4         /* S5L8702 Timer E 1 MHz up-counter (TECNT) */
    ldr     r1, [r1]                /* now_us */
    ldr     r2, =0x0BF000B0         /* last_pan_us */
    ldr     r3, [r2]
    sub     r3, r1, r3
    ldr     ip, =28000              /* 28 ms -> passes every stock 33 ms tick, halves 14 ms scroll ticks */
    cmp     r3, ip
    pop     {r1, r2, r3}
    bxlo    lr                      /* skip tick if < 28 ms */
    push    {r1, r2}
    ldr     r1, =0x3C7000B4
    ldr     r1, [r1]
    ldr     r2, =0x0BF000B0
    str     r1, [r2]
    pop     {r1, r2}
    push    {r4, lr}                /* orig @ 0x081D0C58 */
    ldr     pc, =0x081D0C5C
.ltorg

/* === +0x1750: Hold-Select (0.5 s) Pop-Up Menu: Like/Unlike first, Browse Artist before Album, Start Radio / hide Genius === */
.org 0x1750
ctx_add_item_hook:
    ldr     ip, =0x0DAD00E3         /* ContextualMenu_StartGenius_String -> Start Radio */
    cmp     r1, ip
    bne     cai_push
__CTX_GENIUS_GATE__
cai_push:
    push    {r0, r4, r5, r6, r7, lr}
    mov     r4, r0
    mov     r5, r1
    bl      cai_orig_wrap
    ldr     ip, =0x0DAD00E9         /* Cancel = last item -> reorder vector in-place */
    cmp     r5, ip
    bne     cai_done
    ldr     r6, [r4, #0]            /* begin */
    ldr     r7, [r4, #4]            /* end */
    ldr     r1, =0x0DAD00E7         /* 1. Like / Unlike */
    bl      cai_move_front
    ldr     r1, =0x0DAD00E4         /* 2. Browse Artist */
    bl      cai_move_front
    ldr     r1, =0x0DAD00E5         /* 3. Browse Album */
    bl      cai_move_front
    ldr     r1, =0x0DAD00E3         /* 4. Start Radio (if visible) */
    bl      cai_move_front
cai_done:
    pop     {r0, r4, r5, r6, r7, pc}

cai_orig_wrap:
    push    {r1, r2, r3, lr}
    ldr     pc, =0x08161BD0

cai_move_front:
    mov     r0, r6
cmf_scan:
    cmp     r0, r7
    bhs     cmf_ret
    ldr     r2, [r0]
    cmp     r2, r1
    beq     cmf_found
    add     r0, r0, #12
    b       cmf_scan
cmf_found:
    cmp     r0, r6
    beq     cmf_adv
    ldmia   r6, {r2, r3, ip}
    push    {r2, r3, ip}
    ldmia   r0, {r2, r3, ip}
    stmia   r6, {r2, r3, ip}
    pop     {r2, r3, ip}
    stmia   r0, {r2, r3, ip}
cmf_adv:
    add     r6, r6, #12
cmf_ret:
    bx      lr
.ltorg

.org 0x1828
tramp_switch_layout:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CE4              /* ui_switch_layout_hook */

/* === +0x1830: Trampolines into 512 KB high-DRAM patch home (0x0BF80000..0x0BFFFFFF) === */
.org 0x1830
tramp_res_lookup:
    ldr     pc, [pc, #-4]
    .word   0x0BF80200              /* res_lookup_hook_v4 */
tramp_np_like:
    ldr     pc, [pc, #-4]
    .word   0x0BF80400              /* np_toggle_like_hook_v3 */
tramp_songlist_ctx:
    ldr     pc, [pc, #-4]
    .word   0x0BF80500              /* songlist_ctx_capture_hook */
tramp_list_like:
    ldr     pc, [pc, #-4]
    .word   0x0BF80580              /* list_toggle_like_hook */
tramp_prefs_get:
    ldr     pc, [pc, #-4]
    .word   0x0BF80680              /* prefs_get_bool_hook */
tramp_prefs_set_main:
    ldr     pc, [pc, #-4]
    .word   0x0BF806B8              /* prefs_set_main_hook */
tramp_prefs_set_music:
    ldr     pc, [pc, #-4]
    .word   0x0BF806D8              /* prefs_set_music_hook */
tramp_push_screen:
    ldr     pc, [pc, #-4]
    .word   0x0BF80700              /* push_screen_hook */
tramp_dbquery_filter:
    ldr     pc, [pc, #-4]
    .word   0x0BF80880              /* dbquery_filter_hook */
tramp_main_menu_ctrl:
    ldr     pc, [pc, #-4]
    .word   0x0BF80900              /* main_menu_ctrl_cap_hook */
tramp_hide_genius_vis:
    ldr     pc, [pc, #-4]
    .word   0x0BF81380              /* hide_genius_vis_hook */

/* One-shot auto-rebuild for size-binned heap once UI is live (frame_seq >= 2, state 2 -> 1) */
hm_auto_init:
    ldr     r2, =0x0BF00008         /* frame_seq (incremented by lcd_frame_hook) */
    ldr     r2, [r2]
    cmp     r2, #2
    blo     hm_stock                /* stay stock during early boot / Apple logo */
    ldr     r2, =0x089CA638
    ldr     r2, [r2]
    cmp     r2, #0
    beq     hm_stock
    cmp     r5, r2
    bne     hm_stock
    push    {lr}
    bl      heap_bins_rebuild
    pop     {lr}
    b       hm_lookup
.ltorg

/* boot_wdt_check trampoline -> ext_boot_wdt_check (0x0BF815F8) in base EXT_PAYLOAD_ASM */
boot_wdt_check:
    ldr     pc, [pc, #-4]
    .word   0x0BF81638              /* ext_boot_wdt_check (strict UI-heartbeat feed + Disk/Sleep disarm) */
__DEBUG_MONITOR_HANG_MODE__

/* Stock/bisect UI-thread heartbeat-only hook (zero timer modification; omitted on --nor-release which uses ui_frame_timer_hook) */
.org 0x18F4
__UI_HEARTBEAT_ONLY_HOOK__

/* Direct FIQ handler (0x0802DD70) -> Layer 1 Hardware Timer H Watchdog (kind=7 HW_WDT_FIQ)
 * Supports Step (a) non-reset silicon proof mode when [0x0BF000CC] != 0, with hard 5-fire storm guard. */
.org 0x191C
crash_exc_fiq:
    ldr     sp, =0x2203FF00         /* guaranteed-valid IRAM stack (never trust sp_fiq) */
__FIQ_TEST_BRANCH__
    /* H can expire on the stock IRQ route when another timer owns VIC7.
     * Its dispatcher supplies the saved exception frame in r0, not FIQ LR.
     * Record before disarm so caller-scratch clobbers cannot corrupt it. */
    mrs     r4, cpsr
    tst     r4, #2                  /* FIQ=0x11; stock IRQ dispatcher SVC=0x13 */
    subeq   r3, lr, #4
    mrseq   r4, spsr
    ldrne   r3, [r0, #60]           /* native IRQ frame saved PC */
    ldrne   r4, [r0]                /* native IRQ frame saved CPSR */
    mov     r2, #7                  /* kind = 7 (HW_WDT_FIQ or IRQ expiry) */
    bl      crash_record_fn
    ldr     ip, =0x0BF815FC         /* hw_wdt_disarm (both layers) */
    blx     ip
    b       __CRASH_RECOVERY_TARGET__
.ltorg

.org 0x1960
tramp_loud_sc:
    ldr     pc, [pc, #-4]
    .word   0x0BF80F40              /* loud_sc_hook */
__RADIO_TRAMPS__

.org 0x1980
tramp_pkey_bit:
    ldr     pc, [pc, #-4]
    .word   0x0BF80C40              /* ext_pkey_bit_hook */
tramp_pkey_word:
    ldr     pc, [pc, #-4]
    .word   0x0BF80CC0              /* ext_pkey_word_hook */
tramp_music_compact:
    ldr     pc, [pc, #-4]
    .word   0x0BF80D20              /* music_menu_compact_hook */
tramp_music_hide_comp:
    ldr     pc, [pc, #-4]
    .word   0x0BF80D80              /* music_menu_hide_comp_hook */

/* === +0x19A0: prefs_dirty_hook (0x08053794): stash prefs_buf for REBT flush (no flush on toggle) === */
.org 0x19A0
prefs_dirty_hook:
    ldr     r1, =0x0BF000C0
    str     r0, [r1]
    mov     r1, #1                  /* Original instruction @ 0x08053794 */
    strb    r1, [r0, #0xB90]
    bx      lr
.ltorg

.org 0x19B8
/* 0x083E89B8: cave_dcache_clean_bounded — bounded ARM926 c7,c10,3 clean (0x10000 >= 128x 512 lines) -> swrcon_reboot */
cave_dcache_clean_bounded:
    mov     r7, #0x10000
cdcb_loop:
    mrc     p15, 0, r15, c7, c10, 3
    bxeq    lr
    subs    r7, r7, #1
    bne     cdcb_loop
    b       swrcon_reboot

/* Pad cave code to exact 0x19D0 boundary expected by cached repacked Bds.stripped (IRAM_STAGE_ADDR+0x19D0) */
.org 0x19D0
"""

# Extended patch code staged at EXT_IRAM_STAGE_ADDR (0x2202B000) and copied by Bds to EXT_DRAM_VA (0x0BF80000)
# Layout (512 KB RWX high DRAM, provably excluded from RetailOS heap by HEAP_LIMIT_VA):
#   0x0BF80000..0x0BF800FF : Runtime state:
#       0x0BF800E0 = g_main_menu_ctrl (TMainMenuController*)
#       0x0BF800E8 = g_filter_liked (1 while opening Liked / Shuffle Liked)
#       0x0BF800EC = g_liked_query_ptr (DBQuery* for active Music > Liked list)
#       0x0BF800F0 = g_ctx_rating (init 0xFFFFFFFF)
#       0x0BF800F4 = last_list_toggled (diag, init 0xFFFFFFFF)
#   0x0BF80100             : get_np_rating()
#   0x0BF80200             : res_lookup_hook_v4 (Like/Unlike, Shuffle Liked, Liked, 60 fps: Dynamic/Always 60)
#   0x0BF80300             : np_toggle_like_hook_v3 (toggles 0<->100 + instant 5-star redraw)
#   0x0BF80400             : songlist_ctx_capture_hook (stashes highlighted song rating)
#   0x0BF80480             : list_toggle_like_hook (toggles highlighted song 0<->100)
#   0x0BF80580             : prefs_get_bool_hook / prefs_set_main_hook / prefs_set_music_hook (invert 0x8248 Liked default On)
#   0x0BF80600             : push_screen_hook (ShufL_Screen, Liked_Screen, SettingsMenus_Radio -> 60 fps toggle)
#   0x0BF80700             : dbquery_filter_hook (rating == 100 filter for Liked / Shuffle Liked)
#   0x0BF80780             : main_menu_ctrl_cap_hook (captures TMainMenuController* & clears g_liked_query_ptr)
EXT_PAYLOAD_ASM = r"""
.syntax unified
.arm
.text
.global _start
_start:
.org 0x000
    .space  0x100, 0

.org 0x100
/* 0x0BF80100: get_np_rating() -> r0 = 0..100 */
get_np_rating:
    push    {r4, lr}
    sub     sp, sp, #64
    add     r0, sp, #40
    ldr     ip, =0x0824DE70         /* TrackRef::Init */
    blx     ip
    ldr     ip, =0x0824E6BC         /* GetNowPlayingPlayer */
    blx     ip
    cmp     r0, #0
    moveq   r4, #0
    beq     gnr_done
    ldr     r1, [r0]
    ldr     r2, [r1, #0xE4]         /* GetCurrentTrackRef */
    add     r1, sp, #40
    blx     r2
    mov     r0, sp
    add     r1, sp, #40
    mov     r2, #0
    ldr     ip, =0x082654F8         /* TrackObj::Open */
    blx     ip
    ldr     r0, [sp, #8]            /* obj.record */
    cmp     r0, #0
    moveq   r4, #0
    ldrbne  r4, [r0, #0x7E]         /* rating 0..100 */
    mov     r0, sp
    ldr     ip, =0x0826553C         /* TrackObj::Close */
    blx     ip
gnr_done:
    mov     r0, r4
    add     sp, sp, #64
    pop     {r4, pc}
.ltorg

.org 0x1A0
rd_addr_guard_high:
    sub     r3, r1, #0x08000000
    cmp     r3, #0x04000000
    bhs     rd_ag_iram
    add     r3, r3, r2
    cmp     r3, #0x04000000
    bxls    lr
rd_ag_iram:
    sub     r3, r1, #0x22000000
    cmp     r3, #0x00040000
    bhs     rd_ag_bad
    add     r3, r3, r2
    cmp     r3, #0x00040000
    bxls    lr
rd_ag_bad:
    mov     r0, #2                  /* SCSI CHECK CONDITION (0x02), ZERO DMA! */
    str     r0, [sp, #8]
    ldr     pc, =0x080EDCB4
.ltorg

.org 0x200
/* 0x0BF80200: res_lookup_hook_v4 ('Str ' only!) */
res_lookup_hook_v4:
    ldr     ip, =0x53747220         /* 'Str ' only */
    cmp     r1, ip
    bne     rlh4_orig
    ldr     ip, =0x0DAD00E7         /* ContextualMenu_AddToOTG_String -> Like / Unlike */
    cmp     r2, ip
    beq     rlh4_like_unlike
    __RES_LOOKUP_LIKED_IDS__
    b       rlh4_orig
rlh4_like_unlike:
    push    {r1, r2, r3, r4, lr}
    ldr     r4, =0x0BF800F0
    ldr     r0, [r4]
    cmn     r0, #1
    beq     rlh4_use_np
    b       rlh4_cmp                /* keep g_ctx_rating valid across pop-up redraws; NP clears it in show_ctx_menu_guard */
rlh4_use_np:
    bl      get_np_rating
rlh4_cmp:
    cmp     r0, #100
    adrhs   r0, rlh4_unlike
    adrlo   r0, rlh4_like
    pop     {r1, r2, r3, r4, pc}
rlh4_orig:
    push    {r3, r4, r5, r6, r7, lr}
    ldr     pc, =0x08267298
rlh4_like:
    .asciz  "Like"
.balign 4
rlh4_unlike:
    .asciz  "Unlike"
.balign 4
rlh4_shuf_liked:
    .asciz  "Shuffle Liked"
.balign 4
rlh4_liked:
    .asciz  "Liked"
.balign 4
rlh4_fps_dyn:
    .asciz  "60 fps: Dynamic"
.balign 4
rlh4_fps_always:
    .asciz  "60 fps: Always 60"
.balign 4
rlh4_start_radio:
    .asciz  "Start Radio"
.balign 4
rlh4_start_radio_fn:
    adr     r0, rlh4_start_radio
    bx      lr
rlh4_recent_added:
    .asciz  "Recently Added"
.balign 4
rlh4_recent_added_fn:
    adr     r0, rlh4_recent_added
    bx      lr
.ltorg

.org 0x400
/* 0x0BF80400: np_toggle_like_hook_v3 (replaces 0x082123D4, with instant 5-star redraw!) */
np_toggle_like_hook_v3:
    push    {r4, r5, r6, lr}
    mov     r6, r0                  /* save TNowPlayingController* */
    sub     sp, sp, #64
    add     r0, sp, #40
    ldr     ip, =0x0824DE70         /* TrackRef::Init */
    blx     ip
    ldr     ip, =0x0824E6BC         /* GetNowPlayingPlayer */
    blx     ip
    cmp     r0, #0
    beq     ntl3_done
    mov     r4, r0
    ldr     r1, [r4]
    ldr     r2, [r1, #0xE4]         /* GetCurrentTrackRef */
    add     r1, sp, #40
    mov     r0, r4
    blx     r2
    mov     r0, sp
    add     r1, sp, #40
    mov     r2, #0
    ldr     ip, =0x082654F8         /* TrackObj::Open */
    blx     ip
    ldr     r0, [sp, #8]            /* obj.record */
    cmp     r0, #0
    beq     ntl3_close
    ldrb    r1, [r0, #0x7E]         /* current rating 0..100 */
    cmp     r1, #100
    movhs   r5, #0
    movlo   r5, #100
    mov     r0, sp
    mov     r1, r5
    ldr     ip, =0x082653E0         /* TrackObj::SetRating (persists to DB!) */
    blx     ip
ntl3_close:
    mov     r0, sp
    ldr     ip, =0x0826553C         /* TrackObj::Close */
    blx     ip
    /* Notify TNowPlayingController so 5 stars redraw immediately */
    cmp     r6, #0
    beq     ntl3_done
    ldr     r0, [r6]
    ldr     r3, [r0, #0x58]         /* SendNotification(this, 'Cntl', 0x7F12) */
    ldr     r1, =0x436E746C
    ldr     r2, =0x00007F12
    mov     r0, r6
    blx     r3
ntl3_done:
    mov     r0, #1
    add     sp, sp, #64
    pop     {r4, r5, r6, pc}
.ltorg

.org 0x500
/* 0x0BF80500: songlist_ctx_capture_hook (hooked at 0x0829969C TrackObj::IsPodcast, orig: push {r4, lr})
 * Captures rating for ALL 3 song-list contextual menu builders (0x0822E608, 0x0821807C, 0x0821BCFC). */
songlist_ctx_capture_hook:
    push    {r1, r2}
    ldr     r2, =0x0822E608         /* Songs / Liked / Playlists */
    cmp     lr, r2
    beq     scc_cap
    ldr     r2, =0x0821807C         /* Albums -> tracks / Artists -> songs / Recently Added -> tracks */
    cmp     lr, r2
    beq     scc_cap
    ldr     r2, =0x0821BCFC         /* Song list 2 */
    cmp     lr, r2
    bne     scc_ret
scc_cap:
    ldr     r1, [r0, #8]            /* TrackObj.record */
    sub     r2, r1, #0x08000000
    cmp     r2, #0x04000000
    bhs     scc_ret
    ldrb    r1, [r1, #0x7E]         /* rating 0..100 */
    ldr     r2, =0x0BF800F0
    str     r1, [r2]                /* g_ctx_rating */
scc_ret:
    pop     {r1, r2}
    push    {r4, lr}                /* original instr @ 0x0829969C */
    ldr     pc, =0x082996A0
.ltorg

.org 0x580
/* 0x0BF80580: list_toggle_like_hook (replaces 0x0820E500: List::HandleAddToOTGAtIndex) */
list_toggle_like_hook:
    push    {r4, r5, r6, r7, lr}
    sub     sp, sp, #48             /* [sp+0..15]=ds_wrap, [sp+16..47]=TrackObj */
    mov     r6, r0                  /* list_ctrl */
    mov     r5, r1                  /* data_idx */
    cmn     r5, #1
    bne     ltl_have_idx
    ldr     ip, =0x0817D524         /* GetAppUI */
    blx     ip
    ldr     r1, [r0]
    ldr     r1, [r1, #0x168]        /* GetFocusIndex */
    blx     r1
    mov     r5, r0
ltl_have_idx:
    cmn     r5, #1
    beq     ltl_done
    mov     r0, sp
    mov     r1, r6
    ldr     ip, =0x0820DF2C         /* GetDataSourceWrapper(&ds_wrap, list_ctrl) */
    blx     ip
    mov     r0, sp
    ldr     ip, =0x083CB174         /* deref ds_wrap -> DataSource* */
    blx     ip
    cmp     r0, #0
    beq     ltl_cleanup_ds
    mov     r1, r0                  /* r1 = DataSource* */
    ldr     r0, [r1]                /* vtable */
    ldr     r3, [r0, #0x22C]        /* DataSource::GetTrackObj(&track_obj, ds, idx) */
    add     r0, sp, #16
    mov     r2, r5
    blx     r3
    ldr     r0, [sp, #24]           /* track_obj.record */
    cmp     r0, #0
    beq     ltl_close_track
    ldrb    r1, [r0, #0x7E]
    cmp     r1, #100
    movhs   r7, #0
    movlo   r7, #100
    add     r0, sp, #16
    mov     r1, r7
    ldr     ip, =0x082653E0         /* TrackObj::SetRating */
    blx     ip
    ldr     r2, =0x0BF800F4
    str     r7, [r2]                /* last toggled rating (diag) */
ltl_close_track:
    add     r0, sp, #16
    ldr     ip, =0x0826553C         /* TrackObj::Close */
    blx     ip
ltl_cleanup_ds:
    mov     r0, sp
    ldr     ip, =0x08391EC0         /* destroy ds_wrap */
    blx     ip
ltl_done:
    mov     r0, #1
    add     sp, sp, #48
    pop     {r4, r5, r6, r7, pc}
.ltorg

.org 0x680
/* 0x0BF80680: prefs_get_bool_hook (inverts 0x8248 Liked -> default On; optionally 0x8241 Genius Mixes -> default Off) */
prefs_get_bool_hook:
    ldr     ip, =0x00008248
    cmp     r1, ip
__GENIUS_PREFS_INV__
    bne     pgb_orig
    push    {lr}
    bl      pgb_call_orig
    eor     r0, r0, #1
    pop     {pc}
pgb_call_orig:
pgb_orig:
    push    {r4, r5, r6, lr}
    ldr     pc, =0x08167848
.ltorg

.org 0x6B8
/* 0x0BF806B8: prefs_set_main_hook (0x08167738) */
prefs_set_main_hook:
    ldr     ip, =0x00008248
    cmp     r1, ip
    eoreq   r2, r2, #1
    push    {r4, r5, r6, r7, r8, lr}
    ldr     pc, =0x0816773C
.ltorg

.org 0x6D8
/* 0x0BF806D8: prefs_set_music_hook (0x08167AE4) */
prefs_set_music_hook:
    ldr     ip, =0x00008248
    cmp     r1, ip
__GENIUS_PREFS_INV__
    eoreq   r2, r2, #1
    push    {r4, r5, r6, r7, r8, lr}
    ldr     pc, =0x08167AE8
.ltorg

.org 0x700
/* 0x0BF80700: push_screen_hook (hooked at 0x081294BC in navigator.PushScreen, r0 = std::string* arg0) */
push_screen_hook:
    cmp     r0, #0
    beq     psh_orig
    ldr     r3, [r0]                /* r3 = const char* c_str() */
    cmp     r3, #0
    beq     psh_orig
    ldrb    r1, [r3, #0]
    cmp     r1, #'S'
    beq     psh_check_s
    cmp     r1, #'L'
    bne     psh_orig
    /* Check "Liked_" */
    ldrb    r1, [r3, #1]
    cmp     r1, #'i'
    bne     psh_orig
    ldrb    r1, [r3, #2]
    cmp     r1, #'k'
    bne     psh_orig
    ldrb    r1, [r3, #5]
    cmp     r1, #'_'
    beq     psh_liked_list
    b       psh_orig
psh_check_s:
    ldrb    r1, [r3, #1]
    cmp     r1, #'h'
    bne     psh_check_sp
    /* Check "ShufL_" */
    ldrb    r1, [r3, #4]
    cmp     r1, #'L'
    bne     psh_orig
    ldrb    r1, [r3, #5]
    cmp     r1, #'_'
    beq     psh_shuffle_liked
    b       psh_orig
psh_check_sett:
    cmp     r1, #'e'
    bne     psh_orig
    ldrb    r1, [r3, #2]
    cmp     r1, #'t'
    bne     psh_orig
    /* Check "SettingsMenus_Radio..." (offset+14 == 'R', +15 == 'a') */
    ldrb    r1, [r3, #14]
    cmp     r1, #'R'
    bne     psh_orig
    ldrb    r1, [r3, #15]
    cmp     r1, #'a'
    bne     psh_orig
    /* Toggle Always-60 flag [0x0BF000B4] (0=Dynamic default <-> 1=Always 60) */
    ldr     r1, =0x0BF000B4
    ldr     r2, [r1]
    eor     r2, r2, #1
    str     r2, [r1]
    /* Return 1 from PushScreen without pushing RadioRegions submenu */
    ldr     pc, =0x0812976C

psh_shuffle_liked:
    ldr     r1, =0x0BF800E0
    ldr     r0, [r1]                /* g_main_menu_ctrl */
    cmp     r0, #0
    beq     psh_ret_done
    mov     r2, #1
    str     r2, [r1, #8]            /* g_filter_liked = 1 */
    ldr     ip, =0x08225240         /* HandleShuffleSongsSelected */
    blx     ip
    ldr     r1, =0x0BF800E0
    mov     r2, #0
    str     r2, [r1, #8]            /* g_filter_liked = 0 */
    str     r2, [r1, #12]           /* g_liked_query_ptr = 0 */
psh_ret_done:
    ldr     pc, =0x0812976C

psh_liked_list:
    ldr     r1, =0x0BF800E0
    ldr     r0, [r1]                /* g_main_menu_ctrl */
    cmp     r0, #0
    beq     psh_ret_done
    mov     r2, #1
    str     r2, [r1, #8]            /* g_filter_liked = 1 */
    ldr     ip, =0x082238D0         /* HandleSongsSelected */
    blx     ip
    ldr     r1, =0x0BF800E0
    mov     r2, #0
    str     r2, [r1, #8]            /* g_filter_liked = 0 (g_liked_query_ptr stays active!) */
    ldr     pc, =0x0812976C

psh_orig:
    ldr     ip, =0x082855A4         /* orig @ 0x081294BC: bl 0x082855A4 */
    blx     ip
    ldr     pc, =0x081294C0
.ltorg

.org 0x858
tramp_aa_sort_ptrlen:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CB8              /* aa_sort_ptrlen */
tramp_aa_eff_ptrlen:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CBC              /* aa_eff_ptrlen */
tramp_aa_eff_r8_r1:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CC0              /* wrap_eff_r8_r1 */
tramp_aa_eff_r4_r0:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CC4              /* wrap_eff_r4_r0 */
tramp_aa_eff_r4_r1:
    ldr     pc, [pc, #-4]
    .word   0x0BF82CC8              /* wrap_eff_r4_r1 */

.org 0x880
/* 0x0BF80880: dbquery_filter_hook (hooked at 0x080D7D34, r0=TrackRecord*, r4=DBQuery*, Z=1 if r0==0) */
dbquery_filter_hook:
    beq     dqf_null                /* r0 == 0 -> original beq 0x080D7D4C */
    ldr     r1, =0x0BF800E8         /* [0]=g_filter_liked, [4]=g_liked_query_ptr */
    ldr     r2, [r1]
    cmp     r2, #0
    strne   r4, [r1, #4]            /* bind g_liked_query_ptr = r4 */
    bne     dqf_check_rating
    ldr     r2, [r1, #4]            /* g_liked_query_ptr */
    cmp     r2, #0
    beq     dqf_pass
    cmp     r2, r4
    bne     dqf_pass
dqf_check_rating:
    ldrb    r1, [r0, #0x7E]         /* track rating 0..100 */
    cmp     r1, #100
    blo     dqf_reject              /* rating < 100 -> reject track! */
dqf_pass:
    ldr     r0, [r0, #0xBC]         /* orig @ 0x080D7D34: media_type */
    cmp     r0, #0                  /* orig @ 0x080D7D38 */
    ldr     pc, =0x080D7D3C
dqf_null:
    ldr     pc, =0x080D7D4C
dqf_reject:
    ldr     pc, =0x080D7AC8         /* reject track loop continue */
.ltorg

.org 0x900
/* 0x0BF80900: main_menu_ctrl_cap_hook (hooked at 0x08222A40, r6 = TMainMenuController*) */
main_menu_ctrl_cap_hook:
    ldr     r1, =0x0BF800E0
    str     r6, [r1]                /* save g_main_menu_ctrl */
    ldr     r0, [r1, #8]            /* if not inside Liked open, clear g_liked_query_ptr */
    cmp     r0, #0
    moveq   r0, #0
    streq   r0, [r1, #12]
    ldr     r0, [r1, #0x18]         /* g_recent_albums_active (1=viewing -> clear on return to Main Menu) */
    cmp     r0, #1
    moveq   r0, #0
    streq   r0, [r1, #0x18]
    strbeq  r0, [r6, #0xB1]         /* invalidate cached 15-album DBQuery so Music > Albums rebuilds full list */
    ldr     r1, =0x08222BF8         /* orig @ 0x08222A40: add r1, pc, #432 (0x08222A40+8+0x1B0) */
    ldr     pc, =0x08222A44

psh_check_sp:
    cmp     r1, #'p'
    bne     psh_check_sett
    /* Check "Speakers_Main_Screen" -> Main Menu > Recently Added */
    ldrb    r1, [r3, #2]
    cmp     r1, #'e'
    bne     psh_orig
psh_recent_albums:
    ldr     r1, =0x0BF800E0
    ldr     r0, [r1]                /* g_main_menu_ctrl */
    cmp     r0, #0
    beq     psh_ret_done
    mov     r2, #0
    strb    r2, [r0, #0xB1]         /* invalidate TMainMenuController DBQuery cache */
    mov     r2, #2
    str     r2, [r1, #0x18]         /* g_recent_albums_active = 2 (opening) */
    ldr     ip, =0x08223A34         /* HandleAlbumsSelected */
    blx     ip
    ldr     r1, =0x0BF800E0
    mov     r2, #1
    str     r2, [r1, #0x18]         /* g_recent_albums_active = 1 (viewing) */
    ldr     pc, =0x0812976C
.ltorg

.org 0x998
/* 0x0BF80998: ShowContextualMenu (0x08129848) allowlist guard:
 * Allow Hold-Select pop-up ONLY from Now Playing (0x08213EE8) and song lists
 * (0x082181B0, 0x0821BE30, 0x0822E77C). Suppress all 10 OTG-only category lists
 * (Albums, Artists, Genres, Composers, Playlists, Cover Flow, Recently Added, etc.). */
show_ctx_menu_guard:
    ldr     ip, =0x08213EE8         /* Now Playing -> clear g_ctx_rating so live get_np_rating() is used */
    cmp     lr, ip
    bne     scm_chk_lists
    push    {r2}
    ldr     ip, =0x0BF800F0
    mvn     r2, #0
    str     r2, [ip]
    pop     {r2}
    b       scm_allow
scm_chk_lists:
    ldr     ip, =0x082181B0         /* Song list 1 */
    cmp     lr, ip
    beq     scm_allow
    ldr     ip, =0x0821BE30         /* Song list 2 */
    cmp     lr, ip
    beq     scm_allow
    ldr     ip, =0x0822E77C         /* Song list 3 (Songs/Liked/Playlist tracks) */
    cmp     lr, ip
    bxne    lr                      /* Non-song category list -> do nothing */
scm_allow:
    push    {r2, r3, r4, r5, r6, lr}
    ldr     pc, =0x0812984C
.ltorg

.org 0xA00
/* 0x0BF80A00: warm_reload_exec(u32 img_addr) — full quiesce, copy 0x0BFA0000 -> IRAM 0x22000000, jump to IRAM */
warm_reload_exec:
    ldr     r1, =0x0BFA0000
    cmp     r0, r1
    ldrne   r0, =0xDEAD0001
    bxne    lr
    mov     r1, #0xD3               /* SVC mode, IRQ + FIQ disabled */
    msr     cpsr_fsxc, r1
    bl      hw_wdt_disarm           /* stop Timer H and return shared VIC7 to IRQ before warm reload */
    mov     r1, #0x3C800000         /* S5L8702 WDT */
    mov     r2, #0xA5
    str     r2, [r1]                /* disable hardware WDT */
    /* Stop CLCD DMA + Timers A..D before shutting down SDRAM / clocks */
    mov     r2, #0
    ldr     r1, =0x38900000         /* CLCD VIDCON0/1 */
    str     r2, [r1, #0]
    str     r2, [r1, #4]
    ldr     r1, =0x3C700000         /* Timers A..D CON */
    str     r2, [r1, #0x00]
    str     r2, [r1, #0x20]
    str     r2, [r1, #0x40]
    str     r2, [r1, #0x60]
    /* Mask & drain PL192 VIC0/VIC1 */
    mvn     r2, #0
    ldr     r1, =0x38E00000
    add     r3, r1, #0x1000
    str     r2, [r1, #0x14]
    str     r2, [r3, #0x14]
    mov     r4, #16
wre_vic:
    str     r2, [r1, #0xF00]
    str     r2, [r3, #0xF00]
    subs    r4, r4, #1
    bne     wre_vic
    add     r1, r3, #0x1000
    str     r2, [r1, #8]
    str     r2, [r1, #12]
    /* Power off USB PHY + ~150 ms disconnect pulse */
    mov     r1, #0x3C400000
    mov     r2, #0xFF
    str     r2, [r1]                /* OPHYPWR = 0xFF */
    str     r2, [r1, #8]            /* ORSTCON = 0xFF */
    mov     r2, #0x400
    str     r2, [r1, #0x18]
    mov     r3, #0x400000
wre_usb_wait:
    subs    r3, r3, #1
    bne     wre_usb_wait
    /* Clean+inv D-cache (bounded 0x10000 -> ext_swrcon_reboot), drain WB, inv I-cache, disable MMU/I/D/V, inv TLB */
    mov     r3, #0x10000
wre_dc:
    mrc     p15, 0, r15, c7, c14, 3
    beq     wre_dc_done
    subs    r3, r3, #1
    bne     wre_dc
    beq     ext_swrcon_reboot
wre_dc_done:
    mov     r2, #0
    mcr     p15, 0, r2, c7, c10, 4
    mcr     p15, 0, r2, c7, c5, 0
    mrc     p15, 0, r2, c1, c0, 0
    bic     r2, r2, #0x2000
    bic     r2, r2, #0x1000
    bic     r2, r2, #0x0005
    mcr     p15, 0, r2, c1, c0, 0
    mov     r2, #0
    mcr     p15, 0, r2, c8, c7, 0
    /* Copy uploaded 129,024 B (0x1F800) NOR-EFI image from DRAM 0x0BFA0000 -> IRAM 0x22000000 */
    mov     r1, #0x22000000
    ldr     r2, =0x1F800
wre_copy:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bne     wre_copy
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0
    ldr     pc, =0x22000000         /* Jump into IRAM -> loader_stub @ 0x2201A780! */
.ltorg

.org 0xB2C
/* 0x0BF80B2C: os_call_arm(r0=fn, r1=a0, r2=a1, r3=a2 [, sp+0=a3]) — shared 0..4 arg ARM interworking bridge
 * 0x0BF80B4C: os_call_arm8(r0=fn, r1=a0, r2=a1, r3=a2, sp+0..16=a3..a7) — shared 5..8 arg ARM interworking bridge
 * Required for ALL RetailOS/IRAM calls from Thumb C payloads because RetailOS uses non-interworking `mov pc, lr`. */
os_call_arm:
    push    {r4, lr}
    mov     r4, r0
    mov     r0, r1
    mov     r1, r2
    mov     r2, r3
    ldr     r3, [sp, #8]
    blx     r4
    pop     {r4, pc}

.org 0xB4C
os_call_arm8:
    push    {r4, r5, r6, r7, r8, lr}
    mov     ip, r0
    mov     r0, r1
    mov     r1, r2
    mov     r2, r3
    add     r4, sp, #24
    ldmia   r4, {r3, r5, r6, r7, r8}
    push    {r5, r6, r7, r8}
    blx     ip
    add     sp, sp, #16
    pop     {r4, r5, r6, r7, r8, pc}

/* __MON_WRITE_ONLY_BEGIN__ */
.org 0xB80
/* 0x0BF80B80: mon_write_mem (F7 58 <u32_be addr> <u16_be len>, Data-Out into 0x0BFA0000..0x0BFBF7FF)
 * Entry: r0 = cdb_ptr, r5 = req_obj, lr = return to 0x080ED9AC on reject */
mon_write_mem:
    ldrb    r1, [r0, #2]
    ldrb    r2, [r0, #3]
    orr     r1, r2, r1, lsl #8
    ldrb    r2, [r0, #4]
    orr     r1, r2, r1, lsl #8
    ldrb    r2, [r0, #5]
    orr     r1, r2, r1, lsl #8      /* r1 = addr */
    ldrb    r2, [r0, #6]
    ldrb    r3, [r0, #7]
    orr     r2, r3, r2, lsl #8      /* r2 = len */
    cmp     r2, #0x1000
    movhi   r2, #0x1000
    ldr     r3, =0x0BFA0000
    sub     r3, r1, r3
    cmp     r3, #0x0001F800
    bhs     mwm_rej
    add     r3, r3, r2
    cmp     r3, #0x0001F800
    bhi     mwm_rej
    sub     sp, sp, #8
    str     r1, [sp, #0]            /* iovec.base = addr */
    str     r2, [sp, #4]            /* iovec.len  = len  */
    mov     r1, r2                  /* arg1 = len */
    mov     r2, sp                  /* arg2 = &iovec */
    mov     r0, r5                  /* arg0 = req_obj */
    ldr     r3, [r5]
    ldr     r3, [r3, #0x0C]         /* vtable[+0x0C] = RecvData (Data-Out) */
    blx     r3
    add     sp, sp, #8
    mov     r0, #0
    str     r0, [sp, #8]            /* GOOD status */
    ldr     pc, =0x080EDCB4
mwm_rej:
    ldrb    r0, [r0]                /* original instruction @ 0x080ED9A8 */
    bx      lr
.ltorg
/* __MON_WRITE_ONLY_END__ */

.org 0xC18
/* 0x0BF80C18: ext_early_boot_init — called once from heap_limit_hook (0x083E77F0) at early kernel boot.
 * Initializes wdtcon_cfg [0x0BF00090] to ABDB_DEFAULT_WDTCON_CFG before poll_tick_hook / hw_wdt_arm runs
 * (Review 9 S1; live-tunable via MON_POKE32 in Step b2), then chains to ui_reorder_main_menu if enabled. */
ext_early_boot_init:
    push    {r0, r1}
    mov     r0, #0x0BF00000
    ldr     r1, =__ABDB_DEFAULT_WDTCON_CFG__
    str     r1, [r0, #__ABDB_OFF_WDTCON_CFG__]
    pop     {r0, r1}
__EARLY_BOOT_CHAIN__
.ltorg

/* === Menu cleanup + non-music default-Off prefs remapping (Classic 7G v2.0.5) === */
.org 0xC40
/* 0x0BF80C40: ext_pkey_bit_hook (hooked at 0x080C7320, r0 = pkey)
 * Remaps non-music + Composers + Genius Mixes pkeys to unused 0-bits in Preferences
 * (Music Menu bits 13..15, Main Menu Word 1 bits 2..22) so default=Off wins over stock disk! */
ext_pkey_bit_hook:
    adr     r1, pkey_remap_tbl
epb_loop:
    ldrh    r2, [r1], #4
    cmp     r2, #0
    beq     epb_orig
    cmp     r2, r0
    bne     epb_loop
    ldrb    r2, [r1, #-2]           /* bit number 0..31 */
    mov     r0, #1
    mov     r0, r0, lsl r2
    bx      lr
epb_orig:
    sub     r0, r0, #0x8000         /* original instruction @ 0x080C7320 */
    ldr     pc, =0x080C7324
.ltorg

.org 0xC80
/* 0x0BF80C80: ext_swrcon_guard — if ABDB header is valid and flash_guard_active != 0 (NOR write in progress),
 * spin with IRQ+FIQ masked and hardware watchdogs disarmed instead of resetting mid-write!
 * Choice rationale: raising SPI0 CS# from a global fault handler could commit a partial/corrupted 0x02 Page-Program
 * or 0x20 Sector-Erase, whereas any already-latched NOR internal write finishes autonomously on steady rail power
 * when SoC reset (SWRCON / WDTCON) and SPI0 bus toggles are suppressed. */
ext_swrcon_guard:
    mov     r0, #0x0BF00000
    ldr     r1, [r0, #0x00]
    ldr     r2, =0x42444241         /* 'ABDB' */
    cmp     r1, r2
    bne     eswr_do_reset
    ldr     r1, [r0, #__ABDB_OFF_FLASH_GUARD__]
    cmp     r1, #0
    beq     eswr_do_reset
    b       eswr_spin
.ltorg

.org 0xCC0
/* 0x0BF80CC0: ext_pkey_word_hook (hooked at 0x080D717C, r0 = pkey <= 0x823F)
 * Routes all remapped Main Menu default-Off pkeys to Word 1 (0x080489D8, bits 2..22 unused on stock). */
ext_pkey_word_hook:
    adr     r1, pkey_remap_tbl
epw_loop:
    ldrh    r2, [r1], #4
    cmp     r2, #0
    beq     epw_orig
    cmp     r2, r0
    bne     epw_loop
    mov     r0, #1                  /* Word 1 */
    bx      lr
epw_orig:
    sub     r0, r0, #0x8000         /* original instruction @ 0x080D717C */
    ldr     pc, =0x080D7180
.ltorg

.org 0xD20
/* 0x0BF80D20: music_menu_compact_hook (hooked at 0x081E1FA0 pop {r4, r5, r6, pc})
 * Removes Music[5] (Compilations) by shifting Music[6..12] -> Music[5..11] and zeroing Music[12].
 * Also sets def_on=0 on Genius Mixes [1], Composers [8], and Audiobooks [9]. */
music_menu_compact_hook:
    ldr     r0, =0x08A792A4         /* dst = &MusicMenu[5] */
    add     r1, r0, #20             /* src = &MusicMenu[6] */
    mov     r2, #140                /* 7 entries * 20 B */
mmc_cp:
    ldr     r3, [r1], #4
    str     r3, [r0], #4
    subs    r2, r2, #4
    bne     mmc_cp
    mov     r3, #0
    mov     r2, #20
mmc_z:
    str     r3, [r0], #4
    subs    r2, r2, #4
    bne     mmc_z
    ldr     r0, =0x08A79240
__MUSIC_MENU_RADIO_INIT__
    strb    r3, [r0, #(8*20 + 16)]  /* Composers def_on = 0 */
    strb    r3, [r0, #(9*20 + 16)]  /* Audiobooks def_on = 0 */
    pop     {r4, r5, r6, pc}
.ltorg

.org 0xD80
/* 0x0BF80D80: music_menu_hide_comp_hook (hooked at 0x081E20AC mov r0, r9)
 * Explicitly hides Music > Compilations (0x0DAD079A), Main > Compilations (0x0DAD0741),
 * and (when --with-radio) Music > Genius Mixes (0x0DAD0796) CROS items. */
music_menu_hide_comp_hook:
    ldr     r0, =0x0DAD079A         /* Music > Compilations */
    mov     r1, #0
    ldr     ip, =0x0827CAD8
    blx     ip
    ldr     r0, =0x0DAD0741         /* Main > Compilations */
    mov     r1, #0
    ldr     ip, =0x0827CAD8
    blx     ip
    ldr     r0, =0x0DAD0796         /* Music > Genius Mixes (always hidden) */
    mov     r1, #0
    ldr     ip, =0x0827CAD8
    blx     ip
    mov     r0, r9                  /* original @ 0x081E20AC */
    pop     {r4, r5, r6, r7, r8, r9, sl, lr}
    ldr     pc, =0x08263DC4
.ltorg

.org 0xDD0
/* Remap table: {u16 pkey, u8 bit_num, u8 pad}, terminated by 0 */
pkey_remap_tbl:
    /* Music Menu (0x08048BB4, bits 13..15 unused on stock) */
    .hword 0x8241; .byte 13, 0      /* Music > Genius Mixes */
    .hword 0x824A; .byte 14, 0      /* Music > Composers */
    .hword 0x824B; .byte 15, 0      /* Music > Audiobooks */
    /* Main Menu (Word 1 0x080489D8, bits 2..22 unused on stock) */
    .hword 0x823F; .byte 2,  0      /* Main > Genius Mixes */
    .hword 0x8219; .byte 3,  0      /* Main > Compilations */
    .hword 0x821B; .byte 4,  0      /* Main > Composers */
    .hword 0x8232; .byte 5,  0      /* Main > Audiobooks */
    .hword 0x821F; .byte 6,  0      /* Main > Photos */
    .hword 0x8236; .byte 7,  0      /* Main > Podcasts */
    .hword 0x8237; .byte 8,  0      /* Main > iTunes U */
    .hword 0x8234; .byte 9,  0      /* Main > Videos */
    .hword 0x823A; .byte 10, 0      /* Main > Movies */
    .hword 0x823B; .byte 11, 0      /* Main > TV Shows */
    .hword 0x823C; .byte 12, 0      /* Main > Music Videos */
    .hword 0x823D; .byte 13, 0      /* Main > Video Podcasts / Rentals */
    .hword 0x8230; .byte 14, 0      /* Main > Extras */
    .hword 0x821C; .byte 15, 0      /* Main > Clocks */
    .hword 0x823E; .byte 16, 0      /* Main > Alarms */
    .hword 0x822A; .byte 17, 0      /* Main > Contacts */
    .hword 0x8228; .byte 18, 0      /* Main > Calendars */
    .hword 0x8222; .byte 19, 0      /* Main > Games */
    .hword 0x822C; .byte 20, 0      /* Main > Notes */
    .hword 0x821E; .byte 21, 0      /* Main > Screen Lock */
    .hword 0x821D; .byte 22, 0      /* Main > Stopwatch */
    .word  0
.balign 16

/* 0x0BF80E80: Shared REBT command (F7 42 52 45 42 54): flush dirty Preferences, then SWRCON reboot */
.org 0xE80
rd_rebt_high:
    ldrb    r1, [r0, #2]
    cmp     r1, #0x52               /* 'R' */
    bne     rd_rebt_normal
    ldrb    r1, [r0, #3]
    cmp     r1, #0x45               /* 'E' */
    bne     rd_rebt_normal
    ldrb    r1, [r0, #4]
    cmp     r1, #0x42               /* 'B' */
    bne     rd_rebt_normal
    ldrb    r1, [r0, #5]
    cmp     r1, #0x54               /* 'T' */
    bne     rd_rebt_normal
    /* Guard: skip Preferences flush if USB Mass Storage / Disk Mode is active (media present) */
    ldrb    r1, [r6, #0x15]
    cmp     r1, #0
    bne     rd_rebt_now
    add     r0, r6, #8
    ldr     r1, =0x0815D880         /* MSC media attached/ready check (same as SCSI READ 0x080F1BE4) */
    blx     r1
    cmp     r0, #0
    bne     rd_rebt_now
    /* Flush dirty Preferences to disk before software reboot (clean shutdown, REBT only) */
    ldr     r0, =0x0BF000C0
    ldr     r0, [r0]
    sub     r1, r0, #0x08000000
    cmp     r1, #0x04000000
    bhs     rd_rebt_now
    ldr     r1, =0x080636CC         /* Preferences::Flush_if_dirty(prefs_buf) */
    blx     r1
rd_rebt_now:
    mov     r0, #0xD3
    msr     cpsr_fsxc, r0           /* disable IRQ + FIQ */
    mov     r0, #0x3C800000
    mov     r1, #0
    str     r1, [r0]                /* WDTCON = 0 (per RetailOS 0x08322b10) */
    ldr     r0, =0x3C500050         /* SWRCON */
    ldr     r1, =0x00000AA5
    str     r1, [r0]
rd_rebt_spin:
    b       rd_rebt_spin
rd_rebt_normal:
    ldrb    r0, [r0]                /* Original instruction @ 0x080ED9A8 */
    bx      lr
.ltorg

/* 0x0BF80F40: loud_sc_hook (called via BL from 0x08172FE0 inside UpdateSoundCheck)
 * Input:  r0 = TrackRecord* (tr), Sound Check is guaranteed On ([r2,#6]!=0)
 * Output: r1 = chosen soundcheck (album power-domain avg in album order, else track_sc)
 * Cache @ 0x0BF80080 (24 B): valid, album_id, artist_id, is_comp, sc_album, album_tracks
 * Diag  @ 0x0BF800A0 (32 B): mode(1=trk,2=alb), track_sc, album_sc, chosen_sc, album_tracks, cur_i, q_cnt, album_id */
.org 0xF40
loud_sc_hook:
    push    {r0, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, lr}
    mov     r4, r0                  /* r4 = tr */
    ldrh    r5, [r4, #0x82]         /* r5 = track_sc (fallback) */
    ldr     r10, =0x0BF800A0        /* r10 = diag */
    mov     r1, #1
    str     r1, [r10, #0x00]        /* mode = 1 (track) */
    str     r5, [r10, #0x04]        /* track_sc */
    mov     r1, #0
    str     r1, [r10, #0x08]        /* album_sc = 0 */
    str     r5, [r10, #0x0C]        /* chosen_sc = track_sc */
    str     r1, [r10, #0x10]        /* album_tracks = 0 */
    str     r1, [r10, #0x14]        /* cur_i = 0 */
    str     r1, [r10, #0x18]        /* q_cnt = 0 */
    ldr     r6, [r4, #0x34]         /* r6 = tr.album_id */
    str     r6, [r10, #0x1C]        /* album_id */
    cmp     r6, #0
    beq     lsc_ret_track

    /* Walk player -> ctx -> q_hdr -> q_cnt & flat entries array (100% lock-free) */
    ldr     r0, =0x089CA7CC
    ldr     r0, [r0]                /* player */
    sub     r1, r0, #0x08000000
    cmp     r1, #0x04000000
    bhs     lsc_ret_track
    ldr     r7, [r0, #0x64]         /* r7 = ctx (PlayQueue*) */
    sub     r1, r7, #0x08000000
    cmp     r1, #0x04000000
    bhs     lsc_ret_track
    ldr     r0, [r7, #0x40]         /* q_hdr */
    sub     r1, r0, #0x08000000
    cmp     r1, #0x04000000
    bhs     lsc_ret_track
    ldrh    r8, [r0, #0x2E]         /* r8 = q_cnt */
    str     r8, [r10, #0x18]
    cmp     r8, #2
    blo     lsc_ret_track
    ldr     r1, =20000
    cmp     r8, r1
    bhi     lsc_ret_track

    /* sort_key = (ctx[0x18C] & 1) ? 2 : 1; arr = *(ctx + 0x3AC + sort_key*4) */
    ldrb    r1, [r7, #0x18C]
    tst     r1, #1
    moveq   r1, #1
    movne   r1, #2
    add     r0, r7, r1, lsl #2
    ldr     r9, [r0, #0x3AC]        /* r9 = arr */
    sub     r1, r9, #0x08000000
    cmp     r1, #0x04000000
    bhs     lsc_ret_track
    add     r9, r9, #0x10           /* r9 = PlaylistEntry** entries */

    /* ctx+0x18C (u8): bit 0 = Shuffle On, bit 1 = Shuffle Albums (0=Songs, 1=Albums) per 0x080496EC/0x0805C48C */
    ldrb    r1, [r7, #0x18C]
    and     r1, r1, #3
    cmp     r1, #1                  /* Shuffle: Songs -> always Track mode */
    beq     lsc_ret_track
    cmp     r1, #3                  /* Shuffle: Albums -> always Album mode */
    beq     lsc_album_mode

    /* Find cur_i in entries[0..q_cnt-1] where *(entry + 0x20) == tr */
    mov     r11, #0
lsc_find_cur:
    ldr     r0, [r9, r11, lsl #2]
    sub     r1, r0, #0x08000000
    cmp     r1, #0x04000000
    bhs     lsc_find_next
    ldr     r0, [r0, #0x20]
    cmp     r0, r4
    beq     lsc_found_cur
lsc_find_next:
    add     r11, r11, #1
    cmp     r11, r8
    blo     lsc_find_cur
    b       lsc_ret_track

lsc_found_cur:
    str     r11, [r10, #0x14]       /* diag.cur_i */
    /* Check if cur_i+1 is consecutive album track: is_consec_pair(tr, tr_next) */
    add     r2, r11, #1
    cmp     r2, r8
    bhs     lsc_chk_prev
    ldr     r1, [r9, r2, lsl #2]
    sub     r0, r1, #0x08000000
    cmp     r0, #0x04000000
    bhs     lsc_chk_prev
    ldr     r1, [r1, #0x20]         /* r1 = tr_next */
    mov     r0, r4                  /* r0 = tr */
    bl      lsc_is_consec
    cmp     r0, #0
    bne     lsc_album_mode

lsc_chk_prev:
    cmp     r11, #0
    beq     lsc_ret_track
    sub     r2, r11, #1
    ldr     r0, [r9, r2, lsl #2]
    sub     r1, r0, #0x08000000
    cmp     r1, #0x04000000
    bhs     lsc_ret_track
    ldr     r0, [r0, #0x20]         /* r0 = tr_prev */
    mov     r1, r4                  /* r1 = tr */
    bl      lsc_is_consec
    cmp     r0, #0
    beq     lsc_ret_track

lsc_album_mode:
    /* Check 1-album cache @ 0x0BF80080 */
    ldr     r7, =0x0BF80080
    ldr     r11, [r4, #0x2C]        /* r11 = tr.artist_id */
    ldrb    r2, [r4, #0x15]
    lsr     r2, r2, #1
    and     r2, r2, #1              /* r2 = is_comp */
    ldr     r0, [r7, #0x00]         /* cache.valid */
    cmp     r0, #0
    beq     lsc_scan_album
    ldr     r0, [r7, #0x04]         /* cache.album_id */
    cmp     r0, r6
    bne     lsc_scan_album
    ldr     r0, [r7, #0x0C]         /* cache.is_comp */
    cmp     r0, r2
    bne     lsc_scan_album
    cmp     r2, #0
    bne     lsc_cache_hit
    ldr     r0, [r7, #0x08]         /* cache.artist_id */
    cmp     r0, r11
    bne     lsc_scan_album
lsc_cache_hit:
    ldr     r5, [r7, #0x10]         /* sc_album */
    ldr     r0, [r7, #0x14]         /* album_tracks */
    b       lsc_store_album

lsc_scan_album:
    /* Duration-weighted power-domain average over entries[0..q_cnt-1] matching album_id (+ artist_id if !is_comp) */
    /* Stack: [sp,#0]=is_comp, [sp,#4]=sum_den_lo, [sp,#8]=sum_den_hi, [sp,#12]=matched */
    push    {r2}                    /* [sp,#0] = is_comp */
    mov     r0, #0                  /* sum_num_lo */
    mov     r1, #0                  /* sum_num_hi */
    mov     r2, #0                  /* sum_den_lo */
    mov     r3, #0                  /* sum_den_hi */
    push    {r2, r3}                /* [sp,#0]=den_lo, [sp,#4]=den_hi, [sp,#8]=is_comp */
    mov     r4, #0                  /* matched = 0 */
    mov     r7, #0                  /* i = 0 */
lsc_scan_loop:
    ldr     r12, [r9, r7, lsl #2]
    sub     lr, r12, #0x08000000
    cmp     lr, #0x04000000
    bhs     lsc_scan_next
    ldr     r12, [r12, #0x20]       /* t = TrackRecord* */
    sub     lr, r12, #0x08000000
    cmp     lr, #0x04000000
    bhs     lsc_scan_next
    ldr     lr, [r12, #0x34]        /* t.album_id */
    cmp     lr, r6
    bne     lsc_scan_next
    ldr     lr, [sp, #8]            /* is_comp */
    cmp     lr, #0
    bne     lsc_scan_sc
    ldrb    lr, [r12, #0x15]
    tst     lr, #2                  /* t.is_comp */
    bne     lsc_scan_sc
    ldr     lr, [r12, #0x2C]        /* t.artist_id */
    cmp     lr, r11
    bne     lsc_scan_next
lsc_scan_sc:
    ldrh    r2, [r12, #0x82]        /* sc */
    cmp     r2, #0
    beq     lsc_scan_next
    ldr     lr, =0xFFFF
    cmp     r2, lr
    beq     lsc_scan_next
    ldr     r3, [r12, #0x5C]        /* dur_ms */
    cmp     r3, #0
    moveq   r3, #1
    umlal   r0, r1, r3, r2          /* sum_num += (u64)dur * sc */
    ldr     r2, [sp, #0]            /* den_lo */
    ldr     lr, [sp, #4]            /* den_hi */
    adds    r2, r2, r3
    adc     lr, lr, #0
    str     r2, [sp, #0]
    str     lr, [sp, #4]
    add     r4, r4, #1              /* matched++ */
lsc_scan_next:
    add     r7, r7, #1
    cmp     r7, r8
    blo     lsc_scan_loop

    pop     {r2, r3}                /* r2=den_lo, r3=den_hi */
    pop     {r7}                    /* r7=is_comp */
    orrs    lr, r2, r3
    beq     lsc_ret_track           /* sum_den == 0 -> fallback track_sc */

    /* Round to nearest: sum_num += (sum_den >> 1) */
    mov     lr, r2, lsr #1
    orr     lr, lr, r3, lsl #31
    adds    r0, r0, lr
    adc     r1, r1, r3, lsr #1

    /* 64/64 -> 32 unsigned restoring division: (r1:r0) / (r3:r2) -> r5 */
    mov     r5, #0                  /* quotient */
    mov     r8, #0                  /* rem_lo */
    mov     r9, #0                  /* rem_hi */
    mov     r12, #64
lsc_div_loop:
    /* shift (r9:r8) left by 1, bringing in MSB of (r1:r0) */
    adds    r0, r0, r0
    adcs    r1, r1, r1
    adcs    r8, r8, r8
    adc     r9, r9, r9
    /* compare (r9:r8) >= (r3:r2) */
    cmp     r9, r3
    cmpeq   r8, r2
    blo     lsc_div_zero
    subs    r8, r8, r2
    sbc     r9, r9, r3
    lsl     r5, r5, #1
    orr     r5, r5, #1
    b       lsc_div_step
lsc_div_zero:
    lsl     r5, r5, #1
lsc_div_step:
    subs    r12, r12, #1
    bne     lsc_div_loop

    /* Clamp r5 to [1, 65534] */
    cmp     r5, #1
    movlo   r5, #1
    ldr     lr, =65534
    cmp     r5, lr
    movhi   r5, lr

    /* Populate 1-album cache @ 0x0BF80080 */
    ldr     r12, =0x0BF80080
    mov     r0, #1
    str     r0, [r12, #0x00]        /* valid = 1 */
    str     r6, [r12, #0x04]        /* album_id */
    str     r11, [r12, #0x08]       /* artist_id */
    str     r7, [r12, #0x0C]        /* is_comp */
    str     r5, [r12, #0x10]        /* sc_album */
    str     r4, [r12, #0x14]        /* album_tracks */
    mov     r0, r4

lsc_store_album:
    mov     r1, #2
    str     r1, [r10, #0x00]        /* mode = 2 (album) */
    str     r5, [r10, #0x08]        /* album_sc */
    str     r5, [r10, #0x0C]        /* chosen_sc */
    str     r0, [r10, #0x10]        /* album_tracks */

lsc_ret_track:
    mov     r1, r5                  /* return chosen_sc in r1 */
    pop     {r0, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, pc}

/* Helper: lsc_is_consec(r0=tr_a, r1=tr_b) -> r0=1 if same album + consecutive (disc, track), else 0 */
lsc_is_consec:
    sub     r2, r0, #0x08000000
    cmp     r2, #0x04000000
    bhs     lic_no
    sub     r2, r1, #0x08000000
    cmp     r2, #0x04000000
    bhs     lic_no
    ldr     r2, [r0, #0x34]         /* a.album_id */
    ldr     r3, [r1, #0x34]         /* b.album_id */
    cmp     r2, #0
    beq     lic_no
    cmp     r2, r3
    bne     lic_no
    /* Check artist match unless either is a compilation */
    ldrb    r2, [r0, #0x15]
    ldrb    r3, [r1, #0x15]
    orr     r2, r2, r3
    tst     r2, #2
    bne     lic_chk_tn
    ldr     r2, [r0, #0x2C]
    ldr     r3, [r1, #0x2C]
    cmp     r2, r3
    bne     lic_no
lic_chk_tn:
    ldrh    r2, [r0, #0x88]         /* a.disc */
    ldrh    r3, [r1, #0x88]         /* b.disc */
    cmp     r2, r3
    bne     lic_next_disc
    ldrh    r2, [r0, #0x84]         /* a.track_num */
    ldrh    r3, [r1, #0x84]         /* b.track_num */
    cmp     r2, #0
    beq     lic_no
    add     r2, r2, #1
    cmp     r2, r3
    beq     lic_yes
    b       lic_no
lic_next_disc:
    add     r2, r2, #1
    cmp     r2, r3
    bne     lic_no
    ldrh    r3, [r1, #0x84]
    cmp     r3, #1
    bne     lic_no
lic_yes:
    mov     r0, #1
    bx      lr
lic_no:
    mov     r0, #0
    bx      lr
.ltorg

.org 0x1350
/* 0x0BF81350: ext_dcache_clean_bounded — bounded ARM926 test-and-clean D-cache (0x10000 = 65,536 >= 128x 512 lines) -> ext_swrcon_reboot */
ext_dcache_clean_bounded:
    mov     r0, #0x10000
edcb_loop:
    mrc     p15, 0, r15, c7, c10, 3
    bxeq    lr
    subs    r0, r0, #1
    bne     edcb_loop
    b       ext_swrcon_reboot

.org 0x1380
hide_genius_vis_hook:
    ldr     ip, =0x0DAD0796         /* Music > Genius Mixes CROS ID */
    cmp     r0, ip
    moveq   r1, #0                  /* always hidden in Music menu (Settings > Music Menu toggles Start Radio) */
    ldr     pc, =0x0819472C
.ltorg
__XFADE_EXT_ASM__

.org 0x14B0
/* 0x0BF814B0: dfu_quiesce_dma_high — ALWAYS in base EXT_PAYLOAD_ASM (every image flavour, including stock).
 * Spec-mandated I2S0/I2S1 + PL080 DMAC0/DMAC1 quiesce (Halt bit 18 -> Active bit 17==0 -> CConfig=0)
 * called from trampoline_to_iram before IRAM copy & MIU_CON SDRAM-off.
 * Bound: 0x10000 (65,536) 2-MMIO-load polls (~7-20 ms @ 192/96 MHz, >=655k HCLK) vs <=1 us (<=32 HCLK)
 * 4-word (16 B) PL080 channel FIFO AHB drain (>16,000x; >600x 12 MHz SPI, >75x 44.1 kHz I2S); exhaustion
 * jumps directly to ext_swrcon_reboot (0x0BF817D4 -> ext_swrcon_guard, respecting flash_guard_active). */
dfu_quiesce_dma_high:
    push    {lr}
    bl      hw_wdt_disarm_l1        /* disarm ONLY Layer 1 (Timer H + VIC0); keep Layer 2 armed through DFU! */
    mov     r1, #0
    mov     r4, #0x38000000
    mov     r5, #0x3C000000
    add     r0, r5, #0x00500000     /* 0x3C500000: audio clk/enable */
    str     r1, [r0, #0x48]
    str     r1, [r0, #0x4C]
    add     r0, r5, #0x00A00000     /* 0x3CA00000: I2S0 */
    str     r1, [r0, #0x08]
    str     r1, [r0, #0x34]
    str     r1, [r0, #0x00]
    add     r0, r5, #0x00C00000     /* 0x3CC00000: I2S1 */
    str     r1, [r0, #0x08]
    str     r1, [r0, #0x34]
    str     r1, [r0, #0x00]
    add     r0, r4, #0x00200000     /* 0x38200000: PL080 DMAC0 */
    add     r3, r4, #0x01900000     /* 0x39900000: PL080 DMAC1 */
    add     r0, r0, #0x110
    add     r3, r3, #0x110
    mov     r2, #8
dqd_ch_loop:
    ldr     r7, [r0]
    orr     r7, r7, #0x00040000     /* Halt (bit 18) */
    str     r7, [r0]
    ldr     r7, [r3]
    orr     r7, r7, #0x00040000
    str     r7, [r3]
    mov     r8, #0x10000
dqd_wait_idle:
    ldr     r7, [r0]
    ldr     r9, [r3]
    orr     r7, r7, r9
    tst     r7, #0x00020000         /* Active (bit 17) */
    beq     dqd_ch_off
    subs    r8, r8, #1
    bne     dqd_wait_idle
    b       ext_swrcon_reboot
dqd_ch_off:
    str     r1, [r0], #0x20         /* CConfig = 0 */
    str     r1, [r3], #0x20
    subs    r2, r2, #1
    bne     dqd_ch_loop
    pop     {pc}
.ltorg

/* === 0x0BF81554: Two-Layer Runtime Watchdog (ALWAYS in base EXT_PAYLOAD_ASM, every image flavour) ===
 *   Layer 1 (Primary, ~10 s): S5L8702 32-bit Timer H (0x3C700100) -> PL192 VIC0 FIQ (0x0802DD70) -> CRSH kind=7 + SWRCON
 *   Layer 2 (Backstop, ~20 s): S5L8702 Hardware WDT (0x3C800000 WDTCON / 0x3C800004 WDTCNT) -> hardware SoC reset */
.org 0x1554
/* hw_wdt_arm(r0 = timeout_us): arm Layer 1 (Timer H FIQ) AND Layer 2 (HW WDT 0x3C800000) */
hw_wdt_arm:
    /* Layer 1: S5L8702 32-bit Timer H @ 1 MHz (ECLK/12) -> PL192 VIC0 FIQ (IRQ 7) */
    ldr     r1, =0x3C700100         /* Timer H base */
    mov     r2, #0
    str     r2, [r1, #0x04]         /* THCMD = 0 (stop) */
    ldr     r2, =0x00001440         /* THCON = ECLK (0x440) | INT0_EN (bit 12) */
    str     r2, [r1, #0x00]
    mov     r2, #11
    str     r2, [r1, #0x10]         /* THPRE = 11 -> 12 MHz / 12 = 1.000 MHz (1 us/tick) */
    str     r0, [r1, #0x08]         /* THDATA0 = timeout_us (10_000_000 = 10.0 s) */
    mov     r2, #0x07
    str     r2, [r1, #0x18]         /* TSTAT = 0x07 (clear stale Timer H flags) */
    ldr     r3, =0x38E00000         /* PL192 VIC0 */
    mov     ip, lr
    ldr     r2, =0x083E7C00         /* Timer32 ownership/routing helper */
    blx     r2
    mov     lr, ip
    nop                            /* routing helper starts H after ownership handoff */
    nop
    mrs     r2, cpsr
    bic     r2, r2, #0x40           /* unmask FIQ (CPSR.F = 0) */
    msr     cpsr_c, r2
    /* Layer 2: S5L8702 Hardware WDT (0x3C800000 WDTCON / 0x3C800004 WDTCNT, ~20 s backstop) */
    mov     r1, #0x3C800000         /* WDT_BASE */
    ldr     r2, =0x000007FF         /* 11-bit max reload count (2047) */
    str     r2, [r1, #0x04]         /* WDTCNT = 0x7FF */
    ldr     r3, =__ABDB_WDTCON_CFG_VA__ /* L2 WDTCON config word (init to ABDB_DEFAULT_WDTCON_CFG at boot; tunable in Step b2) */
    ldr     r2, [r3]
    cmp     r2, #0
    strne   r2, [r1, #0x00]         /* WDTCON = calibrated ~20 s reset-enable config */
    bx      lr
.ltorg

/* hw_wdt_feed(): pet BOTH Layer 1 (Timer H THCMD=3) AND Layer 2 (HW WDT WDTCNT=0x7FF) */
hw_wdt_feed:
    ldr     r1, =0x3C700100         /* Layer 1: Timer H base */
    mov     r2, #0x03
    str     r2, [r1, #0x04]         /* THCMD = CLR | EN (atomically reset THCNT = 0) */
    mov     r1, #0x3C800000         /* Layer 2: Hardware WDT base */
    ldr     r2, =0x000007FF
    str     r2, [r1, #0x04]         /* WDTCNT = 0x7FF (reload 11-bit hardware counter) */
    bx      lr
.ltorg

/* hw_wdt_disarm(): stop H, retain shared IRQ ownership, and disable Layer 2. */
hw_wdt_disarm:
    mov     r1, #0x3C800000         /* Layer 2: Hardware WDT base */
    mov     r2, #0
    str     r2, [r1, #0x00]         /* WDTCON = 0 (disable hardware WDT) */
hw_wdt_disarm_l1:
    ldr     r1, =0x3C700100         /* Stop H before returning the shared line to IRQ. */
    mov     r2, #0
    str     r2, [r1, #0x04]
    str     r2, [r1, #0x00]
    mov     r2, #0x07
    str     r2, [r1, #0x18]         /* W1C H only; preserve every F pending flag. */
    ldr     r1, =0x083E7C80         /* shared Timer32 disarm helper */
    bx      r1
    nop                            /* preserve following fixed ABI entry slots */
    nop
.ltorg

/* ext_boot_wdt_check (r4 = 0x0BF00000): arm ON transitions (boot, Main Menu, wake, eject/USB detach),
 * feed ONLY on UI heartbeat (awake) or active audio playback (screen-off play_state==2).
 * Disarm ONLY during Disk Mode MSC sync or true idle sleep/Hold/power-off (display off && play_state!=2). */
ext_boot_wdt_check:
    push    {lr}
    /* 0. NOR flash guard (Review 7 Item 5 + Review 8 N1-a): while flash_guard_active != 0, stay disarmed & block re-arm! */
    ldr     r0, [r4, #__ABDB_OFF_FLASH_GUARD__] /* flash_guard_active */
    cmp     r0, #0
    bne     ebw_disarm_ret
    /* 1. Disk Mode / USB MSC sync guard: check for USB detach (OPHYPWR bit 0) or UI resume without eject */
    ldr     r0, [r4, #__ABDB_OFF_DISK_MODE__]   /* disk_mode_active */
    cmp     r0, #0
    beq     ebw_not_disk
    /* Check USB PHY detach (0x3C400000 bit 0 != 0) OR UI heartbeat resuming (left Connected screen) */
    mov     r1, #0x3C400000
    ldr     r1, [r1]
    tst     r1, #1                  /* OPHYPWR bit 0: 1 = USB PHY powered down / detached */
    bne     ebw_disk_exit
    ldr     r1, [r4, #0xB8]         /* UI heartbeat resumed without SCSI eject? */
    cmp     r1, #0
    beq     ebw_disarm_ret          /* still in Disk Mode -> stay disarmed */
ebw_disk_exit:
    mov     r0, #0
    str     r0, [r4, #__ABDB_OFF_DISK_MODE__]   /* clear disk_mode_active and immediately re-arm below! */
ebw_not_disk:
    /* 2. Boot phase: arm BOTH layers early on tick 0 (45 s boot timeout), tighten to 10 s at Main Menu */
    ldr     r0, [r4, #0xBC]
    tst     r0, #0x80000000
    bne     eui_wdt_check
    ldr     r1, [r4, #0xC8]
    cmp     r1, #0
    bne     ebw_boot_armed
    mov     r1, #1
    str     r1, [r4, #0xC8]
    ldr     r0, =45000000           /* 45 s boot budget (covers ~24 s iFlash DB load) */
    bl      hw_wdt_arm
ebw_boot_armed:
    ldr     r1, [r4, #0x08]         /* frame_seq */
    cmp     r1, #2
    blo     ebw_inc
    /* Main Menu is live -> IMMEDIATELY arm/tighten BOTH layers (10 s L1 + ~20 s L2), clear boot-loop */
    mov     r0, #0x80000000
    str     r0, [r4, #0xBC]
    mov     r0, #2
    str     r0, [r4, #0xC8]
    ldr     r0, =10000000           /* 10.0 s runtime L1 + ~20 s L2 */
    bl      hw_wdt_arm
    ldr     r1, =0x2203F900
    mov     r0, #0
    str     r0, [r1, #4]
ebw_dc:
    bl      ext_dcache_clean_bounded
    /* ARM926 drain-write-buffer ignores the MCR source value. */
    mcr     p15, 0, r0, c7, c10, 4
    pop     {pc}
ebw_inc:
    ldr     r0, [r4, #0xBC]        /* restore counter clobbered by timeout argument to arm */
    add     r0, r0, #1
    str     r0, [r4, #0xBC]
    cmp     r0, #448                /* 44.8 s boot-hang timeout */
    bhs     ebw_boot_to
    bl      hw_wdt_feed             /* keep both layers fed while boot progresses */
    pop     {pc}
ebw_boot_to:
    mov     r2, #5                  /* kind = 5 (BOOT_WDT) */
    b       ext_swrcon_reboot
eui_wdt_check:
    /* 3. Display-off check ([0x089CA5E8]): stay armed during screen-off playback (play_state==2),
     *    disarm ONLY for true idle sleep / Hold / power-off (display off && play_state != 2)! */
    ldr     r2, =0x089CA5E8
    ldr     r2, [r2]
    cmp     r2, #0
    beq     eui_awake
    /* Display is off: check g_audio_player play_state (0x089CA7CC -> +0x64 -> +0x188) */
    ldr     r2, =0x089CA7CC
    ldr     r2, [r2]
    sub     r1, r2, #0x08000000
    cmp     r1, #0x04000000
    bhs     ebw_disarm_ret
    ldr     r2, [r2, #0x64]
    sub     r1, r2, #0x08000000
    cmp     r1, #0x04000000
    bhs     ebw_disarm_ret
    add     r2, r2, #0x188
    ldrh    r2, [r2]
    cmp     r2, #2                  /* 2 = actively playing audio while screen off */
    bne     ebw_disarm_ret          /* paused/stopped + screen off -> true sleep/Hold -> disarm! */
    /* Screen-off active playback: ensure armed (on transition) and feed via audio/poll progress */
    ldr     r0, [r4, #0xC8]
    cmp     r0, #2
    beq     eui_feed_ret
    mov     r0, #2
    str     r0, [r4, #0xC8]
    ldr     r0, =10000000
    bl      hw_wdt_arm
    pop     {pc}
eui_awake:
    /* 4. Awake runtime: ARM IMMEDIATELY on wake/eject transition (never wait for first heartbeat!) */
    ldr     r0, [r4, #0xC8]
    cmp     r0, #2
    beq     eui_check_hb
    mov     r0, #2
    str     r0, [r4, #0xC8]
    ldr     r0, =10000000           /* arm BOTH layers immediately on wake/eject transition! */
    bl      hw_wdt_arm
eui_check_hb:
    /* 5. STRICT UI-HEARTBEAT FEED CONDITION: feed ONLY if UI thread (0x082872F4) ticked! */
    ldr     r1, [r4, #0xB8]
    cmp     r1, #0
    beq     ebw_ret                 /* UI did NOT tick -> DO NOT FEED EITHER WATCHDOG! */
    mov     r1, #0
    str     r1, [r4, #0xB8]         /* consume UI heartbeat */
    mov     r0, #0x80000000
    str     r0, [r4, #0xBC]
eui_feed_ret:
    bl      hw_wdt_feed             /* pets BOTH Layer 1 (THCMD=3) and Layer 2 (WDTCNT=0x7FF) */
    pop     {pc}
ebw_disarm_ret:
    ldr     r0, [r4, #0xC8]
    cmp     r0, #0
    beq     ebw_ret
    mov     r0, #0
    str     r0, [r4, #0xC8]
    bl      hw_wdt_disarm           /* disarms BOTH Layer 1 and Layer 2 cleanly */
ebw_ret:
    pop     {pc}
.ltorg

.org 0x17D4
/* 0x0BF817D4: ext_swrcon_reboot: disarm both WDT layers; spin if flash_guard_active, else SWRCON=0xAA5 + WDTCON=0x100000 */
ext_swrcon_reboot:
    mov     r0, #0xD3
    msr     cpsr_fsxc, r0
    bl      hw_wdt_disarm
    b       ext_swrcon_guard
eswr_do_reset:
    mov     r0, #0x3C800000
    sub     r2, r0, #0x00300000     /* 0x3C500000 CLK_PLL */
    mov     r1, #0x0AA0
    orr     r1, r1, #0x05
    str     r1, [r2, #0x50]         /* 0x3C500050 SWRCON = 0xAA5 */
    mov     r1, #0x00100000         /* fallback: S5L8702 hardware WDT immediate reset */
    str     r1, [r0]
eswr_spin:
    b       eswr_spin

.org 0x1804
/* 0x0BF81804: ext_rd_msc_guard (r0=cdb_ptr, r1=cdb[0]): disarm BOTH watchdogs on Disk Mode MSC I/O, re-arm on eject */
ext_rd_msc_guard:
    push    {r0, r1, r2, lr}
    mov     r2, #0x0BF00000
    cmp     r1, #0x28               /* READ(10) */
    cmpne   r1, #0x2A               /* WRITE(10) */
    cmpne   r1, #0x35               /* SYNCHRONIZE CACHE */
    beq     ermg_disarm
    cmp     r1, #0x1B               /* START STOP UNIT (eject: cdb[4] == 2) */
    ldrbeq  r1, [r0, #4]
    cmpeq   r1, #2
    bne     ermg_pop_ret
    ldr     r1, [r2, #__ABDB_OFF_FLASH_GUARD__] /* flash_guard_active (Review 7 Item 5 + Review 8 N1-a): block eject + WDT re-arm during NOR write! */
    cmp     r1, #0
    movne   r1, #0
    strbne  r1, [r0, #4]            /* neutralize START STOP UNIT eject flag while NOR flash is active */
    bne     ermg_pop_ret
    str     r1, [r2, #__ABDB_OFF_DISK_MODE__]   /* r1 == 0 -> clear disk_mode_active */
    mov     r1, #2
    str     r1, [r2, #0xC8]         /* immediately arm BOTH layers on eject transition! */
    ldr     r0, =10000000
    bl      hw_wdt_arm
    b       ermg_pop_ret
ermg_disarm:
    mov     r1, #1
    str     r1, [r2, #__ABDB_OFF_DISK_MODE__]   /* disk_mode_active = 1 */
    mov     r1, #0
    str     r1, [r2, #0xC8]         /* hw_wdt_armed = 0 */
    bl      hw_wdt_disarm           /* disarms Layer 1 + Layer 2 */
ermg_pop_ret:
    pop     {r0, r1, r2, lr}
    ldrb    r0, [r0]                /* Original instruction @ 0x080ED9A8 */
    bx      lr
.ltorg

__EXT_FIQ_TEST_COUNT__
.balign 16
"""

DEBUG_MONITOR_DISPATCH_ASM = r"""    b       mon_dispatch"""
DEBUG_MONITOR_BODY_ASM = r"""
/* === +0xF40: Debug monitor (legacy RAM body; RC4 USB tools relocate the control subset) ===
 * Reachable only via vendor SCSI 0xF7 0x54..0x57:
 *   F7 54 <u32_be addr>                : MON_PEEK32 -> [MNOK|MREJ, u32 val]
 *   F7 55 <u32_be addr> <u32_be val>   : MON_POKE32 -> [MNOK|MREJ] (DRAM/IRAM only, D-clean+I-inv, logged)
 *   F7 56 <u8 idx> <u8 0> <u32_be val> : MON_ARG    -> [MNOK|MREJ] (sets arg[0..3] @ 0x0BF00060)
 *   F7 57 <u32_be addr>                : MON_CALL   -> [MNOK|MREJ, u32 r0] (DRAM/IRAM only, logged) */
.org 0xF40
mon_dispatch:
    cmp     r1, #0x42               /* 'B' = REBT (flush dirty prefs + SWRCON reboot) */
    ldreq   pc, =0x0BF80E80
    cmp     r1, #0x54               /* 'T' = MON_PEEK32 */
    beq     mon_peek32
    cmp     r1, #0x55               /* 'U' = MON_POKE32 */
    beq     mon_poke32
    cmp     r1, #0x56               /* 'V' = MON_ARG */
    beq     mon_set_arg
    cmp     r1, #0x57               /* 'W' = MON_CALL */
    beq     mon_call
    cmp     r1, #0x58               /* 'X' = MON_WRITE (Data-Out into spare DRAM 0x0BFA0000..0x0BFEFFFF) */
    ldreq   pc, =0x0BF80B80
    cmp     r1, #0x59               /* 'Y' = HANG test command (F7 59 'H' 'A' 'N' 'G' <01|02>, test builds only) */
    beq     mon_hang
    b       rd_normal
mon_read_be32:
    ldrb    r1, [r0, #0]
    ldrb    r2, [r0, #1]
    orr     r1, r2, r1, lsl #8
    ldrb    r2, [r0, #2]
    orr     r1, r2, r1, lsl #8
    ldrb    r2, [r0, #3]
    orr     r1, r2, r1, lsl #8
    bx      lr

/* Returns r0 = 1 if r1 is within DRAM (0x08000000..0x0BFFFFFF) or IRAM (0x22000000..0x2203FFFF), else 0. */
mon_is_ram_addr:
    sub     r2, r1, #0x08000000
    cmp     r2, #0x04000000
    movlo   r0, #1
    bxlo    lr
    sub     r2, r1, #0x22000000
    cmp     r2, #0x00040000
    movlo   r0, #1
    movhs   r0, #0
    bx      lr

mon_peek32:
    push    {r4, lr}
    add     r0, r0, #2
    bl      mon_read_be32           /* r1 = addr */
    ldr     r4, =0x0BF00000
    tst     r1, #3                  /* require 4-byte alignment */
    bne     mon_peek_rej
    ldr     r0, [r1]
    ldr     r2, =0x4B4F4E4D         /* "MNOK" */
    str     r2, [r4, #0x50]
    str     r0, [r4, #0x54]
    b       mon_ret8
mon_peek_rej:
    ldr     r2, =0x4A45524D         /* "MREJ" */
    mov     r0, #0
    str     r2, [r4, #0x50]
    str     r0, [r4, #0x54]
mon_ret8:
    add     r1, r4, #0x50
    mov     r2, #8
    pop     {r4, lr}
    b       rd_send_iovec

mon_poke32:
    push    {r4, r5, r6, r7, lr}
    mov     r7, r0                  /* save cdb_ptr */
    add     r0, r7, #2
    bl      mon_read_be32
    mov     r4, r1                  /* r4 = addr */
    add     r0, r7, #6
    bl      mon_read_be32
    mov     r5, r1                  /* r5 = val */

    tst     r4, #3                  /* require 4-byte alignment */
    bne     mon_poke_rej
    mov     r1, r4
    bl      mon_is_ram_addr
    cmp     r0, #0
    beq     mon_poke_rej

    /* Atomic write + ARM926EJ-S D-cache clean, WB drain, I-cache invalidate */
    mrs     r6, cpsr
    orr     r0, r6, #0xC0           /* mask IRQ + FIQ */
    msr     cpsr_c, r0
    str     r5, [r4]
mon_poke_dc:
    push    {r7, lr}
    bl      cave_dcache_clean_bounded
    pop     {r7, lr}
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4  /* drain write buffer */
    mcr     p15, 0, r0, c7, c5, 0   /* invalidate entire I-cache */
    msr     cpsr_c, r6              /* restore IRQ + FIQ */

    /* __TELEM_MON_POKE_BEGIN__ */
    /* Log EVT_MON_POKE (9, addr, val) */
    mov     r0, #9
    mov     r1, r4
    mov     r2, r5
    bl      log_event_fn
    /* __TELEM_MON_POKE_END__ */

    ldr     r4, =0x0BF00000
    ldr     r0, =0x4B4F4E4D         /* "MNOK" */
    str     r0, [r4, #0x50]
    b       mon_ret4

mon_set_arg:
    push    {r4, r5, r6, r7, lr}
    ldrb    r5, [r0, #2]            /* idx 0..3 */
    cmp     r5, #3
    bhi     mon_poke_rej
    add     r0, r0, #4
    bl      mon_read_be32           /* r1 = val */
    ldr     r4, =0x0BF00000
    add     r2, r4, #0x60
    str     r1, [r2, r5, lsl #2]
    ldr     r0, =0x4B4F4E4D         /* "MNOK" */
    str     r0, [r4, #0x50]
    b       mon_ret4

mon_poke_rej:
    ldr     r4, =0x0BF00000
    ldr     r0, =0x4A45524D         /* "MREJ" */
    str     r0, [r4, #0x50]
mon_ret4:
    add     r1, r4, #0x50
    mov     r2, #4
    pop     {r4, r5, r6, r7, lr}
    b       rd_send_iovec

mon_call:
    push    {r4, r5, r6, r7, r8, r9, r10, r11, ip, lr}
    add     r0, r0, #2
    bl      mon_read_be32
    mov     r4, r1                  /* r4 = target addr */

    /* Validate target addr: DRAM or IRAM; ARM 4-byte aligned, Thumb (bit 0 = 1) 2-byte aligned */
    bic     r1, r4, #1
    bl      mon_is_ram_addr
    cmp     r0, #0
    beq     mon_call_rej
    tst     r4, #1
    bne     mon_call_ok
    tst     r4, #2
    bne     mon_call_rej

mon_call_ok:
    ldr     r5, =0x0BF00000
    /* __TELEM_MON_CALL_BEGIN__ */
    ldr     r2, [r5, #0x60]         /* arg0 for log */
    mov     r0, #10                 /* EVT_MON_CALL */
    mov     r1, r4                  /* target addr */
    bl      log_event_fn
    /* __TELEM_MON_CALL_END__ */

    add     r6, r5, #0x60
    ldmia   r6, {r0, r1, r2, r3}
    blx     r4

    ldr     r5, =0x0BF00000
    ldr     r2, =0x4B4F4E4D         /* "MNOK" */
    str     r2, [r5, #0x50]
    str     r0, [r5, #0x54]
    b       mon_call_ret

mon_call_rej:
    ldr     r5, =0x0BF00000
    ldr     r2, =0x4A45524D         /* "MREJ" */
    mov     r0, #0
    str     r2, [r5, #0x50]
    str     r0, [r5, #0x54]

mon_call_ret:
    add     r1, r5, #0x50
    mov     r2, #8
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, ip, lr}
    b       rd_send_iovec
.ltorg
"""


NOR_RELEASE_DISPATCH_ASM = r"""    b       nor_dispatch"""

NOR_RELEASE_BODY_ASM = r"""
/* === NOR release commands (no debug monitor): read-only STAT, REBT (SWRCON), CRSH (test fault) === */
.org 0xF60
bds_nor_guard:
    /* Called from Bds stub @ IRAM 0x22029D60 (returns r0=0 to apply Snappy, r0!=0 to bypass to stock) */
    ldr     r0, =0x2203F900
    ldr     r1, =0x42434E54         /* 'BCNT' */
    ldr     r2, [r0, #0]
    cmp     r2, r1
    movne   r2, #0
    strne   r1, [r0, #0]
    strne   r2, [r0, #4]            /* boot_fail_count = 0 */
    ldr     r1, =0x00020401         /* build_id = 2.0.4 Snappy NOR 0.1 */
    str     r1, [r0, #12]
    /* Check Menu held at power-on (0x3C200018 WHEEL_RX: pkt&0xFF==0x1A && pkt&0x1000!=0) */
    ldr     r3, =0x3C200018
    ldr     r3, [r3]
    and     r2, r3, #0xFF
    cmp     r2, #0x1A
    bne     bng_no_menu
    tst     r3, #0x1000             /* Menu button bit 12 */
    movne   r1, #1                  /* bypass_state = 1 (Menu held) */
    bne     bng_bypass
bng_no_menu:
    /* Check 2-strike boot-loop counter */
    ldr     r2, [r0, #4]
    cmp     r2, #2
    movhs   r1, #2                  /* bypass_state = 2 (boot-loop guard) */
    bhs     bng_bypass
    add     r2, r2, #1
    str     r2, [r0, #4]            /* boot_fail_count++ (cleared once frame_seq >= 2) */
    mov     r1, #0
    str     r1, [r0, #8]            /* bypass_state = 0 (Snappy active) */
    mov     r0, #0
    bx      lr
bng_bypass:
    mov     r2, #0
    str     r2, [r0, #4]            /* reset boot_fail_count = 0 */
    str     r1, [r0, #8]            /* record bypass_state (1=Menu, 2=Loop) */
    mov     r0, r1
    bx      lr

nor_dispatch:
    cmp     r1, #0x54               /* 'T' = read-only NOR status (16 B from 0x2203F900) */
    beq     nor_stat
    cmp     r1, #0x42               /* 'B' = REBT (flush dirty prefs + SWRCON reboot) */
    ldreq   pc, =0x0BF80E80
    cmp     r1, #0x43               /* 'C' = deliberate bounded crash test (F7 43 52 53 48 21) */
    beq     nor_crsh
    b       rd_normal
nor_stat:
    ldr     r1, =0x2203F900         /* 16 B: magic('BCNT'), boot_fail_count, bypass_state, build_id */
    mov     r2, #16
    b       rd_send_iovec

nor_crsh:
    ldrb    r1, [r0, #2]
    cmp     r1, #0x52               /* 'R' */
    bne     rd_normal
    ldrb    r1, [r0, #3]
    cmp     r1, #0x53               /* 'S' */
    bne     rd_normal
    ldrb    r1, [r0, #4]
    cmp     r1, #0x48               /* 'H' */
    bne     rd_normal
    ldrb    r1, [r0, #5]
    cmp     r1, #0x21               /* '!' */
    bne     rd_normal
    b       crash_abort_hook        /* deliberate fault -> CRSH breadcrumb -> SWRCON reboot! */
.ltorg
"""

def assemble_arm_with_symbols(
    asm_src: str,
    base_va: int = 0,
    save_elf_path: Path | None = None,
) -> tuple[bytes, dict[str, int]]:
    with tempfile.TemporaryDirectory() as td:
        s = Path(td) / "s.S"
        o = Path(td) / "s.o"
        b = Path(td) / "s.bin"
        s.write_text(asm_src)
        subprocess.run(["arm-none-eabi-as", "-march=armv5te", "-EL", str(s), "-o", str(o)], check=True)
        if save_elf_path is not None:
            save_elf_path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["arm-none-eabi-ld", "-EL", "-nostdlib", f"-Ttext=0x{base_va:08X}", str(o), "-o", str(save_elf_path)],
                check=True,
            )
        nm_out = subprocess.run(["arm-none-eabi-nm", "-n", str(o)], capture_output=True, text=True, check=True).stdout
        syms: dict[str, int] = {}
        for ln in nm_out.splitlines():
            parts = ln.split()
            if len(parts) >= 3:
                name = parts[2]
                if name.startswith("$"):
                    continue
                syms[name] = base_va + int(parts[0], 16)
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(o), str(b)], check=True)
        return b.read_bytes(), syms


def assemble_arm(asm_src: str) -> bytes:
    raw, _ = assemble_arm_with_symbols(asm_src, 0)
    return raw


_ARM_REG_PAT = r"(?:r\d+|sl|fp|ip|sp|lr)"


def verify_abdb_guard_isolation(p_bytes: bytes, e_bytes: bytes, c_sources: list[tuple[str, str]], *, diag4_arm_end: int | None = None, typed_tail: list[tuple[int, int, str]] | None = None) -> int:
    """Build-time ABDB header collision & flash_guard_active write-isolation gate
    (Review 8 N1-a + Review 9 S2 + Review 10 S-2).
    Performs cross-blob fixed-point CFG dataflow + symbolic caller/unknown-base tracking across
    payload and ext_payload, and inspects all C sources to prove:
      1. ABDB header map covers 0x00..0xFF with zero overlaps and all boot-zeroed flags < 0xE0.
      2. Register state propagates across unconditional/conditional/backward/cross-blob branches & calls
         (never wiped on `b`).
      3. ZERO firmware instructions or C statements store overlapping flash_guard_active, and any store
         whose base cannot be proven safe (caller-set base with no visible mov targeting protected ABDB
         offsets, register-offset store on an unproven base, or unproven base inside an 0x0BF000xx code
         path) fails closed.
      4. Multi-word stmia in lcd_frame_hook (l1_desc) NEVER overlaps wdtcon_cfg, disk_mode_active,
         flash_guard_active, or wdt_armed_state.
    Returns total number of verified ABDB header store operations."""
    validate_abdb_header_map()
    guard_lo = ABDB_HDR_ADDR + ABDB_OFF_FLASH_GUARD
    guard_hi = guard_lo + 4
    protected_from_stm = (
        ("wdtcon_cfg", ABDB_HDR_ADDR + ABDB_OFF_WDTCON_CFG, ABDB_HDR_ADDR + ABDB_OFF_WDTCON_CFG + 4),
        ("disk_mode_active", ABDB_HDR_ADDR + ABDB_OFF_DISK_MODE, ABDB_HDR_ADDR + ABDB_OFF_DISK_MODE + 4),
        ("flash_guard_active", guard_lo, guard_hi),
        ("wdt_armed_state", ABDB_HDR_ADDR + ABDB_OFF_WDT_ARMED, ABDB_HDR_ADDR + ABDB_OFF_WDT_ARMED + 4),
    )
    protected_rel_ranges = (
        ("wdt/flash_guard [0x90..0xA0)", ABDB_OFF_WDTCON_CFG, ABDB_OFF_RESERVED_9C + 4),
        ("wdt/l1_desc [0xC8..0xE0)", ABDB_OFF_WDT_ARMED, ABDB_OFF_L1_DESC + ABDB_L1_DESC_SIZE),
    )
    _GP_REGS = ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "sl", "fp", "ip", "lr")
    _NON_ABDB_SENTINEL = 0xDEAD0000

    def _is_near_abdb(v: int) -> bool:
        return (ABDB_HDR_ADDR - 0x1000) <= v < (ABDB_HDR_ADDR + 0x1100)

    def _overlaps_protected_rel(rel_lo: int, rel_hi: int) -> str | None:
        for rname, plo, phi in protected_rel_ranges:
            if rel_lo < phi and rel_hi > plo:
                return rname
        return None

    # Partition ARM slices vs Thumb C region in e_bytes so Thumb code / runtime-state padding isn't misdecoded as ARM
    arm_slices: list[tuple[str, bytes, int]] = []
    if p_bytes:
        arm_slices.append(("payload", p_bytes, CAVE_VA))
    if e_bytes:
        if diag4_arm_end is not None:
            assert 0x0BF84800 < diag4_arm_end < EXT_DRAM_VA + len(e_bytes)
            arm_slices.append(("diag4_arm", e_bytes[0x4800:diag4_arm_end-EXT_DRAM_VA], EXT_DRAM_VA+0x4800))
        if len(e_bytes) > 0x18D0:
            arm_slices.append(("ext_payload", e_bytes[0x100:0x18D0], EXT_DRAM_VA + 0x100))
            assert e_bytes[0x4D00:0x4D00+len(TIMER_ROUTE_BLOB)] == TIMER_ROUTE_BLOB
            arm_slices.append(("native_timer", TIMER_ROUTE_BLOB, EXT_DRAM_VA+0x4D00))
            assert e_bytes[0x4D48:0x4D48+len(GROUPED_EARLY_BLOB)] == GROUPED_EARLY_BLOB
            arm_slices.append(("grouped_lookup", GROUPED_EARLY_BLOB, EXT_DRAM_VA+0x4D48))
            if typed_tail is not None:
                # The caller supplies an exhaustive, contiguous code/data map for
                # extension sections after the established C/diagnostic region.
                cursor = 0x5000
                for start, end, kind in typed_tail:
                    assert start == cursor and start < end <= len(e_bytes)
                    assert kind in ("arm", "data")
                    if kind == "arm":
                        assert start % 4 == end % 4 == 0
                        arm_slices.append((f"ext_typed_{start:x}", e_bytes[start:end], EXT_DRAM_VA + start))
                    cursor = end
                assert cursor == len(e_bytes)
            elif len(e_bytes) > 0x5800:
                arm_slices.append(("ext_prof_vidrec", e_bytes[0x5800:], EXT_DRAM_VA + 0x5800))
            # Verify Thumb C slice (0x0BF818D0..0x0BF85800) contains no unproven non-sp stores to protected ABDB offsets
            thumb_slice = e_bytes[0x18D0 : min(len(e_bytes), 0x5000 if typed_tail is not None else 0x5800)]
            timer_thumb_offset=0x4D00-0x18D0
            thumb_slice=thumb_slice[:timer_thumb_offset]+bytes(len(TIMER_ROUTE_BLOB))+thumb_slice[timer_thumb_offset+len(TIMER_ROUTE_BLOB):]
            grouped_early_offset=0x4D48-0x18D0
            grouped_early_len=len(GROUPED_EARLY_BLOB)
            thumb_slice=thumb_slice[:grouped_early_offset]+bytes(grouped_early_len)+thumb_slice[grouped_early_offset+grouped_early_len:]
            if diag4_arm_end is not None:
                thumb_slice = e_bytes[0x18D0:0x4800] + b"\0"*(diag4_arm_end-0x0BF84800) + e_bytes[diag4_arm_end-EXT_DRAM_VA:]
            if thumb_slice:
                with tempfile.NamedTemporaryFile(suffix=".bin") as tf_t:
                    tf_t.write(thumb_slice)
                    tf_t.flush()
                    dis_t = subprocess.check_output(
                        [
                            "arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm",
                            "-M", "force-thumb", "--adjust-vma=0x0BF818D0", tf_t.name,
                        ],
                        text=True,
                    )
                for tln in dis_t.splitlines():
                    mt = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]+)\s+(\S+)\s*(.*)$", tln)
                    if not mt:
                        continue
                    tpc = int(mt.group(1), 16)
                    tmn = mt.group(3).lower()
                    tops = mt.group(4).split("@")[0].split(";")[0].strip()
                    if tmn.startswith("str") and "[sp" not in tops:
                        m_ti = re.search(r"\[r\d+,\s*#(-?\d+|0x[0-9a-fA-F]+)\]", tops)
                        if m_ti:
                            toff = int(m_ti.group(1), 0)
                            twidth = 1 if tmn.startswith("strb") else (2 if tmn.startswith("strh") else 4)
                            if _overlaps_protected_rel(toff, toff + twidth):
                                raise SystemExit(
                                    f"ABDB HEADER GATE FAILED: ext_thumb @ 0x{tpc:08X} ({tmn} {tops}) "
                                    f"stores to protected ABDB offset +0x{toff:X}!"
                                )
        elif len(e_bytes) > 0x100 and e_bytes[:0x100] == (b"\x00" * 0x100):
            arm_slices.append(("ext_payload", e_bytes[0x100:], EXT_DRAM_VA + 0x100))
        else:
            arm_slices.append(("ext_payload", e_bytes, EXT_DRAM_VA))

    def _read_blob_u32(va: int) -> int | None:
        if p_bytes and CAVE_VA <= va <= CAVE_VA + len(p_bytes) - 4:
            return struct.unpack_from("<I", p_bytes, va - CAVE_VA)[0]
        if e_bytes and EXT_DRAM_VA <= va <= EXT_DRAM_VA + len(e_bytes) - 4:
            return struct.unpack_from("<I", e_bytes, va - EXT_DRAM_VA)[0]
        return None

    def _is_code_addr(va: int) -> bool:
        return any(s_base <= va < s_base + len(s_blob) for (_sl, s_blob, s_base) in arm_slices)

    def _is_rodata_addr(va: int) -> bool:
        return _is_code_addr(va)

    def _norm_concrete(v: int) -> int:
        v &= 0xFFFFFFFF
        if v == 0 or _is_near_abdb(v) or _is_code_addr(v) or v in (0x089CA638,):
            return v
        return _NON_ABDB_SENTINEL

    insns: dict[int, tuple[str, str, str, str]] = {}
    pool_vas: set[int] = set()
    branch_targets: set[int] = set()
    adr_targets: set[int] = set()
    slice_roots: list[int] = []

    for sl_label, sl_blob, sl_base in arm_slices:
        if not sl_blob:
            continue
        slice_roots.append(sl_base)
        with tempfile.NamedTemporaryFile(suffix=".bin") as tf:
            tf.write(sl_blob)
            tf.flush()
            dis = subprocess.check_output(
                ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm", f"--adjust-vma=0x{sl_base:08X}", tf.name],
                text=True,
            )
        for line in dis.splitlines():
            m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(\S+)\s*(.*)$", line)
            if not m:
                continue
            pc_va = int(m.group(1), 16)
            raw_hex = m.group(2)
            mnem = m.group(3).lower()
            ops = m.group(4).strip()
            insns[pc_va] = (sl_label, raw_hex, mnem, ops)
            m_lp = re.search(r"\[pc[^\]]*\]\s*(?:@|;)\s*0x([0-9a-fA-F]+)", ops)
            if mnem.startswith("ldr") and m_lp:
                pva = int(m_lp.group(1), 16)
                pool_vas.add(pva)
                pval = _read_blob_u32(pva)
                if pval is not None and _is_code_addr(pval):
                    branch_targets.add(pval)
            if mnem.startswith("b") and not mnem.startswith(("bic", "bkpt")):
                ops_c = ops.split("@")[0].split(";")[0].strip()
                m_bt = re.match(r"^0x([0-9a-fA-F]+)", ops_c)
                if m_bt:
                    bt_va = int(m_bt.group(1), 16)
                    if _is_code_addr(bt_va):
                        branch_targets.add(bt_va)
            if mnem.startswith(("add", "sub")):
                m_adr = re.match(rf"^({_ARM_REG_PAT}),\s*pc,\s*#(-?\d+|0x[0-9a-fA-F]+)", ops)
                if m_adr:
                    imm_a = int(m_adr.group(2), 0)
                    ava = (pc_va + 8 + (imm_a if mnem.startswith("add") else -imm_a)) & 0xFFFFFFFF
                    if _is_code_addr(ava):
                        adr_targets.add(ava)

    # Exclude literal pool slots and inline data tables (.asciz / ab_patch_table / pkey_remap_tbl) targeted by adr
    data_vas: set[int] = set(pool_vas)
    sorted_pcs = sorted(insns)
    in_data_run = False
    for pc_va in sorted_pcs:
        _lbl, raw_hex, mnem, ops = insns[pc_va]
        if pc_va in branch_targets and pc_va not in pool_vas:
            in_data_run = False
        elif pc_va in adr_targets and pc_va not in branch_targets:
            in_data_run = True
        if in_data_run:
            # Data run continues until an explicit branch/trampoline target or a function push prologue
            if pc_va not in adr_targets and mnem == "push":
                in_data_run = False
            else:
                data_vas.add(pc_va)
        elif raw_hex == "00000000":
            data_vas.add(pc_va)

    code_pcs = [pc for pc in sorted_pcs if pc not in data_vas]
    code_pc_set = set(code_pcs)

    def _make_entry_state() -> dict:
        return {
            "reg_addrs": {},
            "tainted_abdb": set(),
            "unk_offsets": {r: {0} for r in _GP_REGS},
            "unk_arb": set(),
            "unk_origin": {"r0": {"entry_r0"}, **{r: {"other_unk"} for r in _GP_REGS if r != "r0"}},
            "reg_max": {},
            "pending_cmp": None,
            "heap_ptr_reg": None,
            "pending_heap_cmp": None,
            "stack_slots": (),
            "abdb_seen": False,
        }

    def _clone_state(st: dict) -> dict:
        return {
            "reg_addrs": {k: set(v) for k, v in st["reg_addrs"].items()},
            "tainted_abdb": set(st["tainted_abdb"]),
            "unk_offsets": {k: set(v) for k, v in st["unk_offsets"].items()},
            "unk_arb": set(st["unk_arb"]),
            "unk_origin": {k: set(v) for k, v in st["unk_origin"].items()},
            "reg_max": dict(st["reg_max"]),
            "pending_cmp": st["pending_cmp"],
            "heap_ptr_reg": st["heap_ptr_reg"],
            "pending_heap_cmp": st["pending_heap_cmp"],
            "stack_slots": st["stack_slots"],
            "abdb_seen": bool(st["abdb_seen"]),
        }

    in_states: dict[int, dict] = {}
    worklist: list[int] = []

    def _merge_into(target_pc: int, incoming: dict) -> None:
        if target_pc not in code_pc_set:
            return
        cur = in_states.get(target_pc)
        if cur is None:
            in_states[target_pc] = _clone_state(incoming)
            worklist.append(target_pc)
            return
        changed = False
        for rk, rvs in incoming["reg_addrs"].items():
            if rvs:
                prev = cur["reg_addrs"].get(rk)
                if prev is None or not rvs.issubset(prev):
                    merged_v = (prev or set()) | rvs
                    if len([x for x in merged_v if _is_near_abdb(x)]) > 16:
                        cur["tainted_abdb"].add(rk)
                        cur["reg_addrs"].pop(rk, None)
                    else:
                        cur["reg_addrs"][rk] = merged_v
                    changed = True
        if not incoming["tainted_abdb"].issubset(cur["tainted_abdb"]):
            cur["tainted_abdb"] |= incoming["tainted_abdb"]
            changed = True
        for rk, uvs in incoming["unk_offsets"].items():
            if uvs:
                prev_u = cur["unk_offsets"].get(rk)
                if prev_u is None or not uvs.issubset(prev_u):
                    merged_u = (prev_u or set()) | uvs
                    if len(merged_u) > 8:
                        cur["unk_arb"].add(rk)
                        cur["unk_offsets"][rk] = {0}
                    else:
                        cur["unk_offsets"][rk] = merged_u
                    changed = True
        if not incoming["unk_arb"].issubset(cur["unk_arb"]):
            cur["unk_arb"] |= incoming["unk_arb"]
            changed = True
        for rk, ovs in incoming["unk_origin"].items():
            if ovs:
                prev_o = cur["unk_origin"].get(rk)
                if prev_o is None or not ovs.issubset(prev_o):
                    cur["unk_origin"][rk] = (prev_o or set()) | ovs
                    changed = True
        # Intersect reg_max on merge so an upper bound holds only if proven on ALL incoming paths!
        for rk in list(cur["reg_max"].keys()):
            if rk not in incoming["reg_max"]:
                del cur["reg_max"][rk]
                changed = True
            elif incoming["reg_max"][rk] > cur["reg_max"][rk]:
                cur["reg_max"][rk] = incoming["reg_max"][rk]
                changed = True
        if cur["pending_cmp"] != incoming["pending_cmp"]:
            cur["pending_cmp"] = None
        if cur["heap_ptr_reg"] != incoming["heap_ptr_reg"]:
            cur["heap_ptr_reg"] = None
        if cur["pending_heap_cmp"] != incoming["pending_heap_cmp"]:
            cur["pending_heap_cmp"] = None
        if cur["stack_slots"] != incoming["stack_slots"]:
            cur["stack_slots"] = ()
        if incoming["abdb_seen"] and not cur["abdb_seen"]:
            cur["abdb_seen"] = True
            changed = True
        if changed:
            worklist.append(target_pc)

    def _set_unknown(
        reg_addrs: dict[str, set[int]],
        tainted_abdb: set[str],
        unk_offsets: dict[str, set[int]],
        unk_arb: set[str],
        unk_origin: dict[str, set[str]],
        reg_max: dict[str, int],
        r: str,
        uncond: bool = True,
    ) -> None:
        if r == "sp" or r == "pc":
            return
        if uncond:
            reg_addrs.pop(r, None)
            tainted_abdb.discard(r)
            unk_arb.discard(r)
            unk_offsets[r] = {0}
            unk_origin[r] = {"other_unk"}
        else:
            unk_offsets[r] = unk_offsets.get(r, set()) | {0}
            unk_origin[r] = unk_origin.get(r, set()) | {"other_unk"}
        reg_max.pop(r, None)

    def _set_concrete(
        reg_addrs: dict[str, set[int]],
        tainted_abdb: set[str],
        unk_offsets: dict[str, set[int]],
        unk_arb: set[str],
        unk_origin: dict[str, set[str]],
        reg_max: dict[str, int],
        r: str,
        vals: set[int],
        uncond: bool,
    ) -> bool:
        seen_abdb = any(ABDB_HDR_ADDR <= (v & 0xFFFFFFFF) < ABDB_HDR_ADDR + 0x1000 for v in vals)
        norm_vals = {_norm_concrete(v) for v in vals}
        if uncond:
            reg_addrs[r] = norm_vals
            tainted_abdb.discard(r)
            unk_offsets.pop(r, None)
            unk_arb.discard(r)
            unk_origin.pop(r, None)
        else:
            reg_addrs[r] = reg_addrs.get(r, set()) | norm_vals
        reg_max.pop(r, None)
        return seen_abdb

    verified_store_sites: set[tuple[int, int]] = set()

    def _step_pc(pc_va: int) -> None:
        label, _raw_hex, mnem, ops = insns[pc_va]
        ops_clean = ops.split("@")[0].split(";")[0].strip()
        st = _clone_state(in_states[pc_va])
        reg_addrs = st["reg_addrs"]
        tainted_abdb = st["tainted_abdb"]
        unk_offsets = st["unk_offsets"]
        unk_arb = st["unk_arb"]
        unk_origin = st["unk_origin"]
        reg_max = st["reg_max"]
        pending_cmp = st["pending_cmp"]
        heap_ptr_reg = st["heap_ptr_reg"]
        pending_heap_cmp = st["pending_heap_cmp"]

        def _propagate_fallthrough() -> None:
            st["pending_cmp"] = pending_cmp
            st["heap_ptr_reg"] = heap_ptr_reg
            st["pending_heap_cmp"] = pending_heap_cmp
            if (pc_va + 4) in code_pc_set:
                _merge_into(pc_va + 4, st)

        # Unconditional & conditional branches / returns (NEVER wipe state across intra/cross-blob jumps!)
        if mnem in ("b", "bx") or mnem.startswith("bx"):
            is_uncond_br = mnem in ("b", "bx")
            st["pending_cmp"] = None
            st["pending_heap_cmp"] = None
            if mnem == "b":
                m_b = re.match(r"^0x([0-9a-fA-F]+)", ops_clean)
                if m_b:
                    _merge_into(int(m_b.group(1), 16), st)
                return
            m_bxr = re.match(rf"^({_ARM_REG_PAT})$", ops_clean)
            if m_bxr and m_bxr.group(1) != "lr":
                for tva in reg_addrs.get(m_bxr.group(1), set()):
                    if _is_code_addr(tva):
                        _merge_into(tva, st)
            if not is_uncond_br:
                _propagate_fallthrough()
            return

        if mnem.startswith("pop") and "pc" in ops_clean:
            if mnem != "pop":
                pending_cmp = None
                pending_heap_cmp = None
                _propagate_fallthrough()
            return

        # Subroutine calls: propagate callee-visible state into target AND clobber caller-saved regs on fallthrough
        if mnem in ("bl", "blx") or mnem.startswith(("bl",)):
            if not mnem.startswith(("ble", "blo", "bls", "blt")):
                callee_st = _clone_state(st)
                callee_st["pending_cmp"] = None
                callee_st["pending_heap_cmp"] = None
                callee_st["unk_offsets"]["lr"] = {0}
                callee_st["unk_origin"]["lr"] = {"other_unk"}
                callee_st["reg_addrs"].pop("lr", None)
                m_bl_imm = re.match(r"^0x([0-9a-fA-F]+)", ops_clean)
                m_bl_reg = re.match(rf"^({_ARM_REG_PAT})$", ops_clean)
                if m_bl_imm:
                    tva = int(m_bl_imm.group(1), 16)
                    if _is_code_addr(tva):
                        _merge_into(tva, callee_st)
                elif m_bl_reg:
                    for tva in reg_addrs.get(m_bl_reg.group(1), set()):
                        if _is_code_addr(tva):
                            _merge_into(tva, callee_st)
                for cr in ("r0", "r1", "r2", "r3", "ip", "lr"):
                    _set_unknown(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, cr, uncond=True)
                pending_cmp = None
                heap_ptr_reg = None
                pending_heap_cmp = None
                _propagate_fallthrough()
                return

        # Track cmp rIdx, #max OR cmp rReg, rHeapPtr followed by conditional branch
        m_cmp = re.match(rf"^({_ARM_REG_PAT}),\s*#(\d+|0x[0-9a-fA-F]+)$", ops_clean)
        if mnem == "cmp" and m_cmp:
            pending_cmp = (m_cmp.group(1), int(m_cmp.group(2), 0))
            pending_heap_cmp = None
            _propagate_fallthrough()
            return
        m_cmp_rr = re.match(rf"^({_ARM_REG_PAT}),\s*({_ARM_REG_PAT})$", ops_clean)
        if mnem == "cmp" and m_cmp_rr:
            r_lhs, r_rhs = m_cmp_rr.group(1), m_cmp_rr.group(2)
            pending_cmp = None
            if heap_ptr_reg is not None and r_rhs == heap_ptr_reg:
                pending_heap_cmp = r_lhs
            elif heap_ptr_reg is not None and r_lhs == heap_ptr_reg:
                pending_heap_cmp = r_rhs
            else:
                pending_heap_cmp = None
            _propagate_fallthrough()
            return

        if mnem.startswith("b") and not mnem.startswith(("bic", "bkpt")):
            m_bt = re.match(r"^0x([0-9a-fA-F]+)", ops_clean)
            br_st = _clone_state(st)
            br_st["pending_cmp"] = None
            br_st["pending_heap_cmp"] = None
            if m_bt:
                _merge_into(int(m_bt.group(1), 16), br_st)
            if mnem in ("bhi", "bhs", "bcs", "bgt", "bge") and pending_cmp is not None:
                idx_r, cmp_v = pending_cmp
                max_v = cmp_v if mnem in ("bhi", "bgt") else max(0, cmp_v - 1)
                if 0 <= max_v <= 4096:
                    reg_max[idx_r] = max_v
            if mnem == "beq" and pending_cmp is not None and pending_cmp[1] == 0:
                z_reg = pending_cmp[0]
                if z_reg in reg_addrs and 0 in reg_addrs[z_reg]:
                    rem_z = reg_addrs[z_reg] - {0}
                    if rem_z:
                        reg_addrs[z_reg] = rem_z
                    for prk, prvs in list(reg_addrs.items()):
                        if prk != z_reg and any(_is_rodata_addr((pv - 4) & 0xFFFFFFFF) and _read_blob_u32((pv - 4) & 0xFFFFFFFF) == 0 for pv in prvs):
                            reg_addrs[prk] = {
                                pv for pv in prvs
                                if not (_is_rodata_addr((pv - 4) & 0xFFFFFFFF) and _read_blob_u32((pv - 4) & 0xFFFFFFFF) == 0)
                            }
            if mnem == "bne" and pending_heap_cmp is not None:
                # Fallthrough proves r == main_heap ([0x089CA638]), strictly non-ABDB!
                _set_concrete(
                    reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max,
                    pending_heap_cmp, {_NON_ABDB_SENTINEL}, uncond=True,
                )
            pending_cmp = None
            pending_heap_cmp = None
            _propagate_fallthrough()
            return

        pending_cmp = None
        pending_heap_cmp = None

        # Track ldr(+cond) pc, [pc, #imm] @ 0xPOOL (cross-blob trampoline / indirect jump!)
        m_lit_pc = re.match(r"^pc,\s*\[pc[^\]]*\]\s*(?:@|;)\s*0x([0-9a-fA-F]+)", ops)
        if mnem.startswith("ldr") and m_lit_pc:
            pva = int(m_lit_pc.group(1), 16)
            pval = _read_blob_u32(pva)
            if pval is not None and _is_code_addr(pval):
                _merge_into(pval, st)
            if mnem != "ldr":
                _propagate_fallthrough()
            return

        # Track mov/movs(+cond) rDst, #imm OR rDst, rSrc (copy propagation!)
        if mnem.startswith("mov"):
            is_uncond = mnem in ("mov", "movs")
            m_mov_imm = re.match(rf"^({_ARM_REG_PAT}),\s*#(-?\d+|0x[0-9a-fA-F]+)$", ops_clean)
            if m_mov_imm:
                dst_r = m_mov_imm.group(1)
                imm_v = int(m_mov_imm.group(2), 0) & 0xFFFFFFFF
                if _set_concrete(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, {imm_v}, is_uncond):
                    st["abdb_seen"] = True
                if heap_ptr_reg == dst_r:
                    heap_ptr_reg = None
                _propagate_fallthrough()
                return
            m_mov_reg = re.match(rf"^({_ARM_REG_PAT}),\s*({_ARM_REG_PAT})$", ops_clean)
            if m_mov_reg:
                dst_r, src_r = m_mov_reg.group(1), m_mov_reg.group(2)
                src_set = set(reg_addrs.get(src_r, set()))
                src_taint = src_r in tainted_abdb
                src_uoffs = set(unk_offsets.get(src_r, set()))
                src_uarb = src_r in unk_arb
                src_uorig = set(unk_origin.get(src_r, set())) - {"entry_r0"}
                if src_uoffs or src_uarb:
                    src_uorig = src_uorig or {"other_unk"}
                if is_uncond:
                    if src_set:
                        reg_addrs[dst_r] = src_set
                    else:
                        reg_addrs.pop(dst_r, None)
                    if src_taint:
                        tainted_abdb.add(dst_r)
                    else:
                        tainted_abdb.discard(dst_r)
                    if src_uoffs:
                        unk_offsets[dst_r] = src_uoffs
                    else:
                        unk_offsets.pop(dst_r, None)
                    if src_uarb:
                        unk_arb.add(dst_r)
                    else:
                        unk_arb.discard(dst_r)
                    if src_uorig:
                        unk_origin[dst_r] = src_uorig
                    else:
                        unk_origin.pop(dst_r, None)
                    if src_r in reg_max:
                        reg_max[dst_r] = reg_max[src_r]
                    else:
                        reg_max.pop(dst_r, None)
                else:
                    if src_set:
                        reg_addrs[dst_r] = reg_addrs.get(dst_r, set()) | src_set
                    if src_taint:
                        tainted_abdb.add(dst_r)
                    if src_uoffs:
                        unk_offsets[dst_r] = unk_offsets.get(dst_r, set()) | src_uoffs
                    if src_uarb:
                        unk_arb.add(dst_r)
                    if src_uorig:
                        unk_origin[dst_r] = unk_origin.get(dst_r, set()) | src_uorig
                    reg_max.pop(dst_r, None)
                if heap_ptr_reg == dst_r:
                    heap_ptr_reg = None
                _propagate_fallthrough()
                return

        # Track ldr(+cond) rX, [pc, #imm] @ 0xPOOL
        m_lit = re.match(rf"^({_ARM_REG_PAT}),\s*\[pc[^\]]*\]\s*(?:@|;)\s*0x([0-9a-fA-F]+)", ops)
        if mnem.startswith("ldr") and not mnem.startswith(("ldrb", "ldrh", "ldrs", "ldrd")) and m_lit:
            dst_r = m_lit.group(1)
            pool_va = int(m_lit.group(2), 16)
            pool_val = _read_blob_u32(pool_va)
            if heap_ptr_reg == dst_r:
                heap_ptr_reg = None
            if mnem == "ldr":
                if pool_val is not None:
                    if _set_concrete(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, {pool_val}, True):
                        st["abdb_seen"] = True
                else:
                    _set_unknown(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, uncond=True)
            elif pool_val is not None:
                if _set_concrete(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, {pool_val}, False):
                    st["abdb_seen"] = True
            _propagate_fallthrough()
            return

        # Track add/sub/orr/bic rDst, rSrc, #imm OR rDst, rSrc, rOff[, lsl #sh]
        if mnem.startswith(("add", "sub", "orr", "bic")):
            is_uncond = mnem in ("add", "adds", "sub", "subs", "orr", "orrs", "bic", "bics")
            m_adr_pc = re.match(rf"^({_ARM_REG_PAT}),\s*pc,\s*#(-?\d+|0x[0-9a-fA-F]+)$", ops_clean)
            if m_adr_pc and mnem.startswith(("add", "sub")):
                dst_r = m_adr_pc.group(1)
                imm_pc = int(m_adr_pc.group(2), 0)
                ava = ((pc_va + 8 + imm_pc) if mnem.startswith("add") else (pc_va + 8 - imm_pc)) & 0xFFFFFFFF
                if _set_concrete(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, {ava}, is_uncond):
                    st["abdb_seen"] = True
                if heap_ptr_reg == dst_r:
                    heap_ptr_reg = None
                _propagate_fallthrough()
                return
            m_ari_imm = re.match(rf"^({_ARM_REG_PAT}),\s*({_ARM_REG_PAT}),\s*#(-?\d+|0x[0-9a-fA-F]+)$", ops_clean)
            if m_ari_imm:
                dst_r, src_r, imm_s = m_ari_imm.group(1), m_ari_imm.group(2), m_ari_imm.group(3)
                if dst_r == "sp":
                    st["stack_slots"] = ()
                    _propagate_fallthrough()
                    return
                imm_v = int(imm_s, 0)
                src_set = reg_addrs.get(src_r, set())
                new_set: set[int] = set()
                for bv in src_set:
                    if bv == _NON_ABDB_SENTINEL:
                        new_set.add(_NON_ABDB_SENTINEL)
                        continue
                    if mnem.startswith("add"):
                        nv = (bv + imm_v) & 0xFFFFFFFF
                    elif mnem.startswith("sub"):
                        nv = (bv - imm_v) & 0xFFFFFFFF
                    elif mnem.startswith("orr"):
                        nv = (bv | imm_v) & 0xFFFFFFFF
                    else:
                        nv = (bv & ~imm_v) & 0xFFFFFFFF
                    if ABDB_HDR_ADDR <= nv < ABDB_HDR_ADDR + 0x1000:
                        st["abdb_seen"] = True
                    new_set.add(_norm_concrete(nv))
                src_uoffs = unk_offsets.get(src_r, set())
                src_uarb = src_r in unk_arb
                new_uoffs: set[int] = set()
                new_uarb = src_uarb
                for uo in src_uoffs:
                    if mnem.startswith("add"):
                        new_uoffs.add((uo + imm_v) & 0xFFFFFFFF)
                    elif mnem.startswith("sub"):
                        new_uoffs.add((uo - imm_v) & 0xFFFFFFFF)
                    else:
                        new_uarb = True
                if len(new_uoffs) > 8:
                    new_uarb = True
                    new_uoffs = {0}
                new_uorig = (set(unk_origin.get(src_r, set())) - {"entry_r0"}) | ({"other_unk"} if (src_uoffs or src_uarb) else set())
                if is_uncond:
                    if new_set:
                        reg_addrs[dst_r] = new_set
                    else:
                        reg_addrs.pop(dst_r, None)
                    if src_r in tainted_abdb:
                        tainted_abdb.add(dst_r)
                    else:
                        tainted_abdb.discard(dst_r)
                    if new_uoffs:
                        unk_offsets[dst_r] = new_uoffs
                    else:
                        unk_offsets.pop(dst_r, None)
                    if new_uarb:
                        unk_arb.add(dst_r)
                    else:
                        unk_arb.discard(dst_r)
                    if new_uorig:
                        unk_origin[dst_r] = new_uorig
                    else:
                        unk_origin.pop(dst_r, None)
                else:
                    if new_set:
                        reg_addrs[dst_r] = reg_addrs.get(dst_r, set()) | new_set
                    if src_r in tainted_abdb:
                        tainted_abdb.add(dst_r)
                    if new_uoffs:
                        unk_offsets[dst_r] = unk_offsets.get(dst_r, set()) | new_uoffs
                    if new_uarb:
                        unk_arb.add(dst_r)
                    if new_uorig:
                        unk_origin[dst_r] = unk_origin.get(dst_r, set()) | new_uorig
                reg_max.pop(dst_r, None)
                if heap_ptr_reg == dst_r:
                    heap_ptr_reg = None
                _propagate_fallthrough()
                return

            m_ari_reg = re.match(
                rf"^({_ARM_REG_PAT}),\s*({_ARM_REG_PAT}),\s*({_ARM_REG_PAT})(?:,\s*lsl\s*#(\d+))?$",
                ops_clean,
            )
            if m_ari_reg:
                dst_r, src_r, off_r, sh_s = (
                    m_ari_reg.group(1),
                    m_ari_reg.group(2),
                    m_ari_reg.group(3),
                    m_ari_reg.group(4),
                )
                sh = int(sh_s) if sh_s else 0
                src_set = reg_addrs.get(src_r, set())
                off_set = reg_addrs.get(off_r, set())
                has_unk_in = (src_r in unk_offsets or src_r in unk_arb or off_r in unk_offsets or off_r in unk_arb)
                if src_r in tainted_abdb or off_r in tainted_abdb:
                    tainted_abdb.add(dst_r)
                    reg_addrs.pop(dst_r, None)
                    unk_offsets.pop(dst_r, None)
                    unk_arb.discard(dst_r)
                elif not (src_r in unk_offsets or src_r in unk_arb) and not (off_r in unk_offsets or off_r in unk_arb) and src_set and off_set and mnem.startswith(("add", "sub")) and (
                    any(_is_near_abdb(v) for v in src_set) or any(_is_near_abdb(v) for v in off_set)
                ):
                    comb = {
                        _norm_concrete(((v + (ov << sh)) if mnem.startswith("add") else (v - (ov << sh))) & 0xFFFFFFFF)
                        for v in src_set
                        for ov in off_set
                    }
                    reg_addrs[dst_r] = comb if is_uncond else (reg_addrs.get(dst_r, set()) | comb)
                    tainted_abdb.discard(dst_r)
                    if is_uncond:
                        unk_offsets.pop(dst_r, None)
                        unk_arb.discard(dst_r)
                        unk_origin.pop(dst_r, None)
                elif not (src_r in unk_offsets or src_r in unk_arb) and any(_is_near_abdb(v) for v in src_set) and off_r in reg_max and mnem.startswith("add"):
                    # Fast safe collapse for bounded ring-buffer offsets strictly above 0x0BF00100 (e.g. log_event_fn 0x0BF00100 + idx*16)
                    if reg_max[off_r] > 64 and all(v >= ABDB_HDR_ADDR + 0x100 for v in src_set) and sh <= 4:
                        comb = {_NON_ABDB_SENTINEL}
                    elif reg_max[off_r] <= 64:
                        comb = {
                            _norm_concrete((v + (idx << sh)) & 0xFFFFFFFF)
                            for v in src_set
                            for idx in range(reg_max[off_r] + 1)
                        }
                    else:
                        comb = set()
                    if comb:
                        reg_addrs[dst_r] = comb if is_uncond else (reg_addrs.get(dst_r, set()) | comb)
                        tainted_abdb.discard(dst_r)
                        if is_uncond:
                            unk_offsets.pop(dst_r, None)
                            unk_arb.discard(dst_r)
                            unk_origin.pop(dst_r, None)
                    else:
                        tainted_abdb.add(dst_r)
                        reg_addrs.pop(dst_r, None)
                elif any(_is_near_abdb(v) for v in src_set) or any(_is_near_abdb(v) for v in off_set):
                    tainted_abdb.add(dst_r)
                    reg_addrs.pop(dst_r, None)
                else:
                    if is_uncond:
                        reg_addrs.pop(dst_r, None)
                        tainted_abdb.discard(dst_r)
                        if has_unk_in:
                            unk_offsets[dst_r] = {0}
                            unk_arb.add(dst_r)
                            unk_origin[dst_r] = {"other_unk"}
                    elif has_unk_in:
                        unk_offsets[dst_r] = unk_offsets.get(dst_r, set()) | {0}
                        unk_arb.add(dst_r)
                        unk_origin[dst_r] = unk_origin.get(dst_r, set()) | {"other_unk"}
                reg_max.pop(dst_r, None)
                if heap_ptr_reg == dst_r:
                    heap_ptr_reg = None
                _propagate_fallthrough()
                return

        # Check single/double-register stores: str/strb/strh/strd(+cond)
        if mnem.startswith("str"):
            m_br = re.search(rf"\[({_ARM_REG_PAT})\b([^\]]*)\](.*)$", ops_clean)
            if m_br:
                b_reg = m_br.group(1)
                inside = m_br.group(2).strip()
                post = m_br.group(3).strip()
                width = 8 if mnem.startswith("strd") else (1 if mnem.startswith("strb") else (2 if mnem.startswith("strh") else 4))
                extra_regs = re.findall(rf"\b({_ARM_REG_PAT})\b", f"{inside} {post}")
                if b_reg == "sp" and not extra_regs:
                    _propagate_fallthrough()
                    return
                if b_reg in tainted_abdb or any(er in tainted_abdb for er in extra_regs):
                    raise SystemExit(
                        f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                        f"stores via unproven register-derived ABDB pointer!"
                    )
                m_in_imm = re.match(r"^,\s*#(-?\d+|0x[0-9a-fA-F]+)$", inside) if inside else None
                m_post_imm = re.match(r"^,\s*#(-?\d+|0x[0-9a-fA-F]+)$", post) if (post and post != "!") else None
                is_imm_form = (not inside or m_in_imm is not None) and (not post or post == "!" or m_post_imm is not None)
                off_v = int(m_in_imm.group(1), 0) if m_in_imm else 0

                b_vals = set(reg_addrs.get(b_reg, set()))
                if b_vals:
                    if is_imm_form:
                        for b_val in sorted(b_vals):
                            target_va = (b_val + off_v) & 0xFFFFFFFF
                            if ABDB_HDR_ADDR <= target_va < ABDB_HDR_ADDR + 0x100:
                                verified_store_sites.add((pc_va, target_va))
                                if target_va < guard_hi and target_va + width > guard_lo:
                                    raise SystemExit(
                                        f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                        f"stores to [0x{target_va:08X}..+0x{width:X}), colliding with flash_guard_active "
                                        f"[0x{guard_lo:08X}..0x{guard_hi:08X})!"
                                    )
                        if post == "!" and m_in_imm:
                            reg_addrs[b_reg] = {_norm_concrete((bv + off_v) & 0xFFFFFFFF) for bv in b_vals}
                        elif m_post_imm:
                            post_v = int(m_post_imm.group(1), 0)
                            reg_addrs[b_reg] = {_norm_concrete((bv + post_v) & 0xFFFFFFFF) for bv in b_vals}
                    elif any(_is_near_abdb(bv) for bv in b_vals) or any(
                        any(_is_near_abdb(iv) for iv in reg_addrs.get(er, set())) for er in extra_regs
                    ):
                        # Register-offset store on a known ABDB base: ONLY allow if index register has a
                        # proven cmp/bhi bound AND every slot in 0..max_idx lies safely inside ABDB_HDR outside guard!
                        m_reg_idx = (
                            re.match(rf"^,\s*({_ARM_REG_PAT})(?:,\s*lsl\s*#(\d+))?$", inside)
                            if not post
                            else None
                        )
                        if m_reg_idx and m_reg_idx.group(1) in reg_max and reg_max[m_reg_idx.group(1)] <= 64 and any(_is_near_abdb(bv) for bv in b_vals):
                            idx_r = m_reg_idx.group(1)
                            sh = int(m_reg_idx.group(2)) if m_reg_idx.group(2) else 0
                            for b_val in sorted(b_vals):
                                for idx_v in range(reg_max[idx_r] + 1):
                                    target_va = (b_val + (idx_v << sh)) & 0xFFFFFFFF
                                    if not (ABDB_HDR_ADDR <= target_va and target_va + width <= ABDB_HDR_ADDR + 0x100):
                                        raise SystemExit(
                                            f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                            f"bounded index reaches outside ABDB header (0x{target_va:08X})!"
                                        )
                                    verified_store_sites.add((pc_va, target_va))
                                    if target_va < guard_hi and target_va + width > guard_lo:
                                        raise SystemExit(
                                            f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                            f"bounded index stores to [0x{target_va:08X}..+0x{width:X}), colliding with "
                                            f"flash_guard_active [0x{guard_lo:08X}..0x{guard_hi:08X})!"
                                        )
                        else:
                            raise SystemExit(
                                f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                f"unproven register-offset store on ABDB base {[hex(x) for x in sorted(b_vals)]}!"
                            )
                elif any(any(_is_near_abdb(iv) for iv in reg_addrs.get(er, set())) for er in extra_regs):
                    raise SystemExit(
                        f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                        f"unproven swapped register-offset store on ABDB index register {extra_regs}!"
                    )

                # Review 10 S-2: Fail closed on unproven / caller-set base registers!
                if b_reg in unk_offsets or b_reg in unk_arb:
                    if not is_imm_form:
                        raise SystemExit(
                            f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                            f"register-offset store through unproven base {b_reg}!"
                        )
                    for uo in sorted(unk_offsets.get(b_reg, {0})):
                        eff_lo = (uo + off_v) & 0xFFFFFFFF
                        hit_prot = _overlaps_protected_rel(eff_lo, eff_lo + width)
                        if hit_prot is not None:
                            raise SystemExit(
                                f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                f"stores through unproven/caller base {b_reg} at +0x{eff_lo:X}..+0x{eff_lo + width:X} "
                                f"overlapping protected ABDB {hit_prot}!"
                            )
                    b_orig = unk_origin.get(b_reg, set())
                    live_abdb_ctx = (
                        bool(tainted_abdb)
                        or any(any(_is_near_abdb(v) for v in rvs) for rvs in reg_addrs.values())
                        or any(bool(ov & {"caller_abdb", "abdb_loaded"}) for ov in unk_origin.values())
                    )
                    if live_abdb_ctx or "caller_abdb" in b_orig or "abdb_loaded" in b_orig:
                        has_separate_concrete_abdb = any(
                            rk != b_reg and any(ABDB_HDR_ADDR <= v < ABDB_HDR_ADDR + 0x1000 for v in rvs)
                            for rk, rvs in reg_addrs.items()
                        )
                        is_safe_entry_arg0 = (
                            b_reg == "r0"
                            and b_orig == {"entry_r0"}
                            and b_reg not in unk_arb
                            and not post
                            and has_separate_concrete_abdb
                        )
                        if not is_safe_entry_arg0:
                            raise SystemExit(
                                f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                f"unproven base register {b_reg} in 0x0BF000xx code path!"
                            )
                    if post == "!" and m_in_imm and b_reg in unk_offsets:
                        unk_offsets[b_reg] = {(uo + off_v) & 0xFFFFFFFF for uo in unk_offsets[b_reg]}
                        unk_origin[b_reg] = (set(b_orig) - {"entry_r0"}) | {"other_unk"}
                    elif m_post_imm and b_reg in unk_offsets:
                        pv = int(m_post_imm.group(1), 0)
                        unk_offsets[b_reg] = {(uo + pv) & 0xFFFFFFFF for uo in unk_offsets[b_reg]}
                        unk_origin[b_reg] = (set(b_orig) - {"entry_r0"}) | {"other_unk"}
            _propagate_fallthrough()
            return

        # Check multi-register stores: stm/stmia/stmib/stmda/stmdb rBase(!), {regs}
        if mnem.startswith("stm"):
            m_stm = re.match(rf"^({_ARM_REG_PAT})(!?),\s*\{{([^}}]+)\}}", ops_clean)
            if m_stm:
                b_reg, wb_bang, reg_list_s = m_stm.group(1), m_stm.group(2), m_stm.group(3)
                if b_reg == "sp":
                    _propagate_fallthrough()
                    return
                if b_reg in tainted_abdb:
                    raise SystemExit(
                        f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                        f"multi-word store via unproven register-derived ABDB pointer {b_reg}!"
                    )
                n_regs = len([x for x in reg_list_s.split(",") if x.strip()])

                def _stm_span(base_v: int) -> tuple[int, int]:
                    if "db" in mnem or "fd" in mnem:
                        return base_v - 4 * n_regs, base_v
                    if "da" in mnem or "ed" in mnem:
                        return base_v - 4 * n_regs + 4, base_v + 4
                    if "ib" in mnem or "fa" in mnem:
                        return base_v + 4, base_v + 4 * n_regs + 4
                    return base_v, base_v + 4 * n_regs

                b_vals = set(reg_addrs.get(b_reg, set()))
                if b_vals:
                    for b_val in sorted(b_vals):
                        s_lo, s_hi = _stm_span(b_val)
                        if s_lo < ABDB_HDR_ADDR + 0x100 and s_hi > ABDB_HDR_ADDR:
                            verified_store_sites.add((pc_va, s_lo))
                            for pname, p_lo, p_hi in protected_from_stm:
                                if s_lo < p_hi and s_hi > p_lo:
                                    raise SystemExit(
                                        f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                        f"writes [0x{s_lo:08X}..0x{s_hi:08X}), colliding with {pname} "
                                        f"[0x{p_lo:08X}..0x{p_hi:08X})!"
                                    )
                    if wb_bang:
                        delta = -4 * n_regs if ("db" in mnem or "fd" in mnem or "da" in mnem or "ed" in mnem) else 4 * n_regs
                        reg_addrs[b_reg] = {_norm_concrete((bv + delta) & 0xFFFFFFFF) for bv in b_vals}

                if b_reg in unk_offsets or b_reg in unk_arb:
                    b_orig = unk_origin.get(b_reg, set())
                    live_abdb_stm = (
                        bool(tainted_abdb)
                        or any(any(_is_near_abdb(v) for v in rvs) for rvs in reg_addrs.values())
                        or any(bool(ov & {"caller_abdb", "abdb_loaded"}) for ov in unk_origin.values())
                    )
                    if live_abdb_stm or "caller_abdb" in b_orig or "abdb_loaded" in b_orig:
                        raise SystemExit(
                            f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                            f"multi-word store through unproven base {b_reg}!"
                        )
                    for uo in sorted(unk_offsets.get(b_reg, {0})):
                        u_lo, u_hi = _stm_span(uo)
                        hit_prot = _overlaps_protected_rel(u_lo & 0xFFFFFFFF, u_hi & 0xFFFFFFFF)
                        if hit_prot is not None:
                            raise SystemExit(
                                f"ABDB HEADER GATE FAILED: {label} @ 0x{pc_va:08X} ({mnem} {ops_clean}) "
                                f"multi-word store through unproven base {b_reg} overlapping {hit_prot}!"
                            )
            _propagate_fallthrough()
            return

        # Track ldr from [rUnk, #prot_off] (marks caller-supplied ABDB pointer + enters 0x0BF000xx path)
        # and ldr rDst, [rHeapSym] (0x089CA638 main_heap pointer load)
        if mnem.startswith("ldr"):
            m_ldr_m = re.match(rf"^({_ARM_REG_PAT}),\s*\[({_ARM_REG_PAT})\b([^\]]*)\](.*)$", ops_clean)
            if m_ldr_m:
                dst_r, lb_reg, l_in, l_post = m_ldr_m.group(1), m_ldr_m.group(2), m_ldr_m.group(3).strip(), m_ldr_m.group(4).strip()
                m_li = re.match(r"^,\s*#(-?\d+|0x[0-9a-fA-F]+)$", l_in) if l_in else None
                loff = int(m_li.group(1), 0) if m_li else 0
                if (lb_reg in unk_offsets or lb_reg in unk_arb) and lb_reg != "sp" and m_li:
                    if _overlaps_protected_rel(loff & 0xFFFFFFFF, (loff & 0xFFFFFFFF) + 4) is not None:
                        st["abdb_seen"] = True
                        unk_origin[lb_reg] = unk_origin.get(lb_reg, set()) | {"caller_abdb"}
                loaded_main_heap = (
                    mnem == "ldr"
                    and not l_in
                    and not l_post
                    and reg_addrs.get(lb_reg) == {0x089CA638}
                    and lb_reg not in unk_offsets
                )
                loaded_rodata_vals: set[int] | None = None
                if (
                    mnem == "ldr"
                    and not l_in
                    and lb_reg in reg_addrs
                    and lb_reg not in unk_offsets
                    and lb_reg not in unk_arb
                    and len(reg_addrs[lb_reg]) <= 48
                    and all(_is_rodata_addr(bv) for bv in reg_addrs[lb_reg])
                ):
                    rvals = {_read_blob_u32(bv) for bv in reg_addrs[lb_reg]}
                    if None not in rvals:
                        loaded_rodata_vals = {int(x) for x in rvals if x is not None}
                if l_post and lb_reg != "sp" and lb_reg != dst_r:
                    m_lpi = re.match(r"^,\s*#(-?\d+|0x[0-9a-fA-F]+)$", l_post) if l_post != "!" else m_li
                    if m_lpi and lb_reg in reg_addrs:
                        dlt = int(m_lpi.group(1), 0)
                        reg_addrs[lb_reg] = {_norm_concrete((bv + dlt) & 0xFFFFFFFF) for bv in reg_addrs[lb_reg]}
                ldr_from_abdb = (
                    any(_is_near_abdb(v) for v in reg_addrs.get(lb_reg, set()))
                    or bool(unk_origin.get(lb_reg, set()) & {"caller_abdb", "abdb_loaded"})
                )
                if loaded_rodata_vals is not None:
                    if _set_concrete(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, loaded_rodata_vals, True):
                        st["abdb_seen"] = True
                else:
                    _set_unknown(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, uncond=(mnem in ("ldr", "ldrb", "ldrh", "ldrsb", "ldrsh")))
                    if ldr_from_abdb and dst_r not in ("sp", "pc"):
                        unk_origin[dst_r] = unk_origin.get(dst_r, set()) | {"abdb_loaded"}
                if loaded_main_heap:
                    heap_ptr_reg = dst_r
                elif heap_ptr_reg == dst_r:
                    heap_ptr_reg = None
                _propagate_fallthrough()
                return

        # Track stack push/pop save-restore (preserves entry_r0 across mon_hang push/pop AND catches push/pop ABDB smuggling!)
        if mnem == "push":
            m_push = re.search(r"\{([^}]+)\}", ops_clean)
            if m_push:
                pushed = tuple(
                    (
                        frozenset(reg_addrs.get(rn, set())),
                        rn in tainted_abdb,
                        frozenset(unk_offsets.get(rn, set())),
                        rn in unk_arb,
                        frozenset(unk_origin.get(rn, set())),
                    )
                    for rn in (x.strip() for x in m_push.group(1).split(",") if x.strip())
                )
                st["stack_slots"] = (pushed + st["stack_slots"])[:16]
            _propagate_fallthrough()
            return

        # Invalidate destination register(s) on any other write (ldm/pop/mvn/rsb/etc.)
        if mnem.startswith(("ldm", "pop")):
            m_ldm = re.search(r"\{([^}]+)\}", ops_clean)
            if m_ldm:
                pop_regs = [rr.strip() for rr in m_ldm.group(1).split(",") if rr.strip()]
                if mnem == "pop" and len(st["stack_slots"]) >= len(pop_regs):
                    popped = st["stack_slots"][: len(pop_regs)]
                    st["stack_slots"] = st["stack_slots"][len(pop_regs) :]
                    for rn, (sv_a, sv_t, sv_uo, sv_ua, sv_or) in zip(pop_regs, popped):
                        if rn in ("sp", "pc"):
                            continue
                        if sv_a:
                            reg_addrs[rn] = set(sv_a)
                        else:
                            reg_addrs.pop(rn, None)
                        if sv_t:
                            tainted_abdb.add(rn)
                        else:
                            tainted_abdb.discard(rn)
                        if sv_uo:
                            unk_offsets[rn] = set(sv_uo)
                        else:
                            unk_offsets.pop(rn, None)
                        if sv_ua:
                            unk_arb.add(rn)
                        else:
                            unk_arb.discard(rn)
                        if sv_or:
                            unk_origin[rn] = set(sv_or)
                        else:
                            unk_origin.pop(rn, None)
                        reg_max.pop(rn, None)
                        if heap_ptr_reg == rn:
                            heap_ptr_reg = None
                else:
                    if mnem.startswith("pop"):
                        st["stack_slots"] = ()
                    for rn in pop_regs:
                        _set_unknown(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, rn, uncond=True)
                        if heap_ptr_reg == rn:
                            heap_ptr_reg = None
            _propagate_fallthrough()
            return
        m_dst = re.match(rf"^({_ARM_REG_PAT}),", ops_clean)
        if m_dst and not mnem.startswith(("cmp", "cmn", "tst", "teq", "msr", "mcr")):
            dst_r = m_dst.group(1)
            _set_unknown(reg_addrs, tainted_abdb, unk_offsets, unk_arb, unk_origin, reg_max, dst_r, uncond=True)
            if heap_ptr_reg == dst_r:
                heap_ptr_reg = None
        _propagate_fallthrough()

    # Seed slice roots first so cross-blob callees (ext_boot_wdt_check, ext_fiq_test_count, ext_early_boot_init)
    # receive exact caller state before scanning remaining hook entry islands!
    for root_pc in slice_roots:
        if root_pc in code_pc_set and root_pc not in in_states and insns[root_pc][1] != "e1a00000":
            _merge_into(root_pc, _make_entry_state())
            while worklist:
                _step_pc(worklist.pop())
    for pc_va in code_pcs:
        if pc_va not in in_states and insns[pc_va][1] != "e1a00000":
            _merge_into(pc_va, _make_entry_state())
            while worklist:
                _step_pc(worklist.pop())

    n_st = len(verified_store_sites)
    guard_word_idx = ABDB_OFF_FLASH_GUARD // 4
    for sname, stxt in c_sources:
        if (
            re.search(rf"\b0x0bf00000\w*\s*\+\s*0x0*{ABDB_OFF_FLASH_GUARD:x}\b", stxt, re.I)
            or (f"0x{guard_lo:08X}".lower() in stxt.lower())
            or re.search(r"=\s*(?:\([^)]*\)\s*)?\babdb\b", stxt)
        ):
            raise SystemExit(f"ABDB HEADER GATE FAILED: {sname} references/aliases flash_guard_active 0x{guard_lo:08X}!")
        for m_cw in re.finditer(r"\babdb\s*\[\s*([^\]]+?)\s*\]\s*(?:=(?!=)|[+\-*/%&|^]=|\+\+|--)", stxt):
            idx_tok = m_cw.group(1).strip()
            try:
                c_idx = int(idx_tok, 0)
            except ValueError:
                raise SystemExit(
                    f"ABDB HEADER GATE FAILED: {sname} writes abdb[{idx_tok}] via unproven variable offset!"
                )
            if c_idx == guard_word_idx:
                raise SystemExit(
                    f"ABDB HEADER GATE FAILED: {sname} writes flash_guard_active abdb[{idx_tok}] (0x{guard_lo:08X})!"
                )
        # Also catch any C pointer variable initialized to 0x0BF00000 / ABDB_HDR_ADDR under any identifier!
        for m_cp in re.finditer(r"\*\s*([A-Za-z_]\w*)\s*=\s*(?:\([^;]*\)\s*)?(?:0x0bf00000\w*|ABDB_HDR_ADDR)\b", stxt, re.I):
            pname_c = m_cp.group(1)
            if pname_c == "abdb":
                continue
            if re.search(rf"=\s*(?:\([^)]*\)\s*)?\b{re.escape(pname_c)}\b", stxt):
                raise SystemExit(f"ABDB HEADER GATE FAILED: {sname} aliases ABDB pointer {pname_c}!")
            for m_pw in re.finditer(rf"\b{re.escape(pname_c)}\s*\[\s*([^\]]+?)\s*\]\s*(?:=(?!=)|[+\-*/%&|^]=|\+\+|--)", stxt):
                pidx_tok = m_pw.group(1).strip()
                try:
                    p_idx = int(pidx_tok, 0)
                except ValueError:
                    raise SystemExit(
                        f"ABDB HEADER GATE FAILED: {sname} writes {pname_c}[{pidx_tok}] via unproven variable offset!"
                    )
                if p_idx == guard_word_idx:
                    raise SystemExit(
                        f"ABDB HEADER GATE FAILED: {sname} writes flash_guard_active {pname_c}[{pidx_tok}] (0x{guard_lo:08X})!"
                    )
    print(
        f"ABDB header isolation gate OK: {n_st} header store(s) verified; "
        f"flash_guard_active @ 0x{guard_lo:08X} (+0x{ABDB_OFF_FLASH_GUARD:02X}) write-isolated from firmware & l1_desc (+0x{ABDB_OFF_L1_DESC:02X}..+0x{ABDB_OFF_L1_DESC + ABDB_L1_DESC_SIZE - 1:02X})"
    )
    return n_st


def verify_runtime_watchdog(p_bytes: bytes, e_bytes: bytes, patch_list: list, bundle: str = "snappy", stage_markers: bool = False, rc2: bool = False) -> None:
    """Build-time Runtime Hardware Watchdog gate (Layer 1 Timer H FIQ + Layer 2 HW WDT + S1 wdtcon_cfg boot init)."""
    if not e_bytes:
        raise SystemExit("WATCHDOG GATE FAILED: ext_payload is empty (missing hw_wdt_arm/feed/disarm)!")
    patch_offs = {off: new for (off, _orig, new, _desc) in patch_list}
    fiq_off = 0x0802DD70 - 0x08000000 + 0xAED8
    if fiq_off not in patch_offs:
        raise SystemExit("WATCHDOG GATE FAILED: FIQ handler 0x0802DD70 is not patched to crash_exc_fiq!")
    if UI_TIMER_START_FILE_OFF not in patch_offs:
        raise SystemExit("WATCHDOG GATE FAILED: UI_TIMER_START_VA (0x082872F4) is not patched to emit UI heartbeat [0x0BF000B8]!")
    if DVFS_TICK_FILE_OFF not in patch_offs:
        raise SystemExit("WATCHDOG GATE FAILED: DVFS_TICK_VA (100 ms poll_tick_hook) is not patched!")
    if HEAP_LIMIT_FILE_OFF not in patch_offs:
        raise SystemExit("WATCHDOG GATE FAILED: HEAP_LIMIT_VA (0x0804B444 -> ext_early_boot_init) is not patched!")

    def _dis(blob: bytes, base: int) -> dict[int, tuple[str, str]]:
        with tempfile.NamedTemporaryFile(suffix=".bin") as tf:
            tf.write(blob)
            tf.flush()
            out = subprocess.check_output(
                ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm", f"--adjust-vma=0x{base:08X}", tf.name],
                text=True,
            )
        d = {}
        for ln in out.splitlines():
            m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]+)\s+(\S+)\s*(.*)$", ln)
            if m:
                d[int(m.group(1), 16)] = (m.group(3), m.group(4))
        return d

    def _word_at(va: int) -> int | None:
        if CAVE_VA <= va and va + 4 <= CAVE_VA + len(p_bytes):
            return struct.unpack_from("<I", p_bytes, va - CAVE_VA)[0]
        if EXT_DRAM_VA <= va and va + 4 <= EXT_DRAM_VA + len(e_bytes):
            return struct.unpack_from("<I", e_bytes, va - EXT_DRAM_VA)[0]
        return None

    insns = {}
    insns.update(_dis(p_bytes, CAVE_VA))
    insns.update(_dis(e_bytes, EXT_DRAM_VA))

    def _collect_lits_and_calls(start_va: int, max_insns: int = 128) -> tuple[set[int], set[int]]:
        lits: set[int] = set()
        calls: set[int] = set()
        reg_lit: dict[str, int] = {}
        visited: set[int] = set()
        q = [start_va]
        while q:
            va = q.pop(0)
            if va in visited:
                continue
            visited.add(va)
            cur = va
            for _ in range(max_insns):
                if cur not in insns:
                    break
                mnem, ops = insns[cur]
                if mnem == "mov":
                    mm = re.search(r"#(-?\d+)", ops)
                    if mm:
                        lits.add(int(mm.group(1)) & 0xFFFFFFFF)
                elif mnem == "ldr":
                    ml = re.match(r"^(r\d+|sl|fp|ip|pc),\s*\[pc.*@\s*0x([0-9a-f]+)", ops)
                    if ml:
                        pw = _word_at(int(ml.group(2), 16))
                        if pw is not None:
                            lits.add(pw)
                            if ml.group(1) == "pc":
                                calls.add(pw)
                                if (CAVE_VA <= pw < CAVE_VA + len(p_bytes)) or (EXT_DRAM_VA <= pw < EXT_DRAM_VA + len(e_bytes)):
                                    q.append(pw)
                                break
                            reg_lit[ml.group(1)] = pw
                elif mnem in ("bl", "blx", "b", "beq", "bne", "bhs", "blo", "bcs", "bcc", "bhi", "bls"):
                    op0 = ops.split()[0].rstrip(",") if ops else ""
                    tgt = int(op0, 16) if op0.startswith("0x") else reg_lit.get(op0)
                    if tgt is not None:
                        calls.add(tgt)
                        if (CAVE_VA <= tgt < CAVE_VA + len(p_bytes)) or (EXT_DRAM_VA <= tgt < EXT_DRAM_VA + len(e_bytes)):
                            q.append(tgt)
                    if mnem == "b":
                        break
                elif (mnem == "bx" and "lr" in ops) or (mnem == "pop" and "pc" in ops):
                    break
                cur += 4
        return lits, calls

    EXT_EARLY_BOOT_VA = EXT_DRAM_VA + 0x0C18
    HW_ARM_VA = EXT_DRAM_VA + 0x1554
    HW_FEED_VA = EXT_DRAM_VA + 0x15D8
    HW_DISARM_VA = EXT_DRAM_VA + 0x15FC

    # Review 9 S1: Verify ABDB_DEFAULT_WDTCON_CFG enables WDT (bit 20) with non-zero prescaler/clock-select
    # (> 10 s backstop, never immediate-reset 0x00100000 or 0xA5 disable), that heap_limit_hook (CAVE_VA + 0x7F0)
    # reaches ext_early_boot_init (0x0BF80C18), and that ext_early_boot_init stores it to [0x0BF00000 + ABDB_OFF_WDTCON_CFG]!
    if (
        (ABDB_DEFAULT_WDTCON_CFG & 0x00100000) == 0
        or (ABDB_DEFAULT_WDTCON_CFG & 0x000FF000) == 0
        or (ABDB_DEFAULT_WDTCON_CFG & 0xFF) == 0xA5
    ):
        raise SystemExit(
            f"WATCHDOG GATE FAILED: invalid ABDB_DEFAULT_WDTCON_CFG=0x{ABDB_DEFAULT_WDTCON_CFG:08X} "
            "(must set WDT_ENABLE 0x100000 and non-zero prescale/clock-select bits)!"
        )
    _hl_lits, _hl_calls = _collect_lits_and_calls(CAVE_VA + 0x7F0, max_insns=64 if stage_markers else 16)
    if EXT_EARLY_BOOT_VA not in _hl_calls:
        raise SystemExit(
            f"WATCHDOG GATE FAILED: heap_limit_hook does NOT reach ext_early_boot_init (0x{EXT_EARLY_BOOT_VA:08X})!"
        )
    _ebi_lits, _ = _collect_lits_and_calls(EXT_EARLY_BOOT_VA, max_insns=16)
    if ABDB_HDR_ADDR not in _ebi_lits or (0 if (stage_markers or rc2) else ABDB_DEFAULT_WDTCON_CFG) not in _ebi_lits:
        raise SystemExit(
            f"WATCHDOG GATE FAILED: ext_early_boot_init missing ABDB_HDR_ADDR or ABDB_DEFAULT_WDTCON_CFG "
            f"(0x{ABDB_DEFAULT_WDTCON_CFG:08X})!"
        )
    expected_wdtcon_str = 0xE5801000 | ABDB_OFF_WDTCON_CFG
    ebi_words = [
        _word_at(EXT_EARLY_BOOT_VA + off)
        for off in range(0, 32, 4)
    ]
    if expected_wdtcon_str not in ebi_words:
        raise SystemExit(
            f"WATCHDOG GATE FAILED: ext_early_boot_init does NOT store wdtcon_cfg at +0x{ABDB_OFF_WDTCON_CFG:02X}!"
        )

    # Verify poll_tick_hook reaches BOTH hw_wdt_arm and hw_wdt_feed (via ext_boot_wdt_check)
    _pt_lits, _pt_calls = _collect_lits_and_calls(CAVE_VA + 0x980, max_insns=160)
    if HW_ARM_VA not in _pt_calls:
        raise SystemExit(f"WATCHDOG GATE FAILED: poll_tick_hook does NOT call hw_wdt_arm (0x{HW_ARM_VA:08X})!")
    if HW_FEED_VA not in _pt_calls:
        raise SystemExit(f"WATCHDOG GATE FAILED: poll_tick_hook does NOT call hw_wdt_feed (0x{HW_FEED_VA:08X})!")
    if HW_DISARM_VA not in _pt_calls:
        raise SystemExit(f"WATCHDOG GATE FAILED: poll_tick_hook does NOT call hw_wdt_disarm (0x{HW_DISARM_VA:08X}) on sleep/Disk Mode!")
    # Verify hw_wdt_arm programs BOTH Layer 1 (Timer H 0x3C700100 + VIC0 0x38E00000) AND Layer 2 (HW WDT 0x3C800000 + WDTCNT 0x7FF + wdtcon_cfg)
    _arm_lits, _ = _collect_lits_and_calls(HW_ARM_VA, max_insns=48)
    for req_name, req_val in [
        ("L1 Timer H base", 0x3C700100),
        ("L1 THCON ECLK|INT0", 0x00001440),
        ("L1 PL192 VIC0", 0x38E00000),
        ("L2 HW WDT base", 0x3C800000),
        ("L2 WDTCNT 11-bit reload", 0x000007FF),
        ("L2 wdtcon_cfg VA", ABDB_HDR_ADDR + ABDB_OFF_WDTCON_CFG),
    ]:
        if req_val not in _arm_lits:
            raise SystemExit(f"WATCHDOG GATE FAILED: hw_wdt_arm missing {req_name} (0x{req_val:08X})!")
    if stage_markers:
        # A zero config alone is insufficient: forbid re-enabling via a later
        # config change, and require the P3 latch at the fixed arm-tail slot.
        tail = _word_at(HW_ARM_VA + 0x68)
        if tail >> 24 == 0xEA:
            imm = tail & 0xFFFFFF
            if imm & 0x800000: imm -= 0x1000000
            tail = _word_at(HW_ARM_VA + 0x68 + 8 + 4*imm)
        if _word_at(HW_ARM_VA + 0x64) != 0xE3A02001 or tail != 0xE5032028:
            raise SystemExit("WATCHDOG GATE FAILED: diagnostic arm tail must latch P3, never enable L2")
    if rc2 and (_word_at(HW_ARM_VA + 0x64) != 0xE1A00000 or _word_at(HW_ARM_VA + 0x68) != 0xE1A00000):
        raise SystemExit("WATCHDOG GATE FAILED: rc2 must remove P3 and keep L2 disabled")
    # Verify hw_wdt_feed pets BOTH Layer 1 (Timer H 0x3C700100) AND Layer 2 (HW WDT 0x3C800000 + 0x7FF)
    _feed_lits, _ = _collect_lits_and_calls(HW_FEED_VA, max_insns=20)
    for req_name, req_val in [("L1 Timer H base", 0x3C700100), ("L2 HW WDT base", 0x3C800000), ("L2 WDTCNT reload", 0x000007FF)]:
        if req_val not in _feed_lits:
            raise SystemExit(f"WATCHDOG GATE FAILED: hw_wdt_feed missing {req_name} (0x{req_val:08X})!")
    # Verify hw_wdt_disarm disarms BOTH Layer 1 (VIC0 + Timer H) AND Layer 2 (HW WDT 0x3C800000)
    _dis_lits, _ = _collect_lits_and_calls(HW_DISARM_VA, max_insns=24)
    helper = next((v for v in (0x083E7C80, 0x0BF85080) if v in _dis_lits), None)
    if helper is None or 0x3C800000 not in _dis_lits:
        raise SystemExit("WATCHDOG GATE FAILED: disarm missing Timer32 helper or L2 WDT!")
    if 0x3C700100 not in _dis_lits:
        raise SystemExit("WATCHDOG GATE FAILED: disarm missing H-only stop body!")
    # Verify crash_exc_fiq calls hw_wdt_disarm
    fiq_body = CAVE_VA + (0x1924 if _word_at(CAVE_VA + 0x191C) == 0xE51FF004 else 0x191C)
    _, _fiq_calls = _collect_lits_and_calls(fiq_body, max_insns=28)
    if HW_DISARM_VA not in _fiq_calls:
        raise SystemExit("WATCHDOG GATE FAILED: crash_exc_fiq does NOT call hw_wdt_disarm!")
    print(
        f"Runtime watchdog gate OK: L1 Timer H (0x3C700100->VIC0 FIQ 0x0802DD70) + "
        f"L2 {'DISABLED' if (stage_markers or rc2) else 'HW WDT'} (0x3C800000/0x7FF, wdtcon_cfg=0x{0 if (stage_markers or rc2) else ABDB_DEFAULT_WDTCON_CFG:08X} @ 0x{ABDB_HDR_ADDR + ABDB_OFF_WDTCON_CFG:08X}) "
        f"arm=0x{HW_ARM_VA:08X}, feed=0x{HW_FEED_VA:08X}, disarm=0x{HW_DISARM_VA:08X}, UI-heartbeat & Disk/Sleep guards present (bundle={bundle})"
    )


def verify_loader_stub_usb_quiesce(stub_bytes: bytes, stub_vma: int = 0x2201A780) -> None:
    """Build gate (Task 006): Disassemble loader_stub @ 0x2201A780 and enforce that USB OTG
    soft-disconnect (GAHBCFG 0x38400008=0, GINTMSK 0x38400018=0, DCTL 0x38400804=2), SftDiscon hold
    delay (>=0x4000), USB PHY power-down/reset (OPHYPWR 0x3C400000=0xFF, ORSTCON 0x3C400008=0xFF,
    OPHYUNK3 0x3C400018=0x400), and settle delay (>=0x400000) execute in enter_bootrom_dfu order
    BEFORE any MIU_CON/PWRCON0/PWRCON1/PLL0/CLKCON gating."""
    if not stub_bytes or (len(stub_bytes) % 4) != 0:
        raise SystemExit(f"LOADER STUB USB GATE FAILED: invalid stub length {len(stub_bytes)}")
    with tempfile.NamedTemporaryFile(suffix=".bin") as tf:
        tf.write(stub_bytes)
        tf.flush()
        dis_txt = subprocess.check_output(
            [
                "arm-none-eabi-objdump",
                "-D",
                "-b",
                "binary",
                "-m",
                "arm",
                f"--adjust-vma=0x{stub_vma:08X}",
                tf.name,
            ],
            text=True,
        )

    insns: dict[int, tuple[str, str]] = {}
    for ln in dis_txt.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+(\S+)\s*(.*)$", ln)
        if m:
            insns[int(m.group(1), 16)] = (
                m.group(3).lower(),
                m.group(4).split("@")[0].split(";")[0].strip(),
            )

    def _u32_at(va: int) -> int | None:
        off = va - stub_vma
        if 0 <= off <= len(stub_bytes) - 4:
            return struct.unpack_from("<I", stub_bytes, off)[0]
        return None

    def _imm(tok: str) -> int:
        return int(tok.strip().lstrip("#"), 0) & 0xFFFFFFFF

    regs: dict[str, int | None] = {f"r{i}": None for i in range(16)}
    cond_eq: bool | None = None
    events: list[tuple] = []
    pc = stub_vma
    end_vma = stub_vma + len(stub_bytes)
    steps = 0

    while stub_vma <= pc < end_vma and steps < 512:
        steps += 1
        if pc not in insns:
            break
        mnem, ops = insns[pc]
        m_subs = re.match(r"^(r\d+),\s*(r\d+),\s*#1$", ops)
        if mnem == "subs" and m_subs and m_subs.group(1) == m_subs.group(2) and (pc + 4) in insns:
            mnem2, ops2 = insns[pc + 4]
            if mnem2 == "bne" and ops2.startswith("0x") and int(ops2.split()[0], 16) == pc:
                creg = m_subs.group(1)
                cval = regs.get(creg)
                if cval is not None and cval > 0:
                    events.append(("delay", pc, cval))
                regs[creg] = 0
                cond_eq = True
                pc += 8
                continue

        base_mnem = mnem
        if mnem not in ("beq", "bne", "bhi", "bhs", "blo", "bcs", "bcc", "bxhs", "bxcs", "bl", "blx", "b") and (
            mnem.endswith("eq") or mnem.endswith("ne")
        ):
            want_eq = mnem.endswith("eq")
            base_mnem = mnem[:-2]
            if cond_eq is not None and cond_eq != want_eq:
                pc += 4
                continue

        if mnem == "bl":
            for r_clob in ("r0", "r1", "r2", "r3"):
                regs[r_clob] = None
            pc += 4
            continue

        if mnem in ("b", "beq", "bne", "bhi"):
            tgt = int(ops.split()[0], 16) if ops.startswith("0x") else None
            if tgt is not None:
                if mnem == "b":
                    pc = tgt
                    continue
                if tgt <= pc:
                    pc += 4
                    continue
                if mnem == "beq" and cond_eq is True:
                    pc = tgt
                    continue
                if mnem == "bne" and cond_eq is False:
                    pc = tgt
                    continue
            pc += 4
            continue

        if base_mnem == "mov":
            m_ri = re.match(r"^(r\d+|pc),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            m_rr = re.match(r"^(r\d+|pc),\s*(r\d+)$", ops)
            if m_ri:
                dst, val = m_ri.group(1), _imm(m_ri.group(2))
                if dst == "pc":
                    events.append(("jump", pc, val))
                    break
                regs[dst] = val
            elif m_rr and m_rr.group(1) != "pc":
                regs[m_rr.group(1)] = regs.get(m_rr.group(2))
            pc += 4
            continue

        if base_mnem == "mvn":
            m_ri = re.match(r"^(r\d+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            if m_ri:
                regs[m_ri.group(1)] = (~_imm(m_ri.group(2))) & 0xFFFFFFFF
            pc += 4
            continue

        if base_mnem == "ldr":
            m_pc = re.match(r"^(r\d+|pc),\s*\[pc,\s*(#-?(?:0x[0-9a-fA-F]+|\d+))\]$", ops)
            if m_pc:
                dst = m_pc.group(1)
                pval = _u32_at((pc + 8 + int(m_pc.group(2).lstrip("#"), 0)) & 0xFFFFFFFF)
                if dst == "pc":
                    events.append(("jump", pc, pval))
                    break
                regs[dst] = pval
            else:
                m_rd = re.match(r"^(r\d+),", ops)
                if m_rd:
                    regs[m_rd.group(1)] = None
            pc += 4
            continue

        if base_mnem in ("add", "sub", "orr", "bic", "lsl"):
            m_pc_rel = re.match(r"^(r\d+),\s*pc,\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            m_rri = re.match(r"^(r\d+),\s*(r\d+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            if m_pc_rel and base_mnem in ("add", "sub"):
                imm = _imm(m_pc_rel.group(2))
                regs[m_pc_rel.group(1)] = ((pc + 8 + imm) if base_mnem == "add" else (pc + 8 - imm)) & 0xFFFFFFFF
            elif m_rri:
                dst, src, imm = m_rri.group(1), m_rri.group(2), _imm(m_rri.group(3))
                sv = regs.get(src)
                if sv is not None:
                    if base_mnem == "add":
                        regs[dst] = (sv + imm) & 0xFFFFFFFF
                    elif base_mnem == "sub":
                        regs[dst] = (sv - imm) & 0xFFFFFFFF
                    elif base_mnem == "orr":
                        regs[dst] = (sv | imm) & 0xFFFFFFFF
                    elif base_mnem == "bic":
                        regs[dst] = (sv & (~imm & 0xFFFFFFFF)) & 0xFFFFFFFF
                    elif base_mnem == "lsl":
                        regs[dst] = (sv << (imm & 31)) & 0xFFFFFFFF
                else:
                    regs[dst] = None
            pc += 4
            continue

        if base_mnem == "cmp":
            m_rr = re.match(r"^(r\d+),\s*(r\d+)$", ops)
            if m_rr:
                v1, v2 = regs.get(m_rr.group(1)), regs.get(m_rr.group(2))
                cond_eq = (v1 == v2) if (v1 is not None and v2 is not None) else None
            pc += 4
            continue

        if base_mnem == "mrc" and "cr7, cr14, {3}" in ops:
            cond_eq = True
            pc += 4
            continue

        if base_mnem == "tst":
            m_ri = re.match(r"^(r\d+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            if m_ri:
                imm_t = _imm(m_ri.group(2))
                if imm_t == 0x20:
                    cond_eq = True
                elif imm_t == 0x11:
                    cond_eq = False
            pc += 4
            continue

        if base_mnem == "str":
            m_str0 = re.match(r"^(r\d+),\s*\[(r\d+)\]$", ops)
            m_stri = re.match(r"^(r\d+),\s*\[(r\d+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))\]$", ops)
            s_reg, b_reg, off_v = "", "", 0
            if m_str0:
                s_reg, b_reg, off_v = m_str0.group(1), m_str0.group(2), 0
            elif m_stri:
                s_reg, b_reg, off_v = m_stri.group(1), m_stri.group(2), int(m_stri.group(3).lstrip("#"), 0)
            if b_reg and regs.get(b_reg) is not None:
                events.append(("write", pc, (regs[b_reg] + off_v) & 0xFFFFFFFF, regs.get(s_reg)))
            pc += 4
            continue

        pc += 4

    def _req(desc: str, pred, after_idx: int) -> int:
        for idx in range(after_idx + 1, len(events)):
            if pred(events[idx]):
                return idx
        raise SystemExit(f"LOADER STUB USB GATE FAILED: missing or out-of-order {desc}!")

    i0 = _req("PWRCON0 (0x3C500048) = 0 ungate", lambda e: e[0] == "write" and e[2] == 0x3C500048 and e[3] == 0, -1)
    i1 = _req("PWRCON1 (0x3C50004C) = 0 ungate", lambda e: e[0] == "write" and e[2] == 0x3C50004C and e[3] == 0, i0)
    i2 = _req("GAHBCFG (0x38400008) = 0", lambda e: e[0] == "write" and e[2] == 0x38400008 and e[3] == 0, i1)
    i3 = _req("GINTMSK (0x38400018) = 0", lambda e: e[0] == "write" and e[2] == 0x38400018 and e[3] == 0, i2)
    i4 = _req("DCTL (0x38400804) = 2 (SftDiscon)", lambda e: e[0] == "write" and e[2] == 0x38400804 and e[3] == 2, i3)
    i5 = _req("SftDiscon hold delay (>=0x4000)", lambda e: e[0] == "delay" and e[2] >= 0x4000, i4)
    i6 = _req("OPHYPWR (0x3C400000) = 0xFF", lambda e: e[0] == "write" and e[2] == 0x3C400000 and e[3] == 0xFF, i5)
    i7 = _req("ORSTCON (0x3C400008) = 0xFF", lambda e: e[0] == "write" and e[2] == 0x3C400008 and e[3] == 0xFF, i6)
    i8 = _req("OPHYUNK3 (0x3C400018) = 0x400", lambda e: e[0] == "write" and e[2] == 0x3C400018 and e[3] == 0x400, i7)
    i9 = _req("PHY settle delay (>=0x400000)", lambda e: e[0] == "delay" and e[2] >= 0x400000, i8)

    gating_addrs = {
        0x38100000, 0x3C500000, 0x3C500004, 0x3C500008, 0x3C50000C,
        0x3C500010, 0x3C500014, 0x3C500020, 0x3C500030, 0x3C500044, 0x3C500060,
    }
    for ev in events[:i9]:
        if ev[0] == "write":
            if ev[2] in gating_addrs or (ev[2] in (0x3C500048, 0x3C50004C) and ev[3] != 0):
                raise SystemExit(
                    f"LOADER STUB USB GATE FAILED: premature clock/PLL/power gating [0x{ev[2]:08X}]=0x{(ev[3] or 0):X} "
                    "before USB soft-disconnect + PHY off/reset + settle delay!"
                )

    i10 = _req("MIU_CON (0x38100000) = 0x800", lambda e: e[0] == "write" and e[2] == 0x38100000 and e[3] == 0x800, i9)
    i11 = _req("PWRCON0 (0x3C500048) = 0x2007FBE2", lambda e: e[0] == "write" and e[2] == 0x3C500048 and e[3] == 0x2007FBE2, i10)
    i12 = _req("PWRCON1 (0x3C50004C) = 0x00018FF7", lambda e: e[0] == "write" and e[2] == 0x3C50004C and e[3] == 0x00018FF7, i11)
    _req("PLL0 off (0x3C500044) = 0x10", lambda e: e[0] == "write" and e[2] == 0x3C500044 and e[3] == 0x10, i12)

    for ev in events[i9 + 1 :]:
        if ev[0] == "write" and ((0x38400000 <= ev[2] < 0x38401000) or (0x3C400000 <= ev[2] < 0x3C401000)):
            raise SystemExit(
                f"LOADER STUB USB GATE FAILED: post-settle USB OTG/PHY write [0x{ev[2]:08X}] disturbs clean disconnect!"
            )
    print(
        "Loader stub USB quiesce gate OK: PWRCON0/1 ungate -> GAHBCFG/GINTMSK=0, DCTL(0x38400804)=2 -> "
        "hold -> OPHYPWR(0x3C400000)/ORSTCON(0x3C400008)=0xFF, OPHYUNK3(0x3C400018)=0x400 -> settle -> MIU/PWRCON/PLL0"
    )


def verify_loader_stub_bounded_waits(stub_bytes: bytes, stub_vma: int = 0x2201A780, *, stage_markers: bool = False) -> None:
    """Build gate (Task 008 / Review 11 should-fix): Disassemble loader_stub @ 0x2201A780 and prove
    by real step simulation that BOTH clean_dc (CP15 c7,c14,3, bound >= 0x4000 = 32x 512 lines) and
    ldr_pll_lock (0x3C500040 & 0x11, bound >= 0x20000) are generously bounded while WDT is disabled,
    that happy path reaches 0x22000000 without touching SWRCON, and that BOTH timeout paths execute
    a guaranteed hands-free hardware reset (WDTCON=0, SWRCON 0x3C500050=0xAA5, WDTCON 0x3C800000=0x100000
    fallback, and terminal spin matching ext_swrcon_reboot)."""
    if not stub_bytes or (len(stub_bytes) % 4) != 0:
        raise SystemExit(f"LOADER STUB BOUND GATE FAILED: invalid stub length {len(stub_bytes)}")
    with tempfile.NamedTemporaryFile(suffix=".bin") as tf:
        tf.write(stub_bytes)
        tf.flush()
        dis_txt = subprocess.check_output(
            [
                "arm-none-eabi-objdump",
                "-D",
                "-b",
                "binary",
                "-m",
                "arm",
                f"--adjust-vma=0x{stub_vma:08X}",
                tf.name,
            ],
            text=True,
        )

    reg_map = {f"r{i}": i for i in range(16)}
    reg_map.update({"sl": 10, "fp": 11, "ip": 12, "sp": 13, "lr": 14, "pc": 15})
    cond_map = {"eq": 0, "ne": 1, "cs": 2, "hs": 2, "cc": 3, "lo": 3, "hi": 8, "ls": 9}

    def _u32_at(va: int) -> int | None:
        off = va - stub_vma
        if 0 <= off <= len(stub_bytes) - 4:
            return struct.unpack_from("<I", stub_bytes, off)[0]
        return None

    def _imm(tok: str) -> int:
        return int(tok.strip().lstrip("#"), 0) & 0xFFFFFFFF

    insns: dict[int, tuple[str, str]] = {}
    for ln in dis_txt.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+(\S+)\s*(.*)$", ln)
        if m:
            insns[int(m.group(1), 16)] = (
                m.group(3).lower(),
                m.group(4).split("@")[0].split(";")[0].strip(),
            )

    parsed: dict[int, tuple] = {}
    bl_targets: set[int] = set()
    for pc_v, (mnem, ops) in insns.items():
        if mnem == "nop":
            parsed[pc_v] = ("nop",)
            continue
        if mnem == "mrc" and "cr7, cr14, {3}" in ops:
            parsed[pc_v] = ("mrc_dc",)
            continue
        if mnem == "mrc":
            m_mrc = re.match(r"^\d+,\s*\d+,\s*([a-z0-9_]+),", ops)
            rd = reg_map[m_mrc.group(1)] if (m_mrc and m_mrc.group(1) in reg_map) else -1
            parsed[pc_v] = ("mrc_other", rd)
            continue
        if mnem == "mcr":
            parsed[pc_v] = ("nop",)
            continue
        if mnem == "msr":
            m_mr = re.search(r",\s*(r\d+|ip|lr)$", ops)
            m_mi = re.search(r",\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            if m_mr:
                parsed[pc_v] = ("msr_r", reg_map[m_mr.group(1)])
            elif m_mi:
                parsed[pc_v] = ("msr_i", _imm(m_mi.group(1)))
            else:
                parsed[pc_v] = ("nop",)
            continue
        if mnem in ("b", "beq", "bne", "bhi", "bhs", "bcs", "bcc", "blo", "bls"):
            cc = None if mnem == "b" else cond_map[mnem[1:]]
            parsed[pc_v] = ("b", cc, int(ops.split()[0], 16))
            continue
        if mnem == "bl" and ops.startswith("0x"):
            tgt_bl = int(ops.split()[0], 16)
            bl_targets.add(tgt_bl)
            parsed[pc_v] = ("bl", tgt_bl)
            continue
        if mnem in ("bx", "bxeq", "bxne", "bxhs", "bxcs") and ops in reg_map:
            cc = None if mnem == "bx" else cond_map[mnem[2:]]
            parsed[pc_v] = ("bx", cc, reg_map[ops])
            continue

        cc = None
        base_m = mnem
        for sfx, ccode in cond_map.items():
            if mnem.endswith(sfx) and mnem[:-len(sfx)] in (
                "mov", "mvn", "add", "sub", "subs", "orr", "bic", "and", "lsl", "ldr", "ldrb", "str", "strb"
            ):
                base_m = mnem[:-len(sfx)]
                cc = ccode
                break

        if base_m in ("mov", "mvn"):
            m_ri = re.match(r"^([a-z0-9]+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            m_rr = re.match(r"^([a-z0-9]+),\s*([a-z0-9]+)$", ops)
            m_rshr = re.match(r"^([a-z0-9]+),\s*([a-z0-9]+),\s*lsr\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            if m_ri and m_ri.group(1) in reg_map:
                parsed[pc_v] = (base_m + "_i", cc, reg_map[m_ri.group(1)], _imm(m_ri.group(2)))
                continue
            if m_rr and m_rr.group(1) in reg_map and m_rr.group(2) in reg_map:
                parsed[pc_v] = (base_m + "_r", cc, reg_map[m_rr.group(1)], reg_map[m_rr.group(2)])
                continue
            if m_rshr and m_rshr.group(1) in reg_map and m_rshr.group(2) in reg_map:
                parsed[pc_v] = (base_m + "_lsr", cc, reg_map[m_rshr.group(1)], reg_map[m_rshr.group(2)], _imm(m_rshr.group(3)))
                continue

        if base_m in ("add", "sub", "subs", "orr", "bic", "and", "lsl", "lsrs"):
            set_f = base_m.endswith("s")
            op_c = base_m[:-1] if set_f else base_m
            m_rri = re.match(r"^([a-z0-9]+),\s*([a-z0-9]+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            m_rrr = re.match(r"^([a-z0-9]+),\s*([a-z0-9]+),\s*([a-z0-9]+)$", ops)
            if m_rri and m_rri.group(1) in reg_map and m_rri.group(2) in reg_map:
                parsed[pc_v] = ("alu_i", cc, op_c, set_f, reg_map[m_rri.group(1)], reg_map[m_rri.group(2)], int(m_rri.group(3).lstrip("#"), 0))
                continue
            if m_rrr and all(m_rrr.group(k) in reg_map for k in (1, 2, 3)):
                parsed[pc_v] = ("alu_r", cc, op_c, set_f, reg_map[m_rrr.group(1)], reg_map[m_rrr.group(2)], reg_map[m_rrr.group(3)])
                continue

        if base_m in ("cmp", "tst"):
            m_ri = re.match(r"^([a-z0-9]+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            m_rr = re.match(r"^([a-z0-9]+),\s*([a-z0-9]+)$", ops)
            if m_ri and m_ri.group(1) in reg_map:
                parsed[pc_v] = (base_m + "_i", reg_map[m_ri.group(1)], _imm(m_ri.group(2)))
                continue
            if m_rr and m_rr.group(1) in reg_map and m_rr.group(2) in reg_map:
                parsed[pc_v] = (base_m + "_r", reg_map[m_rr.group(1)], reg_map[m_rr.group(2)])
                continue

        if base_m in ("ldr", "ldrb", "str", "strb"):
            is_load = base_m.startswith("ldr")
            m_0 = re.match(r"^([a-z0-9]+),\s*\[([a-z0-9]+)\]$", ops)
            m_off = re.match(r"^([a-z0-9]+),\s*\[([a-z0-9]+),\s*(#-?(?:0x[0-9a-fA-F]+|\d+))\]$", ops)
            m_post = re.match(r"^([a-z0-9]+),\s*\[([a-z0-9]+)\],\s*(#-?(?:0x[0-9a-fA-F]+|\d+))$", ops)
            if m_0 and m_0.group(1) in reg_map and m_0.group(2) in reg_map:
                parsed[pc_v] = ("mem", cc, is_load, reg_map[m_0.group(1)], reg_map[m_0.group(2)], 0, False)
                continue
            if m_off and m_off.group(1) in reg_map and m_off.group(2) in reg_map:
                parsed[pc_v] = ("mem", cc, is_load, reg_map[m_off.group(1)], reg_map[m_off.group(2)], int(m_off.group(3).lstrip("#"), 0), False)
                continue
            if m_post and m_post.group(1) in reg_map and m_post.group(2) in reg_map:
                parsed[pc_v] = ("mem", cc, is_load, reg_map[m_post.group(1)], reg_map[m_post.group(2)], int(m_post.group(3).lstrip("#"), 0), True)
                continue

        parsed[pc_v] = ("unk", mnem, ops)

    pure_delays: dict[int, int] = {}
    for pc_v, p in parsed.items():
        if p[0] == "alu_i" and p[1] is None and p[2] == "sub" and p[3] is True and p[4] == p[5] and p[6] == 1 and (pc_v + 4) in parsed:
            p2 = parsed[pc_v + 4]
            if p2[0] == "b" and p2[1] == 1 and p2[2] == pc_v:
                pure_delays[pc_v] = p[4]

    def _run_sim(dc_succeed_after: int | None, pll_succeed_after: int | None, max_steps: int) -> dict:
        regs = [0] * 16
        z_f = False
        c_f = False
        cpsr_v = 0x13
        dc_cnt = 0
        pll_cnt = 0
        writes: list[tuple[int, int]] = []
        pc = stub_vma
        steps = 0
        outcome = "max_steps"
        out_pc: int | None = None

        def _cok(cc: int | None) -> bool:
            if cc is None:
                return True
            if cc == 0:
                return z_f
            if cc == 1:
                return not z_f
            if cc == 2:
                return c_f
            if cc == 3:
                return not c_f
            if cc == 8:
                return c_f and (not z_f)
            if cc == 9:
                return (not c_f) or z_f
            return False

        while steps < max_steps:
            steps += 1
            if not (stub_vma <= pc < stub_vma + len(stub_bytes)) or pc not in parsed:
                outcome = "jumped_out"
                out_pc = pc
                break
            if pc in pure_delays:
                ridx = pure_delays[pc]
                if regs[ridx] > 0:
                    regs[ridx] = 0
                    z_f = True
                    c_f = True
                    pc += 8
                    continue
            ins = parsed[pc]
            k = ins[0]
            if k == "nop":
                pc += 4
                continue
            if k == "mrc_dc":
                dc_cnt += 1
                z_f = bool(dc_succeed_after is not None and dc_cnt > dc_succeed_after)
                c_f = False
                pc += 4
                continue
            if k == "mrc_other":
                if ins[1] >= 0:
                    regs[ins[1]] = 0x0005107D
                pc += 4
                continue
            if k == "msr_r":
                cpsr_v = regs[ins[1]] & 0xFFFFFFFF
                pc += 4
                continue
            if k == "msr_i":
                cpsr_v = ins[1] & 0xFFFFFFFF
                pc += 4
                continue
            if k == "b":
                if _cok(ins[1]):
                    if ins[1] is None and ins[2] == pc:
                        outcome = "spin"
                        out_pc = pc
                        break
                    pc = ins[2]
                else:
                    pc += 4
                continue
            if k == "bl":
                for clob in (0, 1, 2, 3):
                    regs[clob] = 0
                pc += 4
                continue
            if k in ("mov_i", "mvn_i", "mov_r", "mvn_r", "mov_lsr", "mvn_lsr"):
                if _cok(ins[1]):
                    dst = ins[2]
                    if k == "mov_i":
                        val = ins[3]
                    elif k == "mvn_i":
                        val = (~ins[3]) & 0xFFFFFFFF
                    elif k == "mov_r":
                        val = regs[ins[3]]
                    elif k == "mvn_r":
                        val = (~regs[ins[3]]) & 0xFFFFFFFF
                    elif k == "mov_lsr":
                        val = (regs[ins[3]] >> (ins[4] & 31)) & 0xFFFFFFFF
                    else:
                        val = (~(regs[ins[3]] >> (ins[4] & 31))) & 0xFFFFFFFF
                    if dst == 15:
                        pc = val & 0xFFFFFFFE
                        continue
                    regs[dst] = val
                pc += 4
                continue
            if k in ("alu_i", "alu_r"):
                if _cok(ins[1]):
                    op_c, set_f, dst, s1 = ins[2], ins[3], ins[4], ins[5]
                    v1 = ((pc + 8) & 0xFFFFFFFF) if s1 == 15 else regs[s1]
                    v2 = (ins[6] & 0xFFFFFFFF) if k == "alu_i" else regs[ins[6]]
                    if op_c == "add":
                        full = v1 + v2
                        res = full & 0xFFFFFFFF
                        if set_f:
                            c_f = full > 0xFFFFFFFF
                            z_f = res == 0
                    elif op_c == "sub":
                        co = v1 >= v2
                        res = (v1 - v2) & 0xFFFFFFFF
                        if set_f:
                            c_f = co
                            z_f = res == 0
                    elif op_c == "orr":
                        res = (v1 | v2) & 0xFFFFFFFF
                        if set_f:
                            z_f = res == 0
                    elif op_c == "bic":
                        res = (v1 & (~v2 & 0xFFFFFFFF)) & 0xFFFFFFFF
                        if set_f:
                            z_f = res == 0
                    elif op_c == "and":
                        res = (v1 & v2) & 0xFFFFFFFF
                        if set_f:
                            z_f = res == 0
                    elif op_c == "lsl":
                        res = (v1 << (v2 & 31)) & 0xFFFFFFFF
                        if set_f:
                            z_f = res == 0
                    else:
                        res = (v1 >> (v2 & 31)) & 0xFFFFFFFF
                        if set_f:
                            z_f = res == 0
                    if dst == 15:
                        pc = res & 0xFFFFFFFE
                        continue
                    regs[dst] = res
                pc += 4
                continue
            if k in ("cmp_i", "cmp_r"):
                v1 = regs[ins[1]]
                v2 = ins[2] if k == "cmp_i" else regs[ins[2]]
                c_f = v1 >= v2
                z_f = ((v1 - v2) & 0xFFFFFFFF) == 0
                pc += 4
                continue
            if k in ("tst_i", "tst_r"):
                v1 = regs[ins[1]]
                v2 = ins[2] if k == "tst_i" else regs[ins[2]]
                z_f = (v1 & v2) == 0
                pc += 4
                continue
            if k == "mem":
                if _cok(ins[1]):
                    _, _, is_load, rd, rb, off_v, post_idx = ins
                    base_a = ((pc + 8) & 0xFFFFFFFF) if rb == 15 else regs[rb]
                    eff_a = base_a if post_idx else ((base_a + off_v) & 0xFFFFFFFF)
                    if is_load:
                        if eff_a == 0x3C500040:
                            pll_cnt += 1
                            val = 0x11 if (pll_succeed_after is not None and pll_cnt > pll_succeed_after) else 0
                        else:
                            ro = _u32_at(eff_a & ~3)
                            val = ro if ro is not None else 0
                        if post_idx:
                            regs[rb] = (base_a + off_v) & 0xFFFFFFFF
                        if rd == 15:
                            pc = val & 0xFFFFFFFE
                            continue
                        regs[rd] = val & 0xFFFFFFFF
                    else:
                        if eff_a >= 0x38000000:
                            writes.append((eff_a, regs[rd] & 0xFFFFFFFF))
                        if post_idx:
                            regs[rb] = (base_a + off_v) & 0xFFFFFFFF
                pc += 4
                continue
            raise SystemExit(f"LOADER STUB BOUND GATE FAILED: unhandled instruction @ 0x{pc:08X}: {ins}")

        return {
            "outcome": outcome,
            "out_pc": out_pc,
            "cpsr": cpsr_v,
            "dc_cnt": dc_cnt,
            "pll_cnt": pll_cnt,
            "writes": writes,
        }

    def _require_reset(sim: dict, desc: str) -> None:
        if sim["outcome"] != "spin":
            raise SystemExit(
                f"LOADER STUB BOUND GATE FAILED: {desc} did NOT reach terminal reset spin "
                f"(outcome={sim['outcome']}, pc={hex(sim['out_pc']) if sim['out_pc'] is not None else 'None'})!"
            )
        if (sim["cpsr"] & 0xC0) != 0xC0:
            raise SystemExit(f"LOADER STUB BOUND GATE FAILED: {desc} left IRQ/FIQ unmasked (cpsr=0x{sim['cpsr']:08X})!")
        wr = sim["writes"]
        swr_idx = next((i for i, (a, v) in enumerate(wr) if a == 0x3C500050 and v == 0x00000AA5), -1)
        if swr_idx < 0:
            raise SystemExit(f"LOADER STUB BOUND GATE FAILED: {desc} missing SWRCON (0x3C500050) = 0xAA5 reset!")
        if not any(a == 0x3C800000 and v == (0 if stage_markers else 0x00100000) for (a, v) in wr[swr_idx + 1 :]):
            raise SystemExit(f"LOADER STUB BOUND GATE FAILED: {desc} missing WDTCON (0x3C800000) = expected diagnostic/release fallback!")

    ok_sim = _run_sim(dc_succeed_after=512, pll_succeed_after=1500, max_steps=100_000)
    if ok_sim["outcome"] != "jumped_out" or ok_sim["out_pc"] != 0x22000000:
        raise SystemExit(f"LOADER STUB BOUND GATE FAILED: happy path did not reach 0x22000000 ({ok_sim})!")
    if any(a == 0x3C500050 for (a, _) in ok_sim["writes"]):
        raise SystemExit("LOADER STUB BOUND GATE FAILED: happy path touched SWRCON (0x3C500050)!")

    dc_sim = _run_sim(dc_succeed_after=None, pll_succeed_after=10, max_steps=1_200_000)
    if not (0x4000 <= dc_sim["dc_cnt"] <= 0x200000):
        raise SystemExit(
            f"LOADER STUB BOUND GATE FAILED: clean_dc countdown {dc_sim['dc_cnt']} outside [0x4000..0x200000]!"
        )
    _require_reset(dc_sim, "clean_dc timeout")

    pll_sim = _run_sim(dc_succeed_after=16, pll_succeed_after=None, max_steps=7_500_000)
    if not (0x20000 <= pll_sim["pll_cnt"] <= 0x1000000):
        raise SystemExit(
            f"LOADER STUB BOUND GATE FAILED: ldr_pll_lock countdown {pll_sim['pll_cnt']} outside [0x20000..0x1000000]!"
        )
    if any(a == 0x3C500000 and v == 0x80001000 for (a, v) in pll_sim["writes"]):
        raise SystemExit("LOADER STUB BOUND GATE FAILED: ldr_pll_lock timeout switched CLKCON0 to unlocked PLL0!")
    _require_reset(pll_sim, "ldr_pll_lock timeout")

    print(
        f"Loader stub bounded-waits gate OK: clean_dc=0x{dc_sim['dc_cnt']:X} (128x 512 lines), "
        f"ldr_pll_lock=0x{pll_sim['pll_cnt']:X} (145.6x PLL0LCNT=7200) -> SWRCON=0xAA5 + WDTCON={0 if stage_markers else 0x100000:#x}"
    )


def branch_word(src_va: int, dst_va: int, *, link: bool = True) -> int:
    return (0xEB000000 if link else 0xEA000000) | (((dst_va - (src_va + 8)) >> 2) & 0x00FFFFFF)


def main():
    ap = argparse.ArgumentParser(description="Build RAM-only Stock/Snappy + Software-DFU + A/B Harness NOR-EFI image")
    ap.add_argument("--diag6-mask-fiq", action="store_true", help="Host-only unallowlisted experiment: omit arm FIQ unmask")
    ap.add_argument("--rc4", action="store_true", help="RC2 plus resident kernel .text dead-code IRQ veneers @ 0x22003114..0x22003123")
    ap.add_argument("--maintenance-diagnostics", action="store_true", help="Task 083 opt-in persistent maintenance breadcrumbs; never allowlisted automatically")
    ap.add_argument("--maintenance-monitor", action="store_true", help="RC4 RAM maintenance flavour: expose flash_nor MON_PEEK32/POKE32/ARG/CALL + REBT")
    ap.add_argument("--rc3", action="store_true", help="RC2 plus resident low-IRAM IRQ helpers")
    ap.add_argument("--rc2", action="store_true", help="Marker-free diag8 timer baseline; L2 remains disabled")
    ap.add_argument("--stage-markers", action="store_true", help="Host-audited diagnostic LCD stage flavour")
    ap.add_argument("--menus-only", action="store_true", help="Classic menu/features build with stock art, wheel, allocator, DVFS and frame timing")
    ap.add_argument("--bundle", choices=["stock", "snappy", "unified"], default="unified")
    ap.add_argument("--ab-harness", action="store_true", help="Enable 1 MB DRAM debug region, timing hooks, FB capture, and READ_DEBUG SCSI")
    ap.add_argument("--debug-monitor", action="store_true", help="RAM test image only (never in release): enable vendor SCSI peek/poke/call debug monitor")
    ap.add_argument("--with-liked", action="store_true", help="Enable Music > Liked, Shuffle Liked, Settings toggles, and Settings > 60 fps patches")
    ap.add_argument("--with-genius-off", action="store_true", help="Invert pkey 0x8241 in Prefs::GetBool/SetBool_Music so Genius Mixes defaults Off (toggleable On)")
    ap.add_argument("--with-menu-cleanup", action="store_true", help="Hide non-music items & Composers by default (with persistent Settings toggles), remove Music > Compilations item/toggle while keeping compilation sorting ON")
    ap.add_argument("--with-loudness", action="store_true", help="Automatic loudness under Sound Check: duration-weighted power-domain album gain in album order, track gain otherwise")
    ap.add_argument("--with-radio", action="store_true", help="Start Radio in Hold-Select pop-up (50 tracks from in-RAM DB, no back-to-back artist, Settings toggle default On)")
    ap.add_argument("--with-crossfade", action="store_true", help="Optional equal-power Crossfade (Off/2s/4s/6s via Settings > Crossfade, default 4s; one-time Preferences migration)")
    ap.add_argument("--with-album-artist", action="store_true", help="Browse Artists by albumartist (MHOD 22) with Artist->Albums by year and unified collation")
    ap.add_argument("--with-np-marquee", action="store_true", help="Enable native TAppleMarqueeView scrolling on Now Playing Artist & Album lines (lists unchanged)")
    ap.add_argument("--with-recently-added", action="store_true", help="Add Main Menu > Recently Added right after Shuffle Liked (15 newest albums by max mhit time_added)")
    ap.add_argument("--with-cat-cache", action="store_true", help="Step (a): warm BuildCategoryList cache (Artists/Albums/Recently Added/Cover Flow) in 0x0BFF0000")
    ap.add_argument("--with-np-art-fast", action="store_true", help="Guarded playback-class cover pump admission (qualified task114 fix)")
    ap.add_argument("--with-dcache-fast", action="store_true", help="Step (c): ARM926 test-and-clean-all D-cache fast-path at 0x08039D70 for ranges >= 16 KB")
    ap.add_argument("--with-art-boost", action="store_true", help="Enable art-boost patches (mask=0x07; retain stock Albums memory weight)")
    ap.add_argument("--art-boost-mask", type=lambda x: int(x, 0), default=0, help="Bitmask of art-boost sub-patches: 1=prio51, 2=win640, 4=cf_init_debounce, 8=legacy_albums_divisor5 (diagnostic only)")
    ap.add_argument("--with-f1061-preload", action="store_true", help="0.7.1: own-slot 4.31 MiB sequential F1061_1.ithmb preload via ITHMBImageStream::Read")
    ap.add_argument("--with-cf-dir-prefetch", action="store_true", help="0.7.1: direction-aware Cover Flow prefetch window (CalcWindow_Mode0 @ 0x0821073C)")
    ap.add_argument("--bisect-no-ui-timer", action="store_true", help="Bisect only: omit UI_TIMER_START_VA (0x082872F4) patch")
    ap.add_argument("--bisect-no-pan-gate", action="store_true", help="Bisect only: omit PAN_TICK_VA (0x081D0C58) patch")
    ap.add_argument("--bisect-no-switch-layout", action="store_true", help="Bisect only: omit ui_switch_layout_hook (0x08129708) patch")
    ap.add_argument("--with-prof-vidrec", action="store_true", help="Test-only RAM build (never in release): uS trace ring + PC sampler + 100-frame SDRAM RGB565 video recorder")
    ap.add_argument("--default-heap-bins", action="store_true", help="Auto-enable size-binned heap allocator once UI is live (frame_seq >= 2)")
    ap.add_argument("--with-usb-tools", action="store_true", help="Retain the same USB monitor, input and read tools in RAM and NOR flavours")
    ap.add_argument("--nor-release", action="store_true", help="NOR persistent build: crash/WDT -> SWRCON reboot, boot-loop counter, Menu-held stock bypass, STAT/REBT/CRSH SCSI; optional --with-usb-tools monitor")
    ap.add_argument("--in-nor", type=Path, default=REPO_ROOT / "dumps/nor_boot_uid_decrypted.img")
    ap.add_argument("--efi-template", type=Path, default=None, help="Optional path to cached repacked EFI FV template (still verified against pinned SHA-256)")
    ap.add_argument("--out-ram-img", type=Path, default=None)
    ap.add_argument("--out-wtf-bin", type=Path, default=None)
    ap.add_argument("--out-manifest", type=Path, default=None, help="Optional output path for build manifest JSON (default: <out_wtf_bin>.manifest.json)")
    ap.add_argument("--emit-symbol-map", type=Path, default=None, help="Assemble payload/ext and write canonical symbol/layout JSON without writing image binaries")
    ap.add_argument("--emit-elf-dir", type=Path, default=None, help="Optional directory to emit linked ELF32 files (payload_cave.elf, ext_asm.elf, and C patch ELFs) for independent verification")
    args = ap.parse_args()
    if not (args.menus_only and args.with_usb_tools and args.nor_release and args.rc4):
        ap.error("Only the menus-only release is supported")
    if args.menus_only:
        forbidden = (args.bundle == "snappy" or args.with_cat_cache or args.with_np_art_fast
                     or args.with_dcache_fast or args.with_art_boost or args.art_boost_mask
                     or args.with_f1061_preload or args.with_cf_dir_prefetch or args.default_heap_bins)
        if forbidden:
            ap.error("--menus-only forbids performance/art flags and the snappy bundle")
    if args.with_np_art_fast and not args.with_album_artist:
        ap.error("--with-np-art-fast requires --with-album-artist")
    if args.debug_monitor and not args.ab_harness:
        ap.error("--debug-monitor requires --ab-harness (RAM test image only)")
    if args.with_prof_vidrec and not args.ab_harness:
        ap.error("--with-prof-vidrec requires --ab-harness (RAM test image only)")
    if args.nor_release and args.with_prof_vidrec:
        ap.error("--nor-release must NOT include --with-prof-vidrec")
    if args.with_usb_tools and (not args.rc4 or not args.ab_harness or args.maintenance_monitor or args.stage_markers or args.with_prof_vidrec):
        ap.error("--with-usb-tools requires the marker-free RC4 AB flavour")
    if args.nor_release and args.debug_monitor and not args.with_usb_tools:
        ap.error("--nor-release must NOT include --debug-monitor")
    if args.nor_release and not args.ab_harness:
        ap.error("--nor-release requires --ab-harness (for 512 KB high-DRAM home + STAT SCSI)")

    suffix = f"{args.bundle}{'_ab' if args.ab_harness else ''}{'_nor' if args.nor_release else ''}{'_mon' if args.debug_monitor else ''}"
    out_ram_img = args.out_ram_img or (REPO_ROOT / f"dumps/nor_boot_{suffix}_ram.img")
    out_wtf_bin = args.out_wtf_bin or (REPO_ROOT / f"dumps/nor_boot_{suffix}_wtf.bin")

    if args.nor_release:
        import json as _json
        _cur_flags = {
            "bundle": args.bundle,
            "menus_only": bool(args.menus_only),
            "ab_harness": bool(args.ab_harness),
            "nor_release": bool(args.nor_release),
            "with_usb_tools": bool(args.with_usb_tools),
            "with_liked": bool(args.with_liked),
            "with_genius_off": bool(args.with_genius_off),
            "with_menu_cleanup": bool(args.with_menu_cleanup),
            "with_loudness": bool(args.with_loudness),
            "with_radio": bool(args.with_radio),
            "with_crossfade": bool(args.with_crossfade),
            "with_album_artist": bool(args.with_album_artist),
            "with_np_marquee": bool(args.with_np_marquee),
            "with_recently_added": bool(args.with_recently_added),
            "with_cat_cache": bool(args.with_cat_cache),
            "with_dcache_fast": bool(args.with_dcache_fast),
            "with_art_boost": bool(args.with_art_boost),
            "with_np_art_fast": bool(args.with_np_art_fast),
            "art_boost_mask": int(args.art_boost_mask),
            "with_cf_dir_prefetch": bool(args.with_cf_dir_prefetch),
        }
        _prev_p = REPO_ROOT / "release_flags_prev.json"
        _allow_p = REPO_ROOT / "release_flags_allow_removed.json"
        _allowed = set(_json.loads(_allow_p.read_text()).get("allow_removed", [])) if _allow_p.exists() else set()
        if _prev_p.exists():
            _prev = _json.loads(_prev_p.read_text())
            _pf = _prev.get("flags", {})
            _added, _removed, _changed = [], [], []
            for _k, _pv in _pf.items():
                _cv = _cur_flags.get(_k)
                if isinstance(_pv, bool) and _pv and not _cv:
                    if _k not in _allowed:
                        _removed.append(_k)
                    else:
                        _changed.append(f"{_k}: True->False (allowed)")
                elif isinstance(_pv, bool) and not _pv and _cv:
                    _added.append(_k)
                elif isinstance(_pv, int) and not isinstance(_pv, bool) and _pv != _cv:
                    if (_pv & ~int(_cv)) and _k not in _allowed:
                        _removed.append(f"{_k} (cleared bits 0x{_pv & ~int(_cv):x})")
                    else:
                        _changed.append(f"{_k}: {_pv}->{_cv}")
                elif _pv != _cv:
                    _changed.append(f"{_k}: {_pv}->{_cv}")
            if _removed:
                raise SystemExit(
                    f"BUILD-FLAG MANIFEST GATE FAILED vs {_prev.get('version', 'prev')}: "
                    f"removed flags {_removed}. Add to release_flags_allow_removed.json if intentional."
                )
            print(f"Build-flag manifest gate OK vs {_prev.get('version', 'prev')}: added={_added}, changed={_changed}, removed=[]")
        _ver_str = (REPO_ROOT / "VERSION").read_text().strip() if (REPO_ROOT / "VERSION").exists() else "unknown"
        _rf_dest = (REPO_ROOT / "release_flags.json")
        if args.out_wtf_bin is not None and not str(args.out_wtf_bin.resolve()).startswith(str(REPO_ROOT.resolve())):
            _rf_dest = args.out_wtf_bin.resolve().parent / "release_flags.json"
        _rf_dest.write_text(_json.dumps({"version": _ver_str, "flags": _cur_flags}, indent=2) + "\n")

    if args.rc4:
        args.rc2 = True
    if args.rc3:
        args.rc2 = True
    if args.rc2 and (args.stage_markers or not args.debug_monitor or args.nor_release) and not (args.rc4 and args.nor_release):
        ap.error("--rc2 requires marker-free RAM debug-monitor flavour")
    if args.maintenance_diagnostics and not args.maintenance_monitor:
        ap.error("--maintenance-diagnostics requires --maintenance-monitor")
    if args.maintenance_monitor and (not args.rc4 or not args.debug_monitor or args.nor_release or args.stage_markers or args.with_prof_vidrec):
        ap.error("--maintenance-monitor requires marker-free --rc4 --debug-monitor RAM flavour")
    if args.stage_markers and (not args.debug_monitor or args.nor_release):
        ap.error("--stage-markers requires the RAM debug-monitor RC flavour")

    if args.diag6_mask_fiq and not args.stage_markers:
        ap.error("--diag6-mask-fiq requires --stage-markers")

    ext_stage_addr = EXT_IRAM_STAGE_ADDR
    # 1. Assemble payload (staged at 0x22028E00, copied to VA 0x083E7000)
    disp_asm = DEBUG_MONITOR_DISPATCH_ASM
    body_asm = ".org 0xF40\nmon_dispatch:\n    ldr pc, =0x0BF85000\n.ltorg\n"
    hang_chk_asm = "    .space 32"
    hang_mode_asm = ""
    crash_tgt = "swrcon_reboot"
    RADIO_BASE = 0x0BF818D0
    ctx_genius_gate_asm = f"""    push    {{r0, r1, r2, r3, lr}}
    ldr     ip, =0x{RADIO_BASE + 8:08X}         /* radio_is_enabled() */
    blx     ip
    cmp     r0, #0
    pop     {{r0, r1, r2, r3, lr}}
    bxeq    lr                      /* hide Start Radio when Settings > Start Radio is Off */""" if args.with_radio else """    ldr     ip, =0x08A79264         /* Genius Mixes live visible byte (0=Off default, 1=On via Settings > Music Menu) */
    ldrb    ip, [ip]
    cmp     ip, #0
    bxeq    lr                      /* hide Start Genius when Genius Mixes is Off! */"""
    PROF_VIDREC_BASE = 0x0BF85800
    prof_vidrec_exit_asm = "    b       tramp_prof_vidrec_frame" if args.with_prof_vidrec else "    pop     {r1, r2, r3, r4, r5, pc}"
    prof_vidrec_tramps_asm = f"""
.org 0x8A0
tramp_prof_push_screen:
    ldr     pc, [pc, #-4]
    .word   0x{PROF_VIDREC_BASE + 0x08:08X}
tramp_prof_cat_list:
    ldr     pc, [pc, #-4]
    .word   0x{PROF_VIDREC_BASE + 0x0C:08X}""" if args.with_prof_vidrec else ""
    prof_vidrec_frame_tramp_asm = f"""
.org 0x8E8
tramp_prof_vidrec_frame:
    push    {{r0, ip}}
    ldr     ip, [pc, #8]
    blx     ip
    pop     {{r0, ip}}
    pop     {{r1, r2, r3, r4, r5, pc}}
    .word   0x{PROF_VIDREC_BASE:08X}""" if args.with_prof_vidrec else ""
    heap_limit_tail_asm = (
        "    ldr     pc, [pc, #-4]\n    .word   0x0BF80C18"
        if args.ab_harness else
        "    bx      lr"
    )
    early_boot_chain_asm = (
        "    ldr     pc, =0x0BF82CE0"
        if (args.with_recently_added and args.with_liked and args.with_album_artist) else
        "    bx      lr"
    )
    radio_tramps_asm = f"""tramp_radio_can:
    ldr     pc, [pc, #-4]
    .word   0x{RADIO_BASE:08X}              /* radio_can_start */
tramp_radio_start:
    ldr     pc, [pc, #-4]
    .word   0x{RADIO_BASE + 4:08X}              /* radio_start_genius */""" if args.with_radio else ""
    if args.with_prof_vidrec and args.with_f1061_preload:
        heap_limit_sub = "0x01600000"
        f1061_base = 0x0A9B0000
    elif args.with_prof_vidrec:
        heap_limit_sub = "0x01200000"
        f1061_base = 0x0A9B0000
    elif args.with_f1061_preload:
        heap_limit_sub = "0x00450000"
        f1061_base = 0x0BAB0000
    else:
        heap_limit_sub = "0x00100000"
        f1061_base = 0x0BAB0000
    payload_asm = PAYLOAD_ASM.replace(
        "__DEBUG_MONITOR_DISPATCH__", disp_asm
    ).replace(
        "__DEBUG_MONITOR_BODY__", body_asm
    ).replace(
        "__DEBUG_MONITOR_HANG_CHK__", hang_chk_asm
    ).replace(
        "__DEBUG_MONITOR_HANG_MODE__", hang_mode_asm
    ).replace(
        "__CRASH_RECOVERY_TARGET__", crash_tgt
    ).replace(
        "__CTX_GENIUS_GATE__", ctx_genius_gate_asm
    ).replace(
        "__PROF_VIDREC_EXIT__", prof_vidrec_exit_asm
    ).replace(
        "__HEAP_LIMIT_SUB__", heap_limit_sub
    ).replace(
        "__HEAP_LIMIT_TAIL__", heap_limit_tail_asm
    ).replace(
        "__PROF_VIDREC_TRAMPS__", prof_vidrec_tramps_asm
    ).replace(
        "__PROF_VIDREC_FRAME_TRAMP__", prof_vidrec_frame_tramp_asm
    ).replace(
        "__RADIO_TRAMPS__", radio_tramps_asm
    ).replace(
        "__RD_ADDR_GUARD__", "    bl      tramp_rd_addr_guard" if (args.bundle == "snappy" or args.ab_harness) else ""
    ).replace(
        "__DFU_DMA_CALL__", "    ldr     ip, =0x0BF814B0\n    blx     ip" if args.ab_harness else ""
    ).replace(
        "__FIQ_TEST_BRANCH__", """    ldr     r8, =0x0BF000CC         /* FIQ banked r8..r12: zero clobber of interrupted mode regs */
    ldr     r9, [r8]
    cmp     r9, #0
    ldrne   pc, =0x0BF81880         /* Step (a) non-reset proof mode w/ 5-fire storm guard */""" if not (args.nor_release or args.stage_markers or args.rc2) else ""
    ).replace(
        "__UI_HEARTBEAT_ONLY_HOOK__", "" if ((args.nor_release or args.debug_monitor) and args.bundle != "stock" and not args.bisect_no_ui_timer and not args.menus_only) else """ui_heartbeat_only_hook:
    push    {r1, r2}
    ldr     r1, =0x0BF000B8
    mov     r2, #1
    str     r2, [r1]
    pop     {r1, r2}
    ldr     pc, =0x08121074
.ltorg"""
    )
    if args.nor_release or (args.debug_monitor and args.bundle == "snappy"):
        payload_asm = re.sub(
            r"/\* __AB_SCRIPT_BEGIN__ \*/.*?/\* __AB_SCRIPT_END__ \*/",
            "    b       pt_done",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __AB_TOGGLE_BEGIN__ \*/.*?/\* __AB_TOGGLE_END__ \*/",
            "rd_ctrl_ab:\n    b       rd_ctrl_ret",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __TELEM_ART_REQ_BEGIN__ \*/.*?/\* __TELEM_ART_REQ_END__ \*/",
            "",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __TELEM_ART_DONE_BEGIN__ \*/.*?/\* __TELEM_ART_DONE_END__ \*/",
            "",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __TELEM_SCR_RES_BEGIN__ \*/.*?/\* __TELEM_SCR_RES_END__ \*/",
            "",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __DFU_STAGE9_BEGIN__ \*/.*?/\* __DFU_STAGE9_END__ \*/",
            "",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __TELEM_LOG_EVT_BEGIN__ \*/.*?/\* __TELEM_LOG_EVT_END__ \*/",
            "log_event_fn:\n    bx      lr\n",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __TELEM_MON_POKE_BEGIN__ \*/.*?/\* __TELEM_MON_POKE_END__ \*/",
            "",
            payload_asm,
            flags=re.S,
        )
        payload_asm = re.sub(
            r"/\* __TELEM_MON_CALL_BEGIN__ \*/.*?/\* __TELEM_MON_CALL_END__ \*/",
            "",
            payload_asm,
            flags=re.S,
        )
    # Full-monitor silicon-proof builds retain the optional FIQ proof branch.
    # The IRQ-frame-aware recorder no longer fits that branch plus its literals
    # in 191C..1960. Use the otherwise empty heartbeat-only slot, keeping the
    # public FIQ entry, saved LR, native frame path and disarm calls unchanged.
    # RC2, marker and NOR recipes never enter this branch; their bytes stay exact.
    if (args.debug_monitor and args.bundle == "snappy"
            and not (args.nor_release or args.stage_markers or args.rc2
                     or args.bisect_no_ui_timer)):
        proof_pattern = r"    ldr     r8, =0x0BF000CC.*?ldrne   pc, =0x0BF81880[^\n]*"
        proof_blocks = re.findall(proof_pattern, payload_asm, flags=re.S)
        assert len(proof_blocks) == 1, "full-monitor FIQ proof branch is ambiguous"
        proof_block = proof_blocks[0]
        payload_asm = payload_asm.replace(proof_block,
            "    b       fiq_proof_dispatch\nfiq_proof_resume:", 1)
        proof_slot = ".org 0x18F4\n"
        assert payload_asm.count(proof_slot) == 1
        payload_asm = payload_asm.replace(proof_slot, proof_slot +
            "fiq_proof_dispatch:\n" + proof_block +
            "\n    b       fiq_proof_resume\n.ltorg\n", 1)
    compact_irq_return = args.nor_release or (args.debug_monitor and args.bundle == "snappy")
    if not compact_irq_return:
        payload_asm = re.sub(r"    ldr     r8, =0x0BF000CC.*?ldrne   pc, =0x0BF81880[^\n]*", "", payload_asm, flags=re.S)
        payload_asm = payload_asm.replace("crash_exc_fiq:\n", "crash_exc_fiq:\n    ldr pc, [pc, #-4]\n    .word 0x2200AE30\n")
    if compact_irq_return:
        payload_asm = payload_asm.replace(".org 0x600", ".org 0x5C0\n" + TIMER32_FIQ_GATE_ASM + "\n.org 0x600")
        # Reserves the 0xCC8..0xEE0 free gap (right after the Timer32 route at 0xC00..0xCC8)
        # for the Task 073 pinned SPI-stub guard; filled in only for --maintenance-monitor builds.
        payload_asm = payload_asm.replace(".org 0xEE0", ".org 0xACC\n" +
                                          TIMER32_IRQ_RETURN_ASM + "\n.org 0xC00\n" + TIMER32_ARM_ROUTE_ASM +
                                          "\n.org 0xCC8\n__STUB_GUARD__\n.org 0xEE0")
    payload_asm = payload_asm.replace("__STUB_GUARD__", "")
    if args.rc2:
        payload_asm = payload_asm.replace("mov     r1, #0x00100000", "mov     r1, #0")
    payload_code_bytes, payload_syms = assemble_arm_with_symbols(
        payload_asm,
        CAVE_VA,
        save_elf_path=(args.emit_elf_dir / "payload_cave.elf") if args.emit_elf_dir is not None else None,
    )
    payload_code_len = len(payload_code_bytes)
    payload = payload_code_bytes
    assert len(payload) <= 0x19D4, f"Payload exceeds zero cave before 0x083E89D4: {hex(len(payload))}"
    if payload_syms.get("heap_bins_rebuild") is None:
        raise SystemExit("ERROR: symbol heap_bins_rebuild missing from assembled payload!")
    canonical_sym_path = REPO_ROOT / "tools" / "build_symbols.json"
    if canonical_sym_path.is_file() and args.emit_symbol_map is None:
        pinned_syms = json.loads(canonical_sym_path.read_text()).get("symbols", {})
        for req_sym in ("scsi_dfu_hook", "lcd_frame_hook", "heap_bins_rebuild"):
            if req_sym in pinned_syms and pinned_syms[req_sym] != payload_syms.get(req_sym):
                raise SystemExit(
                    f"SYMBOL MAP DRIFT: {req_sym} assembled @ 0x{payload_syms.get(req_sym, 0):08X} != "
                    f"tools/build_symbols.json 0x{pinned_syms[req_sym]:08X}; re-run --emit-symbol-map!"
                )
    print(f"Assembled payload: {len(payload)} bytes (bundle={args.bundle}, ab_harness={args.ab_harness}, debug_monitor={args.debug_monitor})")

    # 2. Build patch table and append it to payload (staged at IRAM_STAGE_ADDR)
    #    so Bds.stripped's 412-byte dead zone is never size-constrained.
    patches = []
    if args.bundle == "snappy":
        patches.extend(SNAPPY_PATCHES)
    # Tag Settings > About version string from repo VERSION file (must match "Snappy YYYY.MM.DD[.N]")
    ver_file = REPO_ROOT / "VERSION"
    if not ver_file.exists():
        raise SystemExit(f"ERROR: missing VERSION file at {ver_file}")
    ver_tag = ver_file.read_text().strip()
    if not re.fullmatch(r"Snappy (\d+\.\d+(\.\d+)?|\d{4}\.\d{2}\.\d{2}(\.\d+)?)", ver_tag):
        raise SystemExit(f"ERROR: VERSION {ver_tag!r} must match ^Snappy (\\d+\\.\\d+(\\.\\d+)?|\\d{{4}}\\.\\d{{2}}\\.\\d{{2}}(\\.\\d+)?)$")
    fmt_new = f"{ver_tag}\x00".encode("ascii")
    assert len(fmt_new) <= 44, f"VERSION string too long for format slot: {ver_tag!r}"
    fmt_new = fmt_new.ljust((len(fmt_new) + 3) & ~3, b"\x00")
    fmt_orig = b"%d.%d.%d\x00\x00\x00\x00%d.%d.%d%s%d\x00\x00\x00\x00%d.%d\x00\x00\x00%d.%d%s%d\x00\x00\x00"[:len(fmt_new)]
    for i in range(0, len(fmt_new), 4):
        o_w = struct.unpack_from("<I", fmt_orig, i)[0]
        n_w = struct.unpack_from("<I", fmt_new, i)[0]
        if o_w != n_w:
            patches.append((0x165B54 + i, o_w, n_w, f"About version tag ({ver_tag}) word {i // 4}"))
    patches.append((SCSI_DFU_FILE_OFF, SCSI_DFU_ORIG, branch_word(SCSI_DFU_VA, CAVE_VA + 0x000), "SCSI to_dfu"))
    if args.ab_harness:
        patches.append((HEAP_LIMIT_FILE_OFF, HEAP_LIMIT_ORIG, branch_word(HEAP_LIMIT_VA, CAVE_VA + 0x7F0), "Heap -= 1MB (MMU 64MB)"))
        patches.append((SCSI_EXEC_FILE_OFF, SCSI_EXEC_ORIG, branch_word(SCSI_EXEC_VA, CAVE_VA + 0x600), "SCSI READ_DEBUG"))
        patches.append((LCD_DRAW_FILE_OFF, LCD_DRAW_ORIG, branch_word(LCD_DRAW_VA, CAVE_VA + 0x700), "LCD FRAME_DRAWN + FB"))
        patches.append((PREFS_DIRTY_FILE_OFF, PREFS_DIRTY_ORIG, branch_word(PREFS_DIRTY_VA, CAVE_VA + 0x19A0, link=False), "SetPrefsDirty -> stash prefs_buf"))
        patches.append((WHEEL_FILE_OFF, WHEEL_ORIG, branch_word(WHEEL_VA, CAVE_VA + 0x800), "WHEEL_EVT"))
        irq_gate = 0x22003114 if args.rc4 else (0x2200AD98 if args.rc3 else (IRAM_STAGE_ADDR + 0xCA0 if compact_irq_return else ext_stage_addr + 0x50A0))
        if compact_irq_return or args.with_prof_vidrec:
            patches.append((IRQ_DISP_FILE_OFF, IRQ_DISP_ORIG,
                            branch_word(IRQ_DISP_VA, irq_gate), "Timer32 H IRQ expiry gate"))
        # 7G v2.0.5 IRQ epilogue: stock dispatcher has consumed Timer F before
        # reselecting shared Timer32 line 7 for FIQ. Registers are still saved.
        irq_return = assemble_arm(TIMER32_IRQ_RETURN_ASM)
        irq_ret_va = 0x2200311C if args.rc4 else (0x2200ADA0 if args.rc3 else (IRAM_STAGE_ADDR + 0xACC if compact_irq_return else 0x2200ADE0))
        patches.append((0x30E4, 0xE8BD0001,
                        branch_word(0x220030E4, irq_ret_va, link=False),
                        "Timer32 IRQ completion -> restore FIQ routing"))
        if not compact_irq_return:
            gate_src = TIMER32_FIQ_GATE_ASM.replace("0x083E891C", "0x083E8924")
            if not args.nor_release:
                gate_src = gate_src.replace("    ldr pc, =0x083E8924", """    ldr r8, =0x0BF000CC
    ldr r9, [r8]
    cmp r9, #0
    ldrne pc, =0x0BF81880
    ldr pc, =0x083E8924""")
            gate = assemble_arm(gate_src)
            assert len(gate) <= 0xA8
            for idx in range(0, len(gate), 4):
                patches.append((0xAE30 + idx, 0, struct.unpack_from("<I", gate, idx)[0], "Timer32 FIQ gate"))
        if args.rc3:
            # Resident low-IRAM veneers (16 B @ 0x2200AD98..0x2200ADA7, right after IRAM_TRAMP_OFF
            # 0xAD80..0xAD97, 164 B below sleep stack low-water 0x2200AE4C..0x2200AE78, and completely
            # outside RetailOS DMA0/DMA1 channel table 0x2200AE7C..0x2200AEBC and high-IRAM audio
            # workspace 0x22010000..0x2203E000) jump to permanent DRAM cave copies @ CAVE_VA+0xCA0 / +0xACC.
            assert payload_syms.get("timer32_irq_dispatch") == CAVE_VA + 0xCA0
            patches.extend([
                (0xAD98, 0, 0xE51FF004, "RC3 resident IRQ dispatch veneer"),
                (0xAD9C, 0, CAVE_VA + 0xCA0, "RC3 resident IRQ dispatch target"),
                (0xADA0, 0, 0xE51FF004, "RC3 resident IRQ return veneer"),
                (0xADA4, 0, CAVE_VA + 0xACC, "RC3 resident IRQ return target"),
            ])
        if args.rc4:
            # Resident kernel .text veneers (16 B @ 0x22003114..0x22003123, inside the dead unreferenced
            # 20-byte ARM9 CP15 async-clock leaf helper 0x22003114..0x22003127 immediately after
            # enable_mmu's unconditional bx lr @ 0x22003110 and +48 B from 0x220030E4).
            assert payload_syms.get("timer32_irq_dispatch") == CAVE_VA + 0xCA0
            patches.extend([
                (0x3114, 0xE3A01103, 0xE51FF004, "RC4 resident .text IRQ dispatch veneer"),
                (0x3118, 0xEE110F10, CAVE_VA + 0xCA0, "RC4 resident .text IRQ dispatch target"),
                (0x311C, 0xE1800001, 0xE51FF004, "RC4 resident .text IRQ return veneer"),
                (0x3120, 0xEE010F10, CAVE_VA + 0xACC, "RC4 resident .text IRQ return target"),
            ])
        assert len(irq_return) <= 0x60
        for idx in ([] if compact_irq_return else range(0, len(irq_return), 4)):
            patches.append((0xADE0 + idx, 0, struct.unpack_from("<I", irq_return, idx)[0],
                            "Timer32 IRQ return"))
        if not args.nor_release and not args.with_prof_vidrec and not (args.debug_monitor and args.bundle == "snappy"):
            patches.append((ART_REQ_FILE_OFF, ART_REQ_ORIG, branch_word(ART_REQ_VA, CAVE_VA + 0x880), "ART_REQ"))
            patches.append((ART_DONE_FILE_OFF, ART_DONE_ORIG, branch_word(ART_DONE_VA, CAVE_VA + 0x8C0), "ART_DRAWN"))
            screen_branch = branch_word(SCREEN_RESOURCE_VA, CAVE_VA + SCREEN_RESOURCE_HOOK_OFF, link=False)
            patches.append((SCREEN_RESOURCE_FILE_OFF, SCREEN_RESOURCE_ORIG, screen_branch, "Named screen resource trace"))
        patches.append((DVFS_TICK_FILE_OFF, DVFS_TICK_ORIG, branch_word(DVFS_TICK_VA, IRAM_TRAMP_VA), "DVFS 100ms tick -> IRAM tramp"))
        # 6-word IRAM trampoline @ 0x2200AD80 -> calls poll_tick_hook (0x083E7980) then branches to 0x220029AC
        b_orig = 0xEA000000 | (((0x220029AC - (IRAM_TRAMP_VA + 0x10 + 8)) >> 2) & 0x00FFFFFF)
        for idx, word in enumerate([0xE92D500F, 0xE59FC008, 0xE12FFF3C, 0xE8BD500F, b_orig, CAVE_VA + 0x980]):
            patches.append((IRAM_TRAMP_OFF + idx * 4, 0x00000000, word, f"IRAM tramp[{idx}]"))
        # 16-word IRAM PC-sampling profiler @ 0x2200ADA0 (only needed for --debug-monitor profiling, dead in --nor-release)
        if not args.nor_release and not (args.debug_monitor and args.bundle == "snappy"):
            patches.append((IRQ_DISP_FILE_OFF, IRQ_DISP_ORIG, branch_word(IRQ_DISP_VA, IRAM_PROF_VA), "IRQ -> IRAM PC profiler"))
            b_irq_orig = 0xEA000000 | (((irq_gate - (IRAM_PROF_VA + 0x38 + 8)) >> 2) & 0x00FFFFFF)
            prof_words = [
                0xE3550001, 0x1A00000B, 0xE59F102C, 0xE5912000,
                0xE3520000, 0x0A000007, 0xE5912004, 0xE3520B1F,
                0x2A000004, 0xE2823001, 0xE5813004, 0xE590303C,
                0xE2811010, 0xE7813102, b_irq_orig, 0x0BF60000,
            ]
            for idx, word in enumerate(prof_words):
                patches.append((IRAM_PROF_OFF + idx * 4, 0x00000000, word, f"IRAM prof[{idx}]"))
        if args.bundle != "stock":
            # Dynamic 5A / Always-60 UI frame-pacing hook (display-off guarded)
            if not args.bisect_no_ui_timer and not args.menus_only:
                patches.append((UI_TIMER_START_FILE_OFF, UI_TIMER_START_ORIG, branch_word(UI_TIMER_START_VA, CAVE_VA + 0x1650), "UI 5A dynamic/always60 timer"))
            else:
                patches.append((UI_TIMER_START_FILE_OFF, UI_TIMER_START_ORIG, branch_word(UI_TIMER_START_VA, CAVE_VA + 0x18F4), "UI heartbeat-only hook (bisect)"))
        else:
            patches.append((UI_TIMER_START_FILE_OFF, UI_TIMER_START_ORIG, branch_word(UI_TIMER_START_VA, CAVE_VA + 0x18F4), "UI heartbeat-only hook (stock)"))
        if args.bundle != "stock":
            # TBitmapShowcaseView::OnTick 28 ms stock-rate gate (keeps Ken Burns pan at stock cadence during 60 fps scroll)
            if not args.bisect_no_pan_gate and not args.menus_only:
                patches.append((PAN_TICK_FILE_OFF, PAN_TICK_ORIG, branch_word(PAN_TICK_VA, CAVE_VA + 0x16F8, link=False), "Ken Burns 33ms pan gate"))
            # Hold-Select (0.5 s) Pop-Up Menu: Like/Unlike first (NP + song lists), Browse Artist before Browse Album, hide Genius
            patches.append((HOLD_SELECT_MS_OFF, HOLD_SELECT_MS_ORIG, 0xE3A01F7D, "Hold-Select 500ms threshold"))
            patches.append((CTX_ADD_ITEM_OFF, CTX_ADD_ITEM_ORIG, branch_word(CTX_ADD_ITEM_VA, CAVE_VA + 0x1750, link=False), "Context menu Like/Artist/Album + hide Genius"))
            patches.append((RES_LOOKUP_OFF, RES_LOOKUP_ORIG, branch_word(RES_LOOKUP_VA, CAVE_VA + 0x1830, link=False), "Dynamic Like/Unlike string lookup (NP + lists)"))
            patches.append((NP_ADD_OTG_OFF, NP_ADD_OTG_ORIG, branch_word(NP_ADD_OTG_VA, CAVE_VA + 0x1838, link=False), "NowPlaying Like/Unlike 5-star toggle + redraw"))
            patches.append((SONGLIST_CTX_OFF, SONGLIST_CTX_ORIG, branch_word(SONGLIST_CTX_VA, CAVE_VA + 0x1840, link=False), "Song-list context rating capture"))
            patches.append((0x08129848 - 0x08000000 + 0xAED8, 0xE92D407C, branch_word(0x08129848, CAVE_VA + 0x8B8, link=False), "ShowContextualMenu allowlist: NP + song lists only (suppress all non-song category lists)"))
            patches.append((0x0822E5DC - 0x08000000 + 0xAED8, 0x1A00004F, 0x1A000066, "Suppress Hold-Select pop-up on non-song category branch in TrackList"))
            patches.append((LIST_ADD_OTG_OFF, LIST_ADD_OTG_ORIG, branch_word(LIST_ADD_OTG_VA, CAVE_VA + 0x1848, link=False), "Song-list Like/Unlike 5-star toggle"))
            # Hide Genius Mixes by default in Music Menu (def_on = 0; bit-13 remap removed because 0x080C7454 already uses 0x2000)
            patches.append((GENIUS_MIX_DEF_OFF, GENIUS_MIX_DEF_ORIG, 0xE1A00000, "Genius Mixes def_on = 0"))
            # Note: No On-The-Go (0x08108FCC, 0x08108924), No Genius row (0x081695B4), and --with-np-marquee
            # (0x08823400, 0x08823494) are applied at early boot by ui_reorder_main_menu_c when --with-album-artist
            # is enabled, freeing 60 B in payload+patch_table so --bundle snappy --nor-release fits cleanly!
            if not args.with_album_artist:
                patches.append((0x08108FCC - 0x08000000 + 0xAED8, 0xE92D4038, 0xE12FFF1E, "No On-The-Go: LoadOTG -> bx lr"))
                patches.append((0x08108924 - 0x08000000 + 0xAED8, 0xEBFD2491, 0xE1A00000, "No On-The-Go: skip CreateOTG_Wrapper"))
                patches.append((0x081695B4 - 0x08000000 + 0xAED8, 0xE59D9028, 0xE3A09000, "No Genius row in Music > Playlists"))
            # Fix right-pane preview art for Shuffle Liked / Recently Added / Music > Liked
            if args.with_album_artist and not args.bisect_no_switch_layout:
                patches.append((0x08129708 - 0x08000000 + 0xAED8, 0xEB056FA5, branch_word(0x08129708, CAVE_VA + 0x1828, link=False), "SwitchLayout preview fix (Shuffle/Showcase)"))
        if args.with_loudness:
            patches.append((LOUD_SC_FILE_OFF, LOUD_SC_ORIG, branch_word(LOUD_SC_VA, CAVE_VA + 0x1960), "Automatic loudness (UpdateSoundCheck)"))
        if args.with_radio:
            patches.append((RADIO_CAN_FILE_OFF, RADIO_CAN_ORIG, branch_word(RADIO_CAN_VA, CAVE_VA + 0x1968, link=False), "Start Radio CanStartGenius hook"))
            patches.append((RADIO_START_FILE_OFF, RADIO_START_ORIG, branch_word(RADIO_START_VA, CAVE_VA + 0x1970, link=False), "Start Radio StartGenius hook"))
            patches.append((0x0827CAD8 - 0x08000000 + 0xAED8, 0xEAFC5F13, branch_word(0x0827CAD8, CAVE_VA + 0x1880, link=False), "Hide Music > Genius Mixes CROS item always"))
        if args.with_liked:
            # Music > Liked, Main Menu > Shuffle Liked, Settings > Main/Music Menu toggles, and Settings > 60 fps (Dynamic / Always 60)
            patches.append((RADIO_SHOW_60FPS_OFF, RADIO_SHOW_60FPS_ORIG, 0xE3A01000 if args.menus_only else 0xE3A01001, "Settings > 60 fps hidden" if args.menus_only else "Settings > 60 fps always visible"))
            patches.append((RADIO_UNHIDE_MENUS_OFF, RADIO_UNHIDE_MENUS_ORIG, 0xEA000003, "Shuffle Liked & Liked obey Settings Main/Music Menu"))
            patches.append((MUSIC_LIKED_STR_INIT_OFF, MUSIC_LIKED_STR_INIT_ORIG, 0x0DAD00AE, "Settings > Music Menu Liked string ID"))
            patches.append((MUSIC_LIKED_LOOKUP_OFF, MUSIC_LIKED_LOOKUP_ORIG, 0x0DAD00AE, "Music Menu Liked pref lookup string ID"))
            patches.append((MUSIC_LIKED_TOGGLE_OFF, MUSIC_LIKED_TOGGLE_ORIG, 0x0DAD00AE, "Settings > Music Menu Liked toggle string ID"))
            patches.append((MUSIC_LIKED_CROS_OFF, MUSIC_LIKED_CROS_ORIG, 0x0DAD00AE, "Music Menu Liked string ID"))
            patches.append((MAIN_RADIO_STR0_OFF, MAIN_RADIO_STR0_ORIG, 0x75685300, "Main Menu Shuffle Liked screen name[0]"))
            patches.append((MAIN_RADIO_STR1_OFF, MAIN_RADIO_STR1_ORIG, 0x535F4C66, "Main Menu Shuffle Liked screen name[1]"))
            patches.append((MUSIC_RADIO_STR0_OFF, MUSIC_RADIO_STR0_ORIG, 0x4C000000, "Music Menu Liked screen name[0]"))
            patches.append((MUSIC_RADIO_STR1_OFF, MUSIC_RADIO_STR1_ORIG, 0x64656B69, "Music Menu Liked screen name[1]"))
            patches.append((PREFS_GET_BOOL_OFF, PREFS_GET_BOOL_ORIG, branch_word(PREFS_GET_BOOL_VA, CAVE_VA + 0x1850, link=False), "Prefs::GetBool invert 0x8248 (Liked default On)"))
            patches.append((PREFS_SET_MAIN_OFF, PREFS_SET_MAIN_ORIG, branch_word(PREFS_SET_MAIN_VA, CAVE_VA + 0x1858, link=False), "Prefs::SetBool_Main invert 0x8248"))
            patches.append((PREFS_SET_MUSIC_OFF, PREFS_SET_MUSIC_ORIG, branch_word(PREFS_SET_MUSIC_VA, CAVE_VA + 0x1860, link=False), "Prefs::SetBool_Music invert 0x8248"))
            patches.append((PUSH_SCREEN_OFF, PUSH_SCREEN_ORIG, branch_word(PUSH_SCREEN_VA, CAVE_VA + 0x1868, link=False), "PushScreen -> Shuffle Liked / Liked / 60 fps toggle"))
            patches.append((DBQUERY_FILTER_OFF, DBQUERY_FILTER_ORIG, branch_word(DBQUERY_FILTER_VA, CAVE_VA + 0x1870, link=False), "DBQuery rating==100 filter for Liked"))
            patches.append((MAIN_MENU_CTRL_CAP_OFF, MAIN_MENU_CTRL_CAP_ORIG, branch_word(MAIN_MENU_CTRL_CAP_VA, CAVE_VA + 0x1878, link=False), "Capture TMainMenuController*"))
        if args.with_menu_cleanup:
            # 1. Keep compilation sorting permanently ON (decoupled from Music > Compilations menu item)
            patches.append((0x081E3130 - 0x08000000 + 0xAED8, 0xE5901024, 0xE3A00001, "IsCompilationsSortingEnabled -> mov r0, #1"))
            patches.append((0x081E3134 - 0x08000000 + 0xAED8, 0xE59F2030, 0xE12FFF1E, "IsCompilationsSortingEnabled -> bx lr"))
            # 2. Remove Music[5] (Compilations) from Music Menu and Settings > Music Menu (compact 12->11 items, 13->12 rows)
            patches.append((0x081E1EC0 - 0x08000000 + 0xAED8, 0xE3A04007, 0xE3A04006, "MusicMenu Liked index 7 -> 6"))
            patches.append((0x081E1FA0 - 0x08000000 + 0xAED8, 0xE8BD8070, branch_word(0x081E1FA0, CAVE_VA + 0x1990, link=False), "Compact MusicMenu (drop Compilations)"))
            patches.append((0x081E20AC - 0x08000000 + 0xAED8, 0xE1A00009, branch_word(0x081E20AC, CAVE_VA + 0x1998, link=False), "Hide Music/Main Compilations CROS IDs"))
            for va, orig, new, desc in [
                (0x081E0370, 0xE3A0000D, 0xE3A0000C, "ResetMusicMenu count 13->12"),
                (0x081E0378, 0xE3A0600C, 0xE3A0600B, "ResetMusicMenu loop 12->11"),
                (0x081E12BC, 0xE351000D, 0xE351000C, "MusicMenu label cmp 13->12"),
                (0x081E205C, 0xE3A0000D, 0xE3A0000C, "LoadMusicMenu count 13->12"),
                (0x081E2068, 0xE3A0800C, 0xE3A0800B, "LoadMusicMenu loop 12->11"),
                (0x081E2434, 0x0350000C, 0x0350000B, "Settings MusicMenu Reset highlight 12->11"),
                (0x081E2450, 0xE356000D, 0xE356000C, "Settings MusicMenu row count 13->12"),
                (0x081E2FFC, 0xE3A0300D, 0xE3A0300C, "MusicMenu lookup count 13->12"),
                (0x081DC8D8, 0xE350000C, 0xE350000B, "Settings MusicMenu Reset row 12->11"),
            ]:
                patches.append((va - 0x08000000 + 0xAED8, orig, new, desc))
            # 3. Remap non-music + Composers + Genius Mixes pkeys to unused 0-bits (default Off wins over stock disk!)
            patches.append((0x080C7320 - 0x08000000 + 0xAED8, 0xE2400902, branch_word(0x080C7320, CAVE_VA + 0x1980, link=False), "Prefs pkey->bit remap (default Off)"))
            patches.append((0x080D717C - 0x08000000 + 0xAED8, 0xE2400902, branch_word(0x080D717C, CAVE_VA + 0x1988, link=False), "Prefs pkey->word remap (Main Word 1)"))
        if args.with_crossfade:
            patches.append((0x08172FC8 - 0x08000000 + 0xAED8, 0xE5912020, branch_word(0x08172FC8, CAVE_VA + 0x12F8), "Crossfade track-open hook"))
            patches.append((0x0818C4D8 - 0x08000000 + 0xAED8, 0xEBFA8350, branch_word(0x0818C4D8, CAVE_VA + 0x1300), "Crossfade PCM write hook"))
            patches.append((0x0802D2BC - 0x08000000 + 0xAED8, 0x220073B0, 0x0BF82030, "Crossfade PCMQueue::Reset hook"))
            patches.append((0x0802D2B4 - 0x08000000 + 0xAED8, 0x220072CC, 0x0BF82034, "Crossfade PCMQueue::Open hook"))
            patches.append((0x081E1D50 - 0x08000000 + 0xAED8, 0xE92D4010, branch_word(0x081E1D50, CAVE_VA + 0x1308, link=False), "Crossfade Settings > SortBy toggle"))
        if args.with_album_artist:
            for va, orig, new, desc in [
                (0x0808A420, 0xEB003569, branch_word(0x0808A420, CAVE_VA + 0x07C0), "AA ReadTrackList start reset"),
                (0x0808AC48, 0xEBFF78C5, branch_word(0x0808AC48, CAVE_VA + 0x07C8), "AA mhit start clear"),
                (0x0808AD30, 0xEA0000EC, branch_word(0x0808AD30, CAVE_VA + 0x07D0, link=False), "AA parse MHOD 22 (albumartist)"),
                (0x0808B130, 0xE59400BC, branch_word(0x0808B130, CAVE_VA + 0x07D8), "AA mhit done commit side tables"),
                (0x080B33C8, 0xE3570000, branch_word(0x080B33C8, CAVE_VA + 0x07E0), "AA skip MHOD 52 for sort_key=7"),
                (0x0808A304, 0xEB0105D9, branch_word(0x0808A304, CAVE_VA + 0x07E8), "AA skip MHOD 53 for sort_key=7"),
                (0x0803A848, 0xEB004068, branch_word(0x0803A848, CAVE_VA + 0x0858), "AA CompareTrackRecords sort key 1"),
                (0x0803A858, 0xEB004064, branch_word(0x0803A858, CAVE_VA + 0x0858), "AA CompareTrackRecords sort key 2"),
                (0x0803A85C, 0xE5D50015, branch_word(0x0803A85C, 0x0803A800, link=False), "AA CompareTrackRecords Unicode collator"),
                (0x080494C0, 0xEA00054A, branch_word(0x080494C0, CAVE_VA + 0x0860, link=False), "AA GetItemDispArtistPtrLen -> eff_aa"),
                (0x080824FC, 0x0598102C, 0x0B000000 | (branch_word(0x080824FC, CAVE_VA + 0x0868) & 0x00FFFFFF), "AA BuildCategoryList store eff_aa"),
                (0x080C6C64, 0xE594002C, branch_word(0x080C6C64, CAVE_VA + 0x0870), "AA ArtistsCallback store eff_aa"),
                (0x080C6C6C, 0xE5940030, branch_word(0x080C6C6C, CAVE_VA + 0x0958), "AA ArtistsCallback store disp_aa"),
                (0x080D7B0C, 0xEBFDCB50, branch_word(0x080D7B0C, CAVE_VA + 0x0860), "AA DBQuery::FilterItem artist -> eff_aa"),
                (0x080BF4F4, 0xE594102C, branch_word(0x080BF4F4, CAVE_VA + 0x0878), "AA AlbumsCallback multi-artist check"),
                (0x080BF53C, 0xE594002C, branch_word(0x080BF53C, CAVE_VA + 0x0870), "AA AlbumsCallback store eff_aa"),
                (0x080BF544, 0xE5940030, branch_word(0x080BF544, CAVE_VA + 0x0958), "AA AlbumsCallback store disp_aa"),
                (0x08217B74, 0xEB0204F0, branch_word(0x08217B74, CAVE_VA + 0x0960), "AA Browse Artist 1 -> eff_aa"),
                (0x0821B028, 0xEB01F7C3, branch_word(0x0821B028, CAVE_VA + 0x0960), "AA Browse Artist 2 -> eff_aa"),
                (0x0822D5E0, 0xEB01AE55, branch_word(0x0822D5E0, CAVE_VA + 0x0960), "AA Browse Artist 3 -> eff_aa"),
                (0x0803A750, 0xEB025504, branch_word(0x0803A750, CAVE_VA + 0x0968), "AA Unified collation (CompareTrackRecords 4-arg)"),
                (0x0803A818, 0xEBFFFF55, branch_word(0x0803A818, CAVE_VA + 0x0970), "AA Unified collation (CompareTrackRecords 5-arg)"),
                (0x08048FA8, 0xEB00E40F, branch_word(0x08048FA8, CAVE_VA + 0x0978), "AA Artist->Albums chronological sort + warm cache"),
            ]:
                patches.append((va - 0x08000000 + 0xAED8, orig, new, desc))
            # Note: 0x08048FE0 (BuildArtistsList) is patched at early boot by ui_reorder_main_menu_c under ENABLE_CAT_CACHE.
        if args.with_np_marquee and not args.with_album_artist:
            for va, orig, new, desc in [
                (0x08823400, 0x00000001, 0x00000005, "NowPlaying Artist marquee enable (TAppleMarqueeView)"),
                (0x08823494, 0x00000001, 0x00000005, "NowPlaying Album marquee enable (TAppleMarqueeView)"),
            ]:
                patches.append((va - 0x08000000 + 0xAED8, orig, new, desc))
        if args.with_recently_added:
            # Main Menu reorder into Mini order (Music, Shuffle Liked, Recently Added, Shuffle Songs, ..., Settings)
            # is performed once at early boot by main_menu_reorder_fn @ 0x0BF80360 (from heap_limit_hook).
            pass
        # Warm-reboot-surviving crash breadcrumbs -> 0x2203F800
        patches.append((ABORT_FILE_OFF, ABORT_ORIG, branch_word(ABORT_VA, CAVE_VA + 0x11A0, link=False), "Crash abort breadcrumb"))
        patches.append((0x0802DCFC - 0x08000000 + 0xAED8, 0xE92D5FFF, branch_word(0x0802DCFC, CAVE_VA + 0x11C4, link=False), "Direct undef handler -> crash_exc_undef"))
        patches.append((0x0802DD28 - 0x08000000 + 0xAED8, 0xE92D5FFF, branch_word(0x0802DD28, CAVE_VA + 0x11EC, link=False), "Direct pabt handler -> crash_exc_pabt"))
        patches.append((0x0802DD40 - 0x08000000 + 0xAED8, 0xE92D5FFF, branch_word(0x0802DD40, CAVE_VA + 0x1214, link=False), "Direct dabt handler -> crash_exc_dabt"))
        patches.append((0x0802DD70 - 0x08000000 + 0xAED8, 0xE92D5FFF, branch_word(0x0802DD70, CAVE_VA + 0x5C0 if compact_irq_return else CAVE_VA + 0x191C, link=False), "Direct fiq handler -> crash_exc_fiq (HW WDT)"))
        if args.bundle != "stock" and not args.menus_only:
            # Switchable size-binned skip-table heap hooks (ON by default via [0x0BF000A0]=2 -> auto-rebuild)
            patches.append((HEAP_MALLOC_OFF, HEAP_MALLOC_ORIG, branch_word(HEAP_MALLOC_VA, CAVE_VA + 0x1320, link=False), "Heap malloc skip-table"))
            patches.append((HEAP_UNLINK1_OFF, HEAP_UNLINK1_ORIG, branch_word(HEAP_UNLINK1_VA, CAVE_VA + 0x1400), "Heap unlink1 skip-table"))
            patches.append((HEAP_UNLINK2_OFF, HEAP_UNLINK2_ORIG, branch_word(HEAP_UNLINK2_VA, CAVE_VA + 0x1418), "Heap unlink2 skip-table"))
            patches.append((HEAP_UNLINK3_OFF, HEAP_UNLINK3_ORIG, branch_word(HEAP_UNLINK3_VA, CAVE_VA + 0x142C), "Heap unlink3 skip-table"))
            patches.append((HEAP_UNLINK4_OFF, HEAP_UNLINK4_ORIG, branch_word(HEAP_UNLINK4_VA, CAVE_VA + 0x1440), "Heap unlink4 skip-table"))
            patches.append((HEAP_INSERT_OFF, HEAP_INSERT_ORIG, branch_word(HEAP_INSERT_VA, CAVE_VA + 0x1460, link=False), "Heap insert skip-table"))

    for va, original, target, label in [
        (0x08111B80, 0xE92D40F8, 0x083E8000, "Grouped serialized resources"),
        (0x082855A4, 0xE1A01000, 0x083E8008, "Grouped scene names"),
        (0x081E2284, 0xE92D4FF8, 0x083E8010, "Combined Menus native getter routing"),
        (0x081E2380, 0xE1560000, 0x083E8018, "Combined Menus Main selected index"),
        (0x081E2420, 0xE1560000, 0x083E8018, "Combined Menus Music selected index"),
        (0x081D1410, 0xE3500021, 0x083E8020, "Combined Menus native action routing"),
        (0x081D14A8, 0xEB003B5B, 0x083E8028, "Combined Menus native reset scopes"),
    ]:
        patches.append((va - 0x08000000 + 0xAED8, original, branch_word(va,target,link=va in (0x081E2380,0x081E2420,0x081D14A8)), label))
    patches.append((0x081E0BF0 - 0x08000000 + 0xAED8, 0x03A00022, 0x03A0001D, "Combined Menus row count"))
    payload_code_len = len(payload)
    cave_code_sha256 = hashlib.sha256(payload_code_bytes).hexdigest()
    patch_table_off = (payload_code_len + 3) & ~3
    patch_table_bytes = bytearray(b"\x00" * (patch_table_off - payload_code_len))
    for off, orig, new, _desc in patches:
        patch_table_bytes.extend(struct.pack("<III", off, orig, new))
    patch_table_bytes.extend(struct.pack("<I", 0))
    while len(patch_table_bytes) % 16:
        patch_table_bytes.append(0)
    payload = payload + bytes(patch_table_bytes)
    assert len(payload) <= 0x2000, f"Payload+table too large: {len(payload)}"

    res_lookup_extra = ""
    if args.with_radio:
        res_lookup_extra += """    ldr     ip, =0x0DAD00E3         /* ContextualMenu_StartGenius_String -> "Start Radio" */
    cmp     r2, ip
    beq     rlh4_start_radio_fn
    ldr     ip, =0x0DAD00BE         /* Settings > Music Menu Genius Mixes -> "Start Radio" */
    cmp     r2, ip
    beq     rlh4_start_radio_fn
"""
    if args.with_crossfade:
        res_lookup_extra += """    ldr     ip, =0x0DAD0B48         /* SettingsMenu_SortBy_String -> "Crossfade" */
    cmp     r2, ip
    ldreq   pc, =0x0BF81440
    ldr     ip, =0x0DAD0B5D         /* SortBy First -> Crossfade value */
    cmp     r2, ip
    ldreq   pc, =0x0BF81448
    ldr     ip, =0x0DAD0B5E         /* SortBy Last -> Crossfade value */
    cmp     r2, ip
    ldreq   pc, =0x0BF81448
"""
    if args.with_liked:
        res_lookup_extra += """    ldr     ip, =0x0DAD0688         /* Music > Liked screen title -> "Liked" while Liked active */
    cmp     r2, ip
    bne     1f
    push    {r3}
    ldr     ip, =0x0BF800E8
    ldr     r3, [ip, #0]
    ldr     ip, [ip, #4]
    orr     ip, r3, ip
    pop     {r3}
    cmp     ip, #0
    adrne   r0, rlh4_liked
    bxne    lr
1:
"""
    if args.with_recently_added:
        res_lookup_extra += """    ldr     ip, =0x0DAD00A9         /* MainMenu_Speakers -> "Recently Added" */
    cmp     r2, ip
    beq     rlh4_recent_added_fn
    ldr     ip, =0x0DAD0687         /* Albums screen title -> "Recently Added" while active */
    cmp     r2, ip
    bne     rlh4_not_alb_hdr
    ldr     ip, =0x0BF800F8
    ldr     ip, [ip]
    cmp     ip, #0
    bne     rlh4_recent_added_fn
rlh4_not_alb_hdr:
"""
    if args.with_liked:
        res_lookup_extra += """    ldr     ip, =0x0DAD00AA         /* MainMenu_Radio -> "Shuffle Liked" */
    cmp     r2, ip
    adreq   r0, rlh4_shuf_liked
    bxeq    lr
    ldr     ip, =0x0DAD00AE         /* MusicMenu_Radio -> "Liked" */
    cmp     r2, ip
    adreq   r0, rlh4_liked
    bxeq    lr
    ldr     ip, =0x0DAD0B4C         /* SettingsMenu_RadioRegions_String -> "60 fps: Dynamic" / "60 fps: Always 60" */
    cmp     r2, ip
    bne     rlh4_orig
    ldr     ip, =0x0BF000B4         /* always_60 flag (0=Dynamic, 1=Always 60) */
    ldr     ip, [ip]
    cmp     ip, #0
    adreq   r0, rlh4_fps_dyn
    adrne   r0, rlh4_fps_always
    bx      lr"""

    # Invert pkey 0x8241 (unused bit 13) so Start Radio defaults On (0 on disk -> 1 On, 1 on disk -> 0 Off)
    invert_8241 = args.with_radio or (args.with_genius_off and not args.with_menu_cleanup)
    music_menu_radio_init = (
        "    /* Start Radio uses MusicMenu[1] (0x8241, bit 13, def_on=1); CROS item 0x0DAD0796 hidden via 0x0827CAD8 hook */"
        if args.with_radio else
        "    strb    r3, [r0, #(1*20 + 16)]  /* Genius Mixes def_on = 0 */"
    )
    xfade_ext_asm = r"""
.org 0x13B0
xfade_open_hook:
    push    {r0, r1, r3, lr}
    ldr     r0, [r1, #0xC]
    ldr     ip, =0x0BF82028
    blx     ip
    pop     {r0, r1, r3, lr}
    ldr     r2, [r1, #0x20]
    bx      lr
.ltorg
.org 0x13D0
xfade_pcm_hook:
    push    {r4, lr}
    add     r4, sp, #8
    sub     sp, sp, #8
    str     r3, [sp, #0]
    str     r4, [sp, #4]
    mov     r3, r2
    mov     r2, r1
    mov     r1, r0
    mov     r0, r9
    ldr     ip, =0x0BF8202C
    blx     ip
    add     sp, sp, #8
    pop     {r4, pc}
.ltorg
.org 0x1420
xfade_toggle_hook:
    push    {r0, lr}
    ldr     ip, =0x0BF82024
    blx     ip
    pop     {r0, lr}
    ldr     pc, =0x081E1344
.ltorg
.org 0x1440
xfade_res_label:
    adr     r0, xfade_str_label
    bx      lr
xfade_res_val:
    push    {r1, r2, r3, lr}
    ldr     ip, =0x0BF82020
    blx     ip
    cmp     r0, #1
    adreq   r0, xfade_str_2s
    beq     xrv_ret
    cmp     r0, #2
    adreq   r0, xfade_str_4s
    beq     xrv_ret
    cmp     r0, #3
    adreq   r0, xfade_str_6s
    adrne   r0, xfade_str_off
xrv_ret:
    pop     {r1, r2, r3, pc}
xfade_str_label:
    .asciz  "Crossfade"
.balign 4
xfade_str_off:
    .asciz  "Off"
.balign 4
xfade_str_2s:
    .asciz  "2 s"
.balign 4
xfade_str_4s:
    .asciz  "4 s"
.balign 4
xfade_str_6s:
    .asciz  "6 s"
.balign 4
.ltorg""" if args.with_crossfade else ""
    ext_fiq_test_count_asm = r"""
.org 0x1880
/* 0x0BF81880: Step (a) non-reset Timer H FIQ counter + 5-fire storm guard (test images only).
 * Armed only when [0x0BF000CC] != 0 (0 = normal reset mode).
 * Clears Timer H TSTAT (0x3C700100+0x18 = 0x07), increments [0x0BF000CC], and once count >= 6
 * (5 firings starting from 1) self-disarms Timer H (THCMD=0, THCON=0) and masks VIC0 IRQ 7
 * so even a TSTAT-clear bug cannot cause an FIQ storm. */
ext_fiq_test_count:
    ldr     r9, =0x3C700100
    mov     r10, #0x07
    str     r10, [r9, #0x18]        /* TSTAT = 0x07 (clear Timer H pending IRQ) */
    ldr     r10, [r8]
    add     r10, r10, #1
    str     r10, [r8]               /* [0x0BF000CC]++ */
    cmp     r10, #6
    blo     eftc_rearm
    /* Storm guard: 5 firings reached -> self-disarm Timer H + VIC0 IRQ 7 */
    mov     r10, #0
    str     r10, [r9, #0x04]        /* THCMD = 0 (stop Timer H) */
    str     r10, [r9, #0x00]        /* THCON = 0 (disable Timer H IRQ) */
    ldr     r9, =0x38E00000
    mov     r10, #0x80
    str     r10, [r9, #0x14]        /* VIC0INTENCLEAR = (1 << 7) */
    subs    pc, lr, #4              /* return from FIQ cleanly */
eftc_rearm:
    mov     r10, #0x03
    str     r10, [r9, #0x04]        /* THCMD = CLR | EN (re-arm next 1 s tick) */
    subs    pc, lr, #4
.ltorg""" if not (args.nor_release or args.stage_markers or args.rc2) else ""
    if args.rc2:
        # Preserve diag8 call-site bytes. Only the diagnostics behind these
        # entries disappear; retain caller I and unmask F after routing.
        ext_fiq_test_count_asm = """.org 0x1880
wdt_arm_masked:
    b rc2_arm_mask
wdt_feed_entry:
    b hw_wdt_feed
rc2_arm_mask:
    mrs r1,cpsr
    push {r1,lr}
    orr r2,r1,#0xc0
    msr cpsr_c,r2
    bl hw_wdt_arm
    pop {r1,lr}
    mrs r2,cpsr
    bic r2,r2,#0x80
    and r1,r1,#0x80
    orr r2,r2,r1
    msr cpsr_c,r2
    bx lr
.ltorg"""
    ext_asm = EXT_PAYLOAD_ASM.replace("0x083E7C80", "0x083E7C80" if compact_irq_return else "0x0BF85080").replace("0x083E7C00", "0x083E7C00" if compact_irq_return else "0x0BF85000").replace(
        "__GENIUS_PREFS_INV__",
        "    subne   ip, ip, #7              /* 0x00008241 Start Radio (bit 13, default On) */\n    cmpne   r1, ip" if invert_8241 else ""
    ).replace(
        "__RES_LOOKUP_LIKED_IDS__",
        res_lookup_extra
    ).replace(
        "__MUSIC_MENU_RADIO_INIT__",
        music_menu_radio_init
    ).replace(
        "__XFADE_EXT_ASM__",
        xfade_ext_asm
    ).replace(
        "__EXT_FIQ_TEST_COUNT__",
        ext_fiq_test_count_asm
    ).replace(
        "__ABDB_WDTCON_CFG_VA__",
        f"0x{ABDB_HDR_ADDR + ABDB_OFF_WDTCON_CFG:08X}"
    ).replace(
        "__ABDB_OFF_FLASH_GUARD__",
        f"0x{ABDB_OFF_FLASH_GUARD:02X}"
    ).replace(
        "__ABDB_OFF_DISK_MODE__",
        f"0x{ABDB_OFF_DISK_MODE:02X}"
    ).replace(
        "__ABDB_OFF_WDTCON_CFG__",
        f"0x{ABDB_OFF_WDTCON_CFG:02X}"
    ).replace(
        "__ABDB_DEFAULT_WDTCON_CFG__",
        f"0x{ABDB_DEFAULT_WDTCON_CFG:08X}"
    ).replace(
        "__EARLY_BOOT_CHAIN__",
        early_boot_chain_asm
    )
    if args.nor_release or (args.debug_monitor and args.bundle == "snappy"):
        ext_asm = re.sub(
            r"/\* __MON_WRITE_ONLY_BEGIN__ \*/.*?/\* __MON_WRITE_ONLY_END__ \*/",
            "",
            ext_asm,
            flags=re.S,
        )
    if args.rc2:
        ext_asm = ext_asm.replace("mov     r1, #0x00100000", "mov     r1, #0")
        ext_asm = ext_asm.replace("    bl      hw_wdt_arm", "    bl wdt_arm_masked")
        ext_asm = ext_asm.replace("    bl      hw_wdt_feed", "    bl wdt_feed_entry")
        ext_asm = ext_asm.replace(f"0x{ABDB_DEFAULT_WDTCON_CFG:08X}", "0x00000000")
        ext_asm = ext_asm.replace("    cmp     r2, #0\n    strne   r2, [r1, #0x00]         /* WDTCON = calibrated ~20 s reset-enable config */",
                                  "    nop\n    nop /* diag8 L2 disabled; P3 latch removed */")
    ext_payload, ext_syms = (
        assemble_arm_with_symbols(
            ext_asm,
            EXT_DRAM_VA,
            save_elf_path=(args.emit_elf_dir / "ext_asm.elf") if args.emit_elf_dir is not None else None,
        )
        if args.ab_harness
        else (b"", {})
    )
    diag4_blob = b""
    if args.emit_symbol_map is not None:
        sym_doc = {
            "schema_version": 1,
            "cave_va": CAVE_VA,
            "cave_code_len": payload_code_len,
            "ext_va": EXT_DRAM_VA,
            "ext_code_va": EXT_DRAM_VA + EXT_CODE_START_OFF,
            "abdb_hdr_addr": ABDB_HDR_ADDR,
            "abdb_offsets": abdb_offsets_dict(),
            "symbols": {**payload_syms, **ext_syms},
        }
        args.emit_symbol_map.parent.mkdir(parents=True, exist_ok=True)
        args.emit_symbol_map.write_text(json.dumps(sym_doc, indent=2, sort_keys=True) + "\n")
        print(f"Wrote canonical symbol map -> {args.emit_symbol_map} ({len(sym_doc['symbols'])} symbols)")
        return
    verified_c_entries: dict[int, str] = {}
    def verify_c_entry_vector(elf_p: Path, raw_bin: bytes, base_va: int, vec_sym: str, expected_syms: list[str]) -> None:
        nm_out = subprocess.run(["arm-none-eabi-nm", str(elf_p)], capture_output=True, text=True, check=True).stdout
        syms: dict[str, int] = {}
        for line in nm_out.splitlines():
            parts = line.split()
            if len(parts) >= 3:
                if parts[2] == "$t" or parts[2].startswith("$t."):
                    continue  # Lever A: Thumb C bodies allowed; entry vector + veneers verified ARM below
                syms[parts[2]] = int(parts[0], 16)
        if syms.get(vec_sym) != base_va:
            raise SystemExit(f"ERROR: {vec_sym} is 0x{syms.get(vec_sym, 0):08X}, expected 0x{base_va:08X}")
        end_va = base_va + len(raw_bin)
        for idx, sname in enumerate(expected_syms):
            slot_va = base_va + idx * 4
            if sname not in syms:
                raise SystemExit(f"ERROR: missing ELF symbol {sname} in {elf_p.name}")
            sym_va = syms[sname]
            veneer_va = syms.get(f"__{sname}_from_arm")
            if not (base_va <= sym_va < end_va):
                raise SystemExit(f"ERROR: {sname}=0x{sym_va:08X} outside [0x{base_va:08X}, 0x{end_va:08X})")
            word = struct.unpack_from("<I", raw_bin, idx * 4)[0]
            if (word & 0xFF000000) != 0xEA000000:
                raise SystemExit(f"ERROR: {vec_sym}+{idx*4:#x} is 0x{word:08X}, expected ARM 'b' instruction")
            imm = word & 0x00FFFFFF
            if imm & 0x00800000:
                imm |= ~0x00FFFFFF
            tgt = (slot_va + 8 + (imm << 2)) & 0xFFFFFFFF
            valid_tgts = {sym_va} if (sym_va & 3) == 0 else set()
            if veneer_va is not None and (veneer_va & 3) == 0 and base_va <= veneer_va < end_va:
                valid_tgts.add(veneer_va)
            if tgt not in valid_tgts:
                raise SystemExit(f"ERROR: {vec_sym}+{idx*4:#x} branches to 0x{tgt:08X}, expected ARM target/veneer in {[hex(v) for v in valid_tgts]} for {sname}")
            verified_c_entries[slot_va] = sname
        print(f"Verified ELF entry vector {vec_sym} @ 0x{base_va:08X} ({len(expected_syms)} ARM/interwork targets in [0x{base_va:08X}..0x{end_va:08X}))")

        # Thumb interworking safety gate: disassemble EVERY Thumb instruction in elf_p and fail on:
        #   (1) any direct bl/blx/b to an address outside [base_va, end_va) that isn't an os_call bridge,
        #   (2) any indirect blx rN (or bx rN, rN!=lr) from Thumb where rN is NOT provably loaded with
        #       an os_call bridge (0x0BF80B2C / 0x0BF80B4C) in the same function.
        BRIDGE_ADDRS = {0x0BF80B2C, 0x0BF80B4C}
        dis = subprocess.run(["arm-none-eabi-objdump", "-d", str(elf_p)], capture_output=True, text=True, check=True).stdout
        # Build literal-pool map from raw_bin so we can resolve `ldr rN, [pc, #imm] @ (addr)`
        cur_fn = "<unknown>"
        reg_val: dict[str, int | None] = {}
        thumb_calls_checked = 0
        for line in dis.splitlines():
            m_fn = re.match(r"^[0-9a-fA-F]+\s+<([^>]+)>:", line)
            if m_fn:
                cur_fn = m_fn.group(1)
                reg_val.clear()
                continue
            m_ins = re.match(r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{4}(?:\s+[0-9a-fA-F]{4})?)\s+([a-z][a-z0-9.]*)\s*(.*)$", line)
            if not m_ins:
                continue
            pc_va = int(m_ins.group(1), 16)
            opc_hex = m_ins.group(2).strip()
            mnem = m_ins.group(3)
            ops = m_ins.group(4).strip()
            # Only check Thumb instructions (16-bit 4-hex-digit or 32-bit Thumb-2 'xxxx xxxx'; ARM is 8-hex-digit contiguous)
            if len(opc_hex) == 8 and " " not in opc_hex:
                continue
            # Track PC-relative literal loads: `ldr r3, [pc, #84] @ (bf82d58 ...)`
            m_ldr = re.match(r"^(r\d+),\s*\[pc,.*?@\s*\(?([0-9a-fA-F]+)", ops)
            if mnem == "ldr" and m_ldr:
                rname, lit_va = m_ldr.group(1), int(m_ldr.group(2), 16)
                if base_va <= lit_va <= end_va - 4:
                    reg_val[rname] = struct.unpack_from("<I", raw_bin, lit_va - base_va)[0]
                else:
                    reg_val[rname] = None
                continue
            # Track reg-to-reg copy `mov/movs rA, rB`
            m_mov = re.match(r"^(r\d+),\s*(r\d+)$", ops.split("@")[0].strip())
            if mnem in ("mov", "movs") and m_mov:
                reg_val[m_mov.group(1)] = reg_val.get(m_mov.group(2))
                continue
            # Invalidate destination register on other writes
            m_dst = re.match(r"^(r\d+),", ops)
            if m_dst and mnem not in ("cmp", "cmn", "tst", "str", "strb", "strh", "push", "stmia"):
                reg_val[m_dst.group(1)] = None
            # Check bl / blx / bx
            if mnem in ("bl", "blx", "bx"):
                op0 = ops.split()[0].rstrip(",")
                if op0.startswith("r") or op0 in ("ip", "lr", "sl", "fp"):
                    if mnem == "bx" and op0 == "lr":
                        continue
                    thumb_calls_checked += 1
                    val = reg_val.get(op0)
                    if val not in BRIDGE_ADDRS:
                        raise SystemExit(
                            f"THUMB INTERWORKING GATE FAILED in {elf_p.name} <{cur_fn}> @ 0x{pc_va:08X}: "
                            f"unbridged indirect '{mnem} {op0}' (resolved={hex(val) if val is not None else 'UNKNOWN'}, "
                            f"must go through os_call_arm 0x0BF80B2C or os_call_arm8 0x0BF80B4C)!"
                        )
                else:
                    tgt_va = int(op0, 16)
                    thumb_calls_checked += 1
                    if not (base_va <= tgt_va < end_va) and tgt_va not in BRIDGE_ADDRS:
                        raise SystemExit(
                            f"THUMB INTERWORKING GATE FAILED in {elf_p.name} <{cur_fn}> @ 0x{pc_va:08X}: "
                            f"direct '{mnem} 0x{tgt_va:08X}' outside ELF [0x{base_va:08X}..0x{end_va:08X}) without os_call bridge!"
                        )
        print(f"Thumb interworking gate OK for {elf_p.name}: {thumb_calls_checked} Thumb calls/branches verified (0 unbridged external calls)")

    def verify_c_return_types() -> None:
        """Fail build if any non-naked C hook called by RetailOS is declared void where the caller reads r0."""
        # Map every non-naked C hook symbol -> (source_file, caller_sites_or_None)
        # caller_sites: RetailOS VA(s) whose immediately following instruction(s) are checked for r0 reads;
        # empty list = called only via our own ARM wrapper or void stock function whose callers ignore r0.
        HOOK_CALLERS: dict[str, tuple[str, list[int], bool]] = {
            # start_radio.c
            "radio_can_start":       ("patch/start_radio.c", [], True),
            "radio_start_genius":    ("patch/start_radio.c", [], True),
            "radio_is_enabled":      ("patch/start_radio.c", [], True),
            # crossfade.c
            "xfade_get_mode":        ("patch/crossfade.c",   [], True),
            "xfade_toggle_setting":  ("patch/crossfade.c",   [], False),
            "xfade_on_track_open":   ("patch/crossfade.c",   [], False),
            "xfade_pcm_write":       ("patch/crossfade.c",   [0x0818C4D8], True),
            "xfade_pcmq_reset":      ("patch/crossfade.c",   [], True),
            "xfade_pcmq_open":       ("patch/crossfade.c",   [], True),
            # album_artist.c
            "aa_sort_ptrlen":        ("patch/album_artist.c", [0x0803A848, 0x0803A858], True),
            "aa_eff_ptrlen":         ("patch/album_artist.c", [0x080C6BDC, 0x080D7B0C], True),
            "aa_trackobj_get_aa":    ("patch/album_artist.c", [0x08217B74, 0x0821B028, 0x0822D5E0], False),
            "aa_collate_4arg":       ("patch/album_artist.c", [0x0803A750], True),
            "aa_collate_5arg":       ("patch/album_artist.c", [0x0803A818], True),
            "aa_build_albums_hook":  ("patch/album_artist.c", [0x08048FA8], True),
            "aa_build_artists_hook": ("patch/album_artist.c", [0x08048FE0], True),
            "cf_calc_window_hook":   ("patch/album_artist.c", [], False),
        }
        os_path = Path(os.environ["CLASSIC_OS"])
        os_bytes = os_path.read_bytes() if os_path.exists() else None
        src_cache: dict[str, str] = {}
        checked = 0
        for sym, (rel_src, caller_vas, require_nonvoid) in HOOK_CALLERS.items():
            if rel_src not in src_cache:
                src_cache[rel_src] = (REPO_ROOT / rel_src).read_text()
            txt = src_cache[rel_src]
            m = re.search(rf"^\s*(?!//)(?:static\s+)?([A-Za-z_][A-Za-z0-9_\s\*]*?)\s+{re.escape(sym)}\s*\(", txt, re.M)
            if not m:
                raise SystemExit(f"C RETURN-TYPE GATE FAILED: could not find declaration for {sym} in {rel_src}")
            ret_type = " ".join(m.group(1).split())
            is_void = (ret_type == "void")
            caller_reads_r0 = False
            if os_bytes is not None and caller_vas:
                for va in caller_vas:
                    off = va - 0x08000000 + 0xAED8
                    if 0 <= off + 8 <= len(os_bytes):
                        nxt = struct.unpack_from("<I", os_bytes, off + 4)[0]
                        # Check if next ARM insn overwrites r0 unconditionally without reading r0:
                        # mov r0, #imm (0xE3A00xxx) or ldr r0, [pc/sp/rN!=0, ...]
                        uncond_mov_r0_imm = (nxt & 0xFFFFF000) == 0xE3A00000
                        uncond_ldr_r0_non0 = ((nxt & 0xFF70F000) == 0xE5100000) and (((nxt >> 16) & 0xF) != 0)
                        if not (uncond_mov_r0_imm or uncond_ldr_r0_non0):
                            caller_reads_r0 = True
            if is_void and (require_nonvoid or caller_reads_r0):
                raise SystemExit(
                    f"C RETURN-TYPE GATE FAILED: {rel_src}:{sym} is declared 'void' "
                    f"but RetailOS caller(s) {[hex(v) for v in caller_vas]} read r0!"
                )
            checked += 1
        print(f"C return-type gate OK: {checked} RetailOS-called C hooks audited (0 void hooks at r0-reading sites)")

    c_hook_targets: list[tuple[str, int]] = []
    if args.ab_harness and args.with_radio:
        with tempfile.TemporaryDirectory() as td:
            ld_p = Path(td) / "radio.ld"
            elf_p = Path(td) / "start_radio.elf"
            bin_p = Path(td) / "start_radio.bin"
            ld_p.write_text(f"SECTIONS {{ . = 0x{RADIO_BASE:08X}; .text : {{ *(.text.entry) *(.text*) *(.rodata*) }} }}\n")
            subprocess.run([
                "arm-none-eabi-gcc", "-Os", "-fno-tree-dominator-opts", "-mthumb", "-mthumb-interwork", "-march=armv5te",
                "-ffreestanding", "-fno-builtin", "-nostdlib",
                f"-T{ld_p}", str(REPO_ROOT / "patch/start_radio.c"), "-o", str(elf_p)
            ], check=True)
            subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(elf_p), str(bin_p)], check=True)
            radio_bin = bin_p.read_bytes()
            verify_c_entry_vector(elf_p, radio_bin, RADIO_BASE, "radio_entry_vector",
                                  ["radio_can_start", "radio_start_genius", "radio_is_enabled"])
            if args.emit_elf_dir is not None:
                shutil.copy2(elf_p, args.emit_elf_dir / "start_radio.elf")
        assert len(ext_payload) <= RADIO_BASE - 0x0BF80000, f"EXT_PAYLOAD_ASM exceeds RADIO_BASE before start_radio.c: {hex(len(ext_payload))}"
        ext_payload = ext_payload + b"\x00" * ((RADIO_BASE - 0x0BF80000) - len(ext_payload)) + radio_bin
        c_hook_targets.extend([
            ("radio_can_start", RADIO_BASE),
            ("radio_start_genius", RADIO_BASE + 4),
            ("radio_is_enabled", RADIO_BASE + 8),
        ])
        print(f"Compiled patch/start_radio.c: {len(radio_bin)} bytes @ 0x{RADIO_BASE:08X}")
    if args.ab_harness and args.with_crossfade:
        with tempfile.TemporaryDirectory() as td:
            ld_p = Path(td) / "crossfade.ld"
            elf_p = Path(td) / "crossfade.elf"
            bin_p = Path(td) / "crossfade.bin"
            ld_p.write_text("SECTIONS { . = 0x0BF82020; .text : { *(.text.entry) *(.text*) *(.rodata*) } }\n")
            subprocess.run([
                "arm-none-eabi-gcc", "-Os", "-fno-schedule-insns2", "-mthumb", "-mthumb-interwork", "-march=armv5te",
                "-ffreestanding", "-fno-builtin", "-nostdlib",
                f"-T{ld_p}", str(REPO_ROOT / "patch/crossfade.c"), "-o", str(elf_p)
            ], check=True)
            subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(elf_p), str(bin_p)], check=True)
            xf_bin = bin_p.read_bytes()
            verify_c_entry_vector(elf_p, xf_bin, 0x0BF82020, "xfade_entry_vector",
                                  ["xfade_get_mode", "xfade_toggle_setting", "xfade_on_track_open",
                                   "xfade_pcm_write", "xfade_pcmq_reset", "xfade_pcmq_open"])
            if args.emit_elf_dir is not None:
                shutil.copy2(elf_p, args.emit_elf_dir / "crossfade.elf")
        assert len(ext_payload) <= 0x2020, f"ext_payload exceeds 0x2020 before crossfade.c: {hex(len(ext_payload))}"
        ext_payload = ext_payload + b"\x00" * (0x2020 - len(ext_payload)) + xf_bin
        c_hook_targets.extend([
            ("xfade_get_mode", 0x0BF82020), ("xfade_toggle_setting", 0x0BF82024),
            ("xfade_on_track_open", 0x0BF82028), ("xfade_pcm_write", 0x0BF8202C),
            ("xfade_pcmq_reset", 0x0BF82030), ("xfade_pcmq_open", 0x0BF82034),
        ])
        print(f"Compiled patch/crossfade.c: {len(xf_bin)} bytes @ 0x0BF82020")
    if args.ab_harness and args.with_album_artist:
        with tempfile.TemporaryDirectory() as td:
            ld_p = Path(td) / "album_artist.ld"
            elf_p = Path(td) / "album_artist.elf"
            bin_p = Path(td) / "album_artist.bin"
            ld_p.write_text("SECTIONS { . = 0x0BF82CA0; .text : { *(.text.entry) *(.text*) *(.rodata*) } }\n")
            aa_cc_flags = []
            if args.with_crossfade:
                aa_cc_flags.append("-DENABLE_XFADE_DEFAULT=1")
            if args.with_cat_cache:
                aa_cc_flags.append("-DENABLE_CAT_CACHE=1")
            if args.with_dcache_fast:
                aa_cc_flags.append("-DENABLE_DCACHE_FAST=1")
            # Task118: divisor 5 inflates Albums' page-share weight,
            # giving Cover Flow zero pages after audio reserves its cache.
            art_mask = 0x07 if args.with_art_boost else args.art_boost_mask
            if art_mask:
                aa_cc_flags.append(f"-DART_BOOST_MASK={art_mask}")
            if args.with_np_marquee:
                aa_cc_flags.append("-DENABLE_NP_MARQUEE=1")
            if args.with_f1061_preload:
                aa_cc_flags.extend(["-DENABLE_F1061_PRELOAD=1", f"-DF1061_PRELOAD_BASE=0x{f1061_base:08X}u"])
            if args.with_cf_dir_prefetch:
                aa_cc_flags.append("-DENABLE_CF_DIR_PREFETCH=1")
            subprocess.run([
                "arm-none-eabi-gcc", "-Os", "-fno-inline", "-fno-tree-dominator-opts", "-mthumb", "-mthumb-interwork", "-march=armv5te",
                "-ffreestanding", "-fno-builtin", "-nostdlib",
                *aa_cc_flags,
                *(["-DDIAG4"] if args.stage_markers else []),
                f"-T{ld_p}", str(REPO_ROOT / "patch/album_artist.c"), "-o", str(elf_p)
            ], check=True)
            subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(elf_p), str(bin_p)], check=True)
            aa_bin = bin_p.read_bytes()
            verify_c_entry_vector(elf_p, aa_bin, 0x0BF82CA0, "aa_entry_vector",
                                  ["wrap_rtl_start", "wrap_mhit_start", "wrap_mhod22",
                                   "wrap_mhit_done", "wrap_skip_mhod52", "wrap_skip_mhod53",
                                   "aa_sort_ptrlen", "aa_eff_ptrlen", "wrap_eff_r8_r1",
                                   "wrap_eff_r4_r0", "wrap_eff_r4_r1", "wrap_disp_r4_r0",
                                   "aa_trackobj_get_aa", "aa_collate_4arg", "aa_collate_5arg",
                                   "aa_build_albums_hook", "ui_reorder_main_menu",
                                   "ui_switch_layout_hook", "aa_build_artists_hook",
                                   "cf_calc_window_hook"])
            if args.emit_elf_dir is not None:
                shutil.copy2(elf_p, args.emit_elf_dir / "album_artist.elf")
        assert len(ext_payload) <= 0x2CA0, f"ext_payload exceeds 0x2CA0 before album_artist.c: {hex(len(ext_payload))}"
        assert 0x2CA0 + len(aa_bin) <= 0x5800, f"album_artist.c exceeds 0x0BF85800: {hex(0x2CA0 + len(aa_bin))}"
        ext_payload = ext_payload + b"\x00" * (0x2CA0 - len(ext_payload)) + aa_bin
        c_hook_targets.extend([
            ("wrap_rtl_start", 0x0BF82CA0), ("wrap_mhit_start", 0x0BF82CA4),
            ("wrap_mhod22", 0x0BF82CA8), ("wrap_mhit_done", 0x0BF82CAC),
            ("wrap_skip_mhod52", 0x0BF82CB0), ("wrap_skip_mhod53", 0x0BF82CB4),
            ("aa_sort_ptrlen", 0x0BF82CB8), ("aa_eff_ptrlen", 0x0BF82CBC),
            ("wrap_eff_r8_r1", 0x0BF82CC0), ("wrap_eff_r4_r0", 0x0BF82CC4),
            ("wrap_eff_r4_r1", 0x0BF82CC8), ("wrap_disp_r4_r0", 0x0BF82CCC),
            ("aa_trackobj_get_aa", 0x0BF82CD0), ("aa_collate_4arg", 0x0BF82CD4),
            ("aa_collate_5arg", 0x0BF82CD8), ("aa_build_albums_hook", 0x0BF82CDC),
            ("ui_reorder_main_menu", 0x0BF82CE0), ("ui_switch_layout_hook", 0x0BF82CE4),
            ("aa_build_artists_hook", 0x0BF82CE8), ("cf_calc_window_hook", 0x0BF82CEC),
        ])
        print(f"Compiled patch/album_artist.c: {len(aa_bin)} bytes @ 0x0BF82CA0")
    if args.ab_harness and args.with_radio and args.with_crossfade and args.with_album_artist:
        verify_c_return_types()
    if args.ab_harness and not compact_irq_return:
        # The helper exceeds the old IRAM cave. Use verified assembly entry slots
        # after compiled code and before the optional video profiler / crossfade state.
        route, route_syms = assemble_arm_with_symbols(TIMER32_ARM_ROUTE_ASM, EXT_DRAM_VA + 0x5000)
        assert len(ext_payload) <= 0x5000
        for name, offset in (("timer32_arm_route", 0), ("timer32_disarm", 0x80), ("timer32_irq_dispatch", 0xA0)):
            va = EXT_DRAM_VA + 0x5000 + offset
            assert route_syms[name] == va
            verified_c_entries[va] = name
        ext_payload = ext_payload.ljust(0x5000, b"\0") + route
    if args.ab_harness and args.with_prof_vidrec:
        with tempfile.TemporaryDirectory() as td:
            ld_p = Path(td) / "prof_vidrec.ld"
            elf_p = Path(td) / "prof_vidrec.elf"
            bin_p = Path(td) / "prof_vidrec.bin"
            ld_p.write_text(f"SECTIONS {{ . = 0x{PROF_VIDREC_BASE:08X}; .text : {{ *(.text.entry) *(.text*) *(.rodata*) }} }}\n")
            subprocess.run([
                "arm-none-eabi-gcc", "-Os", "-marm", "-march=armv5te",
                "-ffreestanding", "-fno-builtin", "-nostdlib",
                f"-T{ld_p}", str(REPO_ROOT / "patch/prof_vidrec.c"), "-o", str(elf_p)
            ], check=True)
            subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(elf_p), str(bin_p)], check=True)
            pv_bin = bin_p.read_bytes()
            verify_c_entry_vector(elf_p, pv_bin, PROF_VIDREC_BASE, "prof_entry_vector",
                                  ["prof_vidrec_on_frame", "prof_pata_read_hook",
                                   "prof_push_screen_hook", "prof_cat_list_hook"])
            if args.emit_elf_dir is not None:
                shutil.copy2(elf_p, args.emit_elf_dir / "prof_vidrec.elf")
        assert len(ext_payload) <= PROF_VIDREC_BASE - EXT_DRAM_VA, f"ext_payload exceeds 0x{PROF_VIDREC_BASE:08X}: {hex(len(ext_payload))}"
        ext_payload = ext_payload + b"\x00" * ((PROF_VIDREC_BASE - EXT_DRAM_VA) - len(ext_payload)) + pv_bin
        c_hook_targets.extend([
            ("prof_vidrec_on_frame", PROF_VIDREC_BASE + 0x00),
            ("prof_pata_read_hook", PROF_VIDREC_BASE + 0x04),
            ("prof_push_screen_hook", PROF_VIDREC_BASE + 0x08),
            ("prof_cat_list_hook", PROF_VIDREC_BASE + 0x0C),
        ])
        print(f"Compiled patch/prof_vidrec.c: {len(pv_bin)} bytes @ 0x{PROF_VIDREC_BASE:08X}")
    if args.with_usb_tools:
        # Keep RC4's cave, IRQ veneers and all existing entry slots fixed.
        # The monitor is dormant code in previously unused extension space.
        tools_source = DEBUG_MONITOR_BODY_ASM.replace('.org 0xF40', '.org 0')
        tools_source = re.sub(r"    cmp     r1, #0x59[^\n]*\n    beq     mon_hang\n", "", tools_source)
        # The legacy bulk writer targets the live AA track hash table and is
        # already absent from the RC4 Snappy RAM flavour. Keep that parity.
        tools_source = re.sub(r"    cmp     r1, #0x58[^\n]*\n    ldreq   pc, =0x0BF80B80\n", "", tools_source)
        for external in ('rd_normal', 'rd_send_iovec', 'log_event_fn', 'cave_dcache_clean_bounded'):
            tools_source += f"\n{external}:\n    ldr pc, =0x{payload_syms[external]:08X}\n.ltorg\n"
        tools_blob, tools_syms = assemble_arm_with_symbols(tools_source, 0x0BF85000,
            save_elf_path=(args.emit_elf_dir / 'usb_tools.elf') if args.emit_elf_dir is not None else None)
        assert len(ext_payload) <= 0x5000
        assert len(tools_blob) <= 0xF00, 'USB monitor overlaps NP guard/crossfade state'
        ext_payload = ext_payload.ljust(0x5000, b'\0') + tools_blob
        ext_syms.update({'usb_' + k: v for k, v in tools_syms.items()})
        verified_c_entries[tools_syms['mon_dispatch']] = 'usb_monitor_dispatch'
        c_hook_targets.append(('usb_monitor_dispatch', tools_syms['mon_dispatch']))
        print(f"USB tools retained: {len(tools_blob)} bytes @ 0x0BF85000; HANG fault-injection is not a control tool")
    grouped_source = GROUPED_SOURCE_PATH.read_text()
    grouped_blob, grouped_symbols = assemble_grouped(grouped_source, 0x0BF84D48,
        save_elf_path=(args.emit_elf_dir / 'grouped.elf') if args.emit_elf_dir else None)
    compressed = GROUPED_SOURCE_PATH.with_name('resources.lzss').read_bytes()
    assert len(compressed)<=0x600
    assert 0x2CA0+len(aa_bin)<=0x4500, 'AA compiler output reaches resource padding'
    assert not any(ext_payload[0x4500:0x4B00]), 'C/NP padding is occupied'
    ext_payload = ext_payload[:0x4500]+compressed+ext_payload[0x4500+len(compressed):]
    assert 0x4B00+len(locals().get('np_art_fix',b''))<=0x4D00, 'NP code reaches native timer adapter'
    assert not any(ext_payload[0x4D00:0x4D00+len(TIMER_ROUTE_BLOB)]), 'native timer adapter padding occupied'
    ext_payload = ext_payload[:0x4D00]+TIMER_ROUTE_BLOB+ext_payload[0x4D00+len(TIMER_ROUTE_BLOB):]
    ext_syms.update(TIMER_ROUTE_SYMBOLS)
    assert len(ext_payload) <= 0x5240
    assert len(grouped_blob) <= 0x4000
    early_end=grouped_symbols['grouped_early_end']-EXT_DRAM_VA
    assert 0x4D48 < early_end <= 0x5000, 'grouped lookup reaches USB monitor'
    early=grouped_blob[:early_end-0x4D48]
    assert not any(ext_payload[0x4D48:early_end]), 'grouped lookup padding occupied'
    assert not any(grouped_blob[len(early):0x4F8]), 'nonzero skipped assembler gap'
    ext_payload=ext_payload[:0x4D48]+early+ext_payload[early_end:]
    ext_payload = ext_payload.ljust(0x5240,b'\0') + grouped_blob[0x4F8:]
    ext_syms.update(grouped_symbols)
    for name in ('grouped_resource_lookup','grouped_name_lookup'):
        verified_c_entries[grouped_symbols[name]] = name
        c_hook_targets.append((name,grouped_symbols[name]))
    if ext_payload and (len(ext_payload) % 4) != 0:
        ext_payload += b"\x00" * (4 - (len(ext_payload) % 4))
    for _hname, _hva in c_hook_targets:
        if (_hva & 3) != 0 or not (EXT_DRAM_VA <= _hva < EXT_DRAM_VA + len(ext_payload)):
            raise SystemExit(f"ERROR: hook target {_hname}=0x{_hva:08X} invalid (not ARM or outside loaded ext_payload)")
        if verified_c_entries.get(_hva) != _hname:
            raise SystemExit(f"ERROR: c_hook_targets {_hname}=0x{_hva:08X} != ELF entry map ({verified_c_entries.get(_hva)})")
    # Host-side build gate: every hardcoded C-region call/jump target in payload_asm, ext_asm, and ROM patches
    # (0x0BF814B0..0x0BF85FFF) MUST match an exact verified ELF entry-vector slot (prevents stale addresses!).
    if verified_c_entries:
        import re as _re
        def _strip_c_comments(s: str) -> str:
            return _re.sub(r"/\*.*?\*/", "", s, flags=_re.S)
        _checked_refs = 0
        _active_ranges = []
        if args.with_radio:        _active_ranges.append((0x0BF818D0, 0x0BF82020))
        if args.with_crossfade:    _active_ranges.append((0x0BF82020, 0x0BF82CA0))
        if args.with_album_artist: _active_ranges.append((0x0BF82CA0, 0x0BF85800))
        def _in_active(va): return any(lo <= va < hi for (lo, hi) in _active_ranges)
        for _src_name, _src_txt in [("payload_asm", payload_asm), ("ext_asm", ext_asm)]:
            for _m in _re.finditer(r"0x0[Bb][Ff]8[0-9A-Fa-f]{4}", _strip_c_comments(_src_txt)):
                _va = int(_m.group(0), 16)
                if _in_active(_va):
                    if _va not in verified_c_entries:
                        raise SystemExit(f"ERROR: stale/unverified C-region address 0x{_va:08X} in {_src_name}!")
                    _checked_refs += 1
        for _poff, _porig, _pnew, _pdesc in patches:
            if 0x0BF818D0 <= _pnew < 0x0BF86000:
                if _pnew not in verified_c_entries:
                    raise SystemExit(f"ERROR: stale/unverified C-region patch target 0x{_pnew:08X} ({_pdesc})!")
                _checked_refs += 1
        print(f"Host-side C-symbol address gate OK: {len(verified_c_entries)} ELF entry slots, {_checked_refs} asm/patch refs verified")
    # Host-side SDRAM region overlap & exhaustive address-classification gate
    # Automatically collects all fixed SDRAM addresses from enabled patch/*.c, payload_asm, ext_asm,
    # and ELF sections, verifies pairwise disjointness, and FAILS THE BUILD on any unclassified address.
    if args.ab_harness:
        import re as _re_reg
        def _strip_comments(s: str) -> str:
            s = _re_reg.sub(r"/\*.*?\*/", "", s, flags=_re_reg.S)
            return _re_reg.sub(r"//[^\n]*", "", s)
        _aa_src = _strip_comments((REPO_ROOT / "patch/album_artist.c").read_text()) if args.with_album_artist else ""
        if not args.with_np_art_fast:
            _aa_src = re.sub(r"#ifdef ENABLE_NP_ART_FAST.*?#endif", "", _aa_src, flags=re.S)
        if not args.stage_markers:
            _aa_src = re.sub(r"#ifdef DIAG4\n.*?#endif", "", _aa_src, flags=re.S)
        _sr_src = _strip_comments((REPO_ROOT / "patch/start_radio.c").read_text()) if args.with_radio else ""
        _xf_src = _strip_comments((REPO_ROOT / "patch/crossfade.c").read_text()) if args.with_crossfade else ""
        _pv_src = _strip_comments((REPO_ROOT / "patch/prof_vidrec.c").read_text()) if args.with_prof_vidrec else ""
        def _c_u32(src_txt, name, default):
            m = _re_reg.search(rf"#define\s+{name}\s+0x([0-9A-Fa-f]+)u?", src_txt)
            return int(m.group(1), 16) if m else default
        # Match heap_limit_hook input boundary. Stock then reserves 1 MiB
        # for its 18000000 alias; conservatively protect heap AND alias here.
        _heap_top = 0x0C000000 - int(heap_limit_sub, 16)
        _regions = [
            ("RetailOS_static",  0x08000000, 0x08B32B58),
            ("RetailOS_heap",    0x08B32B58, _heap_top),
            ("debug_hdr",        0x0BF00000, 0x0BF00100),
            ("timing_ring",      0x0BF00100, 0x0BF10100),
            ("fb_cap_slots",     0x0BF10100, 0x0BF5B100),
            ("heap_skip_table",  0x0BF5B200, 0x0BF5B280),
            ("grouped_resources", 0x0BF60000, 0x0BF67C10),
            *(([("np_art_fast_guard", 0x0BF85F00, 0x0BF85F10)]) if args.with_np_art_fast else []),
            ("ext_payload",      EXT_DRAM_VA, EXT_DRAM_VA + len(ext_payload)),
            ("RetailOS_top64K",  0x0BFF0000, 0x0C000000),
        ]
        if args.with_f1061_preload:
            _regions.append(("f1061_preload", f1061_base, f1061_base + 0x00450000))
        if args.with_crossfade:
            _m_xf = _re_reg.search(r"#define\s+XFADE_ST\s+\([^)]*0x([0-9A-Fa-f]+)u?\)", _xf_src)
            _xf_addr = int(_m_xf.group(1), 16) if _m_xf else 0x0BF86000
            _regions.append(("xfade_state", _xf_addr, _xf_addr + 0xA000))
        if args.with_radio:
            _rw = _c_u32(_sr_src, "RADIO_WORK_ADDR", 0x0BF90100)
            _regions.append(("radio_work", _rw, _rw + 0x2000))
        if args.with_album_artist:
            _regions.extend([
                ("aa_diag",      _c_u32(_aa_src, "AA_DIAG_ADDR", 0x0BF90000),      _c_u32(_aa_src, "AA_DIAG_ADDR", 0x0BF90000) + 0x100),
                ("aa_track_ht",  _c_u32(_aa_src, "AA_TRACK_HT_ADDR", 0x0BFA0000),  _c_u32(_aa_src, "AA_TRACK_HT_ADDR", 0x0BFA0000) + 0x40000),
                ("aa_artist_ht", _c_u32(_aa_src, "AA_ARTIST_HT_ADDR", 0x0BFE0000), _c_u32(_aa_src, "AA_ARTIST_HT_ADDR", 0x0BFE0000) + 0x4000),
                ("aa_album_ht",  _c_u32(_aa_src, "AA_ALBUM_HT_ADDR", 0x0BFE4000),  _c_u32(_aa_src, "AA_ALBUM_HT_ADDR", 0x0BFE4000) + 0x4000),
                ("aa_recent_ht", _c_u32(_aa_src, "AA_RECENT_HT_ADDR", 0x0BFE8000), _c_u32(_aa_src, "AA_RECENT_HT_ADDR", 0x0BFE8000) + 0x8000),
            ])
            if args.with_cat_cache:
                _cc = _c_u32(_aa_src, "CAT_CACHE_ADDR", 0x0BF68000)
                _regions.append(("cat_cache", _cc, _cc + 0x18000))
        else:
            _regions.append(("warm_reload_stage", 0x0BFA0000, 0x0BFE0000))
            if args.bundle == "stock" and not args.with_prof_vidrec:
                _unused_start = max(0x0BF818D0, EXT_DRAM_VA + len(ext_payload))
                if _unused_start < 0x0BF86000:
                    _regions.append(("unused_c_tramps", _unused_start, 0x0BF86000))
        _regions.sort(key=lambda r: (r[1], r[2]))
        for _idx in range(len(_regions)):
            _n0, _s0, _e0 = _regions[_idx]
            if not (0x08000000 <= _s0 < _e0 <= 0x0C000000):
                raise SystemExit(f"ERROR: SDRAM region {_n0} [0x{_s0:08X}..0x{_e0:08X}) out of 64 MB SDRAM!")
            if _idx + 1 < len(_regions):
                _n1, _s1, _e1 = _regions[_idx + 1]
                if _e0 > _s1:
                    raise SystemExit(f"ERROR: SDRAM region overlap: {_n0} [0x{_s0:08X}..0x{_e0:08X}) overlaps {_n1} [0x{_s1:08X}..0x{_e1:08X})!")
        # Exhaustive classification scan: every fixed high-DRAM literal (0x0BF00000..0x0BFFFFFF,
        # plus 0x0AE00000..0x0BEFFFFF in prof_vidrec.c) across all enabled sources MUST fall inside
        # a named non-guard region (fails build on any stray or forgotten address!).
        _allowed = [(n, s, e) for (n, s, e) in _regions if n not in ("RetailOS_static", "RetailOS_heap", "RetailOS_top64K")]
        _scan_sources = [
            ("payload_asm", _strip_comments(payload_asm)),
            ("ext_asm",     _strip_comments(ext_asm)),
        ]
        if args.with_album_artist:
            # Scan enabled C after preprocessing: disabled cache/art branches
            # are not runtime references and must not require fake reservations.
            _aa_scan = subprocess.check_output([
                "arm-none-eabi-gcc", "-E", "-P", "-mthumb", "-march=armv5te",
                *aa_cc_flags, *(["-DDIAG4"] if args.stage_markers else []),
                str(REPO_ROOT / "patch/album_artist.c")], text=True) if args.menus_only else _aa_src
            if args.menus_only:
                _aa_scan = re.sub(r'"(?:[^"\\]|\\.)*"', '""', _aa_scan)
            _scan_sources.append(("patch/album_artist.c", _aa_scan))
        if args.with_radio:        _scan_sources.append(("patch/start_radio.c", _sr_src))
        if args.with_crossfade:    _scan_sources.append(("patch/crossfade.c", _xf_src))
        if args.with_usb_tools:
            _scan_sources.append(("usb_tools", _strip_comments(tools_source)))
        _scan_sources.append(("grouped", _strip_comments(grouped_source)))
        _classified_refs = 0
        for _sname, _stxt in _scan_sources:
            for _m in _re_reg.finditer(r"0x0[ABab][0-9A-Fa-f]{6}", _stxt):
                _addr = int(_m.group(0), 16)
                if 0x0BF00000 <= _addr < 0x0C000000 or (_sname == "patch/prof_vidrec.c" and 0x0AE00000 <= _addr < 0x0BF00000):
                    if not any(_s <= _addr < _e for (_, _s, _e) in _allowed):
                        raise SystemExit(f"ERROR: unclassified high-DRAM address 0x{_addr:08X} in {_sname}!")
                    _classified_refs += 1
        print(f"Host-side SDRAM region gate OK: {len(_regions)} disjoint regions, {_classified_refs} high-DRAM refs classified (heap_top=0x{_heap_top:08X}, top64K guard @ 0x0BFF0000)")
        verify_abdb_guard_isolation(payload_code_bytes, ext_payload, _scan_sources[2:], diag4_arm_end=ext_syms["diag4_arm_end"] if args.stage_markers else None, typed_tail=[(0x5000,0x5240,"arm"),(0x5240,grouped_symbols["grouped_arm_end"]-EXT_DRAM_VA,"arm"),(grouped_symbols["grouped_arm_end"]-EXT_DRAM_VA,len(ext_payload),"data")])
    # Build gate: Recovery-path reachability gate (runs on EVERY image flavour: stock, bisect, measurement, release).
    # Verifies every branch/call target reachable from trampoline_to_iram, enter_bootrom_dfu, warm_reload_exec,
    # crash handlers (abort/undef/pabt/dabt), and REBT resolves to a defined, non-zero instruction inside the
    # built image, AND that trampoline_to_iram calls a defined DMA-quiesce routine in ext_payload.
    def verify_recovery_paths(p_bytes: bytes, e_bytes: bytes) -> None:
        import re as _re_rec
        def _word_at(va: int) -> int | None:
            if CAVE_VA <= va and va + 4 <= CAVE_VA + len(p_bytes):
                return struct.unpack_from("<I", p_bytes, va - CAVE_VA)[0]
            if EXT_DRAM_VA <= va and va + 4 <= EXT_DRAM_VA + len(e_bytes):
                return struct.unpack_from("<I", e_bytes, va - EXT_DRAM_VA)[0]
            return None
        def _dis_map(blob: bytes, base: int) -> dict[int, tuple[str, str]]:
            if not blob:
                return {}
            with tempfile.NamedTemporaryFile(suffix=".bin") as tf:
                tf.write(blob)
                tf.flush()
                out = subprocess.check_output(
                    ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm", f"--adjust-vma=0x{base:08X}", tf.name],
                    text=True,
                )
            d = {}
            for line in out.splitlines():
                m = _re_rec.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]+)\s+(\S+)\s*(.*)$", line)
                if m:
                    d[int(m.group(1), 16)] = (m.group(3), m.group(4))
            return d
        insns = {}
        insns.update(_dis_map(p_bytes, CAVE_VA))
        insns.update(_dis_map(e_bytes, EXT_DRAM_VA))
        # Locate trampoline_to_iram in payload by its unique signature: mov r0, #0xD3; msr CPSR_fsxc, r0
        tramp_va = None
        for va in range(CAVE_VA, CAVE_VA + len(p_bytes) - 8, 4):
            w0, w1 = struct.unpack_from("<II", p_bytes, va - CAVE_VA)
            if w0 == 0xE3A000D3 and w1 == 0xE12FF000:
                tramp_va = va
                break
        if tramp_va is None:
            raise SystemExit("RECOVERY PATH GATE FAILED: trampoline_to_iram not found in payload!")
        roots = [
            ("trampoline_to_iram", tramp_va),
            ("crash_abort_hook",   CAVE_VA + 0x11A0),
            ("crash_exc_undef",    CAVE_VA + 0x11C4),
            ("crash_exc_pabt",     CAVE_VA + 0x11EC),
            ("crash_exc_dabt",     CAVE_VA + 0x1214),
            ("crash_exc_fiq",      CAVE_VA + 0x191C),
        ]
        if e_bytes:
            roots.extend([
                ("warm_reload_exec", EXT_DRAM_VA + 0x0A00),
                ("rd_rebt_high",     EXT_DRAM_VA + 0x0E80),
            ])
        checked_targets = 0
        tramp_calls_dma_quiesce = False
        for rname, rva in roots:
            w = _word_at(rva)
            if w is None or w == 0 or w == 0xFFFFFFFF:
                raise SystemExit(f"RECOVERY PATH GATE FAILED: root {rname} @ 0x{rva:08X} is undefined/zero!")
            visited_fns: set[int] = set()
            q = [rva]
            while q:
                fn_va = q.pop(0)
                if fn_va in visited_fns:
                    continue
                visited_fns.add(fn_va)
                reg_lit: dict[str, int] = {}
                cur = fn_va
                for _ in range(256):
                    if cur not in insns:
                        break
                    mnem, ops = insns[cur]
                    # Track literal loads: ldr rX, [pc, #imm]  @ 0xADDR
                    if mnem == "ldr":
                        ml = _re_rec.match(r"^(r\d+|ip|pc),\s*\[pc.*@\s*0x([0-9a-f]+)", ops)
                        if ml:
                            reg, pool_va = ml.group(1), int(ml.group(2), 16)
                            pw = _word_at(pool_va)
                            if pw is not None:
                                if reg == "pc":
                                    if (CAVE_VA <= pw < CAVE_VA + 0x2000) or (EXT_DRAM_VA <= pw < EXT_DRAM_VA + 0x10000):
                                        tw = _word_at(pw)
                                        checked_targets += 1
                                        if tw is None or tw == 0 or tw == 0xFFFFFFFF:
                                            raise SystemExit(f"RECOVERY PATH GATE FAILED: {rname} @ 0x{cur:08X} jumps to undefined/zero 0x{pw:08X}!")
                                        q.append(pw)
                                    break
                                else:
                                    reg_lit[reg] = pw
                    elif mnem in ("bl", "blx", "b", "beq", "bne", "bhs", "blo", "bcs", "bcc", "bhi", "bls"):
                        op0 = ops.split()[0].rstrip(",") if ops else ""
                        tgt = None
                        if op0.startswith("0x"):
                            tgt = int(op0, 16)
                        elif op0 in reg_lit:
                            tgt = reg_lit[op0]
                        if tgt is not None:
                            if (CAVE_VA <= tgt < CAVE_VA + 0x2000) or (EXT_DRAM_VA <= tgt < EXT_DRAM_VA + 0x10000):
                                tw = _word_at(tgt)
                                checked_targets += 1
                                if tw is None or tw == 0 or tw == 0xFFFFFFFF:
                                    raise SystemExit(f"RECOVERY PATH GATE FAILED: {rname} @ 0x{cur:08X} calls undefined/zero 0x{tgt:08X}!")
                                if rname == "trampoline_to_iram" and EXT_DRAM_VA <= tgt < EXT_DRAM_VA + 0x10000:
                                    tramp_calls_dma_quiesce = True
                                q.append(tgt)
                        if mnem == "b":
                            break
                    elif mnem in ("bx", "pop") and ("lr" in ops or "pc" in ops):
                        break
                    cur += 4
        if not tramp_calls_dma_quiesce:
            raise SystemExit(
                "RECOVERY PATH GATE FAILED: trampoline_to_iram does NOT call a defined DMA-quiesce routine "
                "in ext_payload! Move dfu_quiesce_dma_high into base EXT_PAYLOAD_ASM so every image flavour is safe."
            )
        print(f"Recovery-path gate OK: {len(roots)} roots, {checked_targets} reachable targets verified non-zero (trampoline_to_iram DMA quiesce present)")

    verify_recovery_paths(payload, ext_payload)
    verify_runtime_watchdog(payload, ext_payload, patches, bundle=args.bundle, stage_markers=args.stage_markers, rc2=args.rc2)
    # Build gate: every word-copied payload MUST be a multiple of 4 bytes
    for _pname, _pbuf in [("payload", payload), ("ext_payload", ext_payload)]:
        if len(_pbuf) % 4 != 0:
            raise SystemExit(f"ERROR: {_pname} length {len(_pbuf)} (0x{len(_pbuf):X}) is not a multiple of 4!")
    assert len(ext_payload) <= 0x14000, f"Extended payload too large for IRAM staging: {len(ext_payload)} > 0x14000"
    if ext_payload:
        print(f"Assembled extended high-DRAM payload: {len(ext_payload)} bytes (0x{len(ext_payload):X}, 512 KB budget @ 0x{EXT_DRAM_VA:08X})")

    nor_boot_guard_va = None
    if args.rc4 and args.nor_release:
        # The legacy guard lived inside the runtime cave. Keep the same boot
        # policy in staging after the terminated patch table, never copied into
        # the cave or extension and never used after RetailOS reclaims IRAM.
        nor_boot_guard_va = IRAM_STAGE_ADDR + len(payload)
        guard_source = NOR_RELEASE_BODY_ASM.split('bds_nor_guard:', 1)[1].split('nor_dispatch:', 1)[0]
        guard = assemble_arm('.syntax unified\n.arm\n.text\n' + guard_source + '\n.ltorg\n')
        payload += guard
        assert IRAM_STAGE_ADDR + len(payload) <= EXT_IRAM_STAGE_ADDR, 'NOR boot guard overlaps extension staging'

    ext_stage_addr = IRAM_STAGE_ADDR + len(payload) if (args.stage_markers or args.with_np_art_fast or args.menus_only) else EXT_IRAM_STAGE_ADDR
    assert ext_stage_addr + len(ext_payload) <= 0x2203F800
    ab_init_asm = ""
    if args.ab_harness:
        ab_init_asm = f"""
    /* Copy extended patch payload from high IRAM 0x{ext_stage_addr:08X} -> 512 KB RWX DRAM 0x{EXT_DRAM_VA:08X} */
    ldr     r0, =0x{ext_stage_addr:08X}
    ldr     r1, =0x{EXT_DRAM_VA:08X}
    ldr     r2, =0x{len(ext_payload):X}
copy_ext_loop:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bhi     copy_ext_loop
    mvn     r1, #0
    ldr     r0, =0x{EXT_DRAM_VA:08X}
    str     r1, [r0, #0xF0]         /* g_ctx_rating = -1 */
    str     r1, [r0, #0xF4]         /* last_list_toggled = -1 */
    /* Keep IsyS DRAM_SIZE = 64 MB so RetailOS maps 0x0BF00000..0x0BFFFFFF RW in its ARM MMU! */
    /* Initialize debug header @ 0x0BF00000..0x0BF000DF + PC profiler ctrl @ 0x0BF60000 */
    sub     r0, r0, #0x80000        /* r0 = 0x0BF00000 */
    mov     r1, #0
    mov     r2, #0xE0
ab_hdr_zero:
    str     r1, [r0], #4
    subs    r2, r2, #4
    bne     ab_hdr_zero
    sub     r0, r0, #0xE0           /* r0 = 0x0BF00000 */
    add     r2, r0, #0x60000        /* r2 = 0x0BF60000 */
    str     r1, [r2, #0]            /* PC profiler enable = 0 */
    str     r1, [r2, #4]            /* PC profiler write_idx = 0 */
    ldr     r1, =0x42444241         /* 'ABDB' */
    str     r1, [r0, #0]
    ldr     r1, =0x4B434149         /* IACK */
    str     r1, [r0, #0x44]
    mov     r1, #{2 if args.default_heap_bins else 0}
    str     r1, [r0, #0xA0]         /* heap_bins: 2=auto-init once frame_seq>=2, 0=OFF at boot */
    mov     r1, #14
    str     r1, [r0, #0xA4]         /* 5A UI frame timer = 14 ms (60+ fps ON by default!) */
    mov     r1, #0xFF
    str     r1, [r0, #0x20]         /* last_dvfs = 0xFF (forces initial DVFS log) */
    /* Note: cached EFI templates run pre-repacked Bds.stripped (zeroing 0x00..0xDF), so live builds
     * initialize wdtcon_cfg [0x0BF00090] in ext_early_boot_init (0x0BF80C18) at early kernel boot. */
"""

    nor_guard_asm = f"""
    /* Call bds_nor_guard @ IRAM 0x{IRAM_STAGE_ADDR + 0xF60:08X} (Menu-held bypass + 2-strike boot counter) */
    push    {{lr}}
    ldr     r0, =0x{nor_boot_guard_va if nor_boot_guard_va is not None else IRAM_STAGE_ADDR + 0xF60:08X}
    blx     r0
    pop     {{lr}}
    cmp     r0, #0
    bne     clean_post
""" if args.nor_release else ""
    nor_bypass_label = ""

    bds_stub_asm = f"""
.syntax unified
.arm
.text
.global _start
_start:
    mov     r0, #0x10000
clean_pre:
    mrc     p15, 0, r15, c7, c14, 3
    beq     clean_pre_done
    subs    r0, r0, #1
    bne     clean_pre
    b       bds_timeout_reset
clean_pre_done:

    ldr     r0, [r4]
    ldr     r1, =0xEA00222F
    cmp     r0, r1
    bne     fallback_dfu
{nor_guard_asm}
    ldr     r3, =0x{IRAM_STAGE_ADDR + patch_table_off:08X}
patch_loop:
    ldr     r0, [r3], #4
    cmp     r0, #0
    beq     copy_payload
    ldr     r1, [r3], #4
    ldr     r2, [r3], #4
    ldr     ip, [r4, r0]
    cmp     ip, r1
    streq   r2, [r4, r0]
    b       patch_loop

copy_payload:
    ldr     r0, =0x{IRAM_STAGE_ADDR:08X}
    ldr     r1, =0x{CAVE_FILE_OFF:08X}
    add     r1, r4, r1
    ldr     r2, =0x{payload_code_len:X}
copy_loop:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bhi     copy_loop
{ab_init_asm}
clean_post:
    mov     r0, #0x10000
clean_post_loop:
    mrc     p15, 0, r15, c7, c14, 3
    beq     clean_post_done
    subs    r0, r0, #1
    bne     clean_post_loop
    b       bds_timeout_reset
clean_post_done:
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0

    mov     r1, lr
    mov     r0, #0xD3
    msr     cpsr_fsxc, r0
    bx      r1

bds_timeout_reset:
    mov     r0, #0x3C800000
    mov     r1, #0
    str     r1, [r0]
    sub     r2, r0, #0x00300000
    mov     r1, #0x0AA0
    orr     r1, r1, #0x05
    str     r1, [r2, #0x50]
    mov     r1, #0x00100000
    str     r1, [r0]
bds_reset_spin:
    b       bds_reset_spin

fallback_dfu:
    ldr     pc, =0x{IRAM_STAGE_ADDR + 0xA0:08X}
{nor_bypass_label}
.ltorg
"""
    if args.rc2:
        bds_stub_asm = bds_stub_asm.replace("mov     r1, #0x00100000", "mov     r1, #0")
    if args.stage_markers:
        bds_stub, diag_bds_syms = assemble_arm_with_symbols(bds_stub_asm, 0xF34)
    else:
        bds_stub = assemble_arm(bds_stub_asm)

    assert len(bds_stub) <= (0x10D0 - 0x0F34), f"Bds stub too large: {len(bds_stub)} > {0x10d0 - 0x0f34}"
    print(f"Assembled Bds.stripped ARM stub: {len(bds_stub)} bytes (fits in {0x10d0 - 0x0f34} B dead zone)")

    off = 0x0F34 - 0x04D0
    bds_blx = struct.pack("<HH", 0xF000 | ((off >> 12) & 0x7FF), 0xE800 | ((off >> 1) & 0x7FE))

    # 3. Deterministically repack NOR EFI image in pure Python (0-byte PreEfi XIP delta, zero external tools/network)
    if args.efi_template is not None:
        load_cached_efi_template(args.nor_release, args.efi_template)
    repacked_efi_img = repack_efi_bds_pe32(args.in_nor.read_bytes(), bds_blx, bds_stub, stage_markers=args.stage_markers)
    write_efi_image(out_ram_img, repacked_efi_img)
    print(f"Deterministically repacked NOR EFI Bds ({BDS_FILE_GUID_STR}): bds_stub={len(bds_stub)} B, PreEfi delta=0")

    orig_body = args.in_nor.read_bytes()[0x800:]
    new_body = bytearray(out_ram_img.read_bytes()[0x800:])
    assert orig_body[0x0E1E0:0x10960] == new_body[0x0E1E0:0x10960], "PreEfi XIP mismatch!"
    orig_w0 = struct.unpack_from("<I", new_body, 0)[0]
    assert orig_w0 == 0xEA007DF2

    # 4. Embed position-independent loader_stub + payload + ext_payload inside the verified
    # 0xFF flash-padding hole (0x1A780..0x1F50F, 19,856 B; leaves 0x1A730..0x1A77F all-0xFF so
    # EFI FV walking terminates cleanly). Total output is EXACTLY 0x1F800 (129,024 B), which
    # + 0x800 IMG1 header = 0x20000 (128 KB) -> boots directly in IRAM via `wInd3x run`
    # without ever needing n3g-wtf-defanged.bin or WTF mode (05ac:1242), AND still works
    # with `tools/warm_reload.py` (from DRAM 0x0BFA0000)!
    HOLE_START = 0x1A730
    # Task 073: the pinned SPI-stub digest guard adds ~0x40 B of compressed payload, which
    # overflows the 19,856 B hole by ~0x40 B by itself. The 0x1A730..0x1A77F sub-region is the
    # body of the EFI FV's terminating 0xF0 FFS file (the walker stops at 0x1A718 before it), so
    # the maintenance build starts its position-independent loader at 0x1A730 to reclaim those
    # 80 bytes. rc4 / nor-release keep the 0x1A780 placement (their image hashes are pinned).
    STUB_OFF = 0x1A730
    HOLE_END = 0x1F510
    assert len(new_body) == 0x1F800, f"Unexpected NOR-EFI body len: 0x{len(new_body):X}"
    assert all(b == 0xFF for b in new_body[HOLE_START:HOLE_END]), "NOR-EFI 0xFF hole changed!"
    ext_lz4 = b""
    ext_lz4_padded = b""
    if ext_payload:
        # Pure-Python LZ4-HC block compressor (hash-chain + lazy match, verified bit-exact by round-trip)
        def lz4_compress(src: bytes) -> bytes:
            n = len(src)
            out = bytearray()
            ht: dict[bytes, list[int]] = {}
            anchor = 0
            i = 0
            limit = n - 12
            mlimit = n - 5
            def best_match(pos: int) -> tuple[int, int]:
                cands = ht.get(src[pos : pos + 4])
                if not cands:
                    return 0, 0
                best_len = 0
                best_off = 0
                for prev in reversed(cands[-64:]):
                    off = pos - prev
                    if off > 65535 or off <= 0:
                        continue
                    ml = 4
                    while pos + ml < mlimit and src[prev + ml] == src[pos + ml]:
                        ml += 1
                    if ml > best_len:
                        best_len = ml
                        best_off = off
                return best_len, best_off
            def add_pos(pos: int) -> None:
                if pos < limit:
                    k = src[pos : pos + 4]
                    lst = ht.get(k)
                    if lst is None:
                        ht[k] = [pos]
                    else:
                        lst.append(pos)
            while i < limit:
                mlen, off = best_match(i)
                add_pos(i)
                if mlen >= 4:
                    # Lazy match check at i+1 for better ratio
                    if i + 1 < limit:
                        mlen2, off2 = best_match(i + 1)
                        if mlen2 > mlen + 1:
                            i += 1
                            add_pos(i)
                            mlen, off = mlen2, off2
                    llen = i - anchor
                    tok = ((min(llen, 15)) << 4) | min(mlen - 4, 15)
                    out.append(tok)
                    if llen >= 15:
                        rem = llen - 15
                        while rem >= 255:
                            out.append(255)
                            rem -= 255
                        out.append(rem)
                    out.extend(src[anchor:i])
                    out.append(off & 0xFF)
                    out.append((off >> 8) & 0xFF)
                    if mlen - 4 >= 15:
                        rem = (mlen - 4) - 15
                        while rem >= 255:
                            out.append(255)
                            rem -= 255
                        out.append(rem)
                    for kpos in range(i + 1, min(i + mlen, limit)):
                        add_pos(kpos)
                    i += mlen
                    anchor = i
                else:
                    i += 1
            llen = n - anchor
            out.append(min(llen, 15) << 4)
            if llen >= 15:
                rem = llen - 15
                while rem >= 255:
                    out.append(255)
                    rem -= 255
                out.append(rem)
            out.extend(src[anchor:n])
            return bytes(out)

        def lzss12_compress(src: bytes) -> bytes:
            n = len(src)
            if n == 0:
                return b""
            # Exact backward-DP optimal LZSS12/4 parse (cost in bits: literal=9, match=17).
            # 100% identical format to greedy/lazy LZSS12/4; zero change to ARM decompressor.
            best_len_at = [0] * n
            best_dist_at = [0] * n
            for idx in range(n):
                max_l = min(18, n - idx)
                if max_l < 3:
                    continue
                start = max(0, idx - 4096)
                key = src[idx : idx + 3]
                pos = src.rfind(key, start, idx)
                b_len = 0
                b_dist = 0
                tries = 0
                while pos != -1:
                    l = 3
                    while l < max_l and src[pos + l] == src[idx + l]:
                        l += 1
                    if l > b_len:
                        b_len = l
                        b_dist = idx - pos
                        if l == max_l:
                            break
                    pos = src.rfind(key, start, pos)
                    tries += 1
                best_len_at[idx] = b_len
                best_dist_at[idx] = b_dist
            dp_cost = [0] * (n + 1)
            dp_len = [0] * n
            for idx in range(n - 1, -1, -1):
                c_lit = 9 + dp_cost[idx + 1]
                best_c = c_lit
                chosen_l = 0
                bl = best_len_at[idx]
                if bl >= 3:
                    for l in range(3, bl + 1):
                        c_m = 17 + dp_cost[idx + l]
                        if c_m < best_c:
                            best_c = c_m
                            chosen_l = l
                dp_cost[idx] = best_c
                dp_len[idx] = chosen_l
            out = bytearray()
            i = 0
            while i < n:
                flag_pos = len(out)
                out.append(0)
                flags = 0
                for bit in range(8):
                    if i >= n:
                        break
                    mlen = dp_len[i]
                    if mlen >= 3:
                        flags |= (1 << bit)
                        code = ((best_dist_at[i] - 1) << 4) | (mlen - 3)
                        out.append(code & 0xFF)
                        out.append(code >> 8)
                        i += mlen
                    else:
                        out.append(src[i])
                        i += 1
                out[flag_pos] = flags
            return bytes(out)

        def lzss12_decompress(comp: bytes) -> bytes:
            dst = bytearray()
            pos = 0
            end = len(comp)
            while pos < end:
                flags = comp[pos]; pos += 1
                for _ in range(8):
                    if pos >= end:
                        break
                    if flags & 1:
                        code = comp[pos] | (comp[pos + 1] << 8)
                        pos += 2
                        mlen = (code & 15) + 3
                        dist = (code >> 4) + 1
                        for _ in range(mlen):
                            dst.append(dst[-dist])
                    else:
                        dst.append(comp[pos])
                        pos += 1
                    flags >>= 1
            return bytes(dst)

        ext_lz4 = lzss12_compress(ext_payload)
        assert lzss12_decompress(ext_lz4) == ext_payload, "LZSS12 ext round-trip mismatch!"
        ext_lz4_padded = ext_lz4 + b"\x00" * ((4 - (len(ext_lz4) % 4)) % 4)
        payload_lz4 = lzss12_compress(payload)
        assert lzss12_decompress(payload_lz4) == payload, "LZSS12 payload round-trip mismatch!"
        payload_lz4_padded = payload_lz4 + b"\x00" * ((4 - (len(payload_lz4) % 4)) % 4)
        if args.stage_markers or args.with_np_art_fast or args.menus_only:
            # Contiguous staging lets the unchanged decoder share its 4 KB
            # dictionary across payload and extension, saving a second call.
            from packing import compress as grouped_pack
            payload_lz4 = grouped_pack(payload + ext_payload)
            assert lzss12_decompress(payload_lz4) == payload + ext_payload
            import diag4
            from compact_huffman import _huffman_unpack_rd
            lzss_stream = payload_lz4
            import compact_huffman
            payload_lz4 = compact_huffman.pack(lzss_stream)
            assert _huffman_unpack_rd(payload_lz4) == lzss_stream
            assert IRAM_STAGE_ADDR + len(payload) + len(ext_payload) <= 0x22031000
            assert 0x22031000 + len(lzss_stream) <= 0x2203E000 # transient decoder scratch, not a retained record
            payload_lz4_padded = payload_lz4 + b"\0" * (-len(payload_lz4) % 4)
            ext_lz4 = ext_lz4_padded = b""
        print(f"Compressed payload+ext via LZSS12/4: {len(payload):,}+{len(ext_payload):,} B -> {len(payload_lz4):,}+{len(ext_lz4):,} B (saved {(len(payload)+len(ext_payload))-(len(payload_lz4)+len(ext_lz4)):,} B)")
    else:
        payload_lz4 = b""
        payload_lz4_padded = payload

    loader_asm = f"""
.syntax unified
.arm
.text
.global _start
_start:
    mov     r0, #0xD3
    msr     cpsr_fsxc, r0
    mov     r0, #0x3C800000
    mov     r1, #0xA5
    str     r1, [r0]                /* disable S5L8702 WDT */
    sub     r1, r0, #0x03A00000     /* 0x38E00000 VIC0 */
    mvn     r0, #0
    str     r0, [r1, #0x14]         /* 0x38E00014 VIC0INTENCLEAR */
    add     r1, r1, #0x1000         /* 0x38E01000 VIC1 */
    str     r0, [r1, #0x14]         /* 0x38E01014 VIC1INTENCLEAR */
    adr     r4, _start
    sub     r4, r4, #0x{STUB_OFF & 0xFF000:X}
    sub     r4, r4, #0x{STUB_OFF & 0xFFF:X}  /* r4 = image base (0x22000000 in wInd3x run, 0x0BFA0000 in warm_reload) */
    ldr     r0, =0x{orig_w0:08X}
    str     r0, [r4]
    mov     r3, #0x10000            /* 65,536 >= 128x 512-line ARM926 16 KB D-cache */
clean_dc:
    mrc     p15, 0, r15, c7, c14, 3
    beq     clean_dc_done
    subs    r3, r3, #1
    bne     clean_dc
    b       ldr_timeout_reset
clean_dc_done:
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0
    mrc     p15, 0, r0, c1, c0, 0
    bic     r0, r0, #0x1000
    bic     r0, r0, #0x0005
    mcr     p15, 0, r0, c1, c0, 0
    nop
    adr     r0, payload_start{f'''
    ldr     r1, =0x{IRAM_STAGE_ADDR:08X}
    ldr     r2, =0x{len(payload):X}
copy_dfu:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bhi     copy_dfu''' if not ext_payload else f'''
    ldr     r1, =0x{IRAM_STAGE_ADDR:08X}
    ldr     r2, =0x{len(payload_lz4):X}
    add     r2, r0, r2
    bl      lz4_unpack
    {"" if (args.stage_markers or args.with_np_art_fast or args.menus_only) else f"""adr     r0, payload_start
    ldr     r2, =0x{len(payload_lz4_padded):X}
    add     r0, r0, r2
    ldr     r1, =0x{ext_stage_addr:08X}
    ldr     r2, =0x{len(ext_lz4):X}
    add     r2, r0, r2
    bl      lz4_unpack"""}'''}
    /* If already running at IRAM 0x22000000 (wInd3x run), skip SDRAM->IRAM copy! */
    mov     r1, #0x22000000
    cmp     r4, r1
    beq     launch_nor
    mov     r2, #0x1F800
copy_nor:
    ldr     r3, [r4], #4
    str     r3, [r1], #4
    subs    r2, r2, #4
    bhi     copy_nor
launch_nor:
    /* Now guaranteed executing in IRAM (0x2201A780); SDRAM is no longer needed.
     * First quiesce USB OTG + PHY in exact enter_bootrom_dfu order BEFORE gating PWRCON0/1
     * or switching PLL0 so the host sees a clean USB disconnect then fresh OS attach:
     *   1. Temporarily ungate PWRCON0 (0x3C500048=0) & PWRCON1 (0x3C50004C=0)
     *   2. Halt OTG DMA/IRQs (GAHBCFG 0x38400008=0, GINTMSK 0x38400018=0) + SftDiscon (DCTL 0x38400804=2) + hold (#0x4000)
     *   3. Power down & reset USB PHY (OPHYPWR 0x3C400000=0xFF, ORSTCON 0x3C400008=0xFF, OPHYUNK3 0x3C400018=0x400) + settle (#0x800000)
     *   4. Restore BootROM MIU_CON (0x38100000=0x800), PWRCON0/1, PIO SHA-1, and 48 MHz PLL0 + CLKCON0..5 */
    mov     r2, #0x38000000
    add     r1, r2, #0x04500000     /* 0x3C500000 CLK_PLL */
    mov     r0, #0
    str     r0, [r1, #0x48]         /* 0x3C500048 PWRCON0 = 0 (ungate before OTG/PHY quiesce) */
    str     r0, [r1, #0x4C]         /* 0x3C50004C PWRCON1 = 0 (ungate before OTG/PHY quiesce) */
    mov     r4, #0x38400000         /* 0x38400000 USB OTG */
    str     r0, [r4, #0x08]         /* 0x38400008 GAHBCFG = 0 */
    str     r0, [r4, #0x18]         /* 0x38400018 GINTMSK = 0 */
    mov     r5, #2
    str     r5, [r4, #0x804]        /* 0x38400804 DCTL = 2 (SftDiscon) */
    mov     r5, #0x4000
ldr_usb_hold:
    subs    r5, r5, #1
    bne     ldr_usb_hold
    mov     r4, #0x3C400000         /* 0x3C400000 USB PHY */
    mov     r5, #0xFF
    str     r5, [r4, #0x00]         /* 0x3C400000 OPHYPWR = 0xFF */
    str     r5, [r4, #0x08]         /* 0x3C400008 ORSTCON = 0xFF */
    mov     r5, #0x400
    str     r5, [r4, #0x18]         /* 0x3C400018 OPHYUNK3 = 0x400 */
    mov     r5, #0x800000
ldr_usb_settle:
    subs    r5, r5, #1
    bne     ldr_usb_settle
    add     r4, r2, #0x00100000     /* 0x38100000 MIU_CON */
    mov     r5, #0x00000800         /* Exact button-DFU MIU_CON (SDRAM off) */
    str     r5, [r4]
    ldr     r4, =0x2007FBE2
    str     r4, [r1, #0x48]         /* 0x3C500048 PWRCON0 = 0x2007FBE2 */
    ldr     r4, =0x00018FF7
    str     r4, [r1, #0x4C]         /* 0x3C50004C PWRCON1 = 0x00018FF7 */
    str     r0, [r2, #0x00]         /* SHA1_CTRL = 0 */
    str     r0, [r2, #0x80]         /* SHA1_CONFIG = 0 (PIO mode) */
    str     r0, [r1, #0x60]         /* 0x3C500060 = 0 */
    mov     r0, #0x10
    str     r0, [r1, #0x44]         /* 0x3C500044 = 0x10 (PLL0 off) */
    mov     r0, #0x80000000
    str     r0, [r1, #0x00]         /* CLKCON0 bypass */
    nop
    nop
    nop
    add     r2, r1, #0x00A00000     /* 0x3CF00000 */
    ldr     r0, [r2, #0x60]
    bic     r0, r0, #0x00F00000
    str     r0, [r2, #0x60]
    ldr     r0, [r2, #0x64]
    tst     r0, #0x20
    ldr     r0, =0x01002402
    subne   r0, r0, #0x1200
    str     r0, [r1, #0x20]         /* PLL0PMS */
    mov     r0, #0x0E10
    lslne   r0, r0, #1
    str     r0, [r1, #0x30]         /* PLL0LCNT */
    mov     r2, #0x11
    str     r2, [r1, #0x44]         /* Enable PLL0 */
    mov     r3, #0x100000           /* 1,048,576 >= 145.6x PLL0LCNT=7,200 (~728-1,456x OSC loop iters) */
ldr_pll_lock:
    ldr     r0, [r1, #0x40]
    tst     r0, #0x11
    bne     ldr_pll_locked
    subs    r3, r3, #1
    bne     ldr_pll_lock
    b       ldr_timeout_reset
ldr_pll_locked:
    orr     r0, r2, #0x10000
    str     r0, [r1, #0x44]
    mov     r2, #0x8000
    orr     r0, r2, #0x80000000
    str     r0, [r1, #0x08]         /* CLKCON2 */
    str     r0, [r1, #0x0C]         /* CLKCON3 */
    str     r0, [r1, #0x10]         /* CLKCON4 */
    str     r2, [r1, #0x14]         /* CLKCON5 */
    ldr     r3, =0x00404101
    str     r3, [r1, #0x04]         /* CLKCON1 */
    sub     r0, r0, #0x7000
    str     r0, [r1, #0x00]         /* CLKCON0 -> locked 48 MHz PLL0 */
    nop
    nop
    nop
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4
    mcr     p15, 0, r0, c7, c5, 0
    ldr     pc, =0x22000000
ldr_timeout_reset:
    /* Guaranteed hands-free SoC reset -> untouched NOR 0.7.0 (matches ext_swrcon_reboot @ 0x0BF817D4; CPSR=0xD3 from _start) */
    mov     r0, #0x3C800000
    mov     r1, #0
    str     r1, [r0]                /* 0x3C800000 WDTCON = 0 */
    sub     r2, r0, #0x00300000     /* 0x3C500000 CLK_PLL */
    mov     r1, #0x0AA0
    orr     r1, r1, #0x05
    str     r1, [r2, #0x50]         /* 0x3C500050 SWRCON = 0xAA5 */
    mov     r1, #0x00100000
    str     r1, [r0]                /* 0x3C800000 WDTCON = 0x100000 immediate HW reset fallback */
ldr_reset_spin:
    b       ldr_reset_spin
{"" if not ext_payload else '''lz4_unpack:
lzss_grp:
    cmp     r0, r2
    bxhs    lr
    ldrb    r3, [r0], #1
    mov     r8, #8
lzss_bit:
    cmp     r0, r2
    bxhs    lr
    lsrs    r3, r3, #1
    ldrbcc  r6, [r0], #1
    strbcc  r6, [r1], #1
    bcc     lzss_next
lzss_match:
    ldrb    r6, [r0], #1
    ldrb    r7, [r0], #1
    orr     r6, r6, r7, lsl #8
    and     r5, r6, #15
    add     r5, r5, #3
    mvn     r6, r6, lsr #4
    add     r6, r1, r6
lzss_cp:
    ldrb    r7, [r6], #1
    strb    r7, [r1], #1
    subs    r5, r5, #1
    bne     lzss_cp
lzss_next:
    subs    r8, r8, #1
    bne     lzss_bit
    b       lzss_grp'''}
.ltorg
.balign 4
{f".word 0x48474144, {len(payload)}" if (args.stage_markers or args.with_np_art_fast or args.menus_only) else ""}
payload_start:
"""
    if args.stage_markers or args.rc2:
        loader_asm = loader_asm.replace("mov     r1, #0x00100000", "mov     r1, #0")
    if args.stage_markers or args.with_np_art_fast or args.menus_only:
        loader_asm = loader_asm.replace(f"ldr     r1, =0x{IRAM_STAGE_ADDR:08X}\n    ldr     r2, =0x{len(payload_lz4):X}\n    add     r2, r0, r2\n    bl      lz4_unpack", f"ldr r1, =0x22031000\n    ldr r2, =0x{len(payload_lz4):X}\n    add r2, r0, r2\n    bl huff_unpack\n    mov r2,r1\n    ldr r0,=0x22031000\n    ldr r1,=0x{IRAM_STAGE_ADDR:08X}\n    bl lz4_unpack")
        loader_asm = loader_asm.replace("lz4_unpack:", compact_huffman.UNPACK_ASM + "\nlz4_unpack:")
    loader_stub = assemble_arm(loader_asm)
    # Task 073: the loader VMA follows STUB_OFF (the maintenance build reclaims 0x1A730..0x1A780),
    # so the host-side step-simulation gates must be given the matching load address.
    loader_vma = 0x22000000 + STUB_OFF
    verify_loader_stub_usb_quiesce(loader_stub, stub_vma=loader_vma)
    verify_loader_stub_bounded_waits(loader_stub, stub_vma=loader_vma, stage_markers=args.stage_markers or args.rc2)
    blob = loader_stub + payload_lz4_padded + ext_lz4_padded
    for _pname, _pbuf in [("loader_stub", loader_stub), ("payload", payload), ("ext_payload", ext_payload), ("blob", blob)]:
        if len(_pbuf) % 4 != 0:
            raise SystemExit(f"ERROR: {_pname} length {len(_pbuf)} (0x{len(_pbuf):X}) is not a multiple of 4!")

    # Host-side simulation of ARM `subs r2, r2, #4; bhi loop` for every stub/Bds copy loop
    def sim_copy_loop(label: str, nbytes: int) -> None:
        if nbytes == 0:
            return
        r2 = nbytes
        iters = 0
        max_iters = (nbytes // 4) + 2
        while True:
            iters += 1
            c_flag = (r2 >= 4)
            r2 = (r2 - 4) & 0xFFFFFFFF
            z_flag = (r2 == 0)
            if not (c_flag and not z_flag):  # ARM BHI = C==1 && Z==0
                break
            if iters > max_iters:
                raise SystemExit(f"ERROR: stub copy loop '{label}' (len=0x{nbytes:X}) wrapped/exceeded bound!")
        assert r2 == 0 and iters == nbytes // 4, (
            f"Stub copy loop '{label}' mismatch: len=0x{nbytes:X} iters={iters} final_r2=0x{r2:X}"
        )

    sim_copy_loop("copy_dfu/copy_loop", len(payload))
    sim_copy_loop("copy_ext_iram/copy_ext_loop", len(ext_payload))
    sim_copy_loop("copy_nor", 0x1F800)
    print(f"Host-side stub loop check OK: payload={len(payload)//4}w, ext={len(ext_payload)//4}w, nor={0x1F800//4}w")
    if STUB_OFF + len(blob) > HOLE_END:
        raise SystemExit(
            f"SIZE GATE FAILED: embedded blob ends at 0x{STUB_OFF + len(blob):X} > 0x{HOLE_END:X} "
            f"(exceeds 129,024 B / 0x1F800 direct-IRAM BootROM DFU ceiling; oversized RAM-only spillover removed!)"
        )
    branch_imm = ((STUB_OFF - 8) >> 2) & 0x00FFFFFF
    struct.pack_into("<I", new_body, 0, 0xEA000000 | branch_imm)
    new_body[STUB_OFF : STUB_OFF + len(blob)] = blob
    verify_embedded_bds_stub(bytes(new_body), bds_blx, bds_stub)
    out_wtf_bin.write_bytes(new_body)
    all_build_syms = dict(payload_syms)
    all_build_syms.update(ext_syms)
    for _slot_va, _cname in verified_c_entries.items():
        all_build_syms[_cname] = _slot_va
    ext_code_slice = ext_payload[EXT_CODE_START_OFF:] if len(ext_payload) > EXT_CODE_START_OFF else b""
    canonical_build_args: list[str] = ["--bundle", args.bundle]
    for flag_attr, flag_cli in (
        ("ab_harness", "--ab-harness"),
        ("debug_monitor", "--debug-monitor"),
        ("menus_only", "--menus-only"),
        ("with_usb_tools", "--with-usb-tools"),
        ("nor_release", "--nor-release"),
        ("with_liked", "--with-liked"),
        ("with_genius_off", "--with-genius-off"),
        ("with_menu_cleanup", "--with-menu-cleanup"),
        ("with_loudness", "--with-loudness"),
        ("with_radio", "--with-radio"),
        ("with_crossfade", "--with-crossfade"),
        ("with_album_artist", "--with-album-artist"),
        ("with_np_marquee", "--with-np-marquee"),
        ("rc2", "--rc2"),
        ("rc3", "--rc3"),
        ("rc4", "--rc4"),
        ("maintenance_monitor", "--maintenance-monitor"),
        ("maintenance_diagnostics", "--maintenance-diagnostics"),
        ("stage_markers", "--stage-markers"),
        ("diag6_mask_fiq", "--diag6-mask-fiq"),
        ("with_recently_added", "--with-recently-added"),
        ("with_cat_cache", "--with-cat-cache"),
        ("with_dcache_fast", "--with-dcache-fast"),
        ("with_np_art_fast", "--with-np-art-fast"),
        ("with_art_boost", "--with-art-boost"),
        ("with_f1061_preload", "--with-f1061-preload"),
        ("with_cf_dir_prefetch", "--with-cf-dir-prefetch"),
        ("bisect_no_ui_timer", "--bisect-no-ui-timer"),
        ("bisect_no_pan_gate", "--bisect-no-pan-gate"),
        ("bisect_no_switch_layout", "--bisect-no-switch-layout"),
        ("with_prof_vidrec", "--with-prof-vidrec"),
        ("default_heap_bins", "--default-heap-bins"),
    ):
        if getattr(args, flag_attr, False):
            canonical_build_args.append(flag_cli)
    if args.art_boost_mask and not args.with_art_boost:
        canonical_build_args.extend(["--art-boost-mask", hex(args.art_boost_mask)])

    manifest_doc = {
        "schema_version": 1,
        "builder_script": "scripts/builder.py",
        "builder_sha256": compute_builder_inputs_sha256(REPO_ROOT),
        "builder_commit": compute_builder_git_commit(REPO_ROOT),
        "in_nor_sha256": compute_in_nor_sha256(REPO_ROOT, args.in_nor),
        "gcc_version": query_arm_gcc_version(),
        "build_args": canonical_build_args,
        "image_sha256": hashlib.sha256(new_body).hexdigest(),
        "image_len": len(new_body),
        "cave_va": CAVE_VA,
        "cave_code_len": payload_code_len,
        "cave_code_sha256": cave_code_sha256,
        "patch_table_off": patch_table_off,
        "payload_total_len": len(payload),
        "nor_boot_guard_va": nor_boot_guard_va,
        "ext_va": EXT_DRAM_VA,
        "ext_code_va": EXT_DRAM_VA + EXT_CODE_START_OFF,
        "ext_code_len": len(ext_code_slice),
        "ext_code_sha256": hashlib.sha256(ext_code_slice).hexdigest() if ext_code_slice else "",
        "abdb_hdr_addr": ABDB_HDR_ADDR,
        "abdb_offsets": abdb_offsets_dict(),
        "wdtcon_cfg_default": 0 if (args.stage_markers or args.rc2) else ABDB_DEFAULT_WDTCON_CFG,
        "symbols": all_build_syms,
    }
    manifest_out = args.out_manifest or Path(str(out_wtf_bin) + ".manifest.json")
    manifest_out.write_text(json.dumps(manifest_doc, indent=2, sort_keys=True) + "\n")
    print(f"Embedded {len(blob):,} B into 0x{STUB_OFF:X}..0x{STUB_OFF+len(blob):X} ({HOLE_END - (STUB_OFF + len(blob)):,} B spare in 0xFF hole)")
    print(f"Wrote {out_wtf_bin} ({len(new_body):,} bytes = 0x{len(new_body):X}) + manifest {manifest_out.name}")


if __name__ == "__main__":
    sys.exit("Run firmware/classic/build.py to verify the stock images first")
