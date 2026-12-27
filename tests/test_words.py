import unittest

from words import NO, YES, bare, goes_on


class WordTests(unittest.TestCase):
    def test_going_on(self):
        for text in ("Continue", "Continuó.", "Continúa", "continue please", "Go on!", "Weiter.", "Keep going"):
            self.assertTrue(goes_on(text) and goes_on(text, alone=True), text)
        self.assertTrue(goes_on("Continue, but only with 8 TB"))
        self.assertFalse(goes_on("Continue, but only with 8 TB", alone=True))
        for text in ("Open a new tab", "Continental breakfast", "Weiterbildung", "Do not continue", ""):
            self.assertFalse(goes_on(text), text)
        self.assertTrue(bare("No, thanks.") in NO and bare("Yes!") in YES)


if __name__ == "__main__":
    unittest.main()
