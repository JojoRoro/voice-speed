"""Pictures of the shared screen, kept in memory only. Use on the GTK thread."""

import asyncio
import os
import sys
import threading
from time import monotonic

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gdk, GLib, Gst, GstApp, GstVideo  # noqa: F401, GstApp adds the sink methods

from vision import THUMB

FORMATS = {"BGRx": Gdk.MemoryFormat.B8G8R8X8, "BGRA": Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
           "RGBx": Gdk.MemoryFormat.R8G8B8X8, "RGBA": Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED}
LARGEST = 256 * 1024**2
# What a model sees is always this large. Inkling aims well in this size and shape, and often misses in others: it hit 38
# of 44 targets on a 1280x800 screen that was enlarged to it, and 12 without that. Whatever is missing becomes black.
FRAME = 1600, 1000


class Picture:
    """One frame, copied out of the stream so that the desktop can reuse its memory."""

    def __init__(self, sample):
        info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        buffer = sample.get_buffer()
        layout = GstVideo.buffer_get_video_meta(buffer) or info
        self.sample = sample
        self.width, self.height, self.stride = info.width, info.height, layout.stride[0]
        self.format = info.finfo.name
        size = self.stride * self.height
        if (self.format not in FORMATS or min(self.width, self.height) < 1 or size > LARGEST
                or self.stride < self.width * 4 or layout.offset[0] + size > buffer.get_size()):
            raise ValueError("The shared picture has an unsupported format.")
        self.data = buffer.extract_dup(layout.offset[0], size)
        self._thumb = None

    @property
    def black(self):
        """True for an all-black picture, whatever its transparency or padding."""
        return not any(any(self.data[c + y * self.stride:y * self.stride + self.width * 4:4])
                       for y in range(self.height) for c in range(3))

    @property
    def _red(self):
        return b"\x20\x20\xff\xff" if self.format.startswith("B") else b"\xff\x20\x20\xff"

    def texture(self):
        return Gdk.MemoryTexture.new(self.width, self.height, FORMATS[self.format],
                                     GLib.Bytes.new(self.data), self.stride)

    def patch(self, x, y, width, height):
        """Pixels of a rectangle around x, y. Sizes in pixels, the position from 0 to 1000."""
        left = min(max(int(x / 1000 * self.width - width / 2), 0), max(self.width - width, 0))
        top = min(max(int(y / 1000 * self.height - height / 2), 0), max(self.height - height, 0))
        right, bottom = min(left + width, self.width), min(top + height, self.height)
        return b"".join(self.data[row * self.stride + left * 4:row * self.stride + right * 4]
                        for row in range(top, bottom))

    def marked(self, x, y, width=400, height=170):
        """The surroundings of a point with a red frame around it, to show in an approval."""
        width, height = min(width, self.width), min(height, self.height)
        across, down = int(x / 1000 * self.width), int(y / 1000 * self.height)
        left = min(max(int(x / 1000 * self.width - width / 2), 0), self.width - width)
        top = min(max(int(y / 1000 * self.height - height / 2), 0), self.height - height)
        pixels = bytearray(self.patch(x, y, width, height))
        red = self._red
        for row in range(height):
            for column in range(width):
                away = max(abs(column + left - across), abs(row + top - down))
                if 13 <= away <= 15:
                    at = (row * width + column) * 4
                    pixels[at:at + 4] = red
        return Gdk.MemoryTexture.new(width, height, FORMATS[self.format], GLib.Bytes.new(bytes(pixels)), width * 4)

    def _convert(self, caps, data=None, width=None, height=None, form=None):
        width, height = width or self.width, height or self.height
        form = form or self.format
        buffer = Gst.Buffer.new_wrapped(data or self.data)
        if data is None:
            GstVideo.buffer_add_video_meta_full(
                buffer, GstVideo.VideoFrameFlags.NONE, GstVideo.VideoFormat.from_string(self.format),
                width, height, 1, [0, 0, 0, 0], [self.stride, 0, 0, 0])
        source = Gst.Caps.from_string(f"video/x-raw,format={form.replace('A', 'x')},width={width},"
                                      f"height={height},framerate=0/1,pixel-aspect-ratio=1/1")
        result = GstVideo.video_convert_sample(Gst.Sample.new(buffer, source, None, None),
                                               Gst.Caps.from_string(caps), 2 * Gst.SECOND)
        buffer = result.get_buffer()
        return buffer.extract_dup(0, buffer.get_size())

    def thumb(self):
        if self._thumb is None:
            self._thumb = self._convert(f"video/x-raw,format=GRAY8,width={THUMB[0]},height={THUMB[1]},"
                                        "pixel-aspect-ratio=1/1")
        return self._thumb

    def jpeg(self, longest=1600):
        scale = min(1, longest / max(self.width, self.height))
        return self._convert(f"image/jpeg,width={max(1, round(self.width * scale))},"
                             f"height={max(1, round(self.height * scale))},pixel-aspect-ratio=1/1")

    def framed(self, data=None, width=None, height=None):
        """A JPEG in the size of FRAME for a model, and the shares of its width and height that the picture fills.

        The picture is at the top left. In the middle, with a bar on each side, models miss more.
        """
        across, down = width or self.width, height or self.height
        scale = min(FRAME[0] / across, FRAME[1] / down)
        across, down = max(1, round(across * scale)), max(1, round(down * scale))
        pixels = self._convert(f"video/x-raw,format=BGRx,width={across},height={down},pixel-aspect-ratio=1/1",
                               data, width, height)
        if across < FRAME[0]:
            bar = bytes((FRAME[0] - across) * 4)
            pixels = b"".join(pixels[at:at + across * 4] + bar for at in range(0, down * across * 4, across * 4))
        pixels += bytes((FRAME[1] - down) * FRAME[0] * 4)
        jpeg = self._convert(f"image/jpeg,width={FRAME[0]},height={FRAME[1]},pixel-aspect-ratio=1/1", pixels, *FRAME, "BGRx")
        return jpeg, (across / FRAME[0], down / FRAME[1])

    def closer(self, x, y, ring=False):
        """A crop of about a quarter of each side. Returns the JPEG, its edges from 0 to 1000 and its shares of the frame.

        `ring` draws a red ring around the point.
        """
        width, height = min(max(self.width // 4, 320), self.width), min(max(self.height // 4, 240), self.height)
        left = min(max(int(x / 1000 * self.width - width / 2), 0), self.width - width)
        top = min(max(int(y / 1000 * self.height - height / 2), 0), self.height - height)
        crop = b"".join(self.data[row * self.stride + left * 4:row * self.stride + (left + width) * 4]
                        for row in range(top, top + height))
        if ring:
            crop = bytearray(crop)
            across, down = x / 1000 * self.width - left, y / 1000 * self.height - top
            radius = max(width / 50, 6)
            for row in range(max(int(down - radius) - 2, 0), min(int(down + radius) + 3, height)):
                for column in range(max(int(across - radius) - 2, 0), min(int(across + radius) + 3, width)):
                    if abs(((row - down) ** 2 + (column - across) ** 2) ** .5 - radius) <= max(radius / 8, 1):
                        crop[(row * width + column) * 4:(row * width + column) * 4 + 4] = self._red
            crop = bytes(crop)
        jpeg, shares = self.framed(crop, width, height)
        edges = (left / self.width, top / self.height, (left + width) / self.width, (top + height) / self.height)
        return jpeg, [e * 1000 for e in edges], shares


class Eyes:
    """One connection to the shared window or screen.

    The desktop only sends a frame when something changes, so silence is normal and the newest frame
    shows the present. The pointer is not in the pictures: its position arrives with every movement.
    Do not reconnect to refresh a picture. It is not needed, and the portal can block for a while.
    """

    def __init__(self, fd, node, size, on_picture, on_pointer, on_error):
        self.size = size  # logical size, None for a window
        self.pointer = None  # position from 0 to 1000, or None when it is elsewhere
        self._fd, self._node = fd, node
        self._on_picture, self._on_pointer, self._on_error = on_picture, on_pointer, on_error
        self.on_resize = lambda width, height: None  # told the new logical size, when a workspace changes its size
        self._shape = None  # of the newest frame, in pixels
        self._pipeline = self._timer = self._picture = None
        self._sample = None  # newest frame, set by GStreamer's thread
        self._spot = None  # newest pointer position in pixels, also set there

    async def start(self):
        """Wait for the first picture. Afterwards every new frame goes to on_picture."""
        try:
            Gst.init(None)
            self._pipeline = Gst.parse_launch(
                # The desktop has about three buffers. Copying gives each one back at once.
                "pipewiresrc name=screen use-bufferpool=false ! "
                "video/x-raw,format={BGRx,BGRA,RGBx,RGBA},max-framerate=30/1 ! "
                "appsink name=sink emit-signals=true sync=false enable-last-sample=false")
            # With a clock, GStreamer holds frames back by the desktop's timestamps, up to a second.
            self._pipeline.use_clock(None)
            source = self._pipeline.get_by_name("screen")
            source.set_property("fd", self._fd)
            source.set_property("path", str(self._node))
            self._pipeline.get_by_name("sink").connect("new-sample", self._arrived)
        except (GLib.Error, TypeError, OverflowError):
            self._fail("Could not start the shared picture.")
            return
        pipeline, end = self._pipeline, monotonic() + 10
        # Connecting can block, so it runs in a thread that does not keep the program alive.
        threading.Thread(target=pipeline.set_state, args=(Gst.State.PLAYING,), daemon=True).start()
        while self._pipeline and self._sample is None:
            if self._ended() or monotonic() > end:
                self._fail("No picture arrived. If you share a window, make sure it is not minimised.")
                return
            await asyncio.sleep(.03)
        if self._pipeline and self.latest:
            self._timer = GLib.timeout_add(15, self._poll)

    def _arrived(self, sink):
        """Runs in GStreamer's thread for every frame, so keep it short."""
        sample = sink.pull_sample()
        buffer = sample.get_buffer()
        mark = GstVideo.buffer_get_video_region_of_interest_meta_id(buffer, 0)
        self._spot = (mark.x, mark.y) if mark else None
        # The desktop marks a frame as corrupted when only the pointer moved. Its pixels are old.
        if not buffer.has_flags(Gst.BufferFlags.CORRUPTED):
            self._sample = sample
        return Gst.FlowReturn.OK

    @property
    def latest(self):
        """The newest picture, or None without a usable one."""
        sample = self._sample
        if sample and (self._picture is None or self._picture.sample is not sample):
            try:
                self._picture = Picture(sample)
            except ValueError as error:
                self._picture = None
                self._fail(str(error))
        return self._picture

    def _poll(self):
        if self._ended():
            self._timer = None
            self._fail("The shared picture ended.")
            return False
        spot, size = self._spot, self._sample.get_caps().get_structure(0)
        shape = size.get_value("width"), size.get_value("height")
        if self._shape and self.size and shape != self._shape:
            self.size = tuple(round(old * new / before) for old, new, before in zip(self.size, shape, self._shape))
            self.on_resize(*self.size)
        self._shape = shape
        pointer = spot and (spot[0] / shape[0] * 1000, spot[1] / shape[1] * 1000)
        if pointer != self.pointer:
            self.pointer = pointer
            self._on_pointer(pointer)
        if self._timer and self._on_picture and self._picture.sample is not self._sample and self.latest:
            self._on_picture(self.latest)
        return self._timer is not None

    def _ended(self):
        """True if the stream reported its end. The technical reason goes to the terminal."""
        message = self._pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
        if message and message.type == Gst.MessageType.ERROR:
            print("Picture stream:", *message.parse_error(), file=sys.stderr)
        return bool(message)

    def _fail(self, problem):
        self.stop()
        self._on_error(problem)

    def stop(self):
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None
        pipeline, self._pipeline = self._pipeline, None
        fd, self._fd = self._fd, None
        self._sample = None

        def end():
            if pipeline:
                pipeline.set_state(Gst.State.NULL)
            if fd is not None:
                os.close(fd)

        # Waits if connecting still blocks. Closing the portal session ends the sharing in any case.
        threading.Thread(target=end, daemon=True).start()
