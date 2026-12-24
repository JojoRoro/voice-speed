import unittest

from src.access import APP_ID, permissions


REPORT = f"""[Application]
name={APP_ID}
[Instance]
system-bus-proxy=true
session-bus-proxy=true
[Context]
sockets=wayland;
"""


class AccessTests(unittest.TestCase):
    def test_only_expected_instance(self):
        self.assertTrue(permissions(REPORT, {}, False)[0])
        for change in ("shared=network;", "filesystems=home;", "devices=all;",
                       "[Session Bus Policy]\norg.example=talk"):
            self.assertFalse(permissions(REPORT + change, {}, False)[0])
        for field in ("session-bus-proxy", "system-bus-proxy"):
            self.assertFalse(permissions(REPORT.replace(field, "other"), {}, False)[0])
        for variable in ("AT_SPI_BUS_ADDRESS", "DISPLAY"):
            self.assertFalse(permissions(REPORT, {variable: "present"}, False)[0])
        self.assertFalse(permissions(REPORT, {}, True)[0])
