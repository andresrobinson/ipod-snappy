import ctypes
import struct
from unittest.mock import Mock

import pytest

from tools.classic import read_debug
from tools.video import key
from tools.video import ui_snapshot_guard as guard
from tools.video import video_port
import ipod_ctl as mini


def test_pinned_target_required(monkeypatch):
    monkeypatch.setattr(video_port, "SERIAL", None)
    monkeypatch.setattr(mini, "MINI_SERIAL", None)
    with pytest.raises(RuntimeError):
        video_port.video_usb_dir()
    with pytest.raises(RuntimeError):
        mini.find_mini_usb_dir()
    with pytest.raises(ValueError):
        read_debug.find_classic_dev(serial=None)


def test_classic_inquiry_and_input(monkeypatch):
    def fake_ioctl(fd, operation, hdr):
        assert fd == 42 and operation == read_debug.SG_IO
        opcode = ctypes.string_at(hdr.cmdp, 1)
        if opcode == b"\x12":
            ctypes.memmove(hdr.dxferp + 8, b"Apple   iPod            ", 24)
        else:
            assert opcode == b"\xf7"
            ctypes.memmove(hdr.dxferp, b"IACK", 4)

    monkeypatch.setattr(read_debug.fcntl, "ioctl", fake_ioctl)
    assert read_debug.scsi_inquiry(42) == ("Apple", "iPod")
    read_debug.scsi_ctrl(42, read_debug.INPUT_ACTIONS["menu"])
    assert read_debug.parse_header(struct.pack("<16I", 0x42444241, *[0]*15))["magic_ok"]


def test_video_select_requires_stable_selection(monkeypatch):
    ip = Mock()
    state = dict(stable=1, duration_us=42, popup_flags=0, focus_id=0x5f6e,
                 menu_id=0x5e1e, np_mode=guard.UNKNOWN, selected_row=0,
                 backlight=1, slide=0, dispatch_depth=0)
    monkeypatch.setattr(guard, "read_snapshot", lambda device: state)
    monkeypatch.setattr(key, "read_snapshot", lambda device: state)
    monkeypatch.setattr(key.time, "sleep", lambda seconds: None)
    with pytest.raises(AssertionError):
        key.press(ip, "select", state["menu_id"], 1)
    state["slide"] = 1
    with pytest.raises(RuntimeError):
        key.press(ip, "select", state["menu_id"], 0)
    ip.key.assert_not_called()
    state["slide"] = 0
    key.press(ip, "select", state["menu_id"], 0)
    ip.key.assert_called_once_with(key.KEY_SELECT)
