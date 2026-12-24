"""Synthetic buffers only. No desktop, portal or PipeWire connection."""

import os
import unittest
from unittest.mock import Mock, patch

try:
    from src import preview
except (ImportError, ValueError) as error:
    raise unittest.SkipTest(f"Run preview tests in the GNOME runtime: {error}") from error


def sample(data, padded=False):
    gst, video = preview.Gst, preview.GstVideo
    caps = gst.Caps.from_string("video/x-raw,format=RGB,width=1,height=2,framerate=1/1")
    buffer = gst.Buffer.new_wrapped(data)
    if padded:
        video.buffer_add_video_meta_full(
            buffer, video.VideoFrameFlags.NONE, video.VideoFormat.RGB,
            1, 2, 1, [2, 0, 0, 0], [8, 0, 0, 0],
        )
    return gst.Sample.new(buffer, caps, None, None)


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        preview.Gst.init(None)

    def test_black_ignores_prefix_and_row_padding(self):
        row = b"\0\0\0" + b"x" * 5
        with self.assertRaisesRegex(ValueError, "black"):
            preview._texture(sample(b"xx" + row * 2, padded=True))
        texture = preview._texture(sample(b"xx" + row + b"\xff" + row[1:], padded=True))
        self.assertEqual((texture.get_width(), texture.get_height()), (1, 2))

    def test_short_frame(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            preview._texture(sample(b"\xff" * 7))

    def test_static_then_stale(self):
        frames, errors = [], []
        fd, writer = os.pipe()
        os.close(writer)
        stream = preview.Preview(fd, 42, frames.append, errors.append)
        self.addCleanup(stream.stop)
        pipeline = Mock()
        pipeline.get_bus().pop_filtered.return_value = None
        sink = pipeline.get_by_name.return_value
        sink.try_pull_sample.return_value = sample(b"\xff" * 8)
        with (patch.object(preview.Gst, "parse_launch", return_value=pipeline),
              patch.object(preview.GLib, "timeout_add", return_value=1),
              patch.object(preview, "monotonic", side_effect=[0, 1, 3, 5, 6])):
            stream.start()
            self.assertTrue(stream._poll())
            self.assertTrue(stream._poll())
            sink.try_pull_sample.return_value = None
            self.assertTrue(stream._poll())
            self.assertFalse(stream._poll())
        self.assertEqual(len(frames), 2)
        self.assertEqual(len(errors), 1)
        self.assertIn("No new frame", errors[0])
        pipeline.set_state.assert_called_with(preview.Gst.State.NULL)
        with self.assertRaises(OSError):
            os.fstat(fd)
        stream.stop()
