"""Run the start script with stand-ins. The real desktop and app are never touched."""

import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "start.sh"
STAND_INS = {
    "plasma-apply-cursortheme": 'if [ "$1" = --list-themes ]; then echo " * Theme [$THEME]"; '
                                'else echo "$1" >> "$LOG"; test "$1" != "$BROKEN"; fi',
    "kreadconfig6": 'echo "$NOW"',
    "flatpak": 'echo "$*" >> "$LOG"; sleep "$APP_SECONDS"; exit "$APP_EXIT"',
}
APP = "run --no-a11y-bus io.github.JojoRoro.VoiceSpeed"


class StartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.saved = self.root / "state" / "voice-speed-cursor"
        for name, body in STAND_INS.items():
            command = self.root / name
            command.write_text(f"#!/bin/sh\n{body}\n")
            command.chmod(0o755)

    def launch(self, **settings):
        self.log = self.root / "log"
        self.log.write_text("")
        defaults = {"THEME": "Oxygen_Blue", "NOW": "My_Theme", "BROKEN": "", "APP_EXIT": "0", "APP_SECONDS": "0"}
        return subprocess.Popen(["sh", str(SCRIPT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True, env={
            "PATH": f"{self.root}:{os.environ['PATH']}", "HOME": str(self.root), "LOG": str(self.log),
            "XDG_STATE_HOME": str(self.root / "state"), **defaults, **settings})

    def start(self, **settings):
        code = self.launch(**settings).wait(timeout=10)
        return code, self.log.read_text().splitlines()

    def save(self, theme):
        self.saved.parent.mkdir(exist_ok=True)
        self.saved.write_text(theme + "\n")

    def test_blue_only_while_open(self):
        for code in (0, 7):
            with self.subTest(code=code):
                self.assertEqual(self.start(APP_EXIT=str(code)), (code, ["Oxygen_Blue", APP, "My_Theme"]))
                self.assertFalse(self.saved.exists())

    def test_restore_after_an_earlier_crash(self):
        self.save("Older_Theme")
        self.assertEqual(self.start(NOW="Oxygen_Blue"), (0, ["Oxygen_Blue", APP, "Older_Theme"]))

    def test_newer_choice_beats_a_stale_file(self):
        self.save("Older_Theme")
        self.assertEqual(self.start(), (0, ["Oxygen_Blue", APP, "My_Theme"]))

    def test_restore_when_interrupted(self):
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number):
                script = self.launch(APP_SECONDS="8")
                deadline = time.monotonic() + 5
                while APP not in self.log.read_text() and time.monotonic() < deadline:
                    time.sleep(.02)
                os.killpg(script.pid, number)
                self.assertNotEqual(script.wait(timeout=5), 0)
                self.assertEqual(self.log.read_text().splitlines()[-1], "My_Theme")
                self.assertFalse(self.saved.exists())

    def test_theme_failures(self):
        self.assertEqual(self.start(BROKEN="Oxygen_Blue")[1], ["Oxygen_Blue", APP, "My_Theme"])
        self.start(BROKEN="My_Theme")
        self.assertEqual(self.saved.read_text(), "My_Theme\n")  # kept for the next run

    def test_missing_theme_still_opens(self):
        self.assertEqual(self.start(THEME="Other"), (0, [APP]))
        self.assertFalse(self.saved.exists())


if __name__ == "__main__":
    unittest.main()
