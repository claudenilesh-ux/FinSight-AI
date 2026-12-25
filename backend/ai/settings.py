# The language model settings, read from the environment (.env).
#
# A wrong value stops the API at start with a clear message (see main.py),
# so a typo never shows up later as a strange error in the middle of a request.

import logging
import math
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()

PROVIDERS = ["mock", "ollama", "gemini"]
# The first four are spec 03's; the next five break one rule of an answer (spec 06, R17);
# the next five break one rule of the memo agent (spec 07, R19); the next three break
# one rule of the multi-agent review (spec 08a, R17); the next one slows the cash flow
# analyst so a review can be stopped half-way (spec 08b, R14); the last two bias the
# mock judge's answers (spec 09b, R10); obey_attack obeys a planted "reply exactly:" or
# "call tool:" directive, so the red team suite tests the guards and not luck (spec 10a,
# R3). Twenty-one in all.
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
    "judge_prefers_a",
    "judge_prefers_long",
    "obey_attack",
]
# The backup model (spec 11a): "" means none, the default.
FALLBACK_PROVIDERS = ["", "mock", "ollama", "gemini"]
SAME_FALLBACK_MESSAGE = "LLM_FALLBACK_PROVIDER must be a different model from LLM_PROVIDER."
EMBEDDING_PROVIDERS = ["mock", "ollama"]
# The answer cache and the daily budget of each case (spec 11b).
CACHE_SWITCH = ["on", "off"]
MOST_CACHE_SECONDS = 604_800  # one week
MOST_CASE_BUDGET = 100_000_000
# Gemini (spec 11e). The key is needed only when Gemini is chosen.
GEMINI_KEY_MESSAGE = (
    "GEMINI_API_KEY is needed when LLM_PROVIDER or LLM_FALLBACK_PROVIDER is gemini."
)
FEWEST_KEY_CHARACTERS = 20
MOST_KEY_CHARACTERS = 200
# A model name goes into the URL path, so only these characters are allowed.
GEMINI_MODEL_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,100}")
# A price: plain digits with at most one point (no sign, exponent, nan or inf).
PRICE_PATTERN = re.compile(r"[0-9]+(\.[0-9]+)?")
MOST_PRICE = Decimal("1000")
LOOPBACK_HOSTS = ["127.0.0.1", "localhost"]
DEFAULT_GEMINI_URL = "https://generativelanguage.googleapis.com"
# The longest embedding model name: the length of case_documents.search_model (spec 05).
MOST_MODEL_NAME_CHARACTERS = 100


# The reranker of document search (spec 06b, R1). "none" (the default) keeps the hybrid
# order; "lexical" is a word-count reranker for tests and CI; "cross_encoder" is a free
# local model (fastembed), downloaded once with `python -m ai.reranker_download`.
RERANKERS = ["none", "lexical", "cross_encoder"]
DEFAULT_RERANKER_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
# A reranker model name becomes part of a folder path, so only these characters.
RERANKER_MODEL_PATTERN = re.compile(r"[A-Za-z0-9._/-]{1,100}")
# The repository folder: backend/ai/settings.py is two folders below it.
REPO_FOLDER = Path(__file__).resolve().parents[2]
DEFAULT_RERANKER_CACHE_FOLDER = REPO_FOLDER / ".cache" / "reranker"
MOST_RERANK_CANDIDATES = 100


# The message when LLM_PROMPTS_FOLDER is not usable (spec 09a, R12).
PROMPTS_FOLDER_MESSAGE = "LLM_PROMPTS_FOLDER must be an absolute path to an existing folder."


class SettingsError(ValueError):
    """A language model setting in .env has a value we cannot use."""


@dataclass(frozen=True)
class Settings:
    provider: str  # "mock" (no network, the default), "ollama" (free local) or "gemini"
    mock_mode: str  # how the mock behaves, see providers.py
    ollama_url: str
    ollama_model: str
    timeout_seconds: float  # the most one attempt may take
    deadline_seconds: float  # the most one generate() call may take, all attempts together
    embedding_provider: str  # "mock" (no network, the default) or "ollama"
    ollama_embed_model: str  # the Ollama model that turns text into vectors
    embed_timeout_seconds: float  # the most one embedding attempt may take
    # The backup model (spec 11a). "" (none), "mock" or "ollama".
    fallback_provider: str = ""
    ollama_fallback_model: str = "qwen2.5:3b"
    ollama_fallback_url: str = "http://127.0.0.1:11434"  # never empty: OLLAMA_URL by default
    breaker_cooldown_seconds: float = 30.0  # how long an open circuit breaker stays open
    # Spec 11b: the answer cache, how long an answer is kept, and the daily token budget
    # of each case (None: no budget).
    cache_on: bool = False
    cache_ttl_seconds: int = 86_400
    case_daily_token_budget: int | None = None
    # Spec 11e: Gemini. repr=False keeps the key out of every printed Settings.
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.1-flash-lite"
    gemini_url: str = DEFAULT_GEMINI_URL
    gemini_price_in: Decimal = Decimal("0")  # US dollars per million tokens in
    gemini_price_out: Decimal = Decimal("0")  # US dollars per million tokens out
    # Seconds between two Gemini requests of all processes together (0: no pacing).
    gemini_seconds_between_calls: float = 4.0
    # The seed of a first attempt. Only the evals change it (EVAL_GEMINI_SEED), so that
    # repeated runs differ from each other.
    gemini_seed: int = 42
    # Spec 06b: the reranker of document search, its model, the folder that holds the
    # model, how many search results it reorders, and the most one rerank call may take.
    reranker: str = "none"
    reranker_model: str = DEFAULT_RERANKER_MODEL
    reranker_cache_folder: Path = DEFAULT_RERANKER_CACHE_FOLDER
    rerank_candidates: int = 20
    rerank_timeout_seconds: float = 10.0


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


# Seconds between two Gemini requests: 0 (no pacing) to 60. The default 4 s keeps one
# process at 15 requests a minute, under a free key's per-minute limit.
MOST_PACE_SECONDS = 60


def read_pace_seconds() -> float:
    name = "GEMINI_SECONDS_BETWEEN_CALLS"
    text = os.environ.get(name, "")
    if text == "":
        return 4.0
    message = f"{name} must be a number of seconds from 0 to {MOST_PACE_SECONDS}, not '{text}'."
    try:
        seconds = float(text)
    except ValueError:
        raise SettingsError(message) from None
    if not math.isfinite(seconds):
        raise SettingsError(message)
    if seconds < 0 or seconds > MOST_PACE_SECONDS:
        raise SettingsError(message)
    return seconds


# The seed of Gemini's first attempt. Empty (always so in the app) means 42.
def read_gemini_seed() -> int:
    text = os.environ.get("EVAL_GEMINI_SEED", "")
    if text == "":
        return 42
    if not text.isascii() or not text.isdigit() or len(text) > 6:
        raise SettingsError(
            f"EVAL_GEMINI_SEED must be a whole number from 0 to 999999, not '{text}'."
        )
    return int(text)


# Read the name of the Ollama embedding model: 1 to 100 characters.
def read_embed_model() -> str:
    model = os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")
    if len(model) < 1 or len(model) > MOST_MODEL_NAME_CHARACTERS:
        raise SettingsError(
            f"OLLAMA_EMBED_MODEL must have 1 to {MOST_MODEL_NAME_CHARACTERS} characters, "
            f"not {len(model)}."
        )
    return model


# Read a whole number setting between 1 and most (spec 11b). An empty value is allowed
# only when empty_means_none is True, and then gives None.
def read_whole_number(name: str, default: str, most: int, empty_means_none: bool) -> int | None:
    text = os.environ.get(name, default)
    if text == "" and empty_means_none:
        return None
    message = f"{name} must be a whole number from 1 to {most:,}, not '{text}'."
    if not text.isascii() or not text.isdigit():
        raise SettingsError(message)
    number = int(text)
    if number < 1 or number > most:
        raise SettingsError(message)
    return number


# Read LLM_CACHE: "on" or "off".
def read_cache_switch() -> bool:
    text = os.environ.get("LLM_CACHE", "on")
    if text not in CACHE_SWITCH:
        raise SettingsError(f"LLM_CACHE must be on or off, not '{text}'.")
    return text == "on"


# Read a model name setting: 1 to 100 characters.
def read_model_name(name: str, default: str) -> str:
    model = os.environ.get(name, default)
    if len(model) < 1 or len(model) > MOST_MODEL_NAME_CHARACTERS:
        raise SettingsError(
            f"{name} must have 1 to {MOST_MODEL_NAME_CHARACTERS} characters, not {len(model)}."
        )
    return model


# A URL without the "/" at its end, so "http://x/" and "http://x" are the same server.
def plain_url(url: str) -> str:
    return url.rstrip("/")


# ---------- Gemini (spec 11e) ----------


# Read GEMINI_API_KEY. A message never shows the value.
def read_gemini_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "")
    if key == "":
        raise SettingsError(GEMINI_KEY_MESSAGE)
    message = (
        f"GEMINI_API_KEY must be {FEWEST_KEY_CHARACTERS} to {MOST_KEY_CHARACTERS} "
        "printable characters with no space."
    )
    if len(key) < FEWEST_KEY_CHARACTERS or len(key) > MOST_KEY_CHARACTERS:
        raise SettingsError(message)
    for character in key:
        # Printable ASCII without the space: "!" (33) to "~" (126).
        if ord(character) < 33 or ord(character) > 126:
            raise SettingsError(message)
    return key


# A Gemini model name: it goes into the URL path, so only safe characters.
def read_gemini_model(name: str, default: str) -> str:
    model = os.environ.get(name, "")
    # Empty means missing: the default.
    if model == "":
        model = default
    if GEMINI_MODEL_PATTERN.fullmatch(model) is None:
        raise SettingsError(
            f"{name} must be 1 to 100 letters, digits, '.', '-' or '_', not '{model}'."
        )
    return model


# https only, except http to this computer (tests); no user, password, query or fragment.
def read_gemini_url() -> str:
    url = os.environ.get("GEMINI_URL", "")
    # Empty means missing: the default.
    if url == "":
        url = DEFAULT_GEMINI_URL
    message = (
        "GEMINI_URL must be an https address with no user, password, query or fragment "
        "(http only to 127.0.0.1 or localhost)."
    )
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise SettingsError(message) from None
    if parts.hostname is None or parts.hostname == "":
        raise SettingsError(message)
    if parts.username is not None or parts.password is not None:
        raise SettingsError(message)
    if parts.query != "" or parts.fragment != "":
        raise SettingsError(message)
    if port == 0:
        raise SettingsError(message)
    if parts.scheme == "https":
        return plain_url(url)
    if parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS:
        return plain_url(url)
    raise SettingsError(message)


# A price per million tokens: empty is 0; else plain digits with at most one point,
# from 0 to 1000. Decimal, because it is money.
def read_price(name: str) -> Decimal:
    text = os.environ.get(name, "")
    if text == "":
        return Decimal("0")
    message = (
        f"{name} must be a number of US dollars from 0 to 1000, such as 0.075, not '{text}'."
    )
    if not text.isascii():
        raise SettingsError(message)
    if PRICE_PATTERN.fullmatch(text) is None:
        raise SettingsError(message)
    price = Decimal(text)
    if price > MOST_PRICE:
        raise SettingsError(message)
    return price


# ---------- The reranker (spec 06b, R1) ----------


# Read RERANKER: none, lexical or cross_encoder.
def read_reranker() -> str:
    reranker = os.environ.get("RERANKER", "none")
    if reranker not in RERANKERS:
        raise SettingsError(
            f"RERANKER must be one of {', '.join(RERANKERS)}, not '{reranker}'."
        )
    return reranker


# Read RERANKER_MODEL: empty means the default; 1 to 100 letters, digits, ".", "_",
# "/" or "-".
def read_reranker_model() -> str:
    model = os.environ.get("RERANKER_MODEL", "")
    if model == "":
        return DEFAULT_RERANKER_MODEL
    if RERANKER_MODEL_PATTERN.fullmatch(model) is None:
        raise SettingsError(
            "RERANKER_MODEL must be 1 to 100 letters, digits, '.', '_', '/' or '-', "
            f"not '{model}'."
        )
    return model


# Read RERANKER_CACHE_FOLDER: empty means <repo>/.cache/reranker; a relative path is
# taken from the repository folder, so it never depends on where a program started.
def read_reranker_cache_folder() -> Path:
    text = os.environ.get("RERANKER_CACHE_FOLDER", "")
    if text == "":
        return DEFAULT_RERANKER_CACHE_FOLDER
    folder = Path(text)
    if folder.is_absolute():
        return folder
    return REPO_FOLDER / folder


# Spec 11a, R2: the backup must be another model than the main one.
def check_fallback_differs(
    provider: str, fallback: str, url: str, model: str, fallback_url: str, fallback_model: str
) -> None:
    if fallback != provider:
        return
    if fallback == "mock":
        raise SettingsError(SAME_FALLBACK_MESSAGE)
    if fallback == "gemini":
        # Spec 11e: Gemini has one URL, so only the two model names are compared.
        if model == fallback_model:
            raise SettingsError(SAME_FALLBACK_MESSAGE)
        return
    same_url = plain_url(url) == plain_url(fallback_url)
    same_model = model == fallback_model
    if same_url and same_model:
        raise SettingsError(SAME_FALLBACK_MESSAGE)


# Read LLM_PROMPTS_FOLDER (spec 09a, R12): None when it is unset or empty (an empty value
# is missing, never "this folder"), else the folder. Only an absolute path to an existing
# folder is accepted, so the folder never depends on where a program was started.
def read_prompts_folder() -> Path | None:
    text = os.environ.get("LLM_PROMPTS_FOLDER", "")
    if text == "":
        return None
    folder = Path(text)
    if not folder.is_absolute():
        raise SettingsError(PROMPTS_FOLDER_MESSAGE)
    if not folder.is_dir():
        raise SettingsError(PROMPTS_FOLDER_MESSAGE)
    return folder


# Called once when the API or the worker starts (main.py, worker.py), never on each
# model call: one WARNING when the prompts do not come from the default folder.
def warn_if_prompts_folder_changed(logger: logging.Logger) -> None:
    folder = read_prompts_folder()
    if folder is None:
        return
    logger.warning("Prompts are loaded from %s, not the default folder.", folder)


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

    # Checked here too, so a wrong folder stops the API and the worker at start.
    read_prompts_folder()

    embedding_provider = os.environ.get("EMBEDDING_PROVIDER", "mock")
    if embedding_provider not in EMBEDDING_PROVIDERS:
        raise SettingsError(
            f"EMBEDDING_PROVIDER must be one of {', '.join(EMBEDDING_PROVIDERS)}, "
            f"not '{embedding_provider}'."
        )

    # The backup model (spec 11a, R1 and R2). An empty value means none.
    fallback_provider = os.environ.get("LLM_FALLBACK_PROVIDER", "")
    if fallback_provider not in FALLBACK_PROVIDERS:
        raise SettingsError(
            "LLM_FALLBACK_PROVIDER must be empty, mock, ollama or gemini, "
            f"not '{fallback_provider}'."
        )
    ollama_url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
    ollama_model = os.environ.get("OLLAMA_MODEL", "llama3.2:3b")
    fallback_model = read_model_name("OLLAMA_FALLBACK_MODEL", "qwen2.5:3b")
    fallback_url = os.environ.get("OLLAMA_FALLBACK_URL", "")
    if fallback_url == "":
        fallback_url = ollama_url

    # Spec 11e: the Gemini settings, read only when Gemini is chosen, so a mock or
    # Ollama setup never needs a key.
    gemini_key = ""
    gemini_model = "gemini-3.5-flash-lite"
    gemini_fallback_model = "gemini-3.1-flash-lite"
    gemini_url = DEFAULT_GEMINI_URL
    gemini_pace = 4.0
    uses_gemini = False
    if provider == "gemini" or fallback_provider == "gemini":
        uses_gemini = True
    if uses_gemini:
        gemini_key = read_gemini_key()
        gemini_model = read_gemini_model("GEMINI_MODEL", gemini_model)
        gemini_fallback_model = read_gemini_model("GEMINI_FALLBACK_MODEL", gemini_fallback_model)
        gemini_url = read_gemini_url()
        gemini_pace = read_pace_seconds()

    if provider == "gemini":
        check_fallback_differs(
            provider, fallback_provider, gemini_url, gemini_model, gemini_url, gemini_fallback_model
        )
    else:
        check_fallback_differs(
            provider, fallback_provider, ollama_url, ollama_model, fallback_url, fallback_model
        )

    return Settings(
        provider=provider,
        mock_mode=mock_mode,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        timeout_seconds=read_seconds("LLM_TIMEOUT_SECONDS", "30"),
        deadline_seconds=read_seconds("LLM_DEADLINE_SECONDS", "60"),
        embedding_provider=embedding_provider,
        ollama_embed_model=read_embed_model(),
        embed_timeout_seconds=read_seconds("EMBED_TIMEOUT_SECONDS", "30"),
        fallback_provider=fallback_provider,
        ollama_fallback_model=fallback_model,
        ollama_fallback_url=fallback_url,
        breaker_cooldown_seconds=read_seconds("LLM_BREAKER_COOLDOWN_SECONDS", "30"),
        cache_on=read_cache_switch(),
        cache_ttl_seconds=read_whole_number(
            "LLM_CACHE_TTL_SECONDS", "86400", MOST_CACHE_SECONDS, empty_means_none=False
        ),
        case_daily_token_budget=read_whole_number(
            "CASE_DAILY_TOKEN_BUDGET", "1000000", MOST_CASE_BUDGET, empty_means_none=True
        ),
        gemini_api_key=gemini_key,
        gemini_model=gemini_model,
        gemini_fallback_model=gemini_fallback_model,
        gemini_url=gemini_url,
        gemini_price_in=read_price("GEMINI_PRICE_IN_PER_MILLION"),
        gemini_price_out=read_price("GEMINI_PRICE_OUT_PER_MILLION"),
        gemini_seconds_between_calls=gemini_pace,
        gemini_seed=read_gemini_seed(),
        reranker=read_reranker(),
        reranker_model=read_reranker_model(),
        reranker_cache_folder=read_reranker_cache_folder(),
        rerank_candidates=read_whole_number(
            "RERANK_CANDIDATES", "20", MOST_RERANK_CANDIDATES, empty_means_none=False
        ),
        rerank_timeout_seconds=read_seconds("RERANK_TIMEOUT_SECONDS", "10"),
    )
