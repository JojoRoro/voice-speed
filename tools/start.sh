#!/bin/sh
# Owner-run. Opens the installed app and keeps the pointer blue until it closes.
# A desktop has one pointer, so yours turns blue too. The sandboxed app cannot
# change it, which is why this script does. To reset it by hand:
#   plasma-apply-cursortheme breeze_cursors
set -eu
blue=Oxygen_Blue
state=${XDG_STATE_HOME:-$HOME/.local/state}
saved=$state/voice-speed-cursor # outlives a crash, so the next run still restores

restore() {
    test -s "$saved" || return 0 # another copy already restored it
    plasma-apply-cursortheme "$(cat "$saved")" && rm "$saved"
}

if plasma-apply-cursortheme --list-themes 2>/dev/null | grep -qF "[$blue]"; then
    mkdir -p "$state"
    now=$(kreadconfig6 --file kcminputrc --group Mouse --key cursorTheme --default breeze_cursors)
    # Still blue with a saved theme means the last run never restored it.
    test "$now" = "$blue" && test -s "$saved" || echo "$now" > "$saved"
    trap restore EXIT
    trap 'exit 1' HUP INT TERM
    plasma-apply-cursortheme "$blue" || echo "Could not turn the pointer blue."
else
    echo "The $blue cursor theme is not installed. Keeping your pointer."
fi
flatpak run --no-a11y-bus io.github.JojoRoro.VoiceSpeed
