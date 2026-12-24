"""Read the running Flatpak's access report. Never infer it from build defaults."""

import configparser
import os
from pathlib import Path

APP_ID = "io.github.JojoRoro.VoiceSpeed"


def permissions(text, environ, a11y_socket):
    report = configparser.ConfigParser(interpolation=None)
    report.optionxform = str
    report.read_string(text)
    context = dict(report["Context"])
    lines = [f"{key} = {value}" for key, value in context.items()]
    for section in report.sections():
        if "Policy" in section or section.startswith("USB"):
            lines.append(section)
            lines.extend(f"{key} = {value}" for key, value in report[section].items())
    proxied = all(report.getboolean("Instance", key, fallback=False)
                  for key in ("session-bus-proxy", "system-bus-proxy"))
    accessibility = a11y_socket or bool(environ.get("AT_SPI_BUS_ADDRESS"))
    ok = (report["Application"]["name"] == APP_ID and proxied
          and not accessibility and not environ.get("DISPLAY")
          and lines == ["sockets = wayland;"])
    lines.append("Bus access restricted" if proxied else "Bus restrictions unverified")
    lines.append("Accessibility bus present" if accessibility else "No accessibility bus detected")
    return ok, "\n".join(lines)


def inspect_access():
    try:
        runtime = Path(os.environ["XDG_RUNTIME_DIR"])
        a11y = (Path("/run/flatpak/at-spi-bus").exists()
                or any(runtime.glob("at-spi*")))
        return permissions(Path("/.flatpak-info").read_text(), os.environ, a11y)
    except (OSError, KeyError, ValueError, configparser.Error):
        return False, "Cannot verify Flatpak access. Sharing is disabled."
