#!/bin/sh
# Developer tool. Switches between two bundles, there and back, and checks that settings survive.
#   tools/check-channels.sh OTHER.flatpak NEW.flatpak
# Uses its own Flatpak folder, home and settings under .build/, never yours.
set -eu
cd "$(dirname "$0")/.."
id=io.github.JojoRoro.VoiceSpeed
mkdir -p .build
work=$(mktemp -d "$PWD/.build/channels.XXXXXX")
other=$(realpath "$1") new=$(realpath "$2")
mkdir "$work/home"
export FLATPAK_USER_DIR="$work/flatpak" HOME="$work/home"

try() { # BUNDLE STEP
    flatpak install --user --noninteractive --no-related --no-deps --bundle "$1" > /dev/null
    flatpak run --user --no-a11y-bus --command=python3 "$id" -B - "$2" < tools/check_settings.py
}
try "$other" first
try "$new" switched
try "$other" switched
try "$new" switched
echo "Switching between both builds works and keeps the settings."
