"""Exercise the portal protocol with GLib variants and no desktop connection."""

import unittest
from unittest.mock import Mock, patch

import portal as p

V = p.GLib.Variant


class FakeBus:
    def __init__(self):
        self.signals = {}
        self.sent = []
        self.closed = []
        self.pending = []
        self.opened = None
        self.fds = Mock()
        self.fds.get.return_value = 82

    def get_unique_name(self):
        return ":1.42"

    def signal_subscribe(self, sender, interface, signal, path, arg, flags, callback):
        key = interface, signal, path
        self.signals[key] = callback
        return key

    def signal_unsubscribe(self, key):
        del self.signals[key]

    def emit(self, interface, signal, path, parameters):
        callback = self.signals[interface, signal, path]
        callback(self, ":1.10", path, interface, signal, parameters)

    def call(self, name, path, interface, method, params, reply, flags, timeout, cancel, callback, *data):
        self.sent.append((interface, method))
        if method == "Close":
            self.closed.append((interface, path))
        else:
            self.pending.append((interface, method, params, callback))

    def call_finish(self, result):
        return result

    def call_with_unix_fd_list(self, name, path, interface, method, params, reply,
                               flags, timeout, fds, cancel, callback, *data):
        self.sent.append((interface, method))
        self.opened = lambda: callback(self, (V("(h)", (0,)), self.fds), *data)

    def call_with_unix_fd_list_finish(self, result):
        return result


class PortalTests(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.enterContext(patch.object(p.Gio, "bus_get_sync", return_value=self.bus))
        self.error, self.stop, self.ready = Mock(), Mock(), Mock()
        self.shortcut = Mock()
        self.portal = p.Portal(self.error, self.stop, self.shortcut)
        self.addCleanup(self.portal.close)

    def respond(self, interface, method, signature, results=None, code=0):
        actual, name, params, replied = self.bus.pending.pop(0)
        self.assertEqual((actual, name, params.get_type_string()), (interface, method, signature))
        args = params.unpack()
        options = args[-1]
        self.assertEqual(options.get("persist_mode", 0), 0)
        self.assertNotIn("restore_token", options)
        request = f"{p.PATH}/request/1_42/{options['handle_token']}"
        if method in {"CreateSession", "CreateMonitor"} and not code:
            session = f"{p.PATH}/session/1_42/{options['session_handle_token']}"
            results = {"session_handle": V("o" if method == "CreateMonitor" else "s", session)}
        # A fast portal may emit Response before the method reply.
        self.bus.emit(p.REQUEST, "Response", request, V("(ua{sv})", (code, results or {})))
        replied(self.bus, V("(o)", (request,)))
        return args

    def bind(self, **keys):
        bound = Mock()
        self.portal.bind_shortcuts(bound)
        self.respond(p.SHORTCUTS, "CreateSession", "(a{sv})")
        keys = keys or {"stop": "Super+Shift+Backspace"}
        shortcuts = [(name, {"trigger_description": V("s", key)}) for name, key in keys.items()]
        session, offered, _, _ = self.respond(
            p.SHORTCUTS, "BindShortcuts", "(oa(sa{sv})sa{sv})",
            {"shortcuts": V("a(sa{sv})", shortcuts)})
        self.assertEqual([item[0] for item in offered], ["stop", "allow", "talk", "type"])
        bound.assert_called_once_with({name: key for name, key in keys.items() if key})
        return session

    def press(self, session, name, signal="Activated"):
        self.bus.emit(p.SHORTCUTS, signal, p.PATH, V("(osta{sv})", (session, name, 0, {})))

    def lock_state(self, session, locked):
        state = {"screensaver-active": V("b", locked), "session-state": V("u", 1)}
        self.bus.emit(p.INHIBIT, "StateChanged", p.PATH, V("(oa{sv})", (session, state)))

    def watch_lock(self):
        unlocked = Mock()
        with patch.object(p.GLib, "timeout_add_seconds") as timer:
            self.portal.watch_lock(unlocked)
        _, options = self.respond(p.INHIBIT, "CreateMonitor", "(sa{sv})")
        unlocked.assert_not_called()
        session = f"{p.PATH}/session/1_42/{options['session_handle_token']}"
        return session, unlocked, timer.call_args.args[1]

    def share(self, scope, sources, devices=3):
        interface = p.SCREENCAST if scope == "window" else p.REMOTE
        if scope == "screen":
            lock, unlocked, _ = self.watch_lock()
            self.lock_state(lock, False)
            unlocked.assert_called_once_with()
        self.portal.share(scope, self.ready)
        self.respond(interface, "CreateSession", "(a{sv})")
        if scope != "window":
            _, options = self.respond(p.REMOTE, "SelectDevices", "(oa{sv})")
            self.assertEqual(options["types"], 3)
        session, options = self.respond(p.SCREENCAST, "SelectSources", "(oa{sv})")
        self.assertEqual(options["types"], 2 if scope == "window" else 1)
        self.assertFalse(options["multiple"])
        self.assertEqual(options["cursor_mode"], 4)
        streams = [(i, {"source_type": V("u", kind)}) for i, kind in enumerate(sources, 42)]
        self.respond(interface, "Start", "(osa{sv})",
                     {"streams": V("a(ua{sv})", streams), "devices": V("u", devices)})
        return session

    def test_one_window_never_requests_input(self):
        self.share("window", [2])
        self.bus.opened()
        self.ready.assert_called_once_with(82, 42, {"source_type": 2})
        self.assertIsNone(self.portal.input_session)
        self.assertEqual(self.bus.sent, [(p.SCREENCAST, method) for method in
                         ("CreateSession", "SelectSources", "Start", "OpenPipeWireRemote")])

    def test_the_workspace_has_its_own_connection(self):
        room = self.bus = FakeBus()
        room.connect, room.disconnect, room.close = Mock(return_value=7), Mock(), Mock()
        with patch.object(p.Gio, "bus_get_sync", side_effect=AssertionError):
            self.portal = p.Portal(self.error, self.stop, connection=room)
        self.addCleanup(self.portal.close)
        session = self.share("workspace", [1])
        room.opened()
        self.ready.assert_called_once()
        self.assertEqual(self.portal.input_session, session)
        room.connect.call_args.args[1]()  # its window was closed
        self.stop.assert_called_once_with("The workspace was closed")
        self.portal.close()
        room.close.assert_called_once()

    def test_shortcut_halts_pending_open(self):
        shortcut = self.bind()
        self.share("screen", [1])
        self.press(shortcut, "other")
        self.stop.assert_not_called()
        self.press("/another/session", "stop")
        self.stop.assert_not_called()
        self.press(shortcut, "stop")
        self.press(shortcut, "stop")
        self.stop.assert_called_once()
        self.bus.opened()
        self.bus.fds.get.assert_not_called()
        self.ready.assert_not_called()
        self.assertIsNone(self.portal.input_session)

    def test_other_shortcuts(self):
        session = self.bind(stop="A", allow="B", talk="", type="C")
        self.press(session, "allow")
        self.press(session, "talk")
        self.press(session, "talk", "Deactivated")
        self.press(session, "type")
        self.press("/another/session", "allow")
        self.assertEqual([call.args for call in self.shortcut.call_args_list],
                         [("allow", True), ("talk", True), ("talk", False), ("type", True)])
        self.stop.assert_not_called()
        self.portal.close()
        self.assertFalse(self.bus.signals)

    def test_no_input_without_lock_monitor(self):
        self.portal.share("screen", self.ready)
        self.error.assert_called_once()
        self.assertNotIn((p.REMOTE, "CreateSession"), self.bus.sent)

    def test_stop_shortcut_removed(self):
        shortcut = self.bind()
        self.bus.emit(p.SHORTCUTS, "ShortcutsChanged", p.PATH, V("(oa(sa{sv}))", (shortcut, [])))
        self.stop.assert_called_once()

    def test_lock_stops_without_auto_resume(self):
        session, unlocked, _ = self.watch_lock()
        self.lock_state(session, False)
        self.lock_state(session, True)
        self.lock_state(session, False)
        self.stop.assert_called_once()
        unlocked.assert_called_once_with()

    def test_missing_lock_signal(self):
        _, unlocked, timeout = self.watch_lock()
        self.assertFalse(timeout())
        self.error.assert_called_once()
        unlocked.assert_not_called()
        self.assertFalse(self.bus.signals)

    def test_share_revoked(self):
        self.bind()
        session = self.share("screen", [1])
        self.bus.opened()
        self.assertEqual(self.portal.input_session, session)
        self.bus.emit(p.SESSION, "Closed", session, V("(a{sv})", ({},)))
        self.stop.assert_called_once()
        self.assertIsNone(self.portal.input_session)

    def test_input_goes_to_the_open_session_only(self):
        self.portal.send_input(42, "NotifyKeyboardKeysym", "iu", 97, 1)
        self.assertEqual(self.bus.pending, [])
        session = self.share("screen", [1])
        self.bus.opened()
        self.portal.send_input(42, "NotifyPointerMotionAbsolute", "dd", 1.5, 2.5)
        self.portal.send_input(42, "NotifyPointerButton", "iu", 272, 1)
        sent = [(method, params.unpack()) for _, method, params, _ in self.bus.pending]
        self.assertEqual(sent, [("NotifyPointerMotionAbsolute", (session, {}, 42, 1.5, 2.5)),
                                ("NotifyPointerButton", (session, {}, 272, 1))])
        self.portal.close()
        self.portal.send_input(42, "NotifyPointerButton", "iu", 272, 0)
        self.assertEqual(len(self.bus.pending), 2)

    def test_refused_input_stops(self):
        self.share("screen", [1])
        self.bus.opened()
        self.portal.send_input(42, "NotifyPointerButton", "iu", 272, 1)
        with patch.object(self.bus, "call_finish", side_effect=p.GLib.Error("no")):
            callback = self.bus.pending.pop()[3]
            callback(self.bus, None, self.portal.input_session)
        self.stop.assert_called_once()

    def test_portal_disappeared(self):
        self.share("window", [2])
        self.bus.emit("org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus",
                      V("(sss)", (p.NAME, ":1.10", "")))
        self.bus.opened()
        self.stop.assert_called_once()
        self.ready.assert_not_called()

    def test_cancelled_dialog(self):
        self.portal.share("window", self.ready)
        self.respond(p.SCREENCAST, "CreateSession", "(a{sv})", code=1)
        self.error.assert_called_once()
        self.assertFalse(self.bus.pending)
        self.assertFalse(self.bus.signals)

    def test_close_ignores_queued_response(self):
        self.portal.share("window", self.ready)
        key = next(k for k in self.bus.signals if k[0] == p.REQUEST)
        queued = self.bus.signals[key]
        self.portal.close()
        self.portal.close()
        self.assertEqual([kind for kind, _ in self.bus.closed], [p.REQUEST, p.SESSION])
        self.assertFalse(self.bus.signals)
        queued(self.bus, ":1.10", key[2], p.REQUEST, "Response", V("(ua{sv})", (1, {})))
        self.error.assert_not_called()
        self.ready.assert_not_called()

    def test_wrong_source(self):
        self.share("window", [1])
        self.error.assert_called_once()
        self.assertIsNone(self.bus.opened)

    def test_multiple_sources(self):
        self.share("window", [2, 2])
        self.error.assert_called_once()
        self.assertIsNone(self.bus.opened)

    def test_wrong_devices(self):
        self.bind()
        self.share("screen", [1], devices=7)
        self.error.assert_called_once()
        self.assertIsNone(self.bus.opened)
