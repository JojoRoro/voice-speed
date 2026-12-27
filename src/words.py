"""Words that are for the app and not for a model, when they are all that was said."""

import re

YES = ("yes", "yes please", "ok", "okay", "allow", "allow once", "ja", "ja bitte", "erlauben")
STOP, PAUSE = ("stop", "stopp"), ("pause", "wait", "warte", "moment")
NO = ("no", "no thanks", "cancel", "end", "nein", "nein danke", "abbrechen")
CLEAR = ("clear context", "clear the context", "forget everything", "vergiss alles")
# What speech models make of a cough or a hum.
NOTHING = ("", "you", "bye", "hm", "hmm", "mm", "mhm", "uh", "um", "äh", "ähm", "thank you", "thank you very much",
           "thanks for watching", "thank you for watching", "vielen dank", "untertitel der amaraorgcommunity")


# "Continue" is a short word, which speech models also write in other languages, such as "Continuó".
_ON = re.compile(r"(contin[uú]\w{0,3}|go on|carry on|keep going|resume|weiter|mach weiter|weitermachen)( please| bitte)?\b")


def goes_on(text, alone=False):
    """Whether this asks to go on with something. `alone`: and says nothing else."""
    return bool((_ON.fullmatch if alone else _ON.match)(bare(text)))


def bare(text):
    """Without punctuation and capitals."""
    return " ".join("".join(c for c in text.lower() if c.isalnum() or c.isspace()).split())
