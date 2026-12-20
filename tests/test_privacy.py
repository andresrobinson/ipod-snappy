from pathlib import Path
import subprocess
import sys

import pytest

from scripts.privacy_check import findings


@pytest.mark.parametrize("sample", [
    b"account" + b"@" + b"example.org",
    b"/" + b"home" + b"/user", b"/" + b"Users" + b"/user",
    b"10." + b"1.2.3", b"172." + b"31.0.9", b"192." + b"168.1.1",
    b"000A27" + b"0" * 10, b"ab:" * 5 + b"cd", bytes(128 * 1024),
    b"!ATA", b"soso", b"aupd", b"osos",
])
def test_reject(sample):
    assert list(findings("example", sample, set()))


def test_index_and_worktree_are_both_checked(tmp_path):
    def run(*args):
        return subprocess.run(args, cwd=tmp_path, text=True, capture_output=True)
    assert run("git", "init", "-q").returncode == 0
    script = str(Path(__file__).resolve().parents[1] / "scripts/privacy_check.py")
    (tmp_path / ".privacy-terms").write_text("hidden-value\n")
    sample = tmp_path / "note"
    sample.write_text("first\nHidden-Value\n")
    assert run("git", "add", "note").returncode == 0
    sample.write_text("clean")
    assert "note:2:" in run(sys.executable, script).stderr
    assert run("git", "add", "note").returncode == 0
    assert run(sys.executable, script).returncode == 0
    sample.write_text("hidden-value")
    assert run(sys.executable, script).returncode == 1


def test_only_reviewed_bench_photo_passes_size_rule():
    path = "docs/images/setup.jpg"
    photo = (Path(__file__).resolve().parents[1] / path).read_bytes()
    assert not list(findings(path, photo, set()))
    assert (1, "large binary") in findings(path, photo + b"x", set())
    assert (1, "large binary") in findings("other.jpg", photo, set())
    assert (1, "private term") in findings(path, photo, {b"jfif"})
