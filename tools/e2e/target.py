"""A practice window with coloured targets. Writes what reaches it to the file in argv[1]."""

import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

out = open(sys.argv[1], "a", buffering=1)
STYLE = """
window { background: #ffffff; color: #000000; }
button.a { background: #ff00ff; color: #ff00ff; border: none; box-shadow: none; min-width: 120px; min-height: 50px; }
button.b { background: #b000b0; color: #b000b0; border: none; box-shadow: none; min-width: 120px; min-height: 50px; }
button.done { background: #00c000; color: #00c000; }
button.dead { background: #ff8000; color: #ff8000; border: none; box-shadow: none; min-width: 120px; min-height: 50px; }
entry { background: #00ffff; min-height: 50px; font-size: 20px; }
.handle { background: #0000ff; min-width: 60px; min-height: 60px; }
scrolledwindow { background: #ffff00; }
"""


def note(*words):
    print(*words, file=out)


def activate(app):
    css = Gtk.CssProvider()
    css.load_from_string(STYLE)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, 900)
    window = Gtk.ApplicationWindow(application=app, title="Practice", decorated=False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, margin_start=30, margin_top=30,
                  margin_bottom=30, halign=Gtk.Align.START)
    for name in ("a", "b", "dead"):
        button = Gtk.Button(label=name, css_classes=[name], halign=Gtk.Align.START)

        def clicked(widget, name=name):
            note("clicked", name)
            if name != "dead":
                widget.set_css_classes(["done"])

        button.connect("clicked", clicked)
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", lambda _g, count, _x, _y, name=name: note("right", name))
        button.add_controller(right)
        box.append(button)
    entry = Gtk.Entry(width_chars=22, halign=Gtk.Align.START)
    entry.connect("activate", lambda e: note("entered", e.get_text()))
    entry.connect("changed", lambda e: note("text", e.get_text()))
    box.append(entry)
    handle = Gtk.Box(css_classes=["handle"], halign=Gtk.Align.START)
    drag = Gtk.GestureDrag()
    drag.connect("drag-end", lambda _g, x, y: note("dragged", round(x), round(y)))
    handle.add_controller(drag)
    box.append(handle)
    lines = Gtk.Label(label="\n".join(f"Line {n}" for n in range(200)))
    scroller = Gtk.ScrolledWindow(child=lines, width_request=300, height_request=200)
    scroller.get_vadjustment().connect("value-changed", lambda a: note("scrolled", round(a.get_value())))
    box.append(scroller)
    window.set_child(box)
    keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", lambda _c, value, _code, state: note(
        "key", Gdk.keyval_name(value), int(state & Gdk.ModifierType.CONTROL_MASK)) and False)
    window.add_controller(keys)
    window.connect("notify::is-active", lambda w, _p: note("active", w.is_active()))
    window.maximize()
    window.present()


app = Gtk.Application(application_id="org.example.Practice", flags=Gio.ApplicationFlags.NON_UNIQUE)
app.connect("activate", activate)
app.run([])
