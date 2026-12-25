"""Finds out when somebody speaks, on this computer and without a model.

Voices are periodic: the vocal cords repeat the same shape 70 to 400 times a second. Typing, fans, rustling and
clicks do not. So this looks for sound that is louder than the background and repeats itself.

It cannot recognise a person. But who sits at the microphone is louder than somebody further away, so it can learn how
loud the user usually is and leave out voices that are clearly quieter.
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
CLOSE = 3  # with a margin, this many of the last 9 steps must also be loud enough to start
SHARE = .4  # and this share of the voiced steps of the whole words, or they are dropped, unless
SURELY = 15  # there are this many, 0.3 s
LEARN = 6  # voiced steps that are enough to tell how loud somebody talks
AROUND = 15  # steps before and after loud enough ones that stay as they are, for soft sounds
FAINT = .1  # everything else in a recording is turned down to this


class Ears:
    """Feed it sound. It says when words begin and hands them over when they end."""

    def __init__(self, margin=None):
        self.margin = margin  # leave out voices that are this many dB quieter than the user, None hears everyone
        self.speaking = False
        self.level = -120.0  # of the newest step, in dB
        self.missed = None  # how much quieter the last voice was that was left out, until somebody reads it
        self._usual = deque(maxlen=5)  # how loud the last words were
        self._levels, self._all = [], []  # of the loud enough and of all voiced steps of these words
        self._now = None  # how loud these words are so far
        self._close = deque(maxlen=RECENT)
        self._flags = deque(maxlen=BEFORE)  # which of the kept steps are loud enough
        self._recent = deque(maxlen=RECENT)  # levels of the last steps
        self._far = []  # levels of a voice that is left out
        self._rest = b""
        self._small = deque([0] * WINDOW, maxlen=WINDOW)
        self._lows = deque(maxlen=6)  # the quietest step of each of the last half seconds
        self._count, self._low = 0, None
        self._voiced = deque(maxlen=RECENT)
        self._kept = deque(maxlen=BEFORE)
        self._since = 0

    def feed(self, sound):
        """Yields True when somebody starts to speak, and the sound as bytes after the last word.

        The sound is empty if it turned out that only somebody else was talking.
        """
        data = self._rest + sound
        whole = len(data) - len(data) % SIZE
        self._rest = data[whole:]
        for at in range(0, whole, SIZE):
            step = data[at:at + SIZE]
            self._kept.append(step)
            voiced = self.voiced(step)
            close = voiced and self._loud_enough()
            self._voiced.append(voiced)
            self._close.append(close)
            self._flags.append(close)
            self._recent.append(self.level)
            if not self.speaking:
                if sum(self._voiced) >= ENOUGH:
                    if self.margin is None or sum(self._close) >= CLOSE:
                        self.speaking, self._since = True, 0
                        self._kept, self._flags = deque(self._kept), deque(self._flags)  # without a limit
                        self._levels = [level for level, near in zip(self._recent, self._close) if near]
                        self._all = [level for level, heard in zip(self._recent, self._voiced) if heard]
                        self._now, self._far = None, []
                        yield True
                    elif voiced:
                        self._far.append(self.level)
                elif self._far and not any(self._voiced):
                    if len(self._far) >= SURELY:
                        self.missed = self._own() - _typical(self._far)
                    self._far = []
                continue
            if voiced:
                self._all.append(self.level)
            if close:
                self._levels.append(self.level)
                if len(self._levels) >= SURELY and len(self._levels) % 10 == 0:
                    self._now = _typical(self._levels)
            going = sum(self._voiced) >= STILL and (self.margin is None or any(self._close))
            self._since = 0 if going else self._since + 1
            if self._since >= PAUSE or len(self._kept) >= LONGEST:
                yield self.finish()

    def finish(self):
        """The words so far, or None if nobody speaks. Empty if they were not the user's."""
        if not self.speaking:
            return None
        steps = list(self._kept)
        flags = list(self._flags)
        end = len(steps) - max(0, self._since - AFTER)
        words = b"".join(steps[:end] if self.margin is None else _without_others(steps[:end], flags))
        if self._usual and self.margin is not None:
            if len(self._levels) < min(SURELY, SHARE * len(self._all)):
                self.missed, words = self._own() - _typical(self._all), b""
        if words and len(self._levels) >= LEARN:
            self._usual.append(_typical(self._levels))
        self.speaking, self._now = False, None
        self._voiced.clear()
        self._close.clear()
        self._recent.clear()
        self._kept = deque(steps[-BEFORE:] if self._since else (), maxlen=BEFORE)
        self._flags = deque(flags[-BEFORE:] if self._since else (), maxlen=BEFORE)
        return words

    def _own(self):
        """How loud the user talks, or None. Mostly the loudest counts, because others are further away.

        The second loudest of five is taken, so that one shout does not count for long.
        """
        known = [sorted(self._usual)[len(self._usual) * 3 // 4]] if self._usual else []
        if self._now is not None:
            known.append(self._now)
        return max(known, default=None)

    def _loud_enough(self):
        own = self._own() if self.margin is not None else None
        return own is None or self.level > own - self.margin

    def voiced(self, step):
        """True when these 20 ms and the 20 before sound like a voice."""
        samples = array("h", step)
        self._small.extend(sum(samples[n:n + RATIO]) / RATIO for n in range(0, STEP, RATIO))
        window = list(self._small)
        middle = sum(window) / WINDOW
        window = [value - middle for value in window]
        old, new = (sum(value * value for value in half) for half in (window[:WINDOW // 2], window[WINDOW // 2:]))
        level = 10 * log10((old + new) / WINDOW / 32768 ** 2 + 1e-12)
        self.level = level
        # The background is the quietest moment of the last three seconds. Even fast talk has gaps.
        self._low = level if self._low is None else min(self._low, level)
        background = min([self._low, *self._lows])
        self._count += 1
        if self._count % 25 == 0:
            self._lows.append(self._low)
            self._low = None
        return (level > max(QUIET, background + ABOVE) and old < new * STEADY and new < old * STEADY
                and _repeats(window))


def _typical(levels):
    """How loud somebody talks: the level that one in five steps exceeds."""
    return sorted(levels)[len(levels) * 4 // 5]


def _without_others(steps, flags):
    """Turn down whatever is not near loud enough steps."""
    keep = [False] * len(steps)
    for order in (range(len(steps)), range(len(steps) - 1, -1, -1)):
        last = None
        for n in order:
            if flags[n]:
                last = n
            if last is not None and abs(n - last) <= AROUND:
                keep[n] = True
    return [step if kept else array("h", (int(v * FAINT) for v in array("h", step))).tobytes()
            for step, kept in zip(steps, keep)]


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
