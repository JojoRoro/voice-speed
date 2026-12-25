"""The conference assistant: it listens to several people and lets the agent do what they ask for.

Three things go on at the same time, so that listening never waits for the screen:
  _listen  turns sound into lines and finds out who said them
  _decide  lets the listener model read new lines, which can start, queue, change or stop tasks
  _work    gives one task after the other to the agent that controls the screen, see agent.py

The listener only proposes. Whether somebody may give tasks is decided here, by plain code: every order has to name
the lines it comes from, one of them must be new, and all of them must come from people who may give tasks.

The parts it needs are passed in, so tests can run it with fake ones:
  client  models.Client
  ui      the main window: begin(goal) -> task with the result, cut(), tell(text), progress(), talking_now(),
          log(kind, text), changed(), spent_talking(cost, known), await more(reached)
"""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import io
from time import monotonic
import wave

from actions import Rejected, one_object
from agent import Problem
from hearing import RATE
import prompts
from words import NOTHING, STOP, bare

SECOND = RATE * 2  # bytes
SAMPLE, ENOUGH, GAP = 6, 2.5, .8  # seconds: of a voice sample, of talk to know somebody new, of silence between samples
SAMPLES = 8  # sent with each recording at most
CALM, FULL = 2, 12  # without a running task: seconds of silence, or of talk, until a recording is sent
RECENT, NOTES, TASKS = 80, 30, 12  # how much of the past the listener gets
AGAIN = 2  # how often a request may fail or make no sense before the words are given up
ORDERS = {"queue": {"task"}, "now": {"task"}, "tell": {"text"}, "stop": set(), "drop": {"job"}}
WORDS = {"say": {"text"}, "note": {"text"}}  # harmless, so they need no lines


@dataclass(eq=False)
class Person:
    name: str
    may: bool = False  # give tasks
    samples: list = field(default_factory=list)  # of their voice, kept in memory until the conference ends
    settled: bool = False  # the user knows who this is, so the sample stays as it is


@dataclass(eq=False)
class Line:
    number: int
    when: str
    who: Person | None
    text: str


@dataclass(eq=False)
class Job:
    number: int
    goal: str
    lines: list
    state: str = "waiting"  # then running, and at the end done, failed or stopped
    result: str = ""


class People:
    """Recognises voices across recordings.

    A speech server names speakers anew in every recording. So each recording starts with a short sample of everybody
    known so far. Whoever gets the same name as a sample is that person.
    """

    def __init__(self):
        self.known = []
        self._count = 0

    def with_samples(self, sound):
        """Returns (sound, [(person, start, end)], where the new part begins), in seconds."""
        marks, parts, at = [], [], 0.0
        for person in self.known:
            for sample in person.samples:
                if len(marks) == SAMPLES:
                    break
                seconds = len(sample) / SECOND
                marks.append((person, at, at + seconds))
                parts += [sample, bytes(int(GAP * RATE) * 2)]
                at += seconds + GAP
        return b"".join([*parts, sound]), marks, at

    def sort(self, pieces, marks, begin, sound):
        """Turns the server's pieces into [(person or None, text)]. None means that nobody can say for sure."""
        heard = {}  # the server's name for a speaker -> people with that name
        for person, start, end in marks:
            shares = {}
            for piece in pieces:
                if piece.speaker is not None and (both := min(end, piece.end) - max(start, piece.start)) > 0:
                    shares[piece.speaker] = shares.get(piece.speaker, 0) + both
            if shares:
                heard.setdefault(max(shares, key=shares.get), set()).add(person)
        new = [piece for piece in pieces if not marks or (piece.start + piece.end) / 2 >= begin - GAP / 2]
        own = {}
        for piece in new:
            if piece.speaker is not None:
                own.setdefault(piece.speaker, []).append(piece)
        for name, said in own.items():
            clip = self._clip(said, begin, sound)
            if name not in heard and len(clip) >= ENOUGH * SECOND:
                self._count += 1
                person = Person(f"Person {self._count}", samples=[clip])
                self.known.append(person)
                heard[name] = {person}
            elif len(heard.get(name, ())) == 1:
                person, = heard[name]
                # A longer sample is surer. But one that the user relies on must never drift to somebody else.
                if not person.settled and not person.may and len(clip) > len(person.samples[0]):
                    person.samples[0] = clip
        return [(next(iter(heard[p.speaker])) if len(heard.get(p.speaker, ())) == 1 else None, p.text) for p in new]

    @staticmethod
    def _clip(pieces, begin, sound):
        clip = b""
        for piece in sorted(pieces, key=lambda p: p.start - p.end):  # the longest first
            start, end = (max(0, int((t - begin) * RATE)) * 2 for t in (piece.start, piece.end))
            clip += sound[start:end]
        return clip[:SAMPLE * SECOND]


class Meeting:
    def __init__(self, client, ui, settings, scope="screen", clock=monotonic, sleep=asyncio.sleep):
        self.client, self.ui, self.settings, self.scope = client, ui, settings, scope
        self.clock, self.sleep = clock, sleep
        self.people, self.you = People(), Person("You", may=True)
        self.lines, self.jobs, self.notes = [], [], []
        self.current = None  # the job that the agent works on
        self._order = []  # of the jobs that wait
        self.cost, self.cost_known, self._agreed = 0.0, True, 0.0
        self._sounds, self._last = deque(), 0.0  # sound that was not sent yet, and when the newest came
        self._new = set()  # numbers of lines that the listener has not seen
        self._refused = set()  # numbers of lines with an order from somebody who may not give any
        self._heard, self._fresh, self._due = asyncio.Event(), asyncio.Event(), asyncio.Event()

    # What the user does

    def may(self, person):
        return person is self.you or self.settings.command == "everyone" or person is not None and person.may

    def allow(self, person, may):
        """Somebody may give tasks from now on, or not any more. What they asked for in vain is looked at again."""
        person.may, person.settled = may, True
        again = {line.number for line in self.lines[-RECENT:] if line.number in self._refused and line.who is person}
        if may and again:
            self._refused -= again
            self._new |= again
            self._fresh.set()
        self.ui.changed()

    def refused(self, line):
        return line.number in self._refused and not self.may(line.who)

    def text(self):
        """The conversation, to save it."""
        return "\n".join(f"{line.when}  {self._name(line.who)}: {line.text}" for line in self.lines) + "\n"

    def rename(self, person, name):
        """Two people with the same name are the same person."""
        name = " ".join(name.split())[:40]
        if not name or person not in self.people.known:
            return
        same = next((p for p in self.people.known if p is not person and p.name.casefold() == name.casefold()), None)
        if same:
            self.people.known.remove(person)
            same.samples = (same.samples + person.samples)[:3]
            same.may, same.settled = same.may or person.may, True
            for line in self.lines:
                line.who = same if line.who is person else line.who
        else:
            person.name, person.settled = name, True
        self.ui.changed()

    def write(self, text):
        """The user types something instead of saying it."""
        self._add(self.you, text)

    def hear(self, recording):
        """Somebody said something. `recording` is a WAV file."""
        with wave.open(io.BytesIO(recording)) as file:
            self._sounds.append(file.readframes(file.getnframes()))
        self._last = self.clock()
        self._heard.set()

    def stop_job(self, job):
        if job is self.current:
            self._end_current("stopped")
        elif job.state == "waiting":
            job.state = "stopped"
        self.ui.changed()

    async def run(self):
        """Goes on until it is cancelled. Raises Problem when it cannot."""
        work = [asyncio.ensure_future(part()) for part in (self._listen, self._decide, self._work)]
        try:
            done, _ = await asyncio.wait(work, return_when=asyncio.FIRST_EXCEPTION)
            for part in done:
                part.result()
        finally:
            for part in work:
                part.cancel()
            await asyncio.gather(*work, return_exceptions=True)
            self.current = None
            for job in self.jobs:
                if job.state in ("waiting", "running"):
                    job.state = "stopped"
            self.ui.changed()

    # Listening

    async def _listen(self):
        failed = 0
        while True:
            await self._heard.wait()
            # Short pieces are collected first. That costs less, and it is easier to tell people apart. While the
            # agent works, everything is sent at once, because it can be a reason to stop.
            while not self.current and sum(map(len, self._sounds)) < FULL * SECOND and (
                    self.ui.talking_now() or self.clock() - self._last < CALM):
                await self.sleep(.1)
            self._heard.clear()
            sound = bytes(int(.3 * RATE) * 2).join(self._sounds)
            self._sounds.clear()
            try:
                said = await self._recognise(sound)
                failed = 0
            except _model_error() as error:
                if not error.retry:
                    raise Problem(str(error)) from None
                failed += 1
                self.ui.log("problem", str(error))
                if failed < AGAIN:
                    self._sounds.appendleft(sound)
                    self._heard.set()
                    await self.sleep(3)
                else:
                    failed = 0
                    self.ui.log("problem", "Some words were lost, because the speech server did not answer.")
                continue
            for person, text in said:
                self._add(person, text)
            await self._within_limit()

    async def _recognise(self, sound):
        from voice import wav
        if not self.settings.roles["speakers"]:
            return [(None, await self.client.transcribe(wav(sound)))]
        full, marks, begin = self.people.with_samples(sound)
        pieces, cost = await self.client.talk(wav(full))
        self._spent(cost)
        return self.people.sort(pieces, marks, begin, sound)

    def _add(self, person, text):
        text = " ".join(text.split())[:1000]  # one line, so that nobody can speak a line of somebody else
        words = bare(text)
        if words in NOTHING:
            return
        line = Line(len(self.lines) + 1, datetime.now().strftime("%H:%M"), person, text)
        self.lines.append(line)
        name = bare(self.settings.called)
        if self.current and self.may(person) and words.removeprefix(name).removesuffix(name).strip() in STOP:
            self.ui.log("decision", f"{self._name(person)} said stop.")
            self._end_current("stopped")
        else:
            self._new.add(line.number)
            self._fresh.set()
        self.ui.changed()

    @staticmethod
    def _name(person):
        return person.name if person else "Somebody"

    # Deciding

    async def _decide(self):
        failed = 0
        while True:
            await self._fresh.wait()
            self._fresh.clear()
            new = set(self._new)
            if not new:
                continue
            role = "listener" if self.settings.roles["listener"] else "actor"
            try:
                reply = await self.client.ask(role, lambda: self._messages(new, failed > 0))
                self._spent(reply.cost)
                orders = read(reply.text)
            except (Rejected, _model_error()) as error:
                self.ui.log("problem", f"The listener could not decide. {error}")
                if isinstance(error, _model_error()) and not (error.retry or error.garbled):
                    raise Problem(str(error)) from None
                failed += 1
                if failed < AGAIN:
                    self._fresh.set()
                    await self.sleep(2)
                    continue
                orders = []
            failed = 0
            self._new -= new
            for order in orders:
                self._follow(order, new)
            await self._within_limit()

    def _messages(self, new, again):
        s = self.settings
        may = "everyone" if s.command == "everyone" else ", ".join(
            [p.name for p in self.people.known if p.may] + ["You"])
        jobs = [f"{job.number}. {job.state}: {job.goal}" + (f" Result: {job.result[:400]}" if job.result else "")
                + (f" Last steps: {self.ui.progress()}" if job is self.current else "") for job in self.jobs[-TASKS:]]
        lines = [f"{'*' if line.number in new else ' '}{line.number} [{self._name(line.who)}"
                 f"{'' if self.may(line.who) else ', may not give tasks'}] {line.text}"
                 for line in self.lines if line.number > len(self.lines) - RECENT or line.number in new]
        parts = [f"The assistant is called: {s.called or 'Computer'}\n{prompts.HELP[s.help]}",
                 f"These people may give tasks: {may}. “You” is the owner of the computer, who types.",
                 f"Instructions from the owner:\n{text}" if (text := s.instructions(self.scope)) else "",
                 "Your notes:\n" + "\n".join(f"- {note}" for note in self.notes[-NOTES:]) if self.notes else "",
                 "Tasks:\n" + ("\n".join(jobs) or "None yet"),
                 "Conversation, new lines have a *:\n" + "\n".join(lines),
                 prompts.LISTENER_REMINDER if again else ""]
        return [{"role": "system", "content": prompts.LISTENER},
                {"role": "user", "content": "\n\n".join(part for part in parts if part)}]

    def _follow(self, order, new):
        act, log = order["act"], self.ui.log
        if act == "say":
            log("say", order["text"])
        elif act == "note":
            self.notes.append(order["text"][:500])
            return
        else:
            if not self._entitled(order, new):
                return
            if act == "tell" and not self.current:
                act, order = "queue", {**order, "task": order["text"]}
            if act in ("queue", "now"):
                job = Job(len(self.jobs) + 1, order["task"], [self.lines[n - 1] for n in order["lines"]])
                self.jobs.append(job)
                log("request", f"{'Now' if act == 'now' else 'Queued'} for {self._names(job.lines)}: {job.goal}")
                if act == "now":
                    # The newest urgent job goes first. An interrupted one can start again after it.
                    waiting = [j for j in self.jobs if j.state == "waiting" and j is not job]
                    if before := self.current:
                        self._end_current("waiting" if order.get("resume") else "stopped")
                        waiting = [before, *waiting] if order.get("resume") else waiting
                    self._order = [job, *waiting]
                else:
                    self._order = [*self.waiting, job]
                self._due.set()
            elif act == "tell":
                log("request", f"{self._names([self.lines[n - 1] for n in order['lines']])} added: {order['text']}")
                self.ui.tell(order["text"])
            elif act == "stop":
                if self.current:
                    self._end_current("stopped")
            elif act == "drop":
                job = next((j for j in self.jobs if j.number == order["job"] and j.state == "waiting"), None)
                if job:
                    self.stop_job(job)
        self.ui.changed()

    def _entitled(self, order, new):
        """The listener can be wrong or be talked into something. This is what decides who may give tasks."""
        numbers = order["lines"]
        if not numbers or any(not 1 <= n <= len(self.lines) for n in numbers) or not new & set(numbers):
            self.ui.log("problem", "The listener wanted something that nobody just asked for. It was ignored.")
            return False
        others = [self.lines[n - 1] for n in numbers if not self.may(self.lines[n - 1].who)]
        if others:
            self._refused |= {line.number for line in others}
            self.ui.log("decision", f"Not done, because {self._names(others)} may not give tasks: "
                                    f"“{others[0].text[:200]}”")
            return False
        return True

    def _names(self, lines):
        return " and ".join(dict.fromkeys(self._name(line.who) for line in lines))

    # Working

    @property
    def waiting(self):
        """The queue, next one first."""
        return [job for job in self._order if job.state == "waiting"]

    def _end_current(self, state):
        job, self.current = self.current, None
        job.state = state
        self.ui.cut()

    async def _work(self):
        while True:
            waiting = self.waiting
            if not waiting:
                self._due.clear()
                await self._due.wait()
                continue
            job = self.current = waiting[0]
            job.state = "running"
            words = " ".join(f"{self._name(line.who)}: “{line.text}”" for line in job.lines)
            task = self.ui.begin(f"{job.goal}\n(Asked for in a conversation. {words})")
            self.ui.changed()
            await asyncio.wait({task})
            if self.current is job:
                self.current = None
                if task.cancelled():
                    job.state = "stopped"
                elif error := task.exception():
                    job.state, job.result = "failed", str(error) if isinstance(error, (Problem, _model_error())) else \
                        "Something went wrong inside the app."
                else:
                    job.state, job.result = "done", task.result()
                if job.state == "failed":
                    self.ui.log("problem", job.result)
            self.ui.changed()

    # Cost

    def _spent(self, cost):
        if cost is None:
            self.cost_known = False
        else:
            self.cost += cost
        self.ui.spent_talking(self.cost, self.cost_known)

    async def _within_limit(self):
        limit = self.settings.max_talk_usd
        if self.cost - self._agreed < limit:
            return
        self._agreed = self.cost  # both loops come here, and only one should ask
        if not await self.ui.more(f"${self.cost:.2f} for listening"):
            raise Problem("The conference ended at the cost limit.")


def read(text):
    """Strictly read what the listener wants. Raises actions.Rejected."""
    raw = one_object(text)
    if set(raw) != {"do"} or not isinstance(raw["do"], list) or len(raw["do"]) > 10:
        raise Rejected("The reply must be one object with the list “do”.")
    for order in raw["do"]:
        act = order.get("act") if isinstance(order, dict) else None
        if not isinstance(act, str) or act not in ORDERS and act not in WORDS:
            raise Rejected("Unknown order.")
        needs = {"act", "lines"} | ORDERS[act] if act in ORDERS else {"act"} | WORDS[act]
        extra = set(order) - needs - ({"resume"} if act == "now" else {"lines"})
        if extra or needs - set(order):
            raise Rejected(f"Wrong fields for {act}.")
        numbers = order.get("lines", [])
        if (not isinstance(numbers, list) or any(type(n) is not int for n in numbers)
                or type(order.get("job", 0)) is not int or type(order.get("resume", False)) is not bool):
            raise Rejected(f"Wrong values for {act}.")
        for name in ("task", "text"):
            if name in order and (not isinstance(order[name], str) or not order[name].strip() or len(order[name]) > 2000):
                raise Rejected(f"Wrong text for {act}.")
    return raw["do"]


def _model_error():
    from models import ModelError
    return ModelError
