<img src="assets/icon.svg" width="64" height="64" alt="">

# voice-speed

An experimental desktop agent for KDE Plasma on Wayland. **This early build can show one window you share. It has no AI, model settings or voice yet, and it cannot click or type on your normal desktop.** The project name and application ID are provisional.

## Install

For x86_64 only. Download `voice-speed-x86_64.flatpak` and `start.sh` from the [preview release](https://github.com/JojoRoro/voice-speed/releases/tag/preview), then run these in your download folder:

```sh
flatpak install --user --bundle voice-speed-x86_64.flatpak
sh start.sh
```

Flatpak offers to download the GNOME 50 runtime if you do not have it. Installing the file again after a new build updates the app.

[start.sh](tools/start.sh) opens the app without accessibility access, which the app requires before it allows sharing. It also turns the pointer blue until the app closes, or until the first copy closes if you open several. A desktop has only one pointer, so yours is blue too, and blue does not mean the agent is acting. If the pointer ever stays blue, run `start.sh` again and close the app, or run `plasma-apply-cursortheme breeze_cursors`.

To remove the app and its data:

```sh
flatpak uninstall --user --delete-data io.github.JojoRoro.VoiceSpeed
```

## How it is built

[GitHub Actions](.github/workflows/flatpak.yml) tests and builds every push to `main`, checks the installed permissions and replaces the preview release. The only permission is `--socket=wayland`. There is no network, microphone or host file access.

To do the same locally, with Flatpak and the GNOME 50 runtime installed:

```sh
tools/probe-runtime.sh
tools/test.sh
tools/build.sh
```

The tests use fake desktop and input backends and synthetic pictures. They do not exercise the live compositor.

## Owner-run checks

Follow [the milestone 0 checklist](MILESTONE-0.md). Installation, the sandbox and view-only sharing come first. The nested workspace is a lower priority for now. If you try it, test Stop **before** granting input. Do not grant extra permissions if something fails. A stop shortcut on the private desktop may be unavailable when the host has focus. A failure in either focus state blocks input testing.

To keep the window visible on KDE, open the window menu with Alt+F3 and choose **More Actions → Keep Above Others**. The information button shows the running Flatpak's permissions and explains the external check.

## Limits

- Apps opened in a nested desktop run as your user and may access your files. A separate desktop only aims to separate what the agent can see and touch.
- A future model could use a visible terminal, browser or settings window. Approval rules can reduce that risk but cannot eliminate it.
- Pixels alone cannot reliably identify focus or predict a button's effect. Text in a shared window could manipulate a model.
- This proof keeps pictures in memory locally. A future provider would receive screenshots, including private content on the shared surface. Close sensitive windows before testing.

## Review the code

- [Portal sessions and stop handling](src/portal.py), [access report](src/access.py) and [PipeWire preview](src/preview.py)
- [Application and the only input calls](src/main.py), [test pad](src/pad.py) and [fixed sequence](src/proof.py)
- [Start script and blue pointer](tools/start.sh)
- [Workspace launcher](tools/workspace.sh) and [inner session](tools/inside-workspace.sh)

The next milestone requires owner acceptance of the live proof.
