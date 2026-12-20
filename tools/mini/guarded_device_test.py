#!/usr/bin/env python3
"""Run ANY device test under a before/after ratings audit, including failed tests.
Usage: python3 tools/guarded_device_test.py python3 tools/mini/ipod_ctl.py [args]
Old status protocol lacks overlay identity: Now Playing wheel/Select cases fail closed.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from device_guards import ratings, compare_ratings
from mini_disk import disk_mode, mount, eject

def snapshot():
    b = disk_mode()
    root = mount(b)
    try:
        return ratings(root)
    finally:
        eject(b)

def main():
    before = snapshot()
    with tempfile.TemporaryDirectory(dir="local", prefix='mini-ratings-') as d:
        token = Path(d)/'before.json'
        token.write_text(json.dumps(before))
        try:
            result = subprocess.run(sys.argv[1:], env=dict(os.environ, MINI_RATINGS_SESSION=str(token)))
        finally:
            compare_ratings(before, snapshot())
    print('RATINGS GUARD PASS: all iTunesDB + Play Counts ratings unchanged')
    return result.returncode

if __name__ == '__main__':
    sys.exit(main())
