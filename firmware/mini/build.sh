#!/usr/bin/env bash
set -eu
STOCK=$(realpath "${MINI_STOCK:?Set MINI_STOCK}")
export STOCK PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/patch"
export TMPDIR="$(pwd)/../../../build"
mkdir -p "$TMPDIR"
patches=$(sed -n 's/^PATCHES ?= //p' Makefile)
case "${1:-release}" in
 release)
    make -B OBJ=../../../build/mini/release OVERLAY_ID=1 PATCHES="$patches,live_fb"
    make -B OBJ=../../../build/mini/tools PATCHES=live_fb OVERLAY_ID=1 ;;
 xf2)
    make -B OBJ=../../../build/mini/xf2 PATCHES="$patches,live_fb" XFADE2=1 OVERLAY_ID=1 B11_DIAG=1
    python3 ../../../tests/mini/check_xf2_tail_calls.py ../../../build/mini/xf2 ;;
 *) exit 2 ;;
esac
