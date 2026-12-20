"""Host-only playlist rules and actual libgpod serialization regressions."""
import contextlib
import ctypes
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import generated_playlists as g
import hash58
import playcounts
import sync_ipod as s

DAY = '2026-12-10'
NOW = g.stamp(DAY+'T23:59:59Z')


def row(key, **kw):
    return dict(dict(key=key,artist='Artist '+key,title=key,genre='Indie',total=0,last=0,liked=False),**kw)


def lists(rows, day=DAY):
    plans, notes = g.build(rows,day)
    return {p['name']:p['tracks'] for p in plans}, notes


class SelectionTests(unittest.TestCase):
    def test_on_repeat_recent_manifest_plus_device_no_lifetime_fallback(self):
        r = [row('a',plays_last_30d=3,recent_device=7,total=200,last=1),
             row('b',total=9,last=NOW),row('c',plays_last_30d=0,total=999,last=NOW),
             row('d',total=999,last=NOW-31*86400)]
        self.assertEqual(lists(r)[0]['On Repeat'],['a'])

    def test_cutoff_ties_limits_and_order_independence(self):
        rows = [row(f'{i:03}',total=2,last=NOW-30*86400,plays_last_30d=2) for i in range(40)]
        a = lists(rows)[0]
        self.assertEqual(a['On Repeat'],[f'{i:03}' for i in range(30)])
        self.assertEqual(a,lists(list(reversed(rows)))[0])

    def test_rewind_six_calendar_months_any_source_no_unknown_playdate(self):
        r = [row('old',total=10,last=g.stamp('2026-06-09T23:59:59Z')),
             row('boundary',total=100,last=g.stamp('2026-06-10T00:00:00Z')),
             row('unknown',total=200,last=0),row('never',total=0,last=1)]
        self.assertEqual(lists(r)[0]['Repeat Rewind'],['old'])

    def test_annual_years_rank_limit_empty_year_and_missing(self):
        r = [row(f'{i:03}',plays_by_year={'2019':2,'2026':3}) for i in range(110)]
        result, notes = lists(r)
        self.assertEqual(result['Top Songs 2026'],[f'{i:03}' for i in range(100)])
        self.assertNotIn('Top Songs 2020',result)
        self.assertIn('Top Songs 2019',result)
        self.assertNotIn('Top Songs 2018',result)
        result, notes = lists([row('absent')])
        self.assertFalse(any(n.startswith('Top Songs') for n in result))
        self.assertNotIn('Time Capsule',result)
        self.assertIn('plays_by_year absent',notes[0])

    def test_capsule_old_high_little_since_and_limit(self):
        r = [row(f'{i:03}',plays_by_year={'2020':50,'2021':10,'2026':1}) for i in range(60)]
        r += [row('recent',plays_by_year={'2020':50,'2026':30}),
              row('few',plays_by_year={'2020':1}),row('new',plays_by_year={'2022':100})]
        self.assertEqual(lists(r)[0]['Time Capsule'],[f'{i:03}' for i in range(50)])

    def test_daily_coherent_disjoint_balanced_rotating_and_stable(self):
        rows = [row(f'{genre}-{i:03}',artist=f'Artist {genre}-{i%10}',genre=f'Genre {genre}',
                    total=10 if i<60 else 0,liked=i<60) for genre in range(6) for i in range(120)]
        a, b = lists(rows)[0],lists(rows,'2026-12-11')[0]
        used = set()
        for name in (n for n in a if n.endswith(' Mix')):
            tracks = a[name]
            self.assertEqual(len(tracks),50)
            self.assertEqual(len({t.split('-')[0] for t in tracks}),1)
            self.assertFalse(used.intersection(tracks))
            used.update(tracks)
            selected = [r for r in rows if r['key'] in tracks]
            self.assertEqual(sum(r['liked'] for r in selected),30)
            self.assertNotEqual(tracks,b[name])
        self.assertEqual(a,lists(rows)[0])

    def test_deep_cuts_total_zero_one_artist_spread_date_rotation(self):
        rows = [row(f'{a}-{i}',artist=str(a),total=i%3) for a in range(20) for i in range(30)]
        a, b = lists(rows)[0]['Deep Cuts'],lists(rows,'2026-12-11')[0]['Deep Cuts']
        self.assertEqual(len(a),100)
        self.assertEqual(len({t.split('-')[0] for t in a}),20)
        self.assertTrue(all(next(r['total'] for r in rows if r['key']==k)<=1 for k in a))
        self.assertNotEqual(a,b)

    def test_history_pending_once_expiry_and_later_increments(self):
        r = row('a',device_total=12,device_last=NOW,recent_playcount=3)
        history = g.prepare_history([r],{},NOW)
        self.assertEqual(r['recent_device'],3)
        state = {'history':history}
        r['recent_playcount'] = 0
        history = g.prepare_history([r],state,NOW)
        self.assertEqual(r['recent_device'],3)
        r['device_total'] = 14
        history = g.prepare_history([r],{'history':history},NOW)
        self.assertEqual(r['recent_device'],5)
        g.prepare_history([r],{'history':history},NOW+31*86400)
        self.assertEqual(r['recent_device'],0)

    def test_annual_threshold_is_total_plays_and_inclusive(self):
        result, _ = lists([row('a', plays_by_year={'2012':19, '2025':14, '2015':99, '2023':50}),
                           row('b', plays_by_year={'2015':1, '2023':49})])
        self.assertEqual([n for n in result if n.startswith('Top Songs')], ['Top Songs 2015'])

    def test_mix_names_dominance_collision_and_cluster_stability(self):
        groups = [[row('a',genre='Indie'),row('b',genre='Indie'),row('c',genre='Folk')],
                  [row('d',genre='Indie'),row('e',genre='Hip-Hop')],
                  [row('f',genre='Soundtrack')]]
        self.assertEqual(g.mix_names(groups), ['Indie Mix','Hip-Hop Mix','Video Game Mix'])
        self.assertEqual(g.mix_names(list(reversed(groups))), list(reversed(g.mix_names(groups))))
        names = g.mix_names([[row(str(i),genre='Very Long Genre Name')] for i in range(6)])
        self.assertEqual(len(set(names)),6)
        self.assertTrue(all(len(n)<=18 for n in names))

    def test_device_window_boundaries_old_future_and_no_duplicate_events(self):
        rows = [row(str(offset),device_total=2,device_last=NOW+offset,recent_playcount=2,
                    plays_last_30d=1) for offset in (-30*86400-1,-30*86400,0,1)]
        history = g.prepare_history(rows,{},NOW)
        self.assertEqual([r['recent_device'] for r in rows],[0,2,2,0])
        g.prepare_history(rows,{'history':history},NOW)
        self.assertEqual([r['recent_device'] for r in rows],[0,2,2,0])
        self.assertEqual(lists(rows)[0]['On Repeat'], [str(-30*86400),'0',str(-30*86400-1),'1'])

    def test_negative_and_bool_history_rejected(self):
        for value in (-1,True,'3'):
            with self.assertRaises(ValueError):
                lists([row('bad',plays_last_30d=value)])
            with self.assertRaises(ValueError):
                lists([row('bad',plays_by_year={'2026':value})])


class SerializationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.mount = Path(self.temp.name)
        self.lib, self.glib = s.load_libgpod()
        self.err = ctypes.POINTER(s.GError)()
        self.assertTrue(self.lib.itdb_init_ipod(str(self.mount).encode(),b'MA448',b'Fixture',ctypes.byref(self.err)))
        (self.mount/'iPod_Control/Device/SysInfoExtended').write_text('<plist><dict><key>FireWireGUID</key><string>0000000000000009</string></dict></plist>')
        self.db = self.lib.itdb_parse(str(self.mount).encode(),ctypes.byref(self.err))
        self.addCleanup(lambda:self.lib.itdb_free(self.db) if self.db else None)
        self.user = self.lib.itdb_playlist_new(b'Daily Mix 1',0)
        self.lib.itdb_playlist_add(self.db,self.user,-1)
        self.empty = self.lib.itdb_playlist_new(b'User empty',0)
        self.lib.itdb_playlist_add(self.db,self.empty,-1)
        self.lib.itdb_playlist_new.argtypes = [ctypes.c_char_p,ctypes.c_int]
        self.tr = self.lib.itdb_track_new()
        t = ctypes.cast(self.tr,ctypes.POINTER(s.Itdb_Track)).contents
        t.playcount,t.time_played,t.rating = 10,NOW,100
        for field,value in [('title','Song'),('artist','Fixture'),('album','Album')]:
            setattr(t,field,self.glib.g_strdup(value.encode()))
        ctypes.c_uint64.from_address(self.tr+s.OFF_DBID).value = 1234
        self.lib.itdb_track_add(self.db,self.tr,-1)
        self.lib.itdb_playlist_add_track(self.lib.itdb_playlist_mpl(self.db),self.tr,-1)
        self.lib.itdb_playlist_add_track(self.user,self.tr,-1)
        self.assertTrue(self.lib.itdb_write(self.db,ctypes.byref(self.err)))
        self.item = {'cache_rel':'fixture.m4a','artist':'Fixture','title':'Song','genre':'Indie',
                     'plays_by_year':{'2020':200,'2026':2},'plays_last_30d':2}

    def apply(self,profile,dry=False):
        before = s.snapshot_device_tracks(self.lib,self.db)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            state, fields, expected = g.sync_generated(self.lib,self.db,str(self.mount),profile,[self.item],
                                                       lambda _:self.tr,before,{},DAY,dry)
        if not dry:
            self.assertTrue(self.lib.itdb_write(self.db,ctypes.byref(self.err)))
            g.patch_folders(str(self.mount),fields,profile)
            playcounts.atomic_json(self.mount/g.STATE_REL,state)
        return state,fields,expected,output.getvalue()

    def reparse(self):
        self.lib.itdb_free(self.db)
        self.db = self.lib.itdb_parse(str(self.mount).encode(),ctypes.byref(self.err))
        self.assertTrue(self.db,s.gerr_msg(self.err))
        self.tr = ctypes.POINTER(s.GList).from_address(self.db).contents.data

    def test_folder_write_reparse_hash58_ownership_and_same_date_idempotence(self):
        users = g.playlists(self.lib,self.db)
        before = s.snapshot_device_tracks(self.lib,self.db)
        state,fields,expected,output = self.apply('classic')
        self.assertIn('Top Songs',state['owned'].values())
        self.assertIn('Daily Mixes',state['owned'].values())
        raw = (self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes()
        self.assertEqual(hash58.sign(raw,hash58.firewire_id(str(self.mount))),raw)
        parsed = g.folder_fields(raw)
        parent = next(int(pid) for pid,n in state['owned'].items() if n=='Daily Mixes')
        mix = next(int(pid) for pid,n in state['owned'].items() if n=='Indie Mix')
        self.assertEqual(parsed[2,parent],(0x100,0))
        self.assertEqual(parsed[2,mix],(0,parent))
        self.reparse()
        self.assertEqual(g.playlists(self.lib,self.db,{int(p) for p in state['owned']}),users)
        after = s.snapshot_device_tracks(self.lib,self.db,{int(p) for p in state['owned']})
        self.assertEqual(s.verify_preservation_audit(before,after,strict_all=True),[])
        for field, value in [('rating',0),('playcount',11),('playlists',())]:
            victim = next(iter(after))
            altered = {k:dict(v) for k,v in after.items()}
            altered[victim][field] = value
            self.assertTrue(s.verify_preservation_audit(before,altered,strict_all=True))
        _,_,_,again = self.apply('classic',True)
        self.assertIn('changes=0;',again)
        self.assertEqual((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes(),raw)

    def test_flat_video_and_mini_and_dry_run_immutable(self):
        for profile in ('video','mini'):
            before = (self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes()
            _,_,_,output = self.apply(profile,True)
            self.assertIn("'Mix: Indie'",output)
            self.assertNotIn("'Daily Mixes /",output)
            self.assertEqual((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes(),before)
            self.assertFalse((self.mount/g.STATE_REL).exists())
        state,fields,expected,output = self.apply('video')
        self.assertNotIn('Daily Mixes',state['owned'].values())
        self.assertNotIn('Top Songs',state['owned'].values())
        self.reparse()
        self.assertIn('changes=0;',self.apply('video',True)[-1])

    def test_flat_mixes_adjacent_after_interleaved_user_list_and_rename(self):
        state,_,_,_ = self.apply('video')
        user = self.lib.itdb_playlist_new(b'User later',0)
        self.lib.itdb_playlist_add(self.db,user,-1)
        user_id = g.playlist_id(user)
        self.item['genre'] = 'Folk'
        state,_,_,_ = self.apply('video')
        self.reparse()
        ids = [g.playlist_id(self.lib.itdb_playlist_by_nr(self.db,i))
               for i in range(self.lib.itdb_playlists_number(self.db))]
        mixes = {int(pid) for pid,name in state['owned'].items() if name.startswith('Mix: ')}
        self.assertEqual(set(ids[-6:]),mixes)
        self.assertIn(user_id,ids[:-6])
        self.assertIn('Mix: Folk',state['owned'].values())
        names = sorted(state['owned'].values(),key=str.casefold)
        positions = [i for i,n in enumerate(names) if n.startswith('Mix: ')]
        self.assertEqual(positions,list(range(min(positions),max(positions)+1)))
        self.assertIn('changes=0;',self.apply('video',True)[-1])

    def test_state_backup_restore_and_ownership_conflict_refused(self):
        state,_,_,_ = self.apply('video')
        backup = s.backup_itunes_dir(str(self.mount),str(self.mount/'backup'))
        playcounts.atomic_json(self.mount/g.STATE_REL,{'schema_version':1,'owned':{},'history':{}})
        s.restore_itunes_backup(str(self.mount),backup)
        self.assertEqual(g.load_state(self.mount),state)
        # A stale marker never claims an unrelated renamed playlist.
        pid = str(g.playlist_id(self.user))
        state['owned'][pid] = 'Not the user name'
        playcounts.atomic_json(self.mount/g.STATE_REL,state)
        with self.assertRaisesRegex(ValueError,'ownership conflict'):
            self.apply('video',True)

    def test_smart_and_user_folder_preserved(self):
        smart = self.lib.itdb_playlist_new(b'User smart',1)
        self.lib.itdb_playlist_add(self.db,smart,-1)
        smart_id = g.playlist_id(smart)
        self.assertTrue(self.lib.itdb_write(self.db,ctypes.byref(self.err)))
        user_id = g.playlist_id(self.user)
        empty_id = g.playlist_id(self.empty)
        fields = g.folder_fields((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes())
        for kind in (2,3):
            fields[kind,empty_id] = (0x100,0)
            fields[kind,user_id] = (0,empty_id)
        g.patch_folders(str(self.mount),fields,'classic')
        self.reparse()
        state,fields,_,_ = self.apply('classic')
        parsed = g.folder_fields((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes())
        self.assertEqual(parsed[2,user_id],(0,empty_id))
        self.assertEqual(parsed[2,empty_id],(0x100,0))
        self.reparse()
        self.assertEqual(g.playlists(self.lib,self.db)[smart_id][5],1)

    def test_pending_transaction_and_corrupt_state_refuse(self):
        pending = (self.mount/g.STATE_REL).with_suffix('.pending.json')
        playcounts.atomic_json(pending,{'backup':'fixture'})
        with self.assertRaisesRegex(ValueError,'Interrupted generated'):
            self.apply('video',True)
        pending.unlink()
        playcounts.atomic_json(self.mount/g.STATE_REL,{'schema_version':99})
        with self.assertRaisesRegex(ValueError,'Invalid generated'):
            self.apply('video',True)

    def test_normal_sync_post_write_dry_run_zero_generated_changes(self):
        from test_date_added import _mtrack, _run_sync
        item = _mtrack(artist='Fixture',album='Album',title='Song',rel='fixture.m4a')
        item.update(liked=True,rating=100,plays_by_year={'2020':10,'2026':2},plays_last_30d=2)
        manifest = self.mount/'manifest.json'
        manifest.write_text(json.dumps({'schema_version':2,'tracks':[item]}))
        # Close our handle; the real entry point parses independently.
        self.lib.itdb_free(self.db)
        self.db = None
        _run_sync(str(self.mount),str(manifest),'',str(self.mount/'backups'),dry_run=False)
        first = (self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes()
        output = _run_sync(str(self.mount),str(manifest),'',str(self.mount/'backups'),dry_run=True)
        self.assertIn('Generated playlists: changes=0;',output)
        self.assertEqual((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes(),first)

    def test_cli_generated_default_on_and_explicit_off(self):
        for extra, expected in (([],False),(['--no-generated-playlists'],True)):
            with patch('sys.argv',['sync_ipod.py','--mount','fixture']+extra),patch.object(s,'sync_ipod') as run:
                s.main()
            self.assertEqual(run.call_args.args[0].no_generated_playlists,expected)

    def test_disable_preserves_existing_generated_lists_state_and_folders(self):
        from test_date_added import _mtrack, _run_sync
        self.apply('classic')
        self.reparse()
        state_path = self.mount/g.STATE_REL
        state_before = state_path.read_bytes()
        fields_before = g.folder_fields((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes())
        lists_before = g.playlists(self.lib,self.db)
        item = _mtrack(artist='Fixture',album='Album',title='Song',rel='fixture.m4a')
        item.update(liked=True,rating=100)
        manifest = self.mount/'manifest.json'
        manifest.write_text(json.dumps({'schema_version':2,'tracks':[item]}))
        self.lib.itdb_free(self.db)
        self.db = None
        original = s.sync_ipod
        def disabled(args):
            args.no_generated_playlists = True
            return original(args)
        with patch.object(s,'sync_ipod',side_effect=disabled),patch.object(g,'sync_generated',side_effect=AssertionError('generation disabled')):
            for dry in (True,False):
                output = _run_sync(str(self.mount),str(manifest),'',str(self.mount/'backups'),dry_run=dry)
                self.assertNotIn('Generated playlist',output)
        self.assertEqual(state_path.read_bytes(),state_before)
        self.assertTrue(fields_before.items() <= g.folder_fields((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes()).items())
        self.db = self.lib.itdb_parse(str(self.mount).encode(),ctypes.byref(self.err))
        self.assertTrue(lists_before.items() <= g.playlists(self.lib,self.db).items())

    def test_dry_run_pruned_and_missing_audio_do_not_enter_generated_lists(self):
        before = s.snapshot_device_tracks(self.lib,self.db)
        missing = dict(self.item,cache_rel='missing.m4a',title='Missing')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            g.sync_generated(self.lib,self.db,str(self.mount),'video',[missing],lambda _:None,
                             before,{},DAY,True,excluded={self.tr},available_new=set())
        self.assertNotIn('Missing',output.getvalue())
        self.assertTrue(all('count=0' in line for line in output.getvalue().splitlines() if line.startswith('Generated playlist ')))

    def test_annual_history_removal_replaces_only_owned_lists_and_flat_transition(self):
        state,_,_,_ = self.apply('classic')
        self.reparse()
        # A second real write must also preserve the folder topology and Hash58.
        self.assertIn('changes=0;',self.apply('classic')[-1])
        self.reparse()
        self.item.pop('plays_by_year')
        state,_,_,_ = self.apply('video')
        self.reparse()
        names = [v[0] for v in g.playlists(self.lib,self.db).values()]
        self.assertNotIn('Top Songs',names)
        self.assertNotIn('Time Capsule',names)
        self.assertNotIn('Daily Mixes',names)
        self.assertEqual(names.count('Daily Mix 1'),1)
        self.assertIn('Mix: Indie',names)  # User's namesake is intact.
        self.assertIn('User empty',names)
        self.assertIn('changes=0;',self.apply('video',True)[-1])

    def test_device_history_uses_actual_sync_timestamp_not_day_end(self):
        sync_now = g.stamp(DAY+'T10:00:00Z')
        self.item['plays_last_30d'] = 0
        t = ctypes.cast(self.tr,ctypes.POINTER(s.Itdb_Track)).contents
        t.recent_playcount = 3
        for played, included in ((sync_now-30*86400,True),(sync_now+1,False)):
            t.time_played = played
            before = s.snapshot_device_tracks(self.lib,self.db)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                g.sync_generated(self.lib,self.db,str(self.mount),'video',[self.item],lambda _:self.tr,
                                 before,{},DAY,True,sync_time=sync_now)
            self.assertIn("'On Repeat': count="+str(int(included)),output.getvalue())

    def test_real_pending_device_plays_survive_consumption_and_recompute(self):
        import struct
        self.lib.itdb_free(self.db)
        self.db = None
        # One firmware play record for this one-track fixture, libgpod's Mac epoch.
        data = bytearray(96+12)
        struct.pack_into('<4sIII',data,0,b'mhdp',96,12,1)
        struct.pack_into('<III',data,96,3,NOW-86400+2082844800,0)
        (self.mount/'iPod_Control/iTunes/Play Counts').write_bytes(data)
        self.db = self.lib.itdb_parse(str(self.mount).encode(),ctypes.byref(self.err))
        self.tr = ctypes.POINTER(s.GList).from_address(self.db).contents.data
        t = ctypes.cast(self.tr,ctypes.POINTER(s.Itdb_Track)).contents
        self.assertEqual(t.recent_playcount,3)
        self.item['plays_last_30d'] = 0
        state,_,expected,output = self.apply('video')
        repeat = next(int(p) for p,n in state['owned'].items() if n=='On Repeat')
        self.assertEqual(expected[repeat],(ctypes.c_uint64.from_address(self.tr+s.OFF_DBID).value,))
        self.reparse()
        self.assertIn('changes=0;',self.apply('video',True)[-1])
        self.assertEqual(ctypes.cast(self.tr,ctypes.POINTER(s.Itdb_Track)).contents.playcount,13)

    def test_user_empty_playlist_deletion_fails_real_sync_and_rolls_back(self):
        from test_date_added import _mtrack, _run_sync
        item = _mtrack(artist='Fixture',album='Album',title='Song',rel='fixture.m4a')
        item.update(liked=True,rating=100)
        manifest = self.mount/'manifest.json'
        manifest.write_text(json.dumps({'schema_version':2,'tracks':[item]}))
        empty_id = g.playlist_id(self.empty)
        self.lib.itdb_free(self.db)
        self.db = None
        _run_sync(str(self.mount),str(manifest),'',str(self.mount/'backups'))
        original = g.playlists
        calls = []
        def lose_empty(*args,**kwargs):
            result = original(*args,**kwargs)
            calls.append(1)
            if len(calls)==2:
                result.pop(empty_id)
            return result
        before = (self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes()
        with patch.object(g,'playlists',side_effect=lose_empty),self.assertRaisesRegex(SystemExit,'User playlist preservation FAILED'):
            _run_sync(str(self.mount),str(manifest),'',str(self.mount/'backups'))
        self.assertEqual((self.mount/'iPod_Control/iTunes/iTunesDB').read_bytes(),before)
        self.assertFalse((self.mount/g.STATE_REL).with_suffix('.pending.json').exists())

    def test_virtual_new_track_uses_same_selection_identity_as_written_track(self):
        captured = []
        original = g.build
        def capture(rows,day):
            captured.append(rows[0]['key'])
            return original(rows,day)
        before = s.snapshot_device_tracks(self.lib,self.db)
        with patch.object(g,'build',side_effect=capture),contextlib.redirect_stdout(io.StringIO()):
            g.sync_generated(self.lib,self.db,str(self.mount),'video',[self.item],lambda _:None,
                             before,{},DAY,True,excluded={self.tr})
            g.sync_generated(self.lib,self.db,str(self.mount),'video',[self.item],lambda _:self.tr,
                             before,{},DAY,True)
        self.assertEqual(captured[0],captured[1])
