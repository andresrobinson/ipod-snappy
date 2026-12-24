"""pygpod presented as the libgpod subset that sync uses.

Tracks and playlists are ctypes buffers laid out like libgpod's structs, so the
sync code reads and writes them unchanged. pygpod is only touched at parse and
write; write applies what differs from the values loaded.

shortcut: emulates libgpod's memory layout; drop it for a typed interface if the
libgpod backend is ever removed.
"""

import ctypes
import os
import random
import shutil
import time
from types import SimpleNamespace

import pygpod
from pygpod.db import constants as K

MAC_EPOCH = 2082844800
TRACK_BYTES = 640
PLAYLIST_BYTES = 128

# libgpod struct field -> iTunesDB string record
STRINGS = {"title": 1, "ipod_path": 2, "album": 3, "artist": 4, "genre": 5, "filetype": 6,
           "albumartist": 22, "sort_artist": 23, "sort_title": 27, "sort_album": 28,
           "sort_albumartist": 29}
# libgpod struct field -> (pygpod field, mhit header offset, bytes)
NUMBERS = {"size": ("file_size", 0x24, 4), "tracklen": ("tracklen", 0x28, 4),
           "track_nr": ("track_number", 0x2C, 4), "tracks": ("total_tracks", 0x30, 4),
           "year": ("year", 0x34, 4), "bitrate": ("bitrate", 0x38, 4),
           "soundcheck": ("soundcheck", 0x4C, 4), "cd_nr": ("cd_number", 0x5C, 4),
           "cds": ("total_cds", 0x60, 4), "playcount": ("play_count", 0x50, 4),
           "playcount2": ("play_count2", 0x54, 4), "bookmark_time": ("bookmark_time", 0x6C, 4),
           "rating": ("rating", 0x1F, 1)}
TIMES = {"time_added": ("time_added", 0x68), "time_modified": ("time_modified", 0x20),
         "time_played": ("time_played", 0x58)}
# module OFF_* name -> (pygpod field, mhit header offset, bytes); None = handled by set_artwork
RAW = {"OFF_TYPE1": ("type1", 0x1C, 1), "OFF_TYPE2": ("type2", 0x1D, 1),
       "OFF_COMPILATION": ("compilation", 0x1E, 1), "OFF_DBID": ("dbid", 0x70, 8),
       "OFF_PREGAP": ("pregap", 0xB8, 4), "OFF_SAMPLECOUNT": ("sample_count", 0xBC, 8),
       "OFF_POSTGAP": ("postgap", 0xC8, 4), "OFF_GAPLESS_DATA": ("gapless_data", 0xF8, 4),
       "OFF_GAPLESS_TRACK_FLAG": ("gapless_track_flag", 0x100, 2),
       "OFF_GAPLESS_ALBUM_FLAG": ("gapless_album_flag", 0x102, 2),
       "OFF_ARTWORK_COUNT": ("artwork_count", None, 2), "OFF_HAS_ARTWORK": ("has_artwork", None, 1),
       "OFF_MHII_LINK": ("mhii_link", None, 4), "OFF_FILETYPE_MARKER": ("filetype_marker", 0x18, 4)}


def load(sync):
    """Return (libgpod, glib) look-alikes; `sync` is the sync_ipod module (struct types)."""
    Track, GList, GError = sync.Itdb_Track, sync.GList, sync.GError
    Playlist = sync.Itdb_Playlist
    keep = []          # everything a raw address points at stays alive here
    tracks = {}        # address -> SimpleNamespace(buf, obj, snap, art)
    playlists = {}     # address -> SimpleNamespace(buf, obj, members, snap, master)
    sessions = {}      # db address -> SimpleNamespace

    def alloc(n):
        buf = ctypes.create_string_buffer(n)
        keep.append(buf)
        return ctypes.addressof(buf)

    def strdup(raw):
        buf = ctypes.create_string_buffer(raw)
        keep.append(buf)
        return ctypes.addressof(buf)

    def uint(addr, offset, size):
        return int.from_bytes(ctypes.string_at(addr + offset, size), "little")

    def put(addr, offset, size, value):
        ctypes.memmove(addr + offset, int(value).to_bytes(size, "little"), size)

    def struct(addr):
        return Track.from_address(addr)

    def values(addr):
        """Every field write-back looks at."""
        t = struct(addr)
        out = {name: sync.cstr(getattr(t, name)) for name in STRINGS}
        out.update({name: int(getattr(t, name)) for name in (*NUMBERS, *TIMES, "samplerate")})
        out.update({name: uint(addr, getattr(sync, name), RAW[name][2]) for name in RAW})
        return out

    def unix(mac, shift):
        return mac - MAC_EPOCH - shift if mac else 0

    # ---- linked lists ----

    class Chain:
        """A GList whose head pointer lives at `slot`."""

        def __init__(self, slot):
            self.slot = ctypes.c_void_p.from_address(slot)
            self.items = []   # (data address, node)

        def _link(self):
            previous = None
            for _, node in self.items:
                node.next = ctypes.POINTER(GList)()
                if previous is None:
                    self.slot.value = ctypes.addressof(node)
                else:
                    previous.next = ctypes.pointer(node)
                    node.prev = ctypes.pointer(previous)
                previous = node
            if not self.items:
                self.slot.value = None

        def append(self, data):
            node = GList(data=data)
            keep.append(node)
            if self.items:
                last = self.items[-1][1]
                last.next, node.prev = ctypes.pointer(node), ctypes.pointer(last)
            else:
                self.slot.value = ctypes.addressof(node)
            self.items.append((data, node))

        def remove(self, data):
            for i, (value, _) in enumerate(self.items):
                if value == data:
                    del self.items[i]
                    self._link()
                    return

        def data(self):
            return [value for value, _ in self.items]

    # ---- model ----

    def track_from(obj, shift, recent):
        addr = alloc(TRACK_BYTES)
        t = struct(addr)
        record = obj.record
        for name, mhod in STRINGS.items():
            text = obj._get_mhod(mhod)
            if text is not None:
                setattr(t, name, strdup(text.encode("utf-8")))
        for name, (field, _, _) in NUMBERS.items():
            setattr(t, name, int(record.fields.get(field, 0)))
        for name, (field, _) in TIMES.items():
            setattr(t, name, unix(record.fields.get(field, 0), shift))
        t.samplerate = obj.samplerate
        t.id = obj.track_id
        t.recent_playcount = recent
        for name, (field, _, size) in RAW.items():
            if field == "filetype_marker":
                value = int.from_bytes(record.raw_header[0x18:0x1C], "little")
            else:
                value = int(record.fields.get(field, 0))
            put(addr, getattr(sync, name), size, value)
        tracks[addr] = SimpleNamespace(obj=obj, snap=values(addr), art=None)
        return addr

    def new_playlist(name, obj=None, master=False):
        addr = alloc(PLAYLIST_BYTES)
        ctypes.c_void_p.from_address(addr + 8).value = strdup(name.encode("utf-8"))
        put(addr, 16, 1, 1 if master else 0)
        if obj is not None:
            put(addr, 32, 4, 1 if obj.is_smart else 0)
            put(addr, 48, 8, obj.playlist_id)
            put(addr, 56, 4, obj.sort_order)
            put(addr, 60, 4, obj.record.fields.get("podcast_flag", 0))
        else:
            put(addr, 48, 8, random.getrandbits(64) or 1)
            put(addr, 56, 4, 1)   # manual sort order, as itdb_playlist_new
        playlists[addr] = SimpleNamespace(obj=obj, members=Chain(addr + Playlist.members.offset),
                                          snap=[], master=master)
        return addr

    def error(ref, message):
        if ref is not None:
            value = GError(message=str(message).encode("utf-8", "replace"))
            keep.append(value)
            ref._obj.contents = value
        return 0

    # ---- database ----

    def open_db(mount):
        return pygpod.Database(mount, apply_play_counts=False)

    def itdb_init_ipod(mount, model, name, err):
        try:
            os.makedirs(mount.decode(), exist_ok=True)
            pygpod.init_ipod(mount.decode(), model.decode().lstrip("x"), name=name.decode(),
                             artworkdb=False)
            info = os.path.join(mount.decode(), "iPod_Control", "Device", "SysInfo")
            if not os.path.isfile(info) or "ModelNumStr" not in open(info, errors="ignore").read():
                os.makedirs(os.path.dirname(info), exist_ok=True)
                with open(info, "a") as handle:
                    handle.write(f"ModelNumStr: {model.decode()}\n")
        except Exception as e:
            return error(err, e)
        return 1

    def itdb_parse(mount, err):
        try:
            db = open_db(mount.decode())
            recent = {p.track.track_id: p.play_count for p in db.pending_play_counts()}
            db.merge_play_counts()
            db.import_otg_playlists("On-The-Go {n}")   # libgpod does both on parse
        except Exception as e:
            return error(err, e) or None
        addr = alloc(16)   # first member of Itdb_iTunesDB is the track list
        session = sessions[addr] = SimpleNamespace(
            db=db, mount=mount.decode(), tracks=Chain(addr), playlists=[], removed=[], deleted=[])
        by_id = {}
        for obj in db.tracks:
            by_id[obj.track_id] = track_from(obj, db.timezone_shift, recent.get(obj.track_id, 0))
            session.tracks.append(by_id[obj.track_id])
        for obj in sorted(db.playlists, key=lambda p: not p.is_master):
            pl = new_playlist(obj.name, obj, obj.is_master)
            for tid in obj.track_ids:
                if tid in by_id:
                    playlists[pl].members.append(by_id[tid])
            playlists[pl].snap = playlists[pl].members.data()
            session.playlists.append(pl)
        return addr

    def itdb_free(db):
        sessions.pop(db, None)

    # ---- tracks ----

    def itdb_track_new():
        addr = alloc(TRACK_BYTES)
        tracks[addr] = SimpleNamespace(obj=None, snap=None, art=None)
        return addr

    def itdb_track_add(db, addr, position):
        if not uint(addr, sync.OFF_DBID, 8):
            put(addr, sync.OFF_DBID, 8, random.getrandbits(64) or 1)
        if not struct(addr).time_added:
            struct(addr).time_added = int(time.time())
        sessions[db].tracks.append(addr)

    def session_of(addr):
        return next(s for s in sessions.values() if addr in s.tracks.data())

    def itdb_track_remove(addr):
        session = session_of(addr)
        session.tracks.remove(addr)
        if tracks[addr].obj is not None:
            session.removed.append(tracks[addr].obj)

    def itdb_cp_track_to_ipod(addr, source, err):
        source = source.decode()
        try:
            mount = session_of(addr).mount
            music = os.path.join(mount, "iPod_Control", "Music")
            folders = sorted(d for d in os.listdir(music) if d[:1] == "F" and d[1:].isdigit())
            folder = random.choice(folders or ["F00"])
            os.makedirs(os.path.join(music, folder), exist_ok=True)
            ext = os.path.splitext(source)[1].lower()
            while True:
                name = f"libgpod{random.randrange(10**6):06d}{ext}"
                target = os.path.join(music, folder, name)
                if not os.path.exists(target):
                    break
            shutil.copyfile(source, target)
            with open(target, "rb+") as handle:
                os.fsync(handle.fileno())
        except Exception as e:
            return error(err, e)
        t = struct(addr)
        t.ipod_path = strdup(f":iPod_Control:Music:{folder}:{name}".encode())
        t.size = os.path.getsize(target)
        return 1

    def itdb_track_set_thumbnails(addr, image):
        try:
            with open(image.decode(), "rb") as handle:
                data = handle.read()
            from PIL import Image
            import io
            Image.open(io.BytesIO(data)).verify()
        except ImportError:
            raise
        except Exception:
            return 0
        tracks[addr].art = data
        put(addr, sync.OFF_ARTWORK_COUNT, 2, 1)
        put(addr, sync.OFF_HAS_ARTWORK, 1, 1)
        return 1

    def itdb_tracks_number(db):
        return len(sessions[db].tracks.items)

    # ---- playlists ----

    def itdb_playlists_number(db):
        return len(sessions[db].playlists)

    def itdb_playlist_by_nr(db, index):
        return sessions[db].playlists[index]

    def itdb_playlist_mpl(db):
        return next(p for p in sessions[db].playlists if playlists[p].master)

    def itdb_playlist_is_mpl(addr):
        return int(playlists[addr].master)

    def itdb_playlist_by_name(db, name):
        return next((p for p in sessions[db].playlists
                     if ctypes.string_at(ctypes.c_void_p.from_address(p + 8).value) == name), None)

    def itdb_playlist_new(name, smart):
        addr = new_playlist(name.decode("utf-8"))
        put(addr, 32, 4, 1 if smart else 0)
        return addr

    def itdb_playlist_add(db, addr, position):
        order = sessions[db].playlists
        order.insert(len(order) if position < 0 else position, addr)

    def itdb_playlist_remove(addr):
        for session in sessions.values():
            if addr in session.playlists:
                session.playlists.remove(addr)
                if playlists[addr].obj is not None:
                    session.deleted.append(playlists[addr].obj)

    def itdb_playlist_move(addr, position):
        for session in sessions.values():
            if addr in session.playlists:
                session.playlists.remove(addr)
                session.playlists.insert(position, addr)

    def itdb_playlist_add_track(addr, track, position):
        playlists[addr].members.append(track)

    def itdb_playlist_remove_track(addr, track):
        playlists[addr].members.remove(track)

    def itdb_playlist_contains_track(addr, track):
        return int(track in playlists[addr].members.data())

    def itdb_playlist_tracks_number(addr):
        return len(playlists[addr].members.items)

    # ---- write ----

    def apply_fields(obj, addr, before, shift):
        now = values(addr)
        for name, value in now.items():
            if before is not None and before[name] == value:
                continue
            if name in STRINGS:
                if name != "ipod_path" or value:
                    if value or before is not None:
                        obj._set_mhod(STRINGS[name], value)
            elif name in NUMBERS:
                field, offset, size = NUMBERS[name]
                (obj._set_field_and_header_u8 if size == 1 else obj._set_field_and_header_u32)(
                    field, offset, value)
            elif name in TIMES:
                field, offset = TIMES[name]
                obj._set_field_and_header_u32(field, offset,
                                              value + MAC_EPOCH + shift if value else 0)
            elif name == "samplerate":
                obj._set_field_and_header_u32("samplerate", 0x3C, value << 16)
            else:
                field, offset, size = RAW[name]
                if offset is None:
                    continue
                raw = value.to_bytes(size, "little")
                header = bytearray(obj.record.raw_header)
                header[offset:offset + size] = raw
                obj.record.raw_header = bytes(header)
                obj.record.fields[field] = raw if field == "filetype_marker" else value
                obj._touch()

    def new_record(pdb, addr):
        """A bare track, as libgpod adds it: no file checks, no tags, no artwork."""
        # pygpod's public add_track reads and validates the file; sync supplies every field itself
        ipod_path = sync.cstr(struct(addr).ipod_path)
        tid, dbid = pdb._next_track_id(), uint(addr, sync.OFF_DBID, 8)
        mhit = pdb._create_mhit(tid, dbid, {}, ipod_path, ipod_path or "none")
        obj = pygpod.Track.from_record(mhit)
        obj._tz_shift = pdb.timezone_shift
        obj._on_change = pdb._mark_modified
        pdb._get_or_create_mhlt().children.append(mhit)
        pdb._tracks.append(obj)
        pdb._track_lookup[tid] = obj
        index = pdb._id_index()
        index[0].add(tid)
        index[1].add(dbid)
        index[2] = max(index[2], tid)
        pdb._add_to_master_playlists(tid)
        pdb._mark_modified()
        return obj

    def itdb_write(db, err):
        session = sessions[db]
        pdb = session.db
        try:
            shift = pdb.timezone_shift
            if session.removed:
                pdb.remove_tracks(session.removed)   # sync moves or keeps the files itself
                session.removed = []
            for addr in session.tracks.data():
                entry = tracks[addr]
                fresh = entry.obj is None
                if fresh:
                    entry.obj = new_record(pdb, addr)
                apply_fields(entry.obj, addr, None if fresh else entry.snap, shift)
                if entry.art is not None:
                    pdb.set_artwork(entry.obj, entry.art)
                    entry.art = None
            for obj in session.deleted:
                pdb.delete_playlist(obj)
            session.deleted = []
            for addr in session.playlists:
                entry = playlists[addr]
                if entry.master:
                    continue
                members = entry.members.data()
                if entry.obj is None:
                    name = ctypes.string_at(ctypes.c_void_p.from_address(addr + 8).value)
                    # sync has already recorded the id (as libgpod assigns it at creation)
                    pdb._next_playlist_id = lambda pid=uint(addr, 48, 8): pid
                    try:
                        text = name.decode("utf-8")
                        entry.obj = (pdb.create_smart_playlist(text, [], refresh=False)
                                     if uint(addr, 32, 4) else pdb.create_playlist(text))
                    finally:
                        del pdb._next_playlist_id
                    for kind in (2, 3):
                        for child in pdb._get_or_create_mhlp(mhsd_type=kind).children:
                            if child.fields.get("playlist_id") == entry.obj.playlist_id:
                                header = bytearray(child.raw_header)
                                header[0x2C:0x30] = ctypes.string_at(addr + 56, 4)
                                child.raw_header = bytes(header)
                                child.fields["sort_order"] = uint(addr, 56, 4)
                elif members == entry.snap:
                    continue
                # shortcut: rewrites the whole list, O(n^2); batch it if big playlists are slow
                for tid in set(entry.obj.track_ids):
                    pdb.remove_track_from_playlist(entry.obj, pdb.get_track(tid))
                for track in members:
                    pdb.add_track_to_playlist(entry.obj, tracks[track].obj)
                entry.snap = members
            rank = {playlists[p].obj.playlist_id: i for i, p in enumerate(session.playlists)}
            for kind in (2, 3):
                children = pdb._get_or_create_mhlp(mhsd_type=kind).children
                ordered = sorted(children, key=lambda c: rank.get(c.fields.get("playlist_id"), -1))
                if ordered != children:
                    children[:] = ordered
                    pdb._mark_modified()
            pdb.save(refresh_smart_playlists=False)
            for addr in session.tracks.data():
                obj = tracks[addr].obj
                put(addr, sync.OFF_MHII_LINK, 4, obj.mhii_link)
                struct(addr).id = obj.track_id
                tracks[addr].snap = values(addr)
        except Exception as e:
            return error(err, f"{type(e).__name__}: {e}")
        return 1

    lib = SimpleNamespace(**{k: v for k, v in locals().items() if k.startswith("itdb_")})
    return lib, SimpleNamespace(g_strdup=strdup)
