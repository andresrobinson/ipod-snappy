"""Offline regression checks. No transport, sysfs or library required."""
import unittest
from unittest.mock import patch

from tools.video import check_album_cover_rows as check
from tools.video import read_ui_snapshot as snapshot, safe_screenshot as shot
from tools.video import common as ui

import numpy as np
from PIL import Image


class FakeDevice:
    def __init__(self):
        self.menu = check.MAIN
        self.row = 0
        self.now = 0
        self.activity = 0
        self.wakes = 0
        self.popup = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def sleep(self, seconds):
        self.now += seconds

    def state(self, ip):
        menu = check.IDLE if self.now-self.activity >= 64 else self.menu
        return dict(menu_id=menu, selected_row=self.row, focus_id=menu, np_mode=check.NONE,
                    stable=1, slide=0, dispatch_depth=0, popup_flags=int(self.popup),
                    duration_us=1000, backlight=1)

    def key(self, code):
        if self.now-self.activity >= 64:
            assert code == ui.KEY_MENU
            self.wakes += 1
        else:
            assert self.menu == check.MAIN and self.row == 10 and code == ui.KEY_SELECT
            self.menu, self.row = check.ALBUMS, 0
        self.activity = self.now

    def scroll(self, delta, pause):
        self.row += round(delta/32)
        self.sleep(pause)

    def capture(self, ip, crop):
        assert self.menu == check.ALBUMS and crop == (0, 24, 64, 240)
        self.sleep(15.12)
        assert self.now-self.activity < 64
        slot = min(self.row, 3, max(self.row-597, (self.row // 20) % 4))
        image = Image.new('RGB', (64, 216), 'white')
        image.paste('blue', (0, slot*54, 64, slot*54+54))
        for j in range(3):
            if j != slot:
                image.paste(check.RULE, (0, j*54+53, 64, j*54+54))
        return image


class CheckerTest(unittest.TestCase):
    def test_shift_and_blank(self):
        image = FakeDevice()
        image.menu = check.ALBUMS
        image = image.capture(None, check.CROP)
        image.paste('red', (0, 54, 54, 108))
        image.paste('green', (0, 108, 54, 162))
        image.paste('yellow', (0, 162, 54, 216))
        bands, margins, _ = check.split_page(image)
        images = bands[1:]
        self.assertEqual(check.compare(bands[1], margins[1], 0, images)[0]['result'], 'PASS')
        self.assertEqual(check.compare(bands[0], margins[0], None, images)[0]['result'], 'PASS')
        for wrong in (bands[2], np.full_like(bands[1], 255)):
            result, _ = check.compare(wrong, margins[1], 0, images)
            self.assertEqual(result['result'], 'FAIL')
        self.assertTrue(check.compare(bands[2], margins[1], 0, images)[0]['different_best'])
        self.assertEqual(check.compare(bands[2], margins[0], 0, images)[0]['result'], 'FAIL')

    def test_dividers(self):
        fake = FakeDevice()
        fake.menu = check.ALBUMS
        for y, colour in [(53, check.RULE), (107, (255,)*3)]:
            image = fake.capture(None, check.CROP)
            image.putpixel((54, y), colour)
            with self.assertRaisesRegex(ValueError, 'divider'):
                check.split_page(image)

    def test_walk(self):
        fake = FakeDevice()
        with (patch.object(shot, 'video_usb_dir', return_value=None),
              patch.object(shot, 'capture', fake.capture),
              patch.object(snapshot, 'read_snapshot', fake.state),
              patch.object(ui, 'IPod', return_value=fake),
              patch.object(ui, 'event'), patch.object(Image.Image, 'save'),
              patch.object(check.time, 'monotonic', lambda: fake.now),
              patch.object(check.time, 'sleep', fake.sleep)):
            seen = set()
            for _, _, _, indices in check.live_pages(check.ROOT, 10, 601):
                seen.update(indices)
            self.assertEqual(seen, set(range(601)))
            self.assertGreater(fake.wakes, 0)
            fake.popup = True
            with self.assertRaisesRegex(RuntimeError, 'popup'):
                next(check.live_pages(check.ROOT, 10, 601))


if __name__ == '__main__':
    unittest.main()
