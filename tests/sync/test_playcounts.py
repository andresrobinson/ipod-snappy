import ctypes
import json
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

import playcounts as plays
import sync_ipod as sync


class MergeTests(unittest.TestCase):
    def test_device_plays_additive_idempotent_corrections(self):
        self.assertEqual(plays.merged(7, 0, 0, {'play_count': 10}), (17, 0))
        self.assertEqual(plays.merged(17, 0, 10, {'play_count': 10}), (17, 0))
        self.assertEqual(plays.merged(19, 0, 10, {'play_count': 14}), (23, 0))
        self.assertEqual(plays.merged(23, 0, 14, {'play_count': 2}), (11, 0))
        self.assertEqual(plays.merged(11, 0, 2, {'play_count': 0}), (9, 0))
        self.assertEqual(plays.merged(1, 0, 10, {'play_count': 0}), (0, 0))

    def test_new_track_null_old_schema_and_times(self):
        self.assertEqual(plays.merged(0, 0, 0, {'play_count': 5}), (5, 0))
        self.assertEqual(plays.merged(8, 100, 5, {}), (8, 100))
        self.assertEqual(plays.merged(1, 100, 5, {'last_played': None}), (1, 100))
        self.assertEqual(plays.merged(8, 100, 5, {'play_count': 5, 'last_played': None}), (8, 100))
        self.assertEqual(plays.merged(8, 100, 5, {'play_count': 5, 'last_played': '1970-01-01T00:03:20Z'}), (8, 200))
        self.assertEqual(plays.merged(8, 300, 5, {'play_count': 5, 'last_played': '1970-01-01T00:03:20+00:00'}), (8, 300))

    def test_validation_and_guard(self):
        for count in (-1, True, '3', 1.5, 0x100000000):
            with self.assertRaises(ValueError):
                plays.merged(0, 0, 0, {'play_count': count})
        with self.assertRaises(ValueError):
            plays.merged(0, 0, 0, {'last_played': '2026-01-01T00:00:00'})
        self.assertIsNotNone(plays.guard(0, None))
        self.assertIsNone(plays.guard(0, 0))
        self.assertIsNone(plays.guard(12, 12))
        self.assertIsNotNone(plays.guard(12, None))
        self.assertIsNotNone(plays.guard(12, 11))
        self.assertIsNotNone(plays.guard(0, 1))

    def test_state_stable_identity_atomic_host_backup_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / 'fixture'
            (mount / 'iPod_Control/Device').mkdir(parents=True)
            (mount / 'iPod_Control/Device/SysInfo').write_text('SerialNumber: fixture-006')
            (mount / 'iPod_Control/iTunes').mkdir()
            (mount / 'iPod_Control/iTunes/iTunesDB').write_bytes(b'fixture')
            device, host = plays.state_paths(mount, Path(td) / 'host')
            self.assertEqual(plays.load_state(device, host), {})
            item = {'master_rel': 'artist/album/track.flac', 'id': 1}
            key = plays.identity(item)
            self.assertEqual(key, plays.identity(dict(item, id=9000)))
            self.assertEqual(plays.identity(item, 42), plays.identity({'master_rel': 'renamed'}, 42))
            first = {'schema_version': 1, 'applied': {key: 10}}
            plays.atomic_json(device, first)
            plays.atomic_json(host, first)
            self.assertEqual(plays.load_state(device, host), {key: 10})
            backup = sync.backup_itunes_dir(str(mount), str(Path(td) / 'backups'), host)
            second = {'schema_version': 1, 'applied': {}}
            plays.atomic_json(device, second)  # Removed tracks are omitted.
            with self.assertRaises(ValueError):
                plays.load_state(device, host)
            plays.atomic_json(host, second)
            sync.restore_itunes_backup(str(mount), backup)
            self.assertEqual(plays.load_state(device, host), {key: 10})
            device.unlink()
            self.assertEqual(plays.load_state(device, host), {key: 10})
            host.unlink()
            backup = sync.backup_itunes_dir(str(mount), str(Path(td) / 'backups'), host)
            plays.atomic_json(device, first)
            plays.atomic_json(host, first)
            sync.restore_itunes_backup(str(mount), backup)
            self.assertFalse(device.exists())
            self.assertFalse(host.exists())

    def test_audit_allows_only_exact_identity_values_and_still_checks_likes(self):
        row = dict(dbid=42, id=1, ipod_path=':fixture', artist='', album='', title='',
                   playcount=3, time_played=0, rating=100, liked=True, playlists=())
        before = {1: row}
        after = {99: dict(row, id=99, playcount=13, time_played=200)}
        expected = {42: (13, 200)}
        self.assertEqual(sync.verify_preservation_audit(before, after, strict_all=True, expected_plays=expected), [])
        after[99]['rating'] = 0
        self.assertTrue(any('rating/Like' in e for e in sync.verify_preservation_audit(before, after, strict_all=True, expected_plays=expected)))
        after[99] = dict(row, id=99, playcount=14, time_played=201)
        errors = sync.verify_preservation_audit(before, after, strict_all=True, expected_plays=expected)
        self.assertTrue(any('playcount changed' in e for e in errors))
        self.assertTrue(any('time_played changed' in e for e in errors))
        self.assertTrue(sync.verify_preservation_audit(before, after, strict_all=True))

    def test_new_tracks_prune_readd_and_old_manifest(self):
        import argparse
        import contextlib
        import io
        from test_date_added import _mtrack
        with tempfile.TemporaryDirectory() as td:
            mount = Path(td) / 'fixture'
            mount.mkdir()
            lib, _ = sync.load_libgpod()
            err = ctypes.POINTER(sync.GError)()
            self.assertTrue(lib.itdb_init_ipod(str(mount).encode(), b'MA448', b'Fixture', ctypes.byref(err)))
            (mount / 'iPod_Control/Device/SysInfo').write_text('FirewireGuid: 0x0000000000000006\nModelNumStr: MA448\n')
            cache = Path(td) / 'cache'
            items = []
            for index, count in enumerate((5, 7)):
                rel = f'Fixture/Album/{index}.m4a'
                path = cache / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'FAKE' * 100)
                item = _mtrack(artist='Fixture', album='Album', title=f'Track {index}', rel=rel)
                item.update(play_count=count, last_played=None)
                items.append(item)
            manifest = Path(td) / 'manifest.json'
            manifest.write_text(json.dumps({'schema_version': 2, 'tracks': items}))
            args = argparse.Namespace(mount=str(mount), device='video', manifest=str(manifest),
                cache_dir=str(cache), backup_dir=str(Path(td) / 'backup'), dry_run=False,
                artwork=False, no_soundcheck=False, no_genre_update=False, prune=False,
                remove_loved_playlist=False, playcount_state_dir=str(Path(td) / 'host'),
                expect_playcount_tracks=2, likes_inbox='')
            with contextlib.redirect_stdout(io.StringIO()):
                sync.sync_ipod(args)
            device, host = plays.state_paths(mount, Path(td) / 'host')
            self.assertEqual(sorted(plays.load_state(device, host).values()), [5, 7])
            manifest.write_text(json.dumps({'schema_version': 2, 'tracks': items[1:]}))
            args.prune = True
            args.expect_prune = 1
            args.expect_prune_albumartist = 'Fixture'
            args.expect_playcount_tracks = 0
            with contextlib.redirect_stdout(io.StringIO()):
                sync.sync_ipod(args)
            self.assertEqual(list(plays.load_state(device, host).values()), [7])
            old_item = {k: v for k, v in items[1].items() if k not in ('play_count', 'last_played')}
            manifest.write_text(json.dumps({'schema_version': 2, 'tracks': [old_item]}))
            args.prune = False
            old_state = device.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                sync.sync_ipod(args)
            self.assertEqual(device.read_bytes(), old_state)
            manifest.write_text(json.dumps({'schema_version': 2, 'tracks': items}))
            args.expect_playcount_tracks = 1
            with contextlib.redirect_stdout(io.StringIO()):
                sync.sync_ipod(args)
            self.assertEqual(sorted(plays.load_state(device, host).values()), [5, 7])
