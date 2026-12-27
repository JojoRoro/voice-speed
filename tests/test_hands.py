import asyncio
import unittest
from unittest.mock import patch

import hands
from hands import RIGHT, Hands, Stopped, TakenOver

DOWN, UP = 1, 0


async def soon(_seconds):
    await asyncio.sleep(0)


class HandsTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.enterContext(patch.object(hands, "monotonic", lambda: self.now))
        self.sent = []
        self.hands = Hands(self.send, (1000, 500), 900, 40, sleep=soon)
        self.loop = asyncio.SelectorEventLoop()
        self.addCleanup(self.loop.close)
        self.prompt = True  # the desktop reports each movement at once
        self.after = None  # (number of events, what then happens)

    def send(self, method, signature, *values):
        self.sent.append((method.removeprefix("Notify"), *values))
        if "Motion" in method and self.prompt:
            self.hands.seen(values)
        if self.after and len(self.sent) == self.after[0]:
            self.after[1]()

    def run_(self, coroutine):
        return self.loop.run_until_complete(coroutine)

    def pressed(self):
        down = []
        for method, *values in self.sent:
            if method in ("PointerButton", "KeyboardKeysym"):
                down.append(values[0]) if values[1] else down.remove(values[0])
        return down

    def test_travel(self):
        self.run_(self.hands.travel((900, 100)))
        self.assertGreater(len(self.sent), 20)
        self.assertEqual(self.sent[-1], ("PointerMotionAbsolute", 900, 100))
        self.assertTrue(all(0 <= x < 1000 and 0 <= y < 500 for _, x, y in self.sent))
        for outside in ((1000, 1), (1, 500), (-1, 1)):
            with self.assertRaises(ValueError):
                self.run_(self.hands.travel(outside))

    def test_the_fastest_pace(self):
        pauses = []

        async def sleep(seconds):
            pauses.append(seconds)
        fast = Hands(self.send, (6000, 500), 5000, 1, sleep=sleep)
        fast.position = 0, 0
        self.run_(fast.travel((5000, 0)))
        self.assertAlmostEqual(sum(pauses), .12, delta=.02)
        self.assertEqual(self.sent[-1], ("PointerMotionAbsolute", 5000, 0))
        pauses.clear()
        self.run_(fast.travel((4500, 0)))  # shorter ways keep the speed that the user chose
        self.assertAlmostEqual(sum(pauses), .1, delta=.02)
        pauses.clear()
        self.run_(fast.type("abc"))
        self.assertAlmostEqual(sum(pauses), .006)
        pauses.clear()
        self.run_(fast.press(["enter"]))
        self.assertEqual(pauses, [hands.HOLD])  # single keys keep their normal length

    def test_points_stay_inside(self):
        self.assertEqual([self.hands.point(*p) for p in ((0, 0), (500, 500), (1000, 1000))],
                         [(0, 0), (500, 250), (999, 499)])

    def test_clicks_and_keys(self):
        self.run_(self.hands.click(RIGHT))
        self.run_(self.hands.press(["ctrl", "shift", "s"]))
        self.run_(self.hands.type("é\n"))
        self.assertEqual(self.sent, [("PointerButton", RIGHT, DOWN), ("PointerButton", RIGHT, UP)] + [
            ("KeyboardKeysym", *event) for event in (
                (0xffe3, DOWN), (0xffe1, DOWN), (0x73, DOWN), (0x73, UP), (0xffe1, UP), (0xffe3, UP),
                (0xe9, DOWN), (0xe9, UP), (0xff0d, DOWN), (0xff0d, UP))])

    def test_stop_at_every_moment(self):
        """Wherever the stop lands, only releases follow and nothing stays pressed."""
        jobs = {"click": lambda h: h.click(count=2), "press": lambda h: h.press(["ctrl", "alt", "x"]),
                "type": lambda h: h.type("abc"), "drag": lambda h: h.drag((10, 10)),
                "scroll": lambda h: h.scroll(0, -4)}
        for name, job in jobs.items():
            for error, end in ((Stopped, lambda: self.hands.stop()), (TakenOver, lambda: self.hands.interrupt("Mine"))):
                for moment in range(1, 9):
                    self.sent.clear()
                    self.hands = Hands(self.send, (1000, 500), 900, 40, sleep=soon)
                    self.after = moment, end
                    with self.subTest(name=name, error=error.__name__, moment=moment):
                        try:
                            self.run_(job(self.hands))
                        except error:
                            pass
                        self.assertEqual(self.pressed(), [])
                        if len(self.sent) < moment:
                            continue  # finished earlier
                        self.assertTrue(all(e[0] in ("PointerButton", "KeyboardKeysym") and e[2] == UP
                                            for e in self.sent[moment:]), self.sent[moment:])
                        self.after = None
                        with self.assertRaises(error):
                            self.run_(self.hands.click())
                        self.assertEqual(self.pressed(), [])

    def test_cancelled_task_releases(self):
        async def job():
            task = asyncio.ensure_future(self.hands.drag((10, 10)))
            for _ in range(5):
                await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.run_(job())
        self.assertTrue(self.sent)
        self.assertEqual(self.pressed(), [])

    def test_the_users_movement(self):
        self.hands.seen((10, 10))  # nothing is going on
        self.assertIsNone(self.hands.obstacle)
        self.assertEqual(self.hands.position, (10, 10))
        self.prompt = False
        self.run_(self.hands.travel((300, 300)))
        self.hands.seen((120, 120))  # a late report of our own movement
        self.now += .4
        self.hands.last = self.now  # typing goes on
        self.hands.seen((300, 304))
        self.hands.seen(None)  # hidden while typing
        self.assertIsNone(self.hands.obstacle)
        self.hands.seen((300, 330))
        self.assertTrue(self.hands.obstacle)
        with self.assertRaises(TakenOver):
            self.run_(self.hands.type("a"))

    def test_taking_the_mouse_during_a_drag(self):
        def report():
            self.now += .016
            if len(self.sent) == 12:
                self.hands.seen((900, 20))
        send = self.hands._send
        self.hands._send = lambda *values: (send(*values), report())
        with self.assertRaises(TakenOver):
            self.run_(self.hands.drag((10, 10)))
        self.assertEqual(self.pressed(), [])
        self.assertEqual(self.sent[-1], ("PointerButton", 272, UP))

    def test_going_back_at_the_end_of_a_drag(self):
        """Our own way is no excuse for places that we already left."""
        target, waits = (10, 10), []

        async def sleep(seconds):
            self.now += seconds
            if seconds == .25:
                waits.append(seconds)
                self.hands.seen(target)
                self.hands.seen((60, 40))  # on the way that we came
        self.hands._sleep = sleep
        with self.assertRaises(TakenOver):
            self.run_(self.hands.drag(target))
        self.assertEqual((len(waits), self.pressed()), (1, []))

    def test_drag_ends_only_where_it_should(self):
        for shown in ((200, 100), None):  # stuck on the way, or hidden or on another screen
            async def sleep(seconds):
                self.now += seconds
                self.hands.shown = shown
            self.hands = Hands(self.send, (1000, 500), 900, 40, sleep=sleep)
            with self.subTest(shown), self.assertRaises(TakenOver):
                self.run_(self.hands.drag((10, 10)))
            self.assertEqual(self.pressed(), [])

    def test_a_small_step_back_after_arriving(self):
        """The last places on the way are close to the target, but they lie behind us."""
        for action in (lambda: self.hands.press(["enter"]), lambda: self.hands.click(count=2)):
            self.hands = Hands(self.send, (1000, 500), 900, 40, sleep=soon)
            self.run_(self.hands.travel((600, 250)))
            self.sent.clear()
            with self.assertRaises(TakenOver), self.hands.action():
                self.hands.seen((589, 250))
                self.run_(action())
            self.assertEqual(self.sent, [])

    def test_pauses_belong_to_the_action(self):
        self.now += 10
        self.assertFalse(self.hands.busy)
        with self.assertRaises(TakenOver), self.hands.action():
            self.assertTrue(self.hands.busy)
            self.hands.seen((20, 20))  # nothing was sent for a long time, but the action goes on
            self.run_(self.hands.press(["a"]))
        self.assertEqual((self.sent, self.hands.busy), ([], False))

    def test_nothing_stays_pressed_when_the_rules_change(self):
        """Letting go never depends on a permission."""
        for keep in ("allowed", "still"):
            self.sent.clear()
            state = [True]
            self.hands = Hands(self.send, (1000, 500), 900, 40, sleep=soon,
                               allowed=lambda: state[0] or keep != "allowed")
            self.after = 1, lambda: state.__setitem__(0, False)
            with self.subTest(keep), self.assertRaises(TakenOver):
                with self.hands.action(lambda: state[0] or keep != "still"):
                    self.run_(self.hands.click(count=2))
            self.assertEqual((self.pressed(), len(self.sent)), ([], 2))

    def test_own_movements_are_not_the_users(self):
        reports = []

        def send(method, signature, *values):
            self.now += .016
            if "Motion" in method:
                reports.append(values)
            if len(reports) > 4:
                self.hands.seen(tuple(round(v) for v in reports[-5]))  # late and rounded
        self.hands._send = send
        self.run_(self.hands.travel((900, 400)))
        self.run_(self.hands.travel((20, 30)))
        self.assertIsNone(self.hands.obstacle)

    def test_turned_off(self):
        allowed = [True]
        self.hands = Hands(self.send, (1000, 500), 900, 40, sleep=soon, allowed=lambda: allowed[0])
        self.after = 1, lambda: allowed.clear() or allowed.append(False)
        with self.assertRaises(TakenOver):
            self.run_(self.hands.press(["ctrl", "a"]))
        self.assertEqual((self.pressed(), len(self.sent)), ([], 2))


if __name__ == "__main__":
    unittest.main()
