"""Only loopback servers, synthetic pictures and silence."""

import asyncio
import base64
from contextlib import contextmanager
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

try:
    from gi.events import GLibEventLoopPolicy
    import models
    from models import Client, ModelError, ModelInfo, Soup
except (ImportError, ValueError) as error:
    raise unittest.SkipTest(f"Run model tests in the GNOME runtime: {error}") from error

import address
from reasoning import EFFORTS
from store import Choice, Provider, Settings, Store


def event(content=None, finish=None, **delta):
    item = {"delta": dict(content=content, **delta), "finish_reason": finish}
    return b"data:" + json.dumps({"choices": [item]}).encode() + b"\r\n"


DONE = b"data: [DONE]\n\n"
OK = event("hello") + DONE
LIST = {"data": [{"id": "model"}]}


class Server:
    def __init__(self):
        self.server = Soup.Server()
        self.server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        self.server.add_handler(None, self.handle)
        self.url = self.server.get_uris()[0].to_string() + "v1"
        self.calls = []
        self.queries = []
        self.responses = []
        self.paused = []
        self.sent = asyncio.Event()

    def handle(self, server, msg, path, query):
        self.queries.append(query)
        headers = msg.get_request_headers()
        fields = ("Authorization", "User-Agent", "Cookie", "Referer", "Content-Type")
        self.calls.append((path, {f: headers.get_one(f) for f in fields}, msg.get_request_body().data))
        response = self.responses.pop(0) if self.responses else (400, {})
        if response == "stall":
            self.paused.append(msg)
            msg.pause()
            return
        if response == "endless":
            self.socket = msg.get_socket()
            msg.set_status(200)
            msg.get_response_headers().set_encoding(Soup.Encoding.CHUNKED)
            msg.get_response_body().append(event("partial"))
            msg.connect("wrote-chunk", lambda m: self.sent.set())
            return
        status, body = response if isinstance(response, tuple) else (200, response)
        msg.set_status(status)
        msg.get_response_headers().append("Set-Cookie", "tracking=no")
        if 300 <= status < 400:
            msg.get_response_headers().append("Location", body)
            return
        if isinstance(body, bytes):
            msg.set_response("text/event-stream", Soup.MemoryUse.COPY, body)
        else:
            msg.set_response("application/json", Soup.MemoryUse.COPY, json.dumps(body).encode())

    def close(self):
        for msg in self.paused:
            msg.set_status(500)
            msg.unpause()
        self.server.disconnect()


class FakeStore:
    provider = Store.provider

    def __init__(self, providers):
        self.settings = Settings(providers=providers)
        self.keys = {}

    async def key(self, provider):
        return self.keys.get((provider.id, provider.address.origin))


class ModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        old = asyncio.get_event_loop_policy()
        policy = GLibEventLoopPolicy()
        asyncio.set_event_loop_policy(policy)
        cls.addClassCleanup(asyncio.set_event_loop_policy, old)
        cls.loop = policy.get_event_loop()

    def setUp(self):
        self.one, self.two = Server(), Server()
        self.addCleanup(self.one.close)
        self.addCleanup(self.two.close)
        self.a = Provider("First", self.one.url)
        self.b = Provider("Second", self.two.url)
        self.store = FakeStore([self.a, self.b])
        self.store.keys[self.a.id, self.a.address.origin] = "sample-secret"
        self.preferred = Choice(self.a.id, "model")
        self.backup = Choice(self.b.id, "backup")
        self.store.settings.roles["actor"] = [self.preferred, self.backup]
        self.active = []
        self.now = 0
        self.client = Client(self.store, lambda *args: self.active.append(args), lambda: self.now)
        self.addCleanup(self.client.close)
        self.run_async = self.loop.run_until_complete

    def ask(self, build=list):
        return self.run_async(self.client.ask("actor", build))

    def rejected(self, reply, pattern=None):
        self.one.responses.append(reply)
        with self.assertRaises(ModelError) as caught:
            self.ask()
        self.assertFalse(caught.exception.retry)
        self.assertEqual(self.two.calls, [])
        if pattern:
            self.assertRegex(str(caught.exception), pattern)
        return str(caught.exception)

    def test_chat(self):
        self.one.responses.append(b": ping\n\nid: xyz\n" + event("hel") + event("lo", "stop") + DONE)
        reply = self.ask(lambda: [{"role": "user", "content": "test"}])
        self.assertEqual(reply, models.Reply("hello", "model", self.a, self.preferred, 0.0, 0, False, False))
        self.assertEqual(self.active, [("actor", self.a, "model")])
        path, headers, body = self.one.calls[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer sample-secret")
        self.assertEqual(headers["User-Agent"], "voice-speed")
        self.assertIsNone(headers["Referer"])
        self.assertEqual(json.loads(body), dict(model="model", stream=True,
                                               messages=[dict(role="user", content="test")]))

    def test_times_for_the_log(self):
        lines = []
        self.client.report = lambda role, text: lines.append(f"{role} {text}")
        moments = iter(range(100))
        self.client.clock = lambda: next(moments)
        usage = b'data: {"choices":[],"usage":{"completion_tokens":85,"completion_tokens_details":{"reasoning_tokens":40}}}\n'
        self.one.responses.append((500, {}))
        self.two.responses.append(event("ok", "stop") + usage + DONE)
        self.ask()
        sent, failed, again, answered = lines
        self.assertRegex(sent, r"^actor sent \d+ kB to First, model\.$")
        self.assertRegex(failed, r"^actor failed after \d\.00 s \(uploaded 1\.00 s, server replied 2\.00 s\)\. \w.*500")
        self.assertRegex(again, r"^actor sent \d+ kB to Second, backup\.$")
        self.assertEqual(answered, "actor answered after 4.00 s (uploaded 1.00 s, server replied 2.00 s, first word 3.00 s). "
                                   "It wrote 85 tokens, 40 of them to think.")

        lines.clear()
        self.store.settings.roles["speech"] = [self.preferred]
        self.one.responses.append({"text": "hello"})
        self.run_async(self.client.transcribe(bytes(32000)))
        self.assertRegex(lines[0], r"^speech sent 32 kB to First\.$")
        self.assertRegex(lines[1], r"^speech answered after [\d.]+ s \(uploaded [\d.]+ s, server replied [\d.]+ s\)\.$")

    def test_router(self):
        self.one.responses.extend([event("ok", "stop") + b'data: {"choices":[],"usage":{"cost":0.025}}\n' + DONE, OK])
        self.preferred.reasoning = "none"
        with self.router():
            reply = self.ask()
            self.preferred.reasoning = "default"
            self.assertIsNone(self.ask().cost)
        self.assertEqual(reply.cost, .025)
        body = json.loads(self.one.calls[0][2])
        self.assertEqual(body["usage"], {"include": True})
        self.assertEqual(body["reasoning"], {"enabled": False})
        self.assertNotIn("reasoning", json.loads(self.one.calls[1][2]))
        self.assertFalse(Provider("fake", "https://openrouter.ai.example").openrouter)
        self.assertTrue(Provider("real", "https://openrouter.ai/api/v1").openrouter)

    def test_the_router_is_told_how_much_and_where(self):
        """Without a limit, OpenRouter wants money for the longest possible reply and refuses when little is left."""
        lines = []
        self.client.report = lambda role, text: lines.append(text)
        cases = (("model", "none", 4000, None), ("model:nitro", "minimal", 4000, None), ("model", "high", 16000, None),
                 ("thinkingmachines/inkling-2-small", "minimal", 4000, None),
                 ("thinkingmachines/inkling-2-small:nitro", "minimal", 4000, {"order": ["cloudflare", "together"]}))
        for model, level, room, hosts in cases:
            self.preferred.model, self.preferred.reasoning = model, level
            self.one.responses.append(b'data: {"provider":"Cloudflare","choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n' + DONE)
            with self.router():
                self.ask()
            body = json.loads(self.one.calls[-1][2])
            self.assertEqual((body["model"], body["max_tokens"], body.get("provider")), (model, room, hosts))
            self.assertTrue(lines[-1].endswith(" Host: Cloudflare."), lines[-1])
        self.one.responses.append(OK)
        self.ask()
        self.assertNotIn("max_tokens", json.loads(self.one.calls[-1][2]))
        self.assertNotIn("Host", lines[-1])

    @contextmanager
    def router(self):
        """The first server acts as OpenRouter."""
        with (patch.object(Provider, "openrouter", True),
              patch.object(address, "_where", return_value=address.PRIVATE)):
            yield

    def sent(self):
        return [json.loads(body) for path, _, body in self.one.calls if path.endswith("/chat/completions")]

    def test_lowest_level_of_each_model(self):
        """A model that cannot switch reasoning off gets its lowest level, looked up once."""
        self.one.responses.extend([{"data": [
            {"id": "model", "reasoning": {"mandatory": True, "supported_efforts": ["high", "medium", "low"]}},
            {"id": "off", "reasoning": {"mandatory": False, "supported_efforts": ["high", "none"]}},
            {"id": "always", "reasoning": {"mandatory": True}},
            {"id": "never", "supported_parameters": ["temperature"]},
        ]}, *[OK] * 6])
        expected = {"model": {"effort": "low"}, "model:nitro": {"effort": "low"}, "off": {"enabled": False},
                    "always": None, "never": None, "unlisted": None}
        with self.router():
            for name in expected:
                self.preferred.model = name
                self.assertEqual(self.ask().text, "hello")
        self.assertEqual({body["model"]: body.get("reasoning") for body in self.sent()}, expected)
        self.assertEqual([path for path, *_ in self.one.calls].count("/v1/models"), 1)

    def test_router_lists_what_each_job_can_use(self):
        chat, speech = "/api/v1/chat/completions", "/api/v1/audio/transcriptions"
        entries = {"data": [{"id": "talker", "endpoints": [chat, "/api/v1/messages"]}, {"id": "listener", "endpoints": [speech]},
                            {"id": "late:batch", "endpoints": ["/api/v1/batches"]}, {"id": "vague"}]}
        self.one.responses.extend([entries, entries, entries, OK])

        def names(**kind):
            return [info.id for info in self.run_async(self.client.list_models(self.a, **kind))]

        with self.router():
            self.assertEqual(names(speech=True), ["listener", "vague"])
            self.assertEqual(names(), ["talker", "vague"])
            self.assertEqual(list(self.client.described[self.a.url]), ["talker", "vague"])
        self.assertEqual(names(speech=True), ["late:batch", "listener", "talker", "vague"])  # any other server
        self.assertEqual([dict(query or {}) for query in self.one.queries], [{"output_modalities": "transcription"}, {}, {}])

    def test_without_the_model_list(self):
        self.one.responses.extend([(404, {}), OK])
        with self.router():
            self.assertEqual(self.ask().text, "hello")
        self.assertNotIn("reasoning", self.sent()[0])

    def test_chosen_level(self):
        self.one.responses.extend([OK] * 3)
        with self.router():
            self.preferred.reasoning = "xhigh"
            self.ask()
        self.preferred.reasoning = "low"
        self.ask()
        self.preferred.reasoning = "lowest"
        self.ask()
        self.assertEqual([(b.get("reasoning"), b.get("reasoning_effort")) for b in self.sent()],
                         [({"effort": "xhigh"}, None), (None, "low"), (None, None)])
        self.assertEqual(len(self.one.calls), 3)

    def test_models_and_key_scope(self):
        self.one.responses.extend([LIST, LIST, LIST])
        self.two.responses.append({"data": [
            {"id": "z", "name": "Zoo", "architecture": {"input_modalities": ["text"]}},
            {"id": "a", "name": "abc", "architecture": {"input_modalities": ["text", "image"]}},
        ]})
        self.assertEqual(self.run_async(self.client.list_models(self.a)), [ModelInfo("model", "model", None, ("default", *EFFORTS))])
        self.run_async(self.client.list_models(self.a, key="override"))
        self.run_async(self.client.list_models(Provider("Other", self.one.url)))
        self.a.url = self.two.url
        result = self.run_async(self.client.list_models(self.a))
        self.assertEqual([(m.id, m.name, m.images) for m in result], [("a", "abc", True), ("z", "Zoo", False)])
        self.assertEqual([h["Authorization"] for _, h, _ in self.one.calls],
                         ["Bearer sample-secret", "Bearer override", None])
        self.assertIsNone(self.two.calls[0][1]["Authorization"])
        self.assertTrue(all(h["Cookie"] is None for _, h, _ in self.one.calls))

    def test_redirect(self):
        self.one.responses.append((307, self.two.url))
        with self.assertRaisesRegex(ModelError, "redirect"):
            self.ask(lambda: [{"role": "user", "content": "synthetic picture"}])
        self.assertEqual(len(self.one.calls), 1)
        self.assertFalse(self.two.calls)

    def test_invalid_address(self):
        for suffix in ("/bad%", "?query"):
            self.a.url = self.one.url + suffix
            with self.assertRaises(ModelError) as caught:
                self.ask()
            self.assertFalse(caught.exception.retry)
        self.assertFalse(self.one.calls)
        self.assertFalse(self.two.calls)

    def test_wrong_key_and_invalid_requests(self):
        for code in (400, 401, 403, 404, 422):
            detail = "problem sample-secret " + "z" * 250
            error = self.rejected((code, {"error": {"message": detail}}), "problem")
            self.assertNotIn("sample-secret", error)
            self.assertLessEqual(len(error.split("problem")[1]), 200)

    def test_fallback_and_cooldown(self):
        self.one.responses.extend([(429, {}), (500, {}), LIST, OK])
        self.two.responses.extend([OK, OK, OK])
        builds = []

        async def build():
            builds.append(1)
            return [{"role": "user", "content": str(len(builds))}]

        self.assertTrue(self.ask(build).backup)
        self.assertEqual(json.loads(self.two.calls[0][2])["messages"][0]["content"], "2")
        self.assertEqual(self.active, [("actor", self.a, "model"), ("actor", self.b, "backup")])
        self.now = 59
        self.assertTrue(self.ask().backup)
        self.assertEqual(len(self.one.calls), 1)
        self.now = 60
        self.assertTrue(self.ask().backup)
        self.now = 120
        self.assertFalse(self.ask().backup)
        self.assertEqual([path for path, _, _ in self.one.calls],
                         ["/v1/chat/completions", "/v1/models", "/v1/models", "/v1/chat/completions"])

    def test_remote_needs_opt_in(self):
        parse = address.parse

        def classify(url):
            result = parse(url)
            return replace(result, where=address.PRIVATE) if url == self.b.url else result

        with patch.object(address, "parse", classify):
            self.one.responses.append((500, {}))
            self.two.responses.append(OK)
            with self.assertRaisesRegex(ModelError, "First"):
                self.ask()
            self.assertFalse(self.two.calls)
            self.store.settings.remote_backup["actor"] = True
            self.assertTrue(self.ask().backup)

    def test_nothing_is_sent_without_consent(self):
        asked, answers = [], {"First": False, "Second": True}

        async def consent(role, provider):
            asked.append((role, provider.name))
            return answers[provider.name]

        self.client.consent = consent
        self.two.responses.append(OK)
        self.assertTrue(self.ask().backup)
        self.assertEqual((asked, self.one.calls), ([("actor", "First"), ("actor", "Second")], []))
        answers["Second"] = False
        with self.assertRaisesRegex(ModelError, "did not allow sending to Second"):
            self.ask()
        self.assertEqual(len(self.two.calls), 1)

    def test_settings_change_during_the_question(self):
        """A yes for one address must not send anything to another one. That one gets its own question."""
        asked = []

        async def consent(role, provider):
            asked.append(provider.url)
            self.a.url = self.two.url
            return len(asked) == 1

        self.client.consent = consent
        self.store.settings.roles["actor"] = [self.preferred]
        with self.assertRaisesRegex(ModelError, "did not allow"):
            self.ask()
        self.assertEqual(asked, [self.one.url, self.two.url])
        self.assertEqual((self.one.calls, self.two.calls), ([], []))

    def test_backups_go_offline_during_the_last_check(self):
        """The first model is back after its rest, and its model list is checked when the user changes the rules."""
        parse = address.parse

        def classify(url):
            result = parse(url)
            return replace(result, where=address.PRIVATE) if url == self.b.url else result

        self.store.settings.remote_backup["actor"] = True
        self.client.cooldown[self.b.id, address.parse(self.b.url).url, "backup"] = -1
        self.one.responses.append((500, {}))
        self.two.responses.extend([LIST, OK])
        real = self.client.list_models

        async def list_models(provider, **others):
            result = await real(provider, **others)
            self.store.settings.remote_backup["actor"] = False
            return result

        self.client.list_models = list_models
        with patch.object(address, "parse", classify), self.assertRaises(ModelError):
            self.ask()
        self.assertEqual([path for path, _, _ in self.two.calls], ["/v1/models"])

    def test_a_local_model_becomes_the_first_choice(self):
        """From then on nothing may go to the internet, whatever was first when the request began."""
        parse, local = address.parse, Provider("Local", "http://127.0.0.1:9/v1")
        self.store.settings.providers.append(local)

        def classify(url):
            result = parse(url)
            return result if url == local.url else replace(result, where=address.PRIVATE)

        def build():
            self.store.settings.roles["actor"] = [Choice(local.id, "own"), self.preferred, self.backup]
            return []

        self.one.responses.append((500, {}))
        with patch.object(address, "parse", classify), self.assertRaises(ModelError):
            self.ask(build)
        self.assertEqual((self.one.calls, self.two.calls), ([], []))

    def test_a_new_order_counts_at_once(self):
        """One local model, then two on the internet. The user puts the last one first while the local one answers."""
        parse, local, third = address.parse, Provider("Local", self.one.url), Server()
        self.addCleanup(third.close)
        a, b = Provider("A", self.two.url), Provider("B", third.url)
        self.store.settings.providers = [local, a, b]
        own, first, second = (Choice(p.id, "m") for p in (local, a, b))
        self.store.settings.roles["actor"] = [own, first, second]

        def classify(url):
            result = parse(url)
            return result if url == local.url else replace(result, where=address.PRIVATE)

        def build():
            self.store.settings.roles["actor"] = [second, own, first]
            return []

        self.one.responses.append((500, {}))
        third.responses.append(OK)
        with patch.object(address, "parse", classify):
            # The local request was under way, so it is not sent. The new first choice answers.
            self.assertEqual(self.ask(build).provider, b)
        self.assertEqual((self.two.calls, len(third.calls)), ([], 1))

    def test_backup_changes_while_the_first_model_answers(self):
        def build():
            self.store.settings.roles["actor"] = [self.preferred]
            return []

        self.one.responses.append((500, {}))
        with self.assertRaises(ModelError):
            self.ask(build)
        self.assertEqual(self.two.calls, [])

    def test_connection_refused(self):
        self.one.server.disconnect()
        self.two.responses.append(OK)
        self.assertTrue(self.ask().backup)

    def test_tls_failure(self):
        self.a.url = self.one.url.replace("http:", "https:")
        # Answer the TLS handshake immediately with unencrypted HTTP.
        self.one.server.connect("request-started", lambda server, msg:
                                msg.get_socket().send(b"HTTP/1.1 400 Bad request\r\n\r\n"))
        with patch.object(models, "FIRST_TOKEN", 1):
            with self.assertRaisesRegex(ModelError, "secure") as caught:
                self.ask()
        self.assertFalse(caught.exception.retry)
        self.assertFalse(self.two.calls)

    def test_empty_role(self):
        with self.assertRaisesRegex(ModelError, "No model is set up") as caught:
            self.run_async(self.client.ask("judge", list))
        self.assertFalse(caught.exception.retry)
        self.assertFalse(self.one.calls)

    def test_list_timeout(self):
        self.one.responses.append("stall")
        with patch.object(models, "LIST_HEADERS", .1):
            with self.assertRaises(ModelError) as caught:
                self.run_async(self.client.list_models(self.a))
        self.assertTrue(caught.exception.retry)

    def test_timeout_before_headers(self):
        self.one.responses.append("stall")
        self.two.responses.append(OK)
        with patch.object(models, "FIRST_TOKEN", .15):
            self.assertTrue(self.ask().backup)

    def test_never_ending_reply(self):
        self.one.responses.append("endless")
        self.two.responses.append(OK)
        with patch.object(models, "BETWEEN", .15):
            self.assertTrue(self.ask().backup)

    def test_total_timeout_after_first_token(self):
        self.one.responses.append("endless")
        self.two.responses.append(OK)
        with patch.object(models, "OVERALL", .15):
            self.assertTrue(self.ask().backup)
        self.assertTrue(self.one.sent.is_set())

    def test_cancel_mid_stream(self):
        self.one.responses.append("endless")

        async def cancel():
            task = asyncio.create_task(self.client.ask("actor", list))
            await asyncio.wait_for(self.one.sent.wait(), 1)
            await asyncio.sleep(.03)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
            # The paused server sees EOF when the client closes its side.
            sock = self.one.socket
            closed = models.GLib.IOCondition.IN | models.GLib.IOCondition.HUP
            self.assertTrue(sock.is_closed() or sock.condition_check(closed))

        self.run_async(cancel())
        self.assertFalse(self.two.calls)
        self.one.responses.append(OK)
        self.assertFalse(self.ask().backup)

    def test_truncated_and_all_failed(self):
        self.one.responses.append(event("partial"))
        self.two.responses.append((503, {}))
        with self.assertRaisesRegex(ModelError, "First.*Second.*503") as caught:
            self.ask()
        self.assertTrue(caught.exception.retry)

    def test_limits(self):
        self.rejected(b":" + b"x" * 65536 + b"\n" + OK, "large")
        self.rejected(event("a" * 32768) + event("x") + DONE, "large")
        self.rejected((b":" + b"x" * 4096 + b"\n") * 256 + OK, "large")
        with patch.object(models, "MODELS", 10):
            self.one.responses.append(LIST)
            with self.assertRaisesRegex(ModelError, "large"):
                self.run_async(self.client.list_models(self.a))

    def test_bad_replies(self):
        for chunk in (b"data:{broken\n", b"data:[]\n", b"data:\xff\n", event({"oops": 1}),
                      b'data: {"choices":[null]}\n', b"data: " + b"[" * 1500 + b"\n"):
            self.one.responses, self.one.calls[:] = [chunk + DONE] * 3, []
            self.two.responses, self.two.calls[:] = [chunk + DONE] * 3, []
            with self.assertRaisesRegex(ModelError, "First.*Second.*could not read. It said") as caught:
                self.ask()
            self.assertFalse(caught.exception.retry)
            self.assertEqual((len(self.one.calls), len(self.two.calls)), (3, 3))
        self.two.calls.clear()
        self.rejected(event("no", "content_filter"), "refused")
        self.rejected(event(refusal="no"), "refused")
        self.rejected(event("part", "length"), "cut off")
        self.rejected({"choices": [{"message": {"content": "no", "refusal": "no"}}]}, "refused")

    def test_a_garbled_reply_is_asked_for_again(self):
        logged = []
        self.client.report = lambda role, text: logged.append(text)
        self.one.responses.extend([event(tool_calls=[{"function": {"name": "json"}}], reasoning="hm") + DONE, DONE, OK])
        reply = self.ask()
        self.assertEqual((reply.text, reply.backup, self.two.calls), ("hello", False, []))
        failed = [text for text in logged if text.startswith("failed")]
        self.assertIn("tried to call a tool", failed[0])
        self.assertIn("reply was empty", failed[1])
        # Then the backup has its turn, and the first model is not left out next time.
        self.one.responses.extend([b"data:sample-secret {\n" + DONE] * 3 + [OK])
        self.two.responses.append(OK)
        self.assertTrue(self.ask().backup)
        self.assertIn("It said: “[removed] {”", logged[-3])
        self.assertFalse(self.ask().backup)

    def test_reasoning(self):
        self.one.responses.extend([
            event(" <thi") + event("nk>private</think> yes", "stop"),
            event(reasoning="thinking") + event("yes") + DONE,
            event(reasoning_content="thinking") + event("yes") + DONE,
            {"choices": [{"message": {"content": "yes"}}],
             "usage": {"completion_tokens_details": {"reasoning_tokens": 1}}},
        ])
        for _ in range(4):
            reply = self.ask()
            self.assertTrue(reply.reasoned)
            self.assertEqual(reply.text, "yes")

    def test_transcription(self):
        self.store.settings.roles["speech"] = [self.preferred, self.backup]
        self.one.responses.append((500, {}))
        self.two.responses.append({"text": " hello "})
        self.assertEqual(self.run_async(self.client.transcribe(b"RIFF-fake")), "hello")
        path, headers, body = self.two.calls[0]
        self.assertEqual(path, "/v1/audio/transcriptions")
        self.assertIn("multipart/form-data", headers["Content-Type"])
        for field in (b'name="model"', b"backup", b'name="response_format"', b"json", b'name="file"',
                      b'filename="voice.wav"', b"RIFF-fake"):
            self.assertIn(field, body)

    def test_names_for_speech_models(self):
        self.store.settings.roles["speech"] = [self.preferred]
        self.store.settings.names = " digitec, Galaxus ,, digitec"
        self.one.responses += [{"text": "a"}, {"text": "b"}, (400, {}), {"text": "c"}, {"text": "d"}, (401, {})]
        self.run_async(self.client.transcribe(b"RIFF-fake"))
        self.assertNotIn(b"keyterms", self.one.calls[-1][2])  # only OpenRouter knows it
        with patch.object(Provider, "openrouter", True):
            self.assertEqual(self.run_async(self.client.transcribe(b"RIFF-fake")), "b")
            body = self.one.calls[-1][2]
            self.assertEqual((body.count(b'name="keyterms[]"'), b"digitec" in body, b"Galaxus" in body), (2, True, True))
            self.assertEqual(self.run_async(self.client.transcribe(b"RIFF-fake")), "c")  # this model refused the names
            self.assertEqual(self.run_async(self.client.transcribe(b"RIFF-fake")), "d")
            self.assertEqual([b"keyterms" in call[2] for call in self.one.calls], [False, True, True, False, False])
            self.client.wordless.clear()
            with self.assertRaises(ModelError):
                self.run_async(self.client.transcribe(b"RIFF-fake"))
        self.assertEqual(len(self.one.calls), 6)

    def test_who_said_what(self):
        self.store.settings.roles["speakers"] = [self.preferred]
        words = [{"word": w, "start": n, "end": n + 1, "speaker": s} for n, (w, s) in
                 enumerate((("Open", 0), ("it", 0), ("No", 1), ("Yes", 0)))]
        for reply, expected, cost in (
                ({"text": "x", "segments": [{"start": 0, "end": 4, "text": "x", "speaker": 0}], "words": words, "usage": {"cost": .02}},
                 [("0", "Open it", 0, 2), ("1", "No", 2, 3), ("0", "Yes", 3, 4)], .02),
                ({"segments": [{"start": 0, "end": 2.5, "text": " Hi ", "speaker_id": "a"}, {"start": 3, "end": 4, "text": " "}]},
                 [("a", "Hi", 0, 2.5)], 0.0),
                ({"text": " nobody knows "}, [(None, "nobody knows", 0, 0)], 0.0), ({"text": ""}, [], 0.0)):
            self.one.responses.append(reply)
            pieces, price = self.run_async(self.client.talk(b"RIFF-fake"))
            self.assertEqual([(p.speaker, p.text, p.start, p.end) for p in pieces], expected)
            self.assertEqual(price, 0.0)  # it runs on this computer
        body = self.one.calls[0][2]
        self.assertTrue(b'name="diarize"' in body and b"verbose_json" in body)
        for bad in ({"segments": 1}, {"segments": [1]}, {"words": [{"word": "a", "speaker": 1}]},
                    {"segments": [{"text": "a", "start": -1, "end": 2}]}, {"segments": [{"text": "a", "start": 0, "end": 2, "speaker": []}]}):
            self.one.responses.extend([bad] * 3)
            with self.subTest(bad=bad), self.assertRaises(ModelError):
                self.run_async(self.client.talk(b"RIFF-fake"))
        self.store.settings.roles["speakers"] = [Choice(self.a.id, "gpt-transcribe-diarize")]
        self.one.responses.append({"segments": []})
        self.run_async(self.client.talk(b"RIFF-fake"))
        self.assertIn(b"diarized_json", self.one.calls[-1][2])

    def test_router_lists_models_that_tell_people_apart(self):
        able = [{"type": "transcription", "supported_parameters": {"diarize": {"type": "boolean"}}}]
        self.one.responses.append({"data": [{"id": "able", "output_modalities": able}, {"id": "not", "output_modalities": [
            {"type": "transcription", "supported_parameters": {}}]}, {"id": "vague"}]})
        with self.router():
            found = self.run_async(self.client.list_models(self.a, speech=True, speakers=True))
        self.assertEqual([info.id for info in found], ["able"])
        self.assertTrue(self.one.calls[0][0].endswith("/audio/transcriptions/models"))

    def checks(self, *responses, role="actor"):
        self.one.responses.extend(responses)
        reports = []
        self.run_async(self.client.test(role, self.preferred, reports.append))
        return {check.label: check for check in reports}

    def test_picture_and_streaming(self):
        with patch.object(models.secrets, "choice", side_effect=lambda seq: seq[0]):
            checks = self.checks(LIST, event('{"x":180,"y":180}') + DONE)
        self.assertEqual(list(checks), ["Connection", "Key", "Model", "Understands pictures",
                                       "Streaming", "Reasoning", "Time to first token"])
        self.assertTrue(all(check.ok for check in checks.values()))
        content = json.loads(self.one.calls[1][2])["messages"][0]["content"]
        url = content[1]["image_url"]["url"]
        self.assertTrue(base64.b64decode(url.split(",")[1]).startswith(b"\x89PNG"))

    def test_inaccurate(self):
        checks = self.checks(LIST, {"choices": [{"message": {"content": '<think>x</think>{"x":0,"y":0}'}}]})
        self.assertFalse(checks["Understands pictures"].ok)
        self.assertIn("miss", checks["Understands pictures"].detail)
        self.assertIn("reasoned before", checks["Reasoning"].detail)
        self.assertFalse(checks["Streaming"].ok)

    def test_text_only(self):
        checks = self.checks({"data": [{"id": "model", "architecture": {"input_modalities": ["text"]}}]})
        self.assertFalse(checks["Understands pictures"].ok)
        self.assertEqual(len(self.one.calls), 1)

    def test_unknown_image_support(self):
        checks = self.checks(LIST, event("I cannot see images") + DONE)
        self.assertFalse(checks["Understands pictures"].ok)

    def test_reasoning_check(self):
        self.preferred.reasoning = "none"
        checks = self.checks(LIST, event(reasoning="hm") + event('{"x":1,"y":1}') + DONE)
        self.assertFalse(checks["Reasoning off"].ok)
        checks = self.checks(LIST, event('{"x":1,"y":1}') + DONE)
        self.assertTrue(checks["Reasoning off"].ok)
        checks = self.checks(LIST, (400, {"error": {"message": "Reasoning is mandatory for this model."}}))
        self.assertFalse(checks["Reasoning"].ok)
        self.assertNotIn("Understands pictures", checks)

    def test_bad_transcription_check(self):
        checks = self.checks({"text": 5}, role="speech")
        self.assertTrue(checks["Connection"].ok)
        self.assertTrue(checks["Key"].ok)
        self.assertFalse(checks["Transcription"].ok)

    def test_speech_check(self):
        checks = self.checks({"text": ""}, role="speech")
        self.assertEqual(list(checks), ["Connection", "Key", "Transcription"])
        self.assertTrue(checks["Transcription"].ok)
        self.assertIn(b"RIFF", self.one.calls[0][2])

    def test_key_check(self):
        checks = self.checks((401, {}))
        self.assertTrue(checks["Connection"].ok)
        self.assertFalse(checks["Key"].ok)
        self.assertEqual(len(checks), 2)
