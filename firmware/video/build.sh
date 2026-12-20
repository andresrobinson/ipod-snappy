#!/usr/bin/env bash
set -eu
STOCK=$(realpath "${VIDEO_STOCK:?Set VIDEO_STOCK}")
export STOCK PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/patch"
export TMPDIR="$(pwd)/../../../build"
mkdir -p "$TMPDIR"
patches=$(sed -n 's/^RELEASE_PATCHES := //p' Makefile)
make -B OBJ=../../../build/video/release
make -B OBJ=../../../build/video/albpl11 PATCHES="$patches,album_rows,main_playlists,screenshot" SNAPPY_VERSION="Snappy 0.8.12 TEST albpl11"
