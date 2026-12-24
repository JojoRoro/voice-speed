"""Display portal frames locally. Construct, start and stop on the GTK thread."""

import os
from time import monotonic

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gdk, GLib, Gst, GstApp, GstVideo


def _texture(sample):
    info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
    buffer = sample.get_buffer()
    # The actual buffer may have more padding than the negotiated format.
    layout = GstVideo.buffer_get_video_meta(buffer) or info
    offset, stride = layout.offset[0], layout.stride[0]
    width, height = info.width, info.height
    row = width * 3
    size = stride * height
    if (width <= 0 or height <= 0 or stride < row or size > 128 * 1024**2
            or offset + size > buffer.get_size()):
        raise ValueError("Unsupported or incomplete picture. Sharing stopped.")
    pixels = buffer.extract_dup(offset, size)
    if len(pixels) != size:
        raise ValueError("Could not read the shared picture. Sharing stopped.")
    if all(pixels.count(b"\0", i, i + row) == row for i in range(0, size, stride)):
        raise ValueError("The shared picture is black. Sharing stopped.")
    return Gdk.MemoryTexture.new(
        width, height, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(pixels), stride
    )


class Preview:
    """Own one PipeWire remote fd and one stream for the lifetime of a share."""

    def __init__(self, fd, node_id, on_frame, on_error):
        self._fd = fd
        self._node_id = node_id
        self._on_frame = on_frame
        self._on_error = on_error
        self._pipeline = None
        self._sink: GstApp.AppSink | None = None
        self._timer = None

    def start(self):
        if self._fd is None or self._pipeline is not None:
            return
        try:
            if self._fd < 0 or not 0 <= self._node_id < 0xffffffff:
                raise ValueError
            Gst.init(None)
            self._pipeline = Gst.parse_launch(
                "pipewiresrc name=screen keepalive-time=0 resend-last=false ! "
                "videoconvert ! video/x-raw,format=RGB ! "
                "appsink name=preview max-buffers=1 drop=true sync=false "
                "enable-last-sample=false wait-on-eos=false"
            )
            source = self._pipeline.get_by_name("screen")
            source.set_property("fd", self._fd)
            source.set_property("path", str(self._node_id))
            self._sink = self._pipeline.get_by_name("preview")
            if self._pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError
        except (GLib.Error, RuntimeError, TypeError, ValueError, OverflowError):
            self.stop()
            self._on_error("Could not start the shared picture.")
            return
        self._started = monotonic()
        self._last_frame = None
        self._timer = GLib.timeout_add(66, self._poll)

    def _poll(self):
        try:
            bus = self._pipeline.get_bus()
            if bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS):
                raise ValueError("The desktop picture stream ended. Sharing stopped.")
            now = monotonic()
            if self._last_frame is None:
                if now - self._started >= 10:
                    raise ValueError("No picture arrived within 10 seconds. Sharing stopped.")
            elif now - self._last_frame >= 3:
                raise ValueError("No new frame for 3 seconds. The picture may be still "
                                 "or the stream may have stalled. Sharing stopped.")
            sample = self._sink.try_pull_sample(0)
            if sample is None:
                return GLib.SOURCE_CONTINUE
            # Equal pictures are fine. Only an arriving buffer renews freshness.
            texture = _texture(sample)
            self._last_frame = now
        except (GLib.Error, RuntimeError, TypeError, ValueError, OverflowError) as error:
            self._timer = None  # Returning SOURCE_REMOVE removes the active timer.
            self.stop()
            self._on_error(str(error) if isinstance(error, ValueError)
                           else "Could not display the shared picture. Sharing stopped.")
            return GLib.SOURCE_REMOVE
        self._on_frame(texture)
        return self._timer is not None

    def stop(self):
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None
        if self._pipeline is not None:
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline = self._sink = None
        if self._fd is not None and self._fd >= 0:
            os.close(self._fd)
        self._fd = None
