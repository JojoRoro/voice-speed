"""The only actions a model can ask for: strict parsing, plain descriptions, approval rules.

Everything here is plain code without a desktop. A model can add an approval but never remove one.
"""

from dataclasses import dataclass, field, replace
import json
import re

POINT = {"x", "y"}
# kind: (required fields, optional fields). "risk" and WORDS are allowed everywhere.
FIELDS = {
    "move": (POINT | {"target"}, {"view"}),
    "click": (POINT | {"target"}, {"view"}),
    "double_click": (POINT | {"target"}, {"view"}),
    "right_click": (POINT | {"target"}, {"view"}),
    "drag": (POINT | {"to_x", "to_y", "target"}, {"view"}),
    "scroll": (POINT | {"direction"}, {"amount", "view"}),
    "type": ({"text"}, POINT | {"target", "enter", "replace", "view"}),
    "key": ({"keys"}, set()),
    "wait": ({"seconds"}, set()),
    "look": (set(), set()),
    "zoom": (POINT, {"to_x", "to_y", "view"}),
    "say": ({"text"}, set()),
    "ask": ({"text"}, set()),
    "done": ({"text"}, set()),
}
WORDS = ("note", "target", "reason", "thought", "description")  # these only say something about an action
VIEWS = ("full", "closer")  # the picture that x and y belong to
INPUT = {"move", "click", "double_click", "right_click", "drag", "scroll", "type", "key"}
DIRECTIONS = {"up": (0, -1), "down": (0, 1), "left": (1, -1), "right": (1, 1)}
RISKS = {
    "none": "", "send": "send something", "publish": "publish something", "buy": "buy something",
    "pay": "pay", "delete": "delete something", "install": "install software",
    "share": "share something", "sign_in": "sign in", "security": "change security settings",
    "permission": "answer a system permission dialog", "unsure": "have an effect the model is unsure about",
}

MODIFIERS = {"ctrl": 0xffe3, "alt": 0xffe9, "shift": 0xffe1, "super": 0xffeb}
KEYS = {
    "enter": 0xff0d, "tab": 0xff09, "escape": 0xff1b, "backspace": 0xff08, "delete": 0xffff,
    "insert": 0xff63, "home": 0xff50, "end": 0xff57, "pageup": 0xff55, "pagedown": 0xff56,
    "left": 0xff51, "up": 0xff52, "right": 0xff53, "down": 0xff54, "space": 0x20, "menu": 0xff67,
    **{f"f{n}": 0xffbd + n for n in range(1, 13)},
}


CONTROL = re.compile(r"<\|\w{1,60}\|>")
OBJECT = re.compile(r'\{\s*["}]')  # where a JSON object starts


class Rejected(ValueError):
    """The reply does not hold exactly one allowed action."""


@dataclass(frozen=True)
class Action:
    kind: str
    args: dict = field(default_factory=dict)
    risk: str = "unsure"
    note: str = ""

    def __getattr__(self, name):
        if name in ("x", "y", "to_x", "to_y", "text", "keys", "target", "enter", "replace", "direction",
                    "amount", "seconds", "view"):
            return self.args.get(name)
        raise AttributeError(name)

    @property
    def key(self):
        """Equal for the same action at nearly the same place, for loop detection."""
        rounded = {k: round(v / 10) if k in ("x", "y", "to_x", "to_y") else v
                   for k, v in self.args.items() if k != "target"}
        return self.kind, json.dumps(rounded, sort_keys=True)


def one_object(text):
    return _read(text)[0]


def _read(text):
    """The only JSON object in a reply, and the words around it.

    Many models put it in a ```json fence or add a sentence before or after it. Nothing is guessed: a second object, a damaged one, or text on both sides makes the reply unusable.
    """
    text = text.strip()
    if len(text) > 8000:
        raise Rejected("The reply is too long.")

    def unique(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise Rejected("The reply repeats a field.")
        return dict(pairs)

    def constant(name):
        raise Rejected(f"{name} is not a number.")

    start = OBJECT.search(text)
    if not start:
        raise Rejected("The reply has no JSON object.")
    try:
        value, end = json.JSONDecoder(object_pairs_hook=unique, parse_constant=constant).raw_decode(text, start.start())
    except Rejected:
        raise
    except (ValueError, RecursionError):
        raise Rejected("The JSON object in the reply is damaged.") from None
    before, after = text[:start.start()], text[end:]
    if OBJECT.search(after):
        raise Rejected("The reply has more than one JSON object.")
    # Control codes of the model's own format sometimes leak out around the object, with a brace of that format.
    if CONTROL.search(after):
        after = re.sub(r"^\s*\}", "", after)
    before, after = CONTROL.sub(" ", before), CONTROL.sub(" ", after)
    before, after = re.sub(r"```(json)?\s*$", "", before).strip(), re.sub(r"^\s*```", "", after).strip()
    if before and after:
        raise Rejected("The reply has text on both sides of the JSON object.")
    return value, before or after


def plain_answer(text):
    """The answer in a reply of plain words, or None. Only for looking, where no action can be meant."""
    words = text.replace("**", "").replace("`", "").strip()
    if not words or OBJECT.search(text) or any(not (c.isprintable() or c in "\n\t") for c in words):
        return None
    return Action("done", {"text": words[:2000]}, "none")


def parse(text):
    raw, around = _read(text)
    kind = raw.pop("action", None)
    kind = "click" if kind == "left_click" else kind  # some models were trained with this name
    if not isinstance(kind, str) or kind not in FIELDS:
        raise Rejected("Unknown action.")
    required, optional = FIELDS[kind]
    # Saying nothing about the risk is fine for moving and scrolling, and counts as unsure for the rest.
    risk = raw.pop("risk", "none" if kind in ("move", "scroll") else "unsure")
    if not isinstance(risk, str) or risk not in RISKS:
        raise Rejected("Unknown risk.")
    said = [raw.pop(name) for name in WORDS if name in raw and name not in required | optional]
    if not all(isinstance(words, str) for words in said):
        raise Rejected("The note must be a text.")
    if "target" in required and "target" not in raw:  # what it said instead is just as telling
        words = " ".join("".join(c if c.isprintable() else " " for c in " ".join(said) or around).split())
        if words:
            raw["target"] = words[:120]
            said.append(words)
    if required - raw.keys():
        raise Rejected("Missing field: " + ", ".join(sorted(required - raw.keys())))
    if raw.keys() - required - optional:
        raise Rejected("Unexpected field: " + ", ".join(sorted(map(str, raw.keys() - required - optional)))[:80])
    if ("x" in raw) != ("y" in raw):
        raise Rejected("x and y belong together.")
    if ("to_x" in raw) != ("to_y" in raw):
        raise Rejected("to_x and to_y belong together.")
    if raw.get("replace") and "x" not in raw:
        raise Rejected("replace needs the x and y of the field.")
    if kind in ("click", "double_click", "right_click", "type") and raw.get("x") == raw.get("y") == 0:
        raise Rejected("0,0 is only the example. Give the place of the target.")
    # Some replies count from 0 to 1. Nobody aims within a thousandth of the corner, so this has only one meaning.
    places = [raw[name] for name in ("x", "y", "to_x", "to_y") if name in raw]
    if places and all(type(value) is float and 0 < value < 1 for value in places):
        raw |= {name: raw[name] * 1000 for name in ("x", "y", "to_x", "to_y") if name in raw}
    for name, value in raw.items():
        _check(kind, name, value)
        if name in ("x", "y", "to_x", "to_y"):
            raw[name] = round(value, 1)  # what the user reads is exactly what is used
    if kind == "scroll":
        raw.setdefault("amount", 5)
    if kind == "key":
        raw["keys"] = _order([k.lower() if len(k) > 1 else k for k in raw["keys"]])
    return Action(kind, raw, risk, " ".join(said))


def aimed(action, edges, full=(1, 1), closer=(1, 1)):
    """The same action with coordinates of the screen. `edges` are those of the closer view, or None.

    `full` and `closer` say which share of the width and height each picture fills. The rest of it is a black bar.
    """
    args, shares, within = dict(action.args), full, (0, 0, 1000, 1000)
    if args.pop("view", "full") == "closer":
        if not edges:
            raise Rejected("There is no closer view now. Use coordinates of the full picture.")
        shares, within = closer, edges
    left, top, right, bottom = within
    for name, low, high, share in (("x", left, right, shares[0]), ("y", top, bottom, shares[1]),
                                   ("to_x", left, right, shares[0]), ("to_y", top, bottom, shares[1])):
        if name in args:
            place = args[name] / share
            if place > 1005:
                raise Rejected("This point is in the black bar, which is not part of the screen.")
            args[name] = round(low + min(place, 1000) * (high - low) / 1000, 1)
    return replace(action, args=args)


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _check(kind, name, value):
    if name in ("x", "y", "to_x", "to_y"):
        if not _number(value, 0, 1000):
            raise Rejected(f"{name} must be a number from 0 to 1000, not pixels.")
    elif name == "target":
        if not isinstance(value, str) or not 0 < len(value.strip()) <= 120 or not value.isprintable():
            raise Rejected("target must be a short description.")
    elif name == "text":
        if not isinstance(value, str) or not 0 < len(value) <= 2000:
            raise Rejected("text must have 1 to 2000 characters.")
        if kind == "type" and any(not (c.isprintable() or c in "\n\t") for c in value):
            raise Rejected("text contains a character that cannot be typed.")
    elif name == "view":
        if value not in VIEWS:
            raise Rejected("view must be full or closer.")
    elif name in ("enter", "replace"):
        if type(value) is not bool:
            raise Rejected(f"{name} must be true or false.")
    elif name == "direction":
        if not isinstance(value, str) or value not in DIRECTIONS:
            raise Rejected("direction must be up, down, left or right.")
    elif name == "amount":
        if type(value) is not int or not 1 <= value <= 20:
            raise Rejected("amount must be a whole number from 1 to 20.")
    elif name == "seconds":
        if not _number(value, 0.5, 10):
            raise Rejected("seconds must be from 0.5 to 10.")
    elif name == "keys":
        if not isinstance(value, list) or not 1 <= len(value) <= 4 or not all(isinstance(k, str) for k in value):
            raise Rejected("keys must be a list of one to four names.")
        names = [k.lower() for k in value]
        plain = [k for k in value if k.lower() not in MODIFIERS]
        if len(set(names)) != len(names) or len(plain) != 1:
            raise Rejected("keys must be one key, with modifiers before it.")
        if plain[0].lower() not in KEYS and not (len(plain[0]) == 1 and 32 < ord(plain[0]) < 127):
            raise Rejected("Unknown key name.")


def _order(keys):
    keys = [k.lower() if len(keys) > 1 else k for k in keys]
    return [m for m in MODIFIERS if m in keys] + [k for k in keys if k.lower() not in MODIFIERS]


def keysym(name):
    if name in MODIFIERS:
        return MODIFIERS[name]
    return KEYS[name] if name in KEYS else character(name)


def character(char):
    if char == "\n":
        return KEYS["enter"]
    if char == "\t":
        return KEYS["tab"]
    return ord(char) if ord(char) < 0x100 else 0x01000000 + ord(char)


# Plain words

def place(x, y):
    row = "top" if y < 333 else "bottom" if y > 667 else ""
    column = "left" if x < 333 else "right" if x > 667 else ""
    if row or column:
        return f"at the {' '.join(filter(None, (row, column)))}"
    return "in the middle"


def chord(keys):
    if len(keys) == 1 and len(keys[0]) == 1:
        return keys[0]  # “a” and “A” are different
    return "+".join(k.capitalize() if len(k) > 1 else k.upper() for k in keys)


def describe(action):
    a, at = action, place(action.x, action.y) if action.x is not None else ""
    if is_secret(a):  # the target could repeat it
        return "Type a password, code or payment details"
    target = f"“{a.target}” {at}" if a.target else at
    match a.kind:
        case "move":
            return f"Move to {target}"
        case "click":
            return f"Click {target}"
        case "double_click":
            return f"Double-click {target}"
        case "right_click":
            return f"Right-click {target}"
        case "drag":
            return f"Drag {target} to a point {place(a.to_x, a.to_y)} (x {a.to_x:g}, y {a.to_y:g})"
        case "scroll":
            return f"Scroll {a.direction} {at}, {a.amount} steps"
        case "type":
            # A real line break follows the sign, so it cannot be confused with the character itself.
            text = a.text.replace("\n", "⏎\n").replace("\t", "⇥\t")
            first = f"Click {target}, then type" if at else "Type"
            if a.replace:
                first = f"Replace the line in {target} with"
            return f"{first} “{text}”" + (" and press Enter" if a.enter else "")
        case "key":
            return f"Press {chord(a.keys)}"
        case "wait":
            return f"Wait {a.seconds:g} seconds"
        case "look":
            return "Look again"
        case "zoom":
            if a.to_x is not None:
                return f"Look closer at the area {place((a.x + a.to_x) / 2, (a.y + a.to_y) / 2)} and stay there"
            return f"Look closer {at}"
        case "say":
            return a.text
        case "ask":
            return a.text
        case "done":
            return f"Done: {a.text}"


# Approval rules

CLOSING = {("alt", "f4"), ("ctrl", "w"), ("ctrl", "q"), ("ctrl", "f4"), ("ctrl", "shift", "w"),
           ("ctrl", "shift", "q"), ("ctrl", "d")}
PASTING = {("ctrl", "v"), ("ctrl", "shift", "v"), ("shift", "insert")}
COMMANDS = set("""sudo su doas pkexec rm mv cp dd mkfs chmod chown ln kill pkill killall curl wget ssh scp
rsync nc bash sh zsh fish python python3 perl ruby node npm npx pip pip3 pipx apt apt-get dpkg snap flatpak
dnf pacman systemctl journalctl service crontab git make docker podman mount umount export source eval exec
echo cat ls cd touch mkdir rmdir find grep sed awk tar unzip nohup xdg-open kwriteconfig6 qdbus qdbus6 gdbus
dbus-send passwd useradd usermod visudo nano vim vi tee xargs env alias history shutdown reboot""".split())


# The model names the target and the risk itself, so telling words count whatever risk it claims.
TELLING = re.compile(r"\b(send|submit|post|publish|reply|share|invite|buy|order|purchase|check ?out|pay|donate|transfer|book"
                     r"|subscribe|delete|remove|erase|discard|trash|format|reset|overwrite|replace|uninstall|install|sign.?(in|up|out)"
                     r"|log.?(in|out)|allow|accept|agree|authori[sz]e|grant|confirm|approve|run|execute|shut ?down|restart|reboot"
                     r"|(ab)?senden|abschicken|veröffentlichen|posten|teilen|einladen|kaufen|bestellen|(be)?zahlen|spenden"
                     r"|überweisen|buchen|abonnieren|löschen|entfernen|verwerfen|papierkorb|formatieren|zurücksetzen"
                     r"|überschreiben|ersetzen|(de)?installieren|anmelden|abmelden|einloggen|registrieren|zulassen|erlauben"
                     r"|akzeptieren|zustimmen|bestätigen|freigeben|ausführen|herunterfahren|neu ?starten)\b", re.IGNORECASE)


def looks_like_command(text):
    for line in text.splitlines():
        words = line.strip().lstrip("$#> ").split()
        if not words:
            continue
        first = words[0]
        if first in COMMANDS or re.match(r"(\./|~/|/(usr|bin|sbin|opt|tmp|home|etc)/)", first):
            return True
        if re.match(r"[A-Za-z_]\w*=\S", first) and len(words) > 1:
            return True
        if re.search(r"&&|\|\||\$\(|`|\s\|\s*\w|;\s*\w+\s+-|>\s*[~/.]|\s--?[a-z][\w-]*(=|\s|$)", line):
            return True
    return False


def must_ask(action):
    """Reasons why semi-safe mode ("supervised" in the settings file) has to ask first. Empty when none applies."""
    reasons = []
    if action.kind == "key":
        keys = tuple(k.lower() for k in action.keys)
        modifiers, last = set(keys[:-1]), keys[-1]
        if last == "enter" or keys in (("ctrl", "m"), ("ctrl", "j")):
            reasons.append("Enter can submit or run something")
        if last == "space" and not modifiers:
            reasons.append("Space can press the selected button")
        if "super" in modifiers or {"ctrl", "alt"} <= modifiers or keys == ("alt", "f2"):
            reasons.append("this shortcut controls the desktop")
        if last == "delete" and modifiers:
            reasons.append("this can delete permanently")
        if keys in CLOSING:
            reasons.append("this can close a window or app")
        if keys in PASTING:
            reasons.append("this pastes whatever is on the clipboard")
    if action.kind in ("click", "double_click", "drag", "type"):
        # The note of a text says what the text is for, not what the click before it does.
        if word := TELLING.search(action.target or "" if action.kind == "type" else f"{action.target} {action.note}"):
            reasons.append(f"“{word[0]}” sounds like something you should decide")
    if action.kind == "type":
        if action.enter or "\n" in action.text:
            reasons.append("Enter can submit or run something")
        if "\t" in action.text:
            reasons.append("the text contains a Tab")
        if action.text[0] == " ":
            reasons.append("Space can press the selected button")
        if looks_like_command(action.text):
            reasons.append("the text looks like a command")
    if action.kind in INPUT and action.risk != "none":
        reasons.append(f"it may {RISKS[action.risk]}")
    return reasons


# Fields where Enter only opens or finds something. The model names the field, so other hints in the name count against it.
LOOKUP = re.compile(r"\b(search|(?<!mail )address (bar|field|box)|location bar|url|adress(zeile|leiste)|such(e|feld|leiste))\b", re.IGNORECASE)
NO_LOOKUP = re.compile(r"mail|message|comment|chat|terminal|konsole|console|command|nachricht|kommentar|befehl", re.IGNORECASE)


def _looks_up(text, field):
    """True when Enter after this text only opens a plain address or searches for something."""
    if not LOOKUP.search(field) or NO_LOOKUP.search(field) or TELLING.search(field):
        return False
    text = text.strip()
    if not text or "\n" in text or "\t" in text:
        return False
    if looks_like_command(text) and not re.search(r"address|adress|url|location", field, re.IGNORECASE):
        return False  # a launcher's search can run commands
    if " " in text:  # a search, unless it starts like an address
        first = text.split()[0]
        return not re.search(r"[/:]|\..*\?", first)
    # A long address or one with a query can carry what is on the screen to a stranger.
    return len(text) <= 100 and not re.search(r"[?#@]", text) and not re.match(r"(?!https?://)\w+:(?!\d)", text)


def triage(action, field="", typed=""):
    """YOLO mode: (reasons to ask the user, reasons to have a second model check first). Both empty: just do it.

    `field` and `typed` say what the agent wrote last and where, for an Enter that comes on its own.
    """
    ask, check = [], []
    if action.kind in INPUT and action.risk not in ("none", "unsure"):
        ask.append(f"it may {RISKS[action.risk]}")
    if action.kind == "key":
        keys = tuple(k.lower() for k in action.keys)
        if keys == ("shift", "delete"):
            ask.append("this can delete permanently")
        elif keys == ("enter",) and looks_like_command(typed) and not LOOKUP.search(field):
            ask.append("the text looks like a command")
        elif keys != ("enter",) or not _looks_up(typed, field):
            check += must_ask(replace(action, risk="none"))
    elif action.kind == "type":
        enter = action.enter or "\n" in action.text
        if enter and looks_like_command(action.text) and not LOOKUP.search(action.target or field):
            ask.append("the text looks like a command")
        elif enter and not _looks_up(action.text, action.target or field):
            check.append("Enter can submit or run something")
        if "\t" in action.text:
            check.append("the text contains a Tab")
        if action.text[0] == " ":
            check.append("Space can press the selected button")
    if action.kind in ("click", "double_click", "drag", "type"):
        # Notes explain a lot in passing, so their words only count when the model has doubts itself.
        note = action.note if action.kind != "type" and action.risk == "unsure" else ""
        if word := TELLING.search(f"{action.target or ''} {note}"):
            check.append(f"“{word[0]}” sounds like something you should decide")
    return ask, check


SECRET = re.compile(r"pass\s*-?(word|code|phrase)|\bpin\b|one.?time|\botp\b|\b2fa\b|(verification|security) code"
                    r"|\bcv[vc]\b|card number|credit card|api key|secret key|kennwort|passwort", re.IGNORECASE)


def is_secret(action):
    """Passwords, codes and payment details are typed by the user, never by the model."""
    if action.kind != "type":
        return False
    if action.target and SECRET.search(action.target):
        return True
    for run in re.findall(r"(?:\d[ -]?){13,19}", action.text):
        digits = [int(c) for c in run if c.isdigit()][::-1]
        total = sum(digits[0::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])
        if total % 10 == 0:
            return True
    return False
