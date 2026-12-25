"""What the window and the small bar show of a conference: the people, the tasks and the conversation.

meeting.py decides everything.
"""

from time import monotonic

from gi.repository import Adw, GLib, Gtk, Pango

from store import COMMAND

RUNNING, OLD = "running", 3  # finished tasks that stay in the list
FACES, LATELY = 6, 6  # people that the bar has room for, and lines for which it offers to allow somebody
STEADY = .7  # seconds that a name has to stay before a click on Allow counts for it
MARKS = {"waiting": ("content-loading-symbolic", "Waiting"), "done": ("object-select-symbolic", "Done"),
         "failed": ("dialog-warning-symbolic", "Failed"), "stopped": ("media-playback-stop-symbolic", "Stopped")}


def _title(text):
    return Gtk.Label(label=text, xalign=0, css_classes=["caption-heading", "dim-label"], margin_top=10, margin_bottom=4)


def _flat(icon, tip, clicked):
    button = Gtk.Button(icon_name=icon, tooltip_text=tip, css_classes=["flat", "circular"], valign=Gtk.Align.CENTER)
    button.connect("clicked", lambda *_: clicked())
    return button


class Chip(Gtk.MenuButton):
    """One person. A click shows the name and whether they may give tasks."""

    def __init__(self, meeting, person):
        super().__init__(css_classes=["pill-chip"])
        self.meeting, self.person = meeting, person
        self.avatar = Adw.Avatar(size=22, text=person.name, show_initials=True)
        self.label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=16)
        self.mark = Gtk.Image(icon_name="object-select-symbolic", css_classes=["success"])
        face = Gtk.Box(spacing=6)
        for widget in (self.avatar, self.label, self.mark):
            face.append(widget)
        self.set_child(face)

        self.name = Adw.EntryRow(title="Name", show_apply_button=True, use_markup=False)
        self.name.connect("apply", lambda row: self.meeting.rename(self.person, row.get_text()))
        self.may = Adw.SwitchRow(title="May give tasks", use_markup=False)
        self.may.connect("notify::active", lambda row, _p: row.get_active() == self.person.may
                         or self.meeting.allow(self.person, row.get_active()))
        rows = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        rows.append(self.name)
        rows.append(self.may)
        note = Gtk.Label(label="If somebody appears twice, give both the same name.", xalign=0, wrap=True,
                         css_classes=["caption", "dim-label"], max_width_chars=30)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=280)
        box.append(rows)
        box.append(note)
        self.set_popover(Gtk.Popover(child=box))
        self.get_popover().connect("show", lambda *_: self.name.set_text(self.person.name))
        self.show_person()

    def show_person(self):
        person = self.person
        self.avatar.set_text(person.name)
        self.label.set_label(person.name)
        self.mark.set_visible(self.meeting.may(person))
        self.may.set_active(person.may)
        self.may.set_sensitive(self.meeting.settings.command == "chosen")
        self.set_tooltip_text(f"{person.name} {'may' if self.meeting.may(person) else 'may not'} give tasks")


class Face(Gtk.Button):
    """One person on the bar. A click allows or blocks them. The ring marks who was heard last."""

    def __init__(self, meeting, person):
        super().__init__(css_classes=["face", "flat", "circular"], focus_on_click=False)
        self.avatar = Adw.Avatar(size=28, text=person.name, show_initials=True)
        self.tick = Gtk.Image(icon_name="object-select-symbolic", pixel_size=9, css_classes=["tick"],
                              halign=Gtk.Align.END, valign=Gtk.Align.END)
        picture = Gtk.Overlay(child=self.avatar)
        picture.add_overlay(self.tick)
        self.set_child(picture)
        self.connect("clicked", lambda *_: meeting.allow(person, not person.may))
        self.meeting, self.person = meeting, person

    def show_person(self, last):
        may, chosen = self.meeting.may(self.person), self.meeting.settings.command == "chosen"
        self.avatar.set_text(self.person.name)
        self.tick.set_visible(may)
        for name, on in (("last", last), ("blocked", not may)):
            (self.add_css_class if on else self.remove_css_class)(name)
        self.set_sensitive(chosen)
        tip = f"{self.person.name} {'may' if may else 'may not'} give tasks."
        if chosen:
            tip += f" Click to {'block' if may else 'allow'}."
        self.set_tooltip_text(tip)
        self.update_property([Gtk.AccessibleProperty.LABEL], [tip])


class Faces(Gtk.Box):
    """A conference in two short lines, for the bar: the people, what comes next, and who asked in vain."""

    def __init__(self, more):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, visible=False, margin_start=4, margin_end=8, margin_top=4)
        self.meeting, self._faces, self._asks, self._since = None, {}, None, 0.0
        self.people = Gtk.Box(spacing=2, visible=False)
        self.others = Gtk.Button(css_classes=["flat", "circular", "caption"], tooltip_text="Show everybody in the full window",
                                 focus_on_click=False, visible=False)
        self.others.connect("clicked", lambda *_: more())
        self.next = Gtk.Label(xalign=0, hexpand=True, css_classes=["caption", "dim-label"], max_width_chars=1,
                              ellipsize=Pango.EllipsizeMode.END, margin_start=6)
        first = Gtk.Box(spacing=2, height_request=34)
        for widget in (self.people, self.others, self.next):
            first.append(widget)
        self.words = Gtk.Label(xalign=0, hexpand=True, max_width_chars=1, ellipsize=Pango.EllipsizeMode.END,
                               margin_start=6)
        self.allow = Gtk.Button(label="Allow", valign=Gtk.Align.CENTER, focus_on_click=False)
        self.allow.connect("clicked", self._allowed)
        self.asked = Gtk.Box(spacing=8, visible=False, margin_top=2, margin_bottom=4)
        self.asked.append(self.words)
        self.asked.append(self.allow)
        self.append(first)
        self.append(self.asked)

    def _allowed(self, *_):
        # Somebody else can ask in the very moment of the click.
        if self._asks and monotonic() - self._since >= STEADY:
            self.meeting.allow(self._asks.who, True)

    def show_meeting(self, meeting):
        if meeting is not self.meeting:
            for face in self._faces.values():
                self.people.remove(face)
            self.meeting, self._faces, self._asks = meeting, {}, None
        self.set_visible(meeting is not None)
        if meeting is None:
            return
        known = meeting.people.known
        shown = known[:FACES]
        for person in [p for p in self._faces if p not in shown]:
            self.people.remove(self._faces.pop(person))
        last = next((line.who for line in reversed(meeting.lines) if line.who is not meeting.you), None)
        for person in shown:
            if person not in self._faces:
                self._faces[person] = Face(meeting, person)
                self.people.append(self._faces[person])
            self._faces[person].show_person(person is last)
        self.people.set_visible(bool(shown))
        self.others.set_visible(len(known) > FACES)
        self.others.set_label(f"+{len(known) - FACES}")

        waiting = meeting.waiting
        self.next.set_label(
            f"Next: {waiting[0].goal}" + (f" · {len(waiting) - 1} more" if len(waiting) > 1 else "") if waiting else
            "This speech model cannot tell people apart." if not meeting.settings.roles["speakers"] else
            "People appear here after they have talked for a few seconds." if not known else
            "Click a person to let them give tasks." if not any(map(meeting.may, known)) else "Nothing else to do.")
        self.next.set_tooltip_text("\n".join(job.goal for job in waiting) or None)
        before = self._asks and self._asks.who
        self._asks = next((line for line in reversed(meeting.lines[-LATELY:]) if line.who and meeting.refused(line)), None)
        if self._asks and self._asks.who is not before:
            self._since = monotonic()
        self.asked.set_visible(self._asks is not None)
        if self._asks:
            self.words.set_label(f"{self._asks.who.name}: “{self._asks.text}”")
            self.words.set_tooltip_text(self._asks.text)
            self.allow.set_tooltip_text(f"Let {self._asks.who.name} give tasks, starting with this one")


class Conference(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window, self.meeting = window, None
        self._chips, self._rows, self._waiting = {}, {}, False

        self.empty = Adw.StatusPage(vexpand=True, css_classes=["compact"], title="Conference assistant",
                                    icon_name="system-users-symbolic")
        self.begin = Gtk.Button(label="Start conference", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        self.begin.connect("clicked", lambda *_: window.start_meeting())
        self.empty.set_child(self.begin)

        self.command = Adw.ToggleGroup(css_classes=["flat"], valign=Gtk.Align.CENTER)
        for name, label in zip(COMMAND, ("Chosen people", "Everyone")):
            self.command.add(Adw.Toggle(name=name, label=label))
        self.command.connect("notify::active-name", self._command_chosen)
        asks = Gtk.Box(spacing=8)
        asks.append(Gtk.Label(label="May give tasks", xalign=0, hexpand=True))
        asks.append(self.command)

        self.people = Adw.WrapBox(child_spacing=6, line_spacing=6)
        self.nobody = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
        self.tasks = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        self.idle = Gtk.Label(label="Nothing to do yet.", xalign=0, css_classes=["caption", "dim-label"])
        self.lines = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["background"])
        self.scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.lines)
        place = self.scroller.get_vadjustment()
        self._following = True
        place.connect("changed", lambda _: GLib.idle_add(self._newest, priority=GLib.PRIORITY_HIGH_IDLE))
        place.connect("value-changed", lambda p: setattr(
            self, "_following", p.get_value() + p.get_page_size() >= p.get_upper() - 20))
        self.live = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=16, margin_end=16, vexpand=True)
        for widget in (asks, _title("People"), self.people, self.nobody, _title("Tasks"), self.tasks, self.idle,
                       _title("Conversation"), self.scroller):
            self.live.append(widget)
        self.append(self.empty)
        self.append(self.live)
        self.refresh()

    def show_meeting(self, meeting):
        """Another conference, or None to clear the view."""
        self.meeting = meeting
        self._chips.clear()
        self._rows.clear()
        self.people.remove_all()
        self.lines.remove_all()
        self._following = True
        self.refresh()

    def changed(self):
        """Several changes at once are drawn once."""
        if not self._waiting:
            self._waiting = True
            GLib.idle_add(self._draw)

    def _draw(self):
        self._waiting = False
        self.refresh()
        self.window.bar.show_meeting(self.window.meeting)
        return False

    def refresh(self):
        meeting, settings = self.meeting, self.window.store.settings
        self.empty.set_visible(meeting is None)
        self.live.set_visible(meeting is not None)
        self.command.set_active_name(settings.command)
        roles = settings.roles
        problem = self.window.meeting_problem()
        self.empty.set_description(problem or (
            "Leave the microphone on in a meeting. The assistant follows the conversation and does what people ask for on "
            "the screen, one task after the other. They can change, stop or add tasks while it works."))
        ready = not problem and self.window.access and not self.window.task
        self.begin.set_label("Open settings" if problem else "Start conference")
        self.begin.set_sensitive(bool(problem or ready))
        if meeting is None:
            return
        self._show_people(meeting, roles)
        self._show_tasks(meeting)
        self._show_lines(meeting)

    def _show_people(self, meeting, roles):
        for person in [p for p in self._chips if p not in meeting.people.known]:
            self.people.remove(self._chips.pop(person))
        for person in meeting.people.known:
            if person not in self._chips:
                self._chips[person] = Chip(meeting, person)
                self.people.append(self._chips[person])
            self._chips[person].show_person()
        nobody = not any(meeting.may(person) for person in meeting.people.known)
        self.nobody.set_visible(nobody or not meeting.people.known)
        self.nobody.set_label(
            "This speech model cannot tell people apart." if not roles["speakers"] else
            "People appear here after they have talked for a few seconds." if not meeting.people.known else
            "Nobody may give tasks yet, except you by typing. Click a person to allow it.")

    def _show_tasks(self, meeting):
        self.tasks.remove_all()
        over = [job for job in meeting.jobs if job.state not in ("waiting", "running")][-OLD:]
        now = [meeting.current] if meeting.current else []
        shown = [*over, *now, *meeting.waiting]
        for job in shown:
            who = ", ".join(dict.fromkeys(line.who.name for line in job.lines if line.who))
            state = "Working on it" if job.state == RUNNING else MARKS[job.state][1]
            row = Adw.ActionRow(title=job.goal, title_lines=2, subtitle_lines=2, use_markup=False,
                                subtitle=" · ".join(filter(None, (state, who, job.result))))
            row.add_prefix(Adw.Spinner() if job.state == RUNNING else Gtk.Image(icon_name=MARKS[job.state][0]))
            if job.state in ("waiting", RUNNING):
                row.add_suffix(_flat("window-close-symbolic", "Stop this task" if job.state == RUNNING else "Remove",
                                     lambda j=job: meeting.stop_job(j)))
            else:
                row.add_css_class("dim-label")
            self.tasks.append(row)
        self.tasks.set_visible(bool(shown))
        self.idle.set_visible(not shown)

    def _show_lines(self, meeting):
        for line in meeting.lines:
            if line.number not in self._rows:
                head = Gtk.Label(xalign=0, css_classes=["caption-heading", "accent"])
                allow = Gtk.Button(css_classes=["flat", "accent"], halign=Gtk.Align.START)
                allow.connect("clicked", lambda _b, l=line: l.who and meeting.allow(l.who, True))
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=4, margin_bottom=4)
                box.append(head)
                box.append(Gtk.Label(label=line.text, xalign=0, wrap=True, wrap_mode=2, selectable=True, can_focus=False))
                box.append(allow)
                self.lines.append(Gtk.ListBoxRow(child=box, activatable=False, focusable=False))
                self._rows[line.number] = head, allow
            head, allow = self._rows[line.number]
            head.set_label(f"{line.who.name if line.who else 'Somebody'}  {line.when}")
            allow.set_visible(meeting.refused(line) and line.who is not None)
            allow.set_label(f"Let {line.who.name} give tasks" if line.who else "")

    def _newest(self):
        place = self.scroller.get_vadjustment()
        if self._following:
            place.set_value(place.get_upper())
        return False

    def _command_chosen(self, group, _param):
        settings, name = self.window.store.settings, group.get_active_name()
        if name and name != settings.command:
            settings.command = name
            self.window.store.save()
            self.changed()


class RulesButton(Gtk.MenuButton):
    """Turns the user's sets of instructions on and off."""

    def __init__(self, window):
        super().__init__(tooltip_text="Instructions that the agent follows")
        self.window = window
        self.rows = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        self.none = Gtk.Label(label="Write down once what the agent should always know or do, and turn it on when you "
                                    "need it.", wrap=True, xalign=0, max_width_chars=34)
        edit = Gtk.Button(label="Edit instructions…")
        edit.connect("clicked", lambda *_: (self.popdown(), window.open_settings(page="instructions")))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, width_request=300)
        for widget in (self.none, self.rows, edit):
            box.append(widget)
        self.set_popover(Gtk.Popover(child=box))
        self.get_popover().connect("show", lambda *_: self._fill())
        self.refresh()

    def refresh(self):
        on = sum(1 for rules in self.window.store.settings.rules if rules.on)
        self.set_label(f"Instructions: {on}" if on else "Instructions")

    def _fill(self):
        rules = self.window.store.settings.rules
        self.rows.remove_all()
        self.rows.set_visible(bool(rules))
        self.none.set_visible(not rules)
        for entry in rules:
            row = Adw.SwitchRow(title=entry.name, active=entry.on, use_markup=False,
                                subtitle="Only in the workspace" if entry.where == "workspace" else "")
            row.connect("notify::active", self._switched, entry)
            self.rows.append(row)

    def _switched(self, row, _param, entry):
        entry.on = row.get_active()
        self.window.store.save()
        self.refresh()
