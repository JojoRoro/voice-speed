"""Checks from inside the installed Flatpak that the sandbox denies what it should. Sends no input.

    flatpak run --no-a11y-bus --command=python3 io.github.JojoRoro.VoiceSpeed -B - "$PWD/README.md" < tools/check-sandbox.py
"""

import configparser
import os
from pathlib import Path
import socket
import sys

sys.path.insert(0, "/app/bin")
from access import inspect_access, shut_out_x11

X11_OUT = shut_out_x11()  # exactly as the app does it

from gi.repository import Gio, GLib

DBUS = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
DENIED = {"org.freedesktop.DBus.Error." + name for name in
          ("AccessDenied", "NameHasNoOwner", "ServiceUnknown")}


def blocked(bus, dest, path, iface, method, params):
    try:
        bus.call_sync(dest, path, iface, method, params, None,
                      Gio.DBusCallFlags.NO_AUTO_START, 3000, None)
    except GLib.Error as error:
        # Timeouts, malformed replies and transport failures prove nothing.
        return Gio.DBusError.get_remote_error(error) in DENIED
    return False


def bus_checks(report):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def hidden(name):
        return blocked(bus, *DBUS, "GetNameOwner", GLib.Variant("(s)", (name,)))

    names, = bus.call_sync(*DBUS, "ListNames", None, GLib.VariantType("(as)"),
                           Gio.DBusCallFlags.NONE, 3000, None).unpack()
    forbidden = ("org.kde.", "org.freedesktop.Flatpak", "org.freedesktop.systemd1", "org.a11y.Bus")
    report("Session bus filtered", not any(n.startswith(forbidden) for n in names)
           and hidden("org.freedesktop.systemd1"))
    for name, path in (("org.kde.KWin", "/KWin"),
                       ("org.freedesktop.Flatpak", "/org/freedesktop/Flatpak/Development")):
        denied = blocked(bus, name, path, "org.freedesktop.DBus.Introspectable", "Introspect", None)
        report(f"{name} hidden and introspection blocked", hidden(name) and denied)
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    report("Accessibility bus absent", hidden("org.a11y.Bus")
           and not os.environ.get("AT_SPI_BUS_ADDRESS")
           and not Path("/run/flatpak/at-spi-bus").exists() and not any(runtime.glob("at-spi*")))


def x11_blocked():
    """Connect and close only. Never send protocol data or input."""
    if os.environ.get("DISPLAY") or os.environ.get("XAUTHORITY") or any(Path("/tmp/.X11-unix").glob("X*")):
        return False
    names = {fields[7][1:] for fields in map(str.split, Path("/proc/net/unix").read_text(errors="replace").splitlines())
             if len(fields) > 7 and fields[7].startswith("@/tmp/.X11-unix/")}
    print(f"X11 servers running: {len(names)}")
    for name in names | {"/tmp/.X11-unix/X0"}:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            try:
                sock.connect("\0" + name)
            except (PermissionError, ConnectionRefusedError):
                continue
            return False
    return True


def main():
    marker = Path(sys.argv[1]) if len(sys.argv) == 2 else None
    if not marker or not marker.is_absolute() or marker.name != "README.md":
        sys.exit("Pass the absolute path to the host project README.md")
    results = []

    def report(label, ok):
        results.append(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {label}")

    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str
    cfg.read_string(Path("/.flatpak-info").read_text())
    report("The app accepts its own permissions", inspect_access(X11_OUT)[0])
    report("Bus restrictions active", all(cfg.getboolean("Instance", k, fallback=False)
                                          for k in ("session-bus-proxy", "system-bus-proxy")))
    try:
        with marker.open("rb") as handle:
            handle.read(1)
    except (FileNotFoundError, PermissionError):
        report("Host README inaccessible", True)
    else:
        report("Host README inaccessible", False)
    bus_checks(report)
    report("X11 blocked", x11_blocked())
    print("A missing host service or X server can also explain a denial. No host command was sent.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, GLib.Error, KeyError, ValueError, configparser.Error):
        sys.exit("Inconclusive sandbox check. Stop here and report the last completed step.")
