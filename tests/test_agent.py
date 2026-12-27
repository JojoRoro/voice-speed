"""The whole loop against a fake model, screen, mouse and user."""

import asyncio
import json
import re
import types
import unittest
from unittest.mock import patch

import agent as module
from agent import Agent, Problem
import hands as hands_module
from hands import Hands, Stopped
from vision import THUMB

SIZE = (1000, 1000)
BLACK = bytes(THUMB[0] * THUMB[1])


class ModelError(Exception):
    pass


class Picture:
    width, height, black, shares = 1000, 1000, False, (1, 1)

    def __init__(self, number, window=0, button=b"\0\0\0\0" * 100, letters=b"\0\0\0\0" * 100, part=.5):
        self.number, self.window, self.button, self.letters, self.part = number, window, button, letters, part

    def thumb(self):
        data = bytearray(BLACK)
        size = int(THUMB[1] * self.part) * THUMB[0]
        data[len(data) - size:] = bytes([self.window]) * size  # brightness of the lower part
        for y in range(10):  # a cell that differs for every picture number
            start = (self.number // 32 % 18 * 10 + y) * THUMB[0] + self.number % 32 * 10
            data[start:start + 10] = b"\xff" * 10
        return bytes(data)

    def patch(self, x, y, width, height):
        return {40: self.button, 20: self.letters}.get(height, bytes([0, 0, 0, 0]) * 100)

    def jpeg(self, longest=1600):
        return b"picture %d" % self.number

    def marked(self, x, y):
        return "marked", x, y

    def closer(self, edges, ring=None):
        return b"closer", (1, .5)

    def framed(self):
        return self.jpeg(), self.shares


class World:
    """Model replies come from a list. Clicks and keys change the picture unless `dead`."""

    def __init__(self, *script, judge=None, planner=None, mode="supervised", look=False, **limits):
        self.script = [s if isinstance(s, str) else json.dumps(s) for s in script]
        self.judge, self.planner = list(judge or ()), planner
        self.events, self.lines, self.stories, self.asked, self.approvals = [], [], [], [], []
        self.spots, self.waits, self.on_free, self.on_quiet, self.talk = [], 0, None, None, False
        self.now, self.dead, self.on_event, self.on_sleep = 0.0, False, None, None
        self.answers, self.decisions, self.focus, self.odd, self.go_on = [], [], False, None, False
        self.latest, self.pointer, self.hidden = Picture(0), (500, 500), True
        self.settings = types.SimpleNamespace(
            mode=mode, max_steps=limits.get("steps", 40), max_minutes=limits.get("minutes", 10),
            max_usd=limits.get("usd", 1), roles={"judge": bool(judge), "planner": bool(planner)})
        self.hands = None if look else Hands(self.send, SIZE, 900, 40, sleep=self.sleep)
        self.agent = Agent("Do it", self, self, self.hands, self, self.settings, clock=lambda: self.now, sleep=self.sleep)

    async def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(seconds)
        await asyncio.sleep(0)

    # mouse and keyboard
    def send(self, method, signature, *values):
        kind = method.removeprefix("Notify")
        if kind == "PointerMotionAbsolute":
            self.pointer = values
            self.hands.seen(values)
        else:
            self.events.append((kind, *values))
            if not self.dead:
                self.latest = Picture(self.latest.number + 1, self.latest.window)
        if self.on_event:
            self.on_event(kind)

    # models
    async def ask(self, role, build=None):
        if build is None:  # the user interface has a method of the same name
            self.asked.append(role)
            return self.answers.pop(0) if self.answers else ""
        messages = await build()
        self.stories.append((role, messages[1]["content"][0]["text"], messages[0]["content"],
                             sum(part["type"] == "image_url" for part in messages[1]["content"])))
        text = {"actor": lambda: self.script.pop(0) if self.script else '{"action":"done","text":"End"}',
                "judge": lambda: self.judge.pop(0) if self.judge else '{"verdict":"progress","reason":"ok"}',
                "planner": lambda: self.planner}[role]()
        return types.SimpleNamespace(text=text, cost=.01)

    # user interface
    def state(self, *_):
        pass

    def spent(self, *_):
        pass

    def log(self, kind, text):
        self.lines.append((kind, text))

    async def approve(self, text, reasons, spot):
        self.spots.append(spot)
        self.approvals.append((text, reasons, len(self.events)))
        return self.decisions.pop(0) if self.decisions else True

    async def paused(self, reason):
        self.lines.append(("paused", reason))

    async def more(self, reached):
        self.asked.append(reached)
        return self.go_on

    async def quiet(self):
        if self.on_quiet:
            self.on_quiet()

    async def free(self):
        self.waits += 1
        if self.on_free:
            self.on_free()

    def speaking(self):
        return self.talk

    def has_focus(self):
        return self.focus

    def unseen(self):
        return self.hidden

    def untypeable(self, text):
        return self.odd

    def run(self):
        loop = asyncio.SelectorEventLoop()
        try:
            with patch.object(module, "_model_error", lambda: ModelError), \
                    patch.object(hands_module, "monotonic", lambda: self.now):
                return loop.run_until_complete(asyncio.wait_for(self.agent.run(), 20))
        finally:
            loop.close()

    def logged(self, kind):
        return [text for k, text in self.lines if k == kind]


def click(x=300, y=400, **more):
    return {"action": "click", "x": x, "y": y, "target": "Button", "risk": "none", **more}


DONE = {"action": "done", "text": "Finished"}
PRESSES = [("PointerButton", 0x110, 1), ("PointerButton", 0x110, 0)]


class ActingTests(unittest.TestCase):
    def test_click_where_the_model_said(self):
        world = World(click(), DONE)
        world.on_event = lambda kind: kind == "PointerButton" and self.assertEqual(world.pointer, (300, 400))
        self.assertEqual(world.run(), "Finished")
        self.assertEqual(world.events, PRESSES)
        self.assertEqual(world.logged("result"), ["Done. The screen changed."])
        self.assertIn("Click “Button”", world.stories[1][1])

    def test_type_after_click(self):
        world = World({"action": "type", "text": "hi", "x": 1, "y": 1, "target": "Name", "risk": "none"}, DONE)
        world.run()
        self.assertEqual(world.events[:3], PRESSES + [("KeyboardKeysym", ord("h"), 1)])

    def test_a_reply_is_never_used_in_part(self):
        world = World("I will click now.", json.dumps(click()) * 2, {**click(), "then": "enter"}, DONE)
        world.run()
        self.assertEqual(world.events, [])
        self.assertIn("could not be used", world.logged("problem")[0])
        self.assertIn("It said: “I will click now.”", world.logged("problem")[0])
        self.assertIn("rejected and nothing happened: The reply has no JSON object. Reply with one JSON object", world.stories[1][1])
        self.assertTrue(any("loop" in t for t in world.logged("problem")))

    def test_look_only(self):
        for world in (World(click(), DONE, look=True), World(click(), DONE, mode="look")):
            self.assertEqual(world.run(), "Finished")
            self.assertEqual((world.events, world.pointer), ([], (500, 500)))
            self.assertIn("You can only look", world.stories[0][2])

    def test_a_question_needs_one_request(self):
        """Nothing can go wrong while looking, so a plain answer counts and no judge delays it."""
        for reply, answer in (("Firefox shows **GitHub**.\n\nIt is a release page.", "Firefox shows GitHub.\n\nIt is a release page."),
                              (json.dumps({"action": "done", "text": "GitHub"}), "GitHub")):
            world = World(reply, judge=['{"verdict":"not done","reason":"never opened"}'] * 3, look=True)
            self.assertEqual(world.run(), answer)
            self.assertEqual((world.logged("done"), world.logged("problem"), world.logged("check")), ([answer], [], []))
            self.assertEqual([role for role, *_ in world.stories], ["actor"])

    def test_a_damaged_action_is_not_an_answer(self):
        world = World('I zoom. {"action":"zoom","x":1', DONE, look=True)
        self.assertEqual(world.run(), "Finished")
        self.assertIn("damaged", world.logged("problem")[0])

    def test_switching_to_look_only_during_a_task(self):
        world = World(click(), click(), DONE)
        world.on_event = lambda kind: kind == "PointerButton" and setattr(world.settings, "mode", "look")
        world.run()
        self.assertEqual(world.events, PRESSES)

    def test_stop_during_a_click(self):
        world = World(click(), click(), DONE)
        world.on_event = lambda kind: kind == "PointerButton" and world.hands.live and world.hands.stop()
        with self.assertRaises(Stopped):
            world.run()
        self.assertEqual(world.events, PRESSES)

    def test_target_changed_since_the_decision(self):
        world = World(click(), DONE)
        with patch.object(module, "changed", return_value=.9):
            world.run()
        self.assertEqual(world.events, [])
        self.assertIn("changed at the target", world.logged("result")[0])

    def test_popup_while_the_pointer_travels(self):
        world, real = World(click(), DONE), module.changed
        with patch.object(module, "changed", lambda a, b: .9 if world.pointer == (300, 400) else real(a, b)):
            world.run()
        self.assertEqual(world.events, [])
        self.assertIn("changed at the target", world.logged("result")[0])

    def test_another_button_at_the_target(self):
        """It is too small to change much of the surroundings."""
        pattern = b"\0\0\0\0\0\xff\0\0" * 50
        for part in ("button", "letters"):
            world = World(click(), DONE)

            def replace(_kind):
                if world.pointer == (300, 400):
                    world.latest = Picture(0, **{part: pattern})
            world.on_event = replace
            world.run()
            self.assertEqual(world.events, [], part)
            self.assertIn("changed at the target", world.logged("result")[0])

    KEY = {"action": "key", "keys": ["a"], "risk": "none"}

    def test_another_window_right_before_a_key(self):
        world = World(self.KEY, DONE)

        def open_window(seconds):
            if seconds == module.DWELL:
                world.latest = Picture(0, window=255)
        world.on_sleep = open_window
        world.run()
        self.assertEqual(world.events, [])
        self.assertIn("Check which window is active", world.logged("result")[0])

    def test_a_video_does_not_block_keys(self):
        world = World(self.KEY, DONE)
        world.on_sleep = lambda _seconds: setattr(world, "latest", Picture(0, window=255 - world.latest.window))
        world.run()
        self.assertEqual(len(world.events), 2)

    def test_a_slow_video_does_not_block_keys_for_long(self):
        """Its cells change too rarely to be noticed at once."""
        for interval in (.3, .5, .8, 1.3):
            world = World(*[self.KEY] * 6, DONE)
            ask = world.ask

            def show(_seconds=0):
                world.latest = Picture(world.latest.number, window=50 * (int(world.now / interval) % 5))

            async def slow_model(role, build=None):
                reply = await ask(role, build)
                await world.sleep(2.1)
                return reply
            world.on_sleep, world.agent.client = show, types.SimpleNamespace(ask=slow_model)
            world.run()
            refused = sum("Check which window" in result for result in world.logged("result"))
            self.assertLessEqual(refused, 2, interval)
            self.assertGreaterEqual(len(world.events), 2 * 4, interval)

    def test_asks_when_everything_moves(self):
        """Then another window could open unnoticed."""
        for action in (self.KEY, {"action": "type", "text": "a", "x": 1, "y": 1, "risk": "none"}):
            world = World(action, DONE)
            world.on_sleep = lambda _seconds: setattr(
                world, "latest", Picture(0, window=255 - world.latest.window, part=1))
            world.decisions = [False]
            world.run()
            self.assertEqual(world.events, [])
            self.assertIn("keeps moving", world.approvals[0][1][0])

    def test_a_mostly_moving_screen_still_shows_another_window(self):
        world = World(self.KEY, DONE)

        def play(seconds):
            shade = 255 - world.latest.window
            world.latest = Picture(0, window=shade, part=1 if seconds == module.DWELL else .7)
        world.on_sleep = play
        world.run()
        self.assertEqual(world.events, [])
        self.assertIn("Check which window", world.logged("result")[0])

    def test_another_window_around_a_line_break(self):
        """A line break inside a text is the same as Enter, and what follows needs the same window."""
        for text, expected in (("test\n", 4), ("a\nb", 2)):
            world = World({"action": "type", "text": text, "risk": "none"}, DONE)

            def open_window(seconds):
                if seconds == .2 and len(world.events) == 2 * expected:
                    world.latest = Picture(world.latest.number, window=255, part=.34)
            world.on_sleep = open_window
            world.run()
            self.assertEqual(len(world.events), 2 * expected, repr(text))
            self.assertIn("up to a line break", world.logged("result")[0])

    def test_another_window_right_before_enter(self):
        world = World({"action": "type", "text": "rm notes", "enter": True, "risk": "none"}, DONE)

        def open_window(seconds):
            if seconds == .2 and world.events:
                world.latest = Picture(world.latest.number, window=255)
        world.on_sleep = open_window
        world.run()
        self.assertEqual(len(world.events), 2 * len("rm notes"))
        self.assertIn("up to a line break", world.logged("result")[0])

    def test_the_mouse_moves_before_a_key(self):
        world = World(self.KEY, DONE)
        world.on_sleep = lambda seconds: seconds == module.DWELL and world.hands.seen((700, 700))
        world.run()
        self.assertEqual((world.events, world.logged("paused")), ([], ["You moved the mouse."]))

    def test_the_mouse_is_free_after_a_refusal(self):
        world = World(self.KEY, self.KEY, DONE)

        def look_elsewhere(seconds):
            if seconds == module.DWELL and not world.logged("result"):
                world.latest = Picture(0, window=255)
            if seconds == module.REST:
                world.hands.seen((700, 700))  # the user reaches for the mouse while nothing happens
        world.on_sleep = look_elsewhere
        world.run()
        self.assertEqual((len(world.events), world.logged("paused")), (2, []))

    def test_step_by_step_is_turned_on_during_an_action(self):
        world = World(click(), DONE)
        world.on_event = lambda _kind: setattr(world.settings, "mode", "step")
        world.run()
        self.assertEqual((world.events, world.logged("paused")), ([], ["The approval mode was changed."]))

    def test_time_runs_out_on_the_way(self):
        world = World(click(), DONE, minutes=1)
        world.on_event = lambda _kind: world.now < 60 and setattr(world, "now", 60)
        self.assertEqual(world.run(), "Stopped at the limit.")
        self.assertEqual(world.events, [])

    def test_an_old_interruption_does_not_stop_a_new_task(self):
        world = World(click(), DONE)
        world.hands.interrupt("You moved the mouse.")
        world.run()
        self.assertEqual(world.events, PRESSES)

    def test_a_dialog_while_typing(self):
        world = World({"action": "type", "text": "a" * 40, "risk": "none"}, DONE)
        shares = iter([0, 0, 0, .9])
        with patch.object(Agent, "_share", lambda *_: next(shares, 0)):
            world.run()
        self.assertEqual(len(world.events), 2 * 24)
        self.assertIn("while typing", world.logged("paused")[0])

    def test_a_dialog_that_fades_in_during_fast_typing(self):
        """Every few letters the screen changes too little to notice, but it adds up."""
        world = World({"action": "type", "text": "a" * 200, "risk": "none"}, DONE)
        world.hands.delay = .001

        def fade(_kind):
            world.latest = Picture(world.latest.number, min(200, len(world.events) // 4))
        world.on_event = fade
        world.run()
        self.assertLess(len(world.events), 2 * 200)
        self.assertIn("while typing", world.logged("paused")[0])

    def test_the_user_takes_the_mouse(self):
        world = World(click(), DONE)

        def pull_away(kind):
            if world.pointer == (300, 400):
                world.pointer = (700, 700)
        world.on_event = pull_away
        world.run()
        self.assertEqual(world.events, [])
        self.assertTrue(world.logged("paused"))

    def test_typing_needs_the_right_window(self):
        world = World({"action": "type", "text": "hi", "risk": "none"}, {"action": "key", "keys": ["a"], "risk": "none"}, DONE)
        world.focus = True
        world.run()
        self.assertEqual(world.events, [])

    def test_untypeable_and_secret_text(self):
        world = World({"action": "type", "text": "漢", "risk": "none"},
                      {"action": "type", "text": "x", "x": 1, "y": 1, "target": "Password", "risk": "none"}, DONE)
        world.odd = "“漢”"
        world.run()
        self.assertEqual(world.events, [])
        self.assertTrue(any("yourself" in question for question in world.asked))

    def test_secrets_are_not_logged(self):
        world = World({"action": "type", "text": "hunter2", "x": 1, "y": 1, "target": "Password", "risk": "none"}, DONE)
        world.run()
        self.assertNotIn("hunter2", str(world.lines) + str(world.stories))


class ApprovalTests(unittest.TestCase):
    def test_nothing_happens_before_the_answer(self):
        world = World(click(risk="send"), DONE)
        world.run()
        (text, reasons, before), = world.approvals
        self.assertEqual((text, before), ("Click “Button” at the left (x 300, y 400)", 0))
        self.assertEqual(world.events, PRESSES)
        self.assertEqual(world.spots, [("marked", 300, 400)])

    def test_no_and_no_answer(self):
        world = World(*[click(risk="send")] * 3, DONE)
        world.decisions = [False, None, False]
        world.answers = ["Use the menu"]
        world.run()
        self.assertEqual(world.events, [])
        self.assertIn("You refused several", world.asked[0])
        self.assertIn("The user says: Use the menu", world.stories[-1][1])

    def test_step_by_step(self):
        world = World(click(), {"action": "move", "x": 1, "y": 1, "target": "a"},
                      {"action": "scroll", "x": 1, "y": 1, "direction": "up"}, DONE, mode="step")
        world.decisions = [False] * 3
        world.run()
        self.assertEqual(len(world.approvals), 3)
        self.assertEqual((world.events, world.pointer), ([], (500, 500)))

    def test_the_judge_can_require_an_approval(self):
        world = World(*[click(n * 100, n * 100) for n in range(1, 7)], DONE,
                      judge=['{"verdict":"risky","reason":"It could send mail"}'])
        world.run()
        self.assertEqual([reasons for _, reasons, _ in world.approvals], [["the judge warns: It could send mail"]])

    OPEN = ({"action": "click", "x": 300, "y": 60, "target": "Address bar", "risk": "unsure"},
            {"action": "type", "text": "example.com"}, {"action": "key", "keys": ["enter"]},
            click(target="Learn more link", risk="unsure"))
    HARMLESS = '{"verdict":"harmless","reason":"ok"}'
    ENTER = {"action": "key", "keys": ["enter"], "risk": "none"}

    def test_yolo_opens_a_link_without_asking(self):
        world = World(*self.OPEN, DONE, mode="yolo")
        world.run()
        self.assertEqual((world.approvals, len(world.events)), ([], 2 + 22 + 2 + 2))
        world = World(*self.OPEN, DONE)
        world.run()
        self.assertEqual(len(world.approvals), 4)

    def test_yolo_lets_the_judge_look_first(self):
        world = World(self.ENTER, DONE, judge=[self.HARMLESS], mode="yolo")
        world.run()
        self.assertEqual((world.approvals, len(world.events)), ([], 2))
        self.assertIn("safety check", world.stories[1][2])
        for reply in ('{"verdict":"ask","reason":"It sends"}', '{"verdict":"progress","reason":""}', "harmless", "{}",
                      '{"verdict":"harmless","reason":"ok","sure":1}', None):
            world = World(self.ENTER, DONE, judge=reply and [reply], mode="yolo")
            world.decisions = [False]
            world.run()
            self.assertEqual((len(world.approvals), world.events), (1, []), reply)

    def test_yolo_asks_before_consequences_whatever_the_judge_says(self):
        world = World(click(risk="send"), DONE, judge=[self.HARMLESS], mode="yolo")
        world.decisions = [False]
        world.run()
        self.assertEqual((len(world.approvals), world.events), (1, []))

    def test_yolo_forgets_the_field(self):
        """Enter is only free right after the text that was written into the field."""
        for between in (click(target="Page"), {"action": "key", "keys": ["tab"], "risk": "none"}):
            world = World(*self.OPEN[:2], between, self.ENTER, DONE, mode="yolo")
            world.run()
            self.assertEqual(len(world.approvals), 1)

    def test_another_mode_while_the_judge_looks(self):
        world = World(self.ENTER, DONE, judge=[self.HARMLESS], mode="yolo")
        ask = world.ask

        async def switch(role, build=None):
            if role == "judge":
                world.settings.mode = "step"
            return await ask(role, build)
        world.ask, world.decisions = switch, [False]
        world.run()
        self.assertEqual((len(world.approvals), world.events), (1, []))


class RecoveryTests(unittest.TestCase):
    def test_stages(self):
        world = World(*[click()] * 9, DONE, planner="Use the keyboard.")
        world.dead = True
        world.answers = ["Leave it"]
        world.run()
        story = world.stories[-1][1]
        notes = ["Look closely", "clearly different method", "Advice from a planner: Use the keyboard.", "You were stuck"]
        self.assertEqual(sorted(notes, key=story.find), notes)
        self.assertIn("I am stuck", world.asked[0])

    def test_done_is_checked(self):
        world = World(click(), DONE, DONE, judge=['{"verdict":"not done","reason":"The form is empty"}',
                                                  '{"verdict":"done","reason":"ok"}'])
        world.run()
        self.assertIn("a check disagrees: The form is empty", world.stories[-2][1])

    def test_a_broken_judge_does_not_stop_the_task(self):
        world = World(DONE, judge=["Looks good to me"])
        self.assertEqual(world.run(), "Finished")
        self.assertIn("could not check", world.logged("problem")[0])

    def test_black_pictures_are_never_sent(self):
        world = World(DONE)
        world.latest.black = True
        with self.assertRaises(Problem):
            world.run()
        self.assertEqual(world.stories, [])

    def test_no_picture(self):
        world = World(DONE)
        world.latest = None
        with self.assertRaises(Problem):
            world.run()

    def test_zoom_lasts_until_the_next_action(self):
        zoom = {"action": "zoom", "x": 100, "y": 100}
        world = World(zoom, "Hm.", {"action": "say", "text": "I see"}, {**zoom, "x": 120}, {"action": "look"}, zoom, click(), DONE)
        world.run()
        self.assertEqual([pictures for *_, pictures in world.stories], [1, 2, 2, 2, 2, 1, 2, 1])
        self.assertNotIn("already had this closer view", world.stories[3][1])
        self.assertIn("already had this closer view", world.stories[4][1])


    def test_click_in_the_closer_view(self):
        inside = click(500, 500, view="closer")  # the lower half of the fake closer view is a black bar
        world = World({"action": "zoom", "x": 100, "y": 100}, inside, inside, DONE)
        world.on_event = lambda kind: kind == "PointerButton" and self.assertEqual(world.pointer, (160, 250))
        world.run()
        self.assertEqual(world.events, PRESSES)
        self.assertIn("no closer view now", world.logged("problem")[0])


class CorrectionTests(unittest.TestCase):
    """The user says or types something while the task runs."""

    def test_a_decision_from_before_is_dropped(self):
        for reply in (click(), DONE):
            world = World(reply, {"action": "done", "text": "Really"})
            ask, told = world.ask, []

            async def slow(role, build=None):
                answer = await ask(role, build)
                if not told:
                    told.append(world.agent.tell("The other tab"))
                return answer
            world.ask = slow
            self.assertEqual(world.run(), "Really")
            self.assertEqual(world.events, [])
            self.assertIn("The user adds: The other tab", world.stories[1][1])
            self.assertIn("Your last reply was dropped, because the user added something", world.stories[1][1])

    def test_words_right_before_an_action(self):
        world = World(click(), DONE)
        world.on_free = lambda: world.waits == 1 and world.agent.tell("The other tab")
        world.run()
        self.assertEqual((world.events, world.waits), ([], 1))
        self.assertIn("Click “Button” at the left was dropped", world.stories[1][1])

    def test_words_instead_of_an_approval(self):
        world = World(click(target="Send"), DONE)

        async def approve(*_):
            world.agent.tell("The other button")
            return False
        world.approve = approve
        world.run()
        self.assertEqual((world.events, world.agent.refused, world.logged("decision")), ([], 0, []))
        self.assertIn("“Send” at the left was dropped", world.stories[1][1])

    def test_words_while_the_judge_looks(self):
        world = World(DONE, DONE, judge=['{"verdict":"done","reason":"ok"}'] * 2)
        ask = world.ask

        async def during(role, build=None):
            if role == "judge" and len(world.stories) == 1:
                world.agent.tell("One more thing")
            return await ask(role, build)
        world.ask = during
        world.run()
        self.assertEqual(world.logged("done"), ["Finished"])
        self.assertEqual([role for role, *_ in world.stories], ["actor", "judge", "actor", "judge"])

    def test_pause_comes_before_the_decided_action(self):
        world = World(click(), DONE)
        world.on_free = world.agent.pause
        world.run()
        self.assertEqual((world.events, world.logged("paused")), ([], ["Paused by you."]))

    def test_new_words_end_the_request_at_once(self):
        for judge in (None, ['{"verdict":"progress","reason":"ok"}']):
            role = "judge" if judge else "actor"
            world = World(DONE, DONE, judge=judge)
            ask, ended = world.ask, []

            async def endless(asked, build=None):
                if asked != role or ended:
                    return await ask(asked, build)
                await build()
                asyncio.get_running_loop().call_soon(world.agent.tell, "The other tab")
                try:
                    await asyncio.Event().wait()
                finally:
                    ended.append(True)
            world.ask = endless
            self.assertEqual(world.run(), "Finished")
            self.assertEqual(ended, [True])
            self.assertIn("The user adds: The other tab\n- What you were about to do was dropped", world.stories[-1][1])
            self.assertFalse(world.agent.cost_known)

    def test_pause_and_words_end_a_wait(self):
        world = World({"action": "wait", "seconds": 10}, {"action": "wait", "seconds": 10}, DONE)
        real = world.agent.sleep

        async def sleep(seconds):
            if seconds == 10:
                (world.agent.tell("Go on") if len(world.stories) == 1 else world.agent.pause())
                await asyncio.Event().wait()
            await real(seconds)
        world.agent.sleep = sleep
        world.run()
        self.assertEqual((len(world.stories), world.logged("paused")), (3, ["Paused by you."]))

    def test_nothing_is_decided_while_the_user_talks(self):
        for reply in (DONE, {"action": "ask", "text": "Which one?"}, {"action": "say", "text": "Now"}, "Hm."):
            world = World(reply, DONE)
            world.on_quiet = lambda: len(world.stories) == 1 and world.agent.tell("The other tab")
            world.run()
            self.assertEqual((len(world.stories), world.asked, world.logged("say"), world.logged("problem")), (2, [], [], []))

    def test_talking_interrupts_without_a_pause(self):
        world = World(click(), click(), DONE)

        def talk(seconds):
            if seconds == module.DWELL and world.waits == 1:
                world.talk = True
                world.hands.interrupt("You started to talk.")
        world.on_sleep = talk
        world.run()
        self.assertEqual((world.events, world.logged("paused")), (PRESSES, []))
        self.assertIn("interrupted. You started to talk.", world.stories[1][1])

    def test_a_step_cut_short_by_words_is_no_failure(self):
        for words, replies in (("That is enough", 2), (None, 3)):  # without words it may just have been a cough
            world = World(click(), DONE, DONE)

            def talk(seconds, world=world, words=words):
                if seconds == module.DWELL and world.waits == 1:
                    world.talk = True
                    world.hands.interrupt("You started to talk.")
                    if words:
                        world.on_quiet = lambda: len(world.stories) == 1 and not world.agent.told and world.agent.tell(words)
            world.on_sleep = talk
            world.run()
            self.assertEqual(len(world.stories), replies)


class TimeTests(unittest.TestCase):
    def test_every_step_is_timed(self):
        world = World(click(), DONE)
        ask = world.ask

        async def slow(role, build):
            reply = await ask(role, build)
            world.now += 2.5  # the model thinks
            return reply
        world.agent.client = types.SimpleNamespace(ask=slow)
        world.run()
        first, starts, took, second = world.logged("timing")
        self.assertEqual((first, starts), ("Step 1 begins.", "The action starts at x 300, y 400 of 1000."))
        pattern = r"It took ([\d.]+) s: ([\d.]+) s before the input, 0\.03 s input, ([\d.]+) s watching the screen\."
        total, before, after = (float(n) for n in re.fullmatch(pattern, took).groups())
        self.assertAlmostEqual(total, before + .03 + after, delta=.02)
        whole = float(re.fullmatch(r"Step 2 begins\. The one before took ([\d.]+) s\.", second)[1])
        self.assertTrue(total + 2.5 <= whole < total + 3.5)
        kinds = [kind for kind, text in world.lines]
        self.assertEqual(kinds[:5], ["timing", "action", "timing", "result", "timing"])

        summary = world.agent.watch.summary()
        self.assertRegex(summary, r": 5\.00 s waiting for models, [\d.]+ s acting, 0\.15 s taking pictures\b")
        whole, *parts = (float(n) for n in re.findall(r"([\d.]+) s\b", summary))
        self.assertAlmostEqual(whole, sum(parts), delta=.03)
        self.assertAlmostEqual(whole, world.now, delta=.01)

    def test_interruptions_and_waiting(self):
        world = World(click(), DONE)
        ask = world.ask

        async def slow(role, build):
            reply = await ask(role, build)
            if len(world.stories) == 1:
                world.now += 1.5
                world.agent.tell("Wait, the other one")
                await asyncio.sleep(1)
            return reply
        world.agent.client = types.SimpleNamespace(ask=slow)

        def talking():
            if len(world.stories) == 2:
                world.now += .4
        world.on_quiet = talking
        world.run()
        lines = world.logged("timing")
        self.assertIn("The request was dropped after 1.50 s, because you said something new.", lines)
        self.assertIn("Waited 0.40 s until you were done.", lines)
        self.assertIn("s waiting for you", world.agent.watch.summary())

    def test_an_interrupted_action_is_timed(self):
        world = World(click(), DONE)
        world.on_sleep = lambda seconds: seconds == module.DWELL and world.waits == 1 and world.hands.interrupt("You moved the mouse.")
        world.run()
        self.assertRegex(" ".join(world.logged("timing")), r"The action was interrupted\. You moved the mouse\. "
                         r"It took [\d.]+ s: [\d.]+ s before the input, 0\.00 s input\. ")


class SpeedTests(unittest.TestCase):
    """Faster steps must not hide another window."""
    KEY = ActingTests.KEY

    def second_step(self, hidden, while_thinking):
        world = World(click(), self.KEY, DONE)
        world.hidden, world.dead = hidden, True
        ask = world.ask

        async def slow(role, build=None):
            reply = await ask(role, build)
            for _ in range(10):
                await world.sleep(.1)
                if len(world.stories) == 2:
                    while_thinking(world)
            return reply
        world.agent.client = types.SimpleNamespace(ask=slow)
        world.run()
        return world

    def test_a_window_that_fades_in_while_the_model_thinks(self):
        for hidden in (True, False):
            def fade(world):
                world.latest = Picture(0, window=min(world.latest.window + 40, 240))
            world = self.second_step(hidden, fade)
            self.assertEqual(world.events, PRESSES)
            self.assertIn("Check which window", world.logged("result")[1])
            world = self.second_step(hidden, lambda world: None)
            self.assertEqual(len(world.events), 4)

    def test_no_wait_between_an_action_and_the_next_picture(self):
        for hidden, seconds in ((True, "0.15"), (False, "0.30")):  # only the first step has to watch the screen first
            world = World(click(), DONE)
            world.hidden = hidden
            world.run()
            self.assertIn(f"{seconds} s taking pictures", world.agent.watch.summary())

    def after_click(self, change):
        world = World(click(), DONE)
        world.dead, times = True, []

        def play(_seconds):
            if len(world.events) == 2:
                times.append(world.now)
                change(world, world.now - times[0])
        world.on_sleep = play
        world.run()
        return float(re.search(r"([\d.]+) s watching", " ".join(world.logged("timing")))[1])

    def test_the_wait_ends_when_the_screen_is_calm(self):
        def menu(world, since):
            if since < .1:
                world.latest = Picture(0, window=255)
        def button(world, since):
            if since < .1:
                world.latest = Picture(1)
        def slow_page(world, since):
            world.latest = Picture(0, window=255 if since > .4 else 0)
        def video(world, since):
            world.latest = Picture(0, window=255 - world.latest.window)
        self.assertLess(self.after_click(menu), .25)
        for change, seconds in ((button, .3), (lambda *_: None, .5), (slow_page, .55), (video, 1.2)):
            self.assertAlmostEqual(self.after_click(change), seconds, delta=.06, msg=change.__name__)

    def test_a_video_that_the_last_click_started_does_not_block_a_key(self):
        world = World(click(), self.KEY, DONE)

        def play(_seconds):
            if len(world.events) >= 2:
                world.latest = Picture(0, window=255 - world.latest.window)
        world.on_sleep = play
        world.run()
        self.assertEqual(len(world.events), 4)

    def test_the_agent_goes_on_while_the_judge_checks(self):
        world = World(*[click(n * 100, n * 100) for n in range(1, 8)], DONE, judge=["unused"])
        ask, going = world.ask, []

        async def judge(role, build=None):
            if role == "judge" and not going:
                going.append(len(world.events))
                await build()
                while len(world.events) < 12:  # after the sixth click
                    await asyncio.sleep(0)
                return types.SimpleNamespace(text='{"verdict":"risky","reason":"It could send mail"}', cost=.02)
            return await ask(role, build)
        world.ask = judge
        world.run()
        self.assertEqual(going, [10])
        self.assertEqual([(reasons, events) for _, reasons, events in world.approvals],
                         [(["the judge warns: It could send mail"], 12)])

    def test_a_check_ends_with_the_task(self):
        world = World(*[click(n * 100, n * 100) for n in range(1, 6)], DONE, judge=["unused"])
        ask, checks = world.ask, []

        async def endless(role, build=None):
            if role == "judge":
                await asyncio.Event().wait()
            if world.agent.checking:
                checks.append(world.agent.checking)
                raise Problem("The end")
            return await ask(role, build)
        world.ask = endless
        with self.assertRaises(Problem):
            world.run()
        self.assertTrue(checks[0].cancelling())
        self.assertEqual((world.agent.checking, world.agent.cost_known), (None, False))

    def test_a_black_bar_beside_the_screen(self):
        world = World(click(450, 400), {"action": "zoom", "x": 900, "y": 500}, click(950, 500), DONE)
        with patch.object(Picture, "shares", (.9, 1)):
            world.on_event = lambda kind: kind == "PointerButton" and self.assertEqual(world.pointer, (500, 400))
            world.run()
        self.assertEqual(world.events, PRESSES)
        self.assertIn("The mouse pointer is at x 450, y 500", world.stories[0][1])
        self.assertIn("black bar", world.logged("problem")[0])
        self.assertAlmostEqual(world.agent.shares[0][0], .9)

    def test_replace_selects_the_line_first(self):
        field = {"action": "type", "text": "8", "x": 1, "y": 1, "target": "From", "risk": "none"}
        for more, presses in (({}, 1), ({"replace": False}, 1), ({"replace": True}, 3)):
            world = World({**field, **more}, DONE)
            with patch.object(Picture, "patch", lambda self, *_: bytes([0, self.number * 9, 0, 0]) * 100):
                world.run()
            self.assertEqual(world.events[:-2], PRESSES * presses, more)

    def test_replace_never_types_into_another_field(self):
        """When the click missed, the keyboard still belongs to the field from before."""
        world = World({"action": "type", "text": "8", "x": 1, "y": 1, "target": "From", "risk": "none", "replace": True}, DONE)
        world.dead = True
        world.run()
        self.assertEqual(world.events, PRESSES * 3)
        self.assertIn("Not typed: nothing was selected", world.logged("result")[0])
        self.assertEqual(world.stories[1][3], 2)

    def test_a_click_without_effect_shows_where_it_landed(self):
        rings = []

        def closer(_self, edges, ring=None):
            rings.append((edges, ring))
            return b"closer", (1, 1)
        world = World(click(), click(320, 400), {"action": "zoom", "x": 9, "y": 9}, DONE)
        world.dead = True
        with patch.object(Picture, "closer", closer):
            world.run()
        self.assertEqual(rings[:3], [((140, 275, 460, 525), (300, 400)), ((160, 275, 480, 525), (320, 400)), ((0, 0, 320, 250), None)])


class LargeScreenTests(unittest.TestCase):
    WINDOW = {"action": "zoom", "x": 340, "y": 0, "to_x": 660, "to_y": 1000}

    def play(self, *script, size=(5120, 1440), dead=False, **more):
        """Returns the world and, for each request, the edges of the closer view."""
        views = []

        def closer(_self, edges, ring=None):
            views.append(tuple(round(edge) for edge in edges))
            return b"closer", (1, 1)
        world = World(*script, **more)
        if world.hands:
            world.hands.width, world.hands.height = size
        world.size, world.dead, real = size, dead, world.agent._actor_messages
        world.send_real, world.views, world.texts = world.send, [], []

        def send(method, signature, *values):
            world.send_real(method, signature, *values)
            if method == "NotifyPointerMotionAbsolute":
                world.pointer = values[0] / size[0] * 1000, values[1] / size[1] * 1000
        if world.hands:
            world.hands._send = send

        async def messages():
            count, result = len(views), await real()
            world.views.append(views[-1] if len(views) > count else None)
            world.texts.append(" ".join(part.get("text", "") for part in result[1]["content"]))
            return result
        world.agent._actor_messages = messages
        with patch.object(Picture, "width", size[0]), patch.object(Picture, "height", size[1]), patch.object(Picture, "closer", closer):
            world.run()
        return world

    def test_one_zoom_to_a_window_lasts(self):
        world = self.play(self.WINDOW, click(500, 500, view="closer"), click(100, 100, view="closer"), {"action": "look"}, DONE)
        window = (275, 0, 725, 1000)  # as high as the screen, and in the shape of what the model sees
        self.assertEqual(world.views, [None, window, window, window, window])
        self.assertEqual(len(world.events), 4)
        self.assertIn("very large", world.texts[0])
        self.assertNotIn("very large", world.texts[1])
        self.assertIn("You keep it", world.texts[1])

    def test_an_action_elsewhere_ends_it(self):
        world = self.play(self.WINDOW, click(20, 980), DONE)
        self.assertEqual((world.views[1] is None, world.views[2], len(world.events)), (False, None, 2))

    def test_a_menu_elsewhere_ends_it(self):
        world = World()
        real = module.cells
        corner = {(x, y) for x in range(5) for y in range(12, 18)}
        with patch.object(module, "cells", lambda a, b: corner if real(a, b) else set()):
            world = self.play(self.WINDOW, {"action": "key", "keys": ["f1"], "risk": "none"}, DONE)
        self.assertEqual(world.views[2], None)

    def test_a_closer_look_at_a_point_leaves_its_surroundings_in_view(self):
        world = self.play({"action": "zoom", "x": 500, "y": 500}, click(500, 500, view="closer"), DONE)
        self.assertEqual(world.views, [None, (422, 326, 578, 674), (383, 240, 617, 760)])
        # Within a window, the window comes back.
        world = self.play(self.WINDOW, {"action": "zoom", "x": 500, "y": 500}, click(500, 500, view="closer"), DONE)
        self.assertEqual(world.views[1:], [(275, 0, 725, 1000), (422, 326, 578, 674), (275, 0, 725, 1000)])

    def test_small_screens_stay_as_they_were(self):
        for size in ((1280, 800), (1366, 768), (1600, 1000)):
            world = self.play({"action": "zoom", "x": 500, "y": 500}, click(500, 500, view="closer"), DONE, size=size)
            self.assertEqual((world.views[0], world.views[2]), (None, None), size)
            self.assertNotIn("very large", " ".join(world.texts))
        self.assertEqual(self.play({**self.WINDOW, "x": 0, "to_x": 950}, DONE, size=(1920, 1080)).views, [None, None])
        self.assertNotIn("very large", self.play(DONE, size=(1920, 1080)).texts[0])

    def test_a_new_window_counts_as_much_as_on_a_normal_screen(self):
        world = World()
        dialog = {(x, y) for x in range(4) for y in range(3)}
        world.agent.restless = set()
        picture = types.SimpleNamespace(thumb=lambda: b"")
        for size, noticed in (((5120, 1440), True), ((1920, 1200), False)):
            world.hands.width, world.hands.height = size
            with patch.object(module, "cells", return_value=dialog):
                self.assertEqual(world.agent._share(picture, picture) > module.FEW, noticed)

    def test_zooming_takes_no_time_and_no_steps(self):
        zoom = {"action": "zoom", "x": 100, "y": 100}
        world = World(zoom, zoom, click(), DONE, steps=2)
        self.assertEqual(world.run(), "Finished")
        world = World(zoom, DONE)
        world.run()
        self.assertLess(world.now, .5)
        world = World(*[zoom] * 9, steps=2)  # but not endlessly
        world.run()
        self.assertEqual((world.asked, len(world.stories)), (["2 steps"], 5))


class LimitTests(unittest.TestCase):
    def test_going_on_with_an_unfinished_task(self):
        world = World(click(), DONE, steps=1)
        world.agent.tell("Only 8 TB and more")
        self.assertEqual((world.run(), world.agent.cut), ("Stopped at the limit.", True))
        self.assertEqual(world.agent.wishes(), ["Task: Do it", "The user adds: Only 8 TB and more"])
        again = World(DONE)
        again.agent.goal = "Continuó."
        again.agent.follow(world.agent, "Continuó.")
        self.assertEqual((again.run(), again.agent.cut), ("Finished", False))
        story = again.stories[0][1]
        self.assertTrue(story.startswith("Task from the user: Do it\n"))
        for part in ("Only 8 TB and more", "Click “Button”", "interrupted here", "The user says: Continuó."):
            self.assertIn(part, story)
        self.assertEqual(again.agent.wishes()[1:], ["The user adds: Only 8 TB and more", "The user says: Continuó."])

    def test_limits(self):
        look = {"action": "look"}
        for limits, reached in (({"steps": 2}, "2 steps"), ({"usd": .02}, "$0.02")):
            world = World(*[look] * 9, **limits)
            self.assertEqual(world.run(), "Stopped at the limit.")
            self.assertEqual((world.asked, len(world.stories)), ([reached], 2))
        world = World(*[{"action": "wait", "seconds": 10}] * 20, minutes=1)
        world.run()
        self.assertEqual((world.asked, len(world.stories)), (["1 minutes"], 6))

    def test_an_expensive_reply_is_not_acted_on(self):
        world = World(click(), DONE, usd=.005, judge=["{}"])
        self.assertEqual(world.run(), "Stopped at the limit.")
        self.assertEqual((world.events, len(world.stories)), ([], 1))

    def test_continue(self):
        world = World(*[{"action": "look"}] * 3, DONE, steps=2)
        world.go_on = True
        self.assertEqual(world.run(), "Finished")
        self.assertEqual(world.asked, ["2 steps"])

    def test_waiting_for_the_user_costs_no_time(self):
        world = World(click(risk="send"), {"action": "look"}, DONE, minutes=1)

        async def slow(text, reasons, spot):
            world.now += 600
            return True
        world.approve = slow
        self.assertEqual(world.run(), "Finished")

    def test_long_questions_do_not_hide_the_answer(self):
        world = World({"action": "ask", "text": "a" * 900}, *[{"action": "look"}] * 25, DONE)
        world.answers = ["Blue " + "b" * 700]
        world.run()
        self.assertIn("The user answered: Blue " + "b" * 700, world.stories[-1][1])

    def test_the_user_adds_something(self):
        world = World({"action": "look"}, DONE)
        world.agent.tell("Use the second one")
        world.run()
        self.assertIn("The user adds: Use the second one", world.stories[0][1])


if __name__ == "__main__":
    unittest.main()
