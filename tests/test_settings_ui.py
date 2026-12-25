"""Tests for settings_ui pure logic and GTK dialog behaviour."""

import asyncio
from dataclasses import dataclass
import tempfile
import unittest
from pathlib import Path

try:
    import gi
    gi.require_version("Adw", "1")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Adw, Gdk, GLib, Gtk
    import address
    import reasoning
    import settings_ui
    from store import Choice, LIMITS, Provider, Settings, Store
except (ImportError, ValueError) as error:
    raise unittest.SkipTest(f"Run settings UI tests in the GNOME runtime: {error}") from error


@dataclass
class FakeModelInfo:
    id: str
    name: str
    images: object  # True, False or None
    levels: tuple = ()


@dataclass
class FakeCheck:
    label: str
    ok: object  # True, False or None
    detail: str = ""


class ModelError(Exception):
    pass


class FakeVault:
    def __init__(self, *, saved=True):
        self.memory = {}
        self.saved = saved
        self._accept = saved

    async def get(self, provider, origin):
        return self.memory.get((provider, origin))

    async def set(self, provider, origin, key):
        self.memory.pop((provider, origin), None)
        if key:
            self.memory[(provider, origin)] = key
            self.saved = self._accept
        else:
            self.saved = True


class FakeClient:
    def __init__(self, models=None, checks=None, fail_list=None, fail_test=None, delay=0.0):
        self.models = list(models or [])
        self.checks = list(checks or [])
        self.fail_list = fail_list
        self.fail_test = fail_test
        self.delay = delay
        self.list_calls = []
        self.test_calls = []

    async def list_models(self, provider, key=None, speech=False, speakers=False):
        self.list_calls.append((provider.id, key))
        self.speech, self.speakers = speech, speakers
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_list:
            raise self.fail_list
        return list(self.models)

    async def test(self, role, choice, report):
        self.test_calls.append((role, choice.provider, choice.model))
        for check in self.checks:
            if self.delay:
                await asyncio.sleep(self.delay)
            report(check)
        if self.fail_test:
            raise self.fail_test


class SettingsLogicTests(unittest.TestCase):
    def test_provider_presets_have_exactly_three_choices(self):
        self.assertEqual(len(settings_ui.PROVIDER_PRESETS), 3)
        keys = [item[0] for item in settings_ui.PROVIDER_PRESETS]
        self.assertEqual(keys, ["openrouter", "lmstudio", "custom"])
        by_key = {item[0]: item for item in settings_ui.PROVIDER_PRESETS}
        self.assertEqual(by_key["openrouter"][2], "https://openrouter.ai/api/v1")
        self.assertTrue(by_key["openrouter"][3])
        self.assertEqual(by_key["lmstudio"][2], "http://localhost:1234/v1")
        self.assertFalse(by_key["lmstudio"][3])
        self.assertEqual(by_key["custom"][2], "")

    def test_order_models_puts_images_first_for_visual_roles(self):
        items = [
            FakeModelInfo("text-a", "Alpha Text", False),
            FakeModelInfo("unk-b", "Beta Unknown", None),
            FakeModelInfo("vis-z", "Zeta Vision", True),
            FakeModelInfo("vis-a", "Alpha Vision", True),
        ]
        for role in ("actor", "planner", "judge"):
            ordered = settings_ui.order_models(items, role)
            self.assertEqual(
                [m.id for m in ordered],
                ["vis-a", "vis-z", "unk-b", "text-a"],
                f"wrong ordering for {role}",
            )
        speech_ordered = settings_ui.order_models(items, "speech")
        self.assertEqual(
            [m.id for m in speech_ordered],
            ["text-a", "vis-a", "unk-b", "vis-z"],
        )

    def test_model_image_badge_and_matching(self):
        vis = FakeModelInfo("openai/gpt-4o", "GPT-4o", True)
        txt = FakeModelInfo("meta/llama-3", "Llama 3", False)
        unk = FakeModelInfo("custom/model", "Custom Model", None)

        self.assertEqual(settings_ui.model_image_badge(vis, "actor"), ("Supports images", False))
        self.assertEqual(settings_ui.model_image_badge(txt, "judge"), ("No image support", True))
        self.assertEqual(settings_ui.model_image_badge(unk, "planner"), ("Image support unknown", False))
        self.assertEqual(settings_ui.model_image_badge(txt, "speech"), ("", False))

        self.assertTrue(settings_ui.model_matches(vis, "gpt 4o", "actor"))
        self.assertFalse(settings_ui.model_matches(vis, "claude", "actor"))
        self.assertTrue(settings_ui.model_matches(txt, "", "actor", hide_no_images=False))
        self.assertFalse(settings_ui.model_matches(txt, "", "actor", hide_no_images=True))
        self.assertTrue(settings_ui.model_matches(txt, "", "speech", hide_no_images=True))

    def test_choice_subtitle_and_move_up(self):
        local = Provider(name="LM Studio", url="http://localhost:1234/v1", id="loc")
        remote = Provider(name="OpenRouter", url="https://openrouter.ai/api/v1", id="rem")
        c0 = Choice("loc", "qwen2.5-vl")
        c1 = Choice("rem", "anthropic/claude-sonnet", "low")

        self.assertEqual(
            settings_ui.choice_subtitle(0, local, c0, "actor"),
            "Preferred · LM Studio (this computer)",
        )
        self.assertEqual(
            settings_ui.choice_subtitle(1, remote, c1, "actor"),
            "Backup 1 · OpenRouter (the internet) · Low reasoning",
        )

        settings = Settings(providers=[local, remote])
        settings.roles["actor"] = [c0, c1]
        self.assertFalse(settings_ui.move_choice_up(settings, "actor", 0))
        self.assertTrue(settings_ui.move_choice_up(settings, "actor", 1))
        self.assertEqual([c.model for c in settings.roles["actor"]], ["anthropic/claude-sonnet", "qwen2.5-vl"])

    def test_provider_removal_text_lists_affected_jobs(self):
        p1 = Provider(name="OpenRouter", url="https://openrouter.ai/api/v1", id="p1")
        p2 = Provider(name="LM Studio", url="http://localhost:1234/v1", id="p2")
        settings = Settings(providers=[p1, p2])

        heading, body = settings_ui.provider_removal_text(settings, p1)
        self.assertIn("OpenRouter", heading)
        self.assertIn("No job", body)

        settings.roles["actor"] = [Choice("p1", "m1")]
        _, body_one = settings_ui.provider_removal_text(settings, p1)
        self.assertIn("Main model", body_one)
        self.assertNotIn("Judge", body_one)

        settings.roles["judge"] = [Choice("p2", "m2"), Choice("p1", "m3")]
        settings.roles["speech"] = [Choice("p1", "whisper")]
        _, body_many = settings_ui.provider_removal_text(settings, p1)
        self.assertIn("Main model", body_many)
        self.assertIn("Judge", body_many)
        self.assertIn("Speech", body_many)
        self.assertNotIn("Planner", body_many)

    def test_needs_remote_backup_switch_rule(self):
        local = Provider(name="Local", url="http://localhost:1234/v1", id="loc")
        lan = Provider(name="LAN", url="http://192.168.1.5:1234/v1", id="lan")
        net = Provider(name="Net", url="https://openrouter.ai/api/v1", id="net")
        settings = Settings(providers=[local, lan, net])

        # Single local model: no switch
        settings.roles["actor"] = [Choice("loc", "m1")]
        self.assertFalse(settings_ui.needs_remote_backup_switch(settings, "actor"))

        # Local + local: no switch
        settings.roles["actor"] = [Choice("loc", "m1"), Choice("loc", "m2")]
        self.assertFalse(settings_ui.needs_remote_backup_switch(settings, "actor"))

        # Local + internet: needs switch
        settings.roles["actor"] = [Choice("loc", "m1"), Choice("net", "m2")]
        self.assertTrue(settings_ui.needs_remote_backup_switch(settings, "actor"))

        # Local + LAN: needs switch (backup does not run on this computer)
        settings.roles["planner"] = [Choice("loc", "m1"), Choice("lan", "m2")]
        self.assertTrue(settings_ui.needs_remote_backup_switch(settings, "planner"))

        # Remote preferred + local backup: no switch
        settings.roles["judge"] = [Choice("net", "m1"), Choice("loc", "m2")]
        self.assertFalse(settings_ui.needs_remote_backup_switch(settings, "judge"))

    def test_validate_provider_form(self):
        # Rejects plain http on internet via address.parse
        bad = settings_ui.validate_provider_form("Bad", "http://example.com/v1", "")
        self.assertFalse(bad["can_save"])
        self.assertIn("https://", bad["error"])

        # OpenRouter requires key on add
        need_key = settings_ui.validate_provider_form(
            "OpenRouter", "https://openrouter.ai/api/v1", "", key_required=True
        )
        self.assertFalse(need_key["can_save"])
        self.assertIn("API key", need_key["error"])

        ok_key = settings_ui.validate_provider_form(
            "OpenRouter", "https://openrouter.ai/api/v1", "sk-test", key_required=True
        )
        self.assertTrue(ok_key["can_save"])
        self.assertFalse(ok_key["needs_warning"])

        # Local network plain HTTP requires explicit confirmation
        lan_unconfirmed = settings_ui.validate_provider_form(
            "Home box", "http://192.168.1.10:1234/v1", "", local_http_confirmed=False
        )
        self.assertTrue(lan_unconfirmed["needs_warning"])
        self.assertFalse(lan_unconfirmed["can_save"])

        lan_confirmed = settings_ui.validate_provider_form(
            "Home box", "http://192.168.1.10:1234/v1", "", local_http_confirmed=True
        )
        self.assertTrue(lan_confirmed["needs_warning"])
        self.assertTrue(lan_confirmed["can_save"])

        # Origin change detected when editing
        existing = Provider(name="Custom", url="https://a.example/v1", id="c1")
        same_origin = settings_ui.validate_provider_form(
            "Custom", "https://a.example/v2", "", editing=existing, has_saved_key=True
        )
        self.assertFalse(same_origin["origin_changed"])
        self.assertTrue(same_origin["can_save"])

        diff_origin = settings_ui.validate_provider_form(
            "Custom", "https://b.example/v1", "", editing=existing, has_saved_key=True
        )
        self.assertTrue(diff_origin["origin_changed"])
        self.assertTrue(diff_origin["can_save"])

    def test_check_status_and_test_notices(self):
        self.assertEqual(settings_ui.check_status(True)[0], "Pass")
        self.assertEqual(settings_ui.check_status(False)[0], "Fail")
        self.assertEqual(settings_ui.check_status(None)[0], "Unknown")
        # Distinct icons as well as distinct labels
        icons = {settings_ui.check_status(v)[1] for v in (True, False, None)}
        self.assertEqual(len(icons), 3)

        p = Provider(name="OpenRouter", url="https://openrouter.ai/api/v1", id="p1")
        actor_notice = settings_ui.test_notice_text("actor", p)
        self.assertIn("test picture", actor_notice)
        self.assertIn("No screenshots", actor_notice)
        speech_notice = settings_ui.test_notice_text("speech", p)
        self.assertIn("test sound", speech_notice)
        self.assertIn("never saved", speech_notice)

    def test_clamp_limit_and_error_message(self):
        self.assertEqual(settings_ui.clamp_limit("max_steps", 9999), LIMITS["max_steps"][1])
        self.assertEqual(settings_ui.clamp_limit("max_steps", 0), LIMITS["max_steps"][0])
        self.assertEqual(settings_ui.clamp_limit("max_usd", 0.001), LIMITS["max_usd"][0])
        self.assertEqual(settings_ui.clamp_limit("max_usd", 1.234), 1.23)

        self.assertEqual(settings_ui.error_message(ModelError("Invalid API key.")), "Invalid API key.")
        self.assertNotIn("secret-token", settings_ui.error_message(RuntimeError("secret-token")))


class SettingsDialogWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            raise unittest.SkipTest("No display available for GTK widget tests")
        Adw.init()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = FakeVault()
        self.store = Store(Path(self._tmp.name) / "settings.json", self.vault)
        self.changes = 0
        self.client = FakeClient(
            models=[
                FakeModelInfo(f"org/model-{i}", f"Model {i}", i % 3 == 0)
                for i in range(490)
            ],
            checks=[
                FakeCheck("Connection", True, "Connected in 120 ms"),
                FakeCheck("Image understanding", True, "Recognised the test picture"),
                FakeCheck("Reasoning off", None, "Provider did not report reasoning tokens"),
            ],
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _pump(self, ms=80):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, lambda: (loop.quit(), False)[1])
        loop.run()

    def _find(self, root, predicate):
        if predicate(root):
            return root
        child = root.get_first_child()
        while child is not None:
            found = self._find(child, predicate)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    def test_dialog_saves_control_changes_and_cancels_on_close(self):
        dialog = settings_ui.SettingsDialog(
            self.store, self.client, lambda: setattr(self, "changes", self.changes + 1)
        )
        # Switch approval mode to step
        dialog._mode_radios["step"].set_active(True)
        self.assertEqual(self.store.settings.mode, "step")
        self.assertEqual(self.changes, 1)

        dialog._voices_row.set_selected(0)
        self.assertEqual(self.store.settings.voices, "all")
        self.changes = 1

        # Change limits
        dialog._steps_row.set_value(75)
        dialog._usd_row.set_value(2.5)
        self.assertEqual(self.store.settings.max_steps, 75)
        self.assertEqual(self.store.settings.max_usd, 2.5)
        self.assertGreaterEqual(self.changes, 3)

        # Turning on whole-screen control keeps it off until warning is accepted
        dialog._whole_screen_row.set_active(True)
        self.assertFalse(dialog._whole_screen_row.get_active())
        self.assertFalse(self.store.settings.whole_screen)

        # Close cancels any running task scope cleanly
        dialog._on_closed()
        self.assertFalse(dialog._scope.alive)

    def test_add_model_list_search_and_test_cancel_on_close(self):
        p_local = Provider("LM Studio", "http://localhost:1234/v1", "loc1")
        p_net = Provider("OpenRouter", "https://openrouter.ai/api/v1", "net1")
        self.store.settings.providers = [p_local, p_net]
        self.store.settings.roles["actor"] = [
            Choice("loc1", "local-vl"),
            Choice("net1", "remote-vl"),
        ]
        self.store.save()

        slow_client = FakeClient(
            models=self.client.models,
            checks=self.client.checks,
            delay=0.05,
        )
        dialog = settings_ui.SettingsDialog(
            self.store, slow_client, lambda: setattr(self, "changes", self.changes + 1)
        )
        # Remote backup switch is present for local + remote actor
        remote_switch = self._find(
            dialog._role_groups["actor"],
            lambda w: isinstance(w, Adw.SwitchRow) and w.get_title() == "Let backups use the internet",
        )
        self.assertIsNotNone(remote_switch)
        remote_switch.set_active(True)
        self.assertTrue(self.store.settings.remote_backup["actor"])

        # Open add-model subpage, load 490 models, filter with search and hide-no-images
        add_page = dialog._open_add_model("actor")
        self._pump(150)
        self.assertEqual(len(slow_client.list_calls), 1)
        self.assertEqual(add_page._filter_model.get_n_items(), 490)
        add_page._search_entry.set_text("model-10")
        add_page._search_entry.emit("search-changed")
        self._pump(30)
        # Matches model-10 and model-100..model-109 = 11 models
        self.assertEqual(add_page._filter_model.get_n_items(), 11)
        # Hiding models without image support keeps only i % 3 == 0 among those 11
        add_page._hide_check.set_active(True)
        self._pump(30)
        self.assertEqual(add_page._filter_model.get_n_items(), 3)

        # Open test subpage, start test, then close dialog mid-flight
        test_page = dialog._open_test_model("actor", self.store.settings.roles["actor"][0])
        run_btn = self._find(
            test_page,
            lambda w: isinstance(w, Gtk.Button) and w.get_label() == "Run test",
        )
        self.assertIsNotNone(run_btn)
        run_btn.emit("clicked")
        dialog._on_closed()
        self._pump(120)
        self.assertFalse(dialog._scope.alive)
        self.assertEqual(dialog._subpage_scopes, [])

    def test_instructions_are_written_switched_and_removed(self):
        dialog = settings_ui.SettingsDialog(self.store, self.client, lambda: setattr(self, "changes", self.changes + 1),
                                            "instructions")
        self.addCleanup(dialog._on_closed)
        self.assertEqual(dialog.get_visible_page_name(), "instructions")
        self.assertEqual([row.get_title() for row in dialog._rules_rows], ["No instructions yet"])
        page = dialog._open_rules()
        page._name.set_text(" Mail ")
        self.assertFalse(page._save.get_sensitive())  # there is no text yet
        page._text.get_buffer().set_text("Write in German.\nNever send.\n")
        page._where.set_selected(1)
        page._save.emit("clicked")
        mail, = self.store.settings.rules
        self.assertEqual((mail.name, mail.text, mail.on, mail.where),
                         ("Mail", "Write in German.\nNever send.", True, "workspace"))
        row, = dialog._rules_rows
        self.assertEqual((row.get_title(), row.get_subtitle()), ("Mail", "Write in German. Never send."))
        self._find(row, lambda w: isinstance(w, Gtk.Switch)).set_active(False)
        self.assertEqual((mail.on, self.changes), (False, 2))
        self.assertFalse(Store(self.store.path, self.vault).settings.rules[0].on)  # it is on the disk too

        page = dialog._open_rules(mail)
        page._where.set_selected(0)
        page._save.emit("clicked")
        self.assertEqual((len(self.store.settings.rules), mail.where, mail.on), (1, "always", False))
        page = dialog._open_rules(mail)
        self._find(page, lambda w: isinstance(w, Gtk.Button) and w.get_label() == "Remove").emit("clicked")
        self.assertEqual(self.store.settings.rules, [])

    def test_conference_page(self):
        dialog = settings_ui.SettingsDialog(self.store, self.client, lambda: None, "conference")
        self.addCleanup(dialog._on_closed)
        self.assertEqual((dialog.get_visible_page_name(), dialog._sound_row.get_active()), ("conference", False))
        dialog._sound_row.set_active(True)
        dialog._help_row.set_selected(1)
        name = self._find(dialog.get_visible_page(), lambda w: isinstance(w, Adw.EntryRow))
        for text, saved in (("  Jarvis  two ", "Jarvis two"), (" ", "Computer")):
            name.set_text(text)
            name.emit("apply")
            self.assertEqual(self.store.settings.called, saved)
        self.assertEqual((self.store.settings.computer_sound, self.store.settings.help), (True, "useful"))

    def test_only_models_that_tell_people_apart_are_offered_for_conferences(self):
        self.store.settings.providers = [Provider("Server", "https://openrouter.ai/api/v1", "p1")]
        dialog = settings_ui.SettingsDialog(self.store, self.client, lambda: None)
        self.addCleanup(dialog._on_closed)
        for role, wanted in (("speakers", (True, True)), ("speech", (True, False)), ("listener", (False, False))):
            dialog._open_add_model(role)
            self._pump(30)
            self.assertEqual((self.client.speech, self.client.speakers), wanted, role)

    def _reasoning_page(self, models, provider="https://openrouter.ai/api/v1", choice=None):
        self.store.settings.providers = [Provider("Server", provider, "p1")]
        if choice:
            self.store.settings.roles["actor"] = [Choice("p1", "first"), choice]
        self.client.models = [FakeModelInfo(name, name, True, levels) for name, levels in models.items()]
        dialog = settings_ui.SettingsDialog(self.store, self.client, lambda: None)
        self.addCleanup(dialog._on_closed)
        page = dialog._open_add_model("actor", editing=choice)
        return page, page._reasoning_row

    def test_reasoning_slider_offers_what_the_model_allows(self):
        page, row = self._reasoning_page({
            "optional": ("none", "low", "high"), "mandatory": ("minimal", "medium", "max"),
            "switch": ("none", "on"), "always": ("default",), "never": (),
        })
        self.assertEqual(row.level, "lowest")  # the list has not arrived
        self._pump()

        def state(model):
            page._model_entry.set_text(model)
            return (row.level, row._value.get_label(), row._scale.get_sensitive(),
                    row._scale.get_adjustment().get_upper(), "cannot switch" in row._note.get_label())

        self.assertEqual(state("optional"), ("none", "Off", True, 2, False))
        self.assertEqual(state("mandatory"), ("minimal", "Minimal", True, 2, True))
        self.assertEqual(state("switch"), ("none", "Off", True, 1, False))
        self.assertEqual(state("always"), ("default", "Always on", False, 1, False))
        self.assertEqual(state("never"), ("default", "Not available", False, 1, False))
        self.assertEqual(state("typed"), ("lowest", "Lowest available", True, 6, False))

        # A chosen level stays as close as the next model allows. Keys and dragging only reach real levels.
        state("optional")
        row._scale.emit("change-value", Gtk.ScrollType.JUMP, 1.8)
        self.assertEqual(row.level, "high")
        self.assertEqual(state("mandatory")[0], "medium")
        self.assertEqual(state("optional")[0], "high")
        self.assertEqual(state("switch")[0], "on")
        row._scale.emit("move-slider", Gtk.ScrollType.STEP_BACKWARD)
        self.assertEqual(state("mandatory")[0], "minimal")

        page._model_entry.set_text("optional")
        row._scale.set_value(1)
        page._add_btn.emit("clicked")
        self.assertEqual(self.store.settings.roles["actor"], [Choice("p1", "optional", "low")])

    def test_speech_models(self):
        self.store.settings.providers = [Provider("Server", "https://openrouter.ai/api/v1", "p1")]
        self.client.models = [FakeModelInfo("org/listener", "Listener", False)]
        dialog = settings_ui.SettingsDialog(self.store, self.client, lambda: None)
        self.addCleanup(dialog._on_closed)
        for role in ("actor", "speech"):
            page = dialog._open_add_model(role)
            self._pump()
            self.assertEqual(self.client.speech, role == "speech")
        self.assertIsNone(page._reasoning_row.get_parent())
        page._model_entry.set_text("org/listener")
        page._add_btn.emit("clicked")
        self.assertEqual(self.store.settings.roles["speech"], [Choice("p1", "org/listener", "default")])

    def test_other_servers_decide_unless_told(self):
        page, row = self._reasoning_page({"local": reasoning.unknown(False)}, "http://localhost:1234/v1")
        self._pump()
        page._model_entry.set_text("local")
        self.assertEqual((row.level, row._value.get_label()), ("default", "Server default"))
        self.assertEqual(row._scale.get_adjustment().get_upper(), len(reasoning.EFFORTS))

    def test_change_the_level_of_a_chosen_model(self):
        page, row = self._reasoning_page({"seer": ("low", "medium", "high")}, choice=Choice("p1", "seer", "high"))
        self._pump()
        self.assertEqual((page._model_entry.get_text(), row.level), ("seer", "high"))
        row._scale.set_value(0)
        page._add_btn.emit("clicked")
        self.assertEqual(self.store.settings.roles["actor"], [Choice("p1", "first"), Choice("p1", "seer", "low")])
        self.assertEqual(Store(self.store.path, self.vault).settings, self.store.settings)

    def test_an_older_choice_moves_to_a_level_the_model_has(self):
        for saved, expected in (("lowest", "low"), ("default", "medium"), ("none", "low"), ("max", "high")):
            with self.subTest(saved=saved):
                _page, row = self._reasoning_page({"seer": ("low", "medium", "high")}, choice=Choice("p1", "seer", saved))
                self._pump(40)
                self.assertEqual(row.level, expected)


if __name__ == "__main__":
    unittest.main()
