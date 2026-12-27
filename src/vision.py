"""Compare pictures. Works on plain bytes, so tests need no desktop."""

THUMB = (320, 180)  # grey thumbnail
CELL = 10  # thumbnail pixels per cell, giving a 32 by 18 grid
CELLS = (THUMB[0] // CELL) * (THUMB[1] // CELL)
# What a model sees is always this large. Inkling aims well in this size and shape, and often misses in others: it hit 38
# of 44 targets on a 1280x800 screen that was enlarged to it, and 12 without that. Whatever is missing becomes black.
FRAME = 1600, 1000


def cells(before, after):
    """Grid cells that differ between two grey thumbnails."""
    width, found = THUMB[0], set()
    if before == after:
        return found
    for row in range(THUMB[1]):
        one, two = before[row * width:(row + 1) * width], after[row * width:(row + 1) * width]
        if one != two:  # most rows are the same, and this finds out much faster
            found.update((i // CELL, row // CELL) for i, (a, b) in enumerate(zip(one, two)) if a - b > 20 or b - a > 20)
    return found


def around(size, x, y, area):
    """Edges, from 0 to 1000, of an area around a point that stays inside the picture. Sizes in pixels."""
    edges = []
    for whole, place, part in zip(size, (x, y), area):
        part = min(part, whole)
        start = min(max(place / 1000 * whole - part / 2, 0), whole - part)
        edges.append((start / whole * 1000, (start + part) / whole * 1000))
    return edges[0][0], edges[1][0], edges[0][1], edges[1][1]


def fitted(size, corners, shape, least):
    """Edges like above for a rectangle that a model gave, a little larger and in the shape of what models see.

    The corners are only roughly right, and what is beside them costs nothing in this shape.
    """
    left, right = sorted((corners[0], corners[2]))
    top, bottom = sorted((corners[1], corners[3]))
    across, down = ((far - near + 20) / 1000 * whole for near, far, whole in ((left, right, size[0]), (top, bottom, size[1])))
    down = min(max(down, least[1]), size[1])
    across = min(max(across, least[0], down * shape[0] / shape[1]), size[0])
    down = min(max(down, across * shape[1] / shape[0]), size[1])
    return around(size, (left + right) / 2, (top + bottom) / 2, (across, down))


def inside(edges, x, y):
    return edges[0] <= x <= edges[2] and edges[1] <= y <= edges[3]


def outside(edges, found):
    """Those of the cells that are not in this area."""
    columns, rows = THUMB[0] // CELL, THUMB[1] // CELL
    return {(x, y) for x, y in found if not inside(edges, (x + .5) / columns * 1000, (y + .5) / rows * 1000)}


def changed(before, after, level=24):
    """Share of pixels that differ between two 4-byte-per-pixel patches, by the green channel."""
    if before and before == after:
        return 0.0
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
