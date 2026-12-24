"""Idempotent manifest play history layered over device-only plays."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import hashlib
import re
import plistlib

STATE_REL = 'iPod_Control/Snappy/play_counts.json'


def identity(item, dbid=0):
    if dbid:
        return f"dbid:{dbid:016x}"
    for field in ('master_rel', 'cache_rel', 'audio_id'):
        if item.get(field):
            return field + ':' + item[field]
    raise ValueError('Play history requires a stable manifest identity')


def merged(count, played, applied, item):
    if 'play_count' not in item and 'last_played' not in item:
        return count, played
    source = item.get('play_count', applied)
    if type(source) is not int or source < 0:
        raise ValueError('play_count must be a nonnegative integer')
    stamp = item.get('last_played')
    if stamp is not None:
        date = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if date.tzinfo is None or date.utcoffset().total_seconds() != 0:
            raise ValueError('last_played must be ISO-8601 UTC')
        played = max(played, int(date.timestamp()))
    result = max(0, count - applied) + source if "play_count" in item else count
    if result > 0xffffffff:
        raise ValueError('Merged play count exceeds libgpod uint32')
    return result, played


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(payload, out, sort_keys=True, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        if os.name != "nt":  # Windows cannot open a directory to flush it
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def state_paths(mount, host_dir):
    # SysInfo is hardware identity, independent of mount name and DB track IDs.
    info = Path(mount) / 'iPod_Control/Device/SysInfo'
    extended = info.with_name('SysInfoExtended')
    hardware = None
    if info.exists():
        text = info.read_text()
        for field in ('FirewireGuid', 'SerialNumber'):
            match = re.search(r'^' + field + r':\s*(\S+)', text, re.MULTILINE | re.IGNORECASE)
            if match:
                hardware = field.lower() + ':' + match[1].lower()
                break
    if hardware is None and extended.exists():
        raw = extended.read_bytes()
        try:
            properties = plistlib.loads(raw)
        except Exception:
            # Classic 7G firmware writes a malformed plist (<key> inside <array>),
            # so fall back to reading the top-level string values directly.
            text = raw.decode('utf-8', 'replace')
            properties = {}
            for field in ('FireWireGUID', 'SerialNumber'):
                match = re.search(r'<key>' + field + r'</key>\s*<string>([^<]+)</string>', text)
                if match:
                    properties[field] = match[1].strip()
        for field in ('FireWireGUID', 'SerialNumber'):
            if properties.get(field):
                hardware = field.lower() + ':' + str(properties[field]).lower()
                break
    if hardware is None:
        raise ValueError('A hardware FireWire GUID or serial is required for per-device play history')
    device = hashlib.sha256(hardware.encode()).hexdigest()
    return Path(mount) / STATE_REL, Path(host_dir) / (device + '.json')


def load_state(device, host):
    for path in (device, host):
        if path.with_suffix(".pending.json").exists():
            raise ValueError("Interrupted play history transaction; restore its pre-write backup before retrying")
    states = []
    for path in (device, host):
        if path.exists():
            doc = json.loads(path.read_text())
            if doc.get('schema_version') != 1 or not isinstance(doc.get('applied'), dict):
                raise ValueError('Invalid play-count state')
            if any(type(v) is not int or v < 0 for v in doc['applied'].values()):
                raise ValueError('Invalid applied count')
            states.append(doc)
    if len(states) == 2 and states[0] != states[1]:
        raise ValueError('Device and host play-count states disagree; restore the matching backup')
    return states[0]['applied'] if states else {}


def guard(changed, expected):
    if expected is None:
        return f'Refusing play history write: pass --expect-playcount-tracks {changed}'
    if expected is not None and expected != changed:
        return f'Play history guard: expected {expected}, computed {changed}'
    return None
