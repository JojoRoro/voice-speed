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
    "gdbus": 'case "$*" in *isScriptLoaded*) echo "($LOADED,)";; *loadScript*) echo "(7,)"; '
             'for a; do case $a in */voice-speed-bar.*) cp "$a" "$LOG.js"; esac; done;; esac; '
             'case "$*" in *isScriptLoaded*) ;; *) shift 5; echo "$1" "$3" >> "$LOG.kwin";; esac',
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
        self.kwin = self.root / "log.kwin"
        self.kwin.write_text("")
        defaults = {"THEME": "Oxygen_Blue", "NOW": "My_Theme", "BROKEN": "", "APP_EXIT": "0", "APP_SECONDS": "0",
                    "LOADED": "false", "XDG_RUNTIME_DIR": str(self.root)}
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
                self.assertEqual(self.kwin.read_text().splitlines()[-1], self.UNLOADED)
                self.assertFalse(self.saved.exists())

    def test_theme_failures(self):
        self.assertEqual(self.start(BROKEN="Oxygen_Blue")[1], ["Oxygen_Blue", APP, "My_Theme"])
        self.start(BROKEN="My_Theme")
        self.assertEqual(self.saved.read_text(), "My_Theme\n")  # kept for the next run

    LOADED = ["/Scripting org.kde.kwin.Scripting.loadScript", "/Scripting/Script7 org.kde.kwin.Script.run"]
    UNLOADED = "/Scripting org.kde.kwin.Scripting.unloadScript"

    def test_the_bar_is_on_top_only_while_open(self):
        for theme in ("Oxygen_Blue", "Other"):
            with self.subTest(theme=theme):
                self.assertEqual(self.start(THEME=theme, APP_EXIT="7")[0], 7)
                self.assertEqual(self.kwin.read_text().splitlines(), [*self.LOADED, self.UNLOADED])
                script = (self.root / "log.js").read_text()
                self.assertTrue(script.startswith("//") and "keepAbove" in script and "$" not in script)
                self.assertEqual(list(self.root.glob("voice-speed-bar.*")), [])

    def test_the_bar_of_another_copy_or_no_kwin(self):
        for loaded in ("true", ""):
            self.assertEqual(self.start(LOADED=loaded)[1], ["Oxygen_Blue", APP, "My_Theme"])
            self.assertEqual(self.kwin.read_text(), "")

    def test_the_workspace_opens_and_closes_when_the_app_asks(self):
        for name, body in {"plasmashell": "", "xdg-dbus-proxy": "", "dbus-run-session": 'shift; exec "$@"',
                           "kwin_wayland": 'echo $$ > "$ROOM/kwin"; echo "$HOME $*" >> "$LOG.room"; touch "$DESK"; exec sleep 20'
                           }.items():
            command = self.root / name
            command.write_text(f"#!/bin/sh\n{body}\n")
            command.chmod(0o755)
        shared, log = self.root / "app" / "io.github.JojoRoro.VoiceSpeed", self.root / "log.room"

        def until(test):
            deadline = time.monotonic() + 5
            while not test() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(test())

        script = self.launch(APP_SECONDS="8", WAYLAND_DISPLAY="wayland-7", WORKSPACE_SIZE="900x600")
        until((shared / "launcher").exists)
        self.assertFalse((shared / "desk").exists())
        for ends in ("asked", "window closed", "app closed"):
            with self.subTest(ends=ends):
                (shared / "failed").unlink(missing_ok=True)
                (shared / "want").touch()
                until((shared / "desk").exists)
                pid = int((self.root / "voice-speed" / "kwin").read_text())
                if ends == "asked":
                    (shared / "want").unlink()
                elif ends == "window closed":
                    os.kill(pid, signal.SIGTERM)
                    until((shared / "failed").exists)
                    self.assertFalse((shared / "want").exists())
                else:
                    script.send_signal(signal.SIGTERM)
                    os.killpg(script.pid, signal.SIGTERM)
                    script.wait(timeout=5)
                    until(lambda: not (shared / "launcher").exists())
                until(lambda: not (shared / "desk").exists())
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
        line = log.read_text().splitlines()[0]
        self.assertTrue(line.startswith(f"{self.root}/.local/share/voice-speed-workspace "))
        self.assertIn(f"--wayland-display {self.root}/wayland-7", line)
        self.assertIn("--width 900 --height 600", line)

    def test_missing_theme_still_opens(self):
        self.assertEqual(self.start(THEME="Other"), (0, [APP]))
        self.assertFalse(self.saved.exists())


if __name__ == "__main__":
    unittest.main()
