# The language model settings, read from the environment (.env).
#
# A wrong value stops the API at start with a clear message (see main.py),
# so a typo never shows up later as a strange error in the middle of a request.

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

PROVIDERS = ["mock", "ollama"]
MOCK_MODES = ["normal", "broken_json", "invent_number", "slow"]


class SettingsError(ValueError):
    """A language model setting in .env has a value we cannot use."""


@dataclass(frozen=True)
class Settings:
    provider: str  # "mock" (no network, the default) or "ollama" (free local model)
    mock_mode: str  # how the mock behaves, see providers.py
    ollama_url: str
    ollama_model: str
    timeout_seconds: float  # the most one attempt may take
    deadline_seconds: float  # the most one generate() call may take, all attempts together


# Read a setting that must be a number above zero.
def read_seconds(name: str, default: str) -> float:
    text = os.environ.get(name, default)
    try:
        seconds = float(text)
    except ValueError:
        raise SettingsError(f"{name} must be a number of seconds, not '{text}'.") from None
    if seconds <= 0:
        raise SettingsError(f"{name} must be above zero, not '{text}'.")
    return seconds


# Read every setting and check it. Raises SettingsError with a clear message.
def read_settings() -> Settings:
    provider = os.environ.get("LLM_PROVIDER", "mock")
    if provider not in PROVIDERS:
        raise SettingsError(
            f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}, not '{provider}'."
        )

    mock_mode = os.environ.get("LLM_MOCK_MODE", "normal")
    if mock_mode not in MOCK_MODES:
        raise SettingsError(
            f"LLM_MOCK_MODE must be one of {', '.join(MOCK_MODES)}, not '{mock_mode}'."
        )

    return Settings(
        provider=provider,
        mock_mode=mock_mode,
        ollama_url=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
        ollama_model=os.environ.get("OLLAMA_MODEL", "llama3.2:3b"),
        timeout_seconds=read_seconds("LLM_TIMEOUT_SECONDS", "30"),
        deadline_seconds=read_seconds("LLM_DEADLINE_SECONDS", "60"),
    )
