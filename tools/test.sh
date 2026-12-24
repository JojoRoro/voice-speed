#!/bin/sh
# Isolated unit tests. No Wayland socket, desktop bus, microphone or network.
set -eu
cd "$(dirname "$0")/.."
mkdir -p .build
work=$(mktemp -d .build/test.XXXXXX)
flatpak build-init "$work" io.github.JojoRoro.VoiceSpeed org.gnome.Platform org.gnome.Platform 50
for directory in src tests tools; do
    mkdir "$work/files/$directory"
    install -m644 "$directory"/*.py "$work/files/$directory/"
done
install -m644 tools/start.sh "$work/files/tools/"
flatpak build --runtime --readonly --build-dir=/app --die-with-parent \
    --env=GST_REGISTRY=/tmp/registry.bin "$work" python3 -B -m unittest discover -s tests -v
