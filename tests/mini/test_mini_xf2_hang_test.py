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
