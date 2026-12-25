#!/bin/sh
# Owner-run. Installs the app, or the newest build of a release channel over whatever is installed now, and puts it
# into the application menu.
# Settings and keys stay, in both directions.
#   sh update.sh            the normal release
#   sh update.sh preview    the newest features, tested less
# It also replaces this file, and start.sh if that is next to it.
set -eu
case "${1:-normal}" in
normal) from=latest/download ;;
preview) from=download/preview ;;
*) echo "Use: sh update.sh [normal|preview]"; exit 2 ;;
esac
here=$(cd "$(dirname "$0")" && pwd)
new=$(mktemp -d)
trap 'rm -rf "$new"' EXIT
trap 'exit 1' HUP INT TERM
cd "$new"
for file in SHA256SUMS voice-speed-x86_64.flatpak start.sh update.sh; do
    curl --fail --location --silent --show-error --remote-name \
        "https://github.com/JojoRoro/voice-speed/releases/$from/$file"
done
sha256sum --check --strict --quiet SHA256SUMS
if ! LC_ALL=C flatpak install --user --noninteractive --bundle voice-speed-x86_64.flatpak > log 2>&1; then
    grep -q 'already installed' log || { cat log; exit 1; }
    echo "You already have the newest build of this channel."
fi
for file in start.sh update.sh; do
    [ -e "$here/$file" ] || continue
    cp "$file" "$here/$file.new"
    mv "$here/$file.new" "$here/$file" # in one step, because this file is still running
done
sh ./start.sh --install
echo "If it is open, close it and open it again."
