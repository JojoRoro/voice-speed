import asyncio
import json
import os
import tempfile
import unittest

import address
from address import HERE, INTERNET, PRIVATE
from store import Choice, Provider, Rules, Store, Vault


class MemoryVault(Vault):
    """Acts like secret storage, or refuses like a missing one."""

    def __init__(self, works=True):
        super().__init__()
        self.works, self.disk = works, {}

    async def _secret(self, what, provider, origin, key=None):
        if not self.works:
            raise TimeoutError
        if what == "store":
            self.disk[provider, origin] = key
        elif what == "clear":
            del self.disk[provider, origin]
        return self.disk.get((provider, origin))


class AddressTests(unittest.TestCase):
    def test_places(self):
        for url, origin, where in (
            ("https://openrouter.ai/api/v1/", "https://openrouter.ai:443", INTERNET),
            ("http://localhost:1234/v1", "http://localhost:1234", HERE), ("http://127.0.0.1", "http://127.0.0.1:80", HERE),
            ("http://[::1]:8080", "http://[::1]:8080", HERE), ("http://192.168.1.5:1234", "http://192.168.1.5:1234", PRIVATE),
            ("http://nas.local/v1", "http://nas.local:80", PRIVATE), ("https://EXAMPLE.org", "https://example.org:443", INTERNET),
        ):
            with self.subTest(url=url):
                parsed = address.parse(url)
                self.assertEqual((parsed.origin, parsed.where), (origin, where))
                self.assertEqual(parsed.needs_warning, url.startswith("http:") and where == PRIVATE)

    def test_refused(self):
        for url in ("", "example.org", "ftp://example.org", "http://example.org", "http://8.8.8.8", "https://u:p@example.org",
                    "https://example.org?key=1", "https://example.org#a", "https://exa mple.org", "https://a\nb", "https://",
                    "http://localhost.example.org", "http://127.0.0.1.example.org", "https://example.org:99999"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                address.parse(url)


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = os.path.join(folder, "new", "settings.json")
        self.vault = MemoryVault()
        self.store = Store(self.path, self.vault)
        self.loop = asyncio.SelectorEventLoop()
        self.addCleanup(self.loop.close)

    def run_(self, coroutine):
        return self.loop.run_until_complete(coroutine)

    def test_defaults_are_careful(self):
        settings = self.store.settings
        self.assertEqual((settings.mode, settings.whole_screen, any(settings.remote_backup.values())), ("supervised", False, False))

    def test_round_trip_without_the_key(self):
        provider = Provider("Home", "http://localhost:1234/v1")
        self.store.settings.providers.append(provider)
        self.store.settings.roles["actor"] = [Choice(provider.id, "seer", "minimal")]
        self.run_(self.store.set_key(provider, " sk-example "))
        self.store.save()
        with open(self.path, encoding="utf-8") as file:
            self.assertNotIn("sk-example", file.read())
        again = Store(self.path, self.vault)
        self.assertIsNone(again.problem)
        self.assertEqual(again.settings, self.store.settings)
        self.assertEqual(self.run_(again.key(again.settings.providers[0])), "sk-example")

    def test_damaged_files(self):
        self.store.save()
        with open(self.path, encoding="utf-8") as file:
            good = json.load(file)
        for text in ("", "[]", "{", json.dumps({**good, "mode": 1}), json.dumps({**good, "voices": None}), json.dumps({**good, "whole_screen": 1}),
                     json.dumps({**good, "max_steps": "9"}), json.dumps({**good, "max_usd": True}),
                     json.dumps({**good, "roles": []}), json.dumps({**good, "providers": [{"name": "a", "url": "x", "id": "1"}]}),
                     *(json.dumps({**good, "providers": [{"name": "a", "url": "https://example.org", "id": "1"}], "roles": {
                         **good["roles"], "actor": [{"provider": "1", "model": "a", "reasoning": level}]}})
                       for level in (None, [], True))):
            with self.subTest(text=text[:60]):
                with open(self.path, "w", encoding="utf-8") as file:
                    file.write(text)
                store = Store(self.path, self.vault)
                self.assertTrue(store.problem)
                self.assertEqual(store.settings.mode, "supervised")

    def test_files_from_a_newer_version(self):
        """Both release channels use the same file, so going back must neither fail nor lose anything."""
        provider = Provider("Home", "http://localhost:1234/v1")
        self.store.settings.providers.append(provider)
        self.store.settings.roles["actor"] = [Choice(provider.id, "seer")]
        self.store.save()
        with open(self.path, encoding="utf-8") as file:
            newer = json.load(file)
        choice = {"provider": provider.id, "model": "ear", "reasoning": "lowest"}
        newer |= {"mode": "telepathy", "voices": "whisper", "glide": 99999, "hats": [{"name": "a", "on": True}]}
        newer["roles"] |= {"future": [choice], "judge": [{**choice, "reasoning": "extreme", "more": 1}],
                           "planner": [{**choice, "provider": "gone"}]}
        newer["remote_backup"]["future"] = True
        newer["providers"][0]["more"] = 1
        with open(self.path, "w", encoding="utf-8") as file:
            json.dump(newer, file)
        store = Store(self.path, self.vault)
        self.assertIsNone(store.problem)
        settings = store.settings
        self.assertEqual((settings.mode, settings.voices, settings.glide), ("supervised", "near", 5000))
        self.assertEqual(settings.roles, {"actor": [Choice(provider.id, "seer")], "judge": [Choice(provider.id, "ear")],
                                          "planner": [], "speech": [], "listener": [], "speakers": []})
        settings.max_steps = 9
        store.save()
        with open(self.path, encoding="utf-8") as file:
            saved = json.load(file)
        self.assertEqual((saved["max_steps"], saved["hats"]), (9, newer["hats"]))
        self.assertEqual((saved["roles"]["future"], saved["remote_backup"]["future"]), ([choice], True))
        store.save()  # again, because saving must not use anything up
        self.assertEqual(Store(self.path, self.vault).settings, settings)

    def test_older_versions_keep_their_own_speed(self):
        """Their defaults are slower. Only what the user chose there counts here too."""
        self.store.save()
        for old, new in (((900, 40), (4000, 10)), ((900, 25), (4000, 25)), ((600, 40), (600, 10))):
            before = {"pointer_speed": old[0], "typing_delay": old[1]}
            with open(self.path, "w", encoding="utf-8") as file:
                json.dump(before, file)
            store = Store(self.path, self.vault)
            self.assertEqual((store.settings.glide, store.settings.letter_delay), new)
            store.settings.glide = 900
            store.save()
            with open(self.path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual({name: saved[name] for name in before}, before)
            self.assertEqual(Store(self.path, self.vault).settings.glide, 900)

    def test_instructions(self):
        settings = self.store.settings
        settings.rules = [Rules("House", "Use Firefox"), Rules("Room", "Be quick", where="workspace"), Rules("Off", "Never", False),
                          Rules("Empty", " ")]
        self.store.save()
        again = Store(self.path, self.vault).settings
        self.assertEqual(again, settings)
        self.assertEqual(again.instructions("screen"), "House:\nUse Firefox")
        self.assertEqual(again.instructions("workspace"), "House:\nUse Firefox\n\nRoom:\nBe quick")

    def test_files_from_an_older_version(self):
        self.store.save()
        with open(self.path, encoding="utf-8") as file:
            old = json.load(file)
        del old["voices"], old["roles"]["speech"], old["remote_backup"]["speech"]
        with open(self.path, "w", encoding="utf-8") as file:
            json.dump(old, file)
        store = Store(self.path, self.vault)
        self.assertIsNone(store.problem)
        self.assertEqual(store.settings, self.store.settings)

    def test_files_from_before_the_reasoning_levels(self):
        provider = Provider("Home", "http://localhost:1234/v1")
        self.store.settings.providers.append(provider)
        self.store.settings.max_steps = 7
        self.store.save()
        with open(self.path, encoding="utf-8") as file:
            old = json.load(file)
        old["roles"]["actor"] = [{"provider": provider.id, "model": "a", "thinking": False},
                                 {"provider": provider.id, "model": "b", "thinking": True}]
        with open(self.path, "w", encoding="utf-8") as file:
            json.dump(old, file)
        store = Store(self.path, self.vault)
        self.assertIsNone(store.problem)
        self.assertEqual(store.settings.max_steps, 7)
        self.assertEqual(store.settings.roles["actor"], [Choice(provider.id, "a", "lowest"), Choice(provider.id, "b", "default")])
        store.save()
        self.assertEqual(Store(self.path, self.vault).settings, store.settings)

    def test_a_new_address_loses_the_key(self):
        provider = Provider("A", "https://example.org/v1")
        self.store.settings.providers.append(provider)
        self.run_(self.store.set_key(provider, "k"))
        self.run_(self.store.change_provider(provider, "B", "https://example.org/v2"))
        self.assertEqual(self.run_(self.store.key(provider)), "k")
        self.run_(self.store.change_provider(provider, "B", "https://example.org:444/v2"))
        self.assertIsNone(self.run_(self.store.key(provider)))
        self.assertEqual(self.vault.disk, {})

    def test_remove_provider(self):
        provider = Provider("A", "https://example.org")
        self.store.settings.providers.append(provider)
        self.store.settings.roles["judge"] = [Choice(provider.id, "m")]
        self.run_(self.store.set_key(provider, "k"))
        self.run_(self.store.remove_provider(provider))
        self.assertEqual((self.vault.disk, self.store.settings.providers, self.store.settings.roles["judge"]), ({}, [], []))

    def test_without_secret_storage(self):
        vault = MemoryVault(works=False)
        store, provider = Store(self.path, vault), Provider("A", "https://example.org")
        self.assertIsNone(self.run_(store.key(provider)))
        self.run_(store.set_key(provider, "k"))
        self.assertEqual((vault.saved, self.run_(store.key(provider))), (False, "k"))


if __name__ == "__main__":
    unittest.main()
