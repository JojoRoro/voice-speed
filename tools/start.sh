#!/bin/sh
# Owner-run, from the application menu or by hand. Opens the installed app and does
# three things that the sandboxed app cannot do itself. All of them end when the app closes. The first run adds the app
# to the menu.
#   - The pointer turns blue. A desktop has one pointer, so yours turns blue too.
#     To reset it by hand: plasma-apply-cursortheme breeze_cursors
#   - The small control bar stays on top and out of the shared picture, and does not
#     take the keyboard. This needs KDE Plasma 6.6. Without it the app keeps its window.
#   - When you choose the workspace in the app, a second KDE desktop opens in a window.
#     The agent only reaches this one, and it opens next to the app. It has its own home folder in
#     ~/.local/share/voice-speed-workspace, so programs there start fresh and are not
#     signed in. They still run as you. WORKSPACE_SIZE=1600x900 changes its size.
set -eu
app=io.github.JojoRoro.VoiceSpeed
here=$(cd "$(dirname "$0")" && pwd)
self=$here/$(basename "$0")

# The part that runs inside the workspace, as its session.
if [ "${1:-}" = --inside-workspace ]; then
    echo "$PPID" > "$ROOM/kwin" # to close it from outside
    export XDG_CURRENT_DESKTOP=KDE QT_QPA_PLATFORM=wayland
    dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY XDG_CURRENT_DESKTOP QT_QPA_PLATFORM > /dev/null
    # You already chose this in the app, so this desktop does not ask again. Your own desktop still does.
    for table in remote-desktop screencast; do
        gdbus call --session --dest org.freedesktop.impl.portal.PermissionStore \
            --object-path /org/freedesktop/impl/portal/PermissionStore \
            --method org.freedesktop.impl.portal.PermissionStore.SetPermission \
            kde-authorized true "$table" "" "['yes']" > /dev/null
    done
    plasmashell > /dev/null 2>&1 &
    # The app gets the picture, mouse and keyboard of this desktop and nothing else that is on its bus.
    portal=org.freedesktop.portal
    desktop=/org/freedesktop/portal/desktop
    exec xdg-dbus-proxy "$DBUS_SESSION_BUS_ADDRESS" "$DESK" --filter \
        "--call=$portal.Desktop=$portal.RemoteDesktop.*@$desktop" \
        "--call=$portal.Desktop=$portal.ScreenCast.*@$desktop" \
        "--call=$portal.Desktop=$portal.Session.*@$desktop/*" \
        "--call=$portal.Desktop=$portal.Request.*@$desktop/*" \
        "--broadcast=$portal.Desktop=*@$desktop/*"
fi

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
script= cursor= attendant=

restore() {
    test -s "$saved" || return 0 # another copy already restored it
    plasma-apply-cursortheme "$(cat "$saved")" && rm "$saved"
}

kwin() { # OBJECT METHOD [ARGUMENT...]
    object=$1 method=$2
    shift 2
    gdbus call --session --dest org.kde.KWin --object-path "$object" --method "org.kde.kwin.$method" "$@" 2> /dev/null
}

# The only folder that Flatpak shares between the app and the outside. See src/workspace.py.
runtime=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
shared=$runtime/app/$app

workspace() { # opens it and waits until it is closed
    export ROOM="$runtime/voice-speed" DESK="$shared/desk"
    base=${XDG_DATA_HOME:-$HOME/.local/share}/voice-speed-workspace
    settings=${XDG_CONFIG_HOME:-$HOME/.config}
    rm -rf "$ROOM"
    mkdir -m 700 "$ROOM"
    mkdir -p "$base/.config"
    # Your sound, keyboard layout and language. Everything else is its own.
    ln -s "$runtime/pipewire-0" "$runtime/pulse" "$ROOM/"
    for file in kxkbrc plasma-localerc; do
        [ ! -e "$settings/$file" ] || cp "$settings/$file" "$base/.config/"
    done
    [ -e "$base/.config/kwalletrc" ] || printf '[Wallet]\nEnabled=false\n' > "$base/.config/kwalletrc"
    [ -e "$base/.config/plasma-welcomerc" ] || printf '[General]\nLastSeenVersion=999.0.0\nShowUpdatePage=false\n' > "$base/.config/plasma-welcomerc"
    # Your phone must not see this desktop as another computer.
    mkdir -p "$base/.local/share/dbus-1/services"
    printf '[D-BUS Service]\nName=org.kde.kdeconnect\nExec=/bin/false\n' > "$base/.local/share/dbus-1/services/org.kde.kdeconnect.service"
    [ -e "$base/Your files" ] || ln -s "$HOME" "$base/Your files"
    case $WAYLAND_DISPLAY in /*) outer=$WAYLAND_DISPLAY ;; *) outer=$runtime/$WAYLAND_DISPLAY ;; esac
    size=${WORKSPACE_SIZE:-1280x800}
    (
        export FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/flatpak}"
        export HOME="$base" XDG_RUNTIME_DIR="$ROOM" XDG_CONFIG_HOME="$base/.config" XDG_DATA_HOME="$base/.local/share"
        export XDG_CACHE_HOME="$base/.cache" XDG_STATE_HOME="$base/.local/state"
        # Whatever starts before this desktop is ready must not end up on yours. Flatpak only passes on wayland-*.
        export WAYLAND_DISPLAY=wayland-voice-speed XDG_CURRENT_DESKTOP=KDE
        unset DISPLAY XAUTHORITY WAYLAND_SOCKET XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID AT_SPI_BUS_ADDRESS
        cd "$base"
        exec dbus-run-session -- kwin_wayland --no-lockscreen --xwayland --wayland-display "$outer" \
            --socket wayland-voice-speed --width "${size%x*}" --height "${size#*x}" \
            --exit-with-session "sh \"$self\" --inside-workspace"
    ) > "$ROOM/log" 2>&1 || true
    rm -f "$DESK"
}

attend() { # opens and closes the workspace when the app asks. All it can ask is whether there is one.
    room=
    leave() {
        [ -z "$room" ] || kill "$(cat "$runtime/voice-speed/kwin")" 2> /dev/null || true
        [ -z "$room" ] || wait "$room" || true
        room=
    }
    trap 'leave; rm -f "$shared/want" "$shared/desk" "$shared/launcher"; exit 0' HUP INT TERM
    while :; do
        if [ -n "$room" ] && ! kill -0 "$room" 2> /dev/null; then # its window was closed, or it never opened
            room=
            rm -f "$shared/want"
            touch "$shared/failed"
        elif [ -e "$shared/want" ] && [ -z "$room" ]; then
            workspace &
            room=$!
        elif [ ! -e "$shared/want" ] && [ -n "$room" ]; then
            leave
        fi
        sleep .5 &
        wait $! || true # a signal ends this at once
    done
}

finish() {
    if [ -n "$attendant" ]; then
        kill "$attendant" 2> /dev/null || true
        wait "$attendant" 2> /dev/null || true
    fi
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
// Runs inside KDE's window manager. It only changes windows of this app and of the workspace.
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

function beside(room) { // the workspace opens in the middle, on top of the app
    const main = workspace.windowList().find(isMain);
    if (!main || main.minimized)
        return;
    const area = workspace.clientArea(KWin.PlacementArea, room), a = room.frameGeometry, b = main.frameGeometry;
    const gap = Math.floor((area.width - a.width - b.width) / 3);
    if (gap < 0 || main.output !== room.output) {
        workspace.raiseWindow(main);
        return;
    }
    const middle = size => area.y + Math.max(0, Math.round((area.height - size.height) / 2));
    room.frameGeometry = { x: area.x + gap, y: middle(a), width: a.width, height: a.height };
    main.frameGeometry = { x: area.x + 2 * gap + a.width, y: middle(b), width: b.width, height: b.height };
}

function added(w) {
    if (w.caption.startsWith("KDE Wayland Compositor"))
        beside(w);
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

if command -v kwin_wayland > /dev/null && command -v xdg-dbus-proxy > /dev/null &&
    command -v plasmashell > /dev/null && command -v dbus-run-session > /dev/null; then
    mkdir -p -m 700 "$runtime/app" "$shared"
    if ! [ -e "$shared/launcher" ] || ! kill -0 "$(cat "$shared/launcher")" 2> /dev/null; then # no other copy does it
        rm -f "$shared/want" "$shared/desk" "$shared/failed"
        attend 9>&- &
        attendant=$!
        echo "$attendant" > "$shared/launcher"
    fi
else
    echo "Some parts of KDE Plasma are missing, so there is no workspace."
fi
flatpak run --no-a11y-bus "$app" 9>&-
