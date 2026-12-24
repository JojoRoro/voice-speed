"""Offline import and plugin check. Run with Python inside the target runtime."""

import sys
from importlib import import_module


def main():
    print("Python", sys.version.split()[0])
    try:
        import gi
    except ImportError:
        sys.exit("Missing Python GObject bindings")
    print("PyGObject", gi.__version__)
    missing = []
    modules = {}
    for name, version in (
        ("Gio", "2.0"), ("Gtk", "4.0"), ("Adw", "1"),
        ("Gst", "1.0"), ("GstApp", "1.0"), ("GstVideo", "1.0"),
        ("Soup", "3.0"), ("Secret", "1"),
    ):
        try:
            gi.require_version(name, version)
            modules[name] = import_module("gi.repository." + name)
            print(f"Found {name} {version}")
        except (ImportError, ValueError, OSError) as error:
            print(error)
            missing.append(name)

    if "Gst" in modules:
        gst = modules["Gst"]
        gst.init(None)
        print(gst.version_string())
        for name in ("pipewiresrc", "videoconvert", "appsink"):
            if gst.ElementFactory.find(name) is None:
                missing.append(name)
            else:
                print("Found", name)
    if missing:
        sys.exit("Missing runtime requirements: " + ", ".join(missing))


if __name__ == "__main__":
    main()
