"""pure host contract; does not claim installed firmware hooks."""
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


class LifecycleTests(unittest.TestCase):
    def test_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = str(pathlib.Path(directory) / 'lifecycle')
            subprocess.run(['cc', '-std=c99', '-O2', '-Wall', '-Wextra', '-Werror',
                            str(ROOT / 'tests/mini/xfade_lifecycle_host.c'),
                            '-o', binary], check=True)
            subprocess.run([binary], check=True)
