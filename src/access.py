"""Read the running Flatpak's access report. Never infer it from build defaults."""

import configparser
import os
from pathlib import Path

APP_ID = "io.github.JojoRoro.VoiceSpeed"
ALLOWED = {"shared": {"network"}, "sockets": {"wayland", "pulseaudio"}}
WORDS = {"shared": "Shared with the system", "sockets": "Can use"}


def permissions(text, environ, a11y_socket):
    report = configparser.ConfigParser(interpolation=None)
    report.optionxform = str
    report.read_string(text)
    context = {key: {v for v in value.split(";") if v} for key, value in report["Context"].items()}
    lines = [f"{WORDS.get(key, key)}: {', '.join(sorted(values))}" for key, values in context.items()]
    extra = [s for s in report.sections() if "Policy" in s or s.startswith("USB")]
    lines += [f"{section}: {dict(report[section])}" for section in extra]
    proxied = all(report.getboolean("Instance", key, fallback=False)
                  for key in ("session-bus-proxy", "system-bus-proxy"))
    accessibility = a11y_socket or bool(environ.get("AT_SPI_BUS_ADDRESS"))
    ok = (report["Application"]["name"] == APP_ID and context == ALLOWED and proxied and not extra
          and not accessibility and not environ.get("DISPLAY"))
    lines.append("Access to other apps is restricted" if proxied else "Restrictions could not be verified")
    lines.append("Accessibility access is on. Start the app with start.sh to turn it off." if accessibility
                 else "No accessibility access")
    return ok, "\n".join(lines)


def inspect_access():
    try:
        runtime = Path(os.environ["XDG_RUNTIME_DIR"])
        a11y = Path("/run/flatpak/at-spi-bus").exists() or any(runtime.glob("at-spi*"))
        return permissions(Path("/.flatpak-info").read_text(), os.environ, a11y)
    except (OSError, KeyError, ValueError, configparser.Error):
        return False, "This app’s access could not be verified. Sharing is disabled."
