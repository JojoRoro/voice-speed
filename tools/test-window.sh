#!/bin/sh
# Tests that need a display. They run in the hidden desktop, never on yours.
set -eu
cd "$(dirname "$0")/.."
if [ "${1:-}" != --inside ]; then
    NAME=tests LIMIT=90 tools/hidden-desktop.sh tools/test-window.sh --inside && status=0 || status=$?
    cat .build/hidden-tests/*-tests.log
    exit "$status"
fi
test -d .build/probe || flatpak build-init .build/probe io.github.JojoRoro.VoiceSpeed org.gnome.Platform org.gnome.Platform 50
for name in window window_meeting settings_ui; do
    flatpak build --runtime --socket=wayland --die-with-parent --bind-mount=/app/src="$PWD/src" \
        --bind-mount=/app/tests="$PWD/tests" --env=PYTHONPATH=/app/src:/app \
        .build/probe timeout 60 python3 -B -m unittest "tests.test_$name" > "$HIDDEN/$name-tests.log" 2>&1 || touch "$HIDDEN/failed" &
done
wait
test ! -e "$HIDDEN/failed"
