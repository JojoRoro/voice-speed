"""How much a model reasons before it answers.

A level is an effort, or one of three others:
  "on"       reasoning without a choice of effort
  "default"  send nothing, the server decides
  "lowest"   the least this model allows, looked up before the first request
"""

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
LABELS = {"none": "Off", "minimal": "Minimal", "low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high",
          "max": "Maximum", "on": "On", "default": "Server default", "lowest": "Lowest available"}


def offered(entry):
    """The levels of one entry in OpenRouter's model list, lowest first. Empty means the model never reasons."""
    about = entry.get("reasoning")
    if not isinstance(about, dict):
        accepted = entry.get("supported_parameters")
        if isinstance(accepted, list) and "reasoning" not in accepted:
            return ()
        return unknown(False)  # a router, which passes the request on to some other model
    always = about.get("mandatory") is True
    efforts = about.get("supported_efforts", ())
    if efforts is None:
        efforts = EFFORTS
    levels = tuple(level for level in EFFORTS[1:] if isinstance(efforts, (list, tuple)) and level in efforts)
    if always:
        return levels or ("default",)
    return ("none", *(levels or ("on",)))


def unknown(openrouter):
    """What to offer for a model without a description. The first level is always safe to send."""
    return ("lowest", *EFFORTS[1:]) if openrouter else ("default", *EFFORTS)


def find(described, model):
    """OpenRouter IDs can end in a variant such as ":nitro" that its list leaves out."""
    return described.get(model) or described.get(model.partition(":")[0])


def nearest(levels, wanted):
    """The position in `levels` that comes closest to the wanted level."""
    if wanted in levels:
        return levels.index(wanted)
    if wanted == "lowest" or not levels:
        return 0
    return min(range(len(levels)), key=lambda i: abs(_rank(levels[i]) - _rank(wanted)))


def _rank(level):
    if level == "lowest":
        return 0
    return EFFORTS.index(level if level in EFFORTS else "medium")


def request(level, openrouter):
    """The part of a chat request that asks for this level."""
    if level in ("default", "lowest"):
        return {}
    if not openrouter:
        return {} if level == "on" else {"reasoning_effort": level}
    if level in ("none", "on"):
        return {"reasoning": {"enabled": level == "on"}}
    return {"reasoning": {"effort": level}}


def summary(level, openrouter):
    """A few words for the list of chosen models, or nothing when there is nothing to tell."""
    if level == "default" or not openrouter and level in ("lowest", "on"):
        return ""
    if level in ("none", "on"):
        return f"Reasoning {LABELS[level].lower()}"
    return "Lowest reasoning" if level == "lowest" else f"{LABELS[level]} reasoning"
