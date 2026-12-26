#!/bin/sh
# Build the helper binaries in this script's directory.
# Usage: scripts/build.sh
set -eu

dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$dir"

cc -O2 -o xwin xwin.c -lXtst -lX11
cc -O2 -o kwinpointer kwinpointer.c fake-input-protocol.c $(pkg-config --cflags --libs wayland-client x11)
# The daemon binary is named xwaylandvideobridge so KWin reports that
# resourceClass and Snowhush's window filter ignores the overlay. Do not rename.
rm -f cursor-daemon
cc -O2 -o xwaylandvideobridge cursor-daemon.c wlr-layer-shell-unstable-v1-protocol.c $(pkg-config --cflags --libs wayland-client cairo pangocairo x11 gio-2.0) -lm
