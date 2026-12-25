"""Words that are for the app and not for a model, when they are all that was said."""

YES = ("yes", "yes please", "ok", "okay", "allow", "allow once", "ja", "ja bitte", "erlauben")
STOP, PAUSE = ("stop", "stopp"), ("pause", "wait", "warte", "moment")
CLEAR = ("clear context", "clear the context", "forget everything", "vergiss alles")
# What speech models make of a cough or a hum.
NOTHING = ("", "you", "bye", "hm", "hmm", "mm", "mhm", "uh", "um", "äh", "ähm", "thank you", "thank you very much",
           "thanks for watching", "thank you for watching", "vielen dank", "untertitel der amaraorgcommunity")


def bare(text):
    """Without punctuation and capitals."""
    return " ".join("".join(c for c in text.lower() if c.isalnum() or c.isspace()).split())
