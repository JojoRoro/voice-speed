#!/bin/sh
# Owner-run, from the application menu or by hand. Opens the installed app and asks KDE for two things that the sandboxed
# app cannot do itself. Both end when the app closes. The first run adds the app to the menu.
#   - The pointer turns blue. A desktop has one pointer, so yours turns blue too.
#     To reset it by hand: plasma-apply-cursortheme breeze_cursors
#   - The small control bar stays on top and out of the shared picture, and does not
#     take the keyboard. This needs KDE Plasma 6.6. Without it the app keeps its window.
set -eu
app=io.github.JojoRoro.VoiceSpeed
here=$(cd "$(dirname "$0")" && pwd)
self=$here/$(basename "$0")

# Puts the app into the application menu, with a copy of this script that the entry opens.
# It takes the place of the entry inside the Flatpak, which is hidden because it cannot run a script.
data=${XDG_DATA_HOME:-$HOME/.local/share}
entry=$data/applications/$app.desktop

add_to_menu() {
    folder=$data/voice-speed
    mkdir -p "$folder" "$data/applications"
    if [ "$here" != "$folder" ]; then
        for file in start.sh update.sh; do
            [ -e "$here/$file" ] || continue
            cp "$here/$file" "$folder/$file.new"
            mv "$folder/$file.new" "$folder/$file" # in one step, because it can be running
        done
    fi
    {
        printf '[Desktop Entry]\nType=Application\nName=Voice Speed\nComment=An agent that uses your desktop for you\n'
        printf 'Exec=sh "%s/start.sh"\nIcon=%s\nCategories=Utility;\nStartupNotify=true\nStartupWMClass=%s\n' "$folder" "$app" "$app"
        # The entry disappears when the app is uninstalled.
        for exports in "${FLATPAK_USER_DIR:-$data/flatpak}" /var/lib/flatpak; do
            [ -e "$exports/exports/bin/$app" ] || continue
            echo "TryExec=$exports/exports/bin/$app"
            break
        done
    } > "$entry.new"
    mv "$entry.new" "$entry"
    kbuildsycoca6 > /dev/null 2>&1 || true # KDE finds it by itself too, but later
    echo "Voice Speed is now in your application menu."
}
if [ "${1:-}" = --install ]; then # update.sh does this
    add_to_menu
    exit
fi
[ -e "$entry" ] || add_to_menu || echo "Could not add Voice Speed to the application menu."

# When it is already open, this only brings its window to the front. While it opens or closes, this waits for a moment.
exec 9> "${XDG_RUNTIME_DIR:-/tmp}/voice-speed.lock"
tries=50
while command -v flock > /dev/null && [ "$tries" -gt 0 ] && ! flock -n 9; do
    case $(gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.NameHasOwner "$app" 2> /dev/null) in
    "(true,)") exec flatpak run --no-a11y-bus "$app" 9>&- ;;
    esac
    sleep .2
    tries=$((tries - 1))
done

blue=Oxygen_Blue
state=${XDG_STATE_HOME:-$HOME/.local/state}
saved=$state/voice-speed-cursor # outlives a crash, so the next run still restores
bar=voice-speed-bar
script= cursor=

restore() {
    test -s "$saved" || return 0 # another copy already restored it
    plasma-apply-cursortheme "$(cat "$saved")" && rm "$saved"
}

kwin() { # OBJECT METHOD [ARGUMENT...]
    object=$1 method=$2
    shift 2
    gdbus call --session --dest org.kde.KWin --object-path "$object" --method "org.kde.kwin.$method" "$@" 2> /dev/null
}

finish() {
    if [ -n "$script" ]; then
        kwin /Scripting Scripting.unloadScript "$bar" > /dev/null || true
        rm -f "$script"
    fi
    [ -z "$cursor" ] || restore
}
trap finish EXIT
trap 'exit 1' HUP INT TERM

if plasma-apply-cursortheme --list-themes 2>/dev/null | grep -qF "[$blue]"; then
    mkdir -p "$state"
    now=$(kreadconfig6 --file kcminputrc --group Mouse --key cursorTheme --default breeze_cursors)
    # Still blue with a saved theme means the last run never restored it.
    test "$now" = "$blue" && test -s "$saved" || echo "$now" > "$saved"
    cursor=yes
    plasma-apply-cursortheme "$blue" || echo "Could not turn the pointer blue."
else
    echo "The $blue cursor theme is not installed. Keeping your pointer."
fi

case $(kwin /Scripting Scripting.isScriptLoaded "$bar") in
"(true,)") ;; # another copy of this script takes care of it
"(false,)")
    script=$(mktemp "${XDG_RUNTIME_DIR:-/tmp}/voice-speed-bar.XXXXXX")
    cat > "$script" << 'JS'
// Runs inside KDE's window manager. It only changes windows of this app.
const app = "io.github.JojoRoro.VoiceSpeed";
const ours = w => w.desktopFileName === app;
const isBar = w => ours(w) && w.caption.startsWith("Voice Speed controls");
const isMain = w => ours(w) && w.caption.startsWith("Voice Speed") && !isBar(w);
const typing = w => w.caption.includes("typing");
let last = null; // the window that had the keyboard before the bar
let place = null; // where the user moved the bar to

function giveBack() {
    const all = workspace.stackingOrder;
    const here = w => w.onAllDesktops || w.desktops.includes(workspace.currentDesktop);
    const next = all.includes(last) && !last.minimized ? last
        : all.filter(w => w.normalWindow && !w.minimized && here(w) && !isBar(w)).pop();
    if (next)
        workspace.activeWindow = next;
}

function activated(w) {
    if (w && isBar(w)) {
        if (!typing(w))
            giveBack();
    } else if (!w || !ours(w) || isMain(w)) {
        last = w;
    }
}

function put(w) {
    const area = workspace.clientArea(KWin.PlacementArea, w), size = w.frameGeometry;
    const inside = place && place.x >= area.x && place.y >= area.y
        && place.x + size.width <= area.x + area.width && place.y + size.height <= area.y + area.height;
    w.frameGeometry = {
        x: inside ? place.x : Math.round(area.x + (area.width - size.width) / 2),
        y: inside ? place.y : area.y + 8,
        width: size.width, height: size.height
    };
}

function added(w) {
    if (!ours(w) || !("excludeFromCapture" in w))
        return;
    w.excludeFromCapture = true;
    if (isMain(w)) {
        callDBus(app, "/" + app.replace(/\./g, "/"), "org.gtk.Actions", "Activate", "floating", [], {});
        return;
    }
    w.keepAbove = true;
    if (!isBar(w))
        return;
    w.onAllDesktops = w.skipTaskbar = w.skipPager = w.skipSwitcher = true;
    put(w);
    w.interactiveMoveResizeFinished.connect(() => { place = { x: w.frameGeometry.x, y: w.frameGeometry.y }; });
    w.captionChanged.connect(() => {
        if (typing(w))
            workspace.activeWindow = w;
        else if (w.active)
            giveBack();
    });
    if (w.active)
        giveBack();
}

activated(workspace.activeWindow);
workspace.windowActivated.connect(activated);
workspace.windowAdded.connect(added);
workspace.windowList().forEach(added);
JS
    number=$(kwin /Scripting Scripting.loadScript "$script" "$bar" | tr -dc '0-9-')
    kwin "/Scripting/Script$number" Script.run > /dev/null || echo "Could not set up the small control bar."
    ;;
*) echo "KDE's window manager does not answer, so there is no small control bar." ;;
esac
flatpak run --no-a11y-bus "$app" 9>&-
