"""Push-to-talk recording. Audio stays in memory and goes only to the chosen speech provider."""

import io
import wave

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
from gi.repository import GLib, Gst, GstApp  # noqa: F401

RATE = 16000
LONGEST = 60  # seconds


class Recorder:
    def __init__(self, source="pulsesrc client-name=\"Voice Speed\""):
        self._source = source
        self._pipeline = self._sink = None

    @property
    def live(self):
        return self._pipeline is not None

    def start(self):
        """Open the microphone. Raises RuntimeError with a message for the user."""
        Gst.init(None)
        try:
            self._pipeline = Gst.parse_launch(
                f"{self._source} ! audioconvert ! audioresample ! audio/x-raw,format=S16LE,rate={RATE},channels=1 ! "
                f"appsink name=sink sync=false max-time={LONGEST * Gst.SECOND} max-buffers=0 max-bytes=0 drop=true")
            self._sink = self._pipeline.get_by_name("sink")
            if self._pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError
        except (GLib.Error, RuntimeError):
            self.cancel()
            raise RuntimeError("The microphone could not be opened.") from None

    def stop(self):
        """Close the microphone. Returns a WAV file as bytes, or None if it is too short to be speech."""
        if not self._pipeline:
            return None
        sound = bytearray()
        while sample := self._sink.try_pull_sample(0):
            buffer = sample.get_buffer()
            sound += buffer.extract_dup(0, buffer.get_size())
        self.cancel()
        if len(sound) < RATE * 2 * .3:
            return None
        return wav(bytes(sound[-LONGEST * RATE * 2:]))

    def cancel(self):
        """Close the microphone and forget the recording."""
        if self._pipeline:
            self._pipeline.set_state(Gst.State.NULL)
        self._pipeline = self._sink = None


def wav(samples):
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples)
    return file.getvalue()
