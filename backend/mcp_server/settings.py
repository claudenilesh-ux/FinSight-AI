# The MCP server's one setting (spec 12a, R3): the address of the FinSight API.
#
# It is read from the environment, else from backend/.env, else from the .env next to
# README.md (where the README says to put it; found by the PR review). Only this one key is read
# from the file (dotenv_values, never load_dotenv), so the database password in .env
# never enters the server's environment.

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

BACKEND_FOLDER = Path(__file__).resolve().parent.parent
# Read in this order; the first file that names the key wins.
ENV_FILES = [BACKEND_FOLDER / ".env", BACKEND_FOLDER.parent / ".env"]
DEFAULT_API_URL = "http://127.0.0.1:8000"
URL_MESSAGE = (
    "MCP settings in .env: FINSIGHT_API_URL must be an http or https address with a host "
    "and nothing after it, such as http://127.0.0.1:8000."
)


class McpSettingsError(Exception):
    """FINSIGHT_API_URL is not a usable address."""


# The value from the environment, else from the first .env that names it, else the default.
def raw_api_url() -> str:
    value = os.environ.get("FINSIGHT_API_URL")
    if value is None:
        value = value_from_env_files()
    if value is None or value == "":
        return DEFAULT_API_URL
    return value


def value_from_env_files():
    for path in ENV_FILES:
        value = dotenv_values(path).get("FINSIGHT_API_URL")
        if value is not None:
            return value
    return None


# True when the address has a scheme and a host, and nothing a request should not carry.
def is_plain_address(url: str) -> bool:
    try:
        parts = urlsplit(url)
        port = parts.port  # reading it checks that a port is a number
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if not parts.hostname:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if parts.path not in ("", "/"):
        return False
    if parts.query != "" or parts.fragment != "":
        return False
    # urlsplit drops an empty "?" or "#", so look for the marks themselves (verifier, 12a).
    if "?" in url or "#" in url:
        return False
    if port is not None and (port < 1 or port > 65535):
        return False
    return True


# The checked address without a trailing "/".
def read_api_url() -> str:
    url = raw_api_url().strip()
    if not is_plain_address(url):
        raise McpSettingsError(URL_MESSAGE)
    return url.rstrip("/")
