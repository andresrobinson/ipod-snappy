#!/usr/bin/env python3
"""Local web page that builds Snappy firmware images. It never writes to a device."""

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
PORT = 8765
STOCK_DIR = ROOT / "local/webui"
RELEASES = ROOT / "firmware/releases.sha256"
MAX_UPLOAD = 200 * 1024 * 1024
TOOLS = ("bash", "make", "arm-none-eabi-gcc")


def feature(key, name, note, ipod="", needs=()):
    return {"key": key, "name": name, "note": note, "ipod": ipod, "needs": list(needs)}


# Stock hashes: docs/how-it-works.md#inputs. Patches not listed here stay on in every build.
MODELS = {
    "video": {
        "name": "iPod Video 5.5G", "firmware": "1.3", "output": "build/video/release/image.img",
        "inputs": {"VIDEO_STOCK": ("96 MiB firmware partition",
                   "3b71a461e2165b093885a4f8224c9840a581444cfea4f0ed6d5e9b081f2bf241")},
        "command": ["bash", "firmware/video/build.sh"], "patch_dir": "firmware/video/patch",
        "features": [
            feature("crossfade", "Crossfade", "Overlaps tracks", "Playback → Crossfade"),
            feature("loudness", "Loudness levelling", "Album or track gain", "Playback → Sound Check"),
            feature("liked", "Liked songs", "A live list of five-star songs", "Menus settings"),
            feature("shuffleliked", "Shuffle Liked", "Shuffle only your liked songs", "Menus settings", ["liked"]),
            feature("holdselect", "Hold Select options", "Song actions on a long press", "Menus settings"),
            feature("radio", "Start Radio", "Station from your own library", "Menus settings", ["holdselect"]),
            feature("album_artist", "Album Artist", "Groups albums and adds Recently Added", "Menus settings"),
            feature("album_rows", "Album cover rows", "Covers in the album list"),
            feature("main_playlists", "Playlist shortcuts", "Synced playlists on the Main Menu"),
            feature("nowplaying_star", "New Now Playing screen", "Square cover, details and stars"),
            feature("ui_60fps", "Smoother animation", "Shorter screen refresh interval"),
            feature("fast_slide", "Faster slides", "Quicker menu transitions"),
            feature("menu_cleanup", "Compact menus", "Removes clutter", "Menus settings"),
            feature("screenshot", "USB screenshots", "Read the screen from a computer"),
        ],
    },
    "mini": {
        "name": "iPod mini 2G", "firmware": "1.4.1", "output": "build/mini/release/image.img",
        "inputs": {"MINI_STOCK": ("Firmware partition, build 7.2.6.1",
                   "68297a76cfde19473a3a04996fb88ccd6520b661dc279c1ddb3824d76a4d763a")},
        "command": ["bash", "firmware/mini/build.sh"], "patch_dir": "firmware/mini/patch",
        "features": [
            feature("gapless", "Gapless playback", "Keeps compatible audio continuous"),
            feature("nowplaying", "New Now Playing screen", "Album line and Like star"),
            feature("holdselect", "Hold Select options", "Song actions on a long press", "Settings → Hold Select"),
            feature("radio", "Start Radio", "Station from your own library", "Settings → Start Radio", ["holdselect"]),
            feature("compilations", "Album Artist and compilations", "Groups and orders albums", "Settings"),
            feature("liked", "Liked songs", "A live list of five-star songs"),
            feature("shuffleliked", "Shuffle Liked", "Shuffle only your liked songs", "Main Menu settings", ["liked"]),
            feature("loudness", "Loudness levelling", "Album or track gain", "Settings → Sound Check"),
            feature("crossfade", "Crossfade", "Two-second overlap", "Settings → Crossfade"),
            feature("fastslide", "Faster slides", "Quicker menu transitions", "Settings → Fast Slide"),
            feature("nootg", "Hide On-The-Go", "Removes the On-The-Go entry"),
        ],
    },
    "classic": {
        "name": "iPod Classic 7G", "firmware": "2.0.5", "output": "build/classic/ram.bin",
        "inputs": {
            "CLASSIC_OS": ("Decrypted operating system",
                           "178923a733182575dbdc9b874ff041ef218fc72a5cde76a4640783f5fff15b25"),
            "CLASSIC_NOR": ("Decrypted 128 KiB boot IMG1",
                            "3105dbaf13b73834871c2c6fa7fae7ade5378b00ecb13d9761033fbf2d24501a"),
        },
        "command": ["python3", "firmware/classic/build.py"], "patch_dir": None, "features": [],
    },
}

# The source does not compile without these (arm-none-eabi-gcc 14.2.1), so custom builds keep them.
for _model, _keys in (("video", "crossfade loudness liked shuffleliked holdselect radio album_artist "
                                "nowplaying_star menu_cleanup"),
                      ("mini", "gapless loudness crossfade")):
    for _feature in MODELS[_model]["features"]:
        _feature["locked"] = _feature["key"] in _keys.split()

# Another website open in the same browser can reach 127.0.0.1: it must not use this server.
TOKEN = secrets.token_urlsafe(24)
lock = threading.Lock()
job = {"state": "idle", "message": "", "log": "", "model": "", "custom": False,
       "sha256": "", "started": 0, "seconds": 0}


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def release_hash(output: str) -> str:
    return next(line.split()[0] for line in RELEASES.read_text().splitlines() if line.endswith(output))


def stock_path(key: str) -> Path:
    return STOCK_DIR / f"{key.lower()}.bin"


def build_command(model: str, features: list[str] | None) -> tuple[list[str], str]:
    """Command and output file. None is the release; a feature list is a custom build."""
    spec = MODELS[model]
    if features is None:
        return spec["command"], spec["output"]
    known = {f["key"]: f for f in spec["features"]}
    if not spec["patch_dir"] or set(features) - known.keys():
        raise ValueError("Those features cannot be selected for this model.")
    if any(f["locked"] and f["key"] not in features for f in spec["features"]):
        raise ValueError("A feature that cannot be removed yet is missing.")
    for key in features:
        missing = [known[n]["name"] for n in known[key]["needs"] if n not in features]
        if missing:
            raise ValueError(f"{known[key]['name']} also needs {', '.join(missing)}.")
    makefile = (ROOT / spec["patch_dir"] / "Makefile").read_text()
    prefix = "RELEASE_PATCHES :=" if model == "video" else "PATCHES ?="
    release = next(l for l in makefile.splitlines() if l.startswith(prefix))[len(prefix):].strip().split(",")
    if model == "mini":
        release.append("live_fb")  # as firmware/mini/build.sh
    patches = [p for p in release if p not in known or p in features]
    output = f"build/webui/{model}"  # never over the release image
    command = ["make", "-B", "-C", spec["patch_dir"], f"OBJ=../../../{output}", "PATCHES=" + ",".join(patches)]
    if model == "mini":
        command.append("OVERLAY_ID=1")
    return command, f"{output}/image.img"


def build(command: list[str], output: str, custom: bool) -> None:
    try:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(ROOT / "build"))
        (ROOT / "build").mkdir(exist_ok=True)
        for key in MODELS[job["model"]]["inputs"]:
            env[key] = str(stock_path(key))
            if custom:
                env["STOCK"] = str(stock_path(key))
        with subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace") as process:
            for line in process.stdout:
                job["log"] = (job["log"] + line)[-40000:]
        if process.returncode:
            return job.update(state="failed", message=f"Build failed (exit {process.returncode}). See the log.")
        digest = sha256(ROOT / output)
        if custom:
            job.update(state="done", sha256=digest, message="Custom image built. It has not been tested.")
        elif digest != release_hash(output):
            job.update(state="failed", message="Built, but it does not match the release hash. Do not use it.")
        else:
            job.update(state="done", sha256=digest, message="Built. It matches the release hash.")
        job["output"] = output
    except Exception as error:
        job.update(state="failed", message=f"Build could not run: {error}")
    finally:
        job["seconds"] = int(time.time() - job["started"])
        lock.release()


def check_updates() -> str:
    """Compare with GitHub only when asked; nothing is downloaded or changed."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    try:
        remote = git("ls-remote", "origin", "refs/heads/main")
        if remote.returncode or not remote.stdout.strip():
            return "Could not check: " + (remote.stderr.strip() or "no main branch on origin")
        latest = remote.stdout.split()[0]
        if git("merge-base", "--is-ancestor", latest, "HEAD").returncode == 0:
            return "You have the latest version."
        return "A newer version is on GitHub. Run `git pull` to get it."
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Could not check: {error}"


def status() -> dict:
    models = []
    for key, spec in MODELS.items():
        models.append({"key": key, "name": spec["name"], "firmware": spec["firmware"],
                       "features": spec["features"],
                       "inputs": [{"key": k, "label": label, "ready": stock_path(k).is_file()}
                                  for k, (label, _) in spec["inputs"].items()]})
    seconds = int(time.time() - job["started"]) if job["state"] == "building" else job["seconds"]
    return {"models": models, "job": dict(job, seconds=seconds),
            "missing": [t for t in TOOLS if not shutil.which(t)]}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, content_type="application/json", headers=()):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for key, value in (("Content-Type", content_type), ("Content-Length", str(len(body))),
                           ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), *headers):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def local_host(self) -> bool:
        """Refuse other host names, so a rebound DNS name cannot read the page and its token."""
        port = self.server.server_address[1]
        if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return True
        self.reply(403, {"message": "Open this page as http://localhost"})
        return False

    def do_GET(self):
        if not self.local_host():
            return
        if self.path == "/":
            page = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
            self.reply(200, page.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
        elif self.path == "/status":
            self.reply(200, status())
        elif self.path == "/image" and job["state"] == "done":
            kind = "custom" if job["custom"] else "release"
            name = f"snappy-{job['model']}-{kind}{Path(job['output']).suffix}"
            self.reply(200, (ROOT / job["output"]).read_bytes(), "application/octet-stream",
                       [("Content-Disposition", f'attachment; filename="{name}"')])
        else:
            self.reply(404, {"message": "Not found"})

    def do_POST(self):
        if not self.local_host():
            return
        self.close_connection = True  # a refused request may leave an unread body
        if not secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN):
            return self.reply(403, {"message": "Reload the page and try again."})
        url = urlsplit(self.path)
        size = int(self.headers.get("Content-Length") or 0)
        if url.path == "/upload":
            self.upload(parse_qs(url.query).get("input", [""])[0], size)
        elif url.path == "/build" and size < 10000:
            self.start_build(self.rfile.read(size))
        elif url.path == "/updates":
            self.reply(200, {"message": check_updates()})
        else:
            self.reply(404, {"message": "Not found"})

    def upload(self, key, size):
        expected = next((spec["inputs"][key][1] for spec in MODELS.values() if key in spec["inputs"]), None)
        if expected is None or not 0 < size <= MAX_UPLOAD:
            return self.reply(400, {"message": "That is not a stock file this page knows."})
        if not lock.acquire(blocking=False):
            return self.reply(409, {"message": "Wait for the build to finish."})
        part = stock_path(key).with_suffix(".part")
        try:
            STOCK_DIR.mkdir(parents=True, exist_ok=True)
            with part.open("wb") as handle:
                left = size
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ConnectionError("Upload ended early")
                    handle.write(chunk)
                    left -= len(chunk)
            if sha256(part) != expected:
                return self.reply(400, {"message": "Not the expected stock file (SHA-256 differs)."})
            os.replace(part, stock_path(key))
            self.reply(200, {"message": "Stock file verified."})
        finally:
            part.unlink(missing_ok=True)
            lock.release()

    def start_build(self, body):
        try:
            request = json.loads(body)
            model, features = request["model"], request.get("features")
            command, output = build_command(model, features)
        except (ValueError, KeyError, TypeError) as error:
            return self.reply(400, {"message": str(error) or "Bad request"})
        if not all(stock_path(k).is_file() for k in MODELS[model]["inputs"]):
            return self.reply(400, {"message": "Add the stock files first."})
        if not lock.acquire(blocking=False):
            return self.reply(409, {"message": "A build is already running."})
        job.update(state="building", message="Building...", log="", model=model,
                   custom=features is not None, sha256="", output="", started=time.time(), seconds=0)
        threading.Thread(target=build, args=(command, output, features is not None), daemon=True).start()
        self.reply(202, {"message": "Started"})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"Open http://localhost:{PORT}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
