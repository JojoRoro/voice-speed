import unittest

import reasoning
from reasoning import EFFORTS, nearest, offered, request, summary, unknown


class ReasoningTests(unittest.TestCase):
    def test_offered_levels(self):
        for entry, levels in (
            ({"reasoning": {"mandatory": True, "supported_efforts": ["high", "medium", "low", "minimal"]}},
             ("minimal", "low", "medium", "high")),
            ({"reasoning": {"mandatory": False, "supported_efforts": ["max", "high", "low", "none"]}},
             ("none", "low", "high", "max")),
            ({"reasoning": {"mandatory": False}}, ("none", "on")),
            ({"reasoning": {"mandatory": False, "supported_efforts": []}}, ("none", "on")),
            ({"reasoning": {"mandatory": True}}, ("default",)),
            ({"reasoning": {"mandatory": True, "supported_efforts": None}}, EFFORTS[1:]),
            ({"reasoning": {"mandatory": False, "supported_efforts": None}}, EFFORTS),
            # Contradictions and new names must not lead to a level that the model refuses.
            ({"reasoning": {"mandatory": True, "supported_efforts": ["huge", "low", "none"]}}, ("low",)),
            ({"reasoning": {"mandatory": True, "supported_efforts": "high"}}, ("default",)),
            ({"supported_parameters": ["temperature"]}, ()),
            ({"supported_parameters": ["reasoning"]}, ("default", *EFFORTS)),
            ({}, ("default", *EFFORTS)),
            ({"reasoning": True}, ("default", *EFFORTS)),
        ):
            with self.subTest(entry=entry):
                self.assertEqual(offered(entry), levels)

    def test_requests(self):
        for level, router, other in (
            ("default", {}, {}), ("lowest", {}, {}),
            ("none", {"reasoning": {"enabled": False}}, {"reasoning_effort": "none"}),
            ("on", {"reasoning": {"enabled": True}}, {}),
            ("xhigh", {"reasoning": {"effort": "xhigh"}}, {"reasoning_effort": "xhigh"}),
        ):
            with self.subTest(level=level):
                self.assertEqual((request(level, True), request(level, False)), (router, other))

    def test_nearest(self):
        for levels, wanted, expected in (
            (("none", "low", "high"), "medium", "low"), (("low", "medium"), "none", "low"), (("low", "medium"), "max", "medium"),
            (("none", "on"), "high", "on"), (("none", "low", "medium"), "on", "medium"), (("none", "high"), "default", "high"),
            (unknown(True), "none", "lowest"), (unknown(False), "lowest", "default"), (("medium", "high"), "lowest", "medium"),
        ):
            with self.subTest(levels=levels, wanted=wanted):
                self.assertEqual(levels[nearest(levels, wanted)], expected)
        self.assertEqual(nearest((), "high"), 0)

    def test_every_level_has_words(self):
        self.assertEqual({*unknown(True), *unknown(False), "on"}, set(reasoning.LABELS))
        self.assertEqual([summary(level, True) for level in ("default", "lowest", "none", "on", "xhigh")],
                         ["", "Lowest reasoning", "Reasoning off", "Reasoning on", "Extra high reasoning"])
        self.assertEqual([summary(level, False) for level in ("default", "lowest", "none", "on")], ["", "", "Reasoning off", ""])


if __name__ == "__main__":
    unittest.main()
