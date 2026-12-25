"""Runs inside an installed build, see check-channels.sh. Uses that build's own code to read and save the settings."""

import json
import os
import sys

sys.path.insert(0, "/app/bin")
from store import Choice, Provider, Store, Vault

path = os.path.join(os.environ["XDG_CONFIG_HOME"], "settings.json")
store = Store(path, Vault())
assert store.problem is None, store.problem
settings = store.settings
if sys.argv[1] == "first":
    provider = Provider("Home", "http://localhost:1234/v1")
    settings.providers.append(provider)
    settings.roles["actor"] = [Choice(provider.id, "seer")]
    settings.max_steps = 7
else:
    with open(path, encoding="utf-8") as file:
        before = json.load(file)
    assert (settings.providers[0].name, settings.roles["actor"][0].model, settings.max_steps) == ("Home", "seer", 7)
store.save()
if sys.argv[1] != "first":
    with open(path, encoding="utf-8") as file:
        after = json.load(file)
    lost = [name for name in before if name not in after]
    lost += [role for role in before["roles"] if role not in after["roles"]]
    assert not lost, f"This build lost {lost}"
