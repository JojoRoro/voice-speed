import types
import unittest

from vision import FRAME, THUMB, Loops, around, cells, changed, fitted, outside, replaced

BLANK = bytes(THUMB[0] * THUMB[1])


def view(*squares):
    """A thumbnail with bright cells."""
    data = bytearray(BLANK)
    for column, row in squares:
        for y in range(row * 10, row * 10 + 10):
            start = y * THUMB[0] + column * 10
            data[start:start + 10] = b"\xff" * 10
    return bytes(data)


def action(name, kind="click", text=None):
    return types.SimpleNamespace(key=(kind, name), kind=kind, text=text)


class VisionTests(unittest.TestCase):
    def test_cells(self):
        self.assertEqual(cells(BLANK, view((3, 4), (31, 17))), {(3, 4), (31, 17)})
        self.assertEqual(cells(BLANK, bytes([15]) * len(BLANK)), set())

    def test_changed(self):
        dark, light = bytes(400), bytes([0, 200, 0, 0]) * 100
        self.assertEqual((changed(dark, dark), changed(dark, light)), (0, 1))
        self.assertEqual(changed(dark, light[:200]), 1)  # different sizes cannot be compared
        self.assertEqual(changed(dark, light[:100] + dark[100:]), .25)


    def test_areas(self):
        self.assertEqual(around((2000, 1000), 500, 500, (500, 500)), (375, 250, 625, 750))
        self.assertEqual(around((2000, 1000), 0, 1000, (500, 500)), (0, 500, 250, 1000))
        self.assertEqual(around((2000, 1000), 10, 10, (5000, 500)), (0, 0, 1000, 500))
        # A third of a very wide screen, also with its corners the other way round.
        for corners in ((340, 0, 660, 1000), (660, 1000, 340, 0)):
            self.assertEqual(fitted((5120, 1440), corners, FRAME, (640, 400)), (275, 0, 725, 1000))
        left, top, right, bottom = fitted((5120, 1440), (100, 100, 110, 110), FRAME, (640, 400))
        self.assertAlmostEqual((right - left) * 5.12, 640)
        self.assertAlmostEqual((bottom - top) * 1.44, 400)
        self.assertEqual(outside((250, 0, 750, 1000), {(0, 0), (16, 9), (31, 17)}), {(0, 0), (31, 17)})

    def test_replaced(self):
        def button(face, letters, seed, noise=0):
            """A plain face with some letters on it."""
            pixels = [letters if (n * seed) % 7 < 2 else face for n in range(4000)]
            return b"".join(bytes([0, p, 0, 0]) for p in pixels)

        save = button(230, 20, 3)
        self.assertFalse(replaced(save, save))
        self.assertFalse(replaced(save, button(180, 20, 3)))  # lights up
        self.assertFalse(replaced(save, button(60, 250, 3)))  # inverts
        self.assertTrue(replaced(save, button(230, 20, 5)))  # the same button with other letters
        plain = button(230, 230, 1)
        self.assertFalse(replaced(plain, button(120, 120, 1)))
        self.assertTrue(replaced(plain, save))
        self.assertTrue(replaced(save, plain))


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.loops = Loops()

    def test_same_action_without_effect(self):
        self.assertIsNone(self.loops.step(action("a"), BLANK, False))
        self.assertIn("no visible effect", self.loops.step(action("a"), BLANK, False))

    def test_repeating_with_progress_is_fine(self):
        for n in range(8):
            self.assertIsNone(self.loops.step(action("next"), view((n, 1)), True))

    def test_going_back_and_forth(self):
        steps = [self.loops.step(action(name), view(square), True)
                 for name, square in (("a", (1, 1)), ("b", (2, 2))) * 2]
        self.assertEqual(steps[:3], [None] * 3)
        self.assertIn("same 2 actions", steps[3])

    def test_a_video_does_not_hide_a_loop(self):
        self.loops.moving = {(5, 5)}
        self.loops.step(action("a"), view((5, 5)), False)
        self.assertTrue(self.loops.step(action("a"), BLANK, False))

    def test_typed_twice(self):
        self.loops.step(action("t", "type", "hello"), view((1, 1)), True)
        self.assertIn("typed twice", self.loops.step(action("t", "type", "hello"), view((2, 1)), True))

    def test_rejections_and_done(self):
        self.assertEqual([bool(self.loops.reject()) for _ in range(3)], [False, False, True])
        self.loops.step(action("a"), BLANK, False)
        self.assertTrue(self.loops.done())
        self.loops.step(action("b"), BLANK, True)
        self.assertIsNone(self.loops.done())


if __name__ == "__main__":
    unittest.main()
