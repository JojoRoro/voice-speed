"""The only code that sends mouse and keyboard input. Review this file first.

`send(method, signature, *values)` hands one event to the desktop portal, which accepts it
only while the user's screen sharing session is open.
"""

import asyncio
from collections import deque
from math import dist
from time import monotonic

from actions import MODIFIERS, character, keysym

LEFT, RIGHT = 0x110, 0x111
STEP = .016  # seconds between pointer positions
NEAR = 6  # the pointer counts as being at a place within this distance


class Stopped(Exception):
    """Input was blocked. Nothing was sent."""


class TakenOver(Exception):
    """The user, or an unexpected window, is in the way. Pause and let the user decide."""


class Hands:
    def __init__(self, send, size, speed, typing_delay, symbol=character, sleep=asyncio.sleep,
                 allowed=lambda: True):
        self._send, self._symbol, self._sleep = send, symbol, sleep
        self._allowed = allowed  # asked before every event except releases
        self._path = deque(maxlen=90)  # (time, position) of our own latest movements
        self.width, self.height = size
        self.speed, self.delay = speed, typing_delay / 1000
        self.position = (self.width / 2, self.height / 2)
        self.live = True
        self.obstacle = None  # set from outside to interrupt the current action
        self.held = []  # (method, code) in the order they went down
        self.last = -1.0  # time of the newest event

    @property
    def busy(self):
        """True while events that we sent may still arrive in a window."""
        return bool(self.held) or monotonic() - self.last < .25

    def stop(self):
        """Block new input at once, then let go of everything."""
        self.live = False
        self._release()

    def interrupt(self, reason):
        """Stop the current action without ending the session."""
        self.obstacle = reason
        self._release()

    def seen(self, place):
        """The desktop reports the pointer. Anyone else's movement interrupts the current action.

        None means hidden, as many programs do while typing, or on another screen.
        """
        if place is None:
            return
        # Reports lag a little, so anywhere on our own way within the last second is fine.
        own = [position for time, position in self._path if monotonic() - time < 1]
        if any(dist(place, position) <= NEAR for position in (self.position, *own)):
            return
        if self.busy:
            self.interrupt("You moved the mouse.")
        self.position = place

    def _release(self):
        while self.held:
            method, code = self.held.pop()
            self._send(method, "iu", code, 0)
            self.last = monotonic()

    def _event(self, method, signature, *values):
        if not self.live:
            raise Stopped
        if not self._allowed():
            raise TakenOver("Mouse and keyboard were turned off.")
        if self.obstacle:
            raise TakenOver(self.obstacle)
        self._send(method, signature, *values)
        self.last = monotonic()

    def _down(self, method, code):
        self.held.append((method, code))  # first, so that a stop at this very moment lets go of it too
        try:
            self._event(method, "iu", code, 1)
        except (Stopped, TakenOver):
            self.held.remove((method, code))  # it was not sent
            raise

    def _up(self, method, code):
        if (method, code) in self.held:
            self.held.remove((method, code))
            self._event(method, "iu", code, 0)

    def point(self, x, y):
        """Turn 0 to 1000 into desktop coordinates inside the shared screen."""
        return (min(x / 1000 * self.width, self.width - 1), min(y / 1000 * self.height, self.height - 1))

    async def travel(self, target):
        """Move visibly in small steps. `target` is in desktop coordinates."""
        if not (0 <= target[0] < self.width and 0 <= target[1] < self.height):
            raise ValueError("outside the shared screen")
        start = self.position
        steps = max(4, round(dist(start, target) / self.speed / STEP))
        for n in range(1, steps + 1):
            t = n / steps
            t = t * t * (3 - 2 * t)  # ease in and out
            self._path.append((monotonic(), self.position))
            self.position = tuple(a + (b - a) * t for a, b in zip(start, target))
            self._event("NotifyPointerMotionAbsolute", "dd", *self.position)
            await self._sleep(STEP)

    async def click(self, button=LEFT, count=1):
        try:
            for _ in range(count):
                self._down("NotifyPointerButton", button)
                await self._sleep(.05)
                self._up("NotifyPointerButton", button)
                await self._sleep(.07)
        finally:
            self._release()

    async def drag(self, target):
        try:
            self._down("NotifyPointerButton", LEFT)
            await self._sleep(.2)
            await self.travel(target)
            await self._sleep(.25)
        finally:
            self._release()

    async def scroll(self, axis, steps):
        for _ in range(abs(steps)):
            self._event("NotifyPointerAxisDiscrete", "ui", axis, 1 if steps > 0 else -1)
            await self._sleep(.06)

    async def type(self, text):
        for char in text:
            await self._tap(self._symbol(char))
            await self._sleep(self.delay)

    async def press(self, keys):
        try:
            for name in keys[:-1]:
                self._down("NotifyKeyboardKeysym", MODIFIERS[name])
                await self._sleep(.03)
            await self._tap(keysym(keys[-1]))
        finally:
            self._release()

    async def _tap(self, symbol):
        try:
            self._down("NotifyKeyboardKeysym", symbol)
            await self._sleep(.015)
            self._up("NotifyKeyboardKeysym", symbol)
        finally:
            if ("NotifyKeyboardKeysym", symbol) in self.held:
                self._release()
