"""Exercise real PCM storage and source tags in the dry spool ownership model."""
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


class DrySpoolTests(unittest.TestCase):
    def test_dry_spool(self):
        with tempfile.TemporaryDirectory(prefix="xfade-spool-") as directory:
            binary = str(pathlib.Path(directory) / "spool")
            subprocess.run(["cc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                            str(ROOT / "tests/mini/xfade_spool_host.c"), "-o", binary], check=True)
            subprocess.run([binary], check=True)


if __name__ == "__main__":
    unittest.main()
