"""Settings on disk and keys in the desktop's secret storage. Keys never touch the file."""

import asyncio
from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path
import secrets
from urllib.parse import urlsplit

import address
import reasoning

ROLES = ("actor", "planner", "judge", "speech", "listener", "speakers")
VOICE_ROLES = ("speech", "speakers")  # these receive sound
MODES = ("yolo", "supervised", "step", "look")
# Which voices count while the microphone is left on: how many dB quieter than the user they may be.
VOICES = {"all": None, "near": 12, "nearest": 9}
LIMITS = {"glide": (200, 5000), "letter_delay": (1, 300), "max_steps": (1, 500),
          "max_minutes": (1, 240), "max_usd": (0.01, 100.0), "max_talk_usd": (0.01, 100.0)}
WHERE = ("always", "workspace")  # where a set of instructions counts
COMMAND = ("chosen", "everyone")  # who may give tasks in a conference
HELP = ("asked", "useful")  # when the conference assistant does something


@dataclass
class Provider:
    name: str
    url: str
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    @property
    def address(self):
        return address.parse(self.url)

    @property
    def openrouter(self):
        return urlsplit(self.url).hostname == "openrouter.ai"


@dataclass
class Choice:
    provider: str  # Provider.id
    model: str
    reasoning: str = "lowest"  # one of reasoning.LABELS


@dataclass
class Rules:
    """A set of instructions that the user wrote and can turn on and off."""
    name: str
    text: str
    on: bool = True
    where: str = "always"


@dataclass
class Settings:
    providers: list = field(default_factory=list)
    # Per role: the preferred model first, then backups in order.
    roles: dict = field(default_factory=lambda: {role: [] for role in ROLES})
    remote_backup: dict = field(default_factory=lambda: {role: False for role in ROLES})
    mode: str = "supervised"  # called semi-safe in the app
    whole_screen: bool = False
    glide: int = 4000  # speed of the pointer in logical pixels per second
    letter_delay: int = 10  # milliseconds per character
    max_steps: int = 40
    max_minutes: int = 10
    max_usd: float = 0.5
    voices: str = "near"
    names: str = ""  # words that the speech model should know, with commas between them
    rules: list = field(default_factory=list)
    command: str = "chosen"
    help: str = "asked"
    called: str = "Computer"  # what people in a conference call the assistant
    computer_sound: bool = False  # a conference also hears what this computer plays, for calls
    max_talk_usd: float = 2.0  # for listening to one conference, without the tasks
    only_bar: bool = False  # the small bar takes the place of the window even with the workspace
    # "origin kind" pairs the user has been told about, kind is screenshots, text or voice.
    disclosed: list = field(default_factory=list)
    # What only a newer version knows. It is kept, so that switching between releases loses nothing.
    later: dict = field(default_factory=dict)

    def known_words(self):
        """What to tell speech models. OpenRouter takes up to 100 characters each, and models often up to 100 words."""
        words = (" ".join(word.split()) for word in self.names.replace("\n", ",").split(","))
        return [word for word in dict.fromkeys(words) if word and len(word) <= 100][:100]

    def instructions(self, scope):
        """What the user wants the models to know with this scope."""
        return "\n\n".join(f"{r.name}:\n{r.text}" for r in self.rules
                           if r.on and r.text.strip() and (r.where == "always" or r.where == scope))


def _only_known(kind, raw):
    return kind(**{f.name: raw[f.name] for f in fields(kind) if f.name in raw})


def _one_of(value, known, default):
    """A choice that only a newer version offers becomes the careful default."""
    if type(value) is not str:
        raise ValueError("not a choice")
    return value if value in known else default


def _choice(raw):
    if "thinking" in raw:  # saved before there were levels
        raw = {**raw, "reasoning": "default" if raw["thinking"] else "lowest"}
    choice = _only_known(Choice, raw)
    choice.reasoning = _one_of(choice.reasoning, reasoning.LABELS, "lowest")
    return choice


def load(text):
    """Read settings that this version, an older or a newer one has saved.

    Both release channels share one file, so nothing here may fail only because another version wrote it. New versions
    must add names at the top level or new roles, because older ones keep those. Damaged files raise.
    """
    raw = json.loads(text)
    names = {f.name for f in fields(Settings)} - {"later"}
    later = {name: raw.pop(name) for name in set(raw) - names}
    for name in ("roles", "remote_backup"):
        given = raw.get(name, {})
        if other := {role: value for role, value in given.items() if role not in ROLES}:
            later[name] = other
        raw[name] = {**getattr(Settings(), name), **{role: given[role] for role in ROLES if role in given}}
    # Versions before 2026-12-26 have slower defaults under other names. They keep them, and what the user chose counts here.
    for name, old, slow in (("glide", "pointer_speed", 900), ("letter_delay", "typing_delay", 40)):
        if name not in raw and later.get(old, slow) != slow:
            raw[name] = later[old]
    result = Settings(**raw, later=later)
    result.providers = [_only_known(Provider, p) for p in result.providers]
    for provider in result.providers:
        address.parse(provider.url)
    known = {p.id for p in result.providers}
    # Another version may have removed a provider without knowing all the roles that used it.
    result.roles = {role: [_choice(c) for c in choices if c["provider"] in known]
                    for role, choices in result.roles.items()}
    result.mode = _one_of(result.mode, MODES, "supervised")
    result.voices = _one_of(result.voices, VOICES, "near")
    result.command = _one_of(result.command, COMMAND, "chosen")
    result.help = _one_of(result.help, HELP, "asked")
    result.rules = [_only_known(Rules, r) for r in result.rules]
    for rules in result.rules:
        rules.where = _one_of(rules.where, WHERE, "workspace")
    if any(type(value) is not bool for value in (result.whole_screen, result.computer_sound, result.only_bar,
                                                *(r.on for r in result.rules))):
        raise ValueError("bad control settings")
    if any(type(value) is not str for value in (result.called, result.names, *(t for r in result.rules for t in (r.name, r.text)))):
        raise ValueError("bad text")
    for name, (low, high) in LIMITS.items():
        if type(getattr(result, name)) not in (int, float):
            raise ValueError(f"{name} is not a number")
        setattr(result, name, min(max(getattr(result, name), low), high))
    return result


def dump(settings):
    raw = asdict(settings)
    later = raw.pop("later")
    for name in ("roles", "remote_backup"):
        raw[name] |= later.pop(name, {})
    return json.dumps({**later, **raw}, indent=1)


class Store:
    """One instance per app. Call save() after changing `settings`."""

    def __init__(self, path, vault):
        self.path = Path(path)
        self.vault = vault
        self.problem = None
        try:
            self.settings = load(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.settings = Settings()
        except (OSError, ValueError, TypeError, AttributeError):
            self.settings = Settings()
            self.problem = "Saved settings could not be read. Defaults are in use."

    def save(self):
        text = dump(self.settings)
        load(text)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".new")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, self.path)

    def provider(self, provider_id):
        return next(p for p in self.settings.providers if p.id == provider_id)

    async def key(self, provider):
        return await self.vault.get(provider.id, provider.address.origin)

    async def set_key(self, provider, key):
        """Store a key, or remove it when key is empty."""
        await self.vault.set(provider.id, provider.address.origin, key.strip())

    async def change_provider(self, provider, name, url):
        """Apply an edit. A different origin loses its key."""
        new = address.parse(url)
        if new.origin != provider.address.origin:
            await self.set_key(provider, "")
        provider.name, provider.url = name, new.url
        self.save()

    async def remove_provider(self, provider):
        await self.set_key(provider, "")
        self.settings.providers.remove(provider)
        for role, choices in self.settings.roles.items():
            self.settings.roles[role] = [c for c in choices if c.provider != provider.id]
        self.save()


class Vault:
    """Secret storage through libsecret. Falls back to memory until the app closes."""

    def __init__(self):
        self.memory = {}  # (provider, origin) -> key, for this run
        self.saved = True  # False once secret storage has refused a key

    async def get(self, provider, origin):
        if (provider, origin) in self.memory:
            return self.memory[provider, origin]
        try:
            key = await self._secret("lookup", provider, origin)
        except _storage_errors():
            return None
        if key:
            self.memory[provider, origin] = key
        return key

    async def set(self, provider, origin, key):
        known = (provider, origin) in self.memory
        self.memory.pop((provider, origin), None)
        if key:
            self.memory[provider, origin] = key
        try:
            if key:
                await self._secret("store", provider, origin, key)
            elif known or await self._secret("lookup", provider, origin):
                await self._secret("clear", provider, origin)
            self.saved = True
        except _storage_errors():
            self.saved = not key

    async def _secret(self, what, provider, origin, key=None):
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import Secret
        schema = Secret.Schema.new("io.github.JojoRoro.VoiceSpeed.Key", Secret.SchemaFlags.NONE, {
            "provider": Secret.SchemaAttributeType.STRING, "origin": Secret.SchemaAttributeType.STRING})
        attributes = {"provider": provider, "origin": origin}
        future = asyncio.get_running_loop().create_future()
        finish = getattr(Secret, f"password_{what}_finish")

        def done(_source, result):
            if future.done():
                return
            try:
                future.set_result(finish(result))
            except Exception as error:  # delivered to the waiting caller
                future.set_exception(error)

        if what == "store":
            Secret.password_store(schema, attributes, None, "Voice Speed key", key, None, done)
        else:
            getattr(Secret, f"password_{what}")(schema, attributes, None, done)
        # The desktop may show its own dialog to unlock or create a wallet.
        return await asyncio.wait_for(future, 120)


def _storage_errors():
    from gi.repository import GLib
    return GLib.Error, TimeoutError, ImportError, ValueError
