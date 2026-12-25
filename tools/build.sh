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
for file in src/*.py; do
    test "$file" = src/main.py || install -m644 "$file" "$work/files/bin/"
done
# The release or commit, so that the app can say what it is.
printf 'VERSION = "%s"\n' "$(echo "${VERSION:-development}" | tr -cd 'a-zA-Z0-9. -')" > "$work/files/bin/version.py"
install -Dm644 "assets/$id.desktop" "$work/files/share/applications/$id.desktop"
install -Dm644 assets/icon.svg "$work/files/share/icons/hicolor/scalable/apps/$id.svg"
flatpak build-finish --no-inherit-permissions \
    --share=network --socket=wayland --socket=pulseaudio --command=voice-speed "$work"
python3 -B tools/check_permissions.py "$manifest" "$work/metadata"
flatpak build-export .build/repo "$work"
# The runtime address lets an installer offer GNOME 50 if it is missing.
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    .build/repo .build/voice-speed.flatpak "$id"
echo "Checked $work/metadata and built .build/voice-speed.flatpak"
