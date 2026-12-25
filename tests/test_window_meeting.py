"""The workspace, the conference and the instructions in the real main window. See test_window.py"""

import asyncio
import json
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
import unittest

from tests import test_window as base  # skips when there is no display
import main
from hands import Hands
from meeting import Person
from store import Choice, Rules, Store
from workspace import Workspace


class MeetingWindowTests(base.WindowCase):
    def shared(self, scope="workspace"):
        """As if this were shared."""
        window = self.window
        window.portal, window.scope = SimpleNamespace(close=lambda: None), scope
        window.hands = Hands(lambda *_: None, (1000, 800), 900, 40)
        return window

    def test_the_agent_cannot_reach_this_window_from_the_workspace(self):
        window = self.shared()
        window.floating = True
        window._compact(True)
        self.assertTrue(window.get_visible() and not window.bar.get_visible())
        window.is_active = lambda: True
        self.assertFalse(window.has_focus())
        window._touched(15)  # the user types here, which does not disturb the agent there
        began = monotonic()
        self.run_(window.free())
        self.assertLess(monotonic() - began, 1)
        window.scope = "screen"
        self.assertTrue(window.has_focus())

    def test_the_workspace_needs_the_start_script(self):
        folder = Path(self.path).parent
        self.window.workspace = Workspace(folder)
        self.window.scope_choice.set_selected(2)
        self.assertEqual(self.window.scope_choice.get_selected(), 0)
        with self.assertRaises(main.Problem):
            self.run_(self.window._open_session("workspace"))
        (folder / "launcher").touch()
        self.window.scope_choice.set_selected(2)
        self.assertEqual(self.window.scope_choice.get_selected(), 2)
        self.settings.whole_screen = False  # the workspace does not need it
        self.window._settings_changed()
        self.assertEqual(self.window.scope_choice.get_selected(), 2)

    def test_opening_the_workspace(self):
        folder = Path(self.path).parent
        workspace = Workspace(folder)
        with self.assertRaises(RuntimeError):
            self.run_(workspace.enter())
        (folder / "launcher").touch()

        async def script():
            while not (folder / "want").exists():
                await asyncio.sleep(.01)
            (folder / "failed").touch()

        async def both():
            return await asyncio.gather(workspace.enter(), script())

        with self.assertRaisesRegex(RuntimeError, "did not open"):
            self.run_(both())
        self.assertFalse((folder / "want").exists())

    def conference(self, *replies, command="everyone"):
        """A conference where the listener model and the agent are played by the test."""
        window = self.shared("screen")
        self.settings.command = command
        self.settings.roles["speakers"] = [Choice("cloud", "ears")]
        replies = [json.dumps({"do": reply}) for reply in replies]

        async def ask(role, build):
            build()
            return SimpleNamespace(text=replies.pop(0) if replies else '{"do":[]}', cost=.001)

        async def one_task(goal):
            self.goals.append(goal)
            return await self.result

        self.goals, self.result = [], asyncio.get_event_loop_policy().get_event_loop().create_future()
        window.client.ask, window._one_task = ask, one_task
        self.assertTrue(window.start_meeting())
        self.run_(asyncio.sleep(.1))
        self.addCleanup(lambda: window.stop("End of the test"))
        return window

    def test_a_conference(self):
        window = self.conference([{"act": "queue", "task": "Open the budget", "lines": [1]}],
                                 [{"act": "queue", "task": "Open the calendar", "lines": [2]}])
        self.assertEqual(self.questions, ["Does everybody know?"])
        self.assertTrue(window.recorder.live)
        self.assertIsNone(window.recorder.margin)
        self.assertEqual(window.title_label.get_label(), "Listening to the conference")
        window.view.set_active_name("conference")
        window.entry.set_text("Open the budget")
        window._submitted()
        self.run_(asyncio.sleep(.1))
        self.assertIn("Open the budget", self.goals[0])
        # People talk all the time, and that must not stop the agent.
        window.recorder.say(True)
        self.assertIsNone(window.hands.obstacle)
        self.assertFalse(window.speaking())
        window.meeting.write("then the calendar")
        self.run_(asyncio.sleep(.1))
        view = window.conference
        self.assertEqual([job.state for job in window.meeting.jobs], ["running", "waiting"])
        self.assertTrue(view.tasks.get_visible() and view.live.get_visible() and not view.empty.get_visible())
        self.result.set_result("It is open.")
        self.run_(asyncio.sleep(.1))
        self.assertEqual([job.state for job in window.meeting.jobs], ["done", "done"])
        window.stop("Stopped by you")
        self.assertIsNone(window.meeting)
        self.assertEqual((window.recorder.live, window.recorder.margin), (False, 12))
        self.assertTrue(view.live.get_visible())  # the conversation can still be read and saved

    def test_stop_in_a_conference_keeps_it_going(self):
        window = self.conference([{"act": "queue", "task": "A", "lines": [1]}])
        window.meeting.write("do a")
        self.run_(asyncio.sleep(.1))
        task = window.task
        window.meeting.write("Stop!")
        self.run_(asyncio.sleep(.1))
        self.assertTrue(task.cancelled() and window.meeting and window.portal and window.recorder.live)
        self.assertEqual(window.hands.obstacle, "Stopped in the conference.")

    def test_people_in_a_conference(self):
        window = self.conference([{"act": "queue", "task": "A", "lines": [1]}], [{"act": "queue", "task": "A", "lines": [1]}],
                                 command="chosen")
        bob, other = Person("Person 1"), Person("Person 2")
        window.meeting.people.known += [bob, other]
        window.meeting._add(bob, "do a")
        self.run_(asyncio.sleep(.1))
        view = window.conference
        self.assertEqual(self.goals, [])
        _, allow = view._rows[1]
        self.assertTrue(allow.get_visible())
        self.assertFalse(view._chips[bob].mark.get_visible())
        allow.emit("clicked")
        self.run_(asyncio.sleep(.1))
        self.assertEqual(len(self.goals), 1)
        self.assertTrue(view._chips[bob].mark.get_visible() and view._chips[bob].may.get_active())
        self.assertFalse(allow.get_visible())
        window.meeting.rename(other, "person 1")
        self.run_(asyncio.sleep(.05))
        self.assertEqual(list(view._chips), [bob])

    def test_the_bar_can_replace_the_window_in_the_workspace(self):
        window = self.shared()
        bar, solid = window.bar, []
        window.refresh()
        self.assertFalse(window.shrink.get_visible())  # without start.sh nothing keeps the bar in view
        window.floating = True
        window.refresh()
        self.assertTrue(window.shrink.get_visible())
        window.shrink.emit("clicked")
        self.assertEqual((bar.get_visible(), window.get_visible()), (True, False))
        self.assertTrue(Store(self.path, None).settings.only_bar)
        bar._region = lambda region: solid.append(region is None)
        window._acting(True)  # the agent's clicks land in the workspace, so the user can use the bar meanwhile
        self.assertNotIn(False, solid[:1])
        bar.full.emit("clicked")
        self.assertEqual((bar.get_visible(), window.get_visible()), (False, True))
        self.assertFalse(Store(self.path, None).settings.only_bar)
        window._compact(True)  # at the start of the next task
        self.assertFalse(bar.get_visible())
        window.scope = "screen"
        window._compact(True)
        bar.full.emit("clicked")
        self.assertTrue(bar.get_visible() and window.get_visible())
        window.shrink.emit("clicked")
        self.assertTrue(bar.get_visible() and not window.get_visible())
        self.assertFalse(Store(self.path, None).settings.only_bar)

    def test_a_conference_with_only_the_bar(self):
        window = self.conference([{"act": "queue", "task": "Open the budget", "lines": [1]},
                                  {"act": "queue", "task": "Open the calendar", "lines": [1]},
                                  {"act": "queue", "task": "Open the mail", "lines": [1]}],
                                 [{"act": "queue", "task": "Close it", "lines": [2]}],
                                 [{"act": "queue", "task": "Close it", "lines": [2]}], command="chosen")
        bar, faces = window.bar, window.bar.faces
        window._compact(True)
        self.assertTrue(faces.get_visible() and not bar.line.get_visible() and not bar.clear.get_visible())
        self.assertIn("People appear here", faces.next.get_label())
        ann, bob = Person("Ann", may=True), Person("Bob")
        window.meeting.people.known += [ann, bob]
        window.meeting._add(ann, "open the budget, the calendar and the mail")
        self.run_(asyncio.sleep(.1))
        window.state("thinking")
        self.assertEqual(bar.title.get_label(), "Open the budget")
        self.assertEqual(faces.next.get_label(), "Next: Open the calendar · 1 more")
        self.assertTrue(faces._faces[ann].has_css_class("last") and faces._faces[ann].tick.get_visible())
        self.assertTrue(faces._faces[bob].has_css_class("blocked") and not faces.asked.get_visible())
        window.state("asking")
        self.assertEqual(bar.title.get_label(), "Waiting for your answer")
        # Somebody who may not is refused, and allowed right there.
        window.meeting._add(bob, "close it")
        self.run_(asyncio.sleep(.1))
        self.assertEqual((faces.asked.get_visible(), faces.words.get_label()), (True, "Bob: “close it”"))
        self.assertTrue(faces._faces[bob].has_css_class("last") and not faces._faces[ann].has_css_class("last"))
        faces.allow.emit("clicked")  # too early, it could have been meant for somebody else
        self.assertFalse(bob.may)
        faces._since -= 1
        faces.allow.emit("clicked")
        self.run_(asyncio.sleep(.1))
        self.assertTrue(bob.may and not faces.asked.get_visible())
        self.assertEqual([job.goal for job in window.meeting.waiting][-1], "Close it")
        faces._faces[bob].emit("clicked")
        self.assertFalse(bob.may)
        # Only this task ends. The next one starts.
        self.assertTrue(bar.skip.get_visible())
        bar.skip.emit("clicked")
        self.result = asyncio.get_event_loop_policy().get_event_loop().create_future()
        self.run_(asyncio.sleep(.1))
        self.assertEqual([job.state for job in window.meeting.jobs][:2], ["stopped", "running"])
        self.settings.command = "everyone"
        window.meeting.people.known += [Person(f"Guest {number}") for number in range(6)]
        window.changed()
        self.run_(asyncio.sleep(.05))
        self.assertFalse(faces._faces[bob].get_sensitive() or faces._faces[bob].has_css_class("blocked"))
        self.assertEqual((len(faces._faces), faces.others.get_label()), (6, "+2"))
        window.stop("Stopped by you")
        self.run_(asyncio.sleep(.5))
        self.assertFalse(faces.get_visible() or bar.skip.get_visible())
        self.assertEqual(bar.body.get_size_request()[0], 460)

    def test_a_conference_needs_a_model_that_tells_people_apart(self):
        self.settings.roles["speakers"] = []
        self.settings.command = "chosen"
        self.window.open_settings = lambda *_, page=None: self.questions.append("settings")
        self.assertFalse(self.window.start_meeting())
        self.settings.command = "everyone"
        self.assertIsNone(self.window.meeting_problem())
        self.reply = False  # not everybody agrees
        self.assertTrue(self.window.start_meeting())
        self.run_(asyncio.sleep(.1))
        self.assertEqual(self.questions, ["settings", "Does everybody know?"])
        self.assertTrue(self.window.meeting is None and not self.window.recorder.live and not self.window.task)

    def test_the_conversation_goes_to_the_listener_only_after_a_question(self):
        cloud = self.settings.providers[1]
        self.assertTrue(self.run_(self.window.consent("listener", cloud)))
        self.assertTrue(self.run_(self.window.consent("speakers", cloud)))
        self.assertEqual(self.questions, ["Send the conversation to a model?", "Send your voice?"])
        self.assertEqual(self.settings.disclosed, ["https://cloud.example:443 conversation", "https://cloud.example:443 voice"])

    def test_instructions_in_the_main_window(self):
        self.settings.rules = [Rules("House", "Use Firefox"), Rules("Room", "Hurry", on=False, where="workspace")]
        button = self.window.rules
        button.refresh()
        self.assertEqual(button.get_label(), "Instructions: 1")
        button._fill()
        row = button.rows.get_row_at_index(1)
        row.set_active(True)
        self.assertEqual(button.get_label(), "Instructions: 2")
        self.assertTrue(Store(self.path, None).settings.rules[1].on)


if __name__ == "__main__":
    unittest.main()
