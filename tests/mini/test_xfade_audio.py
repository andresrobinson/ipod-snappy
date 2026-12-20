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
