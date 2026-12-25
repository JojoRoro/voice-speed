"""Finds out when somebody speaks, on this computer and without a model.

Voices are periodic: the vocal cords repeat the same shape 70 to 400 times a second. Typing, fans, rustling and
clicks do not. So this looks for sound that is louder than the background and repeats itself.
"""

from array import array
from collections import deque
from math import log10, sqrt
from operator import mul

RATE = 16000  # samples per second, 16 bit, mono
STEP = 320  # samples per step, 20 ms
SIZE = STEP * 2  # bytes per step
RATIO = 4  # the pitch is searched at a quarter of the rate, which is enough and saves work
WINDOW = 160  # samples at that rate, 40 ms
LAGS = range(10, 56)  # one period of a voice, 400 to 72 Hz
CLEARER = .1  # how much better a period of a voice must repeat than a shorter one, as in a chime
STEADY = 5  # how many times the energy may differ between two steps, a knock fades faster
SURE, DIP = .55, .3  # how well a period must repeat, and how much better than a shorter shift
QUIET, ABOVE = -58, 8  # dB: always silence below, and how far a voice must be above the background
RECENT, ENOUGH = 9, 6  # a voice starts with 6 voiced steps of the last 9, so after about 0.15 s
BEFORE = 25  # steps kept from before the start, for soft first sounds
STILL = 4  # it goes on with this many of the last 9
PAUSE = 40  # steps without a voice that end the words, 0.8 s
AFTER = 20  # steps kept after the last voiced one
LONGEST = 60 * 50  # steps


class Ears:
    """Feed it sound. It says when words begin and hands them over when they end."""

    def __init__(self):
        self.speaking = False
        self._rest = b""
        self._small = deque([0] * WINDOW, maxlen=WINDOW)
        self._lows = deque(maxlen=6)  # the quietest step of each of the last half seconds
        self._count, self._low = 0, None
        self._voiced = deque(maxlen=RECENT)
        self._kept = deque(maxlen=BEFORE)
        self._since = 0

    def feed(self, sound):
        """Yields True when somebody starts to speak, and the sound as bytes after the last word."""
        data = self._rest + sound
        whole = len(data) - len(data) % SIZE
        self._rest = data[whole:]
        for at in range(0, whole, SIZE):
            step = data[at:at + SIZE]
            self._kept.append(step)
            self._voiced.append(self.voiced(step))
            if not self.speaking:
                if sum(self._voiced) >= ENOUGH:
                    self.speaking, self._since = True, 0
                    self._kept = deque(self._kept)  # without a limit
                    yield True
                continue
            self._since = 0 if sum(self._voiced) >= STILL else self._since + 1
            if self._since >= PAUSE or len(self._kept) >= LONGEST:
                yield self.finish()

    def finish(self):
        """The words so far, or None if nobody speaks."""
        if not self.speaking:
            return None
        steps = list(self._kept)
        words = b"".join(steps[:len(steps) - max(0, self._since - AFTER)])
        self.speaking = False
        self._voiced.clear()
        self._kept = deque(steps[-BEFORE:] if self._since else (), maxlen=BEFORE)
        return words

    def voiced(self, step):
        """True when these 20 ms and the 20 before sound like a voice."""
        samples = array("h", step)
        self._small.extend(sum(samples[n:n + RATIO]) / RATIO for n in range(0, STEP, RATIO))
        window = list(self._small)
        middle = sum(window) / WINDOW
        window = [value - middle for value in window]
        old, new = (sum(value * value for value in half) for half in (window[:WINDOW // 2], window[WINDOW // 2:]))
        level = 10 * log10((old + new) / WINDOW / 32768 ** 2 + 1e-12)
        # The background is the quietest moment of the last three seconds. Even fast talk has gaps.
        self._low = level if self._low is None else min(self._low, level)
        background = min([self._low, *self._lows])
        self._count += 1
        if self._count % 25 == 0:
            self._lows.append(self._low)
            self._low = None
        return (level > max(QUIET, background + ABOVE) and old < new * STEADY and new < old * STEADY
                and _repeats(window))


def _repeats(window):
    """True when the window looks the same after a shift by one period of a voice, and different before that.

    A chime looks the same after a much shorter shift already. In a voice the shorter ones match less well.
    """
    low, high, voice = 1, -1, -1
    squares = [value * value for value in window]
    head = tail = sum(squares)
    for lag in range(1, LAGS.stop):
        head -= squares[-lag]
        tail -= squares[lag - 1]
        if lag < 2:
            continue
        match = sum(map(mul, window, window[lag:])) / sqrt(head * tail + 1)
        if match > low + DIP:
            if lag in LAGS:
                voice = max(voice, match)
            else:
                high = max(high, match)
        low = min(low, match)
    return voice > SURE and voice > high + CLEARER
