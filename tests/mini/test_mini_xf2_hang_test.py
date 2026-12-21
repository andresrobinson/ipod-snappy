"""No hardware. Exercise the supervised runner against scripted USB generations."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mini_xf2_hang_test as h

IDLE = dict(armed=0, arm_req=0, ui_menu_up=1)
ARMED = dict(IDLE, armed=1)


class HangTest(unittest.TestCase):
    def setUp(self):
        def mock(obj, name, **kwargs):
            p = patch.object(obj, name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        self.device = mock(h, 'generation', return_value='old')
        self.sg = mock(h.xf, 'find_sg', return_value='sg')
        self.send = mock(h.ctl, 'sg_exec')
        self.status = mock(h.xf, 'read_status')
        self.state = mock(h.ctl, 'read_state', return_value=dict(screen_id=0x2512, tid=0))
        mock(h.time, 'sleep')
        self.probe = mock(h, 'usb_probe')

    def test_commands(self):
        for kind in h.TYPES:
            with self.subTest(kind=kind), redirect_stdout(StringIO()):
                self.device.side_effect = None
                self.status.side_effect = [IDLE, dict(IDLE, arm_req=1), ARMED,
                                           dict(IDLE, last_fault=kind)]
                self.send.reset_mock()
                original, sg = h.arm()
                self.device.side_effect = ['old', 'old', None, 'new', 'new', 'new', 'new']
                h.inject(kind, original, sg)
                self.assertEqual(self.send.call_args_list, [
                    call('sg', b'\xf7BARME\0\0\0\0'),
                    call('sg', b'\xf7BXHNG' + bytes([kind, 0, 0, 0]))])

    def test_not_idle(self):
        self.state.return_value['tid'] = 1
        self.status.return_value = IDLE
        with self.assertRaises(RuntimeError):
            h.arm()
        self.send.assert_not_called()

    def test_recovery_must_match(self):
        for reply in [ARMED, dict(IDLE, arm_req=1), IDLE, dict(IDLE, last_fault=4)]:
            self.status.return_value = reply
            self.device.side_effect = ['old'] + ['new'] * 4
            with self.assertRaises(RuntimeError), redirect_stdout(StringIO()):
                h.inject(3, 'old', 'sg')

    def test_timeout(self):
        def timeout(fn, seconds):
            if seconds == 10:
                return fn()
            self.assertEqual(seconds, 60)
            raise TimeoutError

        self.status.side_effect = [IDLE, ARMED]
        err = StringIO()
        with patch.object(h, 'bounded', timeout), patch.object(sys, 'argv', ['test', '0x12']), \
                redirect_stderr(err), redirect_stdout(StringIO()):
            self.assertEqual(h.main(), 1)
        self.send.assert_called_once_with('sg', h.xf.vendor42(b'ARME'))
        self.assertIn('Menu + Select', err.getvalue())

    def test_no_replay_on_transport_error(self):
        self.send.side_effect = OSError
        with self.assertRaises(OSError):
            h.inject(1, 'old', 'sg')
        self.send.assert_called_once()

    def test_recover_retries_udev_eacces_and_enoent_up_to_5s(self):
        import errno
        self.device.side_effect = ['old', 'new', 'new', 'new', 'new', 'new', 'new', 'new']
        self.status.side_effect = [
            PermissionError(errno.EACCES, 'Permission denied', '/dev/sg2'),
            FileNotFoundError(errno.ENOENT, 'No such file or directory', '/dev/sg2'),
            dict(IDLE, last_fault=3),
        ]
        with redirect_stdout(StringIO()):
            h.recover(3, 'old', 0.0, 'new')
        self.assertEqual(self.status.call_count, 3)

    def test_recover_fails_after_5s_udev_eacces(self):
        import errno
        t = [0.0]

        def fake_monotonic():
            val = t[0]
            t[0] += 2.0
            return val

        self.device.return_value = 'new'
        self.status.side_effect = PermissionError(errno.EACCES, 'Permission denied', '/dev/sg2')
        with patch.object(h.time, 'monotonic', side_effect=fake_monotonic), \
                redirect_stdout(StringIO()):
            with self.assertRaises(PermissionError):
                h.recover(3, 'old', 0.0, 'new')

    def test_recover_retries_sgio_status2_on_usb_screen(self):
        self.device.return_value = 'new'
        self.status.return_value = dict(IDLE, last_fault=3)
        self.state.side_effect = [
            dict(screen_id=h.device.DISK, tid=0),
            dict(screen_id=h.device.DISK, tid=0),
            dict(screen_id=h.device.MAIN, tid=0),
        ]
        with patch.object(h.ctl, 'find_mini_blk', return_value='/dev/sdb'), \
                patch.object(h.device, 'boot', side_effect=[
                    RuntimeError('SG_IO error: status=2 host=0 driver=8'),
                    None,
                ]) as mock_boot, \
                redirect_stdout(StringIO()):
            h.recover(3, 'old', 0.0, 'new')
        self.assertEqual(mock_boot.call_count, 2)

    def test_recover_raises_non_status2_sgio_on_usb_screen(self):
        self.device.return_value = 'new'
        self.status.return_value = dict(IDLE, last_fault=3)
        self.state.return_value = dict(screen_id=h.device.DISK, tid=0)
        with patch.object(h.ctl, 'find_mini_blk', return_value='/dev/sdb'), \
                patch.object(h.device, 'boot', side_effect=RuntimeError(
                    'SG_IO error: status=0 host=3 driver=0')), \
                redirect_stdout(StringIO()):
            with self.assertRaises(RuntimeError):
                h.recover(3, 'old', 0.0, 'new')


def test_open_device_node_retries_eacces_enoent(monkeypatch):
    import errno
    import os
    import pytest
    import ipod_ctl as ctl

    calls = []
    now = [0.0]

    def fake_monotonic():
        return now[0]

    def fake_sleep(dt):
        now[0] += dt

    def fake_open(path, flags):
        calls.append((path, flags))
        if len(calls) == 1:
            raise PermissionError(errno.EACCES, 'Permission denied', path)
        if len(calls) == 2:
            raise FileNotFoundError(errno.ENOENT, 'No such file or directory', path)
        return 42

    monkeypatch.setattr(ctl.time, 'monotonic', fake_monotonic)
    monkeypatch.setattr(ctl.time, 'sleep', fake_sleep)
    monkeypatch.setattr(ctl.os, 'open', fake_open)
    assert ctl.open_device_node('/dev/sg2', os.O_RDWR, timeout_s=5.0, interval_s=0.1) == 42
    assert len(calls) == 3

    # Persistent EACCES raises once 5 s deadline expires.
    now[0] = 0.0
    monkeypatch.setattr(ctl.os, 'open', lambda p, f: (_ for _ in ()).throw(
        PermissionError(errno.EACCES, 'Permission denied', p)))
    with pytest.raises(PermissionError):
        ctl.open_device_node('/dev/sg2', os.O_RDWR, timeout_s=5.0, interval_s=0.5)
    assert now[0] >= 5.0

    # Non-retryable OSError (e.g. EBUSY) fails immediately without sleeping.
    now[0] = 0.0
    monkeypatch.setattr(ctl.os, 'open', lambda p, f: (_ for _ in ()).throw(
        OSError(errno.EBUSY, 'Device or resource busy', p)))
    with pytest.raises(OSError) as excinfo:
        ctl.open_device_node('/dev/sg2', os.O_RDWR, timeout_s=5.0, interval_s=0.5)
    assert excinfo.value.errno == errno.EBUSY
    assert now[0] == 0.0


def test_offline_image_check(tmp_path, monkeypatch):
    import pytest

    image = tmp_path / "candidate.img"
    image.write_bytes(b"synthetic")
    monkeypatch.setattr(sys, "argv", ["test", "--check-image", str(image)])
    monkeypatch.setattr(h, "arm", lambda: pytest.fail("unexpected USB access"))
    with pytest.raises(SystemExit) as error:
        h.main()
    assert error.value.code == 2
    monkeypatch.setattr(h, "XF2_SHA256", h.hashlib.sha256(image.read_bytes()).hexdigest())
    assert h.main() == 0
    monkeypatch.setattr(sys, "argv", [*sys.argv, "3"])
    with pytest.raises(SystemExit) as error:
        h.main()
    assert error.value.code == 2
