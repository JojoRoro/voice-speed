<img src="assets/icon.svg" width="64" height="64" alt="">

# voice-speed

An experimental desktop agent for KDE Plasma on Wayland. **Milestone 0 is awaiting live tests on Kubuntu 26.04.** Treat the workspace as unverified. The project name and application ID are provisional.

This build previews one shared window or checks a nested KWin desktop. Its only input exercise moves to a point you choose on a fullscreen pad, clicks once and types `test`. There is no model, network permission, microphone, host file access or automatic startup. Whole-monitor operation on the main desktop is disabled.

## Build and test offline

Run these from the project root with Flatpak and the GNOME 50 runtime already installed. The scripts create local files under `.build/`. They do not install the app. The Python sources need no compilation or separate SDK.

```sh
tools/probe-runtime.sh
tools/test.sh
tools/build.sh
```

The build checks both the [manifest](io.github.JojoRoro.VoiceSpeed.json) and the final metadata. The only requested permission is `--socket=wayland`. The tests use fake desktop and input backends and synthetic pictures. They do not exercise the live compositor.

## Owner-run checks

Follow [the milestone 0 checklist](MILESTONE-0.md) in order. It covers local installation, removal, verifying the sandbox, view-only sharing and testing Stop **before** granting input. Do not grant extra permissions if something fails. A stop shortcut on the private desktop may be unavailable when the host has focus. A failure in either focus state blocks input testing.

To keep the window visible on KDE, open the window menu with Alt+F3 and choose **More Actions → Keep Above Others**. The information button shows the running Flatpak's permissions and explains the external check.

## Limits

- Apps opened in a nested desktop run as your user and may access your files. A separate desktop only aims to separate what the agent can see and touch.
- A future model could use a visible terminal, browser or settings window. Approval rules can reduce that risk but cannot eliminate it.
- Pixels alone cannot reliably identify focus or predict a button's effect. Text in a shared window could manipulate a model.
- This proof keeps pictures in memory locally. A future provider would receive screenshots, including private content on the shared surface. Close sensitive windows before testing.

## Review the code

- [Portal sessions and stop handling](src/portal.py), [access report](src/access.py) and [PipeWire preview](src/preview.py)
- [Application and the only input calls](src/main.py), [test pad](src/pad.py) and [fixed sequence](src/proof.py)
- [Workspace launcher](tools/workspace.sh) and [inner session](tools/inside-workspace.sh)

The next milestone requires owner acceptance of the live proof.
