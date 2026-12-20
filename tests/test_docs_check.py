"""Exercise the actual Git index, trailer parser and commit range checks offline."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.docs_check import MANIFEST, check

ROOT = Path(__file__).resolve().parents[1]
EXCEPTION = "Docs-Not-Needed: Renamed a local variable only."


@pytest.mark.parametrize("path, pages", [
    ("firmware/video/patch/file.c", {"docs/video.md", "CHANGELOG.md"}),
    ("tools/classic/file.py", {"docs/classic.md", "CHANGELOG.md"}),
    ("tests/mini/file.py", {"docs/mini.md", "CHANGELOG.md"}),
    ("sync/file.py", {"docs/sync.md", "CHANGELOG.md"}),
    ("tests/sync/file.py", {"docs/sync.md", "CHANGELOG.md"}),
    ("tools/shared/file.py", {"docs/tools.md"}),
])
def test_deleted_source_needs_live_docs(path, pages):
    diff = {p: (b"1", b"0") for p in pages | {path}}
    assert set(check(diff, b"")) == {f"update {p} in the same commit" for p in pages}


def test_scripts_allow_contributor_or_topic_page():
    diff = {"scripts/example": (b"0", b"1")}
    assert list(check(diff, b""))
    for page in ("docs/testing.md", "CONTRIBUTING.md"):
        assert not list(check({**diff, page: (b"0", b"1")}, b""))


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "config", "user.email", "test@localhost"], check=True)

    def run(*args):
        return subprocess.run(args, capture_output=True, text=True)
    return run


def stage(path, text):
    file = Path(path)
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_text(text)
    subprocess.run(["git", "add", path], check=True)


def test_hooks_and_range(repo):
    shutil.copytree(ROOT / "scripts", "scripts")
    assert repo("scripts/install-hooks.sh").returncode == 0
    stage("sync/tool", "before")
    Path("CHANGELOG.md").touch()
    for message in ("Missing docs", "Blank\n\nDocs-Not-Needed:  ",
                    f"Body\n\n{EXCEPTION}\n\nMore text"):
        result = repo("git", "commit", "-m", message)
        assert result.returncode != 0 and "docs/sync.md" in result.stderr
    assert repo("git", "commit", "-m", f"Refactor\n\n{EXCEPTION}").returncode == 0
    stage("sync/tool", "after")
    # Simulate an incoming commit from a checkout without installed hooks.
    assert repo("git", "-c", "core.hooksPath=unused", "commit", "-m", "Omitted").returncode == 0
    stage("docs/sync.md", "notes")
    stage("CHANGELOG.md", "notes")
    assert repo("git", "commit", "-m", "Late docs").returncode == 0
    result = repo(sys.executable, "scripts/docs_check.py", "--range", "HEAD~2..HEAD")
    assert result.returncode == 1 and "update docs/sync.md" in result.stderr
    assert repo(sys.executable, "scripts/docs_check.py", "--range", "HEAD~1..HEAD").returncode == 0


def test_manifest_needs_matching_staged_rows_even_with_trailer(repo):
    output = "build/video/release/image.img"
    digest = "a" * 64
    row = f"| {output} | 1.2.3 | {digest} |"
    stage(MANIFEST, f"{digest}  {output}\n")
    stage("README.md", "| unrelated | text |")
    Path("README.md").write_text(row)
    script = ROOT / "scripts/docs_check.py"
    Path("message").write_text(f"Refactor\n\n{EXCEPTION}")
    result = repo(sys.executable, script, "--commit-msg", "message")
    assert result.returncode == 1 and "version/SHA" in result.stderr
    stage("docs/video.md", row)
    assert repo(sys.executable, script).returncode == 0
