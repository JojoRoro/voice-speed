"""Runs inside an installed build, see check-channels.sh. Uses that build's own code to read and save the settings."""

import json
import os
import sys

sys.path.insert(0, "/app/bin")
import store as store_code
from store import Choice, Provider, Store, Vault



def kept(old, new):
    """A build may add something, such as another role, but not lose or change anything."""
    if isinstance(old, dict) and isinstance(new, dict):
        return all(name in new and kept(value, new[name]) for name, value in old.items())
    return old == new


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
    lost = [name for name in before if not kept(before[name], after.get(name))]
    assert not lost, f"This build lost or changed {lost}"
    if hasattr(store_code, "Rules") and not settings.rules:  # what v0.1.0 does not know has to come back unharmed
        settings.rules.append(store_code.Rules("Mail", "Write in German.", False, "workspace"))
        settings.roles["speakers"] = [Choice(settings.providers[0].id, "ears")]
        settings.command, settings.computer_sound = "everyone", True
        settings.only_bar = True
        store.save()
