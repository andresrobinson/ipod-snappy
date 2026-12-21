"""TASK102 host simulation. All device discovery, I/O and boot calls are mocked."""
from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch

import mini_xf2_hang_test as h

READY = dict(armed=0, arm_req=0, ui_menu_up=1, last_fault=3)
MAIN = dict(screen_id=0x2512, tid=0)
USB = dict(screen_id=0x3382, tid=0)


class Recovery(unittest.TestCase):
    def setUp(self):
        def mock(obj, name, **kwargs):
            p = patch.object(obj, name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        self.gen = mock(h, 'generation')
        self.send = mock(h.ctl, 'sg_exec')
        self.status = mock(h.xf, 'read_status', return_value=READY)
        self.state = mock(h.ctl, 'read_state', return_value=MAIN)
        self.sg = mock(h.xf, 'find_sg', return_value='new-sg')
        mock(h.ctl, 'find_mini_blk', return_value='new-block')
        self.boot = mock(h.device, 'boot')
        mock(h.time, 'sleep')
        self.out = StringIO()

    def run_sequence(self, *sequence):
        self.gen.side_effect = [44, None, *sequence]
        try:
            with redirect_stdout(self.out):
                h.inject(3, 44, 'old-sg')
        finally:
            self.send.assert_called_once_with('old-sg', b'\xf7BXHNG\x03\0\0\0')

    def test_stock_rebt(self):
        self.status.side_effect = [RuntimeError('SG_IO error: status=2 host=0 driver=8'),
                                   dict(READY, ui_menu_up=0), READY]
        self.state.side_effect = [USB, MAIN]
        with patch.object(h.time, 'monotonic', side_effect=[0, 3.23, 24.16, 63, 64, 70]):
            self.run_sequence(45, 45, None, 46, 46, 46, 46)
        self.boot.assert_called_once_with('new-block')
        for marker in ('3.23 s', '24.16 s', '63.00 s', 'USB screen', 'PASS unarmed Main'):
            self.assertIn(marker, self.out.getvalue())

    def test_third_generation_requires_fresh_status(self):
        self.state.side_effect = [dict(MAIN, tid=1), USB, MAIN]
        self.status.side_effect = [READY, READY, dict(READY, last_fault=0)]
        with self.assertRaisesRegex(RuntimeError, 'fault 0'):
            self.run_sequence(45, 45, None, 46, 46, None, 47, 47)
        self.boot.assert_called_once_with('new-block')

    def test_three_generations_allowed(self):
        self.sg.side_effect = [RuntimeError('Missing Mini node for sg'), 'sg46', 'sg47']
        self.state.side_effect = [MAIN, MAIN]
        self.run_sequence(45, None, 46, 47, 47)
        self.assertIn('PASS', self.out.getvalue())

    def test_fourth_generation_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'three USB'):
            self.run_sequence(45, 46, 47, 48)
        self.assertNotIn('PASS', self.out.getvalue())

    def test_ambiguity_is_fatal(self):
        self.sg.side_effect = h.ctl.AmbiguousMini()
        with self.assertRaises(h.ctl.AmbiguousMini):
            self.run_sequence(45)

    def test_recovery_timeout_does_not_reinject(self):
        def bounded(fn, seconds):
            if seconds == 60:
                return fn()
            self.assertEqual(seconds, 90)
            raise TimeoutError

        with patch.object(h, 'bounded', bounded), self.assertRaises(TimeoutError):
            self.run_sequence()

    def test_wrong_serial_is_fatal(self):
        self.sg.side_effect = RuntimeError('Wrong Mini serial')
        with self.assertRaisesRegex(RuntimeError, 'Wrong Mini serial'):
            self.run_sequence(45, 46)


def test_xf2s_word_11():
    import struct

    cases = [
        (0x47, (4, 3, 0, 0)),
        (0x87, (0, 0, 3, 3)),
        (0xad, (0, 0, 22, 22)),
        (0xb1, (0, 0, 24, 24)),
        (0xb3, (0, 0, 25, 25)),
        (0xf1, (0, 0, 24, 0)),
    ]
    for low, expected in cases:
        raw = struct.pack('<12I', h.xf.MAGIC, *([0] * 10), 0x03020100 | low)
        with patch.object(h.ctl, 'sg_exec', return_value=raw):
            status = h.xf.read_status('mock')
        actual = (status['last_arm_stage'], status['last_play_stage'],
                  status['last_fault'], status['prev_boot_fault'])
        assert actual == expected
        assert status['cov_other_reason'] == 1
        assert (status['arm_received'], status['arm_deferred'], status['arm_completed']) == (1, 2, 3)

    with patch.object(h.ctl, 'sg_exec') as sg_exec:
        h.xf.clear_fault('mock')
    sg_exec.assert_called_once_with('mock', h.xf.vendor42(b'CLRF'), timeout_ms=5000)


def test_recovery_only_cli(monkeypatch, capsys):
    monkeypatch.setattr('sys.argv', ['test', '--recovery-only', '3'])
    monkeypatch.setattr(h, 'arm', lambda: (44, 'mock'))
    monkeypatch.setattr(h, 'trigger', lambda *_: (0, 45))
    monkeypatch.setattr(h, 'generation', lambda: 45)
    monkeypatch.setattr(h.xf, 'find_sg', lambda: 'new')
    monkeypatch.setattr(h.ctl, 'read_state', lambda _: MAIN)
    for key in ('armed', 'arm_req', 'last_fault'):
        monkeypatch.setattr(h.xf, 'read_status', lambda _: dict(READY, **{key: 1}))
        result = h.main()
        output = capsys.readouterr()
        if key == 'last_fault':
            assert result == 0 and 'WARNING' in output.err and 'PASS' in output.out
        else:
            assert result == 1 and 'PASS' not in output.out
