"""Send one short key on a known Video menu, then read back the UI."""
import argparse
import json
import time

from .ipod_ctl import IPod, KEY_MENU, KEY_SELECT
from .ui_snapshot_guard import require_screen, UNKNOWN
from .read_ui_snapshot import read_snapshot


def press(ip, key, menu, row):
    if not __debug__ or row < 0 or row == UNKNOWN:
        raise ValueError("Need assertions and a selected menu row")
    state = require_screen(ip, menu=menu, row=row)
    if not state["backlight"] or state["slide"] or state["dispatch_depth"]:
        raise RuntimeError("Wake the screen and wait for an idle menu")
    ip.key({"menu": KEY_MENU, "select": KEY_SELECT}[key])
    time.sleep(0.6)
    return read_snapshot(ip)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key", choices=("menu", "select"))
    parser.add_argument("--menu-id", required=True, type=lambda value: int(value, 0))
    parser.add_argument("--row", required=True, type=int)
    args = parser.parse_args()
    with IPod() as device:
        print(json.dumps(press(device, args.key, args.menu_id, args.row), indent=2))
