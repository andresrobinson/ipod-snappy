#!/usr/bin/env python3
"""Check what Snappy needs and install what is missing, asking before each step.

  python install.py           check, then offer to install
  python install.py --check   check only, change nothing
"""

import importlib.util
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Windows and WSL share this folder but cannot share a virtual environment.
VENV = ROOT / "local" / f"venv-{sys.platform}"
PIP_PACKAGES = {"pygpod": "pygpod==0.2.3", "mutagen": "mutagen", "PIL": "Pillow>=12.1.0",
                "numpy": "numpy", "pytest": "pytest"}
# command -> (apt package, needed for)
LINUX_COMMANDS = {
    "make": ("make", "firmware builds"),
    "gcc": ("gcc", "tests"),
    "arm-none-eabi-gcc": ("gcc-arm-none-eabi", "firmware builds"),
    "git": ("git", "update check"),
    "ffmpeg": ("ffmpeg", "music sync"),
    "ffprobe": ("ffmpeg", "music sync"),
}
WINGET = {"ffmpeg": "Gyan.FFmpeg", "ffprobe": "Gyan.FFmpeg", "git": "Git.Git"}


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def missing_modules() -> list[str]:
    """pip packages the project environment (or, without one, this Python) cannot import."""
    python = venv_python() if venv_python().exists() else Path(sys.executable)
    code = ("import importlib.util as u,sys;"
            "print(' '.join(m for m in sys.argv[1:] if u.find_spec(m) is None))")
    result = subprocess.run([str(python), "-c", code, *PIP_PACKAGES],
                            capture_output=True, text=True, check=True)
    return result.stdout.split()


def missing_commands(commands, which=shutil.which) -> list[str]:
    return [name for name in commands if not which(name)]


def report(title: str, names, missing, purpose=None) -> None:
    print(f"\n{title}")
    for name in names:
        note = f"  ({purpose[name]})" if purpose else ""
        print(f"  [{'MISSING' if name in missing else '  ok   '}] {name}{note}")


def run_if_agreed(command: list[str], check_only: bool) -> None:
    text = subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command)
    if check_only:
        print(f"\nTo install: {text}")
    elif input(f"\nRun `{text}`? [y/N] ").strip().lower() == "y":
        if subprocess.run(command).returncode:
            print("That command failed. Fix the error above and run the installer again.")


def install_modules(check_only: bool) -> None:
    missing = missing_modules()
    report("Python packages", PIP_PACKAGES, missing)
    if not missing:
        return
    if not venv_python().exists():
        run_if_agreed([sys.executable, "-m", "venv", "--system-site-packages", str(VENV)], check_only)
    if venv_python().exists() or check_only:
        run_if_agreed([str(venv_python()), "-m", "pip", "install",
                       *(PIP_PACKAGES[m] for m in missing)], check_only)


def linux(check_only: bool) -> None:
    missing = missing_commands(LINUX_COMMANDS)
    report("Programs", LINUX_COMMANDS, missing, {k: v[1] for k, v in LINUX_COMMANDS.items()})
    packages = sorted({LINUX_COMMANDS[name][0] for name in missing})
    if not all(importlib.util.find_spec(m) for m in ("venv", "ensurepip")):
        packages.append("python3-venv")
    if packages:
        if shutil.which("apt-get"):
            run_if_agreed(["sudo", "apt-get", "install", "--no-install-recommends", *packages], check_only)
        else:
            print(f"\nInstall these with your package manager: {', '.join(packages)}")
    install_modules(check_only)


def windows(check_only: bool) -> None:
    """Sync runs natively on Windows; firmware builds run inside WSL."""
    names = ("git", "ffmpeg", "ffprobe", "wsl")
    missing = missing_commands(names)
    report("Windows programs", names, missing)
    for package in sorted({WINGET[name] for name in missing if name in WINGET}):
        run_if_agreed(["winget", "install", "--exact", "--id", package], check_only)
    install_modules(check_only)
    print("\n--- Inside WSL (needed to build firmware) ---")
    if "wsl" in missing or subprocess.run(["wsl", "-e", "true"], capture_output=True).returncode:
        print("WSL with a Linux distribution is not ready.")
        return run_if_agreed(["wsl", "--install", "-d", "Ubuntu"], check_only)
    subprocess.run(["wsl", "--cd", str(ROOT), "-e", "python3", "install.py",
                    *(["--check"] if check_only else [])])


if __name__ == "__main__":
    if sys.version_info < (3, 12):
        sys.exit("Python 3.12 or later is required.")
    sys.stdout.reconfigure(line_buffering=True)  # keep order with the programs it runs
    check = "--check" in sys.argv[1:]
    (windows if sys.platform == "win32" else linux)(check)
