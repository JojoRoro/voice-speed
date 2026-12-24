"""Import UI definitions without creating a window. Every connection is a fake."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    import main
except (ImportError, ValueError) as error:
    raise unittest.SkipTest(f"Run integration tests in the GNOME runtime: {error}") from error
finally:
    sys.path.pop(0)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.window = Mock(scope="proof", node=18, size=(640, 480))
        self.window.portal.input_session = "/session/test"
        self.window.pad.trial.active = True
        self.call = self.window.portal.connection.call

    def test_input_pairs(self):
        main.Window.send(self.window, "move", (320, 381))
        main.Window.send(self.window, "click", None)
        main.Window.send(self.window, "key", "e")
        self.assertEqual([(c.args[3], c.args[4].unpack()[2:]) for c in self.call.call_args_list],
                         [("NotifyPointerMotionAbsolute", (18, 320.0, 381.0)),
                          ("NotifyPointerButton", (272, 1)), ("NotifyPointerButton", (272, 0)),
                          ("NotifyKeyboardKeysym", (101, 1)), ("NotifyKeyboardKeysym", (101, 0))])

    def test_refuse_outside_proof(self):
        main.Window.send(self.window, "move", (640, 20))
        main.Window.send(self.window, "key", "\n")
        self.window.pad.trial.active = False
        main.Window.send(self.window, "click", None)
        self.window.pad.trial.active = True
        for scope in ("window", "monitor", None):
            self.window.scope = scope
            main.Window.send(self.window, "click", None)
        self.window.scope = "proof"
        self.window.portal.input_session = None
        main.Window.send(self.window, "click", None)
        self.call.assert_not_called()

    def test_private_bus_and_output_required(self):
        display = Mock()
        monitors = display.get_monitors.return_value
        monitors.get_n_items.return_value = 1
        output = monitors.get_item.return_value
        output.get_connector.return_value = "WL-1"
        output.get_geometry.return_value = Mock(width=1280, height=800)
        with patch.object(main.Gio, "bus_get_sync") as bus, patch.dict(os.environ, PROOF_BUS=""):
            self.assertIsNone(main.workspace_size(display))
            bus.assert_not_called()
            os.environ["PROOF_BUS"] = "a" * 32
            reply = bus.return_value.call_sync.return_value
            reply.unpack.return_value = ("b" * 32,)
            self.assertIsNone(main.workspace_size(display))
            reply.unpack.return_value = ("a" * 32,)
            self.assertEqual(main.workspace_size(display), (1280, 800))
            output.get_connector.return_value = "eDP-1"
            self.assertIsNone(main.workspace_size(display))
            output.get_connector.return_value = "WL-1"
            monitors.get_n_items.return_value = 2
            self.assertIsNone(main.workspace_size(display))

    def test_workspace_controls_hidden_on_normal_desktop(self):
        for size in (None, (1280, 800)):
            with self.subTest(size=size):
                window = Mock(size=size, checks=2, access=True)
                main.Window.idle(window, "Idle")
                window.workspace.set_visible.assert_called_once_with(bool(size))
                window.verified.set_visible.assert_called_once_with(bool(size))

    def test_marker_at_fractional_scale(self):
        for scale in (1, 1.25, 1.5, 2):
            with self.subTest(scale=scale):
                pad = Mock(size=(256, 16), last_seen=0)
                pad.get_width.return_value = 256
                pad.get_height.return_value = 16
                rect = Mock()
                rect.get_x.return_value = rect.get_y.return_value = 0
                rect.get_width.return_value = 256
                rect.get_height.return_value = 16
                pad.marker.compute_bounds.return_value = (True, rect)
                pad.bits = 0x5555
                row = (bytes([22] * 3) * int(16 * scale) +
                       bytes([232] * 3) * int(16 * scale)) * 8
                height = int(16 * scale)
                pixels = main.GLib.Bytes.new(row * height)
                texture = main.Gdk.MemoryTexture.new(int(256 * scale), height,
                                                    main.Gdk.MemoryFormat.R8G8B8, pixels, len(row))
                main.Pad.frame(pad, texture)
                self.assertGreater(pad.last_seen, 0)
                pad.bits ^= 1
                pad.last_seen = 0
                main.Pad.frame(pad, texture)
                self.assertEqual(pad.last_seen, 0)
