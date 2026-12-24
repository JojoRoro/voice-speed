#!/bin/sh
# Only a Python import and plugin check, no app startup or portal calls.
set -eu
cd "$(dirname "$0")/.."
mkdir -p .build
probe=$(mktemp -d .build/runtime.XXXXXX)
flatpak build-init "$probe" io.github.JojoRoro.VoiceSpeed org.gnome.Platform org.gnome.Platform 50
flatpak build --runtime --readonly --build-dir=/app --die-with-parent \
    --env=GST_REGISTRY=/tmp/registry.bin "$probe" python3 -B - < tools/check_runtime.py
