"""Pictures and sound from GStreamer test sources. No screen and no microphone."""

import io
from pathlib import Path
import tempfile
import time
import unittest
import wave

import gi

try:
    gi.require_version("Gst", "1.0")
    import eyes
    import voice
    from eyes import GLib, Gst, Picture
except (ImportError, ValueError) as error:
    raise unittest.SkipTest(f"Run media tests in the GNOME runtime: {error}") from error

from tests.test_hearing import pcm, quiet, voice as speech
from vision import cells, changed


def picture(pattern="smpte", width=1003, height=600, form="BGRx"):
    pipeline = Gst.parse_launch(f"videotestsrc num-buffers=1 pattern={pattern} ! "
                                f"video/x-raw,format={form},width={width},height={height} ! appsink name=sink")
    pipeline.set_state(Gst.State.PLAYING)
    try:
        return Picture(pipeline.get_by_name("sink").try_pull_sample(5 * Gst.SECOND))
    finally:
        pipeline.set_state(Gst.State.NULL)


class PictureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gst.init(None)

    def test_black(self):
        for form in eyes.FORMATS:
            self.assertTrue(picture("black", form=form).black)
            self.assertFalse(picture("smpte", form=form).black)

    def test_thumbnails_and_patches(self):
        colours, black = picture(), picture("black")
        self.assertEqual(len(colours.thumb()), 320 * 180)
        self.assertGreater(len(cells(colours.thumb(), black.thumb())), 300)
        self.assertEqual(cells(colours.thumb(), picture().thumb()), set())
        for x, y in ((0, 0), (500, 500), (1000, 1000)):
            self.assertEqual(len(colours.patch(x, y, 40, 20)), 40 * 20 * 4)
        self.assertGreater(changed(colours.patch(500, 200, 40, 40), black.patch(500, 200, 40, 40)), .9)

    def test_jpeg_sizes(self):
        def size(jpeg):
            self.assertEqual(jpeg[:3], b"\xff\xd8\xff")
            at = 2
            while jpeg[at + 1] not in (0xc0, 0xc2):
                at += 2 + int.from_bytes(jpeg[at + 2:at + 4])
            return int.from_bytes(jpeg[at + 7:at + 9]), int.from_bytes(jpeg[at + 5:at + 7])
        large = picture(width=3000, height=1500)
        self.assertEqual(size(large.jpeg()), (1600, 800))
        self.assertEqual(size(picture(width=640, height=480).jpeg()), (640, 480))
        jpeg, edges, shares = large.closer(1000, 0)
        self.assertEqual((size(jpeg), edges, shares), ((1600, 1000), [750, 0, 1000, 250], (1, .8)))

    def pixels(self, jpeg, form="GRAY8"):
        with tempfile.NamedTemporaryFile(suffix=".jpg") as file:
            file.write(jpeg)
            file.flush()
            pipeline = Gst.parse_launch(f"filesrc location={file.name} ! jpegdec ! videoconvert ! video/x-raw,format={form} ! "
                                        "appsink name=sink")
            pipeline.set_state(Gst.State.PLAYING)
            buffer = pipeline.get_by_name("sink").try_pull_sample(5 * Gst.SECOND).get_buffer()
            pipeline.set_state(Gst.State.NULL)
        return buffer.extract_dup(0, buffer.get_size())

    def test_a_ring_shows_where_a_click_landed(self):
        for form in ("BGRx", "RGBx"):
            large = picture("white", 1600, 1000, form)
            for ring in (False, True):
                data = self.pixels(large.closer(500, 500, ring)[0], "RGBx")

                def colour(x, y):
                    return tuple(value > 128 for value in data[(y * 1600 + x) * 4:(y * 1600 + x) * 4 + 3])
                self.assertEqual(colour(800, 500), (True, True, True))
                self.assertEqual(colour(800 + 32, 500), (True, not ring, not ring))

    def test_models_always_get_the_same_shape(self):
        """The picture is at the top left, and the rest is black."""
        for width, height, shares in ((1600, 900, (1, .9)), (2880, 1920, (.9375, 1)), (1280, 800, (1, 1)), (1003, 600, (1, .957)),
                                      (640, 480, (.833, 1)), (500, 2000, (.156, 1))):
            jpeg, filled = picture("white", width, height).framed()
            data = self.pixels(jpeg)
            self.assertEqual(len(data), 1600 * 1000)
            for x, y in ((0, 0), (1590, 0), (0, 990), (1590, 990), (int(1600 * filled[0]) - 12, int(1000 * filled[1]) - 12)):
                white = x < 1600 * filled[0] and y < 1000 * filled[1]
                self.assertEqual(data[y * 1600 + x] > 128, white, (width, height, x, y))
            for share, wanted in zip(filled, shares):
                self.assertAlmostEqual(share, wanted, delta=.001)

    def test_other_formats_are_refused(self):
        with self.assertRaises(ValueError):
            picture(form="I420", width=640)


class RecorderTests(unittest.TestCase):
    def listen(self, sound, speakers=None, live="", wait=6, computer=False):
        """What a microphone that is left on makes of this sound."""
        with tempfile.TemporaryDirectory() as folder:
            def source(name, samples):
                (Path(folder) / name).write_bytes(voice.wav(pcm(samples)))
                return f"filesrc location={folder}/{name} ! wavparse ! audioconvert{live}"
            recorder = voice.Recorder(source("microphone", sound), speakers and source("speakers", speakers))
            recorder.computer = computer
            news = []
            recorder.listen(lambda: news.append("begins"), news.append, lambda why: news.append(why))
            self.assertEqual((recorder.live, recorder.speaking, recorder.hears_computer), (True, False, computer))
            end = time.monotonic() + wait
            while recorder.live and time.monotonic() < end:
                GLib.MainContext.default().iteration(False)
                time.sleep(.005)
            recorder.cancel()
        return news

    def test_left_on(self):
        begins, sound, lost = self.listen(quiet(1) + speech(1) + quiet(1.5))
        self.assertEqual((begins, lost), ("begins", "The microphone is gone."))
        with wave.open(io.BytesIO(sound)) as file:
            self.assertTrue(1.2 < file.getnframes() / file.getframerate() < 2)

    def test_the_speakers_are_not_the_user(self):
        """The microphone also hears the speakers, a little later and quieter."""
        playing = quiet(.3) + speech(1.2, 200) + quiet(.3) + speech(1.2, 150) + quiet(1)
        echo = [.3 * s for s in quiet(.05) + playing]
        live = " ! identity sync=true"
        self.assertIn("begins", self.listen(echo, None, live))
        self.assertNotIn("begins", self.listen(echo, playing, live, 3.8))

    def test_a_call_is_heard_with_the_microphone(self):
        """For a conference. Both sides are in the recording, and the echo is not there twice."""
        live = " ! identity sync=true"
        for sound, played in ((quiet(3.5), quiet(.4) + speech(1.2, 200) + quiet(2)),
                              (quiet(.4) + speech(1.2, 120) + quiet(2), quiet(3.5))):
            begins, words, *_ = self.listen(sound, played, live, 3.6, computer=True)
            self.assertEqual(begins, "begins")
            with wave.open(io.BytesIO(words)) as file:
                self.assertTrue(1.2 < file.getnframes() / file.getframerate() < 2.2)

    def test_without_speakers_the_microphone_still_works(self):
        recorder = voice.Recorder("audiotestsrc is-live=true", "filesrc location=/nonexistent ! wavparse")
        recorder.computer = True
        recorder.listen(None, None, None)
        self.assertEqual((recorder.live, recorder.hears_computer), (True, False))
        recorder.cancel()

    def test_streams_that_are_out_of_step_are_opened_again(self):
        """GStreamer sometimes counts from the 2**32nd piece of 10 ms. The echo would then stay in."""
        year, right = "num-buffers=200 timestamp-offset=42949672960000000", "is-live=true"
        for odd, opens in ((1, 2), (99, 5)):  # it goes on after a few attempts
            recorder = voice.Recorder("audiotestsrc is-live=true wave=silence", f"audiotestsrc wave=silence {year}")
            opened, real = [], recorder._open

            def reopen(description):
                opened.append(description)
                real(description if len(opened) <= odd else description.replace(year, right))
            recorder._open = reopen
            recorder.listen(self.fail, self.fail, self.fail)
            end = time.monotonic() + 2.5
            while time.monotonic() < end:
                GLib.MainContext.default().iteration(False)
                time.sleep(.005)
            self.assertEqual((len(opened), recorder.live), (opens, True))
            recorder.cancel()

    def test_no_microphone(self):
        recorder = voice.Recorder("filesrc location=/nonexistent ! wavparse")
        with self.assertRaises(RuntimeError):
            recorder.listen(None, None, None)
        self.assertFalse(recorder.live)


if __name__ == "__main__":
    unittest.main()
