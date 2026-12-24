#!/usr/bin/python3 -B
"""Owner-operated desktop proof. No model, microphone, disk log or network."""

import os
import sys

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from access import APP_ID, inspect_access
from pad import Pad
from portal import NAME, PATH, REMOTE, Portal
from preview import Preview


def workspace_size(display):
    """A private launcher bus and one nested KWin output are both required."""
    expected = os.environ.get("PROOF_BUS", "")
    monitors = display.get_monitors()
    if len(expected) != 32 or monitors.get_n_items() != 1:
        return None
    monitor = monitors.get_item(0)
    if not (monitor.get_connector() or "").startswith("WL-"):
        return None
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        actual, = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                "org.freedesktop.DBus", "GetId", None,
                                GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                                1000, None).unpack()
    except GLib.Error:
        return None
    if actual == expected:
        rect = monitor.get_geometry()
        return rect.width, rect.height
    return None


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Desktop proof", default_width=820,
                         default_height=640)
        self.portal = self.preview = self.pad = None
        self.scope = None
        self.checks = 0
        self.access, self.details = inspect_access()
        self.size = workspace_size(self.get_display())
        self.get_display().get_monitors().connect("items-changed", self.displays_changed)
        self.connect("close-request", self.closing)

        layout = Adw.ToolbarView()
        self.set_content(layout)
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Desktop proof", subtitle="Local only · Microphone off"))
        about = Gtk.Button(icon_name="dialog-information-symbolic", tooltip_text="About this app’s access")
        about.connect("clicked", self.about)
        header.pack_start(about)
        self.cancel = Gtk.Button(label="Stop", sensitive=False, css_classes=["destructive-action"])
        self.cancel.connect("clicked", lambda *_: self.stop("Stopped by you."))
        header.pack_end(self.cancel)
        layout.add_top_bar(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_start=24,
                       margin_end=24, margin_top=8, margin_bottom=20)
        layout.set_content(body)
        self.state = Gtk.Label(xalign=0, css_classes=["title-2"])
        body.append(self.state)
        self.info = Gtk.Label(xalign=0, wrap=True)
        body.append(self.info)
        self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.append(self.controls)
        self.workspace = Gtk.Button(label="Check workspace", css_classes=["suggested-action", "pill"])
        self.workspace.connect("clicked", lambda *_: self.start("monitor"))
        window = Gtk.Button(label="Share one window", css_classes=["pill"])
        window.connect("clicked", lambda *_: self.start("window"))
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        buttons.append(self.workspace)
        buttons.append(window)
        self.controls.append(buttons)
        self.controls.append(Gtk.Label(
            label="One window is view only. Keys would go to whichever window has focus.",
            wrap=True, css_classes=["dim-label"]))
        self.verified = Gtk.CheckButton(
            label="I verified both focus states, the sharing indicator and workspace isolation.")
        self.controls.append(self.verified)
        self.proof = Gtk.Button(label="Request input for the test pad", halign=Gtk.Align.CENTER,
                                sensitive=False, css_classes=["pill"])
        self.proof.connect("clicked", lambda *_: self.start("proof"))
        self.verified.connect("toggled", lambda b: self.proof.set_sensitive(b.get_active()))
        self.controls.append(self.proof)
        self.stack = Gtk.Stack(vexpand=True, css_classes=["card"])
        self.empty = Adw.StatusPage(icon_name="video-display-symbolic", title="No screen shared",
                                    description="Your desktop will ask what to share each time.")
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN)
        self.stack.add_child(self.empty)
        self.stack.add_child(self.picture)
        body.append(self.stack)
        self.shortcut = Gtk.Label(wrap=True, css_classes=["dim-label"])
        body.append(self.shortcut)
        self.idle("Idle")

    def idle(self, state):
        self.state.set_label(state)
        self.controls.set_visible(True)
        self.controls.set_sensitive(self.access)
        self.cancel.set_sensitive(False)
        self.workspace.set_sensitive(bool(self.size))
        self.verified.set_visible(bool(self.size) and self.checks >= 2)
        self.proof.set_visible(self.verified.get_visible())
        self.verified.set_active(False)
        self.shortcut.set_label("Whole monitor disabled  ·  No pictures saved")
        if not self.access:
            self.info.set_label("Unexpected access. Sharing disabled. Open the information page for details.")
        elif not self.size:
            self.info.set_label("Workspace unverified. Only one-window viewing is available.")
        else:
            self.info.set_label(("Share the workspace, then use the stop shortcut while it has focus.",
                                 "Share again. Focus another desktop window and use the stop shortcut.",
                                 "Before input, verify the desktop sharing indicator and isolation checklist.")
                                [min(self.checks, 2)])

    def about(self, _button):
        dialog = Adw.AlertDialog(heading="About this app’s access",
                                 body=self.details + "\n\nCheck outside the app with\n"
                                 f"flatpak info --user --show-permissions {APP_ID}\n\n"
                                 "Run with --no-a11y-bus. This proof has no provider or microphone.")
        dialog.add_response("ok", "Close")
        dialog.present(self)

    def displays_changed(self, *_):
        self.size = None
        self.stop("Display configuration changed. Restart to check again.")

    def start(self, scope):
        if self.portal or not self.access:
            return
        if scope != "window" and (not self.size or workspace_size(self.get_display()) != self.size):
            self.stop("Cannot verify the workspace.")
            return
        if scope == "proof" and (self.checks < 2 or not self.verified.get_active()):
            return
        self.scope = scope
        self.controls.set_visible(False)
        self.cancel.set_sensitive(True)
        self.state.set_label("Waiting for approval")
        self.info.set_label("Assign a global stop shortcut to continue.")
        try:
            self.portal = Portal(self.stop, self.stop)
            self.portal.bind_stop(self.bound)
        except GLib.Error:
            self.stop("Cannot reach the desktop portal. No sharing started.")

    def bound(self, trigger):
        self.trigger = trigger
        self.shortcut.set_label(f"Stop with {trigger}")
        self.info.set_label("Choose one source in the desktop sharing dialog.")
        if self.scope == "proof":
            self.portal.watch_lock(lambda: self.portal.share("proof", self.shared))
        else:
            self.portal.share(self.scope, self.shared)

    def shared(self, fd, node, properties):
        if self.scope != "window" and tuple(properties.get("size", ())) != self.size:
            os.close(fd)
            self.stop("Shared monitor size does not match the workspace.")
            return
        self.node = node
        self.preview = Preview(fd, node, self.frame, self.stop)
        self.preview.start()

    def frame(self, texture):
        if self.stack.get_visible_child() != self.picture:
            self.stack.set_visible_child(self.picture)
            if self.scope == "proof":
                self.state.set_label("Waiting for a point")
                self.info.set_label("Only the fullscreen test pad can receive the test sequence.")
                self.pad = Pad(self, self.size, self.trigger, self.send, self.stop)
            else:
                self.state.set_label("Viewing only")
                self.info.set_label("No input requested. Use Stop or the desktop sharing indicator.")
        if self.pad:
            self.pad.frame(texture)
        else:
            self.picture.set_paintable(texture)

    def send(self, action, value):
        """Only the fixed trial can call this. Queue down and up together."""
        portal = self.portal
        if not (self.scope == "proof" and self.pad and self.pad.trial.active
                and portal and portal.input_session):
            return
        session = portal.input_session

        def finished(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error:
                if self.portal is portal:
                    self.stop("The desktop rejected the input check.")

        def notify(method, signature, *args):
            portal.connection.call(NAME, PATH, REMOTE, method,
                                   GLib.Variant(signature, (session, {}, *args)), None,
                                   Gio.DBusCallFlags.NONE, 1000, None, finished)

        if action == "move" and all(0 <= v < limit for v, limit in zip(value, self.size, strict=True)):
            notify("NotifyPointerMotionAbsolute", "(oa{sv}udd)", self.node, *value)
        elif action == "click":
            for state in (1, 0):
                notify("NotifyPointerButton", "(oa{sv}iu)", 0x110, state)
        elif action == "key" and value in ("t", "e", "s"):
            for state in (1, 0):
                notify("NotifyKeyboardKeysym", "(oa{sv}iu)", ord(value), state)
        else:
            self.stop("Invalid test action.")

    def stop(self, reason):
        portal, self.portal = self.portal, None
        pad, self.pad = self.pad, None
        if pad:
            pad.trial.cancel()
            pad.destroy()
        if portal:
            portal.close()
        if self.preview:
            if (self.scope == "monitor" and reason == "Stop shortcut pressed"
                    and self.stack.get_visible_child() == self.picture):
                self.checks += 1
            self.preview.stop()
            self.preview = None
        self.picture.set_paintable(None)
        self.stack.set_visible_child(self.empty)
        self.scope = None
        self.idle("Stopped")
        self.info.set_label(reason + "  " + self.info.get_label())

    def closing(self, *_):
        self.stop("Closed.")
        return False


def activate(app):
    Window(app).present()


if __name__ == "__main__":
    app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", activate)
    sys.exit(app.run(sys.argv))
