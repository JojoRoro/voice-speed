<img src="assets/icon.svg" width="64" height="64" alt="">

# voice-speed

An experimental agent for KDE Plasma on Wayland. You type or say what you want, an AI model you choose looks at the screen you share, and the app moves the pointer, clicks and types while you watch.

The model cannot do anything else. The app runs in a Flatpak sandbox without access to your files, and your desktop asks you every time before the app shares a screen or window of yours. The project name and application ID are provisional.

## Install

You need KDE Plasma on Wayland, Linux 6.12 or newer and an x86_64 computer. Download [update.sh](https://github.com/JojoRoro/voice-speed/releases/latest/download/update.sh) and run it once in your download folder:

```sh
sh update.sh
```

It downloads the app, checks and installs it, and adds it to your application menu. Flatpak also downloads the GNOME 50 runtime if you do not have it. From then on, open **Voice Speed** from the menu like any other app, or pin it to your taskbar.

The menu entry opens the app through a small script, [start.sh](tools/start.sh), which `update.sh` puts into `~/.local/share/voice-speed`. It leaves out the accessibility access that Flatpak normally adds, and the app refuses to share anything with it. The script also turns the pointer blue until the app closes. A desktop has only one pointer, so yours is blue too, and blue does not mean the agent is acting. If it ever stays blue, open the app again and close it, or run `plasma-apply-cursortheme breeze_cursors`.

The script also opens [the workspace](#the-workspace) when you choose it in the app.

On KDE Plasma 6.6 or newer, `start.sh` also gives KDE's window manager a small script until the app closes. It keeps the control bar on top, leaves this app's windows out of shared pictures and returns the keyboard to the window you were using. A sandboxed app cannot do that itself. The script is in `start.sh`. Apart from the window of the workspace, it changes no other window.

To remove the app and its data:

```sh
flatpak uninstall --user --delete-data io.github.JojoRoro.VoiceSpeed
rm -r ~/.local/share/voice-speed ~/.local/share/applications/io.github.JojoRoro.VoiceSpeed.desktop
```

## Update

The normal release changes rarely. The [preview](https://github.com/JojoRoro/voice-speed/releases/tag/preview) gets every new feature first and is tested less.

```sh
sh update.sh            # the normal release
sh update.sh preview    # the newest features
```

[update.sh](tools/update.sh) works in both directions, so you can try the preview and go back. Your settings and keys stay. Settings that only the preview knows are kept in the file for the next time. Close and open the app after an update. **About this app's access** in the menu shows the version you have.

## First steps

1. **Add a model.** Open Settings and add a provider: OpenRouter, LM Studio or any server with an OpenAI-compatible address. Then pick a main model that understands pictures and press **Test**. The reasoning slider starts at the lowest level the model allows, which is off for many models. Higher levels are slower and cost more.
2. **Look only.** Choose **One window, look only**, ask something about a window and press Start. Your desktop asks for the shortcuts and which window to share.
3. **Let it act.** Turn on **Whole-screen control** in Settings under Control, and set the approval mode to **Ask before every action** for your first session. Close private windows, then choose **Whole screen, can act**.

4. **Or let it act somewhere else.** Choose **Workspace, can act** to give the agent a desktop of its own. This needs no whole-screen control.

A judge model that checks progress and unclear actions, a planner for when the main model is stuck, backups for each and a speech model for the microphone button are optional.

For speed, turn reasoning off or to its lowest level. On OpenRouter, add `:nitro` to the name of the main model. With `thinkingmachines/inkling-2-small:nitro` and `qwen/qwen4-35b-a3b:nitro` the app then asks for the hosts that began to answer first in its tests. The session log shows how long each step took and which host answered. The judge looks at the progress every five steps while the agent goes on, so its warning can come an action later. Unclear actions still wait for it.

## The workspace

The workspace is a second KDE desktop in a window. The agent sees and controls only this desktop, and you go on working in your own windows with your own mouse and keyboard. You can cover or minimise it while the agent works, or click into it to help.

- It opens when you share it and closes when you press Stop. Programs that run in it are closed then, so save your work first.
- It has its own home folder, `~/.local/share/voice-speed-workspace`. Browsers and other programs start fresh there and are not signed in. What you set up or sign in to stays for the next time. Delete the folder to start over.
- **It keeps the agent out of your way, but it is no wall.** Programs in it run as you and can reach your files, which are also linked there as "Your files". The approval modes count here too.
- You allow it in the app. Your desktop does not ask again, because nothing of your own screen is shared.
- `WORKSPACE_SIZE=1600x900 sh ~/.local/share/voice-speed/start.sh` changes its size, and so does resizing its window.
- Programs that are installed as a snap may not start in it.

## Instructions

Write down once what the agent should always know or do, such as "Use Firefox" or "Write mails in German and never send them". Make as many sets as you like in Settings under Instructions, for everywhere or only for the workspace, and turn each on or off with the **Instructions** button in the window. They go to your models with every request. They cannot switch off an approval.

## The conference assistant

Switch the window to **Conference** for a meeting, in the room or in a call. The microphone stays on, and a list shows who said what. One model reads along and decides what to do. Another one does it on the screen or in the workspace, one task after the other.

- **Interrupt it by talking.** The first model keeps listening while the agent works. It can add to the running task, stop it, do something urgent first and go back, or put a new task in the queue. "Stop" from somebody who may give tasks works at once, without a model.
- **Choose who may give tasks.** With **Chosen people**, only the people you tick can. New people appear as "Person 1" after they have talked for a few seconds. Click one to give them a name and allow them. If somebody else asks for something, it is not done, and you can allow them right there. With **Everyone**, everybody can. You can always type.
- **Full window or only the bar.** The window shows the people, the tasks and the conversation. The [small bar](#the-control-bar) shows a face for each person, the current task and the next one. Click a face to allow or block that person. A tick means they may give tasks, and the ring marks who was recognised last, which comes a few seconds after they talk. If somebody asks without permission, **Allow** appears next to their words. The skip button ends only the current task. Names are changed in the full window.
- **Settings.** Under Conference you choose what people call it, whether it only acts when asked or also when it would help, whether it also hears the other side of a call, and how much listening may cost.
- **Models.** It needs a "Conference speech" model that tells people apart. On OpenRouter, Settings lists only those. The listener is optional, otherwise your main model reads along.

Before you start:

- **Tell everybody.** Recording people without their consent is forbidden in many countries. What they say goes to your speech provider, and the text to your models.
- **A voice is not a password.** The speech model can confuse people, and a recording sounds like the real person. Approvals always need your click or key, never a voice.
- To recognise people again, the app puts a few seconds of each voice in front of every recording that it sends. These samples stay in memory and are gone when the conference ends. You pay for these seconds too.

You can save the conversation from the menu. Otherwise it is forgotten when the app closes.

## The control bar

While your screen or a window is shared, a small bar at the top of the screen takes the place of the app's window. With the workspace, the window stays and moves next to it, but you can choose the bar there too: press **Show only the small bar** at the top of the window. The list button on the bar brings the window back, and the app remembers your choice. The bar shows what the agent is doing and what it says, with buttons to talk, type, pause, show the full window with the log, and stop. Drag it wherever you like. The agent cannot see the bar, and its own clicks pass through to what is below.

The agent remembers your last three tasks until the app closes, so "no, the other one" works after a stop. **Clear** in the window, or the bin on the bar, forgets them, empties the log and drops a task that still runs. Sharing goes on.

These keys work from anywhere while something is shared. Your desktop asks you to confirm them, and you can choose others there:

| Keys | |
| --- | --- |
| Meta+Shift+Space | Turn the microphone on or off |
| Meta+Shift+T | Type to the agent. Enter sends, Escape returns the keyboard to your window |
| Meta+Shift+Return | Allow the action shown |
| Meta+Shift+Backspace | Stop |

If the agent is using mouse or keyboard when you start to type, it pauses. Your message lets it go on.

## Talking

With a speech model set up, press the microphone button or Meta+Shift+Space once and leave it on. Then just talk:

- As soon as you start, the agent's mouse and keyboard stop. When you pause for about a second, your words are turned into text. A request that is still running is dropped, and the agent goes on with what you said. If nothing runs, your words start a new task.
- While you say nothing, nothing happens and no sound leaves your computer. The app itself notices when there is a voice.
- What your speakers play is taken out of the microphone's sound, so a video should not count as you. Someone else in the room can.
- Voices that are clearly quieter than yours are ignored, such as people further away. The first voice after you turn the microphone on counts as you, and the app keeps learning how loud you are. It goes by loudness and cannot recognise you: somebody next to you, or as loud as you, still counts, so turn the microphone off for a conversation. If it ignores you, talk louder. You can change this in Settings under Control.
- "Stop", "pause" and "clear the context" work at once, without the model.
- "Continue" goes on with a task that you stopped or that ended early, with everything you had asked for. You can add something, such as "continue, but only with 8 TB".
- If names are misheard, list them in Settings under Control. They are sent along with each recording, if the speech model on OpenRouter can use them.
- Stopping always turns the microphone off, and it is never on when the app opens.

With **Ask before every action**, your words wait in the text field until you press the button.

Without the script from `start.sh`, the app keeps its normal window. To keep that one visible, open its menu with Alt+F3 and choose **More Actions → Keep Above Others**.

## Staying in control

- **Stop** with the red button, Meta+Shift+Backspace (you can change the key when your desktop asks), your desktop's sharing indicator, or by closing the app. Stopping ends sharing, input and the microphone.
- **Take over** by moving the mouse. The agent pauses until you press Continue.
- **Approve.** Actions that need your approval wait for you, with a picture of the target. How many do depends on the approval mode in Settings under Control:
  - **YOLO** only asks before actions that may send, publish, buy, pay, delete, install, share, sign in, change security settings, answer a permission dialog or run a command. Clicks, links, typing, plain web addresses and searches just happen. Unclear steps, such as Enter in another field, are first checked by the judge model without disturbing you. If it is not sure, fails or is not set up, you are asked. Pick a fast judge.
  - **Semi-safe** is the default. It also asks before every Enter, risky shortcuts, pasting and telling words, and whenever the model is unsure.
  - **Ask before every action** and **Look only** do what they say.

  No answer within 90 seconds means no. A voice never counts as approval.
- **Limits.** A task stops to ask after 40 steps, 10 minutes or $0.50, once the action it has started is complete. Say yes or no, or press Continue. Closer looks at the screen do not count as steps, up to three in a row. You can change the limits.
- **Log.** Every step is listed in the window with its exact time and how long after the entry above it came. It also shows when each request was sent and answered, how long each action took, and what the time of the whole task went to. It stays in memory unless you save it.

## Limits

- The check for risky actions reads what the model says about its own action and looks for telling words and keys. It can miss something. YOLO misses more, because it trusts two models that a page on your screen could trick, for example into opening a link that gives something away. **Ask before every action** does not depend on it.
- The app sees pixels. It cannot always know which window has the keyboard or what a button will do. Text on the screen can trick a model.
- A model could use a terminal, browser or settings window that is visible on the shared screen.
- Your provider receives pictures of everything you share, what you ask, and notes about your last tasks if it worked on those too. The app names each provider before anything is sent to it for the first time.
- With one window shared, the agent can only look, because keys and clicks could land in other windows.
- On a very large or wide screen, the whole picture is too small to read for a model. It is told to look closer at the window it works in, and then keeps seeing that part next to the whole screen until it acts somewhere else.
- One screen at a time, or the workspace. The microphone is only open while its button is on.

## Permissions

| Permission | Why |
| --- | --- |
| Network | Reaches the providers you set up |
| Wayland | Shows the window |
| PulseAudio | Opens the microphone, and listens to the speakers to take their sound out again while it is left on. Flatpak has no narrower permission for this |

Pictures, mouse and keyboard of your desktop come only through its sharing dialog. For the workspace, `start.sh` gives the app a connection that carries nothing but the picture, mouse and keyboard of that second desktop. There is no access to files, other apps, devices or the accessibility bus. Network access would also open a way to X11 programs, so the app gives that up when it starts. If any of this looks different, it refuses to share. Compare for yourself with `flatpak info --show-permissions io.github.JojoRoro.VoiceSpeed`.

Keys for providers are kept in KDE Wallet, never in the settings file. If the wallet is off, they are forgotten when the app closes.

## Build and test

[GitHub Actions](.github/workflows/flatpak.yml) tests and builds every push to `main`, checks the permissions and replaces the preview. A pushed tag such as `v0.2.0` publishes that build as the normal release. Every build is also installed over the latest normal release and back again, to check that the settings survive. To do the same yourself, with Flatpak and the GNOME 50 runtime installed:

```sh
tools/test.sh         # rules, requests, input and portal logic with stand-ins
tools/test-window.sh  # the real windows, on a private invisible desktop
tools/build.sh
```

[tools/hidden-desktop.sh](tools/hidden-desktop.sh) starts that private desktop. [tools/e2e](tools/e2e) plays whole tasks in it with the built app, a scripted model and a practice window. Nothing touches your own desktop. [tools/check-sandbox.py](tools/check-sandbox.py) checks from inside the installed app that the sandbox holds.

No test uses a real provider or a real microphone.

## Review the code

- Input: [hands.py](src/hands.py) sends it, [actions.py](src/actions.py) reads the model's replies and decides what needs approval, and [agent.py](src/agent.py) runs each step
- Pictures: [eyes.py](src/eyes.py) and [vision.py](src/vision.py)
- Network and keys: [models.py](src/models.py), [address.py](src/address.py) and [store.py](src/store.py)
- Desktop permissions: [portal.py](src/portal.py) and [access.py](src/access.py)
- Workspace: [start.sh](tools/start.sh) opens it, and [workspace.py](src/workspace.py) asks for it
- Conference: [meeting.py](src/meeting.py) decides who may give tasks and what comes next, and [prompts.py](src/prompts.py) has what the models are told
- Interface: [main.py](src/main.py), [bar.py](src/bar.py), [conference.py](src/conference.py), [settings_ui.py](src/settings_ui.py)
- Microphone: [voice.py](src/voice.py) records, and [hearing.py](src/hearing.py) finds out when somebody speaks
