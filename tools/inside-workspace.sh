#!/bin/sh
# Started by the nested KWin after opening its socket.
set -eu
test "$#" = 0
test "$WAYLAND_DISPLAY" = wayland-proof
test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
test "${XDG_CONFIG_HOME%/config}/run" = "$XDG_RUNTIME_DIR"
dbus-update-activation-environment WAYLAND_DISPLAY XDG_CURRENT_DESKTOP
bus=$(gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
    --method org.freedesktop.DBus.GetId | cut -d "'" -f 2)
test "${#bus}" = 32
plasmashell &
shell_pid=$!
trap 'kill "$shell_pid" 2>/dev/null || true' EXIT
flatpak run --user --die-with-parent --no-a11y-bus --no-documents-portal \
    --env=PROOF_BUS="$bus" io.github.JojoRoro.VoiceSpeed
