# Spec 11e, R1: the Gemini settings and the price of a call. These tests need no
# database and no network.

from decimal import Decimal

import pytest

from ai.pricing import cost_of, cost_words
from ai.settings import SettingsError, read_settings

# A made-up key of the right shape. It is not a real key.
TEST_KEY = "test-key-0123456789abcdefABCDEF"


# Choose Gemini with a good key; each test then changes one value.
@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    monkeypatch.setenv("GEMINI_API_KEY", TEST_KEY)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")
    monkeypatch.setenv("GEMINI_URL", "https://generativelanguage.googleapis.com")
    monkeypatch.setenv("GEMINI_PRICE_IN_PER_MILLION", "")
    monkeypatch.setenv("GEMINI_PRICE_OUT_PER_MILLION", "")
    return monkeypatch


# Read the settings and expect a refusal; the message must never hold the key.
def refused(text_in_message: str) -> str:
    with pytest.raises(SettingsError) as caught:
        read_settings()
    message = str(caught.value)
    assert text_in_message in message
    assert TEST_KEY not in message
    return message


def test_gemini_is_read_with_its_defaults(gemini):
    gemini.delenv("GEMINI_MODEL")
    gemini.delenv("GEMINI_FALLBACK_MODEL")
    gemini.delenv("GEMINI_URL")
    settings = read_settings()
    assert settings.provider == "gemini"
    assert settings.gemini_api_key == TEST_KEY
    assert settings.gemini_model == "gemini-3.5-flash-lite"
    assert settings.gemini_fallback_model == "gemini-3.1-flash-lite"
    assert settings.gemini_url == "https://generativelanguage.googleapis.com"
    assert settings.gemini_price_in == Decimal("0")
    assert settings.gemini_price_out == Decimal("0")


def test_the_key_is_in_no_printed_settings(gemini):
    settings = read_settings()
    assert TEST_KEY not in repr(settings)
    assert TEST_KEY not in str(settings)


def test_a_missing_key_is_refused(gemini):
    gemini.setenv("GEMINI_API_KEY", "")
    refused("GEMINI_API_KEY is needed when LLM_PROVIDER or LLM_FALLBACK_PROVIDER is gemini.")


def test_a_missing_key_is_refused_for_a_gemini_backup(gemini):
    gemini.setenv("LLM_PROVIDER", "mock")
    gemini.setenv("LLM_FALLBACK_PROVIDER", "gemini")
    gemini.setenv("GEMINI_API_KEY", "")
    refused("GEMINI_API_KEY is needed")


def test_a_key_is_not_needed_when_gemini_is_not_chosen(gemini):
    gemini.setenv("LLM_PROVIDER", "mock")
    gemini.setenv("GEMINI_API_KEY", "")
    settings = read_settings()
    assert settings.gemini_api_key == ""


def test_a_key_is_not_checked_when_gemini_is_not_chosen(gemini):
    gemini.setenv("LLM_PROVIDER", "mock")
    gemini.setenv("GEMINI_API_KEY", "short")
    settings = read_settings()
    assert settings.gemini_api_key == ""


@pytest.mark.parametrize(
    "bad_key",
    [
        "short-key",  # too short
        "x" * 201,  # too long
        "test-key 0123456789abcdef",  # a space
        "test-key-0123456789abcdé",  # not ASCII
        "test-key-0123456789abcd\t",  # a tab
    ],
)
def test_a_bad_key_is_refused_without_showing_it(gemini, bad_key):
    gemini.setenv("GEMINI_API_KEY", bad_key)
    message = refused("GEMINI_API_KEY must be 20 to 200 printable characters")
    assert bad_key not in message


@pytest.mark.parametrize("bad_model", ["gemini/flash", "gemini?x=1", "gemini flash", "a" * 101])
def test_a_bad_model_name_is_refused(gemini, bad_model):
    gemini.setenv("GEMINI_MODEL", bad_model)
    refused("GEMINI_MODEL must be 1 to 100 letters")


# Empty means missing (as for every setting): the defaults are used.
def test_empty_model_and_url_mean_the_defaults(gemini):
    gemini.setenv("GEMINI_MODEL", "")
    gemini.setenv("GEMINI_FALLBACK_MODEL", "")
    gemini.setenv("GEMINI_URL", "")
    settings = read_settings()
    assert settings.gemini_model == "gemini-3.5-flash-lite"
    assert settings.gemini_fallback_model == "gemini-3.1-flash-lite"
    assert settings.gemini_url == "https://generativelanguage.googleapis.com"


def test_a_bad_backup_model_name_is_refused(gemini):
    gemini.setenv("GEMINI_FALLBACK_MODEL", "x/y")
    refused("GEMINI_FALLBACK_MODEL must be 1 to 100 letters")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://generativelanguage.googleapis.com",  # http to another computer
        "https://generativelanguage.googleapis.com/?key=x",  # a query
        "https://generativelanguage.googleapis.com/#x",  # a fragment
        "https://user:pass@generativelanguage.googleapis.com",  # a user and password
        "ftp://generativelanguage.googleapis.com",  # another scheme
        "https://",  # no host
        "https://example.com:99999",  # a port that cannot be
        "https://example.com:0",
    ],
)
def test_a_bad_url_is_refused(gemini, bad_url):
    gemini.setenv("GEMINI_URL", bad_url)
    refused("GEMINI_URL must be an https address")


@pytest.mark.parametrize("good_url", ["http://127.0.0.1:8123", "http://localhost:8123/"])
def test_http_to_this_computer_is_allowed(gemini, good_url):
    gemini.setenv("GEMINI_URL", good_url)
    settings = read_settings()
    assert settings.gemini_url == good_url.rstrip("/")


@pytest.mark.parametrize(
    "bad_price", ["-1", "1001", "１", "nan", "inf", "Infinity", "1e3", "+1", "0.", ".5", "1,5"]
)
def test_a_bad_price_is_refused(gemini, bad_price):
    gemini.setenv("GEMINI_PRICE_IN_PER_MILLION", bad_price)
    refused("GEMINI_PRICE_IN_PER_MILLION must be a number of US dollars from 0 to 1000")


def test_a_bad_output_price_is_refused(gemini):
    gemini.setenv("GEMINI_PRICE_OUT_PER_MILLION", "nan")
    refused("GEMINI_PRICE_OUT_PER_MILLION must be a number of US dollars")


def test_prices_are_read_as_decimal(gemini):
    gemini.setenv("GEMINI_PRICE_IN_PER_MILLION", "0.075")
    gemini.setenv("GEMINI_PRICE_OUT_PER_MILLION", "1000")
    settings = read_settings()
    assert settings.gemini_price_in == Decimal("0.075")
    assert settings.gemini_price_out == Decimal("1000")


def test_a_gemini_backup_with_the_same_model_is_refused(gemini):
    gemini.setenv("LLM_FALLBACK_PROVIDER", "gemini")
    gemini.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")
    refused("LLM_FALLBACK_PROVIDER must be a different model from LLM_PROVIDER.")


def test_a_gemini_backup_with_another_model_is_allowed(gemini):
    gemini.setenv("LLM_FALLBACK_PROVIDER", "gemini")
    settings = read_settings()
    assert settings.fallback_provider == "gemini"


def test_an_ollama_main_with_a_gemini_backup_is_allowed(gemini):
    gemini.setenv("LLM_PROVIDER", "ollama")
    gemini.setenv("LLM_FALLBACK_PROVIDER", "gemini")
    settings = read_settings()
    assert settings.provider == "ollama"
    assert settings.fallback_provider == "gemini"


# ---------- cost of a call ----------


def test_local_models_cost_nothing(gemini):
    gemini.setenv("GEMINI_PRICE_IN_PER_MILLION", "5")
    assert cost_of("mock", 1000, 1000) == Decimal("0")
    assert cost_of("ollama", 1000, 1000) == Decimal("0")


def test_gemini_costs_nothing_by_default(gemini):
    assert cost_of("gemini", 1_000_000, 1_000_000) == Decimal("0")


def test_gemini_cost_follows_the_prices(gemini):
    gemini.setenv("GEMINI_PRICE_IN_PER_MILLION", "0.10")
    gemini.setenv("GEMINI_PRICE_OUT_PER_MILLION", "0.40")
    # 2,000 tokens in at $0.10 a million and 500 out at $0.40 a million.
    assert cost_of("gemini", 2000, 500) == Decimal("0.0004")


def test_cost_words():
    assert cost_words(Decimal("0")) == "0"
    assert cost_words(Decimal("0.0004")) == "0.000400"
