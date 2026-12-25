"""Desktop portal client: global shortcuts, one screen share and its input permission.

Everything is asynchronous on the GLib main loop. Only hands.py decides what input to send;
send_input() below passes it on while the user's session is open.
"""

import secrets

from gi.repository import Gio, GLib

NAME = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
INHIBIT = "org.freedesktop.portal.Inhibit"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"

# Suggestions. The user decides, and may leave any of them empty.
SHORTCUT_KEYS = {
    "stop": ("Stop the agent", "LOGO+SHIFT+BackSpace"),
    "allow": ("Allow the action shown", "LOGO+SHIFT+Return"),
    "talk": ("Turn the microphone on or off", "LOGO+SHIFT+space"),  # once held to talk, so KDE knows this name
    "type": ("Type to the agent", "LOGO+SHIFT+t"),
}
MONITOR, WINDOW = 1, 2
KEYBOARD_AND_POINTER = 1 | 2
POINTER_AS_DATA = 4  # its position comes with every movement, and it is not painted into the picture

# scope: (interface that owns the session, required source type)
SCOPES = {
    "window": (SCREENCAST, WINDOW),
    "screen": (REMOTE, MONITOR),
    "workspace": (REMOTE, MONITOR),  # the only screen of a separate desktop, see workspace.py
}


class Portal:
    """Use one Portal per session, from the main thread.

    on_error(message): setup failed; everything has already been closed.
    on_stop(reason): called at most once. Pending setup is already cancelled,
    but sessions stay open so the caller can release held input. The caller
    must then call close().
    on_shortcut(name, pressed): "allow", "talk" or "type" went down or up.
    """

    def __init__(self, on_error, on_stop, on_shortcut=lambda name, pressed: None, connection=None):
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.input_session = None
        self._on_error = on_error
        self._on_stop = on_stop
        self._on_shortcut = on_shortcut
        self._cancellable = Gio.Cancellable()
        self._halted = False
        self._closed = False
        self._subscriptions = []
        self._requests = {}  # request path -> signal subscription
        self._sessions = set()
        self._shortcut_session = None
        self._share_session = None
        self._lock_session = None
        self._unlocked = False
        self._triggers = None
        # A crashed portal cannot emit Session.Closed, so watch its bus name too.
        self._subscriptions.append(self.connection.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", NAME, Gio.DBusSignalFlags.NONE,
            self._on_owner_changed))
        self._lost = connection and connection.connect("closed", lambda *_: self._stop("The workspace was closed"))

    # Public API

    def bind_shortcuts(self, ready):
        """Register the shortcuts, then call ready({name: key description}).

        A name is missing when it has no key. Without a stop key the caller must warn the user.
        """
        if self._closed or self._shortcut_session:
            raise RuntimeError("bind_shortcuts can be used once, before close")
        self._subscribe(SHORTCUTS, "Activated", PATH, self._on_activated)
        self._subscribe(SHORTCUTS, "Deactivated", PATH, self._on_deactivated)
        self._subscribe(SHORTCUTS, "ShortcutsChanged", PATH, self._on_shortcuts_changed)

        def created():
            wanted = [(name, {"description": GLib.Variant("s", description),
                              "preferred_trigger": GLib.Variant("s", keys)})
                      for name, (description, keys) in SHORTCUT_KEYS.items()]
            self._request(SHORTCUTS, "BindShortcuts", "(oa(sa{sv})sa{sv})",
                          (session, wanted, ""), {}, bound)

        def bound(results):
            self._triggers = triggers(results.get("shortcuts", []))
            ready(self._triggers)

        session = self._shortcut_session = self._create_session(SHORTCUTS, created)

    def watch_lock(self, ready):
        """Require positive evidence of an unlocked desktop before input. Stop when it locks."""
        token, path = self._new_path("session")
        self._lock_session = path
        self._sessions.add(path)
        self._subscribe(SESSION, "Closed", path, self._on_session_closed)
        created = unlocked = started = False

        def check():
            nonlocal started
            if created and unlocked and not started and not self._halted:
                started = True
                self._unlocked = True
                ready()

        def changed(_bus, _sender, _path, _iface, _signal, parameters):
            nonlocal unlocked
            session, state = parameters.unpack()
            if session != path:
                return
            if state.get("screensaver-active") is not False or state.get("session-state") != 1:
                self._stop("Desktop locked or session state unknown")
                return
            unlocked = True
            check()

        def opened(result):
            nonlocal created
            if result.get("session_handle") != path:
                self._fail("Could not monitor the desktop lock")
                return
            created = True
            check()

        def timeout():
            if not started:
                self._fail("No unlocked desktop signal. Input is disabled.")
            return False

        self._subscribe(INHIBIT, "StateChanged", PATH, changed)
        self._request(INHIBIT, "CreateMonitor", "(sa{sv})", ("",),
                      {"session_handle_token": GLib.Variant("s", token)}, opened)
        GLib.timeout_add_seconds(8, timeout)

    def share(self, scope, ready):
        """Ask the user for one stream, then call ready(fd, node_id, properties).

        The callback owns fd and must close it or hand it to PipeWire.
        """
        if scope not in SCOPES:
            raise ValueError(f"Unknown sharing scope: {scope}")
        if self._closed or self._share_session:
            raise RuntimeError("share can be used once, before close")
        interface, source_type = SCOPES[scope]

        combined = interface == REMOTE
        if scope == "screen" and not self._unlocked:
            self._fail("Desktop lock status is unknown. Input is disabled.")
            return

        # For combined sessions persistence is set on SelectDevices only.
        def created():
            if combined:
                self._request(REMOTE, "SelectDevices", "(oa{sv})", (session,),
                              {"types": GLib.Variant("u", KEYBOARD_AND_POINTER),
                               "persist_mode": GLib.Variant("u", 0)},
                              select_sources)
            else:
                select_sources({})

        def select_sources(_results):
            self._request(SCREENCAST, "SelectSources", "(oa{sv})", (session,), {
                "types": GLib.Variant("u", source_type),
                "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", POINTER_AS_DATA),
                **({} if combined else {"persist_mode": GLib.Variant("u", 0)}),
            }, start)

        def start(_results):
            self._request(interface, "Start", "(osa{sv})", (session, ""), {}, started)

        def started(results):
            streams = results.get("streams", [])
            if len(streams) != 1:
                self._fail(f"Expected one shared stream, got {len(streams)}")
                return
            node_id, properties = streams[0]
            if properties.get("source_type") != source_type:
                self._fail("The desktop shared a different kind of source than requested")
                return
            if combined and results.get("devices") != KEYBOARD_AND_POINTER:
                self._fail("Keyboard and pointer permission was not granted")
                return
            # The portal sometimes blocks itself for 25 seconds here, so wait longer than that.
            self.connection.call_with_unix_fd_list(
                NAME, PATH, SCREENCAST, "OpenPipeWireRemote",
                GLib.Variant("(oa{sv})", (session, {})), GLib.VariantType("(h)"),
                Gio.DBusCallFlags.NONE, 60000, None, self._cancellable,
                lambda bus, result: opened(bus, result, node_id, properties))

        def opened(connection, result, node_id, properties):
            try:
                reply, fds = connection.call_with_unix_fd_list_finish(result)
                if self._halted:
                    return  # fds closes its own descriptors
                fd = fds.get(reply.unpack()[0])  # a duplicate that we own
            except GLib.Error as error:
                self._fail(f"Could not open the shared picture: {error.message}")
                return
            if combined:
                self.input_session = session
            ready(fd, node_id, properties)

        session = self._share_session = self._create_session(interface, created)

    def send_input(self, node, method, signature, *values):
        """Pass one input event on. Events keep their order. Refused without a session."""
        session = self.input_session
        if session is None:
            return
        if method == "NotifyPointerMotionAbsolute":
            signature, values = "u" + signature, (node, *values)
        self.connection.call(NAME, PATH, REMOTE, method,
                             GLib.Variant(f"(oa{{sv}}{signature})", (session, {}, *values)), None,
                             Gio.DBusCallFlags.NONE, 2000, None, self._input_sent, session)

    def _input_sent(self, connection, result, session):
        try:
            connection.call_finish(result)
        except GLib.Error:
            if session == self.input_session:
                self._stop("The desktop refused the input")

    def close(self):
        """Cancel pending requests and close all sessions. Safe to repeat."""
        if self._closed:
            return
        self._closed = True
        self.input_session = None
        self._halt()
        for path in self._sessions:
            self._send_close(path, SESSION)
        self._sessions.clear()
        for subscription in self._subscriptions:
            self.connection.signal_unsubscribe(subscription)
        self._subscriptions.clear()
        if self._lost:
            self.connection.disconnect(self._lost)
            self.connection.close(None, None)

    # Requests and sessions

    def _subscribe(self, interface, signal, path, callback):
        subscription = self.connection.signal_subscribe(
            NAME, interface, signal, path, None, Gio.DBusSignalFlags.NONE, callback)
        self._subscriptions.append(subscription)

    def _new_path(self, kind):
        token = "vs_" + secrets.token_hex(8)
        sender = self.connection.get_unique_name()[1:].replace(".", "_")
        return token, f"{PATH}/{kind}/{sender}/{token}"

    def _create_session(self, interface, created):
        # The path is known in advance, so watch it before the session exists.
        token, path = self._new_path("session")
        self._sessions.add(path)
        self._subscribe(SESSION, "Closed", path, self._on_session_closed)

        def done(results):
            if results.get("session_handle") != path:
                self._fail("The portal returned an unexpected session")
                return
            created()

        self._request(interface, "CreateSession", "(a{sv})", (),
                      {"session_handle_token": GLib.Variant("s", token)}, done)
        return path

    def _request(self, interface, method, signature, args, options, done):
        """Call a portal method and pass its successful results to done."""
        if self._halted:
            return
        token, path = self._new_path("request")
        options = {**options, "handle_token": GLib.Variant("s", token)}

        def responded(_connection, _sender, _path, _interface, _signal, parameters):
            subscription = self._requests.pop(path, None)
            if subscription is None:
                return
            self.connection.signal_unsubscribe(subscription)
            code, results = parameters.unpack()
            if code:
                reason = "was cancelled" if code == 1 else "failed"
                self._fail(f"{method} {reason}")
            else:
                done(results)

        def replied(connection, result):
            try:
                handle = connection.call_finish(result).unpack()[0]
            except GLib.Error as error:
                self._fail(f"{method} failed: {error.message}")
                return
            if handle != path:
                self._fail(f"{method} returned an unexpected request")

        # Subscribe first: the response may arrive before the method reply.
        self._requests[path] = self.connection.signal_subscribe(
            NAME, REQUEST, "Response", path, None, Gio.DBusSignalFlags.NONE, responded)
        self.connection.call(
            NAME, PATH, interface, method, GLib.Variant(signature, (*args, options)),
            GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, -1, self._cancellable, replied)

    def _send_close(self, path, interface):
        # No reply is wanted: the object may already be gone.
        self.connection.call(NAME, path, interface, "Close", None, None,
                             Gio.DBusCallFlags.NO_AUTO_START, -1, None, None)

    # Ending

    def _halt(self):
        """Cancel pending setup so that no later ready callback can run."""
        self._halted = True
        self._cancellable.cancel()
        for path, subscription in self._requests.items():
            self.connection.signal_unsubscribe(subscription)
            self._send_close(path, REQUEST)
        self._requests.clear()

    def _fail(self, message):
        if self._halted:
            return
        self.close()
        self._on_error(message)

    def _stop(self, reason):
        if self._halted:
            return
        self._halt()
        self._on_stop(reason)

    # Signals

    def _on_activated(self, _connection, _sender, _path, _interface, _signal, parameters):
        session, shortcut, _timestamp, _options = parameters.unpack()
        if session != self._shortcut_session or self._closed:
            return
        if shortcut == "stop":
            self._stop("Stopped with the shortcut")
        elif shortcut in SHORTCUT_KEYS:
            self._on_shortcut(shortcut, True)

    def _on_deactivated(self, _connection, _sender, _path, _interface, _signal, parameters):
        session, shortcut, _timestamp, _options = parameters.unpack()
        if session == self._shortcut_session and shortcut in SHORTCUT_KEYS and not self._closed:
            self._on_shortcut(shortcut, False)

    def _on_shortcuts_changed(self, _connection, _sender, _path, _interface, _signal, parameters):
        session, shortcuts = parameters.unpack()
        # Before binding completes, the BindShortcuts response is what counts.
        if session != self._shortcut_session or self._triggers is None:
            return
        if triggers(shortcuts).get("stop") != self._triggers.get("stop"):
            self._stop("The stop shortcut was changed or removed")

    def _on_session_closed(self, _connection, _sender, path, _interface, _signal, _parameters):
        self._sessions.discard(path)
        if path == self._share_session:
            self.input_session = None
            self._stop("Screen sharing ended")
        elif path == self._lock_session:
            self._stop("Desktop lock monitoring ended")
        else:
            self._stop("The stop shortcut is no longer available")

    def _on_owner_changed(self, _connection, _sender, _path, _interface, _signal, parameters):
        _name, old_owner, _new_owner = parameters.unpack()
        if old_owner and self._sessions:
            self._sessions.clear()
            self.input_session = None
            self._stop("The desktop portal stopped")


def triggers(shortcuts):
    """Map shortcut names to their key descriptions, leaving out those without a key."""
    found = {name: properties.get("trigger_description", "").strip() for name, properties in shortcuts}
    return {name: keys for name, keys in found.items() if keys and name in SHORTCUT_KEYS}
