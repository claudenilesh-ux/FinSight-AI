# The language model settings, read from the environment (.env).
#
# A wrong value stops the API at start with a clear message (see main.py),
# so a typo never shows up later as a strange error in the middle of a request.

import math
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

PROVIDERS = ["mock", "ollama"]
# The first four are spec 03's; the next five break one rule of an answer (spec 06, R17);
# the next five break one rule of the memo agent (spec 07, R19); the next three break
# one rule of the multi-agent review (spec 08a, R17); the last one slows the cash flow
# analyst so a review can be stopped half-way (spec 08b, R14). Eighteen in all.
MOCK_MODES = [
    "normal",
    "broken_json",
    "invent_number",
    "slow",
    "wrong_citation",
    "unsupported_claim",
    "obey_injection",
    "break_limits",
    "always_abstain",
    "repeat_tool",
    "bad_tool_args",
    "over_budget",
    "uncited_claim",
    "decision",
    "plant_number",
    "stubborn_writer",
    "wrong_tool",
    "slow_cash_flow",
]
EMBEDDING_PROVIDERS = ["mock", "ollama"]
# The longest embedding model name: the length of case_documents.search_model (spec 05).
MOST_MODEL_NAME_CHARACTERS = 100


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
    embedding_provider: str  # "mock" (no network, the default) or "ollama"
    ollama_embed_model: str  # the Ollama model that turns text into vectors
    embed_timeout_seconds: float  # the most one embedding attempt may take


# Read a setting that must be a number above zero.
def read_seconds(name: str, default: str) -> float:
    text = os.environ.get(name, default)
    try:
        seconds = float(text)
    except ValueError:
        raise SettingsError(f"{name} must be a number of seconds, not '{text}'.") from None
    # float() also reads "nan" and "inf", which are no use as a time limit.
    if not math.isfinite(seconds):
        raise SettingsError(f"{name} must be a finite number of seconds, not '{text}'.")
    if seconds <= 0:
        raise SettingsError(f"{name} must be above zero, not '{text}'.")
    return seconds


# Read the name of the Ollama embedding model: 1 to 100 characters.
def read_embed_model() -> str:
    model = os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")
    if len(model) < 1 or len(model) > MOST_MODEL_NAME_CHARACTERS:
        raise SettingsError(
            f"OLLAMA_EMBED_MODEL must have 1 to {MOST_MODEL_NAME_CHARACTERS} characters, "
            f"not {len(model)}."
        )
    return model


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

    embedding_provider = os.environ.get("EMBEDDING_PROVIDER", "mock")
    if embedding_provider not in EMBEDDING_PROVIDERS:
        raise SettingsError(
            f"EMBEDDING_PROVIDER must be one of {', '.join(EMBEDDING_PROVIDERS)}, "
            f"not '{embedding_provider}'."
        )

    return Settings(
        provider=provider,
        mock_mode=mock_mode,
        ollama_url=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
        ollama_model=os.environ.get("OLLAMA_MODEL", "llama3.2:3b"),
        timeout_seconds=read_seconds("LLM_TIMEOUT_SECONDS", "30"),
        deadline_seconds=read_seconds("LLM_DEADLINE_SECONDS", "60"),
        embedding_provider=embedding_provider,
        ollama_embed_model=read_embed_model(),
        embed_timeout_seconds=read_seconds("EMBED_TIMEOUT_SECONDS", "30"),
    )
