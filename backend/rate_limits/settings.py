# The rate limit settings, read from the environment (.env), spec 14a R4 and R5.
# main.py reads them once at start, so a typo stops the API with a clear message.

import ipaddress
import os
import re
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

# The three groups of requests. Each request counts in exactly one.
UPLOADS = "uploads"
AI = "ai"
GENERAL = "general"

# The .env key and the default limit (requests a minute) of each group.
LIMIT_KEYS = {
    UPLOADS: "RATE_LIMIT_UPLOADS_PER_MINUTE",
    AI: "RATE_LIMIT_AI_PER_MINUTE",
    GENERAL: "RATE_LIMIT_PER_MINUTE",
}
DEFAULT_LIMITS = {UPLOADS: "60", AI: "20", GENERAL: "300"}
HIGHEST_LIMIT = 1_000_000

PROXIES_KEY = "TRUSTED_PROXIES"
# A host name such as "web" or "proxy.example.com": letters, digits, ".", "_" and "-",
# starting with a letter. A mistyped address ("10.0.0.300") starts with a digit, so it is
# refused instead of being looked up as a name.
HOST_NAME = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,252}")


class RateLimitSettingsError(ValueError):
    """A rate limit setting in .env has a value we cannot use."""


@dataclass(frozen=True)
class TrustedProxies:
    networks: tuple  # single addresses are networks of one address
    names: tuple  # host names, looked up later (visitor.py)


# The limit of one group: a whole number, or None when the setting is empty (no limit).
def read_limit(group: str) -> int | None:
    key = LIMIT_KEYS[group]
    text = os.environ.get(key, DEFAULT_LIMITS[group])
    if text == "":
        return None
    message = f"{key} must be a whole number from 1 to {HIGHEST_LIMIT}, or empty for no limit, not '{text}'."
    # isascii: isdigit alone also accepts digits of other scripts. The length check keeps
    # int() away from very long numbers.
    if not text.isascii() or not text.isdigit() or len(text) > len(str(HIGHEST_LIMIT)):
        raise RateLimitSettingsError(message)
    limit = int(text)
    if limit < 1 or limit > HIGHEST_LIMIT:
        raise RateLimitSettingsError(message)
    return limit


# The proxies whose X-Forwarded-For header we believe. Empty means none.
def read_trusted_proxies() -> TrustedProxies:
    text = os.environ.get(PROXIES_KEY, "")
    networks = []
    names = []
    if text.strip() == "":
        return TrustedProxies((), ())
    for part in text.split(","):
        entry = part.strip()
        try:
            networks.append(ipaddress.ip_network(entry))
            continue
        except ValueError:
            pass
        if HOST_NAME.fullmatch(entry) is None:
            raise RateLimitSettingsError(
                f"{PROXIES_KEY} must be IP addresses, networks such as 10.0.0.0/8 or host names, "
                f"separated by commas, not '{entry}'."
            )
        names.append(entry)
    return TrustedProxies(tuple(networks), tuple(names))


# Read every setting once, to find a wrong value at start.
def check_rate_limit_settings() -> None:
    for group in LIMIT_KEYS:
        read_limit(group)
    read_trusted_proxies()
