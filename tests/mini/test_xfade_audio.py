import hashlib
import pathlib
import subprocess
import tempfile
import unittest
ROOT=pathlib.Path(__file__).resolve().parents[2]
class AudioIntegration(unittest.TestCase):
    def test_audio_schedules(self):
        with tempfile.TemporaryDirectory(prefix='xfade-audio-') as d:
            binary=str(pathlib.Path(d)/'audio')
            subprocess.run(['cc','-std=c99','-O2','-Wall','-Wextra','-Werror',str(ROOT/'tests/mini/xfade_audio_host.c'),'-o',binary],check=True)
            output = subprocess.check_output([binary], cwd=ROOT)
            self.assertEqual(hashlib.sha256(output[:65536]).hexdigest(),
                             '5e69daa632d42637f5e9a45354fc8dd32828d3d6961a45166f78c38275826759')
    def test_fade_lengths(self):
        """The device's buffer with each Crossfade choice."""
        for sec in (2, 4, 6):
            with self.subTest(sec=sec), tempfile.TemporaryDirectory(prefix='xfade-audio-') as d:
                binary=str(pathlib.Path(d)/'audio')
                subprocess.run(['cc','-std=c99','-O2','-Wall','-Wextra','-Werror','-DXF_HOST_DEVICE_SIZES',
                                f'-DXF_CFG_FADE_SEC={sec}u',str(ROOT/'tests/mini/xfade_audio_host.c'),'-o',binary],check=True)
                subprocess.check_output([binary], cwd=ROOT)
