"""Durable per-device Likes direction, independent of the current manifest."""
from pathlib import Path
import json
import liked
import playcounts

DEFAULT_DIR = 'local/likes-baseline'


def _dir(directory):
    # Resolved at call time so tests can redirect DEFAULT_DIR away from real device state.
    return DEFAULT_DIR if directory is None else directory


def host_path(mount, directory=None):
    return playcounts.state_paths(mount, _dir(directory))[1]


def load(mount, directory=None, explicit=''):
    device = Path(mount) / 'iPod_Control/Snappy/liked.tsv'
    # Legacy/synthetic devices without hardware identity can still read their TSV.
    try:
        host = host_path(mount, directory)
    except ValueError:
        host = None
    if host is not None and host.with_suffix('.pending.json').exists():
        raise ValueError('Interrupted Likes transaction; restore its pre-write backup before retrying')
    device_rows = liked._parse(device.read_bytes()) if device.exists() else None
    host_rows = None
    if host is not None and host.exists():
        doc = json.loads(host.read_text())
        if doc.get('schema_version') != 1 or not isinstance(doc.get('liked_tsv'), str):
            raise ValueError('Invalid host Likes baseline')
        host_rows = liked._parse(doc['liked_tsv'].encode())
    if device_rows is not None and host_rows is not None:
        if set(device_rows) != set(host_rows):
            raise ValueError('Device and host Likes baselines disagree; restore the matching backup')
    if device_rows is not None:
        return device_rows, 'device', host
    if host_rows is not None:
        return host_rows, 'host', host
    if explicit:
        return liked._parse(Path(explicit).read_bytes()), 'explicit bootstrap', host
    return None, 'NONE: preserving all differences as conflicts (direction unknown)', host


def action(base, host, rating):
    """Return a rating change only when direction is established."""
    device = rating == 100
    if base is None:
        return 'conflict' if host != device else 'unchanged'
    if device != base:
        return 'device-add' if device else 'device-unlike'
    if host != base:
        return 'host-add' if host else 'host-unlike'
    return 'unchanged'


def guard(count, expected):
    if expected is not None and expected != count:
        return f'Host Likes guard: expected {expected}, computed {count}'
    if count and expected is None:
        return f'Refusing host Likes additions: pass --expect-host-like-additions {count}'
    return None


def save(host, rows):
    playcounts.atomic_json(host, {'schema_version': 1, 'liked_tsv': liked._render(rows).decode()})
