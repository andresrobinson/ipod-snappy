"""The pygpod backend must read and write the same track values libgpod does."""
import ctypes

import pytest

import sync_ipod

pytest.importorskip("pygpod")

NAMES = ("title album artist genre filetype albumartist sort_artist sort_title sort_album "
         "sort_albumartist").split()
NUMBERS = ("size tracklen cd_nr cds track_nr tracks bitrate samplerate year soundcheck "
           "time_added time_modified time_played rating playcount playcount2 bookmark_time").split()
RAW = {"OFF_TYPE1": 1, "OFF_TYPE2": 1, "OFF_COMPILATION": 1, "OFF_DBID": 8, "OFF_PREGAP": 4,
       "OFF_SAMPLECOUNT": 8, "OFF_POSTGAP": 4, "OFF_GAPLESS_DATA": 4, "OFF_GAPLESS_TRACK_FLAG": 2,
       "OFF_GAPLESS_ALBUM_FLAG": 2, "OFF_FILETYPE_MARKER": 4}


def _open(backend, mount, monkeypatch):
    monkeypatch.setenv("SNAPPY_DB_BACKEND", backend)
    try:
        lib, glib = sync_ipod.load_libgpod()
    except OSError:
        pytest.skip("libgpod is not installed")
    err = ctypes.POINTER(sync_ipod.GError)()
    return lib, glib, err


def _tracks(lib, db):
    cur = ctypes.POINTER(sync_ipod.GList).from_address(db)
    while cur:
        yield cur.contents.data
        cur = cur.contents.next


def _values(ptr):
    t = ctypes.cast(ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
    out = {n: sync_ipod.cstr(getattr(t, n)) for n in NAMES + ["ipod_path"]}
    out.update({n: int(getattr(t, n)) for n in NUMBERS})
    out.update({n: int.from_bytes(ctypes.string_at(ptr + getattr(sync_ipod, n), size), "little")
                for n, size in RAW.items()})
    return out


def _fill(ptr, glib, seed):
    """Give every field its own value, so a swapped or dropped one shows."""
    t = ctypes.cast(ptr, ctypes.POINTER(sync_ipod.Itdb_Track)).contents
    for n in NAMES:
        setattr(t, n, glib.g_strdup(f"{n} {seed}".encode()))
    t.ipod_path = glib.g_strdup(f":iPod_Control:Music:F00:T{seed}.m4a".encode())
    for i, n in enumerate(NUMBERS):
        value = 1_700_000_000 + seed + i if n.startswith("time_") else seed * 100 + i
        setattr(t, n, {"rating": 80, "samplerate": 44100}.get(n, value))
    for i, (n, size) in enumerate(RAW.items()):
        value = 0x4D344120 if n == "OFF_FILETYPE_MARKER" else 1 if size == 1 else seed * 50 + i
        ctypes.memmove(ptr + getattr(sync_ipod, n), value.to_bytes(size, "little"), size)


@pytest.mark.parametrize("writer,reader", [("libgpod", "pygpod"), ("pygpod", "libgpod"),
                                           ("pygpod", "pygpod")])
def test_every_field_survives(tmp_path, monkeypatch, writer, reader):
    mount = str(tmp_path).encode()
    lib, glib, err = _open(writer, mount, monkeypatch)
    assert lib.itdb_init_ipod(mount, b"MA448", b"Test", ctypes.byref(err))
    db = lib.itdb_parse(mount, ctypes.byref(err))
    ptr = lib.itdb_track_new()
    _fill(ptr, glib, 3)
    lib.itdb_track_add(db, ptr, -1)
    lib.itdb_playlist_add_track(lib.itdb_playlist_mpl(db), ptr, -1)
    want = _values(ptr)
    assert lib.itdb_write(db, ctypes.byref(err))
    lib.itdb_free(db)

    lib, glib, err = _open(reader, mount, monkeypatch)
    db = lib.itdb_parse(mount, ctypes.byref(err))
    [got] = [_values(p) for p in _tracks(lib, db)]
    lib.itdb_free(db)
    assert got == want
