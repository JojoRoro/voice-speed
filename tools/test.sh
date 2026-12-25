#!/bin/sh
# Isolated unit tests, every file at the same time. No desktop, microphone or network.
# tools/test-window.sh runs the ones that need a display.
#   tools/test.sh [NAME...]    for example: tools/test.sh agent hands
set -eu
cd "$(dirname "$0")/.."
mkdir -p .build
work=$(mktemp -d .build/test.XXXXXX)
flatpak build-init "$work" io.github.JojoRoro.VoiceSpeed org.gnome.Platform org.gnome.Platform 50
for directory in src tests tools; do
    mkdir "$work/files/$directory"
    install -m644 "$directory"/*.py "$work/files/$directory/"
done
install -m644 tools/start.sh tools/update.sh "$work/files/tools/"
[ $# -gt 0 ] || set -- $(cd tests && ls test_*.py | grep -v test_window | sed 's/^test_//; s/\.py$//')
for name in "$@"; do
    (
        flatpak build --runtime --readonly --build-dir=/app --die-with-parent \
            --env=GST_REGISTRY=/tmp/registry.bin --env=PYTHONPATH=/app/src:/app \
            "$work" timeout 120 python3 -B -m unittest "tests.test_$name" > "$work/$name.log" 2>&1 || touch "$work/failed"
    ) &
done
wait
for name in "$@"; do
    echo "== $name: $(tail -n 1 "$work/$name.log") $(grep -o '^Ran .*' "$work/$name.log")"
done
[ ! -e "$work/failed" ] || { for name in "$@"; do tail -n 1 "$work/$name.log" | grep -q '^OK' || cat "$work/$name.log"; done; exit 1; }
