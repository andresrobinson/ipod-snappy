#!/usr/bin/env bash
set -eu
export PYTHONDONTWRITEBYTECODE=1
root=$(dirname "$0")/..
"$root/firmware/video/build.sh"
"$root/firmware/mini/build.sh"
python3 "$root/firmware/classic/build.py"
cd "$root"
sha256sum -c firmware/releases.sha256
