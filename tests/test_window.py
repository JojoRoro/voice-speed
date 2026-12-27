"""The real main window with a fake portal, models and microphone. Needs a display: tools/test-window.sh"""

import asyncio
import math
import os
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

from agent import Watch
from store import Choice, Provider, Store

if not Gdk.Display.get_default():
    raise unittest.SkipTest("tools/test-window.sh runs these")
APP = Adw.Application(application_id=main.APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
APP.register(None)
main.prepare(APP)


class FakeRecorder:
    live = speaking = False

    def listen(self, begins, ends, lost):
        self.live, self.begins, self.ends, self.lost = True, begins, ends, lost

    def say(self, begin):
        """Somebody starts or ends to talk while the microphone is left on."""
        self.speaking = begin
        self.begins() if begin else self.ends(b"sound")

    def stop(self):
        sound = b"sound" if self.speaking else None
        self.live = self.speaking = False
        return sound

    cancel = stop


class FakeVault:
    memory, saved = {}, True

    async def get(self, *_):
        return None


class WindowCase(unittest.TestCase):
    """A window with settings that work, and a user who answers every question with `reply`."""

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
        return [text for *_, k, text in self.window.entries if k == kind]


class WindowTests(WindowCase):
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

    def assert_newest_in_view(self):
        """Checks where the entry is really drawn, because the scrollbar alone can be wrong."""
        row, window = self.window.rows.get_last_child(), self.window.scroller

        def hidden():
            drawn = row.compute_bounds(window)[1]
            return drawn.origin.y + drawn.size.height - window.get_height() if drawn.size.height else math.inf

        async def settle():
            for _ in range(30):  # drawing is slow right after the window opens
                await asyncio.sleep(.05)
                if hidden() < 1:
                    break
            await asyncio.sleep(.1)

        self.run_(settle())
        self.assertLess(hidden(), 1)

    def test_the_newest_entry_stays_in_view(self):
        long = "The active tab shows a page about a speech-to-text model with several details. " * 3
        place = self.window.scroller.get_vadjustment()

        async def add(kind, count, text=long):
            for _ in range(count):
                self.window.log(kind, text)
            await asyncio.sleep(.15)

        self.run_(add("request", 1))
        for count in (3, 1, 2, 1):
            self.run_(add("say", count))
            self.assert_newest_in_view()
        self.window.agent = object()  # entries wait for the next state and arrive together with other changes
        self.run_(add("check", 1))
        self.run_(add("done", 1))
        self.window.agent = None
        self.window.preview.set_visible(True)
        self.window.state("idle")
        self.assert_newest_in_view()
        # Someone who reads further up is left alone until the next request.
        place.set_value(0)
        self.run_(add("say", 1))
        self.assertEqual(place.get_value(), 0)
        self.run_(add("request", 1, "Next"))
        self.assert_newest_in_view()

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

    def speak(self, text):
        """Ask a question, record, and return the answer that the question got."""
        async def transcribe(_sound):
            return text

        async def job():
            question = asyncio.ensure_future(self.window._answer())
            await asyncio.sleep(0)
            self.window.client.transcribe = transcribe
            self.window.mic.set_active(True)
            self.window.recorder.say(True)
            self.window.recorder.say(False)
            await asyncio.wait({self.window.talking})
            await asyncio.sleep(0)
            return question.result() if question.done() else None
        return self.run_(job())

    def test_the_microphone_key(self):
        window, on = self.window, []
        for pressed in (True, True, False, True, False, True, False):  # a held key repeats itself
            window._shortcut("talk", pressed)
            on.append((window.recorder.live, window.mic.get_active(), window.bar.mic.get_active()))
        self.assertEqual([all(state) for state in on], [True, True, True, False, False, True, True])
        self.assertEqual([any(state) for state in on], [all(state) for state in on])
        self.settings.roles["speech"] = []
        window._shortcut("talk", True)
        self.assertFalse(window.recorder.live)
        window._shortcut("talk", False)
        window._shortcut("talk", True)  # nothing to turn on
        self.assertFalse(window.mic.get_active())

    def test_the_typing_key(self):
        window, told = self.window, []
        window._shortcut("type", True)
        window._shortcut("type", False)
        self.assertTrue(window.get_focus().is_ancestor(window.entry))
        window.hands = SimpleNamespace(busy=False, interrupt=told.append, stop=lambda: None)
        window.portal = SimpleNamespace(close=lambda: None)
        window.floating = True
        window._compact(True)
        window.task, window.agent = SimpleNamespace(cancel=lambda: None), SimpleNamespace()
        window.state("thinking")
        window.refresh()
        self.assertFalse(window.bar.line.get_visible())
        for busy in (False, True):
            window.hands.busy = busy
            window._shortcut("type", True)
            window._shortcut("type", False)
            self.assertTrue(window.bar.line.get_visible())
            self.assertIn("typing", window.bar.get_title())
        self.assertEqual(told, [main.TYPING])  # only while the agent uses the keyboard
        window.bar.quiet()
        self.assertNotIn("typing", window.bar.get_title())
        window.task = window.agent = window.hands = window.portal = None

    def test_removing_the_speech_model_ends_a_recording(self):
        self.window.mic.set_active(True)
        self.settings.roles["speech"] = []
        self.window._settings_changed()
        self.assertFalse(self.window.recorder.live)
        self.assertFalse(self.window.mic.get_active())

    def open(self, scope, error=None, words="Do something", cut=False):
        """Start a task whose session is open already and whose agent fails or succeeds."""
        closed = []

        class FailingAgent:
            def __init__(_self, *arguments, **_):
                _self.watch, _self.goal, _self.cut, _self.first = Watch(monotonic), arguments[0], cut, len(arguments[-1])
                _self.notes = [*arguments[-1], "Click “Menu”: Done."]
                self.earlier, self.followed = arguments[-1], None

            def wishes(_self):
                return [f"Task: {_self.goal}", *(["The user adds: Only 8 TB"] if cut else [])]

            def follow(_self, other, words):
                _self.goal, self.followed = other.goal, words

            async def run(_self):
                self.assertEqual(self.window.bar.get_visible(), self.window.floating)
                self.assertEqual(self.window.get_visible(), not self.window.floating)
                if error:
                    raise error
                return "It is open"

        async def job():
            self.window.portal = SimpleNamespace(close=lambda: closed.append("portal"))
            self.window.hands = SimpleNamespace(stop=lambda: closed.append("hands"), busy=False, interrupt=lambda _: None)
            self.window.eyes = SimpleNamespace(stop=lambda: closed.append("eyes"))
            self.window.scope = scope
            self.window.submit(words)
            await asyncio.wait({self.window.task})
        with patch.object(main, "Agent", FailingAgent):
            self.run_(job())
        return closed

    def test_errors_close_everything(self):
        for error, words in ((main.ModelError("The server did not accept the key."), "did not accept the key"),
                             (KeyError("a bug"), "inside the app")):
            self.assertEqual(self.open("screen", error), ["hands", "eyes", "portal"])
            self.assertIn(words, self.logged("problem")[-1])
            self.assertEqual(self.logged("session")[-1], "Sharing and input are off.")
            self.assertEqual((self.window.portal, self.window.task, self.window.current), (None, None, "idle"))

    def test_errors_end_a_recording(self):
        self.window.mic.set_active(True)
        self.assertTrue(self.window.recorder.live)
        self.open("screen", main.ModelError("No."))
        self.assertEqual((self.window.recorder.live, self.window.mic.get_active()), (False, False))
        self.assertEqual((self.window.detail_label.get_label()[:17], self.window.current), ("Nothing is shared", "idle"))

    def test_the_next_task_knows_the_earlier_ones(self):
        self.open("screen", main.ModelError("No."))
        self.assertEqual(self.earlier, [])
        self.window.stop("Stopped by you")
        self.open("screen")
        broken = ["Earlier task: Do something", "It ended early, before it was complete.", "Its last steps: Click “Menu”: Done."]
        self.assertEqual(self.earlier, broken)
        self.open("screen")
        self.assertEqual(self.earlier, broken + ["Earlier task: Do something", "Its result: It is open"])
        # Another server never took part in those tasks.
        self.settings.roles["judge"] = [Choice("cloud", "judge")]
        self.open("screen")
        self.assertEqual(self.earlier, [])
        self.settings.roles["judge"] = []
        self.open("screen")
        self.assertEqual(len(self.earlier), 2)
        self.assertIn("Main model eyes at Home, reasoning lowest available.", self.logged("session"))

    def test_the_bar_replaces_the_window_while_sharing(self):
        bar = self.window.bar
        self.assertFalse(bar.get_visible())
        APP.activate_action("floating")
        self.open("screen")
        self.assertEqual((bar.get_visible(), self.window.get_visible()), (True, False))
        self.assertEqual(bar.message.get_label(), "Do something")
        self.assertTrue(bar.line.get_visible())
        bar.full.emit("clicked")
        self.assertTrue(self.window.get_visible())
        self.window.close()  # only the log, because the bar is still there
        self.assertEqual((bar.get_visible(), self.window.get_visible()), (True, False))
        self.assertIsNotNone(self.window.portal)
        bar.stop.emit("clicked")
        self.assertEqual((bar.get_visible(), self.window.get_visible(), self.window.portal), (False, True, None))
        self.open("screen", main.ModelError("No."))
        self.assertEqual((bar.get_visible(), self.window.get_visible()), (False, True))

    def test_clicks_pass_through_the_bar_only_during_an_action(self):
        bar, solid = self.window.bar, []
        bar._region = lambda region: solid.append(region is None)
        self.window._acting(True)  # nothing to do while the bar is hidden
        self.window._compact(True)
        self.assertEqual(solid, [True])
        self.window._acting(True)
        self.window._acting(False)
        self.assertFalse(solid[-1])
        self.run_(asyncio.sleep(.35))
        self.assertTrue(solid[-1])
        self.window._acting(True)
        self.window.stop("Stopped by you")
        self.window._compact(True)
        self.assertTrue(solid[-1])

    def test_the_bar_mirrors_the_window(self):
        bar, window = self.window.bar, self.window
        self.window.state("acting", "Click “Menu”")
        self.assertEqual((bar.orb.get_icon_name(), bar.detail.get_label()), ("input-mouse-symbolic", "Click “Menu”"))
        window.log("say", "I found it")
        window.log("result", "Done.")
        self.assertEqual((bar.message.get_label(), bar.scroller.get_visible()), ("I found it", True))
        window.state("idle")
        bar.mic.set_active(True)
        self.assertTrue(window.recorder.live)
        self.assertEqual(window.title_label.get_label(), "Listening")
        window.state("thinking")
        self.assertEqual(window.title_label.get_label(), "Thinking")
        window.recorder.say(True)
        self.assertTrue(bar.orb.has_css_class("hearing"))
        window.state("checking")  # does not hide that somebody talks
        self.assertEqual((window.current, window.title_label.get_label()), ("checking", "Hearing you"))
        window.recorder.cancel()
        window.task = window.agent = SimpleNamespace(cancel=lambda: None)
        window.refresh()
        self.assertEqual((bar.line.get_visible(), bar.keyboard.get_visible()), (False, True))
        bar.keyboard.set_active(True)
        self.assertTrue(bar.line.get_visible())
        bar.entry.set_text("Later")
        self.assertEqual(window.entry.get_text(), "Later")
        bar.quiet()
        self.assertTrue(bar.line.get_visible())  # never hides words that were not sent
        bar.entry.set_text("")
        self.assertFalse(bar.line.get_visible())
        window.state("paused", "Paused by you.")
        self.assertEqual(bar.pause.get_icon_name(), "media-playback-start-symbolic")
        window.task = window.agent = None

    def test_the_agent_waits_for_the_user(self):
        async def waits(begin, end):
            begin()
            waiting = asyncio.ensure_future(self.window.free())
            await asyncio.sleep(.25)
            self.assertFalse(waiting.done())
            end()
            await asyncio.wait_for(waiting, 1)
        window = self.window
        self.run_(asyncio.wait_for(window.free(), .1))
        self.run_(waits(lambda: window.entry.set_text("No, the"), lambda: window.entry.set_text("")))
        self.run_(waits(lambda: window._touched(.4), lambda: None))
        window.client.transcribe = lambda _sound: asyncio.sleep(.1, "")
        window.mic.set_active(True)
        self.run_(asyncio.wait_for(window.free(), .1))  # the microphone alone is no reason
        self.run_(waits(lambda: window.recorder.say(True), lambda: window.recorder.say(False)))

    def hear(self, *texts):
        """Say something while the microphone is left on."""
        answers = list(texts)

        async def transcribe(_sound):
            await asyncio.sleep(0)
            if isinstance(answers[0], Exception):
                raise answers.pop(0)
            return answers.pop(0)

        async def job():
            self.window.client.transcribe = transcribe
            for _ in texts:
                self.window.recorder.say(True)
                self.window.recorder.say(False)
            while self.window.talking:
                await asyncio.sleep(.01)
        self.run_(job())

    def test_the_microphone_can_be_left_on(self):
        window, told = self.window, []
        window.mic.set_active(True)
        window.hands = SimpleNamespace(interrupt=told.append, stop=lambda: None, obstacle=None, busy=False)
        window.agent = SimpleNamespace(tell=told.append, pause=lambda: told.append("pausing"),
                                       watch=Watch(monotonic))
        window.task = SimpleNamespace(cancel=lambda: told.append("cancelled"))
        window.recorder.say(True)
        self.assertEqual(told, [main.TALKING])  # the hands stop before anything is understood
        window.recorder.speaking = False
        told.clear()
        self.hear("No, the other one", "Thank you.", " ", "and then the last")
        self.assertEqual([t for t in told if t != main.TALKING], ["No, the other one", "and then the last"])
        self.assertEqual((window.recorder.live, self.logged("problem")), (True, []))
        self.hear("Wait!")
        self.assertEqual(told[-1], "pausing")
        # Somebody else was talking. Nothing is sent, and the log does not repeat itself.
        self.assertEqual(window.recorder.margin, 12)
        for _ in range(2):
            window.recorder.begins()
            window.recorder.ends(None)
            window.recorder.missed(14.4)
        self.assertFalse(window.heard or window.talking)
        self.assertEqual(len([t for t in self.logged("timing") if "14 dB quieter" in t]), 1)
        # In step by step mode the button decides.
        self.settings.mode = "step"
        self.hear("Go on")
        self.assertEqual((told[-1], window.entry.get_text()), (main.TALKING, "Go on"))
        self.settings.mode = "supervised"
        self.hear(main.ModelError("Busy.", retry=True), main.ModelError("The key is wrong."))
        self.assertEqual((window.recorder.live, window.mic.get_active()), (False, False))
        self.assertEqual(self.logged("problem"), ["Busy.", "The key is wrong."])
        window.mic.set_active(True)
        self.hear("Stop.")
        self.assertEqual((window.current, window.recorder.live, told[-1]), ("stopped", False, "cancelled"))

    def test_turning_the_microphone_off_sends_the_last_words(self):
        async def job():
            self.window.client.transcribe = lambda _sound: asyncio.sleep(0, "Open it")
            self.window.mic.set_active(True)
            self.window.recorder.say(True)
            self.window.mic.set_active(False)
            await asyncio.wait({self.window.talking})
        self.window.access = False  # nothing starts, so the text stays
        self.run_(job())
        self.assertEqual(self.window.entry.get_text(), "Open it")

    def test_a_lost_microphone(self):
        self.window.mic.set_active(True)
        self.window.recorder.live = False
        self.window.recorder.lost("The microphone is gone.")
        self.assertEqual((self.window.mic.get_active(), self.logged("problem")), (False, ["The microphone is gone."]))

    def test_words_while_the_desktop_asks_what_to_share(self):
        window, told = self.window, []

        async def job(agent):
            window.task = SimpleNamespace(cancel=lambda: None)
            window.client.transcribe = lambda _sound: asyncio.sleep(0, "and close it")
            window.mic.set_active(True)
            window.recorder.say(True)
            window.recorder.say(False)
            await asyncio.sleep(.15)
            self.assertIsNotNone(window.talking)
            window.agent = agent
            window.task = window.task if agent else None
            await asyncio.wait({window.talking})
        self.run_(job(SimpleNamespace(tell=told.append)))
        self.assertEqual((told, window.entry.get_text()), (["and close it"], ""))
        window.agent = None
        window.mic.set_active(False)
        self.run_(job(None))  # cancelled there, so nothing starts by itself
        self.assertEqual((window.task, window.entry.get_text()), (None, "and close it"))

    def test_continue_means_the_unfinished_task(self):
        """A speech model once wrote “Continuó” after a limit, and a new task about nothing opened a new tab."""
        self.open("screen", cut=True)
        self.assertEqual(self.window.unfinished.goal, "Do something")
        self.open("screen", words="Open Spotify", cut=True)  # something else, which also knows what was not finished
        self.assertEqual((self.followed, self.earlier), (None, [
            "Earlier task: Do something", "The user adds: Only 8 TB", "It ended early, before it was complete.",
            "Its last steps: Click “Menu”: Done."]))
        self.open("screen", words="Continuó.")
        self.assertEqual((self.followed, self.window.unfinished), ("Continuó.", None))
        self.assertEqual([note for note in self.window._earlier() if "task" in note], ["Earlier task: Do something", "Earlier task: Open Spotify"])
        self.open("screen", words="Continue")  # nothing is unfinished
        self.assertIsNone(self.followed)
        self.open("screen", main.ModelError("No."))
        self.window.clear()
        self.assertIsNone(self.window.unfinished)
        self.open("screen", main.ModelError("No."))
        self.settings.roles["judge"] = [Choice("cloud", "judge")]  # it never took part in that task
        self.open("screen", words="Continue")
        self.assertIsNone(self.followed)

    def test_a_limit_can_be_answered_by_voice(self):
        window, told = self.window, []

        async def answer(*texts):
            window.agent, window.task = SimpleNamespace(tell=told.append, notes=[]), asyncio.current_task()
            question = asyncio.ensure_future(window.more("40 steps"))
            for text in texts:
                await asyncio.sleep(0)
                self.assertFalse(question.done())
                self.assertTrue(window.submit(text))
            result = await question
            window.agent = window.task = None
            return result
        for texts, goes_on, told_now in ((["Continue."], True, []), (["Yes"], True, []), ([""], True, []), (["No."], False, []),
                                         (["Wait", "Go on please"], True, []), (["Also only 8 TB"], True, ["Also only 8 TB"])):
            told.clear()
            self.assertEqual((self.run_(answer(*texts)), told), (goes_on, told_now), texts)
        self.assertEqual(self.questions, [])
        window.meeting = SimpleNamespace(people=SimpleNamespace(known=[]))
        with patch.object(window, "state"):
            self.assertTrue(self.run_(window.more("40 steps")))
        window.meeting = None
        self.assertEqual(self.questions, ["Limit reached"])

    def test_clear(self):
        window = self.window
        window.refresh()
        self.assertFalse(window.clear_button.get_sensitive())
        self.open("screen")
        self.assertTrue(window.past and window.entries and window.clear_button.get_sensitive())
        window.clear_button.emit("clicked")
        self.assertEqual((len(window.past), window.entries, self.rows(), window.bar.message.get_label()), (0, [], 0, ""))
        self.assertIsNotNone(window.portal)  # sharing goes on
        self.assertEqual((window.current, window.stack.get_visible_child()), ("idle", window.empty))
        self.assertFalse(window.clear_button.get_sensitive())
        self.open("screen")
        self.assertEqual(self.earlier, [])

    def test_the_log_has_exact_times(self):
        window = self.window
        window.log("request", "Open the menu")
        before = monotonic()
        while monotonic() - before < .03:
            pass
        window.client.report("actor", "sent 412 kB to Home, eyes.")
        self.assertRegex(window.log_text(), r"^Voice Speed development, \d{4}-\d\d-\d\d\. .*\n\n"
                         r"\d\d:\d\d:\d\d\.\d{3}  \+0\.000  You: Open the menu\n"
                         r"\d\d:\d\d:\d\d\.\d{3}  \+0\.0[3-9]\d  Timing: Main model: sent 412 kB to Home, eyes\.\n$")

        self.settings.roles["speech"] = [Choice("cloud", "ears")]
        window.mic.set_active(True)
        window.recorder.say(True)
        self.assertEqual(self.logged("timing")[-1], "You started to talk.")

    def test_stopping_comes_before_the_log(self):
        """Whatever goes wrong with the log, sharing and input have ended by then."""
        done = []
        self.window.hands = SimpleNamespace(stop=lambda: done.append("hands"), busy=False)
        self.window.portal = SimpleNamespace(close=lambda: done.append("portal"))
        self.window.agent = SimpleNamespace(watch=SimpleNamespace(summary=lambda: done.append("log") or "Took 1 s"))
        self.window.stop("Stopped by you")
        self.assertEqual((done[0], done[-2:]), ("hands", ["portal", "log"]))

    def test_clear_ends_a_running_task(self):
        window, ended = self.window, []

        class EndlessAgent:
            notes, first, cut = [], 0, False

            def __init__(self, *_, **_more):
                pass

            def wishes(self):
                return ["Task: Do something"]

            async def run(self):
                try:
                    await asyncio.Event().wait()
                finally:
                    ended.append(True)

        async def job():
            window.portal = SimpleNamespace(close=lambda: self.fail("still shared"))
            window.submit("Do something")
            task = window.task
            self.assertFalse(window.clear_button.get_sensitive())  # until the agent works
            await asyncio.sleep(.05)
            window.submit("Clear the context.")
            await asyncio.wait({task})
            window.portal = None
        with patch.object(main, "Agent", EndlessAgent):
            self.run_(job())
        self.assertEqual((ended, len(window.past), window.entries, window.current, window.task),
                         ([True], 0, [], "idle", None))

    def test_new_words_while_an_approval_waits(self):
        told = []
        self.window.agent = SimpleNamespace(tell=told.append)

        def say(text):
            async def act(_approval):
                self.assertTrue(self.window.submit(text))
                await asyncio.sleep(.05)
                if text == "Yes.":
                    self.assertFalse(self.window.approval.answer.done())
                    self.window.decide(False)
            return act
        self.assertIs(self.approve(say("Yes.")), False)
        self.assertEqual((told, self.window.bar.message.get_label()[:17]), ([], "Words never count"))
        self.assertIs(self.approve(say("The other one")), False)
        self.assertEqual(told, ["The other one"])
        self.window.agent = None

    def rows(self):
        return sum(1 for _ in self.window.rows)

    def test_the_log_stands_still_while_the_agent_acts(self):
        """Every change of our own window is a change of the screen that the agent compares."""
        self.window.agent = SimpleNamespace(tell=None)
        before = self.rows()
        self.window.state("thinking")
        self.run_(asyncio.sleep(.2))
        height = self.window.detail_label.get_height()
        self.window.log("action", "Press Ctrl+A")
        self.window.state("waiting", "Press Ctrl+A " * 30)
        self.window.log("decision", "Allowed by you")
        self.window.state("acting", "Press Ctrl+A " * 30)
        self.run_(asyncio.sleep(.1))
        self.assertEqual((self.rows(), self.window.detail_label.get_height()), (before, height))
        self.assertEqual(self.logged("decision"), ["Allowed by you"])
        self.window.state("thinking")
        self.assertEqual(self.rows(), before + 2)
        self.window.agent = None
        self.window.log("session", "Sharing ended.")
        self.assertEqual(self.rows(), before + 3)

    def test_stop_right_after_sharing_closes_the_picture(self):
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        os.set_blocking(read, False)  # fail instead of waiting when the other side stays open

        class QuickPortal:
            def __init__(self, *_, **_more):
                pass

            def bind_shortcuts(self, done):
                done({"stop": "Meta+Backspace"})

            def watch_lock(self, ready):
                asyncio.get_running_loop().call_later(.05, ready)

            def share(_self, _scope, shared):
                shared(write, 1, {"size": (100, 100)})
                self.window.stop("Stopped by the test")  # before the task could take the picture

            def close(self):
                pass

        async def job():
            self.window.submit("Do something")
            await asyncio.wait({self.window.task})
        with patch.object(main, "Portal", QuickPortal):
            self.run_(job())
        self.assertEqual(os.read(read, 1), b"")  # the end, because the other side is closed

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
            def __init__(self, *_, **_more):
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
        self.assertFalse(self.window.share_button.get_sensitive())
        self.assertFalse(self.window.submit("Do something"))
        self.assertFalse(self.window.share())
        self.assertTrue(self.window.setup_button.get_visible())

    def test_share_opens_session_before_any_request(self):
        window, opened = self.window, []

        async def fake_open(scope):
            opened.append(scope)
            window.portal = SimpleNamespace(close=lambda: None)
            window.eyes = SimpleNamespace(stop=lambda: None)
            window.hands = SimpleNamespace(stop=lambda: None, busy=False, interrupt=lambda _: None)
            window.scope = scope
            return True

        window._open_session = fake_open
        window.refresh()
        self.assertTrue(window.share_button.get_visible() and window.share_button.get_sensitive())
        APP.activate_action("floating")

        async def job():
            window.share_button.emit("clicked")
            self.assertFalse(window.share_button.get_sensitive())
            await asyncio.wait({window.task})

        self.run_(job())
        self.assertEqual(opened, ["screen"])
        self.assertIsNotNone(window.portal)
        self.assertIsNone(window.task)
        self.assertEqual((window.current, window.detail_label.get_label()),
                         ("idle", "Still sharing. Press Stop to end it."))
        self.assertFalse(window.share_button.get_visible())
        self.assertTrue(window.stop_button.get_sensitive())
        self.assertEqual((window.bar.get_visible(), window.get_visible()), (True, False))
        # Stopping ends sharing and brings the Share button back.
        window.stop("Stopped by you")
        self.assertIsNone(window.portal)
        self.assertTrue(window.share_button.get_visible() and window.share_button.get_sensitive())

    def test_share_cancelled_and_error(self):
        window = self.window

        async def cancel(_scope):
            return False

        async def fail(_scope):
            raise main.Problem("Start was cancelled")

        async def run_share(opener):
            window._open_session = opener
            window.share_button.emit("clicked")
            await asyncio.wait({window.task})

        self.run_(run_share(cancel))
        self.assertEqual(self.logged("session")[-1], "Cancelled. Nothing was shared.")
        self.assertIsNone(window.portal)
        self.assertTrue(window.share_button.get_visible() and window.share_button.get_sensitive())

        self.run_(run_share(fail))
        self.assertEqual(self.logged("problem")[-1], "Start was cancelled")
        self.assertIsNone(window.portal)
        self.assertTrue(window.share_button.get_visible() and window.share_button.get_sensitive())


if __name__ == "__main__":
    unittest.main()
