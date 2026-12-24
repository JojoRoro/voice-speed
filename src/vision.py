"""Compare pictures. Works on plain bytes, so tests need no desktop."""

THUMB = (320, 180)  # grey thumbnail
CELL = 10  # thumbnail pixels per cell, giving a 32 by 18 grid
CELLS = (THUMB[0] // CELL) * (THUMB[1] // CELL)


def cells(before, after):
    """Grid cells that differ between two grey thumbnails."""
    width = THUMB[0]
    return {(i % width // CELL, i // width // CELL)
            for i, (a, b) in enumerate(zip(before, after)) if a - b > 20 or b - a > 20}


def changed(before, after, level=24):
    """Share of pixels that differ between two 4-byte-per-pixel patches, by the green channel."""
    a, b = before[1::4], after[1::4]
    if not a or len(a) != len(b):
        return 1.0
    return sum(p - q > level or q - p > level for p, q in zip(a, b)) / len(a)


def replaced(before, after):
    """Whether a small patch shows something else now.

    A button that lights up under the pointer keeps its pattern, even with inverted colours.
    """
    share = changed(before, after)
    if share < .03:
        return False
    a, b = before[1::4], after[1::4]
    if len(a) != len(b):
        return True
    mean_a, mean_b = sum(a) / len(a), sum(b) / len(b)
    spread_a = sum((p - mean_a) ** 2 for p in a) / len(a)
    spread_b = sum((q - mean_b) ** 2 for q in b) / len(b)
    if min(spread_a, spread_b) < 36:  # at least one is plain, so there is no pattern to compare
        return share > .1 and max(spread_a, spread_b) >= 36
    both = sum((p - mean_a) * (q - mean_b) for p, q in zip(a, b)) / len(a)
    return abs(both) < .5 * (spread_a * spread_b) ** .5


class Loops:
    """Notice when the agent goes in circles. Repetition with progress is fine."""

    def __init__(self):
        self.steps = []  # (action key, thumbnail afterwards)
        self.texts = []
        self.rejected = 0
        self.failed = False  # the last step did not work
        self.moving = set()  # cells that change by themselves, such as a video

    def reset(self):
        """Start afresh after a recovery, so that one loop is reported once."""
        self.steps.clear()
        self.texts.clear()
        self.rejected = 0

    def reject(self):
        self.rejected += 1
        return "several replies in a row could not be used" if self.rejected >= 3 else None

    def done(self):
        return "it said done right after a failed step" if self.failed else None

    def step(self, action, view, worked):
        """Record an input action. Returns what is wrong, or None."""
        self.rejected = 0
        self.failed = not worked
        self.steps.append((action.key, view))
        del self.steps[:-8]
        if action.kind == "type":
            repeated = len(action.text) > 3 and action.text in self.texts[-3:]
            self.texts.append(action.text)
            if repeated:
                return "the same text was typed twice"
        for length in (1, 2, 3):
            if len(self.steps) < 2 * length:
                break
            recent, earlier = self.steps[-length:], self.steps[-2 * length:-length]
            if ([k for k, _ in recent] == [k for k, _ in earlier]
                    and self.same(recent[-1][1], earlier[-1][1])):
                return ("the same action had no visible effect" if length == 1
                        else f"the same {length} actions repeat and the screen returns to the same state")
        return None

    def same(self, a, b):
        return not cells(a, b) - self.moving
