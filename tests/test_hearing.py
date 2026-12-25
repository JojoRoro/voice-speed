"""Voices are made of pulses that ring through two resonances, like in a throat. No recording is involved."""

from array import array
import math
import random
import unittest

from hearing import RATE, Ears


def loud(samples, level):
    """The same sound with this many decibels below full scale."""
    power = math.sqrt(sum(s * s for s in samples) / len(samples))
    return [s / power * 10 ** (level / 20) for s in samples]


def noise(seconds, level, seed=1):
    draw = random.Random(seed)
    return loud([draw.gauss(0, 1) for _ in range(int(seconds * RATE))], level)


def voice(seconds, pitch=120, level=-25):
    """A vowel with a falling pitch."""
    count, phase, sound = int(seconds * RATE), 0, []
    for n in range(count):
        phase += pitch * (1.1 - .2 * n / count) / RATE
        sound.append(1 if phase >= 1 else 0)
        phase %= 1
    for centre, width in ((600, 90), (1300, 120)):
        r, back, before = math.exp(-math.pi * width / RATE), 0, 0
        for n, value in enumerate(sound):
            back, before = value + 2 * r * math.cos(2 * math.pi * centre / RATE) * back - r * r * before, back
            sound[n] = back
    return loud(sound, level)


def knocks(seconds, level=.3):
    """Typing: short knocks that fade within hundredths of a second."""
    draw, sound, at = random.Random(2), [0.0] * int(seconds * RATE), 0
    while (at := at + int(RATE * draw.uniform(.05, .2))) + 1500 < len(sound):
        pitch = draw.uniform(90, 250)
        for n in range(1500):
            sound[at + n] += level * (draw.gauss(0, .5) * math.exp(-n / 90)
                                      + .5 * math.sin(2 * math.pi * pitch * n / RATE) * math.exp(-n / 250))
    return sound


def quiet(seconds):
    return [0.0] * int(seconds * RATE)


def add(*sounds):
    return [sum(parts) for parts in zip(*sounds)]


def pcm(sound):
    return array("h", (max(-32768, min(32767, round(s * 32767))) for s in sound)).tobytes()


def listen(sound, size=1111, margin=None):
    """When something was heard: [(seconds, True or the length of the words)]."""
    ears, data, news = Ears(margin), pcm(sound), []
    for at in range(0, len(data), size):  # any size, also in the middle of a sample
        for what in ears.feed(data[at:at + size]):
            news.append((round(at / 2 / RATE, 2), what if what is True else round(len(what) / 2 / RATE, 2)))
    return ears, news


class EarsTests(unittest.TestCase):
    def test_words(self):
        for pitch in (90, 120, 220, 330):
            for background, level in ((-90, -25), (-50, -25), (-66, -45)):
                with self.subTest(pitch=pitch, background=background, level=level):
                    sound = quiet(1) + voice(.8, pitch, level) + quiet(.4) + voice(.5, pitch, level) + quiet(1.5)
                    ears, news = listen(add(sound, noise(5, background)))
                    self.assertEqual(len(news), 2, news)
                    (begin, first), (end, length) = news
                    self.assertIs(first, True)
                    self.assertLess(begin - 1, .3)  # the agent stops this fast
                    self.assertTrue(.7 < end - 2.7 < 1.1, end)  # a pause within a sentence does not end it
                    self.assertTrue(1.9 < length < 2.7, length)  # with a little more on both sides
                    self.assertFalse(ears.speaking)

    def test_other_sounds(self):
        hum = [.03 * math.sin(2 * math.pi * 50 * n / RATE) for n in range(6 * RATE)]
        for name, sound in (("silence", quiet(6)), ("fan", noise(6, -20)), ("suddenly", quiet(3) + noise(3, -25)),
                            ("typing", add(knocks(6), noise(6, -60))), ("hum", hum),
                            ("too quiet", voice(3, level=-70) + quiet(1))):
            with self.subTest(name):
                self.assertEqual(listen(sound)[1], [])

    def test_typing_does_not_hold_up_the_end(self):
        news = listen(add(quiet(1) + voice(1) + quiet(4), knocks(6, .15)))[1]
        self.assertEqual(len(news), 2, news)
        self.assertLess(news[1][0], 3.5)

    def test_switched_off_while_talking(self):
        ears, news = listen(quiet(.5) + voice(1))
        self.assertEqual([what for _, what in news], [True])
        self.assertTrue(1.2 < len(ears.finish()) / 2 / RATE < 1.6)
        self.assertIsNone(ears.finish())
        self.assertIsNone(Ears().finish())

    def test_quieter_voices_do_not_count(self):
        me, other = voice(1, 120, -25), voice(3, 200, -42)
        sound = add(quiet(1) + me + quiet(1.5) + other + quiet(1.5) + me + quiet(1.5), noise(10.5, -65))
        self.assertEqual(sum(what is True for _, what in listen(sound)[1]), 3)
        ears, news = listen(sound, margin=12)
        self.assertEqual([what is True for _, what in news], [True, False, True, False], news)
        self.assertTrue(12 < ears.missed < 22, ears.missed)

    def test_the_end_does_not_wait_for_a_quieter_voice(self):
        sound = add(quiet(1) + voice(1, 120, -25) + quiet(4), (voice(.6, 200, -45) + quiet(.15)) * 8, noise(6, -70))
        self.assertEqual(len(listen(sound)[1]), 1)
        news = listen(sound, margin=12)[1]
        self.assertLess(news[-1][0], 4)

    def test_a_louder_voice_takes_over(self):
        """If a stranger was first, the user only has to talk."""
        other, me = voice(1, 200, -42), voice(1, 120, -25)
        sound = quiet(1) + other + quiet(1.5) + me + quiet(1.5) + other + quiet(1.5) + me[:RATE // 2] + quiet(1.5)
        news = listen(add(sound, noise(len(sound) / RATE, -65)), margin=12)[1]
        self.assertEqual(sum(what is True for _, what in news), 3, news)

    def test_others_are_turned_down_in_the_recording(self):
        ears = Ears(12)
        ears._usual.append(-25)
        data = pcm(add(quiet(.2) + voice(.8, 200, -42) + voice(1, 120, -25) + quiet(1), noise(3, -70)))
        words = next(what for what in ears.feed(data) if what is not True)
        samples = array("h", words)
        self.assertLess(max(map(abs, samples[:RATE // 10])), 100)
        self.assertGreater(max(samples), 3000)

    def test_someone_who_never_stops(self):
        ears = Ears()
        ears.voiced = lambda _step: True
        news = [what if what is True else len(what) / 2 / RATE for what in ears.feed(bytes(2 * RATE * 61))]
        self.assertEqual(news[:2], [True, 60])


if __name__ == "__main__":
    unittest.main()
