"""The separate desktop that the agent can have for itself.

It is a second KDE desktop in a window. This app cannot start programs, so tools/start.sh opens it when the file "want"
appears in the one folder that Flatpak shares between an app and the outside, and closes it when the file is gone. The
file is empty: nothing in it could change what is started.

The script then puts a socket named "desk" there. It leads to the desktop portal inside the workspace and to nothing
else. The app itself stays outside, so the agent cannot reach its buttons, its approvals or your own windows.
"""

import asyncio
import os
from pathlib import Path

from gi.repository import Gio, GLib

from access import APP_ID

PATIENCE = 40  # seconds until the desktop inside must be there


class Workspace:
    def __init__(self, folder=None):
        self.folder = Path(folder or os.path.join(GLib.get_user_runtime_dir(), "app", APP_ID))

    @property
    def offered(self):
        """start.sh is there and can open one."""
        return (self.folder / "launcher").exists()

    @property
    def open(self):
        return (self.folder / "desk").exists()

    async def enter(self):
        """Open it if necessary. Returns a connection to its portal. Raises RuntimeError with a message for the user."""
        if not self.offered:
            raise RuntimeError("The workspace needs KDE Plasma. Close the app, run update.sh once, and open the app "
                               "from the application menu.")
        failed = self.folder / "failed"
        failed.unlink(missing_ok=True)
        (self.folder / "want").touch()
        for _ in range(PATIENCE * 5):
            if failed.exists():
                break
            if self.open:
                try:
                    return await self._connect()
                except GLib.Error:
                    pass  # the socket is there a moment before somebody answers
            await asyncio.sleep(.2)
        self.leave()
        raise RuntimeError("The workspace did not open. The file log in $XDG_RUNTIME_DIR/voice-speed may say why.")

    async def _connect(self):
        done = asyncio.get_running_loop().create_future()

        def connected(_source, result):
            try:
                connection = Gio.DBusConnection.new_for_address_finish(result)
            except GLib.Error as error:
                done.cancelled() or done.set_exception(error)
            else:
                connection.close(None, None) if done.cancelled() else done.set_result(connection)

        flags = Gio.DBusConnectionFlags
        Gio.DBusConnection.new_for_address(f"unix:path={Gio.dbus_address_escape_value(str(self.folder / 'desk'))}",
                                           flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None, connected)
        return await done

    def leave(self):
        """Close it, with everything in it."""
        (self.folder / "want").unlink(missing_ok=True)
