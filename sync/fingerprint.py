"""Identify audio independently of mutable metadata."""
import hashlib
import os
import struct
import subprocess

FFMPEG = "ffmpeg"
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf", b"udta"}
def _boxes(buf: bytes | memoryview, start: int, end: int):
    i = start
    while i + 8 <= end:
        size, typ = struct.unpack_from(">I4s", buf, i)
        hdr = 8
        if size == 1:
            size = struct.unpack_from(">Q", buf, i + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            raise ValueError(f"bad box {typ!r} at {i}")
        yield typ, i, i + hdr, i + size
        i += size


def audio_fingerprint(path: str, with_ffmpeg: bool = False) -> dict:
    """Offset-independent fingerprint of everything that defines the audio and its timing."""
    with open(path, "rb") as fh:
        top = []
        size = os.fstat(fh.fileno()).st_size
        pos = 0
        moov = None
        mdat_hash = hashlib.sha256()
        while pos + 8 <= size:
            fh.seek(pos)
            h = fh.read(16)
            bsz, typ = struct.unpack_from(">I4s", h, 0)
            hdr = 8
            if bsz == 1:
                bsz, hdr = struct.unpack_from(">Q", h, 8)[0], 16
            elif bsz == 0:
                bsz = size - pos
            top.append(typ.decode("latin-1"))
            if typ == b"moov":
                fh.seek(pos)
                moov = fh.read(bsz)
            elif typ == b"mdat":
                fh.seek(pos + hdr)
                left = bsz - hdr
                while left > 0:
                    chunk = fh.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    mdat_hash.update(chunk)
                    left -= len(chunk)
            pos += bsz
        if moov is None:
            raise ValueError("no moov")

        fp = {"top_level": [t for t in top if t not in ("free", "skip")], "mdat_sha256": mdat_hash.hexdigest(),
              "tracks": []}
        for typ, b0, p0, p1 in _boxes(moov, 0, len(moov)):
            if typ != b"moov":
                continue
            for ttyp, _tb, tp0, tp1 in _boxes(moov, p0, p1):
                if ttyp != b"trak":
                    continue
                tr = {"boxes": {}}
                tables = {}

                def walk(s, e, prefix):
                    for ctyp, cb, cp0, cp1 in _boxes(moov, s, e):
                        name = ctyp.decode("latin-1")
                        if ctyp in CONTAINERS:
                            walk(cp0, cp1, prefix + name + "/")
                        elif name in ("stco", "co64"):
                            ent = struct.unpack_from(">I", moov, cp0 + 4)[0]
                            fmt = ">%d%s" % (ent, "I" if name == "stco" else "Q")
                            tables["offsets"] = list(struct.unpack_from(fmt, moov, cp0 + 8))
                            tr["chunk_count"] = ent
                        else:
                            payload = bytes(moov[cp0:cp1])
                            tr["boxes"][prefix + name] = hashlib.sha256(payload).hexdigest()
                            if name == "stsz":
                                ss, cnt = struct.unpack_from(">II", moov, cp0 + 4)
                                tables["stsz"] = [ss] * cnt if ss else list(struct.unpack_from(">%dI" % cnt, moov, cp0 + 12))
                            elif name == "stsc":
                                cnt = struct.unpack_from(">I", moov, cp0 + 4)[0]
                                tables["stsc"] = [struct.unpack_from(">III", moov, cp0 + 8 + 12 * k) for k in range(cnt)]
                walk(tp0, tp1, "")
                # Hash the actual sample bytes, located through the (possibly shifted) chunk offsets.
                if {"offsets", "stsz", "stsc"} <= tables.keys():
                    sh = hashlib.sha256()
                    offs, sizes, stsc = tables["offsets"], tables["stsz"], tables["stsc"]
                    si = 0
                    for ci, off in enumerate(offs, start=1):
                        spc = 0
                        for first, per, _desc in stsc:
                            if first <= ci:
                                spc = per
                            else:
                                break
                        nbytes = sum(sizes[si:si + spc])
                        fh.seek(off)
                        sh.update(fh.read(nbytes))
                        si += spc
                    tr["samples_sha256"] = sh.hexdigest()
                    tr["sample_count"] = len(sizes)
                fp["tracks"].append(tr)
    if with_ffmpeg:
        fp["decoded_md5"] = decoded_audio_md5(path)
    return fp


def decoded_audio_md5(path: str, ffmpeg: str = FFMPEG) -> str:
    out = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0", "-f", "md5", "-"],
                         capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else f"ERR {out.stderr.strip()[:200]}"
