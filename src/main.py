#!/usr/bin/python3 -B
"""The window, and the session that ties screen, input, models and microphone together."""

from access import APP_ID, inspect_access, shut_out_x11

X11_OUT = shut_out_x11()  # first, before anything starts a thread

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import math
import os
import secrets
import sys
from time import monotonic

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

import actions
from agent import Agent, Problem
from bar import Bar
from eyes import Eyes
from hands import Hands
from hearing import RATE
from models import Client, ModelError
from portal import Portal
from reasoning import LABELS
from store import VOICES, Store, Vault
from tasks import spawn
from voice import Recorder

STATES = {
    "idle": ("Ready", "object-select-symbolic"),
    "sharing": ("Waiting for you to share", "video-display-symbolic"),
    "listening": ("Listening", "audio-input-microphone-symbolic"),
    "hearing": ("Hearing you", "audio-input-microphone-symbolic"),
    "writing": ("Turning speech into text", "audio-input-microphone-symbolic"),
    "thinking": ("Thinking", "content-loading-symbolic"),
    "checking": ("Checking progress", "content-loading-symbolic"),
    "acting": ("Acting", "input-mouse-symbolic"),
    "waiting": ("Waiting for your approval", "dialog-question-symbolic"),
    "asking": ("Waiting for your answer", "dialog-question-symbolic"),
    "paused": ("Paused", "media-playback-pause-symbolic"),
    "stopped": ("Stopped", "media-playback-stop-symbolic"),
}
MARKS = {"request": "You", "action": "Action", "decision": "Decision", "result": "Result", "say": "Agent",
         "done": "Finished", "problem": "Problem", "check": "Check", "session": "Session", "timing": "Timing"}
ROLES = {"actor": "Main model", "judge": "Judge", "planner": "Planner", "speech": "Speech"}
SCOPES = ("window", "screen")
PATIENCE = 90  # seconds until a missing answer to an approval counts as no
YES = ("yes", "yes please", "ok", "okay", "allow", "allow once", "ja", "ja bitte", "erlauben")
TALKING = "You started to talk."
# Said as the whole text, these are for the app and not for the model.
STOP, PAUSE = ("stop", "stopp"), ("pause", "wait", "warte", "moment")
CLEAR = ("clear context", "clear the context", "forget everything", "vergiss alles")
# What speech models make of a cough or a hum. Ignored while the microphone is left on.
NOTHING = ("", "you", "bye", "hm", "hmm", "mm", "mhm", "uh", "um", "äh", "ähm", "thank you", "thank you very much",
           "thanks for watching", "thank you for watching", "vielen dank", "untertitel der amaraorgcommunity")


def symbol(char):
    """The key symbol that keyboard layouts use for a character."""
    return actions.character(char) if char in "\n\t" else Gdk.unicode_to_keyval(ord(char))


@dataclass
class Approval:
    """One question about one action. A yes only counts between `opens` and `ends`."""
    window: Gtk.Window
    answer: asyncio.Future
    code: str
    opens: float = math.inf
    ends: float = math.inf


class Window(Adw.ApplicationWindow):
    def __init__(self, app, store=None, recorder=None):
        super().__init__(application=app, title="Voice Speed", default_width=460, default_height=640)
        self.store = store or Store(os.path.join(GLib.get_user_config_dir(), "settings.json"), Vault())
        self.client = Client(self.store, self.active_model, consent=self.consent,
                             report=lambda role, text: self.log("timing", f"{ROLES[role]}: {text}"))
        self.recorder = recorder or Recorder()
        self.access, self.details = inspect_access(X11_OUT)
        self.portal = self.eyes = self.hands = self.agent = self.task = None
        self.scope = None  # of the open session
        self.keys = {}  # shortcut name -> key description
        self.waiting = None  # future for an answer from the user
        self.approval = None  # Approval while an action needs one
        self.entries = []  # (time, seconds since the one before, kind, text), the session log
        self.logged = 0.0  # when the newest one was added
        self.following = True  # keep the newest log entry in view, until the user scrolls up
        self.unshown = []  # entries without a row yet
        self.past = deque(maxlen=3)  # what the last tasks did, one list of notes for each
        self.receivers = set()  # addresses that know about them
        self.floating = False  # KDE keeps our small bar on top, see tools/start.sh
        self.hold = 0.0  # the agent does not act before this time, because the user types or reaches for the bar
        self.talking = None  # task that turns speech into text
        self.recorder.margin, self.recorder.missed = VOICES[self.store.settings.voices], self._left_out
        self.left_out = None  # when the log last said so
        self.heard = deque()  # (sound, turn) still to be turned into text. No turn if the microphone was left on
        self.held = None  # the turn in which the talk key was pressed, while it is held
        self.turn = 0  # counts up whenever a spoken answer would mean something else
        self.where = ""
        self._build()
        self.bar = Bar(self, self._touched)
        self._guard(self.bar)
        self.connect("close-request", self._closing)
        self.connect("destroy", lambda *_: self.bar.destroy())
        self.state("idle")
        if self.store.problem:
            self.log("problem", self.store.problem)

    # Interface

    def _build(self):
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Voice Speed"))
        self.stop_button = Gtk.Button(label="Stop", css_classes=["destructive-action"])
        self.stop_button.connect("clicked", lambda *_: self.stop("Stopped by you"))
        header.pack_start(self.stop_button)
        menu = Gio.Menu()
        for label, name, handler in (("Save log…", "save-log", self._save_log),
                                     ("About this app’s access", "access", self._show_access)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
            menu.append(label, f"win.{name}")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))
        settings = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Settings")
        settings.connect("clicked", self.open_settings)
        header.pack_end(settings)
        self.clear_button = Gtk.Button(label="Clear", tooltip_text="Forget earlier tasks and empty the log")
        self.clear_button.connect("clicked", self.clear)
        header.pack_start(self.clear_button)

        self.symbol = Gtk.Image(pixel_size=20)
        self.title_label = Gtk.Label(xalign=0, css_classes=["heading"], ellipsize=3)
        # Always two lines high, so that a longer text does not move everything below it.
        self.detail_label = Gtk.Label(xalign=0, yalign=0, css_classes=["caption", "dim-label"], wrap=True, wrap_mode=2,
                                      lines=2, ellipsize=3, height_request=34)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        words.append(self.title_label)
        words.append(self.detail_label)
        self.pause_button = Gtk.Button(label="Pause", valign=Gtk.Align.CENTER)
        self.pause_button.connect("clicked", self._pause_or_resume)
        status = Gtk.Box(spacing=12, margin_start=16, margin_end=16, margin_top=6, margin_bottom=10)
        for widget in (self.symbol, words, self.pause_button):
            status.append(widget)

        self.preview = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN, height_request=180,
                                   visible=False, margin_start=16, margin_end=16, margin_bottom=8,
                                   alternative_text="The window you share")
        self.empty = Adw.StatusPage(vexpand=True, css_classes=["compact"])
        self.setup_button = Gtk.Button(label="Set up a model", halign=Gtk.Align.CENTER,
                                       css_classes=["pill", "suggested-action"])
        self.setup_button.connect("clicked", self.open_settings)
        self.empty.set_child(self.setup_button)
        self.rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["background"])
        self.scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.rows)
        place = self.scroller.get_vadjustment()
        place.connect("changed", lambda _: GLib.idle_add(self._show_newest, priority=GLib.PRIORITY_HIGH_IDLE))
        place.connect("value-changed", self._scrolled)
        self.stack = Gtk.Stack()
        self.stack.add_child(self.empty)
        self.stack.add_child(self.scroller)

        self.scope_choice = Gtk.DropDown.new_from_strings(["One window, look only", "Whole screen, can act"])
        self.scope_choice.set_tooltip_text("What the agent can see and do")
        self.scope_choice.set_selected(1 if self.store.settings.whole_screen else 0)
        self.scope_choice.connect("notify::selected", self._scope_chosen)
        self.share_button = Gtk.Button(label="Share", tooltip_text="Share now and set up shortcuts before asking")
        self.share_button.connect("clicked", self.share)
        self.money = Gtk.Label(xalign=1, hexpand=True, css_classes=["caption", "dim-label", "numeric"])
        options = Gtk.Box(spacing=8)
        options.append(self.scope_choice)
        options.append(self.share_button)
        options.append(self.money)
        self.entry = Gtk.Entry(hexpand=True, placeholder_text="What should I do?", max_length=2000)
        self.entry.connect("activate", self._submitted)
        self.entry.connect("changed", self._typed)
        self.mic = Gtk.ToggleButton(icon_name="audio-input-microphone-symbolic", css_classes=["talk"],
                                    tooltip_text="Leave the microphone on and just talk")
        self.mic.connect("toggled", self._mic_toggled)
        self.send = Gtk.Button(label="Start", css_classes=["suggested-action"])
        self.send.connect("clicked", self._submitted)
        line = Gtk.Box(spacing=8)
        for widget in (self.entry, self.mic, self.send):
            line.append(widget)
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=16, margin_end=16,
                         margin_top=10, margin_bottom=16)
        bottom.append(options)
        bottom.append(line)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for widget in (status, self.preview, self.stack):
            body.append(widget)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        view.add_bottom_bar(bottom)
        self.set_content(view)
        self._guard(self)

    # The small bar

    def _compact(self, on):
        """While something is shared, the small bar takes the place of this window."""
        if on:
            self.bar.appear()
            self.set_visible(False)
        elif self.bar.get_visible():
            self.bar.set_visible(False)
            self.present()

    def _touched(self, seconds):
        self.hold = max(self.hold, monotonic() + seconds) if seconds else 0.0

    def _typed(self, entry):
        self._touched(15 if entry.get_text() else 0)
        self.refresh()

    def _acting(self, on):
        self.bar.through(on and self.bar.get_visible())

    def _guard(self, window):
        """While the agent acts, input that reaches our own windows may be its own. Ignore it and pause.

        Stop is the exception. Pressing it is always safe.
        """
        events = Gtk.EventControllerLegacy(propagation_phase=Gtk.PropagationPhase.CAPTURE)

        def check(controller, _event):
            event = controller.get_current_event()
            if event is None or event.get_event_type() not in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.KEY_PRESS):
                return False
            if not (self.hands and self.hands.busy):
                return False
            if event.get_event_type() == Gdk.EventType.BUTTON_PRESS:
                _, x, y = event.get_position()
                dx, dy = window.get_surface_transform()
                spot = window.pick(x - dx, y - dy, Gtk.PickFlags.DEFAULT)
                stop = self.stop_button if window is self else self.bar.stop
                if spot and (spot is stop or spot.is_ancestor(stop)):
                    return False
            self.hands.interrupt("The mouse or keyboard reached the Voice Speed window while the agent was acting. "
                                 "Move this window out of the way.")
            return True

        events.connect("event", check)
        window.add_controller(events)

    def refresh(self):
        """Match buttons and hints to the settings and the session."""
        running, ready = self.task is not None, bool(self.store.settings.roles["actor"])
        session = self.portal is not None
        self.stop_button.set_sensitive(running or session or self.recorder.live or self.talking is not None)
        self.pause_button.set_visible(running and self.agent is not None)
        self.clear_button.set_sensitive(bool(self.entries) and not (running and self.agent is None))
        self.scope_choice.set_sensitive(not session and not running)
        self.share_button.set_visible(not session)
        self.share_button.set_sensitive(self.access and ready and not session and not running)
        self.setup_button.set_visible(not ready)
        self.empty.set_title("What should I do?" if ready else "Set up a model first")
        self.empty.set_icon_name("input-mouse-symbolic" if ready else "emblem-system-symbolic")
        self.empty.set_description(
            "Press Share to give permissions first, or type a request and press Start." if ready else
            "Choose the AI model that looks at your screen, for example from OpenRouter or LM Studio.")
        self.stack.set_visible_child(self.scroller if self.entries else self.empty)
        self.mic.set_visible(bool(self.store.settings.roles["speech"]))
        self.entry.set_placeholder_text("Your answer" if self.waiting and self.current != "paused" else
                                        "Add something" if running else "What should I do?")
        self.send.set_label("Continue" if self.waiting else "Add" if running else "Start")
        self.send.set_sensitive(self.access and ready)
        self.bar.refresh(running, running and not self.waiting)

    def state(self, name, detail=None):
        self.current, self.detail = name, detail
        self._show_state()

    def _show_state(self):
        """Talking comes first, whatever else happens at the same time."""
        name, detail = self.current, self.detail
        if self.recorder.speaking:
            name, detail = "hearing", "The agent waits until you are done." if self.agent else "Go on."
        elif self.talking:
            name = "writing"
        elif self.recorder.live and name in ("idle", "stopped"):
            name, detail = "listening", "Just say it. " + ("Still sharing, Stop ends it." if self.portal else
                                                           "Nothing is shared yet.")
        title, icon = STATES[name]
        self.title_label.set_label(title)
        self.symbol.set_from_icon_name(icon)
        if detail is None:
            detail = self.where
        if name in ("idle", "stopped") and not detail:
            detail = ("Unexpected permissions. Sharing is disabled. See “About this app’s access” in the menu."
                      if not self.access else "Nothing is shared. The microphone is off.")
        self.detail_label.set_label(detail)
        self.detail_label.set_tooltip_text(detail)
        self.bar.show_state(name, detail)
        if self.current not in ("waiting", "acting"):
            self._show_rows()
        self.pause_button.set_label("Resume" if self.current == "paused" else "Pause")
        self.refresh()

    def log(self, kind, text, tell=False):
        """Add to the session log. The bar shows what is said, and other entries with `tell`.

        While the agent decides and acts, new rows wait for the next state. Otherwise this window
        would change the screen that the agent compares, and it would hold back its own keys.
        """
        before, self.logged = self.logged, monotonic()
        entry = (datetime.now().strftime("%H:%M:%S.%f")[:-3], self.logged - before if self.entries else 0.0, kind, text)
        self.entries.append(entry)
        self.unshown.append(entry)
        if tell or kind in ("request", "action", "say", "done"):
            self.bar.say(kind, text)
        if not self.agent:
            self._show_rows()

    def _show_rows(self):
        while self.unshown:
            self._add_row(*self.unshown.pop(0))

    def _show_newest(self):
        # Runs after the layout. A move in the middle of it changes the scrollbar but not the text.
        place = self.scroller.get_vadjustment()
        if self.following:
            place.set_value(place.get_upper())
        return False

    def _scrolled(self, place):
        self.following = place.get_value() + place.get_page_size() >= place.get_upper() - 20

    def _add_row(self, when, passed, kind, text):
        if kind == "request":
            self.following = True
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_start=8, margin_end=8,
                      margin_top=5, margin_bottom=5)
        style = {"problem": "warning", "done": "success", "request": "accent"}.get(kind, "dim-label")
        head = Gtk.Box(spacing=8)
        head.append(Gtk.Label(label=MARKS[kind], xalign=0, hexpand=True, css_classes=["caption-heading", style]))
        head.append(Gtk.Label(label=f"{when}  +{passed:.3f} s", css_classes=["caption", "dim-label", "numeric"],
                              tooltip_text="When it happened, and how long after the entry above"))
        box.append(head)
        box.append(Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=2, selectable=True, can_focus=False,
                             css_classes=["caption", "dim-label"] if kind == "timing" else []))
        self.rows.append(Gtk.ListBoxRow(child=box, activatable=False, focusable=False))
        self.stack.set_visible_child(self.scroller)

    def spent(self, cost, known, steps):
        limit = self.store.settings
        price = f"${cost:.3f}" if known else f"${cost:.3f} + unknown" if cost else "Cost unknown"
        self.money.set_label(f"{steps} of {limit.max_steps} steps · {price}")

    def active_model(self, role, provider, model):
        what = "voice" if role == "speech" else "pictures and text"
        self.where = f"{ROLES[role]}: {model}. Sending {what} to {provider.name} ({provider.address.where})."
        if role != "speech":
            self.state(self.current)

    def notify_user(self, title, text, code=None):
        """A desktop notification. With a code it can answer the approval that waits right now.

        Buttons are safe here: the agent cannot send any input while an approval waits. The code
        changes every time, so an old notification or another program cannot answer.
        """
        if (self.is_active() or self.bar.get_visible()) and not code:
            return
        notice = Gio.Notification.new(title)
        notice.set_body(text)
        if code:
            notice.set_priority(Gio.NotificationPriority.URGENT)
            for label, answer in (("Allow once", "yes"), ("Refuse", "no")):
                notice.add_button_with_target(label, "app.answer", GLib.Variant("s", f"{code} {answer}"))
        self.get_application().send_notification("attention", notice)

    def answered(self, reply):
        """A notification button was pressed."""
        code, _, answer = reply.partition(" ")
        if self.approval and secrets.compare_digest(code, self.approval.code):
            self.decide(answer == "yes")

    def decide(self, yes):
        """Answer the waiting approval. A yes that was on its way before, or comes too late, does not count."""
        a = self.approval
        if a and not a.answer.done() and (not yes or a.opens <= monotonic() < a.ends):
            a.answer.set_result(yes)

    # Requests

    def _submitted(self, *_):
        text = self.entry.get_text().strip()
        if self.submit(text):
            self.entry.set_text("")

    def submit(self, text):
        """Use typed or recognised text. Returns False when it was not accepted."""
        words = text.lower().strip(" .!?")
        if words in STOP:
            self.stop("Stopped by you")
            return True
        if words in CLEAR:
            self.clear()
            return True
        if words in PAUSE and self.agent and not self.waiting and not self.approval:
            self._pause_or_resume()
            return True
        self.hold = 0.0
        if self.approval and text:
            if words in YES:
                self.log("problem", "Words never count as an approval. Press Allow once.", tell=True)
            else:
                self.log("request", text)
                if self.agent:
                    self.agent.tell(text)
                self.decide(False)
            return True
        if self.waiting:
            self.log("request", text or "Continue")
            self.waiting.set_result(text)
            return True
        if not text or not self.access:
            return False
        if self.agent and self.task:
            self.log("request", text)
            self.agent.tell(text)
            return True
        if self.task or not self.store.settings.roles["actor"]:
            return False
        self.log("request", text)
        self.turn += 1
        self.task = spawn(self._work(text, SCOPES[self.scope_choice.get_selected()]))
        self.refresh()
        return True

    def share(self, *_):
        """Ask the desktop for shortcuts and screen sharing before any request is given."""
        if self.portal or self.task or not self.access or not self.store.settings.roles["actor"]:
            return False
        self.turn += 1
        self.task = spawn(self._prepare_session(SCOPES[self.scope_choice.get_selected()]))
        self.refresh()
        return True

    async def _prepare_session(self, scope):
        """Open sharing and shortcuts on their own, so you can talk or type right away."""
        try:
            if not await self._open_session(scope):
                self.log("session", "Cancelled. Nothing was shared.")
                return
            if self.floating:
                self._compact(True)
        except Problem as error:
            self.log("problem", str(error))
            self.notify_user("Could not share", str(error))
        except Exception:
            self.log("problem", "Something went wrong inside the app, so sharing ended.")
            raise
        finally:
            if self.task is asyncio.current_task():
                self.turn += 1
                self.task = None
                self.where = "Still sharing. Press Stop to end it." if self.portal else ""
                self.state("idle")

    async def _work(self, goal, scope):
        """One task from the request to the result. Stopping cancels it at any point."""
        well, agent, past, result = False, None, [], "It ended early, before it was complete."
        memory = self.past  # clear() replaces it
        try:
            if not self.portal and not await self._open_session(scope):
                self.log("session", "Cancelled. Nothing was shared.")
                return
            if self.floating:
                self._compact(True)
            self.log("session", self._models())
            past = self._earlier()
            agent = self.agent = Agent(goal, self.client, self.eyes, self.hands, self, self.store.settings, past)
            self.refresh()
            result = f"Its result: {await agent.run()}"
            self.notify_user("Finished", result.partition(": ")[2])
            well = True
        except (Problem, ModelError) as error:
            self.log("problem", str(error))
            self.notify_user("The task ended", str(error))
        except Exception:
            self.log("problem", "Something went wrong inside the app, so the task ended.")
            raise  # tasks.py reports where
        finally:
            if agent:
                steps = " / ".join(note[:200] for note in agent.notes[len(past):][-4:])
                memory.append([f"Earlier task: {goal}", result, *([] if well else [f"Its last steps: {steps}"])])
            if self.task is asyncio.current_task():  # not when stop() already cleaned up
                self.turn += 1
                self.task = self.agent = None
                closing = self.portal and not well
                if closing:
                    self._close_session()
                if agent:
                    self.log("timing", agent.watch.summary())
                if closing:
                    self.log("session", "Sharing and input are off.")
                self.where = ("Still sharing. Press Stop to end it." if self.portal else "")
                self.state("idle")

    def _earlier(self):
        """Notes about the last tasks, unless a server would get them that was not part of those tasks."""
        roles, provider = self.store.settings.roles, self.store.provider
        receivers = {provider(choice.provider).address.origin
                     for role in ("actor", "judge", "planner") for choice in roles[role]}
        if not receivers <= self.receivers:
            self.past.clear()
        self.receivers = receivers
        return [note for task in self.past for note in task]

    def _models(self):
        """Which models work on this task. It explains a lot when someone reads the log."""
        used = []
        for role, name in (("actor", "Main model"), ("judge", "judge"), ("planner", "planner")):
            for choice in self.store.settings.roles[role][:1]:
                provider = self.store.provider(choice.provider).name
                used.append(f"{name} {choice.model} at {provider}, reasoning {LABELS[choice.reasoning].lower()}")
        return "; ".join(used) + "."

    async def _open_session(self, scope):
        settings = self.store.settings
        if scope == "screen" and not settings.whole_screen:
            return False
        if not await self._disclose(scope) or scope == "screen" and not settings.whole_screen:
            return False
        self.scope = scope
        self.state("sharing", "Choose the shortcuts and what to share in your desktop’s dialogs.")
        loop = asyncio.get_running_loop()
        opened = loop.create_future()

        def fail(message):
            if not opened.done():
                opened.set_exception(Problem(message))

        self.portal = Portal(fail, self.stop, self._shortcut)
        portal = self.portal
        bound = loop.create_future()
        portal.bind_shortcuts(lambda keys: bound.done() or bound.set_result(keys))
        try:
            await asyncio.wait({bound, opened}, return_when=asyncio.FIRST_COMPLETED)
            if opened.done():
                opened.result()
            self.keys = bound.result()
            if "stop" in self.keys:
                self.log("session", f"Stop at any time with {self.keys['stop']}."
                         + (f" Allow a shown action with {self.keys['allow']}." if "allow" in self.keys else "")
                         + (f" Hold {self.keys['talk']} to talk, or leave the microphone on." if "talk" in self.keys
                            and settings.roles["speech"] else ""))
            elif scope == "screen" and not await self._confirm(
                    "No stop shortcut", "No key is set for stopping the agent. You can only stop it with the Stop "
                    "button or by ending the sharing.", "Continue anyway"):
                self._close_session()
                return False

            def shared(fd, node, properties):
                if opened.done():
                    os.close(fd)
                else:
                    opened.set_result((fd, node, properties))

            portal.watch_lock(lambda: portal.share(scope, shared))
            fd, node, properties = await opened
        except Problem:
            self._close_session()
            raise
        except asyncio.CancelledError:
            if opened.done() and not opened.cancelled() and not opened.exception():
                os.close(opened.result()[0])  # nobody took it over
            raise
        size = properties.get("size")
        self.eyes = Eyes(fd, node, size, self._picture if scope == "window" else None, self._pointer, self.stop)
        await self.eyes.start()
        if self.portal is not portal:  # it could not start and everything is closed again
            raise asyncio.CancelledError
        if scope == "screen":
            if not size:
                self._close_session()
                raise Problem("The desktop did not say how large the shared screen is.")
            self.hands = Hands(lambda method, signature, *values:
                               portal.send_input(node, method, signature, *values),
                               size, settings.pointer_speed, settings.typing_delay, symbol,
                               allowed=lambda: settings.whole_screen and settings.mode != "look",
                               notice=self._acting)
        self.log("session", "Sharing your whole screen. The agent can use mouse and keyboard." if self.hands else
                 "Sharing one window. The agent can only look, because keys and clicks could land in other windows.")
        if not self.floating:
            self.log("session", "Open the app with the newest start.sh to get a small bar that stays on top instead "
                                "of this window. It needs KDE Plasma 6.6.")
        return True

    async def _disclose(self, scope):
        """Before the first use, say what each provider receives. Whole screen warns every time."""
        settings, lines, new = self.store.settings, [], []
        for role in ("actor", "planner", "judge"):
            for choice in settings.roles[role]:
                provider = self.store.provider(choice.provider)
                line = f"• {provider.name} ({provider.address.origin}, {provider.address.where})"
                if line not in lines:
                    lines.append(line)
                    new += [f"{provider.address.origin} screenshots"]
        unknown = [entry for entry in new if entry not in settings.disclosed]
        if scope == "window" and not unknown:
            return True
        text = ("These receive pictures of what you share and your requests:\n" + "\n".join(lines))
        if scope == "screen":
            text = ("The agent can see and touch every window and notification on the screen you share. "
                    "Close private windows first, or share a second monitor.\n\n" + text)
        if not await self._confirm("Share your whole screen?" if scope == "screen" else "Send pictures to a model?",
                                   text, "Share"):
            return False
        settings.disclosed += unknown
        self.store.save()
        return True

    async def consent(self, role, provider):
        """Asked before every request. True once the user knows that this server receives this kind of data."""
        kind = "voice" if role == "speech" else "screenshots"
        entry = f"{provider.address.origin} {kind}"
        if entry in self.store.settings.disclosed:
            return True
        where = f"{provider.name} ({provider.address.origin}, {provider.address.where})"
        self.notify_user("A question before sending", f"Send to {provider.name}?")
        if not await self._confirm(
                "Send your voice?" if kind == "voice" else "Send pictures to another model?",
                f"{where} turns your recordings into text. This app does not save them." if kind == "voice" else
                f"{where} receives pictures of what you share and your requests.", "Send"):
            return False
        self.store.settings.disclosed.append(entry)
        self.store.save()
        return True

    async def _confirm(self, heading, body, yes):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("no", "Cancel")
        dialog.add_response("yes", yes)
        dialog.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("no")
        dialog.set_default_response("no")
        answer = asyncio.get_running_loop().create_future()
        dialog.connect("response", lambda _d, response: answer.done() or answer.set_result(response == "yes"))
        parent = self.bar if self.bar.get_visible() else self
        parent.present()
        dialog.present(parent)
        try:
            return await answer
        finally:
            dialog.force_close()

    def _picture(self, picture):
        """Preview of a shared window. A shared screen would show itself endlessly."""
        self.preview.set_paintable(picture.texture())
        self.preview.set_visible(True)

    def _pointer(self, place):
        if self.hands:
            self.hands.seen(place and self.hands.point(*place))

    # What the agent needs from the user

    async def approve(self, text, reasons, spot=None):
        """True, False, or None without an answer. Input is impossible while this waits.

        `spot` is a picture of the place in question.
        """
        answer, drawn = (asyncio.get_running_loop().create_future() for _ in range(2))
        window = Adw.Window(title="Allow this action?", default_width=420, resizable=False,
                            application=self.get_application())
        code = secrets.token_hex(16)
        approval = self.approval = Approval(window, answer, code)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20, margin_end=20,
                      margin_top=4, margin_bottom=20)
        words = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=2, css_classes=["title-4"])
        box.append(Gtk.ScrolledWindow(child=words, propagate_natural_height=True, max_content_height=260,
                                      hscrollbar_policy=Gtk.PolicyType.NEVER))
        if spot:
            box.append(Gtk.Picture(paintable=spot, content_fit=Gtk.ContentFit.CONTAIN, height_request=150,
                                   alternative_text="The place on the screen, with a red frame"))
        why = "; ".join(reasons)
        box.append(Gtk.Label(label=why[0].upper() + why[1:] + ".", xalign=0, wrap=True, css_classes=["dim-label"]))
        hint = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
        box.append(hint)
        no = Gtk.Button(label="Refuse", hexpand=True)
        yes = Gtk.Button(label="Allow once", hexpand=True, sensitive=False, css_classes=["suggested-action"])
        buttons = Gtk.Box(spacing=8, homogeneous=True)
        buttons.append(no)
        buttons.append(yes)
        box.append(buttons)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        window.set_content(view)

        no.connect("clicked", lambda *_: self.decide(False))
        yes.connect("clicked", lambda *_: self.decide(True))
        window.connect("close-request", lambda *_: self.decide(False))
        keys = Gtk.ShortcutController()
        keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                           Gtk.CallbackAction.new(lambda *_: self.decide(False) or True)))
        window.add_controller(keys)
        window.set_focus(no)
        window.present()
        window.get_frame_clock().connect("after-paint", lambda *_: drawn.done() or drawn.set_result(None))
        self.notify_user("Allow this action?", f"{text}\n{why[0].upper()}{why[1:]}.", code)
        shortcut = f" {self.keys['allow']} also allows it." if "allow" in self.keys else ""
        try:
            # Time counts from when the user can see it. The first popup can take a second to draw.
            await asyncio.wait({answer, drawn}, timeout=3, return_when=asyncio.FIRST_COMPLETED)
            approval.opens, approval.ends = monotonic() + 1, monotonic() + PATIENCE
            while (left := approval.ends - monotonic()) > 0:
                hint.set_label(f"No answer in {left:.0f} seconds means no.{shortcut}")
                yes.set_sensitive(monotonic() >= approval.opens)
                done, _ = await asyncio.wait({answer}, timeout=min(1, left))
                if done:
                    return answer.result()
            return None
        finally:
            self.approval = None
            window.destroy()
            self.get_application().withdraw_notification("attention")
            # Closing gives the keyboard back to the window that had it before.
            await asyncio.sleep(.4)

    async def ask(self, question):
        self.log("say", question)
        self.state("asking", f"{'Say or type' if self.recorder.live else 'Type'} your answer, or press Continue.")
        self.notify_user("The agent has a question", question)
        return await self._answer()

    async def paused(self, reason):
        self.log("problem" if reason != "Paused by you." else "session", reason, tell=True)
        self.state("paused", "Press Continue when you are ready.")
        self.notify_user("Paused", reason)
        await self._answer()
        if self.bar.message.get_label() == reason:
            self.bar.say("say", "")
        self.state("thinking")

    async def _answer(self):
        self.waiting = asyncio.get_running_loop().create_future()
        self.turn += 1
        self.refresh()
        try:
            text = await self.waiting
        finally:
            self.waiting = None
            self.turn += 1
            self.refresh()
        if self.current == "paused" and text:
            self.agent.tell(text)
        return text

    async def more(self, reached):
        self.state("asking", f"Limit reached: {reached}")
        self.notify_user("Limit reached", reached)
        return await self._confirm("Limit reached", f"This task has used {reached}. Continue with the same "
                                   "limits again? You can change them in the settings.", "Continue")

    def speaking(self):
        return self.recorder.speaking or self.talking is not None

    async def quiet(self):
        """Wait until the user is done talking and the words are there."""
        while self.speaking():
            await asyncio.sleep(.05)
        if self.hands and self.hands.obstacle == TALKING:
            self.hands.obstacle = None

    async def free(self):
        """Wait until the user is done talking, typing or using the bar."""
        await self.quiet()
        if monotonic() < self.hold:
            self.state("thinking", "Waiting until you are done.")
        while monotonic() < self.hold:
            await asyncio.sleep(.1)
            await self.quiet()
        for _ in range(10):  # KDE needs a moment to give the keyboard back
            if not self.bar.is_active():
                break
            await asyncio.sleep(.1)
        await self.quiet()

    def has_focus(self):
        return self.is_active() or self.bar.is_active() or bool(self.approval and self.approval.window.is_active())

    def untypeable(self, text):
        """The first character that the current keyboard layout cannot produce, or None."""
        for char in dict.fromkeys(text):
            found, keys = self.get_display().map_keyval(symbol(char))
            # Levels beyond AltGr need key sequences that the desktop does not send for us.
            if not found or not any(key.level <= 3 for key in keys):
                return f"“{char}”"
        return None

    # Voice

    def _mic_toggled(self, button):
        """Left on, the microphone waits for a voice. Turning it off sends what was said until then."""
        if not button.get_active():
            self._words(self.recorder.stop())
            return
        self.recorder.cancel()  # the key could still be held
        self.held = None
        try:
            self.recorder.listen(self._voice, self._words, self._mic_lost)
        except RuntimeError as error:
            self._mic_lost(str(error))
        self._show_state()

    def _shortcut(self, name, pressed):
        if name == "allow" and pressed and self.approval and not self.hands.busy:
            self.decide(True)
        elif name == "talk" and not pressed and self.held is not None:
            turn, self.held = self.held, None
            self._words(self.recorder.stop(), turn)
        elif name == "talk" and pressed and self.store.settings.roles["speech"] and not self.recorder.live:
            try:
                self.recorder.start()
            except RuntimeError as error:
                self._mic_lost(str(error))
                return
            self.held = self.turn
            self._voice()

    def _let_go(self):
        """Close the microphone and forget what it heard."""
        self.recorder.cancel()
        self.held = None
        self.heard.clear()

    def _mic_lost(self, message):
        self.log("problem", message, tell=True)
        self.mic.set_active(False)

    def _voice(self):
        """The user starts to talk. The agent's hands stop right now, and it waits for the words."""
        if self.hands:
            self.hands.interrupt(TALKING)
        self.log("timing", "You started to talk.")
        self._show_state()

    def _left_out(self, difference):
        """Somebody else talks. That can go on for long, so the log mentions it at most twice a minute."""
        now = monotonic()
        if self.left_out is None or now - self.left_out > 30:
            self.left_out = now
            self.log("timing", f"A voice {difference:.0f} dB quieter than yours was ignored. If that was you, "
                               "talk louder or choose Everyone in the settings.")

    def _words(self, sound, turn=None):
        if sound:
            self.log("timing", f"You finished talking. {(len(sound) - 44) / 2 / RATE:.2f} s of sound.")
            self.heard.append((sound, turn))
            if not self.talking:
                self.talking = spawn(self._recognise())
        self._show_state()

    async def _recognise(self):
        """Turn recordings into text, one after the other, and use the text like typed one."""
        try:
            while self.heard:
                sound, turn = self.heard.popleft()
                try:
                    text = (await self.client.transcribe(sound)).strip()
                except ModelError as error:
                    self.log("problem", str(error), tell=True)
                    if turn is None and not error.retry:  # it would fail again after every sentence
                        self.mic.set_active(False)
                    continue
                if turn is None and "".join(c for c in text.lower() if c.isalnum() or c == " ").strip() in NOTHING:
                    self.log("timing", f"“{text}” was ignored, because it says nothing.")
                    continue
                if not text:
                    self.log("problem", "No speech was recognised.", tell=True)
                    continue
                opening = self.task if not self.agent else None
                while opening and self.task is opening and not self.agent:  # the desktop asks what to share
                    await asyncio.sleep(.1)
                self.entry.set_text(text)  # always shown
                # Step by step, or when the situation changed meanwhile, the user presses the button.
                same = turn is None and (not opening or self.agent) or turn == self.turn
                if text.lower().strip(" .!?") in STOP or same and self.store.settings.mode != "step":
                    self._submitted()
        finally:
            if self.talking is asyncio.current_task():
                self.talking = None
                self._show_state()

    # Stopping

    def _pause_or_resume(self, *_):
        if self.current == "paused" and self.waiting:
            self.waiting.set_result("")
        elif self.agent:
            self.agent.pause()
            self.detail_label.set_label("Pausing after this step.")

    def clear(self, *_):
        """Start afresh: forget earlier tasks, the log and a task that still runs. Sharing goes on."""
        if self.task and not self.agent:
            return  # the desktop still asks what to share
        task, self.task, self.agent = self.task, None, None
        if self.hands:
            self.hands.interrupt("Cleared by you.")
        if task:
            task.cancel()
            self.turn += 1
        self.past = deque(maxlen=3)
        self.entries.clear()
        self.unshown.clear()
        self.rows.remove_all()
        self.money.set_label("")
        self.bar.forget()
        self.where = "Still sharing. Press Stop to end it." if self.portal else ""
        self.state("idle")

    def stop(self, reason):
        """End everything now. Input goes first."""
        if self.hands:
            self.hands.stop()
        self._let_go()
        self.mic.set_active(False)
        agent = self.agent
        for task in (self.task, self.talking):
            if task:
                task.cancel()
        self.task = self.agent = self.talking = None
        self.turn += 1
        active = self.portal is not None
        self._close_session()
        self.where = ""
        self.state("stopped")
        if agent:
            self.log("timing", agent.watch.summary())
        if active or self.entries:
            self.log("session", f"{reason.rstrip('.')}. Sharing and input are off.")

    def _close_session(self):
        """End sharing, input and recording."""
        hands, self.hands = self.hands, None
        if hands:
            hands.stop()
        eyes, self.eyes = self.eyes, None
        if eyes:
            eyes.stop()
        portal, self.portal = self.portal, None
        if portal:
            portal.close()
        self._let_go()  # without the portal, the end of the talk key would go unnoticed
        self.mic.set_active(False)
        self.scope, self.keys = None, {}
        self._compact(False)
        self.preview.set_visible(False)
        self.preview.set_paintable(None)

    def _closing(self, *_):
        if self.bar.get_visible():  # this window is only open for the log
            self.set_visible(False)
            return True
        self.stop("Closed")
        self.client.close()
        self.get_application().quit()
        return False

    # Settings and menu

    def open_settings(self, *_):
        from settings_ui import SettingsDialog
        SettingsDialog(self.store, self.client, self._settings_changed).present(self)

    def _settings_changed(self):
        settings = self.store.settings
        if self.scope == "screen" and not settings.whole_screen:
            self.stop("Whole-screen control was turned off")
        self.recorder.margin = VOICES[settings.voices]
        if self.recorder.live and not settings.roles["speech"]:
            self._let_go()
            self.mic.set_active(False)
        if self.hands:
            self.hands.speed, self.hands.delay = settings.pointer_speed, settings.typing_delay / 1000
            if settings.mode == "look" and self.hands.busy:
                self.hands.interrupt("Look only was turned on.")
        if not settings.whole_screen:
            self.scope_choice.set_selected(0)
        elif not self.portal and settings.whole_screen != getattr(self, "_whole", False):
            self.scope_choice.set_selected(1)
        self._whole = settings.whole_screen
        self.refresh()

    def _scope_chosen(self, *_):
        if self.scope_choice.get_selected() == 1 and not self.store.settings.whole_screen:
            self.scope_choice.set_selected(0)
            dialog = Adw.AlertDialog(heading="Whole-screen control is off",
                                     body="Turn it on in Settings, under Control. The agent can then see and touch "
                                          "everything on the screen you share.")
            dialog.add_response("ok", "Close")
            dialog.add_response("open", "Open settings")
            dialog.connect("response", lambda _d, answer: answer == "open" and self.open_settings())
            dialog.present(self)

    def log_text(self):
        """The whole log, with the time of every entry and how long after the one before it came."""
        lines = [f"{when}  +{passed:.3f}  {MARKS[kind]}: {text}" for when, passed, kind, text in self.entries]
        return "\n".join([f"Voice Speed, {datetime.now():%Y-%m-%d}. The second column is the seconds since the line above.",
                          "", *lines, ""])

    def _save_log(self, *_):
        dialog = Gtk.FileDialog(title="Save log", initial_name="voice-speed-log.txt")
        text = self.log_text()

        def chosen(_dialog, result):
            try:
                file = dialog.save_finish(result)
                file.replace_contents(text.encode(), None, False, Gio.FileCreateFlags.PRIVATE, None)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.log("problem", "The log could not be saved.")

        dialog.save(self, None, chosen)

    def _show_access(self, *_):
        dialog = Adw.AlertDialog(
            heading="About this app’s access",
            body=f"{self.details}\n\nThe network reaches the providers you set up. Sound is for the microphone, "
                 "only while you talk or leave it on. Your screen, mouse and keyboard are only available while you share them, and you "
                 "are asked every time.\n\nCheck from outside the app with\n"
                 f"flatpak info --show-permissions {APP_ID}")
        dialog.add_response("ok", "Close")
        dialog.present(self)


def prepare(app):
    answer = Gio.SimpleAction.new("answer", GLib.VariantType("s"))
    answer.connect("activate", lambda _a, value: [
        w.answered(value.get_string()) for w in app.get_windows() if isinstance(w, Window)])
    app.add_action(answer)
    # Sent by the script that tools/start.sh gives to KDE. Without it the bar could end up behind other windows.
    floating = Gio.SimpleAction.new("floating", None)
    floating.connect("activate", lambda *_: [
        setattr(w, "floating", True) for w in app.get_windows() if isinstance(w, Window)])
    app.add_action(floating)


def open_window(app):
    (next((w for w in app.get_windows() if isinstance(w, Window)), None) or Window(app)).present()


def main():
    app = Adw.Application(application_id=APP_ID)
    app.connect("activate", open_window)
    prepare(app)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
