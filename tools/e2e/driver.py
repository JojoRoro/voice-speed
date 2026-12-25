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
from time import monotonic

from gi.repository import Adw, GLib

from store import Choice, Provider
from voice import Recorder

plan = json.loads(os.environ["PLAN"])
logs = []


def activate(app):
    # Never a real microphone. "talk" sends a test tone instead, "ears" uses the virtual one of the hidden desktop.
    window = app_main.Window(app, recorder=None if plan.get("ears") else Recorder("audiotestsrc is-live=true", None))
    settings = window.store.settings
    if not settings.providers and plan.get("show") != "start":
        server = Provider("Fake", f"http://127.0.0.1:{plan['port']}/v1")
        settings.providers.append(server)
        settings.roles["actor"] = [Choice(server.id, "fake-vision")]
        if plan.get("judge"):
            settings.roles["judge"] = [Choice(server.id, "fake-judge")]
        if plan.get("talk") or plan.get("ears"):
            settings.roles["speech"] = [Choice(server.id, "fake-ears")]
    settings.whole_screen = plan["scope"] == "screen"
    settings.mode = plan.get("mode", "supervised")
    window.store.save()
    window._settings_changed()

    async def confirm(heading, body, yes):
        print("CONFIRM", heading, flush=True)
        return True

    window._confirm = confirm
    record = window.log

    def log(kind, text, tell=False):
        print("LOG", kind, "|", text, flush=True)
        record(kind, text, tell)

    window.log = log
    logs.append(window.log_text)
    window.scope_choice.set_selected(1 if plan["scope"] == "screen" else 0)
    print("ACCESS", window.access, window.details.replace("\n", " / "), flush=True)
    window.present()

    def begin():
        print("SUBMIT", window.submit(plan.get("request", "Practice")), flush=True)
        return False

    handled = []

    def watch():
        asked = window.approval
        if asked and asked not in handled:
            handled.append(asked)
            early = monotonic() < asked.opens
            print("POPUP active", asked.window.is_active(), flush=True)
            window.decide(True)
            print("EARLY YES", "ignored" if early and not asked.answer.done() else "COUNTED or not early", flush=True)
            if not plan.get("by_hand"):
                GLib.timeout_add(1600, lambda: window.decide(plan.get("allow", True)) or False)
        return True

    def finished():
        if window.current in ("idle", "stopped") and any(entry[2] == "request" for entry in window.entries) and not window.task:
            print("STATE", window.current, window.detail_label.get_label(), "|", window.money.get_label(), flush=True)
            GLib.timeout_add(int(plan.get("linger", 0) * 1000) or 1, app.quit)
            return False
        if window.waiting and not plan.get("by_hand"):
            print("QUESTION", window.current, flush=True)
            window.waiting.set_result("")
        return True

    if plan.get("talk"):
        for at, pressed in ((1200, True), (2400, False)):
            GLib.timeout_add(at, lambda pressed=pressed: window._shortcut("talk", pressed) or print(
                "STATE", window.current, window.detail_label.get_label(), flush=True) or False)
    elif plan.get("ears"):
        GLib.timeout_add(1200, lambda: window.mic.set_active(True) or False)
        GLib.timeout_add(int(plan["ears"] * 1000), lambda: app.quit() or False)
        window.recorder.listen = lambda begins, ends, lost, listen=window.recorder.listen: listen(
            lambda: print("VOICE", window.current, flush=True) or begins(),
            lambda sound: print("WORDS", len(sound), window.recorder._echo, flush=True) or ends(sound), lost)
    elif plan.get("show") == "settings":
        GLib.timeout_add(1200, lambda: window.open_settings() or False)
        GLib.timeout_add(6000, lambda: app.quit() or False)
    elif plan.get("show") == "start":
        GLib.timeout_add(6000, lambda: app.quit() or False)
    else:
        GLib.timeout_add(1200, begin)
    GLib.timeout_add(100, watch)
    if not plan.get("ears"):
        GLib.timeout_add(500, finished)
    if plan.get("stop_after"):
        GLib.timeout_add(int(plan["stop_after"] * 1000), lambda: window.stop("Stopped by the test") or False)


app = Adw.Application(application_id=app_main.APP_ID)
app_main.prepare(app)
app.connect("activate", activate)
app.connect("shutdown", lambda *_: print("LOG FILE", logs[0](), flush=True))
app.run([])
