"""The only code that sends mouse and keyboard input. Review this file first.

`send(method, signature, *values)` hands one event to the desktop portal, which accepts it
only while the user's screen sharing session is open.
"""

import asyncio
from collections import deque
from contextlib import contextmanager
from math import dist
from time import monotonic

from actions import MODIFIERS, character, keysym

LEFT, RIGHT = 0x110, 0x111
STEP = .016  # seconds between pointer positions
HOLD = .015  # seconds that a key stays down
PRESS = .03  # seconds that a mouse button stays down
FAR = 600  # a longer way takes no more time than this one, so that a wide screen is not slower
NEAR = 6  # the pointer counts as being at a place within this distance


class Stopped(Exception):
    """Input was blocked. Nothing was sent."""


class TakenOver(Exception):
    """The user, or an unexpected window, is in the way. Pause and let the user decide."""


class Hands:
    def __init__(self, send, size, speed, typing_delay, symbol=character, sleep=asyncio.sleep,
                 allowed=lambda: True, notice=lambda acting: None):
        self._send, self._symbol, self._sleep = send, symbol, sleep
        self._allowed = allowed  # asked before every event except releases
        self._notice = notice  # told when an action begins and ends
        self.width, self.height = size
        self.speed, self.delay = speed, typing_delay / 1000
        self.position = (self.width / 2, self.height / 2)
        self._path = deque([(0, self.position)], maxlen=90)  # (time, position), the newest is where we are
        self.shown = None  # the pointer as last reported, None while hidden
        self.live = True
        self.acting = False  # during a whole action, including its pauses
        self._still = lambda: True
        self.obstacle = None  # set from outside to interrupt the current action
        self.held = []  # (method, code) in the order they went down
        self.last = -1.0  # time of the newest event

    @property
    def busy(self):
        """True during an action and while events that we sent may still arrive in a window."""
        return self.acting or bool(self.held) or monotonic() - self.last < .25

    @contextmanager
    def action(self, still=lambda: True):
        """One action with all its pauses. It is interrupted as soon as `still` is no longer true."""
        self.acting, self._still = True, still
        self._notice(True)
        try:
            yield
        finally:
            self.acting, self._still = False, lambda: True
            self._release()
            self._notice(False)

    def resize(self, width, height):
        """The shared screen has a new size, so what was aimed at is somewhere else now."""
        self.width, self.height = width, height
        if self.busy:
            self.interrupt("The workspace changed its size.")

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
        self.shown = place
        if place is None:
            return
        # Reports lag a little, so our own way within the last second is fine. They arrive in
        # order, so once one place is reported, going back to an earlier one is not us.
        while len(self._path) > 1 and monotonic() - self._path[0][0] > 1:
            self._path.popleft()
        for n, (_, position) in enumerate(self._path):
            if dist(place, position) <= NEAR:
                while n + 1 < len(self._path) and dist(place, self._path[n + 1][1]) <= dist(place, self._path[n][1]):
                    n += 1  # the closest one is where the pointer was
                for _ in range(n):
                    self._path.popleft()
                return
        if self.busy:
            self.interrupt("You moved the mouse.")
        self.position = place
        self._path.clear()
        self._path.append((monotonic(), place))

    def _release(self):
        while self.held:
            method, code = self.held.pop()
            self._send(method, "iu", code, 0)
            self.last = monotonic()

    def _check(self):
        if not self.live:
            raise Stopped
        if not self._allowed():
            raise TakenOver("Mouse and keyboard were turned off.")
        if not self._still():
            raise TakenOver("The approval mode was changed.")
        if self.obstacle:
            raise TakenOver(self.obstacle)

    def _event(self, method, signature, *values):
        self._check()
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
            self._send(method, "iu", code, 0)  # letting go is always allowed
            self.last = monotonic()
        self._check()

    def point(self, x, y):
        """Turn 0 to 1000 into desktop coordinates inside the shared screen."""
        return (min(x / 1000 * self.width, self.width - 1), min(y / 1000 * self.height, self.height - 1))

    async def travel(self, target):
        """Move visibly in small steps. `target` is in desktop coordinates."""
        if not (0 <= target[0] < self.width and 0 <= target[1] < self.height):
            raise ValueError("outside the shared screen")
        start = self.position
        away = dist(start, target)
        steps = 1 if away <= NEAR else max(3, round(min(away, FAR) / self.speed / STEP))
        self._path.append((monotonic(), start))
        for n in range(1, steps + 1):
            t = n / steps
            t = t * t * (3 - 2 * t)  # ease in and out
            position = tuple(a + (b - a) * t for a, b in zip(start, target))
            self._check()
            self.position = position  # before sending, so that no report of it can come as a surprise
            self._path.append((monotonic(), position))
            self._event("NotifyPointerMotionAbsolute", "dd", *position)
            await self._sleep(STEP)

    async def click(self, button=LEFT, count=1):
        try:
            for n in range(count):
                if n:
                    await self._sleep(.07)
                self._down("NotifyPointerButton", button)
                await self._sleep(PRESS)
                self._up("NotifyPointerButton", button)
        finally:
            self._release()

    async def drag(self, target):
        try:
            self._down("NotifyPointerButton", LEFT)
            await self._sleep(.2)
            await self.travel(target)
            await self._sleep(.25)
            for _ in range(20):
                if self.shown and dist(self.shown, target) <= NEAR:  # hidden or on another screen is no proof
                    break
                await self._sleep(.03)
            else:
                raise TakenOver("The pointer did not arrive at the target. You may have moved the mouse.")
            self._check()
        finally:
            self._release()

    async def scroll(self, axis, steps):
        for _ in range(abs(steps)):
            self._event("NotifyPointerAxisDiscrete", "ui", axis, 1 if steps > 0 else -1)
            await self._sleep(.06)

    async def type(self, text):
        for char in text:
            await self._tap(self._symbol(char), min(HOLD, self.delay))  # a fast pace needs short presses too
            await self._sleep(self.delay)

    async def press(self, keys):
        try:
            for name in keys[:-1]:
                self._down("NotifyKeyboardKeysym", MODIFIERS[name])
                await self._sleep(.03)
            await self._tap(keysym(keys[-1]))
        finally:
            self._release()

    async def _tap(self, symbol, hold=HOLD):
        try:
            self._down("NotifyKeyboardKeysym", symbol)
            await self._sleep(hold)
            self._up("NotifyKeyboardKeysym", symbol)
        finally:
            if ("NotifyKeyboardKeysym", symbol) in self.held:
                self._release()
