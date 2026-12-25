"""Plays the user's own mouse and keyboard on the hidden desktop. Refuses to run anywhere else.

Arguments are timed steps: SECONDS:click:X:Y, SECONDS:move:X:Y, SECONDS:drag:X:Y:TO_X:TO_Y or
SECONDS:key:KEYSYM[+KEYSYM...].
"""

import os
import sys
import time

from gi.repository import Gio, GLib

if "/.build/hidden" not in os.environ.get("XDG_RUNTIME_DIR", ""):
    sys.exit("Only for tools/hidden-desktop.sh")
NAME, PATH, REMOTE = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                      "org.freedesktop.portal.RemoteDesktop")
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
loop = GLib.MainLoop()
me = bus.get_unique_name()[1:].replace(".", "_")


def request(method, signature, *args, **options):
    token = f"user{time.monotonic_ns()}"
    result = []
    bus.signal_subscribe(NAME, "org.freedesktop.portal.Request", "Response", f"{PATH}/request/{me}/{token}", None, 0,
                         lambda *a: (result.append(a[5].unpack()), loop.quit()))
    bus.call_sync(NAME, PATH, REMOTE, method, GLib.Variant(signature, (*args, {
        "handle_token": GLib.Variant("s", token), **options})), None, 0, 5000, None)
    loop.run()
    if result[0][0]:
        sys.exit(f"{method} was refused")
    return result[0][1]


session = request("CreateSession", "(a{sv})", session_handle_token=GLib.Variant("s", "user"))["session_handle"]
request("SelectDevices", "(oa{sv})", session, types=GLib.Variant("u", 3))
request("Start", "(osa{sv})", session, "")
print("user ready", flush=True)


def send(method, signature, *values):
    bus.call_sync(NAME, PATH, REMOTE, method, GLib.Variant(f"(oa{{sv}}{signature})", (session, {}, *values)),
                  None, 0, 5000, None)


def move(x, y):
    send("NotifyPointerMotion", "dd", -9000.0, -9000.0)
    send("NotifyPointerMotion", "dd", float(x), float(y))


begin = time.monotonic()
for step in sys.argv[1:]:
    when, what, *rest = step.split(":")
    time.sleep(max(0, float(when) - (time.monotonic() - begin)))
    if what in ("move", "click", "drag"):
        move(*rest[:2])
        time.sleep(.1)
    if what == "drag":
        send("NotifyPointerButton", "iu", 0x110, 1)
        for part in range(1, 11):
            time.sleep(.03)
            move(*(int(a) + (int(b) - int(a)) * part / 10 for a, b in zip(rest[:2], rest[2:])))
        send("NotifyPointerButton", "iu", 0x110, 0)
    if what == "click":
        send("NotifyPointerButton", "iu", 0x110, 1)
        send("NotifyPointerButton", "iu", 0x110, 0)
    if what == "key":
        codes = [int(k, 0) for k in rest[0].split("+")]
        for code in codes:
            send("NotifyKeyboardKeysym", "iu", code, 1)
        for code in reversed(codes):
            send("NotifyKeyboardKeysym", "iu", code, 0)
    print(step, flush=True)
time.sleep(1)
