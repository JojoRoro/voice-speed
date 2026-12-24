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
        self.after = None  # (number of events, what then happens)

    def send(self, method, signature, *values):
        self.sent.append((method.removeprefix("Notify"), *values))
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
