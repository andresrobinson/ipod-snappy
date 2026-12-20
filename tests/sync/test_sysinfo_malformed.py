import tempfile, unittest
from pathlib import Path
import playcounts

MALFORMED = b'''<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
<key>FireWireGUID</key>
<string>1122334455667788</string>
<key>ImageSpecifications</key>
<array>
<key>1067</key>
<dict><key>FormatId</key><integer>1067</integer></dict>
</array>
</dict>
</plist>
'''

class MalformedSysInfoExtended(unittest.TestCase):
    def test_classic_style_malformed_plist_yields_guid(self):
        with tempfile.TemporaryDirectory() as mount, tempfile.TemporaryDirectory() as host:
            d = Path(mount) / 'iPod_Control/Device'; d.mkdir(parents=True)
            (d / 'SysInfoExtended').write_bytes(MALFORMED)
            _, h1 = playcounts.state_paths(mount, host)
            good = MALFORMED.replace(b'<array>\n<key>1067</key>\n', b'<array>\n')
            (d / 'SysInfoExtended').write_bytes(good)
            _, h2 = playcounts.state_paths(mount, host)
            self.assertEqual(h1, h2)

    def test_no_identity_still_refused(self):
        with tempfile.TemporaryDirectory() as mount, tempfile.TemporaryDirectory() as host:
            d = Path(mount) / 'iPod_Control/Device'; d.mkdir(parents=True)
            (d / 'SysInfoExtended').write_bytes(b'<plist><dict><array><key>x</key></array></dict></plist>')
            with self.assertRaises(ValueError):
                playcounts.state_paths(mount, host)

if __name__ == '__main__':
    unittest.main()
