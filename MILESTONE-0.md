# Milestone 0 · KDE proof

**Awaiting owner evidence.** Run commands from the project root on KDE Plasma Wayland. Start with one display. Use a disposable session without private material or unsaved work. Record only observations and pass/fail results. Never include a screenshot, key or recording.

## Evidence so far

| Check | Result |
| --- | --- |
| Installed GNOME 50 runtime | Python 3.13.18, PyGObject 3.56.3, GTK 4.22, libadwaita 1.9, GStreamer 1.26.11, Gio, GstApp, GstVideo, Soup 3 and Secret 1 loaded |
| GStreamer element discovery | pipewiresrc, videoconvert and appsink present |
| Installed desktop interfaces | ScreenCast 5, RemoteDesktop 2, GlobalShortcuts 2 and Inhibit 3 advertised |
| Local build | Exported a bundle with only the Wayland socket in its permission metadata |
| Isolated tests | 41 passed in GNOME 50, including cancellation, stale frames, wrong source types, missing stop and lock signals, and scaled synthetic patterns |
| Blue pointer | A private headless KWin 6.6.7 loaded Oxygen_Blue, then the previous theme and size again. Not yet seen on a real screen |
| Live sandbox, real capture, nested desktop, keyboard, pointer, timing and shortcuts | Pending |

Interface discovery does not demonstrate that a live portal works inside nested KWin. The private bus may receive no global shortcut while another host window has focus. A missing sharing indicator, lock signal or shortcut is a blocking result. Stop at the first failure and report which step failed. Keep the sandbox unchanged.

## 1. Local install and isolation

Use the bundle from the [README](README.md), or build it. The first command below installs the local bundle for your account only. It skips downloading dependencies and related packages. The second prints the installed permissions. Expect just the Wayland socket. Flatpak normally proxies accessibility by default, so every supported launch explicitly disables that bus. The app also checks the running instance before it permits sharing.

```sh
flatpak install --user --no-deps --no-related --bundle .build/voice-speed.flatpak
flatpak info --user --show-permissions io.github.JojoRoro.VoiceSpeed
test -f "$PWD/README.md" && flatpak run --user --no-a11y-bus --command=python3 io.github.JojoRoro.VoiceSpeed -B - "$PWD/README.md" < tools/check-sandbox.py
```

The diagnostic tries to read the public project README, examines bus filtering, probes visibility of KWin and Flatpak's host-command interface, and checks local X11 sockets without sending input. It never issues a host command. An unavailable service or absent X server alone cannot prove isolation. A live host-command denial test and the future network-enabled check remain outstanding. Do not grant network access for this milestone.

**Undo** after closing the app and workspace. This removes this user installation and its app data. Keep any data you need first. Local build and experiment files remain in the ignored `.build/` folder and can be discarded after the workspace exits.

```sh
flatpak uninstall --user --delete-data io.github.JojoRoro.VoiceSpeed
```

## 2. One window, view only

```sh
tools/start.sh
```

Your pointer turns blue while the app is open and returns to your theme when it closes.

1. The workspace and input checks must be hidden. Open the information page and compare permissions. Choose **Share one window**. Assign a free stop shortcut if KDE asks. KDE may retain a shortcut assignment, which you can remove in System Settings → Keyboard → Shortcuts.
2. Pick one harmless window in KDE's chooser. There must be no keyboard or pointer permission request. Check the picture updates when the window changes.
3. End sharing from KDE's indicator, then repeat with the Stop button, assigned shortcut and app close. A fresh chooser must appear every time. The preview must clear on stop.
4. Check a still picture, then close the source. Identical incoming frames are valid. If no buffer arrives for three seconds, the proof stops conservatively. A compositor that sends frames only on change can trigger this on a still picture. Report that case for further work.

## 3. Workspace and emergency stop (lower priority)

The owner asked for less focus on the workspace on 24 December 2026, so sections 3 and 4 can wait. The spec still requires their results before milestone 0 is complete, unless the owner changes it. The workspace pointer is blue so you can tell it from your own.

```sh
tools/workspace.sh
```

This owner-run experiment opens a 1280 × 800 nested KWin window, a private session bus and Plasma shell, then launches the same Flatpak. It creates separate runtime, configuration, state, data and cache directories under `.build/` for the workspace. It uses the host PipeWire service. Closing the app should end the nested desktop. Closing that desktop should end the app. Confirm both directions. Use `flatpak ps` after closing to check for a remaining instance. If the app remains, use `flatpak kill io.github.JojoRoro.VoiceSpeed` and report the failure.

1. **W4, W6, W7** — Confirm the app and chooser appear inside the nested window. Choose **Check workspace**. Only the nested display should be offered and visible in the preview. If the workspace is unverified or the main desktop appears, stop.
2. **W8** — While sharing, press the displayed shortcut with the nested window focused. Start a fresh check. Focus a harmless host window, then use the same shortcut. Each press must independently stop sharing. Two events are counted in memory. You must verify the actual focus states yourself. Repeating the same focus state cannot establish a pass.
3. **S1, W9** — Repeat and end sharing from the nested desktop's own indicator. Confirm the session stops. Check that ordinary workspace shortcuts affect only nested windows and that harmless test clipboard text does not cross in either direction. Check for unwanted changes to the main desktop. The launcher is experimental and does not establish file isolation.
4. If any check fails, close the experiment. Do not tick the verification box or switch to the main monitor. Report the result before proceeding.

## 4. Real input, only after section 3 passes

The following action sends real desktop input. Keep the main desktop clear. In the same verified session, check the confirmation box and choose **Request input for the test pad**. Accept the desktop dialog only for the nested screen, with keyboard and pointer. Check that the fullscreen pad appears. The changing strip at the top ties fresh pictures to the pad.

Choose a point well inside the pad and press **Run check**. Leave the pointer still. Expect visible movement, a pause, one click and the word `test`. No Enter or clipboard operation is sent. The trial ends automatically. Record where input landed and whether any input reached the host. The check uses a dedicated pad and does not establish arbitrary application focus or text entry support.

Repeat with a manual takeover, Escape, the Stop button, the assigned shortcut and ending sharing during movement or typing. The app must send no new input after stopping and leave nothing pressed. Check at 100%, 125%, 150% and 200% when those test configurations are available. The 100 ms target needs separate live measurement. A synthetic marker test alone cannot establish click accuracy or latency.

## Report

Please give the first failing step, the visible error if any, and the results of the two shortcut focus tests. If everything passes, include the tested scales, click and typing results, indicator behavior and teardown observations. Owner acceptance is required before starting milestone 1.
