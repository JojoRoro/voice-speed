import socket
import subprocess
import sys
import unittest

from access import APP_ID, permissions


REPORT = f"""[Application]
name={APP_ID}
[Instance]
system-bus-proxy=true
session-bus-proxy=true
[Context]
shared=network;
sockets=wayland;pulseaudio;
"""


TRY = """
import socket, sys
from access import shut_out_x11
if sys.argv[2] == "block" and not shut_out_x11():
    sys.exit("unsupported")
def reach(address, kind=socket.AF_UNIX):
    with socket.socket(kind) as s:
        try:
            s.connect(address)
            return "reached"
        except PermissionError:
            return "blocked"
own = socket.socket(socket.AF_UNIX)
own.bind("\\0" + sys.argv[1] + "-own")
own.listen()
print(reach("\\0" + sys.argv[1]), reach("\\0" + sys.argv[1] + "-own"), reach(("127.0.0.1", int(sys.argv[3])), socket.AF_INET))
"""


class AccessTests(unittest.TestCase):
    def test_abstract_sockets_of_others_are_blocked(self):
        name = f"voice-speed-test-{id(self)}"
        with socket.socket(socket.AF_UNIX) as server, socket.create_server(("127.0.0.1", 0)) as web:
            server.bind("\0" + name)
            server.listen()

            def attempt(how):
                return subprocess.run([sys.executable, "-B", "-c", TRY, name, how, str(web.getsockname()[1])],
                                      capture_output=True, text=True, timeout=20)

            self.assertEqual(attempt("open").stdout.split(), ["reached", "reached", "reached"])
            result = attempt("block")
            if "unsupported" in result.stderr:
                self.skipTest("needs Linux 6.12")
            self.assertEqual(result.stdout.split(), ["blocked", "reached", "reached"], result.stderr)

    def test_only_expected_instance(self):
        self.assertTrue(permissions(REPORT, {}, False, True)[0])
        for before, after in (("pulseaudio;", "pulseaudio;x11;"), ("pulseaudio;", ""), ("network;", "network;ipc;")):
            self.assertFalse(permissions(REPORT.replace(before, after), {}, False, True)[0])
        for change in ("features=devel;", "filesystems=home;", "devices=all;",
                       "[Session Bus Policy]\norg.example=talk"):
            self.assertFalse(permissions(REPORT + change, {}, False, True)[0])
        for field in ("session-bus-proxy", "system-bus-proxy"):
            self.assertFalse(permissions(REPORT.replace(field, "other"), {}, False, True)[0])
        for variable in ("AT_SPI_BUS_ADDRESS", "DISPLAY"):
            self.assertFalse(permissions(REPORT, {variable: "present"}, False, True)[0])
        self.assertFalse(permissions(REPORT, {}, True, True)[0])
        self.assertFalse(permissions(REPORT, {}, False, False)[0])
