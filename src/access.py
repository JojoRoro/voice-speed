"""Read the running Flatpak's access report. Never infer it from build defaults."""

import configparser
import ctypes
import os
from pathlib import Path

APP_ID = "io.github.JojoRoro.VoiceSpeed"
ALLOWED = {"shared": {"network"}, "sockets": {"wayland", "pulseaudio"}}
WORDS = {"shared": "Shared with the system", "sockets": "Can use"}


def shut_out_x11():
    """Block abstract sockets outside this sandbox. True when that worked.

    Flatpak hides the files of X11 servers, but an app with network access still reaches their
    abstract sockets, and some let everyone in. X11 could send input that no portal controls.
    Linux 6.12 can block this for good, for this thread and everything it starts. So call this
    before any other thread exists.
    """
    class Rules(ctypes.Structure):
        _fields_ = [("files", ctypes.c_uint64), ("network", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]

    libc, number = ctypes.CDLL(None, use_errno=True), ctypes.c_long
    create, restrict = number(444), number(446)  # Landlock, the same numbers on every processor
    if libc.syscall(create, None, number(0), number(1)) < 6:
        return False
    rules = Rules(scoped=1)
    handle = libc.syscall(create, ctypes.byref(rules), number(ctypes.sizeof(rules)), number(0))
    if handle < 0:
        return False
    try:
        no_new_privileges = libc.prctl(38, *map(ctypes.c_ulong, (1, 0, 0, 0)))
        return no_new_privileges == 0 and libc.syscall(restrict, number(handle), number(0)) == 0
    finally:
        os.close(handle)


def permissions(text, environ, a11y_socket, x11_out):
    report = configparser.ConfigParser(interpolation=None)
    report.optionxform = str
    report.read_string(text)
    context = {key: {v for v in value.split(";") if v} for key, value in report["Context"].items()}
    lines = [f"{WORDS.get(key, key)}: {', '.join(sorted(values))}" for key, values in context.items()]
    extra = [s for s in report.sections() if "Policy" in s or s.startswith("USB")]
    lines += [f"{section}: {dict(report[section])}" for section in extra]
    proxied = all(report.getboolean("Instance", key, fallback=False)
                  for key in ("session-bus-proxy", "system-bus-proxy"))
    accessibility = a11y_socket or bool(environ.get("AT_SPI_BUS_ADDRESS"))
    ok = (report["Application"]["name"] == APP_ID and context == ALLOWED and proxied and not extra
          and not accessibility and not environ.get("DISPLAY") and x11_out)
    lines.append("Access to other apps is restricted" if proxied else "Restrictions could not be verified")
    lines.append("Accessibility access is on. Run update.sh once, then open the app from the application menu." if accessibility
                 else "No accessibility access")
    lines.append("X11 is blocked" if x11_out else "X11 could not be blocked. This needs Linux 6.12 or newer.")
    return ok, "\n".join(lines)


def inspect_access(x11_out):
    try:
        runtime = Path(os.environ["XDG_RUNTIME_DIR"])
        a11y = Path("/run/flatpak/at-spi-bus").exists() or any(runtime.glob("at-spi*"))
        return permissions(Path("/.flatpak-info").read_text(), os.environ, a11y, x11_out)
    except (OSError, KeyError, ValueError, configparser.Error):
        return False, "This app’s access could not be verified. Sharing is disabled."
