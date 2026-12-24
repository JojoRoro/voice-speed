"""Developer tool. Save a PNG of the hidden test desktop. Refuses to run anywhere else."""

import os
import sys

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

if "/.build/hidden" not in os.environ.get("XDG_RUNTIME_DIR", ""):
    sys.exit("Only for tools/hidden-desktop.sh")
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
reader, writer = os.pipe()
fds = Gio.UnixFDList.new()
index = fds.append(writer)
os.close(writer)
reply, _ = bus.call_with_unix_fd_list_sync(
    "org.kde.KWin", "/org/kde/KWin/ScreenShot2", "org.kde.KWin.ScreenShot2", "CaptureWorkspace",
    GLib.Variant("(a{sv}h)", ({"include-cursor": GLib.Variant("b", True),
                              "native-resolution": GLib.Variant("b", True)}, index)),
    None, 0, 10000, fds, None)
del fds
info = reply.unpack()[0]
data = bytearray()
while len(data) < info["stride"] * info["height"]:
    part = os.read(reader, 1 << 20)
    if not part:
        sys.exit("Incomplete screenshot")
    data += part
data[0::4], data[2::4] = data[2::4], data[0::4]
GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes(data)), GdkPixbuf.Colorspace.RGB, True, 8,
                                info["width"], info["height"], info["stride"]).savev(sys.argv[1], "png", [], [])
