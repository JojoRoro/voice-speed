"""Runs inside the installed Flatpak on the hidden desktop. Plays the user: request, dialogs, approvals."""

import json
import os
import sys

sys.path.insert(0, "/app/bin")
sys.argv = ["voice-speed"]
import importlib.machinery
import importlib.util

loader = importlib.machinery.SourceFileLoader("app_main", "/app/bin/voice-speed")
spec = importlib.util.spec_from_loader("app_main", loader)
app_main = importlib.util.module_from_spec(spec)
loader.exec_module(app_main)
from gi.repository import Adw, GLib

from store import Choice, Provider

plan = json.loads(os.environ["PLAN"])


class Recorder:
    live = False

    def cancel(self):
        pass


def activate(app):
    window = app_main.Window(app)
    settings = window.store.settings
    if not settings.providers:
        server = Provider("Fake", f"http://127.0.0.1:{plan['port']}/v1")
        settings.providers.append(server)
        settings.roles["actor"] = [Choice(server.id, "fake-vision")]
        if plan.get("judge"):
            settings.roles["judge"] = [Choice(server.id, "fake-judge")]
    settings.whole_screen = plan["scope"] == "screen"
    settings.mode = plan.get("mode", "supervised")
    window.store.save()
    window._settings_changed()

    async def confirm(heading, body, yes):
        print("CONFIRM", heading, flush=True)
        return True

    window._confirm = confirm
    record = window.log

    def log(kind, text):
        print("LOG", kind, "|", text, flush=True)
        record(kind, text)

    window.log = log
    window.scope_choice.set_selected(1 if plan["scope"] == "screen" else 0)
    print("ACCESS", window.access, window.details.replace("\n", " / "), flush=True)
    window.present()

    def begin():
        print("SUBMIT", window.submit("Practice"), flush=True)
        return False

    def watch():
        if window.approval:
            popup, answer, _code = window.approval
            print("POPUP active", popup.is_active(), flush=True)
            if plan.get("by_hand"):
                return False
            GLib.timeout_add(1600, lambda: answer.done() or answer.set_result(plan.get("allow", True)))
            return False if plan.get("once") else GLib.timeout_add(3000, watch) and False
        return True

    def finished():
        if window.current in ("idle", "stopped") and len(window.entries) > 1 and not window.task:
            print("STATE", window.current, window.detail_label.get_label(), "|", window.money.get_label(), flush=True)
            GLib.timeout_add(int(plan.get("linger", 0) * 1000) or 1, app.quit)
            return False
        if window.waiting:
            print("QUESTION", window.current, flush=True)
            window.waiting.set_result("")
        return True

    GLib.timeout_add(1200, begin)
    GLib.timeout_add(100, watch)
    GLib.timeout_add(500, finished)
    if plan.get("stop_after"):
        GLib.timeout_add(int(plan["stop_after"] * 1000), lambda: window.stop("Stopped by the test") or False)


app = Adw.Application(application_id=app_main.APP_ID)
app_main.prepare(app)
app.connect("activate", activate)
app.run([])
