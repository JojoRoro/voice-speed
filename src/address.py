"""Rules for provider addresses. A key belongs to one exact scheme, host and port."""

from dataclasses import dataclass
import ipaddress
from urllib.parse import urlsplit

HERE, PRIVATE, INTERNET = "this computer", "your local network", "the internet"


@dataclass(frozen=True)
class Address:
    url: str  # base address without a trailing slash, such as https://example.org/v1
    origin: str  # scheme://host:port
    where: str  # HERE, PRIVATE or INTERNET

    @property
    def needs_warning(self):
        """Unencrypted traffic that leaves this computer."""
        return self.where == PRIVATE and self.origin.startswith("http:")


def parse(text):
    """Return a checked Address, or raise ValueError with a message for the user."""
    text = text.strip().rstrip("/")
    if any(ord(c) <= 32 or ord(c) == 127 for c in text):
        raise ValueError("The address contains a space or control character.")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ValueError("The address is not valid.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Start the address with https:// or http://.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Put the key in the key field, not in the address.")
    if parts.query or parts.fragment:
        raise ValueError("Remove everything after ? or # from the address.")
    where = _where(parts.hostname)
    if parts.scheme == "http" and where == INTERNET:
        raise ValueError("Use https:// for a server on the internet.")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = port or (443 if parts.scheme == "https" else 80)
    return Address(text, f"{parts.scheme}://{host}:{port}", where)


def _where(host):
    if host == "localhost":
        return HERE
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return PRIVATE if host.endswith(".local") else INTERNET
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback:
        return HERE
    return PRIVATE if ip.is_private or ip.is_link_local else INTERNET
