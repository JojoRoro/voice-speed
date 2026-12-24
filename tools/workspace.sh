#!/bin/sh
# Owner-run experiment. No arguments or commands from the Flatpak.
set -eu
test "$#" = 0
test "${XDG_SESSION_TYPE:-}" = wayland
cd "$(dirname "$0")/.."
case "$WAYLAND_DISPLAY" in
    /*) outer=$WAYLAND_DISPLAY ;;
    *) outer=$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY ;;
esac
test -S "$outer"
mkdir -p .build
work=$(mktemp -d "$PWD/.build/workspace.XXXXXX")
echo "Private workspace files: $work"
export FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/flatpak}"
export PIPEWIRE_RUNTIME_DIR="${PIPEWIRE_RUNTIME_DIR:-$XDG_RUNTIME_DIR}"
export XDG_RUNTIME_DIR="$work/run" XDG_CONFIG_HOME="$work/config"
export XDG_DATA_HOME="$work/data" XDG_CACHE_HOME="$work/cache" XDG_STATE_HOME="$work/state"
mkdir -m 700 "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME"
# The workspace has its own pointer. Blue tells it apart from yours.
printf '[Mouse]\ncursorTheme=Oxygen_Blue\n' > "$XDG_CONFIG_HOME/kcminputrc"
unset XCURSOR_THEME XCURSOR_SIZE
unset DISPLAY XAUTHORITY WAYLAND_SOCKET XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID AT_SPI_BUS_ADDRESS
export WAYLAND_DISPLAY=wayland-proof XDG_CURRENT_DESKTOP=KDE
exec dbus-run-session -- kwin_wayland --wayland-display "$outer" --socket wayland-proof \
    --width 1280 --height 800 --exit-with-session "$PWD/tools/inside-workspace.sh"
