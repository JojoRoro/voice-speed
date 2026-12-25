"""The microphone: left on and waiting for a voice.

Sound stays in memory. Only recordings with a voice go to the chosen speech provider.
"""

import io
import wave

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
from gi.repository import GLib, Gst, GstApp  # noqa: F401

from hearing import RATE, Ears

LONGEST = 60  # seconds
MICROPHONE = 'pulsesrc client-name="Voice Speed"'
SPEAKERS = f"{MICROPHONE} device=@DEFAULT_MONITOR@"
SOUND = f"audioconvert ! audioresample ! audio/x-raw,format=S16LE,rate={RATE},channels=1"
# Hum below any voice would hide the pitch.
CLEAN = f"audioconvert ! audiocheblimit mode=high-pass cutoff=100 poles=4 ! {SOUND}"
# What the speakers play also reaches the microphone. This takes it out again, so that a video is not heard as the user.
# It must know what was played first, so the microphone waits 0.1 s. Otherwise a late piece now and then stays in.
ECHO = ("queue min-threshold-time=100000000 max-size-time=0 max-size-bytes=0 max-size-buffers=0 ! "
        "webrtcdsp probe=speakers echo-cancel=true echo-suppression-level=high noise-suppression=false "
        "gain-control=false limiter=false high-pass-filter=false")


class Recorder:
    def __init__(self, source=MICROPHONE, speakers=SPEAKERS):
        self._source, self._speakers = source, speakers
        self._pipeline = self._sink = self._ears = self._timer = None
        self._margin = None
        self.computer = False  # also hear what this computer plays. Counts from the next time the microphone is opened
        self.missed = lambda difference: None  # told when a voice was left out, and how many dB quieter it was

    @property
    def margin(self):
        """Voices this many dB quieter than the user do not count while the microphone is left on. None hears all."""
        return self._margin

    @margin.setter
    def margin(self, value):
        self._margin = value
        if self._ears:
            self._ears.margin = value

    @property
    def live(self):
        """The microphone is on."""
        return self._pipeline is not None

    @property
    def hears_computer(self):
        """What the computer plays is in the recordings too."""
        return self.live and self.computer and self._echo

    @property
    def speaking(self):
        """The user talks right now."""
        return self.live and self._ears is not None and self._ears.speaking

    def listen(self, begins, ends, lost):
        """Leave the microphone on. Calls begins() when a voice starts, ends(wav) after the last word,
        ends(None) if it was somebody else after all, and lost(message) if the microphone goes away. Raises RuntimeError with
        a message for the user.
        """
        self._calls = begins, ends, lost
        self._echo = self._speakers is not None
        self._checks = 4 if self._echo else 0
        self._listen()

    def _listen(self):
        plain = f"{self._source} ! {CLEAN}"
        if self._echo:
            try:
                played = f"{self._speakers} ! {SOUND} ! webrtcechoprobe name=speakers"
                if self.computer:  # without the echo, but with the original
                    self._open(f"{played} ! tee name=both ! queue ! fakesink name=played sync=false async=false "
                               f"both. ! queue ! mix. {plain} ! {ECHO} ! mix. audiomixer name=mix ! {SOUND}")
                else:
                    self._open(f"{played} ! fakesink name=played sync=false async=false {plain} ! {ECHO}")
            except RuntimeError:
                self._echo = False
        if not self._echo:
            self._open(plain)
        self._ears = Ears(self._margin)
        self._timer = GLib.timeout_add(40, self._poll)

    def _open(self, description):
        Gst.init(None)
        try:
            self._pipeline = Gst.parse_launch(
                f"{description} ! "
                f"appsink name=sink sync=false max-time={LONGEST * Gst.SECOND} max-buffers=0 max-bytes=0 drop=true")
            self._sink = self._pipeline.get_by_name("sink")
            if self._pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError
        except (GLib.Error, RuntimeError):
            self.cancel()
            raise RuntimeError("The microphone could not be opened.") from None

    def _take(self):
        sound = bytearray()
        while sample := self._sink.try_pull_sample(0):
            buffer = sample.get_buffer()
            sound += buffer.extract_dup(0, buffer.get_size())
        return bytes(sound)

    def _out_of_step(self):
        """GStreamer rarely starts a stream with a time that is more than a year off. The echo would then stay in."""
        samples = [sink.get_property("last-sample") for sink in (self._sink, self._pipeline.get_by_name("played"))]
        if not all(samples):
            return False  # too early to tell
        self._checks -= 1
        here, played = (sample.get_buffer().pts for sample in samples)
        if abs(here - played) > Gst.SECOND:
            return True
        self._checks = 0
        return False

    def _poll(self):
        begins, ends, lost = self._calls
        if self._echo and self._checks and self._out_of_step():
            self.cancel()
            try:
                self._listen()
            except RuntimeError as error:
                lost(str(error))
            return False
        timer = self._timer
        for news in self._ears.feed(self._take()):
            if news is True:
                begins()
            else:
                ends(wav(news) if news else None)
            if self._timer != timer:  # switched off in the meantime
                return False
        if self._ears.missed is not None:
            difference, self._ears.missed = self._ears.missed, None
            self.missed(difference)
        if self._pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS):
            echo = self._echo
            self.cancel()
            try:
                if not echo:
                    raise RuntimeError
                self._echo = False  # the microphone alone may still work
                self._listen()
            except RuntimeError:
                lost("The microphone is gone.")
            return False
        return True

    def stop(self):
        """Close the microphone. Returns a WAV file as bytes, or None if there is nothing that could be speech."""
        if not self._pipeline:
            return None
        sound = self._ears.finish()
        self.cancel()
        if not sound or len(sound) < RATE * 2 * .3:
            return None
        return wav(sound[-LONGEST * RATE * 2:])

    def cancel(self):
        """Close the microphone and forget the recording."""
        if self._timer:
            GLib.source_remove(self._timer)
        if self._pipeline:
            self._pipeline.set_state(Gst.State.NULL)
        self._pipeline = self._sink = self._ears = self._timer = None


def wav(samples):
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples)
    return file.getvalue()
