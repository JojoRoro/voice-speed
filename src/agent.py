"""One task: look, ask the model for one action, check it, get approval, act, check the effect.

The parts it needs are passed in, so tests can run it with a fake model, screen and mouse:
  client  models.Client             eyes   eyes.Eyes
  hands   hands.Hands, or None when only looking is possible
  ui      the main window: state, log, spent (plain calls); approve, ask, more, paused, quiet, free (await the user);
          has_focus, untypeable, speaking (questions about the desktop and the user)
"""

import asyncio
import base64
import re
from contextlib import contextmanager
from math import dist
from time import monotonic

from actions import DIRECTIONS, INPUT, Rejected, aimed, describe, is_secret, must_ask, one_object, parse, \
    plain_answer, triage
from hands import NEAR, RIGHT, TakenOver
import prompts
from vision import CELLS, FRAME, Loops, around, cells, changed, fitted, inside, outside, replaced

VERDICTS = ("progress", "stuck", "done", "not done", "risky")
# Shares of the screen that changed. FEW counts while the model thinks. SOME counts from then until a key,
# because our own window shows its state in that time. MUCH counts before Enter and MOST while typing,
# where suggestions often open.
FEW, SOME, MUCH, MOST = .04, .1, .25, .4
# After an action, in seconds: how long to wait for any change, for more than a small one, for calm, and at most.
NOTHING, LITTLE, CALM, LONGEST = .5, .3, .1, 1.2
REST = .4  # seconds after an action that did not happen
# Sizes in logical pixels, which stand for what people can read, whatever the screen.
NORMAL = 1920 * 1300  # screens up to this size are judged as a whole, larger ones as if they had this size
SPOT = 800, 500  # the most that a closer view of one point shows
AREA = 1200, 750  # what stays in view after a closer look and an action there
LEAST = 640, 400  # the smallest area that a model can ask for
SMALL = .7  # with less than this of its normal size, text in the full picture is hard to read
WORTH, CLEARLY = 1.2, 1.4  # how much larger than in the full picture an area must be: when asked for, and by itself
LOOKS = 3  # this many closer looks in a row do not count as steps
DWELL = .08  # seconds between the last look and the input, in which a new window or the user's hand would show


def _start(reply):
    text = " ".join("".join(c if c.isprintable() else " " for c in reply).split())
    return text if len(text) <= 200 else text[:200] + "…"


class Said(str):
    """A note with the user's own words. These are always kept."""


class Interrupted(Exception):
    """The user said something new or wants a pause, so whatever the agent waits for does not matter any more."""


class Problem(Exception):
    """Ends the task with a message for the user."""


class Watch:
    """Adds up what the time of a task goes to."""

    def __init__(self, clock):
        self.clock, self.what, self.since, self.times = clock, "other", clock(), {"other": 0.0}

    def switch(self, what):
        now = self.clock()
        self.times[self.what] = self.times.get(self.what, 0.0) + now - self.since
        before, self.what, self.since = self.what, what, now
        return before

    @contextmanager
    def on(self, what):
        before = self.switch(what)
        try:
            yield
        finally:
            self.switch(before)

    def summary(self):
        self.switch(self.what)
        parts = [f"{seconds:.2f} s {what}" for what, seconds in sorted(self.times.items(), key=lambda item: -item[1])
                 if seconds >= .005]
        return f"The task took {sum(self.times.values()):.2f} s: {', '.join(parts) or 'nothing happened'}."


class Agent:
    def __init__(self, goal, client, eyes, hands, ui, settings, past=(), clock=monotonic, sleep=asyncio.sleep,
                 extra=lambda: ""):
        self.goal, self.client, self.eyes, self.hands = goal, client, eyes, hands
        self.ui, self.settings, self.clock, self.sleep = ui, settings, clock, sleep
        self.extra = extra  # what else the models are told, such as the user's instructions, which can change any time
        self.notes = list(past)  # what the model is told about the past
        self.loops = Loops()
        self.restless = set()  # cells that changed by themselves before the model decided, such as a video
        self.ours = set()  # cells where our own window showed the last step
        self.drift, self.mark = set(), None  # what changed while the last action waited, and the picture after that
        self.replied = None  # the picture when the model's reply arrived
        self.steps = self.good = self.stage = self.refused = self.unproven = 0
        self.cost, self.cost_known = 0.0, True
        self.started, self.waited = clock(), 0.0
        self.watch = Watch(clock)
        self.begun = None  # when the current step began
        self.pressed = self.released = None  # when the input of the last action began and ended
        self.seen = self.earlier = None  # the picture behind the current decision, and an older one
        self.closer = None  # the point the model looks at more closely, until its next action
        self.missed = False  # that point is where a click had no effect
        self.area = None  # edges of the part of the screen that stays in view, such as one window
        self.free = self.looks = 0  # steps that do not count, and closer looks in a row
        self.view = None  # edges of the closer view that the model has right now
        self.shares = (1, 1), (1, 1)  # how much of the full picture and the closer view is not a black bar
        self.field = self.typed = ""  # where the agent wrote last and what, until it does something else
        self.warning = None  # from the judge, makes the next action need approval
        self.pausing = False
        self.fresh = False  # the last step was an action, and the screen was watched after it
        self.lively = set()  # cells that did not come to rest after it
        self.idle = False  # the last step did nothing that could change the screen
        self.first = len(self.notes)  # where the notes of this task begin
        self.cut = False  # the task ended at a limit
        self.checking = None  # a check of the judge that runs while the agent goes on
        self.told = False  # the user added something that the model has not seen yet
        self.news = asyncio.Event()  # set together with one of these two

    @property
    def can_act(self):
        return self.hands is not None and self.settings.mode != "look"

    def tell(self, text):
        """The user adds something while the task runs."""
        self.notes.append(Said(f"The user adds: {text}"))
        self.told = True
        self.loops.failed = False  # a step that was cut short for these words is no failure
        self.news.set()

    def wishes(self):
        """Everything the user wanted from this task, in their own words."""
        return [f"Task: {self.goal}", *(note for note in self.notes[self.first:] if isinstance(note, Said))]

    def follow(self, other, words):
        """Go on with the task of another agent that ended before it was done."""
        self.goal, self.first, self.area = other.goal, other.first, other.area
        self.notes = [*other.notes, "The task was interrupted here, before it was complete.", Said(f"The user says: {words}"),
                      "So the task goes on from where it was, with everything the user asked for. The screen may have changed."]

    def pause(self):
        self.pausing = True
        self.news.set()

    async def _unless_news(self, work):
        """Wait for `work`, but give up at once when there is news."""
        work, news = asyncio.ensure_future(work), asyncio.ensure_future(self.news.wait())
        try:
            await asyncio.wait({work, news}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                raise Interrupted
            return work.result()
        finally:
            work.cancel()
            news.cancel()

    def _overtaken(self, what):
        """True when the user said something newer or wants a pause. The decision of the model is then outdated."""
        if not (self.told or self.pausing):
            return False
        self.notes.append(f"{what} was dropped, because the user {'added something' if self.told else 'paused you'} "
                          "before it happened.")
        return True

    async def run(self):
        """Returns the closing text. Raises Problem or models.ModelError."""
        if self.hands:
            self.hands.obstacle = None  # whatever happened before this task
        try:
            return await self._steps()
        finally:
            self._drop_check()

    async def _steps(self):
        while True:
            await self._calm(self.ui.quiet())  # words on their way belong into the next request
            if self.pausing:
                await self._pause("Paused by you.")
            try:
                result = await self._step()
            except Interrupted:
                self._overtaken("What you were about to do")
                continue
            if result is not None:
                return result

    async def _step(self):
        """One reply of the model and what follows from it. Returns the closing text at the end of the task."""
        if not await self._within_limits(self.steps):
            self.cut = True
            return "Stopped at the limit."
        await self._routine_result()
        self.steps += 1
        before, self.begun = self.begun, self.clock()
        self.ui.log("timing", f"Step {self.steps} begins." +
                    (f" The one before took {self.begun - before:.2f} s." if before is not None else ""))
        self.news.clear()  # the model hears about it now
        reply = await self._ask("actor", self._actor_messages)
        await self._calm(self.ui.quiet())  # whoever talks may be about to change everything
        if self._overtaken("Your last reply"):
            return None
        try:
            action = aimed(parse(reply), self.view, *self.shares)
        except Rejected as error:
            action = None if self.can_act else plain_answer(reply)
            if not action:
                self.ui.log("problem", f"The model's reply could not be used. {error} It said: “{_start(reply)}”")
                self.notes.append(f"Your reply was rejected and nothing happened: {error} {prompts.REMINDER}")
                await self._trouble(self.loops.reject())
                return None
        self.fresh, self.idle = False, action.kind in ("zoom", "say")
        self.looks = self.looks + 1 if action.kind == "zoom" else 0
        if 0 < self.looks <= LOOKS:
            self.free += 1
        if action.kind in INPUT:
            spot, self.closer, self.missed = self.closer if not self.missed else None, None, False
            if not await self._within_limits(self.steps - 1):  # the reply itself may have used up the rest
                self.cut = True
                return "Stopped at the limit."
            self._stay(action, spot)
            await self._act(action)
            if self.steps % 5 == 0:
                self._routine_check()
        elif action.kind == "done":
            if await self._really_done(action):
                return action.text
        else:
            await self._talk(action)
        return None

    # Asking models

    async def _ask(self, role, build, aside=False):
        """`aside`: while the agent does something else."""
        if aside:
            return self._paid(await self.client.ask(role, build))
        self.ui.state("thinking" if role == "actor" else "checking")
        sent = None

        async def messages():
            nonlocal sent
            self.watch.switch("taking pictures")
            result = await build()
            self.watch.switch("waiting for models")
            sent = self.clock()
            return result

        try:
            with self.watch.on("waiting for models"):
                reply = await self._unless_news(self.client.ask(role, messages))
        except Interrupted:
            self.ui.log("timing", (f"The request was dropped after {self.clock() - sent:.2f} s" if sent is not None else
                                   "Nothing was sent") + f", because you {'said something new' if self.told else 'paused'}.")
            if sent is not None:
                self.cost_known = False  # the provider may charge for what it had written so far
            raise
        if role == "actor":
            self.replied = self._look()
        return self._paid(reply)

    def _paid(self, reply):
        if reply.cost is None:
            self.cost_known = False
        else:
            self.cost += reply.cost
        self.ui.spent(self.cost, self.cost_known, self.steps - self.free)
        return reply.text

    async def _picture(self):
        """A new picture. A black one is never sent to a model."""
        picture = self._look()
        if picture.black:
            await self.sleep(1)  # the screen may just be waking up
            picture = self._look()
        if picture.black:
            raise Problem("The shared picture is black, so nothing was sent to the model.")
        return picture

    def _look(self):
        """The screen as it is now. The desktop reports every change by itself."""
        if self.eyes.latest is None:
            raise Problem("The shared picture is gone.")
        return self.eyes.latest

    async def _changing(self):
        """Cells that change twice in a row without us. A window that opens only changes them once.

        Only what happened before the picture counts. A window that opens while the model thinks must be noticed, even if
        it fades in or loads for a while.
        """
        if self.fresh and self.ui.unseen():  # right after an action, that was watched already
            again, third, self.ours = set(self.lively), self._look(), set()
        elif self.idle and self.ui.unseen() and self.seen and self.replied:  # the model's own time was long enough
            third, self.ours = self._look(), set()
            first = cells(self.seen.thumb(), self.replied.thumb())
            again = first & (self.restless | cells(self.replied.thumb(), third.thumb()))
        else:
            first = self._look()
            await self.sleep(.15)  # our own window redraws now, see main.Window.log
            second = third = self._look()
            self.ours = cells(first.thumb(), second.thumb())
            if self.ours:
                await self.sleep(.15)
                third = self._look()
            again = self.ours & cells(second.thumb(), third.thumb())
        if self.mark:  # slower movement: it changed while the last action waited, and it did before or does since
            again |= self.drift & (self.restless | cells(self.mark.thumb(), third.thumb()))
        return again

    def _story(self):
        recent = len(self.notes) - 20
        lines = [note if isinstance(note, Said) else note[:600]
                 for n, note in enumerate(self.notes) if n >= recent or isinstance(note, Said)]
        return "\n".join(f"- {line}" for line in lines) or "- Nothing yet"

    async def _actor_messages(self):
        # Called again for every attempt, so a backup model always decides on a new picture.
        self.restless = await self._changing()
        self.earlier, self.seen = self.seen, await self._picture()
        self.told, self.view = False, None
        jpeg, full = self.seen.framed()
        self.shares = full, (1, 1)
        content = [_text(f"Task from the user: {self.goal}\n\nSo far:\n{self._story()}\n\n{self._where()}Newest picture:"),
                   _image(jpeg)]
        if self.closer or self.area:
            self.view = self._around(*self.closer) if self.closer else self.area
            jpeg, closer = self.seen.closer(self.view, self.closer if self.missed else None)
            self.shares = full, closer
            content += [_text(("The red ring in the next picture is where your last click landed. If the target is somewhere "
                               "else in it, aim there. " if self.missed else "") +
                              "Closer view of the area from x {0:.0f} to {2:.0f} and y {1:.0f} to {3:.0f}. ".format(
                                  *self._shown(*self.view[:2]), *self._shown(*self.view[2:])) +
                              ("" if self.closer else "You keep it after each action, so you need no zoom for what it shows. ") +
                              "To aim at something in it, give x and y from 0 to 1000 across this closer view and "
                              'add "view":"closer".'),
                        _image(jpeg)]
        elif self._shrunk() < SMALL:
            content.append(_text(prompts.LARGE))
        content.append(_text(prompts.REMINDER))
        system = prompts.ACTOR + ("" if self.can_act else prompts.LOOK_ONLY) + self.extra()
        return [{"role": "system", "content": system}, {"role": "user", "content": content}]

    # What the model sees more closely

    def _scale(self):
        """Pixels of the picture per logical pixel."""
        size = self.hands and (self.hands.width, self.hands.height) or getattr(self.eyes, "size", None)
        return self.seen.width / size[0] if size else 1

    def _larger(self, edges=(0, 0, 1000, 1000)):
        """How many pixels in the model's picture one pixel of this area becomes."""
        return min(FRAME[0] / (edges[2] - edges[0]) / self.seen.width, FRAME[1] / (edges[3] - edges[1]) / self.seen.height) * 1000

    def _shrunk(self):
        """The size of things in the full picture, compared to their normal size."""
        return self._larger() * self._scale()

    def _around(self, x, y):
        """Edges of the closer view of one point: a quarter of each side, but in a useful shape on very wide screens."""
        size, scale = (self.seen.width, self.seen.height), self._scale()
        across = min(max(size[0] / 4, 320), SPOT[0] * scale)
        down = max(min(max(size[1] / 4, 240), SPOT[1] * scale), across * FRAME[1] / FRAME[0])
        return around(size, x, y, (across, down))

    def _keep(self, edges, worth):
        """Let an area stay in view, if it shows things clearly larger than the full picture does."""
        if self._larger(edges) < worth * self._larger():
            return False
        self.area = edges
        return True

    def _stay(self, action, spot):
        """Keep showing where the agent works, so that it does not have to look closer again before each action."""
        if action.x is None:
            return
        if self.area and not inside(self.area, action.x, action.y):
            self.area = None
        if spot and not self.area and inside(self._around(*spot), action.x, action.y):
            scale = self._scale()
            self._keep(around((self.seen.width, self.seen.height), action.x, action.y, [side * scale for side in AREA]), CLEARLY)

    def _where(self):
        if self.eyes.pointer is None:
            return ""
        return "The mouse pointer is at x {:.0f}, y {:.0f}. It is not visible in the picture.\n".format(
            *self._shown(*self.eyes.pointer))

    def _shown(self, x, y):
        """Where a place on the screen is in the picture that the model gets."""
        return x * self.shares[0][0], y * self.shares[0][1]

    async def _side_messages(self, system, extra=""):
        content = [_text(f"Task from the user: {self.goal}\n{self.extra()}\n\nRecent actions:\n{self._story()}\n{extra}")]
        if self.earlier:
            content += [_text("Earlier picture:"), _image(self.earlier.jpeg(1000))]
        picture = await self._picture()
        content += [_text("Newest picture:"), _image(picture.jpeg())]
        if self.area and self._shrunk() < SMALL:
            content += [_text("A part of it, larger:"), _image(picture.closer(self.area)[0])]
        return [{"role": "system", "content": system}, {"role": "user", "content": content}]

    def _has(self, role):
        return bool(self.settings.roles[role])

    async def _judge(self, extra="", aside=False):
        """Returns (verdict, reason), or None when there is no usable judge.

        Looking needs none: nothing can go wrong, and the user reads the answer anyway.
        """
        if not self.can_act or not self._has("judge") or self._reached(self.steps - 1):
            return None
        try:
            raw = one_object(await self._ask("judge", lambda: self._side_messages(prompts.JUDGE, extra), aside))
            verdict, reason = raw.get("verdict"), raw.get("reason", "")
            if set(raw) - {"verdict", "reason"} or verdict not in VERDICTS or not isinstance(reason, str):
                raise Rejected("Unexpected judge reply.")
        except (Rejected, _model_error()) as error:
            self.ui.log("problem", f"The judge could not check this step. {error}")
            return None
        reason = reason[:300]
        self.ui.log("check", f"Judge: {verdict}. {reason}")
        if verdict == "risky":
            self.warning = reason or "no reason given"
        return verdict, reason

    # Steps without input

    async def _talk(self, action):
        text = describe(action)
        if action.kind == "ask":
            answer = await self._user(self.ui.ask(action.text))
            self.notes += [f"You asked: {action.text}", Said(f"The user answered: {answer or 'Continue.'}")]
        elif action.kind == "say":
            self.ui.log("say", action.text)
            self.notes.append(f"You told the user: {action.text}")
        else:
            self.ui.log("action", text)
            spot = (action.x, action.y) if action.kind == "zoom" else None
            if spot and action.to_x is not None:
                size, scale = (self.seen.width, self.seen.height), self._scale()
                edges = fitted(size, (*spot, action.to_x, action.to_y), FRAME, [side * scale for side in LEAST])
                if not self._keep(edges, WORTH):
                    text += ". That is nearly the whole screen, so it cannot be shown larger. Go on without it, or choose a smaller area"
                spot = None
            elif spot and self.closer and dist(spot, self.closer) < 60:
                text += ". You already had this closer view, so use what it shows"
            self.notes.append(text)
            self.closer, self.missed = spot, False
            if action.kind != "zoom":  # that needs no new picture, so there is nothing to wait for
                await self._unless_news(self.sleep(action.seconds if action.kind == "wait" else .3))

    async def _really_done(self, action):
        problem = self.loops.done()
        if problem:
            self.loops.failed = False
            self.notes.append("You said done, but your last step did not work. Check the newest picture.")
            await self._trouble(problem)
            return False
        verdict = await self._judge(f"The agent now says it is finished: {action.text}")
        if verdict and verdict[0] in ("not done", "stuck") and self.unproven < 2:
            self.unproven += 1
            self.notes.append(f"You said done, but a check disagrees: {verdict[1]}")
            return False
        await self._calm(self.ui.quiet())
        if self._overtaken("Your done"):
            return False
        self.ui.log("done", action.text)
        if not verdict:
            if self.can_act:
                self.ui.log("check", "No second model checked that the task is complete.")
        elif verdict[0] != "done":
            self.ui.log("check", "The judge is not convinced that this is complete. Please check yourself.")
        return True

    # Input

    async def _act(self, action):
        text = describe(action)
        if not self.can_act:
            self.ui.log("problem", f"Not possible while only looking: {text}")
            self.notes.append("You can only look. Mouse and keyboard are not available.")
            await self._trouble(self.loops.reject())
            return
        self.ui.log("action", text)
        if is_secret(action):
            await self._user(self.ui.ask("Please enter the password, code or payment details yourself. "
                                         "The model never types them. Continue when you are ready."))
            self.notes.append("You must not type secrets. The user was asked to enter it and continued.")
            return
        if action.kind == "type" and (bad := self.ui.untypeable(action.text)):
            self.ui.log("problem", f"Your keyboard layout cannot type {bad}. Nothing was typed.")
            self.notes.append(f"Not done: the user's keyboard layout cannot type {bad}.")
            self.loops.failed = True
            return
        await self._calm(self.ui.free())  # never act while the user types or talks
        if self._overtaken(text) or not await self._allowed(action, text):
            return
        await self._calm(self.ui.quiet())  # the approval can have taken a while
        if self._overtaken(text):
            return
        self.ui.state("acting", text)
        where = "" if action.x is None else f" at x {action.x:g}, y {action.y:g} of 1000"
        self.ui.log("timing", f"The action starts{where}.")
        start, self.pressed, self.released = self.clock(), None, None
        try:
            with self.watch.on("acting"):
                result, worked = await self._perform(action)
        except TakenOver as reason:
            self.field = self.typed = ""
            self.ui.log("timing", f"The action was interrupted. {reason} {self._took(start)}")
            self.notes.append(f"{text}: interrupted. {reason} It may have happened only in part.")
            self.loops.failed = True
            if self.ui.speaking():
                self.hands.obstacle = None  # no pause, the next step waits for the words
            else:
                await self._pause(str(reason))
            return
        self.ui.log("result", result)
        self.ui.log("timing", self._took(start))
        self.notes.append(f"{text}: {result}")
        self.good = self.good + 1 if worked else 0
        if self.good >= 3:
            self.stage = 0
        await self._trouble(self.loops.step(action, self.eyes.latest.thumb(), worked))

    def _took(self, start):
        now = self.clock()
        text = f"It took {now - start:.2f} s"
        if self.pressed is None:
            return text + ", without a click or key."
        text += f": {self.pressed - start:.2f} s before the input, {(self.released or now) - self.pressed:.2f} s input"
        return text + (f", {now - self.released:.2f} s watching the screen." if self.released else ".")

    async def _allowed(self, action, text):
        mode = self.settings.mode
        reasons, unclear = triage(action, self.field, self.typed) if mode == "yolo" else (must_ask(action), [])
        if self.warning:
            reasons.append(f"the judge warns: {self.warning}")
        if action.kind in ("type", "key") and len(self.restless) > CELLS / 2:
            (unclear if mode == "yolo" else reasons).append(
                "so much of the screen keeps moving that another window could go unnoticed")
        if unclear and not reasons:
            doubt = await self._doubt(action, text, unclear)
            if self._overtaken(text):
                return False
            if self.settings.mode != mode:  # the user wants other rules now
                return await self._allowed(action, text)
            reasons = [*unclear, doubt] if doubt else []
        if self.settings.mode == "step" and not reasons:
            reasons.append("you chose to approve every action")
        if not reasons:
            return True
        self.ui.state("waiting", text)
        spot = self.seen.marked(action.x, action.y) if action.x is not None else None
        exact = text if action.x is None else f"{text} (x {action.x:g}, y {action.y:g})"
        answer = await self._user(self.ui.approve(exact, reasons, spot))
        if self.told and self._overtaken(text):  # new words instead of an answer
            return False
        self.ui.log("decision", {True: "Allowed by you", False: "Refused by you"}.get(answer, "No answer in time, so no"))
        if answer:
            self.warning, self.refused = None, 0
            return True
        self.refused += 1
        self.notes.append(f"{text}: the user refused. Do not try it again. Find another way or ask.")
        if self.refused >= 3:
            self.refused = 0
            reply = await self._user(self.ui.ask("You refused several actions. What should I do instead?"))
            self.notes.append(Said(f"The user says: {reply or 'Continue.'}"))
        return False

    async def _doubt(self, action, text, unclear):
        """Let the judge look at an unclear action. Returns None only if it clearly says that it is harmless."""
        if not self._has("judge"):
            return "no judge is set up that could check this"
        if self._reached(self.steps - 1):
            return "a limit is reached, so the judge did not check this"

        async def messages():
            content = [_text(f"Task from the user: {self.goal}\n\nRecent actions:\n{self._story()}\n\n"
                             f"Next action: {text}\nWhy it is checked: {'; '.join(unclear)}\n\nThe screen:"),
                       _image(self.seen.jpeg())]
            if action.x is not None:
                content += [_text(f"Closer view around the target at x {action.x:g}, y {action.y:g}:"),
                            _image(self.seen.closer(self._around(action.x, action.y))[0])]
            return [{"role": "system", "content": prompts.CHECK}, {"role": "user", "content": content}]

        try:
            raw = one_object(await self._ask("judge", messages))
            verdict, reason = raw.get("verdict"), raw.get("reason", "")
            if set(raw) - {"verdict", "reason"} or verdict not in ("harmless", "ask") or not isinstance(reason, str):
                raise Rejected("Unexpected judge reply.")
        except (Rejected, _model_error()) as error:
            self.ui.log("problem", f"The judge could not check this action. {error}")
            return "the judge could not check this"
        reason = " ".join(reason.split())[:300]
        self.ui.log("check", f"Judge: {verdict}. {reason}")
        return None if verdict == "harmless" else f"the judge is not sure: {reason or 'no reason given'}"

    def _remember(self, a):
        """Keep track of the field that a later Enter belongs to."""
        if a.kind == "type" and not a.enter and "\n" not in a.text:
            if a.target:
                self.field, self.typed = a.target, ""
            self.typed += a.text
        elif a.kind == "click":
            self.field, self.typed = a.target, ""
        elif a.kind == "key" and a.keys == ["ctrl", "l"]:
            self.field, self.typed = "Address bar", ""
        elif a.kind != "key" or a.keys != ["ctrl", "a"]:
            self.field = self.typed = ""

    async def _perform(self, a):
        """Returns (what happened, whether it had a visible effect)."""
        mode = self.settings.mode  # the approval was given, or not needed, under this mode
        with self.hands.action(lambda: self.settings.mode == mode):
            before, obstacle = await self._input(a)
        if obstacle:
            self.field = self.typed = ""
            await self.sleep(REST)  # let the screen settle, or show that it keeps moving
            return obstacle, False
        self._remember(a)
        if a.kind == "move":
            return "The pointer is there.", True
        after = await self._settled()
        self.fresh = True
        effect = cells(before.thumb(), after.thumb()) - self.loops.moving
        if self.area and len(elsewhere := outside(self.area, effect)) >= 12 and len(elsewhere) > len(effect) * .6:
            self.area = None  # a menu or window opened somewhere else
        if a.x is not None and not effect:
            scale = self.seen.width / self.hands.width
            near = (a.x, a.y, int(160 * scale), int(100 * scale))
            effect = changed(before.patch(*near), after.patch(*near)) > .002
        if not effect and a.kind in ("click", "double_click", "right_click", "type") and a.x is not None:
            self.closer, self.missed = (a.x, a.y), True  # so that the model sees how far off it was
        return ("Done. The screen changed.", True) if effect else ("Done, but nothing visible changed.", False)

    async def _input(self, a):
        """Send one action. Returns (the picture right before it, None), or (None, why it was not completed)."""
        hands = self.hands
        if a.x is None and self.ui.has_focus():
            return None, ("Not done: the Voice Speed window has the keyboard focus. "
                          "Click the window you want to use first.")
        points = [] if a.x is None else [(a.x, a.y)] + ([(a.to_x, a.to_y)] if a.kind == "drag" else [])
        scale = self.seen.width / hands.width

        def differs(test, width, height):
            """Another window or dialog may have opened since the model decided."""
            now = self._look()
            return any(test(*(p.patch(x, y, int(width * scale), int(height * scale)) for p in (self.seen, now)))
                       for x, y in points)

        def much(before, after):
            return changed(before, after) > .35

        changed_note = None, "Not done: the screen changed at the target since the last picture."
        if differs(much, 120, 60):
            return changed_note
        now = self._look()
        if points:
            now, before = await self._reach(a.x, a.y)
            # Now buttons may light up under the pointer, so look wider, and at the pattern close by.
            if differs(much, 300, 200) or differs(replaced, 100, 40) or differs(replaced, 48, 20):
                return changed_note
        else:
            await self.sleep(DWELL)
            before = self._look()
        # Whatever changed while nothing was pressed is not an effect of this action.
        self.loops.moving = cells(now.thumb(), before.thumb()) | self.restless | self.ours
        self.drift = cells(self.seen.thumb(), self.replied.thumb()) | cells(self.replied.thumb(), before.thumb())
        self.mark = before
        if a.kind == "move":
            return before, None
        if not points and (self._share(self.seen, self.replied) > FEW or self._share(self.replied, before) > SOME):
            return None, "Not done: the screen changed since the last picture. Check which window is active."
        if self._reached(self.steps - 1):
            return None, "Not done: a limit was reached first."

        self.pressed = self.clock()
        if a.kind in ("click", "double_click"):
            await hands.click(count=2 if a.kind == "double_click" else 1)
        elif a.kind == "right_click":
            await hands.click(RIGHT)
        elif a.kind == "drag":
            await hands.drag(hands.point(a.to_x, a.to_y))
        elif a.kind == "scroll":
            axis, sign = DIRECTIONS[a.direction]
            await hands.scroll(axis, sign * a.amount)
        elif a.kind == "type":
            if points:
                await hands.click()
                await self.sleep(.15)
                if a.replace and not await self._select(a, scale):
                    self.closer, self.missed = (a.x, a.y), True
                    return None, ("Not typed: nothing was selected there, so the field is probably somewhere else. If it is "
                                  "empty, leave out replace.")
                if self.ui.has_focus():
                    return None, "Not done: the click reached the Voice Speed window. Do not use that window."
            if not await self._type(a.text + ("\n" if a.enter else "")):
                return None, ("Typed only up to a line break, because much of the screen changed. "
                              "Check the newest picture before you go on.")
        elif a.kind == "key":
            await hands.press(a.keys)
        self.released = self.clock()
        return before, None

    async def _select(self, a, scale):
        """Two more clicks select the line. False when nothing in this row shows a reaction, not even to the first one.

        Otherwise the text would go to the field that had the keyboard before.
        """
        def row(picture):
            return picture.patch(a.x, a.y, int(1600 * scale), int(60 * scale))

        once = self._look()
        await self.hands.click(count=2)
        await self.sleep(.15)
        twice = self._look()  # a blinking text cursor is smaller than one selected letter
        return any(changed(row(one), row(two)) > .0008 for one, two in ((once, twice), (self.seen, once)))

    async def _type(self, text):
        """False when it ended early at a line break. That is the same as Enter, which can do anything."""
        parts = re.findall(r"\n|[^\n]{1,12}", text)
        line = self._look()  # the screen when this line began, or right before the last line break
        before, since = line, self.clock()
        for n, part in enumerate(parts):
            if "\n" in parts[max(n - 1, 0):n + 1]:  # before and after each line break
                await self.sleep(.2)
                if self._share(line, self._look()) > MUCH:
                    return False
                line = self._look()
                before, since = line, self.clock()
            elif self.clock() - since > .5:  # fast typing is over before a new window shows, so look further back
                before, since = self._look(), self.clock()
            await self.hands.type(part)
            if part != "\n" and self._share(before, self._look()) > MOST:
                raise TakenOver("Much of the screen changed while typing, so the text could land in the wrong place.")
        return True

    def _share(self, before, after):
        """Share of the calm part of the screen that differs.

        A new window covers little of a very large screen, so there it counts as much as on a normal one.
        """
        calm = min(max(CELLS - len(self.restless), CELLS / 2), CELLS * NORMAL / (self.hands.width * self.hands.height))
        return len(cells(before.thumb(), after.thumb()) - self.restless) / calm

    async def _reach(self, x, y):
        """Move to the target, prove that the pointer is there, and pause before any click.

        Returns two pictures with the pointer in place, from before and after the pause.
        """
        target = self.hands.point(x, y)
        await self.hands.travel(target)
        for _ in range(100):
            if self._at(target):
                break
            await self.sleep(.01)
        else:
            raise TakenOver("The pointer did not arrive at the target. You may have moved the mouse.")
        arrived = self._look()
        await self.sleep(DWELL)
        if not self._at(target):
            raise TakenOver("You moved the mouse.")
        return arrived, self._look()

    def _at(self, target):
        return self.eyes.pointer is not None and dist(self.hands.point(*self.eyes.pointer), target) <= NEAR

    async def _settled(self):
        """Wait until the action had its effect and the screen is calm again. Returns the newest picture."""
        start = since = self.clock()
        last, touched, views = self.mark, set(), []
        self.lively = set()
        while True:
            await self.sleep(.03)
            now, picture = self.clock(), self._look()
            if picture is not last:
                fresh = cells(last.thumb(), picture.thumb()) - self.loops.moving
                last = picture
                if fresh:
                    touched |= fresh
                    since = now
            if not views or now - views[-1][0] >= .15:
                views = [*views[-2:], (now, picture.thumb())]
            # Without any change, the program may just be slow. A small one can be only the pressed button.
            least = NOTHING if not touched else LITTLE if len(touched) <= 6 else 0
            if now - start >= least and now - since >= CALM:
                return picture
            if now - start >= LONGEST:
                break
        if len(views) > 2:  # it did not come to rest, so see which parts keep changing
            one, two, three = (thumb for _, thumb in views)
            self.lively = cells(one, two) & cells(two, three)
        return picture

    # Staying on track

    def _routine_check(self):
        """The agent goes on meanwhile. Whatever could do harm is still checked before it happens, see _allowed."""
        if self.checking is None:
            self.checking = asyncio.ensure_future(self._judge(aside=True))

    def _drop_check(self):
        if self.checking and not self.checking.done():
            self.checking.cancel()
            self.cost_known = False
        self.checking = None

    async def _routine_result(self):
        if self.checking is None or not self.checking.done():
            return
        check, self.checking = self.checking, None
        verdict = check.result()
        if verdict and verdict[0] == "stuck":
            await self._trouble(f"the judge sees no progress. {verdict[1]}", judged=True)
        elif verdict and verdict[0] == "done":
            self.notes.append("A check suggests that the task is complete. Say done if you agree.")

    async def _trouble(self, problem, judged=False):
        """Recovery in fixed order: look again, another method, the planner, the user."""
        if not problem:
            return
        self.ui.log("problem", f"Possible loop: {problem}.")
        self.loops.reset()
        if not judged:
            verdict = await self._judge(f"Automatic check: {problem}.")
            if verdict and verdict[0] == "progress":
                return
        self.good = 0
        self.stage += 1
        if self.stage == 1:
            self.notes.append(f"Warning: {problem}. Look closely at the newest picture before the next action.")
        elif self.stage == 2:
            self.notes.append(f"Warning: {problem}. Use a clearly different method now.")
        elif self.stage == 3 and self._has("planner") and not self._reached(self.steps - 1):
            try:
                advice = await self._ask("planner", lambda: self._side_messages(prompts.PLANNER))
            except _model_error() as error:
                self.ui.log("problem", f"The planner could not help. {error}")
                return
            advice = advice.strip()[:1000]
            self.ui.log("check", f"Planner: {advice}")
            self.notes.append(f"Advice from a planner: {advice}")
        else:
            self.stage = 0
            answer = await self._user(self.ui.ask(f"I am stuck: {problem}. What should I do?"))
            self.notes.append(Said(f"You were stuck. The user says: {answer or 'Try again.'}"))

    def _reached(self, steps):
        """The limit that is used up after this many complete steps, or None."""
        s = self.settings
        steps -= self.free
        if steps >= s.max_steps:
            return f"{steps} steps"
        if (self.clock() - self.started - self.waited) / 60 >= s.max_minutes:
            return f"{s.max_minutes} minutes"
        if self.cost >= s.max_usd:
            return f"${self.cost:.2f}"
        return None

    async def _within_limits(self, steps):
        reached = self._reached(steps)
        if not reached:
            return True
        self.ui.log("problem", f"Limit reached: {reached}.")
        if not await self._user(self.ui.more(reached)):
            return False
        self.steps, self.free, self.cost, self.started, self.waited = 0, 0, 0.0, self.clock(), 0.0
        return True

    async def _pause(self, reason):
        self.pausing = False
        self.field = self.typed = ""  # the user may click somewhere else
        self.news.clear()
        await self._user(self.ui.paused(reason))
        if self.hands:
            self.hands.obstacle = None
        self.notes.append("There was a pause. The user may have changed something on the screen.")

    async def _user(self, waiting):
        """Time spent waiting for the user does not count against the limit."""
        since = self.clock()
        try:
            with self.watch.on("waiting for you"):
                return await waiting
        finally:
            self.waited += self.clock() - since

    async def _calm(self, waiting):
        """Wait until the user is done with something, and log it if that took a while."""
        since = self.clock()
        await self._user(waiting)
        if (took := self.clock() - since) >= .05:
            self.ui.log("timing", f"Waited {took:.2f} s until you were done.")


def _text(text):
    return {"type": "text", "text": text}


def _image(jpeg):
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}


def _model_error():
    from models import ModelError
    return ModelError
