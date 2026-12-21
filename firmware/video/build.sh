#!/usr/bin/env bash
set -eu
STOCK=$(realpath "${VIDEO_STOCK:?Set VIDEO_STOCK}")
export STOCK PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/patch"
export TMPDIR="$(pwd)/../../../build"
mkdir -p "$TMPDIR"
make -B OBJ=../../../build/video/release
