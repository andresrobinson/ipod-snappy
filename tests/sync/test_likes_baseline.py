"""Offline direction, state reconciliation, and real libgpod write coverage."""
import argparse
import contextlib
import ctypes
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import liked
import likes_baseline as baseline
import pull_likes
import sync_ipod as sync
from test_likes_inbox import _mtrack, _read_ratings_by_title


class BaselineTests(unittest.TestCase):
    def test_direction(self):
        for base, host, rating, expected in [
            (False, True, 0, 'host-add'), (None, True, 0, 'conflict'),
            (False, False, 100, 'device-add'), (True, True, 0, 'device-unlike'),
            (True, False, 100, 'host-unlike'), (True, False, 80, 'device-unlike')]:
            self.assertEqual(baseline.action(base, host, rating), expected)

    def test_sources_and_disagreement(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            device = root / 'iPod_Control/Snappy/liked.tsv'
            info = root / 'iPod_Control/Device/SysInfo'
            info.parent.mkdir(parents=True)
            info.write_text('SerialNumber: baseline-test\n')
            host = baseline.host_path(root, root / 'host')
            bootstrap = root / 'bootstrap.tsv'
            bootstrap.write_bytes(liked._render([]))
            self.assertIsNone(baseline.load(root, root / 'host')[0])
            self.assertEqual(baseline.load(root, root / 'host', bootstrap)[1], 'explicit bootstrap')
            baseline.save(host, [])
            self.assertEqual(baseline.load(root, root / 'host', bootstrap)[1], 'host')
            device.parent.mkdir(parents=True)
            device.write_bytes(liked._render([]))
            self.assertEqual(baseline.load(root, root / 'host')[1], 'device')
            baseline.save(host, [liked.Track('x', 'a', 'b', 1, 1, 't')])
            with self.assertRaisesRegex(ValueError, 'disagree'):
                baseline.load(root, root / 'host', bootstrap)

    def test_77_additions_and_device_edits_real_write(self):
        for use_baseline in (False, True):
            with self.subTest(baseline=use_baseline), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                mount = root / 'ipod'
                mount.mkdir()
                lib, glib = sync.load_libgpod()
                err = ctypes.POINTER(sync.GError)()
                self.assertTrue(lib.itdb_init_ipod(str(mount).encode(), b'MA448', b'Fixture', ctypes.byref(err)))
                (mount / 'iPod_Control/Device/SysInfo').write_text('SerialNumber: likes-integration\n')
                tracks = [_mtrack(f'Host {i}', i, liked_flag=True, audio_id=f'id{i}') for i in range(1, 78)]
                tracks += [_mtrack('Device add', 78, liked_flag=False, audio_id='id78'),
                           _mtrack('Device unlike', 79, liked_flag=True, audio_id='id79'),
                           _mtrack('Host unlike', 80, liked_flag=False, audio_id='id80')]
                manifest = root / 'manifest.json'
                manifest.write_text(json.dumps({'schema_version': 2, 'tracks': tracks, 'playlists': {}}))
                tsv = root / 'liked.tsv'
                rows = [pull_likes._track_from_manifest_item(t) for t in tracks if t['liked']]
                tsv.write_bytes(liked._render(rows))
                bootstrap = root / 'bootstrap.tsv'
                bootstrap.write_bytes(liked._render([pull_likes._track_from_manifest_item(t) for t in tracks[-2:]]))
                db = lib.itdb_parse(str(mount).encode(), ctypes.byref(err))
                try:
                    mpl = lib.itdb_playlist_mpl(db)
                    for i, item in enumerate(tracks, 1):
                        p = lib.itdb_track_new()
                        tr = ctypes.cast(p, ctypes.POINTER(sync.Itdb_Track)).contents
                        for field in ('artist', 'album', 'albumartist', 'title', 'genre'):
                            setattr(tr, field, glib.g_strdup(item[field].encode()))
                        tr.ipod_path = glib.g_strdup(f':iPod_Control:Music:F00:T{i}.m4a'.encode())
                        tr.cd_nr = 1
                        tr.track_nr = i
                        tr.rating = 100 if i in (78, 80) else 0
                        lib.itdb_track_add(db, p, -1)
                        lib.itdb_playlist_add_track(mpl, p, -1)
                    self.assertTrue(lib.itdb_write(db, ctypes.byref(err)))
                finally:
                    lib.itdb_free(db)
                args = argparse.Namespace(mount=str(mount), device='video', manifest=str(manifest),
                    cache_dir='', backup_dir=str(root/'backups'), liked_tsv=str(tsv),
                    likes_baseline=str(bootstrap) if use_baseline else '', likes_baseline_dir=str(root/'state'),
                    expect_host_like_additions=76 if use_baseline else 0, likes_inbox=str(root/'inbox'),
                    artwork=False, init_model='', ipod_name='Fixture', no_genre_update=True,
                    no_soundcheck=True, clear_device_only_likes=False, remove_loved_playlist=False,
                    dry_run=False, no_generated_playlists=True)
                before = (mount/'iPod_Control/iTunes/iTunesDB').read_bytes()
                if use_baseline:
                    with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, 'expected 76, computed 77'):
                        sync.sync_ipod(args)
                    self.assertEqual(before, (mount/'iPod_Control/iTunes/iTunesDB').read_bytes())
                    args.expect_host_like_additions = None
                    with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, 'expect-host-like-additions 77'):
                        sync.sync_ipod(args)
                    args.expect_host_like_additions = 77
                with contextlib.redirect_stdout(io.StringIO()):
                    sync.sync_ipod(args)
                ratings = _read_ratings_by_title(str(mount))
                self.assertEqual(sum(ratings[f'Host {i}'] == 100 for i in range(1,78)), 77 if use_baseline else 0)
                self.assertEqual(ratings['Device add'], 100)
                self.assertEqual(ratings['Device unlike'], 0)
                self.assertEqual(ratings['Host unlike'], 0 if use_baseline else 100)
                saved, source, host = baseline.load(mount, root/'state')
                self.assertEqual(set(saved), set(rows))
                self.assertTrue(host.exists())
                # A failed host update restores DB, device TSV, and prior host baseline.
                if use_baseline:
                    before = (mount/'iPod_Control/iTunes/iTunesDB').read_bytes()
                    saved_host = host.read_bytes()
                    args.expect_host_like_additions = 0
                    with patch.object(baseline, 'save', side_effect=OSError('host failure')):
                        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(OSError, 'host failure'):
                            sync.sync_ipod(args)
                    self.assertEqual(before, (mount/'iPod_Control/iTunes/iTunesDB').read_bytes())
                    self.assertEqual(saved_host, host.read_bytes())
