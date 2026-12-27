"""OpenAI-compatible chat and speech over the GTK main loop."""

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
import inspect
import io
import json
import math
import secrets
import time
import wave

import gi
gi.require_version("Soup", "3.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Soup

import actions
import address
import reasoning
from store import Choice, Provider, VOICE_ROLES

LIST_HEADERS, FIRST_TOKEN, OVERALL, BETWEEN = 15, 90, 180, 30
# How much a model may write. Without a limit, OpenRouter sets money aside for the longest reply that the model can give,
# and refuses the request when there is less left. Reasoning counts too, so more of it needs more room.
ROOM, MORE_ROOM = 4000, 16000
# Hosts that begin to answer first, with ":nitro" only. That sorts by speed of writing, which matters less for the short
# replies here. Measured on 2026-12-26. OpenRouter goes on with other hosts if these cannot answer.
QUICK = {"thinkingmachines/inkling-2-small": ("cloudflare", "together"),
         "qwen/qwen4-35b-a3b": ("primeintellect/fast", "modal/fp8")}
AGAIN = 2  # how often a model may repeat a reply that made no sense
LINE, TEXT, OVERHEAD, MODELS = 65536, 32768, 1024 * 1024, 8 * 1024 * 1024


class ModelError(Exception):
    def __init__(self, message, retry=False, status=None, garbled=False):
        super().__init__(message)
        self.retry = retry
        self.garbled = garbled  # the server works, but this one reply made no sense
        self.status = status


@dataclass
class Reply:
    text: str
    model: str
    provider: Provider
    choice: Choice
    cost: float | None
    first_token: float
    reasoned: bool
    backup: bool


@dataclass
class ModelInfo:
    id: str
    name: str
    images: bool | None
    levels: tuple  # of reasoning, lowest first


@dataclass
class Piece:
    """A part of a recording that one person said. The speaker is the server's own name, only good for this recording."""
    start: float
    end: float
    speaker: str | None
    text: str


@dataclass
class Check:
    label: str
    ok: bool | None
    detail: str


def _destination(provider):
    try:
        return address.parse(provider.url)
    except ValueError as error:
        raise ModelError(str(error)) from None


def _live(entry, path):
    """False for models that only take batches, which are answered hours later."""
    paths = entry.get("endpoints")
    return not isinstance(paths, list) or any(isinstance(p, str) and p.endswith(path) for p in paths)


def _tells_speakers(entry):
    """OpenRouter lists the options of each speech model."""
    kinds = entry.get("output_modalities")
    return isinstance(kinds, list) and any(
        isinstance(kind, dict) and "diarize" in (kind.get("supported_parameters") or {}) for kind in kinds)


def _invalid():
    return ModelError("The server sent a reply I could not read.", garbled=True)


def _limit(size, maximum):
    if size > maximum:
        raise ModelError("The server's reply was too large.")


def _string(value):
    if not isinstance(value, str) or "\0" in value:
        raise _invalid()
    try:
        value.encode()
    except UnicodeError:
        raise _invalid() from None
    return value


def _object(value):
    if not isinstance(value, dict):
        raise _invalid()
    return value


def _json(data):
    try:
        return _object(json.loads(data.decode("utf-8")))
    except (ValueError, RecursionError):
        raise _invalid() from None


def _server_error(data, key, status=None):
    message = {
        400: "The server could not accept this request.",
        401: "The server did not accept the key.",
        403: "The server denied access.",
        404: "The server could not find this model or address.",
        429: "The server is busy. Try again later.",
    }.get(status, "The server reported an error.")
    if status:
        message += f" (HTTP {status})"
    try:
        detail = _string(_object(data.get("error")).get("message"))
        if key:
            detail = detail.replace(key, "[removed]")
        message += " " + " ".join(detail.split())[:200]
    except ModelError:
        pass
    return ModelError(message, status == 429 or 500 <= (status or 0) < 600, status)


async def _chunks(stream, *, chat=False):
    # The first chat chunk has its own, longer deadline.
    timeout = None if chat else BETWEEN
    while True:
        async with asyncio.timeout(timeout):
            chunk = await stream.read_bytes_async(16384, 0)
        if not chunk.get_size():
            break
        yield chunk.get_data()
        timeout = BETWEEN


async def _body(stream, maximum):
    data = bytearray()
    async for chunk in _chunks(stream):
        _limit(len(data) + len(chunk), maximum)
        data.extend(chunk)
    return _json(data)


async def _lines(stream):
    # read_line_async can allocate an unbounded buffer before it sees a newline.
    pending = bytearray()
    async for chunk in _chunks(stream, chat=True):
        pending.extend(chunk)
        lines = pending.split(b"\n")
        pending = lines.pop()
        for line in lines:
            _limit(len(line), LINE)
            yield line + b"\n"
        _limit(len(pending), LINE)
    if pending:
        yield pending


async def _events(stream, plain):
    """Count even the comments and blank lines against the overhead limit."""
    body = bytearray()
    first = True
    async for line in _lines(stream):
        if first and line.strip():
            plain = plain or line.lstrip().startswith(b"{")
            first = False
        if plain:
            body.extend(line)
            _limit(len(body), TEXT + OVERHEAD)
        else:
            payload = line[5:].strip() if line.startswith(b"data:") else None
            yield payload, len(line), True
    if plain:
        yield body, len(body), False


async def _read_chat(stream, key, first, trip, plain):
    try:
        return await _read_reply(stream, key, first, trip, plain)
    except ModelError as error:
        if not error.garbled or not trip.payload:
            raise
        text = bytes(trip.payload).decode("utf-8", "replace")
        if key:
            text = text.replace(key, "[removed]")
        raise ModelError(f"{error} It said: “{_start(text)}”", garbled=True) from None


def _start(text):
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text if len(text) <= 200 else text[:200] + "…"


async def _read_reply(stream, key, first, trip, plain):
    parts = []
    called = False
    size = wire = 0
    reasoned = finished = False
    cost = delay = None
    async for payload, count, streaming in _events(stream, plain):
        wire += count
        if streaming and payload == b"[DONE]":
            _limit(wire - size, OVERHEAD)
            finished = True
            break
        if streaming and not payload:
            _limit(wire - size, OVERHEAD)
            continue
        trip.payload = payload  # for the log, in case it cannot be read
        event = _json(payload)
        if type(event.get("provider")) is str and event["provider"].isprintable():
            trip.host = event["provider"][:40]
        if "error" in event:
            raise _server_error(event, key)
        usage = _object(event.get("usage") or {})
        details = _object(usage.get("completion_tokens_details") or {})
        tokens = details.get("reasoning_tokens")
        if type(tokens) is int and tokens > 0:
            reasoned = True
        written = usage.get("completion_tokens")
        if type(written) is int and written > 0:
            trip.extra = f" It wrote {written} tokens" + (f", {tokens} of them to think." if reasoned and tokens else ".")
        price = usage.get("cost")
        if type(price) in (float, int) and 0 <= price < math.inf:
            cost = float(price)
        choices = event.get("choices", [])
        if not isinstance(choices, list) or (not choices and not usage):
            raise _invalid()
        if choices:
            item = _object(choices[0])
            finish = item.get("finish_reason")
            if finish == "content_filter":
                raise ModelError("The model refused this request.")
            if finish == "length":
                raise ModelError("The reply was cut off because it reached the model's limit.")
            if finish == "error":
                raise _server_error(item, key)
            if finish is not None:
                finished = bool(_string(finish))
            delta = item.get("delta" if streaming else "message")
            delta = _object({} if delta is None and finish else delta)
            if delta.get("refusal"):
                raise ModelError("The model refused this request.")
            called = called or bool(delta.get("tool_calls"))
            thinking = delta.get("reasoning") or delta.get("reasoning_content")
            if thinking:
                reasoned = True
            content = delta.get("content")
            if content is not None:
                size += len(_string(content).encode())
                _limit(size, TEXT)
                parts.append(content)
            if delay is None and (content or thinking):
                delay = trip.mark("first word")
                first.reschedule(None)
        _limit(wire - size, OVERHEAD)
        if not streaming:
            finished = True
    if not finished:
        raise ModelError("The connection ended before the reply was complete.", retry=True)
    text = "".join(parts).strip()
    if text.startswith("<think>"):
        reasoned = True
        text = text.partition("</think>")[2].strip()
    trip.payload = b""
    if not text:
        raise ModelError("The model tried to call a tool instead of writing a reply." if called else
                         "The model's reply was empty.", garbled=True)
    return text, cost, delay, reasoned, streaming


def _seconds(value):
    if type(value) not in (int, float) or not 0 <= value < math.inf:
        raise _invalid()
    return float(value)


def _pieces(data):
    """Who said what, from the formats that servers use: labels on whole segments, or only on single words."""
    def read(entries, name):
        for entry in entries or ():
            text = _string(_object(entry).get(name) or "")
            who = entry.get("speaker", entry.get("speaker_id"))
            if type(who) not in (str, int, type(None)):
                raise _invalid()
            if text.strip():
                yield Piece(_seconds(entry.get("start")), _seconds(entry.get("end")), None if who is None else str(who), text)

    segments, words = data.get("segments"), data.get("words")
    if not all(isinstance(part, (list, type(None))) for part in (segments, words)):
        raise _invalid()
    words = list(read(words, "word"))
    if any(word.speaker is not None for word in words):  # more exact, a segment can have two speakers
        result = []
        for word in words:
            if result and result[-1].speaker == word.speaker and word.start - result[-1].end < 1.5:
                result[-1].text += " " + word.text.strip()
                result[-1].end = max(result[-1].end, word.end)
            else:
                result.append(replace(word, text=word.text.strip()))
        return result
    result = list(read(segments, "text"))
    for piece in result:
        piece.text = piece.text.strip()
    return result


class Trip:
    """When one request was sent and what came back when. The log shows it."""

    def __init__(self, clock=time.monotonic, report=lambda text: None):
        self.clock, self.report = clock, report
        self.start, self.marks, self.extra = None, {}, ""
        self.payload = b""  # the part of the reply that is being read
        self.host = ""  # who ran the model, if the server passes requests on

    def sent(self, text):
        self.start, self.marks, self.extra, self.host = self.clock(), {}, "", ""
        self.report(text)

    def mark(self, name):
        self.marks[name] = self.clock() - self.start
        return self.marks[name]

    def ended(self, how="answered", why=""):
        if self.start is None:
            self.report(f"nothing was sent. {why}")
            return
        marks = ", ".join(f"{name} {seconds:.2f} s" for name, seconds in self.marks.items())
        self.report(f"{how} after {self.clock() - self.start:.2f} s{f' ({marks})' if marks else ''}."
                    f"{f' {why}' if why else self.extra}{f' Host: {self.host}.' if self.host else ''}")
        self.start = None


class Client:
    def __init__(self, store, on_active=lambda role, provider, model: None, clock=time.monotonic, consent=None,
                 report=lambda role, text: None):
        self.store = store
        self.on_active = on_active
        self.consent = consent  # async (role, provider) -> bool, asked before anything is sent for a task
        self.report = report  # told when requests are sent and answered, for the log
        self.clock = clock
        self.session = Soup.Session(user_agent="voice-speed")
        self.cooldown = {}
        self.wordless = set()  # (provider ID, speech model) that refused a list of names
        self.described = {}  # provider address -> {model ID: ModelInfo}, from the last list

    def close(self):
        self.session.abort()

    @asynccontextmanager
    async def _request(self, provider, path, body=None, key=None, still=lambda: True, trip=None):
        trip = trip or Trip(self.clock)
        target = _destination(provider)
        url = target.url + path
        try:
            if isinstance(body, Soup.Multipart):
                msg = Soup.Message.new_from_multipart(url, body)
            else:
                msg = Soup.Message.new("GET" if body is None else "POST", url)
        except (TypeError, ValueError):
            # Soup is stricter about URL escapes than urllib.
            raise ModelError("The server address is not valid.") from None
        what = f"asked {provider.name} for its models."
        if isinstance(body, dict):
            data = json.dumps(body).encode()
            msg.set_request_body_from_bytes("application/json", GLib.Bytes.new(data))
            what = f"sent {len(data) / 1000:.0f} kB to {provider.name}, {body['model']}."
        elif body:
            size = sum(body.get_part(n)[-1].get_size() for n in range(body.get_length()))
            what = f"sent {size / 1000:.0f} kB to {provider.name}."
        # Check that Soup interpreted the key's destination the same way as the store.
        uri = msg.get_uri()
        host = uri.get_host().lower()
        host = f"[{host}]" if ":" in host else host
        if f"{uri.get_scheme()}://{host}:{uri.get_port()}" != target.origin:
            raise ModelError("The server address is ambiguous.")
        msg.add_flags(Soup.MessageFlags.NO_REDIRECT | Soup.MessageFlags.DO_NOT_USE_AUTH_CACHE)
        if key is None:
            key = await self.store.key(provider)
        if key:
            if not key.isascii() or not key.isprintable():
                raise ModelError("The key contains invalid characters.")
            msg.get_request_headers().replace("Authorization", "Bearer " + key)
        if not still():  # unlocking the key or taking a picture can take a while
            raise ModelError("The model settings changed before anything was sent.", retry=True)

        try:
            async with asyncio.timeout(OVERALL):
                async with asyncio.timeout(LIST_HEADERS if body is None else FIRST_TOKEN) as first:
                    trip.sent(what)
                    if body is not None:
                        msg.connect("wrote-body", lambda *_: trip.mark("uploaded"))
                    stream = await self.session.send_async(msg, 0)
                    try:
                        trip.mark("server replied")
                        status = msg.get_status()
                        if 300 <= status < 400:
                            raise ModelError("The server tried to redirect this request. Check its address.", status=status)
                        if not 200 <= status < 300:
                            # A broken error body must never turn a wrong key into a retry.
                            try:
                                detail = await _body(stream, LINE)
                            except (ModelError, GLib.Error):
                                detail = {}
                            raise _server_error(detail, key, status)
                        if body is None:
                            first.reschedule(None)
                        mime = msg.get_response_headers().get_one("Content-Type") or ""
                        yield stream, key, first, trip, mime.startswith("application/json")
                        trip.ended()
                    finally:
                        stream.close(None)
        except TimeoutError:
            if 400 <= msg.get_status() < 500:
                raise _server_error({}, key, msg.get_status()) from None
            raise ModelError("The server took too long to reply.", retry=True) from None
        except GLib.Error as error:
            if error.domain == GLib.quark_to_string(Gio.tls_error_quark()):
                raise ModelError("The secure connection failed. Check the server's certificate.") from None
            if error.domain == GLib.quark_to_string(Soup.session_error_quark()):
                raise _invalid() from None
            raise ModelError("Could not connect to the server or the connection was lost.", retry=True) from None

    async def list_models(self, provider, key=None, speech=False, trip=None, speakers=False):
        """`speakers`: only speech models that can tell people apart, where the server says so."""
        # OpenRouter lists speech models only when asked for them.
        path = "/models?output_modalities=transcription" if speech and provider.openrouter else "/models"
        if speakers and provider.openrouter:
            path = "/audio/transcriptions/models"
        async with self._request(replace(provider), path, key=key, trip=trip) as (stream, secret, *_):
            data = await _body(stream, MODELS)
        if "error" in data:
            raise _server_error(data, secret)
        if not isinstance(data.get("data"), list):
            raise _invalid()
        result = []
        for entry in data["data"]:
            model = _string(_object(entry).get("id"))
            if speakers and provider.openrouter and not _tells_speakers(entry):
                continue
            if provider.openrouter and not _live(entry, "/audio/transcriptions" if speech else "/chat/completions"):
                continue
            name = _string(entry.get("name") or model)
            modes = _object(entry.get("architecture") or {}).get("input_modalities")
            images = "image" in modes if isinstance(modes, list) else None
            levels = reasoning.offered(entry) if provider.openrouter else reasoning.unknown(False)
            result.append(ModelInfo(model, name, images, levels))
        if not speech:
            self.described[provider.url] = {info.id: info for info in result}
        return sorted(result, key=lambda item: item.name.casefold())

    async def _level(self, provider, choice, trip=None):
        """The reasoning level to ask for. Some models refuse to work with reasoning off."""
        if choice.reasoning != "lowest" or not provider.openrouter:
            return choice.reasoning
        try:
            if provider.url not in self.described:
                await self.list_models(provider, trip=trip)
        except ModelError:
            return "default"  # always accepted
        info = reasoning.find(self.described[provider.url], choice.model)
        return info.levels[0] if info and info.levels else "default"

    async def _chat(self, provider, choice, level, messages, backup=False, accepted=None, still=lambda: True, trip=None):
        body = dict(model=choice.model, messages=messages, stream=True, **reasoning.request(level, provider.openrouter))
        if provider.openrouter:
            body["usage"] = {"include": True}
            body["max_tokens"] = ROOM if level in ("none", "minimal", "low") else MORE_ROOM
            model, _, variant = choice.model.partition(":")
            if variant == "nitro" and model in QUICK:
                body["provider"] = {"order": list(QUICK[model])}
        async with self._request(provider, "/chat/completions", body, still=still, trip=trip) as response:
            if accepted:
                accepted()
            text, cost, delay, reasoned, streaming = await _read_chat(*response)
        if provider.address.where == address.HERE:
            cost = 0.0
        return Reply(text, choice.model, provider, choice, cost, delay, reasoned, backup), streaming

    async def _speech(self, provider, choice, wav, accepted=None, still=lambda: True, trip=None, words=()):
        body = Soup.Multipart.new("multipart/form-data")
        body.append_form_string("model", choice.model)
        body.append_form_string("response_format", "json")
        for word in words:
            body.append_form_string("keyterms[]", word)
        body.append_form_file("file", "voice.wav", "audio/wav", GLib.Bytes.new(wav))
        async with self._request(provider, "/audio/transcriptions", body, still=still, trip=trip) as (stream, key, *_):
            if accepted:
                accepted()
            data = await _body(stream, LINE)
        if "error" in data:
            raise _server_error(data, key)
        text = _string(data.get("text"))
        _limit(len(text.encode()), TEXT)
        return text.strip()

    async def _talk(self, provider, choice, wav, still=lambda: True, trip=None, words=()):
        """Like _speech, but says who said what. Returns (pieces, cost or None)."""
        body = Soup.Multipart.new("multipart/form-data")
        body.append_form_string("model", choice.model)
        if "diarize" in choice.model:  # OpenAI's own way
            body.append_form_string("response_format", "diarized_json")
            body.append_form_string("chunking_strategy", "auto")
        else:
            body.append_form_string("response_format", "verbose_json")
            body.append_form_string("diarize", "true")
        for word in words:
            body.append_form_string("keyterms[]", word)
        body.append_form_file("file", "voice.wav", "audio/wav", GLib.Bytes.new(wav))
        async with self._request(provider, "/audio/transcriptions", body, still=still, trip=trip) as (stream, key, *_):
            data = await _body(stream, OVERHEAD)  # every word has its times
        if "error" in data:
            raise _server_error(data, key)
        pieces = _pieces(data)
        if not pieces and (text := _string(data.get("text") or "").strip()):
            pieces = [Piece(0.0, 0.0, None, text)]
        _limit(sum(len(piece.text.encode()) for piece in pieces), TEXT)
        price = _object(data.get("usage") or {}).get("cost")
        cost = float(price) if type(price) in (int, float) and 0 <= price < math.inf else None
        return pieces, 0.0 if provider.address.where == address.HERE else cost

    async def ask(self, role, build):
        async def attempt(provider, choice, backup, still, trip):
            level = await self._level(provider, choice, trip)
            messages = build()
            if inspect.isawaitable(messages):
                messages = await messages
            reply, _ = await self._chat(provider, choice, level, messages, backup, still=still, trip=trip)
            return reply
        return await self._try_choices(role, attempt)

    async def transcribe(self, wav):
        return await self._try_choices("speech", lambda p, c, backup, still, trip: self._with_words(
            p, c, lambda words: self._speech(p, c, wav, still=still, trip=trip, words=words)))

    async def talk(self, wav):
        """Who said what in this recording: (pieces, cost or None)."""
        return await self._try_choices("speakers", lambda p, c, backup, still, trip: self._with_words(
            p, c, lambda words: self._talk(p, c, wav, still=still, trip=trip, words=words)))

    async def _with_words(self, provider, choice, send):
        """Send a recording with the user's list of names. Models that cannot use one get it without from then on."""
        model = provider.id, choice.model
        words = self.store.settings.known_words() if provider.openrouter and model not in self.wordless else []
        try:
            return await send(words)
        except ModelError as error:
            if not words or error.status != 400:
                raise
            self.wordless.add(model)
            return await send([])

    def _resting(self, choice, provider):
        return self.cooldown.get((provider.id, _destination(provider).url, choice.model), -math.inf) > self.clock()

    def _usable(self, role, choice, provider):
        """Settings can change while an earlier model is still answering, so this is checked right before use."""
        settings = self.store.settings
        choices = settings.roles[role]
        if choice not in choices or provider not in settings.providers:
            return False
        local = _destination(self.store.provider(choices[0].provider)).where == address.HERE
        return not local or settings.remote_backup[role] is True or _destination(provider).where == address.HERE

    def _choices(self, role):
        """(choice, provider, identity) in the current order.

        The providers are copies. They keep each destination fixed, even while a screenshot is built or a key is unlocked.
        """
        for choice in list(self.store.settings.roles[role]):
            provider = replace(self.store.provider(choice.provider))
            yield choice, provider, (provider.id, _destination(provider).url, choice.model)

    async def _try_choices(self, role, attempt):
        if not self.store.settings.roles[role]:
            raise ModelError("No model is set up for this job.")
        seen, tried, garbled = set(), [], {}
        last = ModelError("No model could be used.")
        # With nothing else left, waiting out a cooldown would only delay the user.
        resting = all(self._resting(c, p) for c, p, _ in self._choices(role) if self._usable(role, c, p))
        while True:
            # Look at the list anew every time, because the user may have changed it meanwhile.
            for index, (choice, provider, identity) in enumerate(self._choices(role)):
                if (identity not in seen and self._usable(role, choice, provider)
                        and (resting or not self._resting(choice, provider))):
                    break
            else:
                break
            seen.add(identity)
            if self.consent and not await self.consent(role, provider):
                last = ModelError(f"You did not allow sending to {provider.name}.")
                continue
            if not self._usable(role, choice, provider):
                continue
            name = f"{provider.name} ({choice.model})"
            if name not in tried:
                tried.append(name)
            self.on_active(role, provider, choice.model)
            trip = Trip(self.clock, lambda text: self.report(role, text))
            try:
                if identity in self.cooldown and not resting:
                    await self.list_models(provider, trip=trip)
                    self.cooldown.pop(identity, None)
                result = await attempt(provider, choice, index > 0,
                                       lambda: self._usable(role, choice, provider), trip)
                self.cooldown.pop(identity, None)
                return result
            except ModelError as error:
                last = error
                trip.ended("failed", str(error))
                if error.garbled:  # ask again, then go on with the next model
                    garbled[identity] = garbled.get(identity, 0) + 1
                    if garbled[identity] <= AGAIN:
                        seen.discard(identity)
                    continue
                if not error.retry:
                    break
                self.cooldown[identity] = self.clock() + 60
        if tried:
            raise ModelError(f"Tried {', '.join(tried)}. {last}", last.retry, last.status)
        raise last

    async def test(self, role, choice, report):
        provider = replace(self.store.provider(choice.provider))
        speech = role in VOICE_ROLES
        info = None
        connected = allowed = False

        def connection():
            nonlocal connected
            if not connected:
                report(Check("Connection", True, "The server answered."))
                connected = True

        def accepted():
            nonlocal allowed
            connection()
            # Some providers make the model list public. Only a POST tests access.
            report(Check("Key", True, "The server allowed the request."))
            allowed = True

        try:
            if role == "speakers":
                await self._talk(provider, choice, _silence())
                accepted()
            elif speech:
                await self._speech(provider, choice, _silence(), accepted)
            else:
                try:
                    available = await self.list_models(provider)
                    info = next((m for m in available if m.id == choice.model), None)
                except ModelError as error:
                    if error.status != 404:  # A typed model can work without a list.
                        raise
                connection()
                if role == "listener":
                    messages = [{"role": "user", "content": 'Answer only with this JSON object: {"do":[]}'}]
                    level = await self._level(provider, choice)
                    reply, _ = await self._chat(provider, choice, level, messages, accepted=accepted)
                    report(Check("Model", True, "The model answered."))
                    report(Check("Time to first token", True, f"{reply.first_token:.2f} seconds."))
                    return
                if info and info.images is False:
                    report(Check("Key", None, "Only the model list was requested."))
                    report(Check("Model", True, "The server lists this model."))
                    report(Check("Understands pictures", False, "This model accepts text only."))
                    return
                messages, x, y = _picture()
                level = await self._level(provider, choice)
                reply, streaming = await self._chat(provider, choice, level, messages, accepted=accepted)
        except ModelError as error:
            if not connected and (error.status is None or 300 <= error.status < 400):
                report(Check("Connection", False, str(error)))
                return
            connection()
            if not allowed:
                if error.status in (401, 403):
                    report(Check("Key", False, str(error)))
                    return
                report(Check("Key", None, "Could not verify access."))
            label = "Transcription" if speech else "Model"
            if info and error.status in (400, 415, 422):
                report(Check("Model", True, "The server lists this model."))
                label = "Reasoning" if "reasoning" in str(error).casefold() else "Understands pictures"
            report(Check(label, False, str(error)))
            return

        if speech:
            report(Check("Transcription", True, "The server accepted one second of silence."))
            return
        report(Check("Model", True, "The model answered."))
        try:
            point = actions.one_object(reply.text)
            accurate = math.hypot(point["x"] - x, point["y"] - y) <= 40
        except (actions.Rejected, KeyError, TypeError, OverflowError):
            report(Check("Understands pictures", False, "The model did not give a point in the picture."))
        else:
            report(Check("Understands pictures", accurate, "It found the blue circle." if accurate else
                         "It sees pictures but points inaccurately. Clicks may miss."))
        report(Check("Streaming", streaming, "The reply came in parts." if streaming else
                     "The server sent the whole answer at once."))
        if level == "none":
            report(Check("Reasoning off", not reply.reasoned, "The model still reasoned." if reply.reasoned else
                         "No reasoning was reported."))
        else:
            report(Check("Reasoning", True, "The model reasoned before it answered." if reply.reasoned else
                         "No reasoning was reported."))
        report(Check("Time to first token", True, f"{reply.first_token:.2f} seconds."))


def _silence():
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(32000))
    return data.getvalue()


def _picture():
    # 250 pixels, so each pixel covers four units of the requested scale.
    pixels = bytearray(b"\xff" * (250 * 250 * 3))
    positions = [(x, y) for x in (45, 125, 205) for y in (45, 125, 205)]
    target = secrets.choice(positions)
    for cx, cy in positions:
        circle = (cx, cy) == target
        colour = b"\x00\x40\xff" if circle else secrets.choice((b"\xff\x40\x00", b"\x00\xbb\x40"))
        for y in range(cy - 23, cy + 24):
            for x in range(cx - 23, cx + 24):
                if not circle or (x - cx)**2 + (y - cy)**2 <= 23**2:
                    offset = (y * 250 + x) * 3
                    pixels[offset:offset + 3] = colour
    texture = Gdk.MemoryTexture.new(250, 250, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(pixels), 750)
    png = base64.b64encode(texture.save_to_png_bytes().get_data()).decode()
    prompt = ('Find the centre of the blue circle. Use 0 to 1000 on both axes, from the top left. '
              'Answer only with JSON {"x":number,"y":number}.')
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + png}},
    ]}]
    return messages, target[0] * 4, target[1] * 4
