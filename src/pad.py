"""Fullscreen calibration target. Only the inert pad can acknowledge a click."""

import secrets
from math import dist
from time import monotonic

from gi.repository import Gdk, GLib, Gtk

from proof import Trial


class Pad(Gtk.Window):
    def __init__(self, parent, size, trigger, send, stop):
        super().__init__(application=parent.get_application(), title="Input check",
                         decorated=False, transient_for=parent)
        self.size = size
        self.target = None
        self.last_seen = 0
        self.stop = stop
        self.trial = Trial(GLib.timeout_add, self.observe, send, self.report, stop)
        self.connect("close-request", lambda *_: self.abort())
        self.connect("notify::is-active", self.focus_changed)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.set_child(box)
        self.marker = Gtk.Picture(halign=Gtk.Align.CENTER, margin_top=16)
        box.append(self.marker)
        self.challenge()
        self.title_line = Gtk.Label(label="Choose a point inside the pad, then select Run check.",
                                    css_classes=["title-2"])
        box.append(self.title_line)
        self.area = Gtk.Box(vexpand=True, margin_start=32, margin_end=32,
                            css_classes=["card"])
        self.echo = Gtk.Label(label="Test pad", hexpand=True, css_classes=["title-1"])
        self.area.append(self.echo)
        click = Gtk.GestureClick(button=1)
        click.connect("released", self.select)
        self.area.add_controller(click)
        box.append(self.area)
        buttons = Gtk.Box(spacing=16, halign=Gtk.Align.CENTER, margin_bottom=20)
        buttons.append(Gtk.Label(label=f"Local only  ·  Mic off  ·  Stop with {trigger}"))
        self.run = Gtk.Button(label="Run check", sensitive=False,
                              css_classes=["suggested-action", "pill"])
        self.run.connect("clicked", self.begin)
        buttons.append(self.run)
        cancel = Gtk.Button(label="Stop", css_classes=["destructive-action", "pill"])
        cancel.connect("clicked", lambda *_: self.abort())
        buttons.append(cancel)
        box.append(buttons)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.add_controller(keys)
        self.fullscreen()
        self.present()
        GLib.timeout_add(300, self.refresh)

    def refresh(self):
        if not self.get_visible():
            return False
        if self.last_seen >= self.issued:
            self.challenge()
        return True

    def challenge(self):
        # Tie the shared picture to this very window, including after focus changes.
        self.bits = secrets.randbits(16)
        row = b"".join((b"\x16\x16\x16" if self.bits >> i & 1 else b"\xe8\xe8\xe8") * 16
                       for i in range(16))
        mark = Gdk.MemoryTexture.new(256, 16, Gdk.MemoryFormat.R8G8B8,
                                     GLib.Bytes.new(row * 16), len(row))
        self.marker.set_paintable(mark)
        self.issued = monotonic()

    def frame(self, texture):
        ok, rect = self.marker.compute_bounds(self)
        if not ok or (self.get_width(), self.get_height()) != self.size:
            return
        w, h = texture.get_width(), texture.get_height()
        width, height = self.size
        if abs(w / width - h / height) > .01:
            return
        reader = Gdk.TextureDownloader.new(texture)
        reader.set_format(Gdk.MemoryFormat.R8G8B8)
        data, stride = reader.download_bytes()
        rgb = data.get_data()
        y = int((rect.get_y() + rect.get_height() / 2) * h / height)
        for i in range(16):
            x = int((rect.get_x() + (i + .5) * rect.get_width() / 16) * w / width)
            offset = y * stride + 3 * x
            expected = 22 if self.bits >> i & 1 else 232
            if not (0 <= x < w and 0 <= y < h) or abs(rgb[offset] - expected) > 35:
                return
        self.last_seen = monotonic()

    def observe(self):
        if (not self.is_active() or not self.is_fullscreen()
                or monotonic() - self.last_seen > .5
                or self.get_display().get_monitors().get_n_items() != 1
                or (self.get_width(), self.get_height()) != self.size):
            return None
        pointer = self.get_display().get_default_seat().get_pointer()
        inside, x, y, modifiers = self.get_surface().get_device_position(pointer)
        if inside and not modifiers:
            return x, y
        return None

    def select(self, gesture, count, x, y):
        ok, bounds = self.area.compute_bounds(self)
        if not ok:
            return
        point = x + bounds.get_x(), y + bounds.get_y()
        if self.trial.active:
            if self.trial.awaiting_click and not self.trial.clicked and dist(point, self.target) <= 3:
                self.trial.clicked = True
                self.echo.set_label("Click received")
            else:
                self.abort()
        elif 12 < x < self.area.get_width() - 12 and 12 < y < self.area.get_height() - 12:
            self.target = point
            self.echo.set_label(f"Selected  {round(point[0])}, {round(point[1])}")
            self.report("Run check will move here, click once and type “test”.")
            self.run.set_sensitive(True)

    def begin(self, _button):
        self.run.set_sensitive(False)
        self.trial.start(self.target, self.size)

    def key(self, controller, keyval, code, state):
        if keyval == Gdk.KEY_Escape:
            return self.abort()
        if not self.trial.active:
            return False
        if self.trial.clicked and keyval in (ord("t"), ord("e"), ord("s")):
            self.trial.typed += chr(keyval)
            self.echo.set_label(self.trial.typed)
        else:
            self.abort()
        return True

    def focus_changed(self, *_):
        if self.trial.active and not self.is_active():
            self.abort()

    def report(self, text):
        self.title_line.set_label(text)

    def abort(self):
        self.stop("Input check stopped.")
        return True
