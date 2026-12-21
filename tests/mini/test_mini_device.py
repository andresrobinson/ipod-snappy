"""Synthetic audits and guarded maintenance. Never discover a real device."""
from unittest.mock import Mock, call

import pytest

import mini_xf2_device_test as d


def test_boot_only_ejects_once(monkeypatch):
    checked = Mock()
    send = Mock()
    eject = Mock()
    monkeypatch.setattr(d, 'unmounted', checked)
    monkeypatch.setattr(d.ctl, 'sg_exec', send)
    monkeypatch.setattr(d.ctl, 'find_mini_sg', lambda: 'sg')
    monkeypatch.setattr(d.ctl, 'find_mini_blk', lambda: 'blk')
    monkeypatch.setattr(d, 'state', Mock(side_effect=[
        dict(screen_id=screen) for screen in (d.DISK, 0x3380, 0x3380, d.MAIN)]))
    monkeypatch.setattr(d.time, 'sleep', lambda _: None)
    monkeypatch.setattr(d.subprocess, 'run', eject)
    d.boot('blk')
    checked.assert_called_once_with('blk')
    assert send.call_args_list == [call('sg', bytes.fromhex(c)) for c in ('1e0000000000', '1b0000000200')]
    eject.assert_called_once_with(['eject', 'blk'], check=True, timeout=10)


def test_compare(monkeypatch):
    monkeypatch.setattr(d.ctl, 'MINI_SERIAL', 'mock')
    a = dict(serial='mock', ratings={'track': [80, None]}, track_count=1,
             preferences_sha256='prefs', pull_likes={})
    d.compare(a, dict(a, ratings={'track': [80, 80]}))
    for change in (dict(serial='wrong'), dict(ratings={'track': [80, 60]}),
                   dict(ratings={'track': [60, 80]}), dict(preferences_sha256='changed'),
                   dict(pull_likes={'changed': True})):
        with pytest.raises(RuntimeError):
            d.compare(a, dict(a, **change))


def test_flash_requires_local_approval_and_preserves_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(d, 'STATE', tmp_path)
    monkeypatch.setattr(d.ctl, 'MINI_SERIAL', 'mock')
    monkeypatch.setenv('MINI_DATABASE_SHA256', 'reviewed')
    monkeypatch.setattr(d, 'PART_SIZE', 8)
    monkeypatch.setattr(d, 'RELEASE_SIZE', 4)
    monkeypatch.setattr(d, 'RELEASE', d.sha(b'base'))
    monkeypatch.setattr(d, 'TEST', d.sha(b'test'))
    monkeypatch.setattr(d, 'STAGE1', d.sha(b'old1'))
    monkeypatch.setattr(d, 'PREVIOUS', d.sha(b'prev'))
    image = tmp_path / 'candidate'
    image.write_bytes(b'test')
    monkeypatch.setattr(d, 'locate', lambda: {'devnum': 5})
    monkeypatch.setattr(d, 'state', lambda: dict(screen_id=d.DISK))
    monkeypatch.setattr(d, 'disk', lambda: 'blk')
    monkeypatch.setattr(d, 'partition', Mock(side_effect=[b'base1234', b'old11234', b'prev1234', b'prev0000']))
    monkeypatch.setattr(d.ctl, 'find_mini_sg', lambda: 'sg')
    monkeypatch.setattr(d.xf, 'read_status', lambda _: dict(armed=0, arm_req=0))
    write = Mock()
    monkeypatch.setattr(d, 'write_and_boot', write)
    approval = tmp_path / 'allowlist.sha256'
    approval.write_text('')
    with pytest.raises(RuntimeError, match='approved'):
        d.flash(image)
    write.assert_not_called()
    approval.write_text(d.TEST)
    d.save(tmp_path / 'audit.json', dict(serial='mock', database_sha256='reviewed',
           crossfade_enabled=True, shuffle_enabled=False, device=d.locate()))
    d.flash(image)
    d.flash(image)
    d.flash(image)
    with pytest.raises(RuntimeError, match='differs'):
        d.flash(image)
    assert write.call_count == 3 and d.recovery_image() == b'base1234'


def test_local_serial_and_overrides(tmp_path, monkeypatch):
    path = tmp_path / 'serial'
    monkeypatch.delenv('MINI_SERIAL', raising=False)
    assert d.ctl.mini_serial(path) is None
    path.write_text('fixture\n')
    assert d.ctl.mini_serial(path) == 'fixture'
    for value in ('override', ''):
        monkeypatch.setenv('MINI_SERIAL', value)
        assert d.ctl.mini_serial(path) == value


def test_default_roots(monkeypatch, tmp_path):
    monkeypatch.delenv('IPOD_SYSFS', raising=False)
    monkeypatch.delenv('IPOD_DEV_ROOT', raising=False)
    monkeypatch.setattr(d.ctl, 'MINI_SERIAL', 'fixture')
    glob = Mock(return_value=[])
    monkeypatch.setattr(d.ctl.glob, 'glob', glob)
    assert d.ctl.find_mini_usb_dir() is None
    glob.assert_called_once_with('/sys/bus/usb/devices/*')
    monkeypatch.setattr(d.ctl, 'find_mini_usb_dir', lambda: str(tmp_path))
    glob.return_value = [str(tmp_path / 'sg0')]
    assert d.ctl.find_mini_sg() == '/dev/sg0'


def test_wait_np_overlay_rereads_unknown(monkeypatch):
    t = [100.0]
    monkeypatch.setattr(d.time, 'monotonic', lambda: t[0])
    monkeypatch.setattr(d.time, 'sleep', lambda dt: t.__setitem__(0, t[0] + dt))
    unk = dict(screen_id=d.NP, overlay='unknown', status=0, np_mode=255, overlay_view_id=0)
    prog = dict(screen_id=d.NP, overlay='progress', status=0, np_mode=0, overlay_view_id=0x2634)
    reads = Mock(side_effect=[unk, unk, prog])
    got = d.wait_np_overlay(unk, read_fn=reads, timeout=1.5, interval=0.1)
    assert got == prog and reads.call_count == 3

    # Persistent unknown times out at 1.5 s and stays unknown for caller to fail.
    t[0] = 200.0
    stuck = Mock(return_value=unk)
    got2 = d.wait_np_overlay(unk, read_fn=stuck, timeout=1.5, interval=0.5)
    assert got2['overlay'] == 'unknown' and stuck.call_count == 3

    # Unsafe flags are never retried.
    rating = dict(unk, np_mode=2, overlay_view_id=0x263a)
    no_read = Mock()
    assert d.wait_np_overlay(rating, read_fn=no_read) == rating
    no_read.assert_not_called()
