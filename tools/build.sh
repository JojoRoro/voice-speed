#!/bin/sh
# Python only. Use the installed runtime directly, without an SDK or downloads.
set -eu
cd "$(dirname "$0")/.."
id=io.github.JojoRoro.VoiceSpeed
manifest=$id.json
python3 -B tools/check_permissions.py "$manifest"
mkdir -p .build
work=$(mktemp -d .build/build.XXXXXX)
flatpak build-init "$work" "$id" org.gnome.Platform org.gnome.Platform 50
install -Dm755 src/main.py "$work/files/bin/voice-speed"
install -m644 src/access.py src/portal.py src/pad.py src/preview.py src/proof.py "$work/files/bin/"
flatpak build-finish --no-inherit-permissions --socket=wayland --command=voice-speed "$work"
python3 -B tools/check_permissions.py "$manifest" "$work/metadata"
flatpak build-export .build/repo "$work"
# The runtime address lets an installer offer GNOME 50 if it is missing.
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    .build/repo .build/voice-speed.flatpak "$id"
echo "Checked $work/metadata and built .build/voice-speed.flatpak"
