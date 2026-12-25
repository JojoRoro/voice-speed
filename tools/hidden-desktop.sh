#!/bin/sh
# Developer tool. Runs one command in a private, invisible KDE session with its own
# bus, PipeWire, portals, settings and home folder. Nothing reaches the real desktop.
#   tools/hidden-desktop.sh COMMAND [ARGUMENT...]
# Files and logs stay in $HIDDEN, .build/hidden/. Set NAME to run two at once.
set -eu
cd "$(dirname "$0")/.."
if [ "${1:-}" = --inside ]; then
    shift
    export WAYLAND_DISPLAY=hidden XDG_CURRENT_DESKTOP=KDE QT_QPA_PLATFORM=wayland
    dbus-update-activation-environment WAYLAND_DISPLAY XDG_CURRENT_DESKTOP QT_QPA_PLATFORM
    # Policy only. This session must not open real microphones, speakers or Bluetooth.
    pipewire > "$HIDDEN/pipewire.log" 2>&1 &
    one=$!
    until [ -S "$XDG_RUNTIME_DIR/pipewire-0" ]; do sleep .05; done
    DBUS_SYSTEM_BUS_ADDRESS=unix:path=/nonexistent wireplumber > "$HIDDEN/wireplumber.log" 2>&1 &
    two=$!
    pipewire-pulse > "$HIDDEN/pulse.log" 2>&1 &
    three=$!
    sleep 2
    status=0
    "$@" || status=$?
    echo "$status" > "$HIDDEN/status"
    kill "$one" "$two" "$three" 2> /dev/null || true
    exit 0
fi
export HIDDEN="$PWD/.build/hidden${NAME:+-$NAME}"
rm -rf "$HIDDEN"
mkdir -p "$HIDDEN/config/wireplumber/wireplumber.conf.d"
mkdir -m 700 "$HIDDEN/run" "$HIDDEN/home" "$HIDDEN/data" "$HIDDEN/cache" "$HIDDEN/state"
cat > "$HIDDEN/config/wireplumber/wireplumber.conf.d/no-hardware.conf" <<CONF
wireplumber.profiles = {
  main = { hardware.audio = disabled, hardware.bluetooth = disabled, hardware.video-capture = disabled }
}
CONF
# Without this, the portal asks itself for realtime priority while it opens a picture and can block for 25 seconds.
mkdir -p "$HIDDEN/config/pipewire/client.conf.d"
echo 'context.properties = { module.rt = false }' > "$HIDDEN/config/pipewire/client.conf.d/no-realtime.conf"
printf '[Mouse]\ncursorTheme=Oxygen_Blue\n' > "$HIDDEN/config/kcminputrc"
printf '[Layout]\nUse=true\nLayoutList=%s\n' "${LAYOUT:-us}" > "$HIDDEN/config/kxkbrc"
# As if the user had accepted the shortcut dialog before.
cat > "$HIDDEN/config/kglobalshortcutsrc" <<CONF
[io.github.JojoRoro.VoiceSpeed]
_k_friendly_name=io.github.JojoRoro.VoiceSpeed
allow=Meta+Shift+Return,Meta+Shift+Return,Allow the action shown
stop=Meta+Shift+Backspace,Meta+Shift+Backspace,Stop the agent
talk=Meta+Shift+Space,Meta+Shift+Space,Turn the microphone on or off
type=Meta+Shift+T,Meta+Shift+T,Type to the agent
CONF
printf '[Wallet]\nEnabled=%s\nFirst Use=false\n' "${WALLET:-false}" > "$HIDDEN/config/kwalletrc"
# ABOVE=1 keeps the app's window visible, as the README suggests.
if [ -n "${ABOVE:-}" ]; then
    printf '[General]\ncount=1\nrules=1\n[1]\nDescription=above\nabove=true\naboverule=2\nposition=%s\npositionrule=2\ntitle=Voice Speed\ntitlematch=1\n' \
        "${ABOVE_AT:-800,40}" > "$HIDDEN/config/kwinrulesrc"
fi
env -u DISPLAY -u WAYLAND_DISPLAY -u XAUTHORITY -u PIPEWIRE_RUNTIME_DIR -u PULSE_SERVER -u PULSE_RUNTIME_PATH \
    HOME="$HIDDEN/home" XDG_RUNTIME_DIR="$HIDDEN/run" XDG_CONFIG_HOME="$HIDDEN/config" \
    XDG_DATA_HOME="$HIDDEN/data" XDG_CACHE_HOME="$HIDDEN/cache" XDG_STATE_HOME="$HIDDEN/state" \
    FLATPAK_USER_DIR="$HIDDEN/flatpak" KWIN_SCREENSHOT_NO_PERMISSION_CHECKS=1 \
    timeout "${LIMIT:-180}" dbus-run-session -- kwin_wayland --virtual --no-lockscreen --socket hidden \
    ${XWAYLAND:+--xwayland} --width "${WIDTH:-1280}" --height "${HEIGHT:-800}" --scale "${SCALE:-1}" \
    --exit-with-session "$PWD/tools/hidden-desktop.sh --inside $*" > "$HIDDEN/kwin.log" 2>&1 || true
exit "$(cat "$HIDDEN/status" 2> /dev/null || echo 1)"
