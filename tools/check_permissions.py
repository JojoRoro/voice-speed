"""Reject permission drift before building and again before exporting the Flatpak."""

import argparse
import configparser
import json
from pathlib import Path


FINISH_ARGS = ["--share=network", "--socket=wayland", "--socket=pulseaudio"]
CONTEXT = {"shared": {"network"}, "sockets": {"wayland", "pulseaudio"}}


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def check_manifest(text):
    manifest = json.loads(text, object_pairs_hook=unique_keys)
    if not isinstance(manifest, dict) or manifest.get("finish-args") != FINISH_ARGS:
        raise ValueError("finish-args must be exactly: " + " ".join(FINISH_ARGS))
    if "metadata" in manifest:
        raise ValueError("custom base metadata is not allowed")


def check_metadata(text):
    # Flatpak writes one key per line. Avoid interpreting indented keys as
    # continuations of a previous value, which could hide a permission.
    if any(line and line[0].isspace() for line in text.splitlines()):
        raise ValueError("indented metadata line")
    metadata = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    metadata.optionxform = str
    metadata.read_string(text)
    if metadata.defaults() or not metadata.has_section("Application"):
        raise ValueError("expected Flatpak application metadata without defaults")
    for section in metadata.sections():
        if section not in {"Application", "Context", "Build"} and not section.startswith("Extension "):
            raise ValueError(f"unexpected metadata section [{section}]")
    context = dict(metadata["Context"]) if metadata.has_section("Context") else {}
    if {key: set(value.strip(";").split(";")) for key, value in context.items()} != CONTEXT:
        raise ValueError("expected only network, Wayland and sound in [Context]")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("metadata", type=Path, nargs="?")
    args = parser.parse_args()
    try:
        check_manifest(args.manifest.read_text(encoding="utf-8"))
        if args.metadata:
            check_metadata(args.metadata.read_text(encoding="utf-8"))
    except (OSError, ValueError, configparser.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
