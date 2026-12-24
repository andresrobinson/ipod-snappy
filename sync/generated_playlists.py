"""Deterministic sync-time playlist selection; never edits track metadata."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import calendar
import hashlib
import json
from pathlib import Path

STATE_REL = 'iPod_Control/Snappy/generated_playlists.json'


def stamp(value):
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp())


def number(value):
    if type(value) is not int or value < 0:
        raise ValueError('Playlist history counts must be nonnegative integers')
    return value


def rank_hash(day, key):
    return hashlib.sha256((day + '\0' + key).encode()).hexdigest()


def load_state(mount):
    path = Path(mount) / STATE_REL
    if path.with_suffix('.pending.json').exists():
        raise ValueError('Interrupted generated-playlist transaction; restore its pre-write backup before retrying')
    if not path.exists():
        return {'schema_version': 1, 'owned': {}, 'history': {}}
    doc = json.loads(path.read_text())
    if doc.get('schema_version') != 1 or not isinstance(doc.get('owned'), dict) or not isinstance(doc.get('history'), dict):
        raise ValueError('Invalid generated-playlist state')
    return doc


def prepare_history(rows, state, now):
    """Carry dated device increments after pending Play Counts has been consumed.

    device_total excludes the separately applied manifest lifetime baseline. On the
    first run only libgpod recent_playcount is attributable to this sync interval.
    """
    result = {}
    cutoff = now - 30 * 86400
    for row in rows:
        key = row.get('history_key',row['key'])
        prior = state.get('history', {}).get(key, {})
        total = row.get('device_total', 0)
        delta = max(0, total - prior['total']) if 'total' in prior else row.get('recent_playcount', 0)
        events = [list(e) for e in prior.get('events', []) if cutoff <= e[0] <= now]
        played = row.get('device_last', 0)
        if delta and cutoff <= played <= now:
            events.append([played, delta])
        row['recent_device'] = sum(e[1] for e in events)
        result[key] = {'total': total, 'events': events}
    return result


def spread(rows, limit, order):
    artists = defaultdict(list)
    for row in sorted(rows, key=order):
        artists[row.get('artist', '').casefold()].append(row)
    groups = sorted(artists.values(), key=lambda g: order(g[0]))
    result = []
    while groups and len(result) < limit:
        for group in groups:
            if group and len(result) < limit:
                result.append(group.pop(0))
        groups = [g for g in groups if g]
    return result


def clusters(rows):
    """Six deterministic artist-level clusters using genre and listening profiles.

    Co-listening is approximated by cosine similarity of annual play profiles;
    no listening session log exists in the manifest. Artists stay together.
    Farthest-first seeds and fixed iterations avoid random/hash-order drift.
    """
    import math
    artists = defaultdict(list)
    for row in rows:
        artists[row.get('artist', '').casefold()].append(row)
    vectors = {}
    for artist, tracks in sorted(artists.items()):
        v = Counter()
        for row in sorted(tracks, key=lambda r:r['key']):
            v['genre:' + (row.get('genre') or 'Unknown').casefold()] += 3
            for year, plays in row.get('plays_by_year', {}).items():
                v['year:' + str(year)] += math.log1p(number(plays))
            v['plays:' + str(min(5, int(math.log2(1 + row['total']))))] += .3
        length = math.sqrt(sum(n*n for n in v.values()))
        vectors[artist] = {k: n / length for k, n in v.items()}
    def distance(a, b):
        return 1 - sum(v * b.get(k, 0) for k, v in a.items())
    if not vectors:
        return [[] for _ in range(6)]
    seeds = [min(vectors)]
    while len(seeds) < min(6, len(vectors)):
        seeds.append(min((a for a in vectors if a not in seeds),
                         key=lambda a: (-min(distance(vectors[a], vectors[b]) for b in seeds), a)))
    centers = [vectors[a] for a in seeds]
    for _ in range(8):
        groups = [[] for _ in centers]
        for artist, v in vectors.items():
            i = min(range(len(centers)), key=lambda i: (distance(v, centers[i]), i))
            groups[i].append(artist)
        for i, group in enumerate(groups):
            if group:
                v = Counter()
                for a in group:
                    v.update(vectors[a])
                length = math.sqrt(sum(n*n for n in v.values()))
                centers[i] = {k: n/length for k, n in v.items()}
    result = [[t for a in group for t in artists[a]] for group in groups]
    result += [[] for _ in range(6-len(result))]
    # Sparse outlier seeds can otherwise leave a mix far below 50 songs.
    # Merge a small cluster into its nearest neighbour, then split the largest
    # along the strongest listening-profile axis. Selection still stays local.
    target = min(50, len(rows)//6)
    for _ in range(6):
        small = min(range(6), key=lambda i: (len(result[i]), i))
        if len(result[small]) >= target:
            break
        def affinity(left, right):
            if not left or not right:
                return 1
            a = vectors[left[0].get('artist','').casefold()]
            b = vectors[right[0].get('artist','').casefold()]
            return distance(a,b)
        neighbour = min((i for i in range(6) if i!=small and result[i]),
                        key=lambda i: (affinity(result[small],result[i]),i))
        result[neighbour] += result[small]
        result[small] = []
        largest = max(range(6),key=lambda i: (len(result[i]),-i))
        group = result[largest]
        first = min(r.get('artist','').casefold() for r in group)
        second = min({r.get('artist','').casefold() for r in group},
                     key=lambda a: (-distance(vectors[first],vectors[a]),a))
        group.sort(key=lambda r: (distance(vectors[r.get('artist','').casefold()],vectors[first])-
                                  distance(vectors[r.get('artist','').casefold()],vectors[second]),
                                  r.get('artist','').casefold(),r['key']))
        midpoint = len(group)//2
        result[largest], result[small] = group[:midpoint], group[midpoint:]
    return result


def mix_names(groups):
    """Name whole clusters, independent of daily selection and input ordering.

    Strongest owners claim shared dominant genres first. Other clusters use
    their next most distinctive genre (cluster share of library genre tracks).
    Soundtrack is the manifest's video-game soundtrack category.
    """
    counts = [Counter((r.get('genre') or 'Unknown').strip().casefold() or 'unknown'
                      for r in group) for group in groups]
    totals = sum(counts, Counter())
    aliases = {'soundtrack': 'Video Game', 'shoegaze/dream pop': 'Dream Pop',
               'r&b/soul': 'R&B/Soul'}
    def label(genre):
        return aliases.get(genre, genre.title())[:14].rstrip()
    signatures = [tuple(sorted(r['key'] for r in group)) for group in groups]
    order = sorted(range(len(groups)), key=lambda i: (
        -max(counts[i].values(), default=0), signatures[i]))
    names, used = [None] * len(groups), set()
    for i in order:
        ranked = sorted(counts[i], key=lambda genre: (-counts[i][genre], genre))
        dominant = ranked[:1]
        alternatives = sorted(ranked[1:], key=lambda genre: (
            -counts[i][genre] / totals[genre], -counts[i][genre], genre))
        candidates = [label(genre) + ' Mix' for genre in dominant + alternatives]
        name = next((n for n in candidates if n.casefold() not in used), None)
        if name is None:
            base = label(ranked[0]) if ranked else 'Discovery'
            name = base + ' Mix'
            suffix = 2
            while name.casefold() in used:
                tail = f' Mix {suffix}'
                name = base[:18-len(tail)].rstrip() + tail
                suffix += 1
        names[i] = name
        used.add(name.casefold())
    return names


def build(rows, day):
    day = date.fromisoformat(day)
    now = int(datetime.combine(day, datetime.max.time(), timezone.utc).timestamp())
    month = day.month - 6
    year = day.year
    if month <= 0:
        year, month = year - 1, month + 12
    six_months = stamp(f'{year:04d}-{month:02d}-{min(day.day, calendar.monthrange(year, month)[1]):02d}T00:00:00Z')
    notes, plans = [], []
    stable = lambda r: r['key']
    rotate = lambda r: (rank_hash(day.isoformat(), r['key']), r['key'])
    def add(name, selected, parent=None):
        plans.append({'name': name, 'parent': parent, 'tracks': [r['key'] for r in selected]})
    def recent(r):
        return number(r.get('plays_last_30d', 0)) + r.get('recent_device', 0)
    add('On Repeat', sorted((r for r in rows if recent(r)>0), key=lambda r: (-recent(r), stable(r)))[:30])
    add('Repeat Rewind', sorted((r for r in rows if r['total']>0 and 0<r['last']<six_months), key=lambda r: (-r['total'], stable(r)))[:30])
    history = any('plays_by_year' in r for r in rows)
    if history:
        years = [int(y) for r in rows for y, n in r.get('plays_by_year', {}).items() if number(n)>0 and int(y)<=day.year]
        if years:
            for y in range(day.year, min(years)-1, -1):
                score = lambda r: number(r.get('plays_by_year', {}).get(str(y), 0))
                if sum(score(r) for r in rows) < 100:
                    continue
                add(f'Top Songs {y}', sorted((r for r in rows if score(r)>0), key=lambda r: (-score(r), stable(r)))[:100], 'Top Songs')
        def old(r):
            return sum(number(n) for y,n in r.get('plays_by_year', {}).items() if int(y)<=day.year-5)
        def since(r):
            device_since = r.get('device_total',0) if r.get('device_last',0)>=stamp(f'{day.year-4}-01-01T00:00:00Z') else 0
            return sum(number(n) for y,n in r.get('plays_by_year', {}).items() if int(y)>day.year-5) + max(device_since,r.get('recent_device',0))
        add('Time Capsule', sorted((r for r in rows if old(r)>=5 and since(r)<=max(1,old(r)//10)), key=lambda r: (-old(r), since(r), stable(r)))[:50])
    else:
        notes.append('Top Songs folder and Time Capsule skipped: plays_by_year absent (no annual history inferred).')
    groups = clusters(rows)
    for name, group in zip(mix_names(groups), groups):
        loved = [r for r in group if r.get('liked') or r['total']>=5]
        discovery = [r for r in group if r not in loved]
        selected = spread(loved, 30, rotate) + spread(discovery, 20, rotate)
        used = {r['key'] for r in selected}
        selected += spread([r for r in group if r['key'] not in used], 50-len(selected), rotate)
        add(name, selected, 'Daily Mixes')
    add('Deep Cuts', spread([r for r in rows if r['total']<=1], 100, rotate))
    return plans, notes


def binary_playlists(data):
    """Walk bounded MHSD/MHLP records, never scan arbitrary string payloads."""
    import struct
    u32 = lambda p: struct.unpack_from('<I', data, p)[0]
    if data[:4] != b'mhbd' or u32(8) != len(data):
        raise ValueError('Invalid iTunesDB extent')
    pos = u32(4)
    while pos < len(data):
        if data[pos:pos+4] != b'mhsd':
            raise ValueError('Invalid MHSD')
        header, length, kind = u32(pos+4), u32(pos+8), u32(pos+12)
        end = pos + length
        if length < header or end > len(data):
            raise ValueError('Invalid MHSD extent')
        if kind in (2, 3, 5):
            p = pos + header
            if data[p:p+4] != b'mhlp':
                raise ValueError('Missing MHLP')
            count, p = u32(p+8), p + u32(p+4)
            for _ in range(count):
                if data[p:p+4] != b'mhyp' or u32(p+4)<56 or p+u32(p+8)>end:
                    raise ValueError('Invalid MHYP extent')
                yield kind, p, struct.unpack_from('<Q', data, p+28)[0]
                p += u32(p+8)
        pos = end


def folder_fields(data):
    import struct
    return {(kind,pid): (struct.unpack_from('<H',data,pos+42)[0], struct.unpack_from('<Q',data,pos+48)[0])
            for kind,pos,pid in binary_playlists(data)}


def patch_folders(mount, fields, profile):
    """Restore libgpod-omitted parents and set generated folder flags, then sign.

    MHYP +0x2a bit 0x100 is folder, +0x30 is parent persistent ID.
    libgpod retains +0x2a as podcastflag but zero-fills +0x30.
    """
    import struct
    import hash58
    path = Path(mount) / 'iPod_Control/iTunes/iTunesDB'
    data = bytearray(path.read_bytes())
    for kind,pos,pid in binary_playlists(data):
        value = fields.get((kind,pid))
        if value is not None:
            struct.pack_into('<H',data,pos+42,value[0])
            struct.pack_into('<Q',data,pos+48,value[1])
    if profile == 'classic':
        data = hash58.sign(data, hash58.firewire_id(mount))
    # Same-directory atomic replacement, including fsync of file and directory.
    import os, tempfile
    fd, tmp = tempfile.mkstemp(prefix='iTunesDB.playlists.', dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp,path)
        if os.name != "nt":  # Windows cannot open a directory to flush it
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    actual = folder_fields(path.read_bytes())
    for key, value in fields.items():
        if key in actual and actual[key] != value:
            raise ValueError('Playlist folder verification failed')


def playlist_id(ptr):
    import ctypes
    return ctypes.c_uint64.from_address(ptr+48).value


def playlists(lib, db, ignored=()):
    """Persistent playlist identity and ordered persistent track identity, incl empty lists."""
    import ctypes
    import sync_ipod as s
    result = {}
    for i in range(lib.itdb_playlists_number(db)):
        ptr = lib.itdb_playlist_by_nr(db,i)
        pid = playlist_id(ptr)
        if pid in ignored or lib.itdb_playlist_is_mpl(ptr):
            continue
        p = ctypes.cast(ptr,ctypes.POINTER(s.Itdb_Playlist)).contents
        members, cur = [], p.members
        while cur:
            t = cur.contents.data
            members.append(ctypes.c_uint64.from_address(t+s.OFF_DBID).value or s.cstr(ctypes.cast(t,ctypes.POINTER(s.Itdb_Track)).contents.ipod_path))
            cur = cur.contents.next
        result[pid] = (s.cstr(p.name), p.type, p.flag1, p.flag2, p.flag3,
                       ctypes.c_int.from_address(ptr+32).value, ctypes.c_uint32.from_address(ptr+56).value,
                       ctypes.c_uint32.from_address(ptr+60).value, tuple(members))
    return result


def sync_generated(lib, db, mount, profile, items, find_ptr, before, applied, day, dry_run,
                   excluded=(), available_new=None, sync_time=None):
    import ctypes
    import sync_ipod as s
    import playcounts
    state = load_state(mount)
    rows, pointers, seen = [], {}, set()
    before_by_dbid = {r['dbid']:r for r in before.values() if r['dbid']}
    # Manifest membership restricted to tracks present after this sync's add/prune.
    for item in items:
        ptr = find_ptr(item)
        if ptr in excluded:
            continue
        if not ptr:
            if dry_run and (available_new is None or s.nfc(item['cache_rel']) in available_new):
                key = playcounts.identity(item)
                rows.append(dict(item,key=key,total=item.get('play_count',0),last=stamp(item.get('last_played')),
                                 device_total=0,device_last=0,recent_playcount=0))
                pointers[key] = None
            continue
        if ptr in seen:
            continue
        seen.add(ptr)
        t = ctypes.cast(ptr,ctypes.POINTER(s.Itdb_Track)).contents
        dbid = ctypes.c_uint64.from_address(ptr+s.OFF_DBID).value
        key = playcounts.identity(item, dbid)
        old = before_by_dbid.get(dbid)
        source_count = applied.get(key,0)
        device_total = max(0,old['playcount']-source_count) if old else 0
        # Dry runs have not applied the history merge. Live runs already have.
        total, last = playcounts.merged(int(t.playcount),int(t.time_played),source_count,item) if dry_run else (int(t.playcount),int(t.time_played))
        selection_key = playcounts.identity(item)
        row = dict(item,key=selection_key,history_key=key,total=total,last=last,liked=bool(item.get('liked') or t.rating==100),device_total=device_total,
                   device_last=old['time_played'] if old else 0,
                   recent_playcount=int(t.recent_playcount))
        rows.append(row)
        pointers[selection_key] = ptr
    # Retained device-only library tracks can participate too.
    cur = ctypes.POINTER(s.GList).from_address(db)
    while cur:
        ptr = cur.contents.data
        if ptr not in seen and ptr not in excluded:
            t = ctypes.cast(ptr,ctypes.POINTER(s.Itdb_Track)).contents
            dbid = ctypes.c_uint64.from_address(ptr+s.OFF_DBID).value
            key = playcounts.identity({}, dbid)
            rows.append(dict(key=key,artist=s.cstr(t.artist),title=s.cstr(t.title),genre=s.cstr(t.genre),
                             total=int(t.playcount),last=int(t.time_played),liked=t.rating==100,
                             device_total=max(0,int(t.playcount)-applied.get(key,0)),
                             device_last=int(t.time_played),recent_playcount=int(t.recent_playcount)))
            pointers[key] = ptr
        cur = cur.contents.next
    now = int(datetime.combine(date.fromisoformat(day),datetime.max.time(),timezone.utc).timestamp())
    history = prepare_history(rows,state,now if sync_time is None else sync_time)
    plans, notes = build(rows,day)
    folder_support = profile == 'classic'
    fields = folder_fields((Path(mount)/'iPod_Control/iTunes/iTunesDB').read_bytes())
    by_pid = {playlist_id(lib.itdb_playlist_by_nr(db,i)):lib.itdb_playlist_by_nr(db,i) for i in range(lib.itdb_playlists_number(db))}
    owned = {int(pid):name for pid,name in state['owned'].items()}
    for pid,name in owned.items():
        if pid in by_pid:
            p = ctypes.cast(by_pid[pid],ctypes.POINTER(s.Itdb_Playlist)).contents
            if s.cstr(p.name)!=name or lib.itdb_playlist_is_mpl(by_pid[pid]) or ctypes.c_int.from_address(by_pid[pid]+32).value:
                raise ValueError('Generated playlist ownership conflict; refusing modification')
    if folder_support:
        folders = sorted({p['parent'] for p in plans if p['parent']})
        plans = [{'name':n,'parent':None,'tracks':[],'folder':True} for n in folders]+plans
    else:
        for p in plans:
            if p['parent'] == 'Daily Mixes':
                base, _, suffix = p['name'].rpartition(' Mix')
                p['name'] = 'Mix: ' + base + suffix
            p['parent'] = None
    next_owned, ids, expected = {}, {}, {}
    rows_by_key = {r['key']:r for r in rows}
    changed = 0
    wanted_names = {p['name'] for p in plans}
    for pid,name in owned.items():
        if name not in wanted_names and pid in by_pid:
            changed += 1
            if not dry_run:
                lib.itdb_playlist_remove(by_pid[pid])
            for kind in (2,3,5):
                fields.pop((kind,pid),None)
    for plan in plans:
        name = plan['name']
        pid = next((pid for pid,n in owned.items() if n==name and pid in by_pid),None)
        ptr = by_pid.get(pid)
        created = ptr is None
        if ptr is None and not dry_run:
            ptr = lib.itdb_playlist_new(name.encode(),0)
            lib.itdb_playlist_add(db,ptr,-1)
            pid = playlist_id(ptr)
            by_pid[pid] = ptr
        ids[name] = pid
        selected = [pointers[k] for k in plan['tracks']]
        existing, c = [], ctypes.cast(ptr,ctypes.POINTER(s.Itdb_Playlist)).contents.members if ptr else None
        while c:
            existing.append(c.contents.data)
            c = c.contents.next
        desired_flag = 0x100 if plan.get('folder') else 0
        desired_parent = ids.get(plan['parent'],0) if plan['parent'] else 0
        differs = created or selected!=existing or fields.get((2,pid),(0,0))!=(desired_flag,desired_parent)
        changed += bool(differs)
        if differs and not dry_run:
            for member in existing:
                lib.itdb_playlist_remove_track(ptr,member)
            for member in selected:
                lib.itdb_playlist_add_track(ptr,member,-1)
        if pid is not None:
            next_owned[str(pid)] = name
            expected[pid] = tuple(ctypes.c_uint64.from_address(p+s.OFF_DBID).value for p in selected if p)
            for kind in (2,3):
                fields[(kind,pid)] = (desired_flag,desired_parent or 0)
        preview = [rows_by_key[k].get('artist','')+' — '+rows_by_key[k].get('title','') for k in plan['tracks'][:5]]
        label = (plan['parent']+' / ' if plan['parent'] else '') + name
        print(f"Generated playlist '{label}': count={len(selected)} {'CHANGE' if differs else 'unchanged'}; first 5: {json.dumps(preview,ensure_ascii=False)}",flush=True)
    if not folder_support:
        mix_ids = [ids[p['name']] for p in plans if p['name'].startswith('Mix: ')]
        mix_ids = [pid for pid in mix_ids if pid is not None]
        current = [playlist_id(lib.itdb_playlist_by_nr(db,i))
                   for i in range(lib.itdb_playlists_number(db))]
        desired = [pid for pid in current if pid not in mix_ids] + mix_ids
        # Flat profiles: keep 'Top Songs YYYY' contiguous, newest year first, at the
        # position of the first one (a new year would otherwise land at the DB tail,
        # and the firmware's Top Songs list follows DB order).
        top = sorted(((int(p['name'][len('Top Songs '):]), ids[p['name']]) for p in plans
                      if p['name'].startswith('Top Songs ') and p['name'][len('Top Songs '):].isdigit()
                      and ids.get(p['name']) is not None), reverse=True)
        top_ids = [pid for _, pid in top if pid in desired]
        if top_ids:
            at = min(desired.index(pid) for pid in top_ids if pid in desired)
            rest = [pid for pid in desired if pid not in top_ids]
            desired = rest[:at] + top_ids + rest[at:]
        if desired != current:
            changed += 1
            if not dry_run:
                lib.itdb_playlist_move.argtypes = [ctypes.c_void_p, ctypes.c_int32]
                lib.itdb_playlist_move.restype = None
                for pos, pid in enumerate(desired):
                    if current[pos] != pid:
                        lib.itdb_playlist_move(by_pid[pid], pos)
                        current.remove(pid)
                        current.insert(pos, pid)
                assert current == desired
    for note in notes:
        print('Generated playlists: '+note,flush=True)
    print(f'Generated playlists: changes={changed}; folders={folder_support}; date={day}',flush=True)
    return {'schema_version':1,'owned':next_owned,'history':history}, fields, expected


def user_metadata(data, ignored=()):
    """Retain smart definitions, folder topology and playlist header attributes."""
    import struct
    result = {}
    for kind,pos,pid in binary_playlists(data):
        if pid in ignored:
            continue
        header, size, count = struct.unpack_from('<III',data,pos+4)
        # count is MHOD count. All playlist MHODs precede member records.
        p, smart = pos+header, []
        for _ in range(count):
            if data[p:p+4] != b'mhod':
                raise ValueError('Invalid playlist MHOD')
            length, typ = struct.unpack_from('<II',data,p+8)
            if length<24 or p+length>pos+size:
                raise ValueError('Invalid playlist MHOD extent')
            if typ in (50,51):
                smart.append(bytes(data[p:p+length]))
            p += length
        result[kind,pid] = (bytes(data[pos+20:pos+24]), bytes(data[pos+40:pos+56]),tuple(smart))
    return result
