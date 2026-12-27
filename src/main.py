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
from conference import Conference, RulesButton
from eyes import Eyes
from hands import Hands
from hearing import RATE
from meeting import Meeting
from models import Client, ModelError
from portal import Portal
import prompts
from reasoning import LABELS
from store import VOICE_ROLES, VOICES, Store, Vault
from tasks import spawn
from version import VERSION
from voice import Recorder
from words import CLEAR, NO, NOTHING, PAUSE, STOP, YES, bare, goes_on
from workspace import Workspace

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
    "meeting": ("Listening to the conference", "system-users-symbolic"),
}
MARKS = {"request": "You", "action": "Action", "decision": "Decision", "result": "Result", "say": "Agent",
         "done": "Finished", "problem": "Problem", "check": "Check", "session": "Session", "timing": "Timing"}
ROLES = {"actor": "Main model", "judge": "Judge", "planner": "Planner", "speech": "Speech",
         "listener": "Listener", "speakers": "Speech"}
SCOPES = ("window", "screen", "workspace")
NO_WORKSPACE = ("The workspace is a second desktop in a window, just for the agent. It needs KDE Plasma and the entry in the "
                "application menu that update.sh makes, so close the app, run update.sh once and open the app from the menu.")
PATIENCE = 90  # seconds until a missing answer to an approval counts as no
TALKING = "You started to talk."
TYPING = "You started to type."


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
        super().__init__(application=app, title="Voice Speed", default_width=500, default_height=680)
        self.store = store or Store(os.path.join(GLib.get_user_config_dir(), "settings.json"), Vault())
        self.client = Client(self.store, self.active_model, consent=self.consent,
                             report=lambda role, text: self.log("timing", f"{ROLES[role]}: {text}"))
        self.recorder = recorder or Recorder()
        self.access, self.details = inspect_access(X11_OUT)
        self.portal = self.eyes = self.hands = self.agent = self.task = None
        self.workspace, self.room = Workspace(), None  # the separate desktop, and the portal inside it while it is shared
        self.meeting = self.listening = None  # Meeting while there is a conference, and the task that runs it
        self.scope = None  # of the open session
        self.keys = {}  # shortcut name -> key description
        self.waiting = None  # future for an answer from the user
        self.approval = None  # Approval while an action needs one
        self.entries = []  # (time, seconds since the one before, kind, text), the session log
        self.logged = 0.0  # when the newest one was added
        self.following = True  # keep the newest log entry in view, until the user scrolls up
        self.unshown = []  # entries without a row yet
        self.past = deque(maxlen=3)  # what the last tasks did, one list of notes for each
        self.unfinished = None  # the agent of the last task, if that ended before it was done
        self.receivers = set()  # addresses that know about them
        self.floating = False  # KDE keeps our small bar on top, see tools/start.sh
        self.hold = 0.0  # the agent does not act before this time, because the user types or reaches for the bar
        self.talking = None  # task that turns speech into text
        self.recorder.margin, self.recorder.missed = VOICES[self.store.settings.voices], self._left_out
        self.left_out = None  # when the log last said so
        self.heard = deque()  # recordings still to be turned into text
        self.down = set()  # shortcuts that are held, because a held key can repeat itself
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
                                     ("Save conversation…", "save-talk", self._save_talk),
                                     ("About this app’s access", "access", self._show_access)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
            menu.append(label, f"win.{name}")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))
        settings = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Settings")
        settings.connect("clicked", self.open_settings)
        header.pack_end(settings)
        self.shrink = Gtk.Button(icon_name="view-restore-symbolic", tooltip_text="Show only the small bar", visible=False)
        self.shrink.connect("clicked", self._shrink)
        header.pack_end(self.shrink)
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
        self.conference = Conference(self)
        self.pages = Gtk.Stack(vexpand=True)
        self.pages.add_named(self.stack, "assistant")
        self.pages.add_named(self.conference, "conference")
        self.view = Adw.ToggleGroup(homogeneous=True, margin_start=16, margin_end=16, margin_bottom=8)
        for name, label in (("assistant", "Assistant"), ("conference", "Conference")):
            self.view.add(Adw.Toggle(name=name, label=label))
        self.view.connect("notify::active-name", self._view_chosen)

        self.scope_choice = Gtk.DropDown.new_from_strings(["One window, look only", "Whole screen, can act",
                                                           "Workspace, can act"])
        self.scope_choice.set_tooltip_text("What the agent can see and do")
        self.scope_choice.set_selected(1 if self.store.settings.whole_screen else 0)
        self.scope_choice.connect("notify::selected", self._scope_chosen)
        self.share_button = Gtk.Button(label="Share", tooltip_text="Share now and set up shortcuts before asking")
        self.share_button.connect("clicked", self.share)
        self.money = Gtk.Label(xalign=1, hexpand=True, css_classes=["caption", "dim-label", "numeric"])
        options = Gtk.Box(spacing=8)
        options.append(self.scope_choice)
        options.append(self.share_button)
        self.rules = RulesButton(self)
        options.append(self.rules)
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
        for widget in (status, self.view, self.preview, self.pages):
            body.append(widget)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        view.add_bottom_bar(bottom)
        self.set_content(view)
        self._guard(self)

    # The small bar

    def _compact(self, on):
        """While something is shared, the small bar takes the place of this window.

        With the workspace the user can choose. This window is outside of it, where the agent cannot see or touch it.
        """
        if on:
            if self.scope == "workspace" and not self.store.settings.only_bar:
                return
            self.bar.appear()
            self.set_visible(False)
        elif self.bar.get_visible():
            self.bar.set_visible(False)
            self.present()

    def _shrink(self, *_):
        if self.scope == "workspace":
            self._prefer_bar(True)
        self._compact(True)

    def show_full(self):
        """The button on the bar. On a shared screen the bar stays, because the agent may need the space."""
        if self.scope == "workspace":
            self._prefer_bar(False)
            self._compact(False)
        elif self.get_visible():
            self.set_visible(False)
        else:
            self.present()

    def _prefer_bar(self, on):
        self.store.settings.only_bar = on
        self.store.save()

    def _touched(self, seconds):
        self.hold = max(self.hold, monotonic() + seconds) if seconds else 0.0

    def _typed(self, entry):
        self._touched(15 if entry.get_text() else 0)
        self.refresh()

    def _acting(self, on):
        self.bar.through(on and self.bar.get_visible() and self.scope != "workspace")

    def _guard(self, window):
        """While the agent acts, input that reaches our own windows may be its own. Ignore it and pause.

        Stop is the exception. Pressing it is always safe.
        """
        events = Gtk.EventControllerLegacy(propagation_phase=Gtk.PropagationPhase.CAPTURE)

        def check(controller, _event):
            event = controller.get_current_event()
            if event is None or event.get_event_type() not in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.KEY_PRESS):
                return False
            if not (self.hands and self.hands.busy) or self.scope == "workspace":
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
        self.shrink.set_visible(self.floating and session)
        self.clear_button.set_sensitive(bool(self.entries) and not (running and self.agent is None))
        self.scope_choice.set_sensitive(not session and not running)
        self.share_button.set_visible(not session and self.view.get_active_name() == "assistant")
        self.share_button.set_sensitive(self.access and ready and not session and not running)
        self.setup_button.set_visible(not ready)
        self.empty.set_title("What should I do?" if ready else "Set up a model first")
        self.empty.set_icon_name("input-mouse-symbolic" if ready else "emblem-system-symbolic")
        self.empty.set_description(
            "Press Share to give permissions first, or type a request and press Start." if ready else
            "Choose the AI model that looks at your screen, for example from OpenRouter or LM Studio.")
        self.stack.set_visible_child(self.scroller if self.entries else self.empty)
        self.mic.set_visible(bool(self.store.settings.roles["speech"] or self.meeting))
        self.entry.set_placeholder_text("Your answer" if self.waiting and self.current != "paused" else
                                        "Say something to the conference assistant" if self.meeting else
                                        "Add something" if running else "What should I do?")
        self.send.set_label("Continue" if self.waiting else "Add" if running or self.meeting else "Start")
        self.rules.refresh()
        self.conference.changed()
        self.send.set_sensitive(self.access and ready)
        self.bar.refresh(running, (running or self.meeting is not None) and not self.waiting)

    def state(self, name, detail=None):
        self.current, self.detail = name, detail
        self._show_state()

    def _show_state(self):
        """Talking comes first, whatever else happens at the same time."""
        name, detail = self.current, self.detail
        if self.meeting:
            if name in ("idle", "stopped"):
                count, muted = len(self.meeting.people.known), "" if self.recorder.live else " The microphone is off."
                name, detail = "meeting", f"{count or 'No'} {'person' if count == 1 else 'people'} recognised.{muted}"
        elif self.recorder.speaking:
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
        self.bar.show_state(name, title, detail)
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
        if role == "listener" or role in VOICE_ROLES and self.meeting:
            return  # these work all the time, next to the agent
        what = "voice" if role in VOICE_ROLES else "pictures and text"
        self.where = f"{ROLES[role]}: {model}. Sending {what} to {provider.name} ({provider.address.where})."
        if role not in VOICE_ROLES:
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
        if self.meeting:
            self.meeting.write(text)
            return True
        if self.agent and self.task:
            self.log("request", text)
            self.agent.tell(text)
            return True
        if self.task or not self.store.settings.roles["actor"]:
            return False
        self.log("request", text)
        again = self.unfinished if goes_on(text) else None
        self.task = spawn(self._work(text, SCOPES[self.scope_choice.get_selected()], again))
        self.refresh()
        return True

    def share(self, *_):
        """Ask the desktop for shortcuts and screen sharing before any request is given."""
        if self.portal or self.task or not self.access or not self.store.settings.roles["actor"]:
            return False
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
                self.task = None
                self.where = "Still sharing. Press Stop to end it." if self.portal else ""
                self.state("idle")

    async def _work(self, goal, scope, again=None):
        """One task from the request to the result. Stopping cancels it at any point. `again`: see _one_task."""
        well = False
        try:
            if not self.portal and not await self._open_session(scope):
                self.log("session", "Cancelled. Nothing was shared.")
                return
            if self.floating:
                self._compact(True)
            await self._one_task(goal, again)
            well = True
        except (Problem, ModelError) as error:
            self.log("problem", str(error))
            self.notify_user("The task ended", str(error))
        except Exception:
            self.log("problem", "Something went wrong inside the app, so the task ended.")
            raise  # tasks.py reports where
        finally:
            if self.task is asyncio.current_task():  # not when stop() already cleaned up
                agent, self.task, self.agent = self.agent, None, None
                closing = self.portal and not well
                if closing:
                    self._close_session()
                if agent:
                    self.log("timing", agent.watch.summary())
                if closing:
                    self.log("session", "Sharing and input are off.")
                self.where = ("Still sharing. Press Stop to end it." if self.portal else "")
                self.state("idle")

    async def _one_task(self, goal, again=None):
        """Let the agent do it with the open session. Returns its closing text.

        `again` is the agent of an unfinished task that the user wants to go on with.
        """
        memory = self.past  # clear() replaces it
        settings, scope = self.store.settings, self.scope
        self.log("session", self._models())
        past = self._earlier()
        agent = self.agent = Agent(goal, self.client, self.eyes, self.hands, self, settings, past,
                                   extra=lambda: prompts.extra(scope, settings.instructions(scope)))
        if again and again is self.unfinished:  # _earlier may have dropped it
            agent.follow(again, goal)
            if memory:
                memory.pop()  # its short version
            self.log("session", f"Going on with the unfinished task: {agent.goal}")
        self.refresh()
        well, result = False, "It ended early, before it was complete."
        try:
            text = await agent.run()
            well = not agent.cut
            if well:
                result = f"Its result: {text}"
            self.notify_user("Finished" if well else "The task ended", text)
            return text
        finally:
            steps = " / ".join(note[:200] for note in agent.notes[agent.first:][-4:])
            first, *later = agent.wishes()
            memory.append([f"Earlier {first[0].lower()}{first[1:]}", *later, result,
                           *([] if well else [f"Its last steps: {steps}"])])
            if memory is self.past:
                self.unfinished = None if well else agent

    # The conference, see meeting.py

    def _view_chosen(self, group, _param):
        self.pages.set_visible_child_name(group.get_active_name())
        self.refresh()

    def meeting_problem(self):
        """Why no conference can start, or None."""
        roles, everyone = self.store.settings.roles, self.store.settings.command == "everyone"
        if not roles["actor"]:
            return "Set up a main model first."
        if not roles["speakers"] and not (everyone and roles["speech"]):
            return ("Choose a “Conference speech” model that can tell people apart. OpenRouter has several. "
                    + ("" if roles["speech"] else "It is also needed to understand anybody."))
        return None

    def start_meeting(self):
        if self.meeting or self.task or not self.access:
            return False
        if self.meeting_problem():
            self.open_settings()
            return False
        self.task = spawn(self._prepare_meeting(SCOPES[self.scope_choice.get_selected()]))
        self.refresh()
        return True

    async def _prepare_meeting(self, scope):
        settings = self.store.settings
        try:
            sound = " and everything this computer plays" if settings.computer_sound else ""
            if not await self._confirm(
                    "Does everybody know?", f"The microphone stays on. What people say{sound} goes to your speech provider, "
                    "and the text to the model that listens. Tell everybody before you start. In many countries it is "
                    "forbidden to record people without their consent.", "Everybody agrees"):
                return
            if not self.portal and not await self._open_session(scope):
                self.log("session", "Cancelled. Nothing was shared.")
                return
            self.mic.set_active(False)  # opens again with other settings
            self.recorder.margin, self.recorder.computer = None, settings.computer_sound
            self.meeting = Meeting(self.client, self, settings, self.scope)
            self.conference.show_meeting(self.meeting)
            self.log("session", "The conference began.")
            self.listening = spawn(self._meet(self.meeting))
            self.mic.set_active(True)
            if settings.computer_sound and self.recorder.live and not self.recorder.hears_computer:
                self.log("problem", "What the computer plays cannot be recorded, so people in a call are not heard. "
                                    "Only the microphone is on.")
            if self.floating:
                self._compact(True)
        except Problem as error:
            self.log("problem", str(error))
            self.notify_user("Could not share", str(error))
        finally:
            if self.task is asyncio.current_task():
                self.task = None
                self.state("idle")

    async def _meet(self, meeting):
        reason = "The conference ended"
        try:
            await meeting.run()
        except Problem as error:
            self.log("problem", str(error))
            self.notify_user("The conference ended", str(error))
        except Exception:
            self.log("problem", "Something went wrong inside the app, so the conference ended.")
            raise
        finally:
            if self.meeting is meeting:
                self.listening = None  # this very task, which must not cancel itself
                self.stop(reason)

    def begin(self, goal):
        """The conference has a task for the agent."""
        async def work():
            try:
                return await self._one_task(goal)
            finally:
                if self.task is asyncio.current_task():
                    agent, self.task, self.agent = self.agent, None, None
                    if agent:
                        self.log("timing", agent.watch.summary())
                    self.state("idle")

        self.task = spawn(work(), (Problem, ModelError))
        return self.task

    def cut(self):
        """End the running task at once, but nothing else."""
        task, self.task, self.agent = self.task, None, None
        if self.hands:
            self.hands.interrupt("Stopped in the conference.")
        if task:
            task.cancel()
        self.state("idle")

    def tell(self, text):
        if self.waiting and self.current != "paused":
            self.waiting.set_result(text)
        elif self.agent:
            self.agent.tell(text)

    def progress(self):
        return " / ".join(note[:200] for note in self.agent.notes[-4:]) if self.agent else ""

    def talking_now(self):
        return self.recorder.speaking

    def changed(self):
        self._show_state()

    def spent_talking(self, cost, known):
        self.money.set_label(f"${cost:.3f}{'' if known else ' + unknown'} for listening")

    def _earlier(self):
        """Notes about the last tasks, unless a server would get them that was not part of those tasks."""
        roles, provider = self.store.settings.roles, self.store.provider
        receivers = {provider(choice.provider).address.origin
                     for role in ("actor", "judge", "planner") for choice in roles[role]}
        if not receivers <= self.receivers:
            self.past.clear()
            self.unfinished = None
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
        if scope == "workspace" and not self.workspace.offered:
            raise Problem(NO_WORKSPACE)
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
        sharer = portal
        try:
            await asyncio.wait({bound, opened}, return_when=asyncio.FIRST_COMPLETED)
            if opened.done():
                opened.result()
            self.keys = bound.result()
            if "stop" in self.keys:
                self.log("session", f"Stop at any time with {self.keys['stop']}."
                         + (f" Allow a shown action with {self.keys['allow']}." if "allow" in self.keys else "")
                         + (f" Turn the microphone on or off with {self.keys['talk']}." if "talk" in self.keys
                            and settings.roles["speech"] else "")
                         + (f" Type with {self.keys['type']}." if "type" in self.keys else ""))
            elif scope != "window" and not await self._confirm(
                    "No stop shortcut", "No key is set for stopping the agent. You can only stop it with the Stop "
                    "button or by ending the sharing.", "Continue anyway"):
                self._close_session()
                return False

            def shared(fd, node, properties):
                if opened.done():
                    os.close(fd)
                else:
                    opened.set_result((fd, node, properties))

            if scope == "workspace":
                self.state("sharing", "Opening the workspace.")
                try:
                    connection = await self.workspace.enter()
                except RuntimeError as error:
                    raise Problem(str(error)) from None
                self.room = sharer = Portal(fail, self.stop, connection=connection)
            portal.watch_lock(lambda: sharer.share(scope, shared))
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
        if scope != "window":
            if not size:
                self._close_session()
                raise Problem("The desktop did not say how large the shared screen is.")
            self.hands = Hands(lambda method, signature, *values:
                               sharer.send_input(node, method, signature, *values),
                               size, settings.glide, settings.letter_delay, symbol,
                               allowed=lambda: (settings.whole_screen or scope == "workspace") and settings.mode != "look",
                               notice=self._acting)
            self.eyes.on_resize = self.hands.resize
        self.log("session", "The agent can use mouse and keyboard in the workspace, and nowhere else. You can go on "
                            "working in your own windows." if scope == "workspace" else
                 "Sharing your whole screen. The agent can use mouse and keyboard." if self.hands else
                 "Sharing one window. The agent can only look, because keys and clicks could land in other windows.")
        if not self.floating and scope != "workspace":
            self.log("session", "Open the app from the application menu to get a small bar that stays on top instead "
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
        if scope == "workspace":
            new.append("workspace")
        unknown = [entry for entry in new if entry not in settings.disclosed]
        if scope != "screen" and not unknown:
            return True
        text = ("These receive pictures of what you share and your requests:\n" + "\n".join(lines))
        if scope == "screen":
            text = ("The agent can see and touch every window and notification on the screen you share. "
                    "Close private windows first, or share a second monitor.\n\n" + text)
        elif scope == "workspace":
            text = ("The workspace is a second desktop in a window, and the agent can only see and touch what is in it. "
                    "Programs there start fresh, without your accounts. But they run as you, so they can open your "
                    "files.\n\n" + text)
        if not await self._confirm("Share your whole screen?" if scope == "screen" else "Use the workspace?"
                                   if "workspace" in unknown else "Send pictures to a model?",
                                   text, "Share"):
            return False
        settings.disclosed += unknown
        self.store.save()
        return True

    async def consent(self, role, provider):
        """Asked before every request. True once the user knows that this server receives this kind of data."""
        kind = "voice" if role in VOICE_ROLES else "conversation" if role == "listener" else "screenshots"
        entry = f"{provider.address.origin} {kind}"
        if entry in self.store.settings.disclosed:
            return True
        where = f"{provider.name} ({provider.address.origin}, {provider.address.where})"
        self.notify_user("A question before sending", f"Send to {provider.name}?")
        if not await self._confirm(
                "Send your voice?" if kind == "voice" else "Send the conversation to a model?" if kind == "conversation" else
                "Send pictures to another model?",
                f"{where} turns your recordings into text. This app does not save them." if kind == "voice" else
                f"{where} reads what people say in the conference, and decides what to do." if kind == "conversation" else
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
        self.refresh()
        try:
            text = await self.waiting
        finally:
            self.waiting = None
            self.refresh()
        if self.current == "paused" and text:
            self.agent.tell(text)
        return text

    async def more(self, reached):
        if not self.meeting:  # there, what people say is not an answer
            self.log("say", f"This task has used {reached}. Should I go on?")
            self.state("asking", "Say or type yes or no, or press Continue. The limits are in the settings.")
            self.notify_user("Should I go on?", f"This task has used {reached}.")
            while (words := bare(text := await self._answer())) in PAUSE:
                pass
            if words in NO:
                return False
            if words and words not in YES and not goes_on(text, alone=True):
                self.agent.tell(text)  # more wishes also mean that it should go on
            return True
        self.state("asking", f"Limit reached: {reached}")
        self.notify_user("Limit reached", reached)
        return await self._confirm("Limit reached", f"This task has used {reached}. Continue with the same "
                                   "limits again? You can change them in the settings.", "Continue")

    def speaking(self):
        """The user talks to the agent. In a conference people talk to each other, and meeting.py decides what counts."""
        return not self.meeting and self._speaks()

    def _speaks(self):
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
        if self.scope == "workspace":  # its mouse and keyboard are not the user's
            return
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

    def unseen(self):
        """Whether this app's windows are left out of the shared picture, see tools/start.sh."""
        return self.floating or self.scope == "workspace"

    def has_focus(self):
        if self.scope == "workspace":
            return False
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
        try:
            self.recorder.listen(self._voice, self._words, self._mic_lost)
        except RuntimeError as error:
            self._mic_lost(str(error))
        self._show_state()

    def _shortcut(self, name, pressed):
        if not pressed:
            self.down.discard(name)
            return
        if name in self.down:
            return
        self.down.add(name)
        if name == "allow" and self.approval and not self.hands.busy:
            self.decide(True)
        elif name == "talk" and (self.mic.get_active() or self.meeting or self.store.settings.roles["speech"]):
            self.mic.set_active(not self.mic.get_active())
        elif name == "type":
            self._type_here()

    def _type_here(self):
        """Put the keyboard into the text field. What the agent types must not land there, so it pauses."""
        if self.hands and self.hands.busy and self.scope != "workspace":
            self.hands.interrupt(TYPING)
        if self.bar.get_visible():
            self.bar.type()
        else:
            self.present()
            self.entry.grab_focus()

    def _let_go(self):
        """Close the microphone and forget what it heard."""
        self.recorder.cancel()
        self.down.clear()
        self.heard.clear()

    def _mic_lost(self, message):
        self.log("problem", message, tell=True)
        self.mic.set_active(False)

    def _voice(self):
        """The user starts to talk. The agent's hands stop right now, and it waits for the words."""
        if self.meeting:
            return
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

    def _words(self, sound):
        if self.meeting:
            if sound:
                self.meeting.hear(sound)
        elif sound:
            self.log("timing", f"You finished talking. {(len(sound) - 44) / 2 / RATE:.2f} s of sound.")
            self.heard.append(sound)
            if not self.talking:
                self.talking = spawn(self._recognise())
        self._show_state()

    async def _recognise(self):
        """Turn recordings into text, one after the other, and use the text like typed one."""
        try:
            while self.heard:
                sound = self.heard.popleft()
                try:
                    text = (await self.client.transcribe(sound)).strip()
                except ModelError as error:
                    self.log("problem", str(error), tell=True)
                    if not error.retry:  # it would fail again after every sentence
                        self.mic.set_active(False)
                    continue
                if bare(text) in NOTHING:
                    self.log("timing", f"“{text}” was ignored, because it says nothing.")
                    continue
                if not text:
                    self.log("problem", "No speech was recognised.", tell=True)
                    continue
                opening = self.task if not self.agent else None
                while opening and self.task is opening and not self.agent:  # the desktop asks what to share
                    await asyncio.sleep(.1)
                self.entry.set_text(text)  # always shown
                # Step by step, or when nothing came of the task that was just starting, the user presses the button.
                same = not opening or self.agent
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
        if self.meeting and self.meeting.current:
            self.meeting.stop_job(self.meeting.current)
        task, self.task, self.agent = self.task, None, None
        if self.hands:
            self.hands.interrupt("Cleared by you.")
        if task:
            task.cancel()
        self.past, self.unfinished = deque(maxlen=3), None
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
        for task in (self.listening, self.task, self.talking):
            if task:
                task.cancel()
        self.task = self.agent = self.talking = self.listening = self.meeting = None
        self.recorder.margin, self.recorder.computer = VOICES[self.store.settings.voices], False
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
        room, self.room = self.room, None
        portal, self.portal = self.portal, None
        for one in (room, portal):
            if one:
                one.close()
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
        if self.workspace.open and not self.leaving:
            spawn(self._leave())
            return True
        self.stop("Closed")
        self.workspace.leave()
        self.client.close()
        self.get_application().quit()
        return False

    leaving = False  # the user agreed to close the workspace

    async def _leave(self):
        if await self._confirm("Close the workspace too?", "Programs in it end. Save your work there first.", "Close"):
            self.leaving = True
            self.close()

    # Settings and menu

    def open_settings(self, *_, page=None):
        from settings_ui import SettingsDialog
        SettingsDialog(self.store, self.client, self._settings_changed, page).present(self)

    def _settings_changed(self):
        settings = self.store.settings
        if self.scope == "screen" and not settings.whole_screen:
            self.stop("Whole-screen control was turned off")
        if not self.meeting:
            self.recorder.margin = VOICES[settings.voices]
        if self.recorder.live and not settings.roles["speech"] and not self.meeting:
            self._let_go()
            self.mic.set_active(False)
        if self.hands:
            self.hands.speed, self.hands.delay = settings.glide, settings.letter_delay / 1000
            if settings.mode == "look" and self.hands.busy:
                self.hands.interrupt("Look only was turned on.")
        if not settings.whole_screen:
            if self.scope_choice.get_selected() == 1:
                self.scope_choice.set_selected(0)
        elif not self.portal and settings.whole_screen != getattr(self, "_whole", False):
            self.scope_choice.set_selected(1)
        self._whole = settings.whole_screen
        self.refresh()

    def _scope_chosen(self, *_):
        if self.scope_choice.get_selected() == 2 and not self.workspace.offered:
            self.scope_choice.set_selected(0)
            dialog = Adw.AlertDialog(heading="No workspace", body=NO_WORKSPACE)
            dialog.add_response("ok", "Close")
            dialog.present(self)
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
        return "\n".join([f"Voice Speed {VERSION}, {datetime.now():%Y-%m-%d}. The second column is the seconds since the line above.",
                          "", *lines, ""])

    def _save_log(self, *_):
        self._save("Save log", "voice-speed-log.txt", self.log_text())

    def _save_talk(self, *_):
        meeting = self.conference.meeting
        self._save("Save conversation", "conversation.txt", meeting.text() if meeting else "")

    def _save(self, title, name, text):
        dialog = Gtk.FileDialog(title=title, initial_name=name)

        def chosen(_dialog, result):
            try:
                file = dialog.save_finish(result)
                file.replace_contents(text.encode(), None, False, Gio.FileCreateFlags.PRIVATE, None)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.log("problem", "The file could not be saved.")

        dialog.save(self, None, chosen)

    def _show_access(self, *_):
        dialog = Adw.AlertDialog(
            heading="About this app’s access",
            body=f"Version: {VERSION}\n{self.details}\n\nThe network reaches the providers you set up. Sound is for the microphone, "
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
