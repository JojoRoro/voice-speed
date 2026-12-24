import unittest
from collections import deque
from src.proof import Trial


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.queue, self.sent, self.results = deque(), [], []
        self.point = (0, 0)
        self.trial = Trial(lambda delay, run: self.queue.append(run),
                           lambda: self.point, self.send, lambda _: None, self.results.append)

    def send(self, kind, value):
        self.sent.append((kind, value))
        if kind == "move":
            self.point = value
        elif kind == "click":
            self.trial.clicked = True
        else:
            self.trial.typed += value

    def drain(self):
        while self.queue:
            self.queue.popleft()()

    def start(self):
        self.trial.start((200, 100), (400, 300))

    def test_full_run(self):
        self.start()
        self.drain()
        self.assertEqual(len(self.sent), 35)
        self.assertEqual(self.sent[29:31], [("move", (200, 100)), ("click", None)])
        self.assertEqual(self.trial.typed, "test")
        self.assertEqual(len(self.results), 1)

    def test_cancel_at_every_boundary(self):
        for index in range(36):
            with self.subTest(index=index):
                self.setUp()
                self.start()
                while len(self.sent) < index:
                    self.queue.popleft()()
                self.trial.cancel()
                self.drain()
                self.assertEqual(len(self.sent), index)

    def test_takeover_or_stale_before_click(self):
        for point in (None, (180, 101)):
            self.setUp()
            self.start()
            for _ in range(30):
                self.queue.popleft()()
            self.point = point
            self.drain()
            self.assertEqual(len(self.sent), 30)
            self.assertIn("changed", self.results[0])

    def test_no_click_receipt_or_wrong_echo(self):
        self.start()
        while not self.trial.clicked:
            self.queue.popleft()()
        self.trial.clicked = False
        self.drain()
        self.assertEqual(len(self.sent), 31)
        self.setUp()
        self.start()
        while not self.trial.typed:
            self.queue.popleft()()
        self.trial.typed = "x"
        self.drain()
        self.assertEqual(len(self.sent), 32)

    def test_bounds(self):
        for bad in ((-1, 0), (400, 0), (0, 300), (0, float("nan"))):
            with self.assertRaises(ValueError):
                self.trial.start(bad, (400, 300))
        self.assertFalse(self.sent)
