"""The small bar that stays in view while something is shared. It shows the main window's state and decides nothing.

Wayland does not let a program put itself on top or keep the keyboard elsewhere, so tools/start.sh asks KDE
to do that. The bar's title tells the script when the bar itself needs the keyboard.
"""

import cairo
from gi.repository import GLib, GObject, Gtk, Pango

from conference import Faces

TITLE = "Voice Speed controls"
WIDTH, WIDER, TALLEST = 460, 540, 150  # pixels, of the bar, in a conference, and of a message before it scrolls
AFTER = 280  # milliseconds after an action until clicks reach the bar again, see hands.Hands.busy
STYLE = """
window.controls { background: none; }
window.controls > box { background: @window_bg_color; color: @window_fg_color; border-radius: 25px;
    border: 1px solid alpha(@window_fg_color, .18); padding: 7px; }
.orb { min-width: 34px; min-height: 34px; border-radius: 17px; background: @accent_bg_color; color: @accent_fg_color; }
.orb.idle, .orb.stopped, .orb.sharing { background: alpha(@window_fg_color, .12); color: @window_fg_color; }
.orb.hearing, .orb.writing, .talk:checked { background: @error_bg_color; color: @error_fg_color; }
.pill-chip > button { border-radius: 99px; padding: 3px 10px 3px 5px; }
.stop, .stop:disabled { background: @error_bg_color; color: @error_fg_color; }
.face { min-width: 0; min-height: 0; padding: 3px; }
.face:disabled { opacity: 1; filter: none; }
.face.blocked avatar { opacity: .55; }
.face.last avatar { outline: 2px solid @accent_color; outline-offset: 1px; }
.face .tick { background: @success_bg_color; color: @success_fg_color; border-radius: 99px; padding: 2px; }
.orb.waiting, .orb.asking, .orb.paused { background: @warning_bg_color; color: @warning_fg_color; }
"""
COLOURS = {"problem": "warning", "done": "success", "request": "accent"}


class Bar(Gtk.Window):
    def __init__(self, window, touched):
        """`touched(seconds)` is called when the user reaches for the bar, so that the agent waits this long.

        With 0 the user is done.
        """
        super().__init__(application=window.get_application(), title=TITLE, decorated=False, resizable=False,
                         css_classes=["controls"])
        css = Gtk.CssProvider()
        css.load_from_string(STYLE)
        Gtk.StyleContext.add_provider_for_display(self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window, self.touched = window, touched
        self._timer = None
        self._spot = None  # where the pointer was last seen on the bar
        self._step = ""  # the newest action

        self.orb = Gtk.Image(pixel_size=18, valign=Gtk.Align.CENTER, css_classes=["orb"])
        self.title = Gtk.Label(xalign=0, css_classes=["heading"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.detail = Gtk.Label(xalign=0, css_classes=["caption", "dim-label"], ellipsize=Pango.EllipsizeMode.END,
                                max_width_chars=1)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        words.append(self.title)
        words.append(self.detail)
        self.mic = Gtk.ToggleButton(icon_name="audio-input-microphone-symbolic", tooltip_text=window.mic.get_tooltip_text(),
                                    css_classes=["circular", "flat", "talk"])
        self.keyboard = Gtk.ToggleButton(icon_name="input-keyboard-symbolic", tooltip_text="Type",
                                         css_classes=["circular", "flat"])
        self.pause = Gtk.Button(css_classes=["circular", "flat"])
        self.clear = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["circular", "flat"],
                                tooltip_text=window.clear_button.get_tooltip_text())
        self.skip = Gtk.Button(icon_name="media-skip-forward-symbolic", css_classes=["circular", "flat"], visible=False,
                               tooltip_text="Stop only this task. The conference goes on")
        self.skip.connect("clicked", lambda *_: self._stop_job())
        self.full = Gtk.Button(icon_name="view-list-symbolic", tooltip_text="Show or hide the full window",
                               css_classes=["circular", "flat"])
        self.stop = Gtk.Button(icon_name="media-playback-stop-symbolic", tooltip_text="Stop and end sharing",
                               css_classes=["circular", "stop"])
        top = Gtk.Box(spacing=4)
        for widget in (self.orb, words, self.mic, self.keyboard, self.pause, self.skip, self.clear, self.full, self.stop):
            top.append(widget)
        self.orb.set_margin_end(6)

        self.message = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.scroller = Gtk.ScrolledWindow(child=self.message, propagate_natural_height=True, visible=False,
                                           max_content_height=TALLEST, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                           margin_start=10, margin_end=10, margin_top=8, margin_bottom=6)

        self.faces = Faces(window.show_full)
        self.entry = Gtk.Entry(hexpand=True, max_length=2000)
        self.send = Gtk.Button(css_classes=["suggested-action"])
        self.line = Gtk.Box(spacing=6, margin_top=6, margin_start=4, margin_end=4, margin_bottom=2)
        self.line.append(self.entry)
        self.line.append(self.send)

        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=WIDTH)
        for widget in (Gtk.WindowHandle(child=top), self.faces, self.scroller, self.line):
            self.body.append(widget)
        self.set_child(self.body)

        # Everything here mirrors a widget of the main window.
        start = GObject.BindingFlags.SYNC_CREATE
        both = start | GObject.BindingFlags.BIDIRECTIONAL
        for source, name, target, flags in (
                (window.symbol, "icon-name", self.orb, start), (window.mic, "active", self.mic, both),
                (window.mic, "visible", self.mic, start),
                (window.pause_button, "visible", self.pause, start),
                (window.stop_button, "sensitive", self.stop, start),
                (window.clear_button, "sensitive", self.clear, start),
                (window.entry, "text", self.entry, both), (window.entry, "placeholder-text", self.entry, start),
                (window.send, "label", self.send, start), (window.send, "sensitive", self.send, start)):
            source.bind_property(name, target, name, flags)
        window.pause_button.bind_property("label", self.pause, "tooltip-text", start)
        window.pause_button.bind_property("label", self.pause, "icon-name", start, lambda _b, label: (
            "media-playback-start-symbolic" if label == "Resume" else "media-playback-pause-symbolic"))
        for mine, theirs in ((self.stop, window.stop_button), (self.pause, window.pause_button),
                             (self.clear, window.clear_button), (self.send, window.send)):
            mine.connect("clicked", lambda _b, button: button.emit("clicked"), theirs)
        self.full.connect("clicked", lambda *_: window.show_full())
        self.entry.connect("activate", lambda *_: window.entry.emit("activate"))
        window.entry.connect_after("activate", self._sent)
        window.send.connect_after("clicked", self._sent)
        self.keyboard.connect("toggled", self._keyboard)
        for button in (self.mic, self.keyboard, self.pause, self.skip, self.clear, self.full, self.stop, self.send):
            button.set_focus_on_click(False)

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda _c, x, y: setattr(self, "_spot", (x, y)))
        motion.connect("motion", self._moved)
        self.add_controller(motion)
        keys = Gtk.ShortcutController()
        keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                           Gtk.CallbackAction.new(lambda *_: self.quiet() or True)))
        self.add_controller(keys)
        self.connect("notify::focus-widget", self._focused)
        self.connect("notify::is-active", lambda *_: self.is_active() or GLib.timeout_add(300, self._left))
        self.connect("close-request", lambda *_: self.stop.emit("clicked") or True)

    def appear(self):
        self.show_meeting(self.window.meeting)  # sets the width before KDE puts the bar in the middle
        self.set_focus(None)
        self.set_visible(True)
        self.quiet()  # GTK gives the focus to the first widget
        self._solid()  # it can have been hidden in the middle of an action

    def show_meeting(self, meeting):
        """The people and the queue of a conference, or None without one."""
        self.body.set_size_request(WIDER if meeting else WIDTH, -1)
        self.skip.set_visible(bool(meeting and meeting.current))
        self.faces.show_meeting(meeting)

    def _stop_job(self):
        if (meeting := self.window.meeting) and meeting.current:
            meeting.stop_job(meeting.current)

    def show_state(self, name, title, detail):
        meeting = self.window.meeting
        if meeting and meeting.current and name in ("thinking", "checking", "acting"):
            title = meeting.current.goal  # nobody typed it here, so it is not clear otherwise
        self.title.set_label(title)
        self.title.set_tooltip_text(title)
        self.orb.set_css_classes(["orb", name])
        if name in ("thinking", "checking") and self._step:
            detail = self._step  # says more than which model is thinking
        self.detail.set_label(detail)
        self.detail.set_tooltip_text(detail)

    def refresh(self, running, alone):
        """`alone`: the agent works and needs nothing, so the text field stays away unless it is wanted."""
        self.clear.set_visible(not running and not self.window.meeting)
        self.keyboard.set_visible(alone)
        self.line.set_visible(not alone or self.keyboard.get_active() or bool(self.entry.get_text()))

    def say(self, kind, text):
        """The newest words between the user and the agent, or the next step."""
        if kind == "action":
            self._step = text
            return
        if kind == "request":
            self._step = ""
            if self.window.meeting:
                return  # the bar shows the queue
        self.message.set_label(text)
        self.message.set_css_classes([COLOURS[kind]] if kind in COLOURS else [])
        self.scroller.set_visible(bool(text))
        # A scrollbar needs more height than a single line, so it is only there for a long text.
        tall = self.message.measure(Gtk.Orientation.VERTICAL, self.body.get_size_request()[0] - 40)[1] > TALLEST
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC if tall else Gtk.PolicyType.EXTERNAL)
        self.scroller.get_vadjustment().set_value(0)

    def forget(self):
        self._step = ""
        self.say("say", "")

    def through(self, on):
        """Let clicks pass to the windows below while the agent acts. It cannot see the bar and may aim there."""
        self._cancel()
        if on:
            self._region(cairo.Region())
        else:
            self._timer = GLib.timeout_add(AFTER, self._solid)

    def _cancel(self):
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = None

    def _solid(self):
        self._cancel()
        self._region(None)
        return False

    def _region(self, region):
        if surface := self.get_surface():
            surface.set_input_region(region)
            self.queue_draw()  # it counts from the next frame

    def quiet(self):
        """The keyboard goes back to the window that had it."""
        self.keyboard.set_active(False)
        self.set_focus(None)

    def type(self):
        """The user wants to type, wherever the keyboard is now."""
        if self.keyboard.get_visible():
            self.keyboard.set_active(True)
        self.entry.grab_focus()

    def _sent(self, *_):
        if not self.entry.get_text():
            self.quiet()

    def _keyboard(self, button):
        self.window.refresh()
        if button.get_active():
            self.entry.grab_focus()
        elif not self.entry.get_text():
            self.set_focus(None)

    def _focused(self, *_):
        focus = self.get_focus()
        typing = focus is not None and (focus is self.entry or focus.is_ancestor(self.entry))
        self.set_title(f"{TITLE}, typing" if typing else TITLE)
        if typing or not self.entry.get_text():
            self.touched(15 if typing else 0)

    def _left(self):
        if not self.is_active():
            self.set_focus(None)
        return False

    def _moved(self, _controller, x, y):
        # After an action the agent's pointer can rest here. Only movement is the user.
        if self._spot and abs(x - self._spot[0]) + abs(y - self._spot[1]) > 1:
            self.touched(2)
        self._spot = x, y
