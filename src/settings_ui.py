"""Settings dialog for providers, role models and control limits."""

import asyncio

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GObject, Gtk, Pango

import address
import reasoning
from store import Choice, LIMITS, Provider, ROLES, Rules, VOICE_ROLES, WHERE
import tasks

ROLE_INFO = {
    "actor": ("Main model", "Sees your screen and decides each step. Required.", True),
    "planner": ("Planner", "Optional. Helps when the main model gets stuck.", True),
    "judge": ("Judge", "Optional but recommended. Checks progress, risk and whether the task is done.", True),
    "speech": ("Speech", "Optional. Turns your voice into text. Always separate from the main model.", False),
    "listener": ("Conference listener", "Optional. Reads what people say in a conference and decides what to do. A fast, "
                 "cheap model without pictures is best. The main model does it if you choose none.", False),
    "speakers": ("Conference speech", "For conferences. Turns speech into text and tells people apart.", False),
}

PROVIDER_PRESETS = (
    ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", True,
     "Cloud models. Address: https://openrouter.ai/api/v1. API key needed."),
    ("lmstudio", "LM Studio", "http://localhost:1234/v1", False,
     "Local models on this computer. Address: http://localhost:1234/v1. No key needed."),
    ("custom", "Custom OpenAI-compatible address", "", False,
     "Any server that speaks the OpenAI-compatible API."),
)

APPROVAL_MODES = (
    ("yolo", "YOLO",
     "Only asks before things like sending, buying, deleting, installing, signing in or running commands. The judge "
     "silently checks unclear steps. Without a judge, you are asked about those too."),
    ("supervised", "Semi-safe",
     "Ordinary actions run; sending, deleting, shortcuts and commands always ask."),
    ("step", "Ask before every action",
     "Every click, key press and typed text waits for your approval. Suggested for your first session."),
    ("look", "Look only",
     "The model can answer and describe what it sees. No input is possible."),
)

HELP_CHOICES = (("asked", "When somebody asks it"), ("useful", "Also when it can help"))

LISTEN_TO = (("all", "Everyone"), ("near", "Mainly me"), ("nearest", "Only me"))


def provider_subtitle(provider, has_key):
    """Short subtitle for a provider row without ever revealing the key."""
    if has_key is True:
        key_state = "Key saved"
    elif has_key is False:
        key_state = "No key"
    else:
        key_state = "Checking key…"
    return f"{provider.url} · {key_state}"


def provider_removal_text(settings, provider):
    """Return (heading, body) warning which jobs will lose their model."""
    affected = [
        ROLE_INFO[role][0]
        for role in ROLES
        if any(choice.provider == provider.id for choice in settings.roles[role])
    ]
    heading = f"Remove {provider.name}?"
    if len(affected) == 1:
        jobs = f"This job will lose its model: {affected[0]}."
    elif affected:
        jobs = f"These jobs will lose their model: {', '.join(affected)}."
    else:
        jobs = "No job currently uses this provider."
    return heading, f"This removes {provider.name} and any saved key. {jobs}"


def choice_subtitle(index, provider, choice, role):
    """Subtitle showing preferred/backup order, provider name, location and reasoning level."""
    rank = "Preferred" if index == 0 else f"Backup {index}"
    parts = [rank, f"{provider.name} ({provider.address.where})"]
    level = reasoning.summary(choice.reasoning, provider.openrouter)
    if level and role not in VOICE_ROLES:
        parts.append(level)
    return " · ".join(parts)


def needs_remote_backup_switch(settings, role):
    """True when the preferred model runs on this computer and a backup does not."""
    choices = settings.roles.get(role, [])
    if len(choices) < 2:
        return False
    providers = {provider.id: provider for provider in settings.providers}
    first = providers.get(choices[0].provider)
    if not first or first.address.where != address.HERE:
        return False
    return any(
        providers[choice.provider].address.where != address.HERE
        for choice in choices[1:]
        if choice.provider in providers
    )


def order_models(models, role):
    """Put image-capable models first for visual roles, keeping a stable readable order."""
    visual = ROLE_INFO[role][2]

    def key(model):
        name = (model.name or model.id).casefold()
        model_id = model.id.casefold()
        if not visual:
            return (0, name, model_id)
        rank = 0 if model.images is True else 1 if model.images is None else 2
        return (rank, name, model_id)

    return sorted(models, key=key)


def model_image_badge(model, role):
    """Return (label, unsupported) describing image capability for a role."""
    if not ROLE_INFO[role][2]:
        return "", False
    if model.images is True:
        return "Supports images", False
    if model.images is False:
        return "No image support", True
    return "Image support unknown", False


def model_matches(model, query, role, hide_no_images=False):
    """Filter predicate for the model search list."""
    if hide_no_images and ROLE_INFO[role][2] and model.images is False:
        return False
    tokens = query.strip().casefold().split()
    if not tokens:
        return True
    haystack = f"{model.id} {model.name or ''}".casefold()
    return all(token in haystack for token in tokens)


def validate_provider_form(name, url, key, *, editing=None, has_saved_key=False,
                           key_required=False, local_http_confirmed=False):
    """Validate provider fields and report warnings needed before saving."""
    clean_name = name.strip()
    clean_url = url.strip()
    clean_key = key.strip()
    parsed = None
    error = None

    if clean_url:
        try:
            parsed = address.parse(clean_url)
        except ValueError as exc:
            error = str(exc)

    origin_changed = bool(editing and parsed and parsed.origin != editing.address.origin)
    needs_warning = bool(parsed and parsed.needs_warning)
    effective_key = bool(clean_key) or (bool(has_saved_key) and not origin_changed)

    if not error and not clean_name:
        error = "Enter a name for this provider."
    elif not error and not parsed:
        error = "Enter a server address."
    elif not error and key_required and not effective_key:
        error = "Enter an API key for this provider."

    can_save = bool(not error and parsed and (not needs_warning or local_http_confirmed))
    return {
        "name": clean_name,
        "address": parsed,
        "key": clean_key,
        "error": error,
        "origin_changed": origin_changed,
        "needs_warning": needs_warning,
        "can_save": can_save,
    }


def check_status(ok):
    """Return (text, icon_name, css_class) so test results never rely on colour alone."""
    if ok is True:
        return "Pass", "object-select-symbolic", "success"
    if ok is False:
        return "Fail", "dialog-error-symbolic", "error"
    return "Unknown", "dialog-question-symbolic", "dim-label"


def test_notice_text(role, provider):
    """Plain-language notice shown before running a provider test."""
    where = provider.address.where
    if role == "listener":
        return f"Testing sends one short sentence to {provider.name} ({where})."
    if role in VOICE_ROLES:
        return (f"Testing sends a short built-in test sound to {provider.name} ({where}). "
                "No screenshots or microphone audio are sent, and audio is never saved.")
    return (f"Testing sends a small built-in test picture to {provider.name} ({where}). "
            "No screenshots from your screen are sent.")


def test_summary_text(checks, failed_error=False):
    """Short plain-language summary after a test run finishes."""
    if failed_error:
        return "The test stopped because of an error."
    if not checks:
        return "No checks were reported."
    fails = sum(1 for check in checks if check.ok is False)
    unknowns = sum(1 for check in checks if check.ok is None)
    if fails:
        noun = "check" if fails == 1 else "checks"
        return f"{fails} {noun} failed."
    if unknowns:
        noun = "check" if unknowns == 1 else "checks"
        return f"Finished with {unknowns} unknown {noun}."
    return f"All {len(checks)} checks passed."


def move_choice_up(settings, role, index):
    """Move a backup model up one position. Returns True if the order changed."""
    choices = settings.roles[role]
    if not (0 < index < len(choices)):
        return False
    choices[index - 1], choices[index] = choices[index], choices[index - 1]
    return True


def clamp_limit(field, value):
    """Clamp a control limit to store.LIMITS and preserve int/float type."""
    low, high = LIMITS[field]
    clamped = max(low, min(high, value))
    if isinstance(low, int) and isinstance(high, int):
        return int(round(clamped))
    return round(float(clamped), 2)


def error_message(error):
    """Return a safe user-facing message for ModelError; hide unexpected internals."""
    if type(error).__name__ == "ModelError":
        return str(error) or "The server returned an error."
    try:
        import models
        if isinstance(error, models.ModelError):
            return str(error) or "The server returned an error."
    except ImportError:
        pass
    return "Could not reach the provider."


def _label_widget(widget, label):
    """Set an accessible name for screen readers."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return widget


class _TaskScope:
    """Tracks async tasks owned by a dialog or subpage and cancels them on close."""

    def __init__(self):
        self.alive = True
        self._tasks = set()

    def spawn(self, coroutine):
        if not self.alive:
            coroutine.close()
            return None
        task = tasks.spawn(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def close(self):
        if not self.alive:
            return
        self.alive = False
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()


class _ReasoningRow(Adw.PreferencesRow):
    """A slider with only the levels that the chosen model accepts."""

    def __init__(self, level="lowest"):
        super().__init__(title="Reasoning", activatable=False, focusable=False)
        self._wanted = level  # kept while another model is picked
        self._levels = ()
        self._value = Gtk.Label(xalign=1)
        self._note = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
        self._scale = Gtk.Scale(
            adjustment=Gtk.Adjustment(step_increment=1, page_increment=1),
            draw_value=False,
            round_digits=0,
        )
        _label_widget(self._scale, "Reasoning")
        self._scale.connect("value-changed", self._on_moved)

        top = Gtk.Box(spacing=12)
        top.append(Gtk.Label(label="Reasoning", xalign=0, hexpand=True))
        top.append(self._value)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
            margin_start=12,
            margin_end=12,
            margin_top=8,
            margin_bottom=8,
        )
        for widget in (top, self._scale, self._note):
            box.append(widget)
        self.set_child(box)

    @property
    def level(self):
        """The level to save for the model whose levels are shown."""
        return self._levels[self._position()] if self._levels else "default"

    def offer(self, levels):
        """Show the levels of another model and move to the closest one."""
        if len(levels) < 2:
            self._wanted = "lowest"
        if levels != self._levels:
            wanted, self._levels = self._wanted, levels
            self._scale.clear_marks()
            self._scale.set_range(0, max(1, len(levels) - 1))
            for position in range(len(levels) if len(levels) > 1 else 0):
                self._scale.add_mark(position, Gtk.PositionType.BOTTOM, None)
            self._scale.set_value(reasoning.nearest(levels, wanted))
            self._wanted = wanted  # moving the slider from here is not the user's choice
        self._scale.set_sensitive(len(levels) > 1)
        self._show()

    def _position(self):
        return min(round(self._scale.get_value()), len(self._levels) - 1)

    def _on_moved(self, _scale):
        if self._levels:
            self._wanted = self.level if self._position() else "lowest"
        self._show()

    def _show(self):
        if not self._levels:
            text, note = "Not available", "This model does not reason before it answers."
        elif len(self._levels) == 1:
            text, note = "Always on", "This model decides for itself how much it reasons."
        else:
            text, note = reasoning.LABELS[self.level], "More is slower and costs more."
            if self._levels[0] not in ("none", "default", "lowest"):
                note = "This model cannot switch reasoning off. " + note
        self._value.set_label(text)
        self._note.set_label(note)
        self._scale.update_property([Gtk.AccessibleProperty.VALUE_TEXT], [text])


class _ModelItem(GObject.Object):
    """ListView item wrapping a ModelInfo without touching GTK off the main thread."""

    def __init__(self, info, role):
        super().__init__()
        self.info = info
        self.model_id = info.id
        self.display_name = info.name or info.id
        self.images = info.images
        self.badge, self.unsupported = model_image_badge(info, role)


class SettingsDialog(Adw.PreferencesDialog):
    """Settings window with Models and Control pages. Saves immediately on change."""

    def __init__(self, store, client, changed, page=None):
        super().__init__(title="Settings", content_width=640, content_height=720)
        self.store = store
        self.client = client
        self._changed = changed
        self._scope = _TaskScope()
        self._subpage_scopes = []
        self._key_states = {}  # provider.id -> bool | None
        self._provider_rows = []
        self._role_groups = {}
        self._role_rows = {role: [] for role in ROLES}
        self._role_add_buttons = {}
        self._whole_screen_guard = False
        self._control_guard = False

        self.set_search_enabled(False)
        self.connect("closed", self._on_closed)

        self._models_page = self._build_models_page()
        self._control_page = self._build_control_page()
        self.add(self._models_page)
        self.add(self._control_page)
        self.add(self._build_instructions_page())
        self.add(self._build_conference_page())
        if page:
            self.set_visible_page_name(page)

        self.refresh_models_page()
        if getattr(self.store, "problem", None):
            self.add_toast(Adw.Toast(title=self.store.problem))

    def _on_closed(self, *_):
        self._scope.close()
        for scope in list(self._subpage_scopes):
            scope.close()
        self._subpage_scopes.clear()

    def _register_subpage(self, page, scope):
        self._subpage_scopes.append(scope)

        def hidden(*_):
            scope.close()
            if scope in self._subpage_scopes:
                self._subpage_scopes.remove(scope)

        page.connect("hidden", hidden)
        return page

    def _commit(self):
        self.store.save()
        self._changed()

    def _make_header_button(self, label, icon_name, accessible_label, callback):
        content = Adw.ButtonContent(label=label, icon_name=icon_name)
        button = Gtk.Button(child=content, css_classes=["flat"])
        _label_widget(button, accessible_label)
        button.connect("clicked", callback)
        return button

    # ── Page 1: Models ──────────────────────────────────────────────────────

    def _build_models_page(self):
        page = Adw.PreferencesPage(
            name="models",
            title="Models",
            icon_name="network-server-symbolic",
        )

        self._vault_warning_group = Adw.PreferencesGroup()
        self._vault_warning_row = Adw.ActionRow(
            title="Secret storage unavailable",
            subtitle="Saved keys will stay in memory until you close the app.",
            use_markup=False,
        )
        warn_icon = Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"])
        self._vault_warning_row.add_prefix(warn_icon)
        self._vault_warning_group.add(self._vault_warning_row)
        self._vault_warning_group.set_visible(False)
        page.add(self._vault_warning_group)

        self._providers_group = Adw.PreferencesGroup(
            title="Providers",
            description="Servers that run your models.",
        )
        self._add_provider_btn = self._make_header_button(
            "Add provider", "list-add-symbolic", "Add provider",
            lambda *_: self._open_add_provider_choices(),
        )
        self._providers_group.set_header_suffix(self._add_provider_btn)
        page.add(self._providers_group)

        for role in ROLES:
            title, description, _ = ROLE_INFO[role]
            group = Adw.PreferencesGroup(title=title, description=description)
            add_btn = self._make_header_button(
                "Add model", "list-add-symbolic", f"Add model for {title}",
                lambda *_, r=role: self._open_add_model(r),
            )
            group.set_header_suffix(add_btn)
            self._role_groups[role] = group
            self._role_add_buttons[role] = add_btn
            page.add(group)

        return page

    def refresh_models_page(self):
        """Rebuild Providers and job groups from store.settings."""
        if not self._scope.alive:
            return
        self._vault_warning_group.set_visible(not self.store.vault.saved)
        self._rebuild_providers_group()
        for role in ROLES:
            self._rebuild_role_group(role)
        self._refresh_provider_key_states()

    def _rebuild_providers_group(self):
        for row in self._provider_rows:
            self._providers_group.remove(row)
        self._provider_rows.clear()

        providers = self.store.settings.providers
        self._add_provider_btn.set_visible(bool(providers))

        if not providers:
            empty_row = Adw.PreferencesRow(activatable=False, selectable=False)
            box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=8,
                halign=Gtk.Align.CENTER,
                margin_top=24,
                margin_bottom=24,
                margin_start=20,
                margin_end=20,
            )
            icon = Gtk.Image(
                icon_name="network-server-symbolic",
                pixel_size=48,
                css_classes=["dim-label"],
            )
            title = Gtk.Label(
                label="Add a provider to get started",
                wrap=True,
                justify=Gtk.Justification.CENTER,
                css_classes=["title-2"],
            )
            desc = Gtk.Label(
                label="Choose OpenRouter, LM Studio, or another OpenAI-compatible server, "
                      "then pick your main model.",
                wrap=True,
                justify=Gtk.Justification.CENTER,
                max_width_chars=44,
                css_classes=["dim-label"],
            )
            cta = Gtk.Button(
                label="Add provider",
                halign=Gtk.Align.CENTER,
                margin_top=8,
                css_classes=["suggested-action", "pill"],
            )
            _label_widget(cta, "Add provider")
            cta.connect("clicked", lambda *_: self._open_add_provider_choices())
            box.append(icon)
            box.append(title)
            box.append(desc)
            box.append(cta)
            empty_row.set_child(box)
            self._providers_group.add(empty_row)
            self._provider_rows.append(empty_row)
            return

        for provider in providers:
            cached = self._initial_key_state(provider)
            row = Adw.ActionRow(
                title=provider.name,
                subtitle=provider_subtitle(provider, cached),
                use_markup=False,
            )
            row._provider_id = provider.id

            buttons = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            edit_btn = Gtk.Button(
                icon_name="document-edit-symbolic",
                tooltip_text=f"Edit {provider.name}",
                css_classes=["flat"],
            )
            _label_widget(edit_btn, f"Edit {provider.name}")
            edit_btn.connect("clicked", lambda *_, p=provider: self._open_provider_form(editing=p))

            remove_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                tooltip_text=f"Remove {provider.name}",
                css_classes=["flat"],
            )
            _label_widget(remove_btn, f"Remove {provider.name}")
            remove_btn.connect("clicked", lambda *_, p=provider: self._confirm_remove_provider(p))

            buttons.append(edit_btn)
            buttons.append(remove_btn)
            row.add_suffix(buttons)
            self._providers_group.add(row)
            self._provider_rows.append(row)

    def _initial_key_state(self, provider):
        if (provider.id, provider.address.origin) in self.store.vault.memory:
            return True
        return self._key_states.get(provider.id)

    def _refresh_provider_key_states(self):
        providers = list(self.store.settings.providers)
        if not providers:
            return

        async def load():
            for provider in providers:
                try:
                    has_key = bool(await self.store.key(provider))
                except asyncio.CancelledError:
                    return
                if not self._scope.alive:
                    return
                self._key_states[provider.id] = has_key
                for row in self._provider_rows:
                    if getattr(row, "_provider_id", None) == provider.id:
                        row.set_subtitle(provider_subtitle(provider, has_key))

        self._scope.spawn(load())

    def _rebuild_role_group(self, role):
        group = self._role_groups[role]
        for row in self._role_rows[role]:
            group.remove(row)
        self._role_rows[role].clear()

        has_providers = bool(self.store.settings.providers)
        self._role_add_buttons[role].set_sensitive(has_providers)
        self._role_add_buttons[role].set_tooltip_text(
            None if has_providers else "Add a provider first"
        )

        choices = self.store.settings.roles[role]
        role_title = ROLE_INFO[role][0]

        if not choices:
            if not has_providers:
                title = "Add a provider first"
                subtitle = "Once a provider is added, you can pick a model here."
            elif role == "actor":
                title = "No main model chosen yet"
                subtitle = "Choose a model before starting a session."
            else:
                title = "Not set"
                subtitle = "Optional."
            empty = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
            if has_providers:
                empty.set_activatable(True)
                empty.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
                empty.connect("activated", lambda *_, r=role: self._open_add_model(r))
            group.add(empty)
            self._role_rows[role].append(empty)
            return

        for index, choice in enumerate(choices):
            provider = self.store.provider(choice.provider)
            row = Adw.ActionRow(
                title=choice.model,
                subtitle=choice_subtitle(index, provider, choice, role),
                use_markup=False,
            )

            actions = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            edit_btn = Gtk.Button(
                icon_name="document-edit-symbolic",
                tooltip_text=f"Change {choice.model}",
                css_classes=["flat"],
            )
            _label_widget(edit_btn, f"Change {choice.model} in {role_title}")
            edit_btn.connect("clicked", lambda *_, r=role, c=choice: self._open_add_model(r, editing=c))
            actions.append(edit_btn)

            if index > 0:
                up_btn = Gtk.Button(
                    icon_name="go-up-symbolic",
                    tooltip_text=f"Move {choice.model} up",
                    css_classes=["flat"],
                )
                _label_widget(up_btn, f"Move {choice.model} up in {role_title}")
                up_btn.connect("clicked", lambda *_, r=role, i=index: self._move_model_up(r, i))
                actions.append(up_btn)

            test_btn = Gtk.Button(label="Test", css_classes=["flat"])
            _label_widget(test_btn, f"Test {choice.model} for {role_title}")
            test_btn.connect("clicked", lambda *_, r=role, c=choice: self._open_test_model(r, c))
            actions.append(test_btn)

            del_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                tooltip_text=f"Remove {choice.model}",
                css_classes=["flat"],
            )
            _label_widget(del_btn, f"Remove {choice.model} from {role_title}")
            del_btn.connect("clicked", lambda *_, r=role, i=index: self._remove_model(r, i))
            actions.append(del_btn)

            row.add_suffix(actions)
            group.add(row)
            self._role_rows[role].append(row)

        if needs_remote_backup_switch(self.store.settings, role):
            switch = Adw.SwitchRow(
                title="Let backups use the internet",
                subtitle="Allow fallback to a model off this computer if the preferred model fails.",
                active=self.store.settings.remote_backup[role],
                use_markup=False,
            )
            _label_widget(switch, f"Let backups use the internet for {role_title}")
            switch.connect("notify::active", lambda sw, _p, r=role: self._on_remote_backup(r, sw))
            group.add(switch)
            self._role_rows[role].append(switch)

    def _move_model_up(self, role, index):
        if move_choice_up(self.store.settings, role, index):
            self._commit()
            self.refresh_models_page()

    def _remove_model(self, role, index):
        choices = self.store.settings.roles[role]
        if 0 <= index < len(choices):
            choices.pop(index)
            self._commit()
            self.refresh_models_page()

    def _on_remote_backup(self, role, switch):
        active = switch.get_active()
        if self.store.settings.remote_backup[role] != active:
            self.store.settings.remote_backup[role] = active
            self._commit()

    # ── Add / Edit / Remove provider ────────────────────────────────────────

    def _confirm_remove_provider(self, provider):
        heading, body = provider_removal_text(self.store.settings, provider)
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dlg, response):
            if response != "remove":
                return

            async def do_remove():
                try:
                    await self.store.remove_provider(provider)
                except asyncio.CancelledError:
                    return
                if not self._scope.alive:
                    return
                self._key_states.pop(provider.id, None)
                self._changed()
                self.refresh_models_page()
                self.add_toast(Adw.Toast(title=f"Removed {provider.name}"))

            self._scope.spawn(do_remove())

        dialog.connect("response", on_response)
        dialog.present(self)

    def _open_add_provider_choices(self):
        scope = _TaskScope()
        page = Adw.NavigationPage(title="Add provider", tag="add-provider-choice")
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        pref = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(
            title="Choose a provider",
            description="Pick a server to connect. You can edit its details on the next screen.",
        )
        for _key, title, url, key_required, subtitle in PROVIDER_PRESETS:
            row = Adw.ActionRow(
                title=title,
                subtitle=subtitle,
                activatable=True,
                use_markup=False,
            )
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
            row.connect(
                "activated",
                lambda *_, t=title, u=url, kr=key_required: self._open_provider_form(
                    preset_name="" if t.startswith("Custom") else t,
                    preset_url=u,
                    key_required=kr,
                    pop_depth=2,
                ),
            )
            group.add(row)

        pref.add(group)
        toolbar.set_content(pref)
        page.set_child(toolbar)
        self._register_subpage(page, scope)
        self.push_subpage(page)
        return page

    def _open_provider_form(self, *, editing=None, preset_name="", preset_url="",
                            key_required=False, pop_depth=1):
        scope = _TaskScope()
        title = f"Edit {editing.name}" if editing else "Provider details"
        page = Adw.NavigationPage(title=title, tag="provider-form")
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save", css_classes=["suggested-action"], sensitive=False)
        _label_widget(save_btn, "Save provider")
        header.pack_end(save_btn)
        toolbar.add_top_bar(header)

        pref = Adw.PreferencesPage()
        form_group = Adw.PreferencesGroup(
            title="Connection",
            description="Only addresses you add here are ever contacted.",
        )

        name_row = Adw.EntryRow(title="Name", use_markup=False)
        name_row.set_text(editing.name if editing else preset_name)
        _label_widget(name_row, "Provider name")

        url_row = Adw.EntryRow(title="Address", use_markup=False)
        url_row.set_text(editing.url if editing else preset_url)
        _label_widget(url_row, "Provider address")

        key_title = "API key (required)" if key_required else "API key (optional)"
        key_row = Adw.PasswordEntryRow(title=key_title, use_markup=False)
        _label_widget(key_row, "API key")

        form_group.add(name_row)
        form_group.add(url_row)
        form_group.add(key_row)

        # Saved-key status row (never displays the key itself)
        saved_key_row = Adw.ActionRow(
            title="Key saved",
            subtitle="Leave the API key field empty to keep it.",
            use_markup=False,
        )
        saved_key_row.add_prefix(Gtk.Image(icon_name="dialog-password-symbolic"))
        remove_key_btn = Gtk.Button(
            label="Remove key",
            valign=Gtk.Align.CENTER,
            css_classes=["flat", "destructive-action"],
        )
        _label_widget(remove_key_btn, "Remove saved key")
        saved_key_row.add_suffix(remove_key_btn)
        saved_key_row.set_visible(False)
        form_group.add(saved_key_row)

        # Inline error & notices
        error_row = Adw.ActionRow(title="", use_markup=False)
        error_row.add_prefix(Gtk.Image(icon_name="dialog-error-symbolic", css_classes=["error"]))
        error_row.set_visible(False)
        form_group.add(error_row)

        origin_row = Adw.ActionRow(
            title="Saved key will be cleared",
            subtitle="Changing the server address removes the saved key. Enter a key again if needed.",
            use_markup=False,
        )
        origin_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
        origin_row.set_visible(False)
        form_group.add(origin_row)

        # Explicit confirmation for plain http:// on a local network
        warn_group = Adw.PreferencesGroup(
            title="Unencrypted local network warning",
            description="Plain http:// leaves this computer without encryption.",
        )
        confirm_row = Adw.SwitchRow(
            title="I understand the risk",
            subtitle="Anyone on your local network could read screenshots and the API key sent to this address.",
            active=False,
            use_markup=False,
        )
        _label_widget(confirm_row, "Confirm unencrypted local network connection")
        warn_group.add(confirm_row)
        warn_group.set_visible(False)

        pref.add(form_group)
        pref.add(warn_group)
        toolbar.set_content(pref)
        page.set_child(toolbar)

        state = {
            "has_key": bool(editing and self._initial_key_state(editing)),
            "last_warn_origin": None,
            "saving": False,
        }

        def update_ui(*_):
            if not scope.alive or state["saving"]:
                return
            current_url = url_row.get_text().strip()
            try:
                parsed_now = address.parse(current_url) if current_url else None
            except ValueError:
                parsed_now = None

            warn_origin = parsed_now.origin if (parsed_now and parsed_now.needs_warning) else None
            if warn_origin != state["last_warn_origin"]:
                state["last_warn_origin"] = warn_origin
                if confirm_row.get_active():
                    confirm_row.set_active(False)

            result = validate_provider_form(
                name_row.get_text(),
                url_row.get_text(),
                key_row.get_text(),
                editing=editing,
                has_saved_key=state["has_key"],
                key_required=key_required,
                local_http_confirmed=confirm_row.get_active(),
            )
            saved_key_row.set_visible(bool(editing and state["has_key"] and not result["origin_changed"]))
            if editing and state["has_key"]:
                key_row.set_title("Replace API key (optional)")
            else:
                key_row.set_title(key_title)

            # Show address errors immediately; avoid shouting about empty fields until user types
            show_error = bool(result["error"]) and (
                bool(url_row.get_text().strip()) or bool(name_row.get_text().strip()) or bool(editing)
            )
            if show_error:
                error_row.set_title(result["error"])
                error_row.set_visible(True)
            else:
                error_row.set_visible(False)

            origin_row.set_visible(bool(result["origin_changed"] and state["has_key"]))
            warn_group.set_visible(result["needs_warning"])
            save_btn.set_sensitive(result["can_save"])

        def on_remove_key(*_):
            if not editing or state["saving"]:
                return
            remove_key_btn.set_sensitive(False)

            async def do_clear():
                try:
                    await self.store.set_key(editing, "")
                except asyncio.CancelledError:
                    return
                if not scope.alive:
                    return
                state["has_key"] = False
                self._key_states[editing.id] = False
                remove_key_btn.set_sensitive(True)
                self._changed()
                self.refresh_models_page()
                update_ui()
                self.add_toast(Adw.Toast(title="Saved key removed"))

            scope.spawn(do_clear())

        def on_save(*_):
            if state["saving"]:
                return
            result = validate_provider_form(
                name_row.get_text(),
                url_row.get_text(),
                key_row.get_text(),
                editing=editing,
                has_saved_key=state["has_key"],
                key_required=key_required,
                local_http_confirmed=confirm_row.get_active(),
            )
            if not result["can_save"]:
                if result["error"]:
                    error_row.set_title(result["error"])
                    error_row.set_visible(True)
                return

            state["saving"] = True
            save_btn.set_sensitive(False)
            save_btn.set_label("Saving…")  # KDE Wallet may ask for its password first

            async def do_save():
                try:
                    new_key = result["key"]
                    if editing:
                        await self.store.change_provider(editing, result["name"], result["address"].url)
                        provider = editing
                        if result["origin_changed"]:
                            self._key_states[provider.id] = False
                    else:
                        provider = Provider(name=result["name"], url=result["address"].url)
                        self.store.settings.providers.append(provider)
                        self.store.save()
                        self._key_states[provider.id] = False

                    if new_key:
                        await self.store.set_key(provider, new_key)
                        self._key_states[provider.id] = True
                except asyncio.CancelledError:
                    return

                if not self._scope.alive:
                    return

                self._changed()
                self.refresh_models_page()
                for _ in range(pop_depth):
                    self.pop_subpage()

                if new_key and not self.store.vault.saved:
                    self._show_vault_not_saved_warning()

            scope.spawn(do_save())

        name_row.connect("changed", update_ui)
        url_row.connect("changed", update_ui)
        key_row.connect("changed", update_ui)
        confirm_row.connect("notify::active", update_ui)
        remove_key_btn.connect("clicked", on_remove_key)
        save_btn.connect("clicked", on_save)

        if editing:
            async def check_key():
                try:
                    has_key = bool(await self.store.key(editing))
                except asyncio.CancelledError:
                    return
                if not scope.alive:
                    return
                state["has_key"] = has_key
                self._key_states[editing.id] = has_key
                update_ui()

            scope.spawn(check_key())

        update_ui()
        self._register_subpage(page, scope)
        self.push_subpage(page)
        return page

    def _show_vault_not_saved_warning(self):
        dialog = Adw.AlertDialog(
            heading="Key kept only until you close the app",
            body="The desktop’s secret storage did not accept the key. "
                 "It will work for now, but it will be forgotten when you close the app.",
        )
        dialog.add_response("ok", "OK")
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.present(self)

    # ── Add model subpage ───────────────────────────────────────────────────

    def _open_add_model(self, role, editing=None):
        """Pick a model and its reasoning level, or change those of an existing choice."""
        providers = list(self.store.settings.providers)
        if not providers:
            self._open_add_provider_choices()
            return

        scope = _TaskScope()
        role_title, _, visual = ROLE_INFO[role]
        verb = "Change" if editing else "Add"
        page = Adw.NavigationPage(title=f"{verb} {role_title.lower()}", tag=f"add-model-{role}")
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        add_btn = Gtk.Button(
            label="Save" if editing else "Add", css_classes=["suggested-action"], sensitive=False
        )
        _label_widget(add_btn, f"Save model for {role_title}" if editing else f"Add model to {role_title}")
        header.pack_end(add_btn)
        toolbar.add_top_bar(header)

        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            margin_start=12,
            margin_end=12,
            margin_top=12,
            margin_bottom=12,
        )

        # Top controls: provider, manual model entry, reasoning level
        top_group = Adw.PreferencesGroup()
        provider_names = Gtk.StringList.new([p.name for p in providers])
        provider_row = Adw.ComboRow(title="Provider", model=provider_names, use_markup=False)
        _label_widget(provider_row, "Choose provider")
        if editing:
            provider_row.set_selected([p.id for p in providers].index(editing.provider))
        refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Reload model list",
            valign=Gtk.Align.CENTER,
            css_classes=["flat"],
        )
        _label_widget(refresh_btn, "Reload model list")
        provider_row.add_suffix(refresh_btn)

        model_entry = Adw.EntryRow(title="Model ID", use_markup=False)
        _label_widget(model_entry, "Model ID")
        if editing:
            model_entry.set_text(editing.model)

        reasoning_row = _ReasoningRow(editing.reasoning if editing else "lowest")

        top_group.add(provider_row)
        top_group.add(model_entry)
        if role not in VOICE_ROLES:
            top_group.add(reasoning_row)
        outer.append(top_group)

        # Inline warning if user picks a model known to lack image support for a visual role
        no_image_warn = Gtk.Label(
            label="This model does not support images and cannot see your screen.",
            xalign=0,
            wrap=True,
            css_classes=["caption", "warning"],
            visible=False,
        )
        outer.append(no_image_warn)

        # Search bar + count + optional hide toggle
        search_box = Gtk.Box(spacing=8)
        search_entry = Gtk.SearchEntry(placeholder_text="Search models…", hexpand=True)
        _label_widget(search_entry, "Search models")
        count_label = Gtk.Label(label="", css_classes=["caption", "dim-label"])
        search_box.append(search_entry)
        search_box.append(count_label)
        outer.append(search_box)

        hide_check = None
        if visual:
            hide_check = Gtk.CheckButton(label="Hide models without image support")
            _label_widget(hide_check, "Hide models without image support")
            outer.append(hide_check)

        # Loading / error status line
        status_box = Gtk.Box(spacing=8, visible=False)
        spinner = Adw.Spinner()
        status_label = Gtk.Label(xalign=0, wrap=True, hexpand=True, css_classes=["caption"])
        status_box.append(spinner)
        status_box.append(status_label)
        outer.append(status_box)

        # Virtualized Gtk.ListView for hundreds of models
        list_store = Gio.ListStore.new(_ModelItem)
        state = {
            "query": "",
            "hide_no_images": False,
            "load_task": None,
            "load_seq": 0,
            "by_id": {},
        }

        def filter_func(item):
            return model_matches(item.info, state["query"], role, state["hide_no_images"])

        custom_filter = Gtk.CustomFilter.new(filter_func)
        filter_model = Gtk.FilterListModel.new(list_store, custom_filter)
        selection = Gtk.SingleSelection.new(filter_model)
        selection.set_autoselect(False)
        selection.set_can_unselect(True)

        factory = Gtk.SignalListItemFactory()

        def on_setup(_factory, list_item):
            row_box = Gtk.Box(
                spacing=8,
                margin_start=12,
                margin_end=12,
                margin_top=8,
                margin_bottom=8,
            )
            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            title_lbl = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
            sub_lbl = Gtk.Label(
                xalign=0,
                ellipsize=Pango.EllipsizeMode.END,
                css_classes=["caption", "dim-label"],
            )
            text_box.append(title_lbl)
            text_box.append(sub_lbl)
            badge_lbl = Gtk.Label(valign=Gtk.Align.CENTER, css_classes=["caption"])
            row_box.append(text_box)
            row_box.append(badge_lbl)
            row_box._title = title_lbl
            row_box._sub = sub_lbl
            row_box._badge = badge_lbl
            list_item.set_child(row_box)

        def on_bind(_factory, list_item):
            item = list_item.get_item()
            box = list_item.get_child()
            box._title.set_label(item.display_name)
            box._sub.set_label(item.model_id)
            box._sub.set_visible(item.display_name != item.model_id)
            if item.badge:
                box._badge.set_label(item.badge)
                box._badge.set_visible(True)
                box._badge.set_css_classes(
                    ["caption", "warning"] if item.unsupported else ["caption", "dim-label"]
                )
            else:
                box._badge.set_visible(False)
            box.set_opacity(0.65 if item.unsupported else 1.0)
            a11y = f"{item.display_name}, {item.model_id}"
            if item.badge:
                a11y = f"{a11y}, {item.badge}"
            _label_widget(box, a11y)

        factory.connect("setup", on_setup)
        factory.connect("bind", on_bind)

        list_view = Gtk.ListView(model=selection, factory=factory, show_separators=True)
        _label_widget(list_view, "Available models")

        scrolled = Gtk.ScrolledWindow(
            child=list_view,
            vexpand=True,
            min_content_height=180,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            css_classes=["card"],
        )
        outer.append(scrolled)

        clamp = Adw.Clamp(maximum_size=620, child=outer)
        toolbar.set_content(clamp)
        page.set_child(toolbar)

        def update_count():
            total = list_store.get_n_items()
            shown = filter_model.get_n_items()
            if total == 0:
                count_label.set_label("")
            elif shown == total:
                count_label.set_label(f"{total} models")
            else:
                count_label.set_label(f"{shown} of {total}")

        def update_add_state(*_):
            chosen = model_entry.get_text().strip()
            add_btn.set_sensitive(bool(chosen))
            info = reasoning.find(state["by_id"], chosen)
            unknown = reasoning.unknown(providers[provider_row.get_selected()].openrouter)
            reasoning_row.offer(info.levels if info else unknown)
            no_image_warn.set_visible(bool(visual and info and info.images is False))

        def on_selection_changed(*_):
            item = selection.get_selected_item()
            if item is not None:
                model_entry.set_text(item.model_id)
                update_add_state()

        def on_search_changed(_entry):
            state["query"] = search_entry.get_text()
            custom_filter.changed(Gtk.FilterChange.DIFFERENT)
            update_count()

        def on_hide_toggled(check):
            state["hide_no_images"] = check.get_active()
            custom_filter.changed(Gtk.FilterChange.DIFFERENT)
            update_count()

        def load_for_selected(*_):
            idx = provider_row.get_selected()
            if idx == Gtk.INVALID_LIST_POSITION or idx >= len(providers):
                return
            provider = providers[idx]
            if state["load_task"] is not None:
                state["load_task"].cancel()
            state["load_seq"] += 1
            seq = state["load_seq"]

            list_store.remove_all()
            state["by_id"] = {}
            update_count()
            update_add_state()
            spinner.set_visible(True)
            status_label.set_css_classes(["caption", "dim-label"])
            status_label.set_label(f"Loading models from {provider.name}…")
            status_box.set_visible(True)

            async def fetch():
                try:
                    key = await self.store.key(provider)
                    if not scope.alive or seq != state["load_seq"]:
                        return
                    items = await self.client.list_models(provider, key=key, speech=role in VOICE_ROLES,
                                                          speakers=role == "speakers")
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    if not scope.alive or seq != state["load_seq"]:
                        return
                    spinner.set_visible(False)
                    status_label.set_css_classes(["caption", "error"])
                    status_label.set_label(
                        f"{error_message(exc)} You can still type a model ID above."
                    )
                    status_box.set_visible(True)
                    return

                if not scope.alive or seq != state["load_seq"]:
                    return

                ordered = order_models(items, role)
                state["by_id"] = {info.id: info for info in ordered}
                wrapped = [_ModelItem(info, role) for info in ordered]
                list_store.splice(0, list_store.get_n_items(), wrapped)
                custom_filter.changed(Gtk.FilterChange.DIFFERENT)
                update_count()
                update_add_state()
                if wrapped:
                    status_box.set_visible(False)
                else:
                    spinner.set_visible(False)
                    status_label.set_css_classes(["caption", "dim-label"])
                    status_label.set_label("No models returned. Type a model ID above.")
                    status_box.set_visible(True)

            state["load_task"] = scope.spawn(fetch())

        def on_add(*_):
            model_id = model_entry.get_text().strip()
            idx = provider_row.get_selected()
            if not model_id or idx == Gtk.INVALID_LIST_POSITION or idx >= len(providers):
                return
            provider = providers[idx]
            choice = Choice(
                provider=provider.id,
                model=model_id,
                reasoning=reasoning_row.level if role not in VOICE_ROLES else "default",
            )
            choices = self.store.settings.roles[role]
            place = next((i for i, c in enumerate(choices) if c is editing), len(choices))
            choices[place:place + 1] = [choice]
            self._commit()
            self.refresh_models_page()
            self.pop_subpage()

        provider_row.connect("notify::selected", load_for_selected)
        refresh_btn.connect("clicked", load_for_selected)
        model_entry.connect("changed", update_add_state)
        model_entry.connect("entry-activated", on_add)
        search_entry.connect("search-changed", on_search_changed)
        if hide_check is not None:
            hide_check.connect("toggled", on_hide_toggled)
        selection.connect("notify::selected-item", on_selection_changed)
        list_view.connect("activate", lambda *_: on_selection_changed())
        add_btn.connect("clicked", on_add)

        page._search_entry = search_entry
        page._list_view = list_view
        page._filter_model = filter_model
        page._model_entry = model_entry
        page._reasoning_row = reasoning_row
        page._hide_check = hide_check
        page._add_btn = add_btn

        self._register_subpage(page, scope)
        self.push_subpage(page)
        load_for_selected()
        return page

    # ── Test model subpage ──────────────────────────────────────────────────

    def _open_test_model(self, role, choice):
        provider = self.store.provider(choice.provider)
        role_title = ROLE_INFO[role][0]
        scope = _TaskScope()

        page = Adw.NavigationPage(title="Test model", tag=f"test-{role}")
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        pref = Adw.PreferencesPage()

        info_group = Adw.PreferencesGroup(
            title=choice.model,
            description=f"{role_title} · {provider.name} ({provider.address.where})",
        )
        notice_row = Adw.ActionRow(
            title="What will be sent",
            subtitle=test_notice_text(role, provider),
            use_markup=False,
        )
        notice_row.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
        info_group.add(notice_row)

        action_box = Gtk.Box(halign=Gtk.Align.START, spacing=12, margin_top=12)
        run_btn = Gtk.Button(label="Run test", css_classes=["suggested-action", "pill"])
        _label_widget(run_btn, f"Run test for {choice.model}")
        spinner = Adw.Spinner(visible=False)
        action_box.append(run_btn)
        action_box.append(spinner)
        info_group.add(action_box)
        pref.add(info_group)

        results_group = Adw.PreferencesGroup(
            title="Results",
            description="Start the test above to see each check as it finishes.",
        )
        pref.add(results_group)

        toolbar.set_content(pref)
        page.set_child(toolbar)

        state = {"task": None, "run_id": 0, "rows": [], "checks": []}

        def clear_results():
            for row in state["rows"]:
                results_group.remove(row)
            state["rows"].clear()
            state["checks"].clear()

        def append_check_row(label, ok, detail):
            text, icon_name, css_class = check_status(ok)
            row = Adw.ActionRow(
                title=label,
                subtitle=detail or "",
                use_markup=False,
            )
            icon = Gtk.Image(icon_name=icon_name, css_classes=[css_class])
            badge = Gtk.Label(
                label=text,
                valign=Gtk.Align.CENTER,
                css_classes=["caption", css_class],
            )
            row.add_prefix(icon)
            row.add_suffix(badge)
            a11y = f"{label}: {text}" + (f". {detail}" if detail else "")
            _label_widget(row, a11y)
            results_group.add(row)
            state["rows"].append(row)

        def on_run_clicked(*_):
            if state["task"] is not None and not state["task"].done():
                state["task"].cancel()
                state["task"] = None
                spinner.set_visible(False)
                run_btn.set_label("Run test")
                run_btn.set_css_classes(["suggested-action", "pill"])
                results_group.set_description("Test stopped.")
                return

            clear_results()
            state["run_id"] += 1
            run_id = state["run_id"]
            spinner.set_visible(True)
            run_btn.set_label("Stop test")
            run_btn.set_css_classes(["destructive-action", "pill"])
            results_group.set_description("Running checks…")

            def report(check):
                if not scope.alive or run_id != state["run_id"]:
                    return
                state["checks"].append(check)
                append_check_row(check.label, check.ok, check.detail)

            async def run():
                failed_error = False
                try:
                    await self.client.test(role, choice, report)
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    failed_error = True
                    if scope.alive and run_id == state["run_id"]:
                        append_check_row("Test error", False, error_message(exc))
                if not scope.alive or run_id != state["run_id"]:
                    return
                spinner.set_visible(False)
                run_btn.set_label("Run again")
                run_btn.set_css_classes(["suggested-action", "pill"])
                results_group.set_description(test_summary_text(state["checks"], failed_error))

            state["task"] = scope.spawn(run())

        run_btn.connect("clicked", on_run_clicked)
        self._register_subpage(page, scope)
        self.push_subpage(page)
        return page

    # ── Page 2: Control ─────────────────────────────────────────────────────

    def _build_control_page(self):
        page = Adw.PreferencesPage(
            name="control",
            title="Control",
            icon_name="security-high-symbolic",
        )

        # Approval mode
        mode_group = Adw.PreferencesGroup(
            title="Approval mode",
            description="Choose when the app asks before acting. Even YOLO asks before big steps.",
        )
        first_radio = None
        self._mode_radios = {}
        for key, title, subtitle in APPROVAL_MODES:
            radio = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            if first_radio is None:
                first_radio = radio
            else:
                radio.set_group(first_radio)
            radio.set_active(self.store.settings.mode == key)
            _label_widget(radio, f"{title}: {subtitle}")
            radio.connect("toggled", lambda btn, m=key: self._on_mode_toggled(m, btn))

            row = Adw.ActionRow(
                title=title,
                subtitle=subtitle,
                activatable_widget=radio,
                use_markup=False,
            )
            row.add_prefix(radio)
            mode_group.add(row)
            self._mode_radios[key] = radio
        page.add(mode_group)

        # Screen access (whole-screen control)
        screen_group = Adw.PreferencesGroup(
            title="Screen access",
            description="By default, the app only looks at one window that you share.",
        )
        self._whole_screen_row = Adw.SwitchRow(
            title="Whole-screen control",
            subtitle="Let the model use mouse and keyboard on a monitor that you share.",
            active=self.store.settings.whole_screen,
            use_markup=False,
        )
        _label_widget(self._whole_screen_row, "Whole-screen control")
        self._whole_screen_row.connect("notify::active", self._on_whole_screen_toggled)
        screen_group.add(self._whole_screen_row)
        page.add(screen_group)

        # Other people's voices
        voice_group = Adw.PreferencesGroup(
            title="Microphone",
            description="For when you leave the microphone on. The first voice after that counts as you, and the app "
                        "learns how loud you are.",
        )
        self._voices_row = Adw.ComboRow(
            title="Listen to",
            subtitle="Goes by loudness, not by who talks.",
            model=Gtk.StringList.new([title for _, title in LISTEN_TO]),
            selected=[key for key, _ in LISTEN_TO].index(self.store.settings.voices),
            use_markup=False,
        )
        self._voices_row.connect("notify::selected", self._on_voices_changed)
        voice_group.add(self._voices_row)
        self._names_row = Adw.EntryRow(title="Names to recognise, such as digitec, Galaxus", text=self.store.settings.names,
                                       show_apply_button=True, use_markup=False)
        self._names_row.set_tooltip_text("Names and words that are often misheard, with commas between them. They are sent "
                                         "with each recording to speech models on OpenRouter that can use them. Some charge "
                                         "a little more for that.")
        self._names_row.connect("apply", self._on_names)
        voice_group.add(self._names_row)
        page.add(voice_group)

        # Pointer and typing speed
        pace_group = Adw.PreferencesGroup(
            title="Speed",
            description="Visible pointer movement and readable typing pace.",
        )
        self._pointer_row = self._make_spin_row(
            "glide",
            "Pointer speed",
            "Pixels per second (lower is slower).",
            step=50,
            page_step=200,
            digits=0,
        )
        self._typing_row = self._make_spin_row(
            "letter_delay",
            "Typing speed",
            "Milliseconds between characters (lower is faster).",
            step=1,
            page_step=25,
            digits=0,
        )
        pace_group.add(self._pointer_row)
        pace_group.add(self._typing_row)
        page.add(pace_group)

        # Limits per task
        limits_group = Adw.PreferencesGroup(
            title="Limits per task",
            description="The task pauses and asks you when a limit is reached. "
                        "Estimated cost is only known when the provider reports it, as OpenRouter does.",
        )
        self._steps_row = self._make_spin_row(
            "max_steps",
            "Maximum steps",
            "Actions allowed before pausing.",
            step=5,
            page_step=20,
            digits=0,
        )
        self._minutes_row = self._make_spin_row(
            "max_minutes",
            "Time limit (minutes)",
            "Minutes allowed per task.",
            step=1,
            page_step=10,
            digits=0,
        )
        self._usd_row = self._make_spin_row(
            "max_usd",
            "Estimated cost limit (USD)",
            "Only known when the provider reports cost, such as OpenRouter.",
            step=0.10,
            page_step=1.0,
            digits=2,
        )
        limits_group.add(self._steps_row)
        limits_group.add(self._minutes_row)
        limits_group.add(self._usd_row)
        page.add(limits_group)

        return page

    # ── Page 3: Instructions ────────────────────────────────────────────────

    def _build_instructions_page(self):
        page = Adw.PreferencesPage(name="instructions", title="Instructions", icon_name="view-list-symbolic")
        self._rules_group = Adw.PreferencesGroup(
            title="Instructions",
            description="What the agent should know or always do, such as which browser to use. Turn sets on and off "
                        "here or in the main window. They never replace your approval.",
        )
        self._rules_group.set_header_suffix(self._make_header_button(
            "Add", "list-add-symbolic", "Add instructions", lambda *_: self._open_rules()))
        self._rules_rows = []
        page.add(self._rules_group)
        self._refresh_rules()
        return page

    def _refresh_rules(self):
        for row in self._rules_rows:
            self._rules_group.remove(row)
        self._rules_rows.clear()
        for rules in self.store.settings.rules:
            row = Adw.ActionRow(title=rules.name, subtitle=" ".join(rules.text.split()), subtitle_lines=2,
                                use_markup=False, activatable=True)
            switch = Gtk.Switch(active=rules.on, valign=Gtk.Align.CENTER)
            _label_widget(switch, f"Use {rules.name}")
            switch.connect("notify::active", self._on_rules_switched, rules)
            if rules.where == "workspace":
                row.add_suffix(Gtk.Label(label="Workspace", css_classes=["caption", "dim-label"]))
            row.add_suffix(switch)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
            row.connect("activated", lambda _r, entry=rules: self._open_rules(entry))
            self._rules_group.add(row)
            self._rules_rows.append(row)
        if not self._rules_rows:
            row = Adw.ActionRow(title="No instructions yet", activatable=True, use_markup=False,
                                subtitle="For example: “Always use Firefox. Answer in German.”")
            row.connect("activated", lambda *_: self._open_rules())
            self._rules_group.add(row)
            self._rules_rows.append(row)

    def _on_rules_switched(self, switch, _param, rules):
        rules.on = switch.get_active()
        self._commit()

    def _open_rules(self, editing=None):
        name = Adw.EntryRow(title="Name", text=editing.name if editing else "", use_markup=False)
        where = Adw.ComboRow(title="Use", model=Gtk.StringList.new(["Everywhere", "Only in the workspace"]),
                             selected=WHERE.index(editing.where) if editing else 0, use_markup=False)
        text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10, left_margin=12,
                            right_margin=12)
        _label_widget(text, "Instructions")
        text.get_buffer().set_text(editing.text if editing else "")
        group = Adw.PreferencesGroup()
        group.add(name)
        group.add(where)
        frame = Gtk.ScrolledWindow(child=text, min_content_height=240, css_classes=["card"])
        words = Adw.PreferencesGroup(title="Instructions", description="They go to your models with every request.")
        words.add(frame)
        pref = Adw.PreferencesPage()
        pref.add(group)
        pref.add(words)

        save = Gtk.Button(label="Save", css_classes=["suggested-action"])
        header = Adw.HeaderBar()
        header.pack_end(save)
        view = Adw.ToolbarView(content=pref)
        view.add_top_bar(header)
        page = Adw.NavigationPage(title="Change instructions" if editing else "Add instructions", child=view)

        def written():
            buffer = text.get_buffer()
            return buffer.get_text(*buffer.get_bounds(), False).strip()

        def update(*_):
            save.set_sensitive(bool(name.get_text().strip() and written()))

        def on_save(*_):
            values = name.get_text().strip()[:60], written()[:8000], WHERE[where.get_selected()]
            if editing:
                editing.name, editing.text, editing.where = values
            else:
                self.store.settings.rules.append(Rules(values[0], values[1], where=values[2]))
            done()

        def on_remove(*_):
            self.store.settings.rules = [rules for rules in self.store.settings.rules if rules is not editing]
            done()

        def done():
            self._commit()
            self._refresh_rules()
            self.pop_subpage()

        if editing:
            remove = Gtk.Button(label="Remove", css_classes=["destructive-action"], halign=Gtk.Align.START)
            remove.connect("clicked", on_remove)
            last = Adw.PreferencesGroup()
            last.add(remove)
            pref.add(last)
        name.connect("changed", update)
        text.get_buffer().connect("changed", update)
        save.connect("clicked", on_save)
        update()
        page._name, page._text, page._where, page._save = name, text, where, save
        self.push_subpage(page)
        return page

    # ── Page 4: Conference ──────────────────────────────────────────────────

    def _build_conference_page(self):
        settings = self.store.settings
        page = Adw.PreferencesPage(name="conference", title="Conference", icon_name="system-users-symbolic")
        group = Adw.PreferencesGroup(
            title="Conference assistant",
            description="It needs a “Conference speech” model under Models. You choose who may give tasks in the "
                        "conference itself.")
        called = Adw.EntryRow(title="What people call it", text=settings.called, show_apply_button=True, use_markup=False)
        called.connect("apply", self._on_called)
        self._help_row = Adw.ComboRow(
            title="Does something", model=Gtk.StringList.new([title for _, title in HELP_CHOICES]),
            selected=[key for key, _ in HELP_CHOICES].index(settings.help), use_markup=False)
        self._help_row.connect("notify::selected", self._on_help_changed)
        self._sound_row = Adw.SwitchRow(
            title="Also hear this computer", active=settings.computer_sound, use_markup=False,
            subtitle="For calls: people on the other side count too. So does any video that plays.")
        self._sound_row.connect("notify::active", self._on_sound_changed)
        for row in (called, self._help_row, self._sound_row):
            group.add(row)
        page.add(group)
        limits = Adw.PreferencesGroup(title="Limit")
        limits.add(self._make_spin_row(
            "max_talk_usd", "Cost of listening (USD)", "For one conference, without the tasks. Then you are asked.",
            step=0.5, page_step=5, digits=2))
        page.add(limits)
        return page

    def _on_names(self, row):
        self.store.settings.names = " ".join(row.get_text().split())
        self._commit()

    def _on_called(self, row):
        self.store.settings.called = " ".join(row.get_text().split())[:40] or "Computer"
        self._commit()

    def _on_help_changed(self, row, _param):
        self.store.settings.help = HELP_CHOICES[row.get_selected()][0]
        self._commit()

    def _on_sound_changed(self, row, _param):
        self.store.settings.computer_sound = row.get_active()
        self._commit()

    def _make_spin_row(self, field, title, subtitle, *, step, page_step, digits):
        low, high = LIMITS[field]
        value = getattr(self.store.settings, field)
        adj = Gtk.Adjustment(
            value=value,
            lower=low,
            upper=high,
            step_increment=step,
            page_increment=page_step,
        )
        row = Adw.SpinRow(
            title=title,
            subtitle=subtitle,
            adjustment=adj,
            digits=digits,
            numeric=True,
            use_markup=False,
        )
        _label_widget(row, f"{title}: {subtitle}")
        row.connect("notify::value", lambda r, _p, f=field: self._on_limit_changed(f, r))
        return row

    def _on_mode_toggled(self, mode, button):
        if self._control_guard or not button.get_active():
            return
        if self.store.settings.mode != mode:
            self.store.settings.mode = mode
            self._commit()

    def _on_voices_changed(self, row, _param):
        self.store.settings.voices = LISTEN_TO[row.get_selected()][0]
        self._commit()

    def _on_whole_screen_toggled(self, switch, _param):
        if self._whole_screen_guard:
            return
        wanted = switch.get_active()
        if not wanted:
            if self.store.settings.whole_screen:
                self.store.settings.whole_screen = False
                self._commit()
            return

        # Keep off until the user confirms the warning dialog.
        self._whole_screen_guard = True
        switch.set_active(False)
        self._whole_screen_guard = False

        dialog = Adw.AlertDialog(
            heading="Enable whole-screen control?",
            body="Every window and notification on the shared screen can be seen and touched.\n\n"
                 "Close private windows or use a second monitor before starting a session.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("enable", "Enable")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("enable", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dlg, response):
            if not self._scope.alive:
                return
            if response == "enable":
                self._whole_screen_guard = True
                self._whole_screen_row.set_active(True)
                self._whole_screen_guard = False
                self.store.settings.whole_screen = True
                self._commit()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_limit_changed(self, field, row):
        if self._control_guard:
            return
        value = clamp_limit(field, row.get_value())
        if getattr(self.store.settings, field) != value:
            setattr(self.store.settings, field, value)
            self._commit()
