"""The builder page guards its requests, verifies stock files and keeps custom builds apart."""
import hashlib
import importlib.util
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


server = _load("webui_server", ROOT / "tools/webui/server.py")


def _call(base, path, data=None, headers={}):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=headers)) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        return error.code


def _finish():
    for _ in range(200):
        if server.job["state"] != "building":
            return server.job["state"]
        time.sleep(0.05)


def test_upload_and_build(tmp_path, monkeypatch):
    stock, releases = b"stock!", tmp_path / "releases.sha256"
    releases.write_text(f"{hashlib.sha256(b'built').hexdigest()}  build/fake.img\n")
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server, "STOCK_DIR", tmp_path / "stock")
    monkeypatch.setattr(server, "RELEASES", releases)
    write = "import pathlib; pathlib.Path('build/fake.img').write_bytes(b'built')"
    monkeypatch.setitem(server.MODELS, "video", dict(
        server.MODELS["video"], output="build/fake.img", command=[sys.executable, "-c", write],
        inputs={"VIDEO_STOCK": ("fake", hashlib.sha256(stock).hexdigest())}))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    token = {"X-Token": server.TOKEN}
    release = json.dumps({"model": "video", "features": None}).encode()
    try:
        assert _call(base, "/", headers={"Host": "evil.example"}) == 403
        assert _call(base, "/build", release) == 403
        assert _call(base, "/build", release, token) == 400          # no stock file yet
        assert _call(base, "/upload?input=VIDEO_STOCK", b"wrong!", token) == 400
        assert _call(base, "/upload?input=../x", stock, token) == 400
        assert _call(base, "/upload?input=VIDEO_STOCK", stock, token) == 200
        assert _call(base, "/image") == 404
        assert _call(base, "/build", release, token) == 202
        assert _finish() == "done"
        assert _call(base, "/image") == 200
        releases.write_text("0" * 64 + "  build/fake.img\n")
        assert _call(base, "/build", release, token) == 202
        assert _finish() == "failed"
        assert _call(base, "/image") == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("model", ["video", "mini"])
def test_custom_build_command(model):
    features = server.MODELS[model]["features"]
    locked = [f["key"] for f in features if f["locked"]]
    optional = [f["key"] for f in features if not f["locked"]]
    command, output = server.build_command(model, locked)
    patches = next(c for c in command if c.startswith("PATCHES="))[8:].split(",")
    assert set(locked) <= set(patches) and not set(optional) & set(patches) and "live_fb" in patches
    assert output == f"build/webui/{model}/image.img"
    with pytest.raises(ValueError):
        server.build_command(model, optional)              # leaves out a locked one
    needy = next((f for f in features if f["needs"] and not f["locked"]), None)
    if needy:
        with pytest.raises(ValueError):
            server.build_command(model, locked + [needy["key"]])
    with pytest.raises(ValueError):
        server.build_command(model, ["x; rm -rf /"])
    # every feature offered is one the release really builds
    release = (ROOT / server.MODELS[model]["patch_dir"] / "Makefile").read_text()
    for feature in server.MODELS[model]["features"]:
        assert feature["key"] in release


def test_installer_reports_missing_commands():
    installer = _load("installer", ROOT / "install.py")
    assert installer.missing_commands(["make", "git"], which=lambda n: None if n == "make" else n) == ["make"]
