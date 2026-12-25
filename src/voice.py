"""The microphone: while a key is held, or left on and waiting for a voice.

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
ECHO = ("webrtcdsp probe=speakers echo-cancel=true echo-suppression-level=high noise-suppression=false "
        "gain-control=false limiter=false high-pass-filter=false")


class Recorder:
    def __init__(self, source=MICROPHONE, speakers=SPEAKERS):
        self._source, self._speakers = source, speakers
        self._pipeline = self._sink = self._ears = self._timer = None

    @property
    def live(self):
        """The microphone is on."""
        return self._pipeline is not None

    @property
    def speaking(self):
        """The user talks right now, or holds the key to do so."""
        return self.live and (self._ears is None or self._ears.speaking)

    def start(self):
        """Record everything until stop(). Raises RuntimeError with a message for the user."""
        self._open(f"{self._source} ! {SOUND}")

    def listen(self, begins, ends, lost):
        """Leave the microphone on. Calls begins() when a voice starts, ends(wav) after the last word and
        lost(message) if the microphone goes away. Raises RuntimeError as well.
        """
        self._calls = begins, ends, lost
        self._echo = self._speakers is not None
        self._listen()

    def _listen(self):
        plain = f"{self._source} ! {CLEAN}"
        if self._echo:
            try:
                self._open(f"{self._speakers} ! {SOUND} ! webrtcechoprobe name=speakers ! fakesink sync=false async=false "
                           f"{plain} ! {ECHO}")
            except RuntimeError:
                self._echo = False
        if not self._echo:
            self._open(plain)
        self._ears = Ears()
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

    def _poll(self):
        begins, ends, lost = self._calls
        timer = self._timer
        for news in self._ears.feed(self._take()):
            if news is True:
                begins()
            else:
                ends(wav(news))
            if self._timer != timer:  # switched off in the meantime
                return False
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
        sound = self._ears.finish() if self._ears else self._take()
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
