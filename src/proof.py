"""One deliberately narrow test on the owner's fullscreen test pad."""

from math import dist


class Trial:
    """The clock, pointer observation and input backend are replaceable in tests."""

    def __init__(self, later, observe, send, report, end):
        self.later, self.observe, self.send = later, observe, send
        self.report, self.end = report, end
        self.active = False
        self.awaiting_click = self.clicked = False
        self.typed = ""

    def start(self, target, size):
        if self.active or not all(0 <= n < limit for n, limit in zip(target, size, strict=True)):
            raise ValueError("Invalid target")
        self.origin = self.observe()
        if self.origin is None:
            self.end("No fresh picture or pointer. Try again with the pad in focus.")
            return
        self.target, self.expected = target, self.origin
        self.active = True
        self.report(f"Moving to {round(target[0])}, {round(target[1])}")
        self._after(500, self._move, 1)

    def cancel(self):
        self.active = False

    def _after(self, delay, step, *args):
        def run():
            if not self.active:
                return False
            actual = self.observe()
            if actual is None or dist(actual, self.expected) > 3:
                self.cancel()
                self.end("Pointer, focus or picture changed. No further input.")
            else:
                step(*args)
            return False
        self.later(delay, run)

    def _move(self, n):
        self.expected = tuple(a + (b - a) * n / 30 for a, b in zip(self.origin, self.target))
        self.send("move", self.expected)
        if n < 30:
            self._after(50, self._move, n + 1)
        else:
            self.report("Clicking the chosen point after a pause")
            self._after(650, self._click)

    def _click(self):
        self.awaiting_click = True
        self.send("click", None)
        self._after(400, self._check_click)

    def _check_click(self):
        if not self.clicked:
            self.cancel()
            self.end("The pad did not receive the click.")
            return
        self.report("Click received. Typing “test” into the pad")
        self._after(650, self._type, 0)

    def _type(self, n):
        if self.typed != "test"[:n]:
            self.cancel()
            self.end("Unexpected keyboard feedback. Check the layout.")
        elif n == 4:
            self.cancel()
            self.end("The pad received the click and “test”.")
        else:
            self.send("key", "test"[n])
            self._after(350, self._type, n + 1)
