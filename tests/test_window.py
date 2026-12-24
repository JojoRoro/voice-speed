"""The real main window with a fake portal, models and microphone. Needs a display: tools/test-window.sh"""

import asyncio
import math
from pathlib import Path
import tempfile
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    import main
    from gi.repository import Adw, Gdk, Gio
except (ImportError, ValueError) as error:
    raise unittest.SkipTest(f"Run window tests in the GNOME runtime: {error}") from error

from store import Choice, Provider, Store

if not Gdk.Display.get_default():
    raise unittest.SkipTest("tools/test-window.sh runs these")
APP = Adw.Application(application_id=main.APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
APP.register(None)
main.prepare(APP)


class FakeRecorder:
    live = False

    def start(self):
        self.live = True

    def stop(self):
        self.live = False
        return b"sound"

    cancel = stop


class FakeVault:
    memory, saved = {}, True

    async def get(self, *_):
        return None


class WindowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "settings.json"
        store = Store(self.path, FakeVault())
        store.settings.providers = [Provider("Home", "http://127.0.0.1:9/v1", "home"),
                                    Provider("Cloud", "https://cloud.example/v1", "cloud")]
        store.settings.roles.update(actor=[Choice("home", "eyes")], speech=[Choice("cloud", "ears")])
        store.settings.whole_screen = True
        self.settings = store.settings
        self.window = main.Window(APP, store, FakeRecorder())
        self.window.access = True
        self.window.present()
        self.addCleanup(self.window.destroy)
        self.questions, self.reply = [], True

        async def confirm(heading, *_):
            self.questions.append(heading)
            return self.reply() if callable(self.reply) else self.reply

        self.window._confirm = confirm

    def run_(self, work):
        return asyncio.get_event_loop_policy().get_event_loop().run_until_complete(asyncio.wait_for(work, 10))

    def logged(self, kind):
        return [text for _, k, text in self.window.entries if k == kind]

    def test_consent_for_each_receiver_and_kind(self):
        home, cloud = self.settings.providers
        ask = self.window.consent
        self.reply = False
        self.assertFalse(self.run_(ask("actor", cloud)))
        self.assertEqual(self.settings.disclosed, [])
        self.reply = True
        for role in ("actor", "judge", "speech", "speech"):
            self.assertTrue(self.run_(ask(role, cloud)))
        self.assertTrue(self.run_(ask("actor", home)))
        self.assertEqual(self.questions, ["Send pictures to another model?"] * 2 + ["Send your voice?"]
                         + ["Send pictures to another model?"])
        self.assertEqual(Store(self.path, None).settings.disclosed,
                         ["https://cloud.example:443 screenshots", "https://cloud.example:443 voice",
                          "http://127.0.0.1:9 screenshots"])

    def approve(self, act):
        async def both():
            waiting = asyncio.ensure_future(self.window.approve("Click “Send”", ["it may send something"]))
            await asyncio.sleep(.05)
            await act(self.window.approval)
            return await waiting
        return self.run_(both())

    def test_only_a_fresh_yes_counts(self):
        async def early_then_right(approval):
            self.window.decide(True)
            self.window.answered(f"{approval.code} yes")
            while approval.opens == math.inf:
                await asyncio.sleep(.01)
                self.window.decide(True)
            await asyncio.sleep(max(0, approval.opens - monotonic()) + .05)
            self.window.answered("0123 yes")
            self.assertFalse(approval.answer.done())
            APP.activate_action("answer", main.GLib.Variant("s", f"{approval.code} yes"))

        async def late(approval):
            approval.opens, approval.ends = 0, 0
            self.window.decide(True)

        async def quick_no(_approval):
            self.window.decide(False)

        self.assertIs(self.approve(early_then_right), True)
        self.assertIsNone(self.approve(late))
        self.assertIs(self.approve(quick_no), False)
        self.assertIsNone(self.window.approval)

    def speak(self, text, meanwhile=lambda: None):
        async def transcribe(_sound):
            meanwhile()
            return text

        async def both():
            self.window.waiting = asyncio.get_running_loop().create_future()
            question = self.window.waiting
            self.window.client.transcribe = transcribe
            self.window.mic.set_active(True)
            self.window.mic.set_active(False)
            await asyncio.wait({self.window.talking})
            return question.result() if question.done() else None
        return self.run_(both())

    def test_speech_only_answers_its_own_question(self):
        self.assertEqual(self.speak("Yes, the blue one"), "Yes, the blue one")
        self.assertEqual(self.window.entry.get_text(), "")

        def next_question():
            self.window.waiting = asyncio.get_running_loop().create_future()
        self.assertIsNone(self.speak("Yes, the blue one", next_question))
        self.assertFalse(self.window.waiting.done())
        self.assertEqual(self.window.entry.get_text(), "Yes, the blue one")
        self.speak("Stop.", next_question)
        self.assertEqual(self.window.current, "stopped")

    def test_speech_waits_for_the_button_in_step_by_step(self):
        self.settings.mode = "step"
        self.assertIsNone(self.speak("Yes"))
        self.assertEqual(self.window.entry.get_text(), "Yes")

    def test_whole_screen_turned_off_before_sharing(self):
        def turn_off():
            self.settings.whole_screen = False
            self.window._settings_changed()
            return True
        self.reply = turn_off
        with patch.object(main, "Portal", side_effect=AssertionError("must not start")):
            self.assertFalse(self.run_(self.window._open_session("screen")))
        self.assertIsNone(self.window.scope)

    def test_whole_screen_turned_off_while_sharing(self):
        closed = []

        class FakePortal:
            def __init__(self, *_):
                pass

            def bind_shortcuts(self, done):
                done({"stop": "Meta+Backspace"})

            def watch_lock(self, _ready):
                pass  # the desktop's dialog stays open

            def close(self):
                closed.append(True)

        async def both():
            self.window.submit("Do something")
            await asyncio.sleep(.1)
            self.assertEqual(self.window.scope, "screen")
            self.settings.whole_screen = False
            self.window._settings_changed()
            await asyncio.sleep(.05)
        with patch.object(main, "Portal", FakePortal):
            self.run_(both())
        self.assertEqual((closed, self.window.portal, self.window.task), ([True], None, None))
        self.assertIn("Whole-screen control was turned off. Sharing and input are off.", self.logged("session"))

    def test_look_only_interrupts(self):
        reasons = []
        self.window.hands = SimpleNamespace(busy=True, interrupt=reasons.append, stop=lambda: None)
        self.settings.mode = "look"
        self.window._settings_changed()
        self.assertEqual(reasons, ["Look only was turned on."])

    def test_ready_without_a_model(self):
        self.settings.roles["actor"] = []
        self.window.refresh()
        self.assertFalse(self.window.send.get_sensitive())
        self.assertFalse(self.window.submit("Do something"))
        self.assertTrue(self.window.setup_button.get_visible())


if __name__ == "__main__":
    unittest.main()
