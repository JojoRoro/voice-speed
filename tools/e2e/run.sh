#!/bin/sh
# Runs inside tools/hidden-desktop.sh. Installs the built bundle there and plays one plan.
#   tools/hidden-desktop.sh tools/e2e/run.sh PLAN.json SCRIPT.json
# With the scope "workspace" in the plan, the real tools/start.sh opens the workspace, and the practice window is in it.
set -eu
cd "$(dirname "$0")/../.."
id=io.github.JojoRoro.VoiceSpeed
case "$HIDDEN" in */.build/hidden*) ;; *) echo "Only for the hidden desktop"; exit 1 ;; esac
flatpak install --user --noninteractive --no-deps --no-related --bundle "${BUNDLE:-.build/voice-speed.flatpak}" > "$HIDDEN/install.log" 2>&1
# KDE's own switch for unattended sharing. It exists only in this private permission store.
for table in remote-desktop screencast; do
    gdbus call --session --dest org.freedesktop.impl.portal.PermissionStore \
        --object-path /org/freedesktop/impl/portal/PermissionStore \
        --method org.freedesktop.impl.portal.PermissionStore.SetPermission \
        kde-authorized true "$table" "$id" "['yes']" > /dev/null
done
gdbus call --session --dest org.freedesktop.impl.portal.PermissionStore \
    --object-path /org/freedesktop/impl/portal/PermissionStore \
    --method org.freedesktop.impl.portal.PermissionStore.SetPermission \
    kde-authorized true remote-desktop "" "['yes']" > /dev/null
if [ -n "${PLASMA:-}" ]; then
    plasmashell > "$HIDDEN/plasma.log" 2>&1 &
    sleep 2
fi
test -d .build/practice || flatpak build-init .build/practice org.example.Practice org.gnome.Platform org.gnome.Platform 50
# What tools/start.sh does for the control bar. BAR=0 plays a desktop without it, and BAR_AT=X,Y puts it there.
if [ "${BAR:-1}" = 1 ]; then
    sed -n "/<< 'JS'/,/^JS\$/p" tools/start.sh | sed '1d;$d' > "$HIDDEN/bar.js"
    [ -z "${BAR_AT:-}" ] || sed -i "s/^let place = null;/let place = { x: ${BAR_AT%,*}, y: ${BAR_AT#*,} };/" "$HIDDEN/bar.js"
    kwin="gdbus call --session --dest org.kde.KWin"
    number=$($kwin --object-path /Scripting --method org.kde.kwin.Scripting.loadScript "$HIDDEN/bar.js" bar | tr -dc 0-9)
    $kwin --object-path "/Scripting/Script$number" --method org.kde.kwin.Script.run > /dev/null
fi
python3 -B tools/e2e/server.py "$HIDDEN/port" "$2" "$HIDDEN/server.log" 2> "$HIDDEN/server.err" &
server=$!
room= # the runtime folder of the workspace, if the practice window belongs there
practice() { # [LOG]
    exec flatpak build --runtime --socket=wayland ${room:+--env=WAYLAND_DISPLAY=wayland-voice-speed} --die-with-parent --bind-mount=/app/e2e="$PWD/tools/e2e" \
        --bind-mount=/app/out="$HIDDEN" .build/practice python3 -B /app/e2e/target.py "/app/out/${1:-target}.log" > "$HIDDEN/${1:-target}.err" 2>&1
}
! grep -q '"scope": "workspace"' "$1" || room=$XDG_RUNTIME_DIR/voice-speed
if [ -n "$room" ]; then
    (
        until [ -S "$room/wayland-voice-speed" ]; do sleep .1; done
        sleep "${TARGET_BEGINS:-1}"
        export XDG_RUNTIME_DIR="$room" WAYLAND_DISPLAY=wayland-voice-speed
        practice
    ) &
else
    practice &
fi
target=$!
# OUTSIDE=1 also puts a practice window on the outer desktop, where the user works. KWIN=FILE runs one more KWin script.
if [ -n "${OUTSIDE:-}" ]; then ( room=; practice outside ) & fi
if [ -n "${KWIN:-}" ]; then
    number=$(gdbus call --session --dest org.kde.KWin --object-path /Scripting --method org.kde.kwin.Scripting.loadScript "$PWD/$KWIN" extra | tr -dc 0-9)
    gdbus call --session --dest org.kde.KWin --object-path "/Scripting/Script$number" --method org.kde.kwin.Script.run > /dev/null
fi
[ -z "${TARGET_ENDS:-}" ] || ( sleep "$TARGET_ENDS"; kill $target ) &
trap 'kill $server $target 2> /dev/null || true' EXIT
sleep 2
port=$(cat "$HIDDEN/port")
plan=$(python3 -c "import json,sys; print(json.dumps({**json.load(open(sys.argv[1])), 'port': int(sys.argv[2])}))" "$1" "$port")
python3 -B tools/e2e/user.py ${STEPS:-} > "$HIDDEN/user.log" 2>&1 &
for at in ${SHOTS:-6}; do
    ( sleep "$at"; python3 -B tools/screenshot.py "$HIDDEN/shot$at.png" ) &
done
drive() {
    timeout -k 2 "${DRIVER_LIMIT:-45}" "$@" > "$HIDDEN/driver.log" 2> "$HIDDEN/driver.err" || echo "driver exit $?" >> "$HIDDEN/driver.log"
}
if [ -n "$room" ]; then # start.sh believes that it opens the app
    mkdir "$HIDDEN/bin"
    real=$(command -v flatpak)
    cat > "$HIDDEN/bin/flatpak" <<SH
#!/bin/sh
[ "\$*" = "run --no-a11y-bus $id" ] || exec $real "\$@"
exec $real run --user --no-a11y-bus --env=PLAN="\$PLAN" --command=python3 $id -B - < "$PWD/tools/e2e/driver.py"
SH
    chmod +x "$HIDDEN/bin/flatpak"
    export PLAN="$plan"
    PATH="$HIDDEN/bin:$PATH" drive sh tools/start.sh
else
    drive flatpak run --user --no-a11y-bus --env=PLAN="$plan" --command=python3 "$id" -B - < tools/e2e/driver.py
fi
python3 -B tools/screenshot.py "$HIDDEN/end.png"
timeout 3 pw-cli info 0 > /dev/null 2>&1 && echo "PipeWire alive" >> "$HIDDEN/driver.log" || echo "PIPEWIRE DEAD" >> "$HIDDEN/driver.log"
