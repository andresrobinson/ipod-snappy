#!/usr/bin/env python3
"""No-sudo USB SCSI control helper for iPod Video 5.5G (05ac:1209)."""
import ctypes, fcntl, glob, os, struct, sys, time
from pathlib import Path

SG_IO = 0x2285
SG_DXFER_NONE = -1
SG_DXFER_FROM_DEV = -3

class SgIoHdr(ctypes.Structure):
    _fields_ = [
        ("interface_id", ctypes.c_int), ("dxfer_direction", ctypes.c_int),
        ("cmd_len", ctypes.c_ubyte), ("mx_sb_len", ctypes.c_ubyte),
        ("iovec_count", ctypes.c_ushort), ("dxfer_len", ctypes.c_uint),
        ("dxferp", ctypes.c_void_p), ("cmdp", ctypes.c_void_p),
        ("sbp", ctypes.c_void_p), ("timeout", ctypes.c_uint),
        ("flags", ctypes.c_uint), ("pack_id", ctypes.c_int),
        ("usr_ptr", ctypes.c_void_p), ("status", ctypes.c_ubyte),
        ("masked_status", ctypes.c_ubyte), ("msg_status", ctypes.c_ubyte),
        ("sb_len_wr", ctypes.c_ubyte), ("host_status", ctypes.c_ushort),
        ("driver_status", ctypes.c_ushort), ("resid", ctypes.c_int),
        ("duration", ctypes.c_uint), ("info", ctypes.c_uint),
    ]

def find_video_devs():
    from tools.video.video_port import video_usb_dir
    usb = video_usb_dir()
    nodes = list(usb.glob("*:1.0/host*/target*/*/scsi_generic/sg*"))
    if len(nodes) != 1 or not nodes[0].resolve().is_relative_to(usb.resolve()):
        raise RuntimeError("Expected one Video SCSI generic node")
    return str(Path(os.environ["IPOD_DEV_ROOT"]) / nodes[0].name), None

KEY_MENU   = 0x6E
KEY_SELECT = 0x6F
KEY_NEXT   = 0x5A
KEY_PREV   = 0x59
KEY_PLAY   = 0x10

class SCSIError(RuntimeError):
    """SG_IO failure retaining the sense fetched by the kernel."""
    def __init__(self, hdr, sense):
        self.sense = bytes(sense)
        self.status, self.host_status, self.driver_status = hdr.status, hdr.host_status, hdr.driver_status
        super().__init__(f"SCSI failed: st={hdr.status} h={hdr.host_status} d={hdr.driver_status} sense={self.sense.hex()}")


class IPod:
    def __init__(self):
        sg, blk = find_video_devs()
        if not sg:
            raise RuntimeError("No SCSI generic node for Video 5.5G")
        self.sg = sg
        self.blk = blk
        self.fd = os.open(sg, os.O_RDWR)

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __enter__(self): return self
    def __exit__(self, *a): self.close()

    def cdb(self, data: bytes, rx_len: int = 0) -> bytes:
        if data[:2] == bytes([0xF7, 0x52]):
            raise RuntimeError("Video data-IN memory reads disabled")
        cbuf = ctypes.create_string_buffer(data, len(data))
        sbuf = ctypes.create_string_buffer(32)
        rbuf = ctypes.create_string_buffer(max(1, rx_len))
        hdr = SgIoHdr()
        hdr.interface_id = ord("S")
        hdr.dxfer_direction = SG_DXFER_FROM_DEV if rx_len else SG_DXFER_NONE
        hdr.cmd_len = len(data)
        hdr.mx_sb_len = 32
        hdr.dxfer_len = rx_len
        hdr.dxferp = ctypes.addressof(rbuf) if rx_len else 0
        hdr.cmdp = ctypes.addressof(cbuf)
        hdr.sbp = ctypes.addressof(sbuf)
        hdr.timeout = 5000
        fcntl.ioctl(self.fd, SG_IO, hdr)
        if hdr.status or hdr.host_status or hdr.driver_status:
            raise SCSIError(hdr, sbuf.raw[:hdr.sb_len_wr])
        return rbuf.raw[:rx_len] if rx_len else b""

    def key_event(self, keycode: int, is_down: int):
        self.cdb(bytes([0xF7, 0x42, ord("K"), keycode, is_down, 0,0,0,0,0]))

    def key(self, keycode: int, hold_ms: int = 80, pause: float = 0.22):
        self.key_event(keycode, 1)
        time.sleep(hold_ms / 1000.0)
        self.key_event(keycode, 0)
        time.sleep(pause)

    def scroll(self, delta: int, pause: float = 0.14):
        # W(0) is not a hardware wheel tick. Wake with a real tick;
        # callers must re-observe selection after waking, as after real input.
        if delta == 0:
            delta = 1
        self.cdb(struct.pack("<BBBb6B", 0xF7, 0x42, ord("W"), delta, 0,0,0,0,0,0))
        time.sleep(pause)
