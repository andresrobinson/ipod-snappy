"""Read native stock milliseconds using X autosense, with high-word rollover checks."""
from tools.video.ipod_ctl import SCSIError

def _half(ip,page):
    try:
        ip.cdb(bytes((0xf7,0x42,ord('K'),page,0,ord('X'),0,0,0,0)))
    except SCSIError as exc:
        if (exc.status,exc.host_status,exc.driver_status)!=(2,0,8) or len(exc.sense)<14:
            raise
        return int.from_bytes(exc.sense[12:14],'big')
    raise RuntimeError('Missing stock-position autosense')

def _word(ip,low):
    for _ in range(3):
        before=_half(ip,low+1);value=_half(ip,low);after=_half(ip,low+1)
        if before==after:return value|after<<16
    raise RuntimeError('Native clock changed high word during all three bounded reads')

def positions(ip):
    return {'stock_position':_word(ip,12),'stock_duration':_word(ip,14)}
