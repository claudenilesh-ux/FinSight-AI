# Tests for the settings, the mock model and the Ollama provider.
# There is no Ollama here: httpx2.MockTransport answers in its place.

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx2
import pytest

from ai.prompts import build_prompt, load_prompt
from ai.providers import (
    MockProvider,
    OllamaProvider,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
    get_provider,
)
from ai.settings import SettingsError, read_settings

BACKEND = Path(__file__).parents[1]
DATA = {
    "company_name": "Al Noor Foods LLC",
    "ratio": "current_ratio",
    "question": "Can it pay its bills over the next year?",
    "value": "1.10 times",
    "limit": "At least 1.20 times",
}
PROMPT = build_prompt(load_prompt("explain_ratio"), DATA)
SCHEMA = {"type": "object"}


# ---------- Settings ----------


def test_tests_always_use_the_mock():
    # conftest.py forces these, whatever .env says.
    assert os.environ["LLM_PROVIDER"] == "mock"
    assert isinstance(get_provider(), MockProvider)
    assert get_provider().mode == "normal"


def test_default_settings(monkeypatch):
    for name in ["LLM_PROVIDER", "LLM_MOCK_MODE", "OLLAMA_URL", "OLLAMA_MODEL",
                 "LLM_TIMEOUT_SECONDS", "LLM_DEADLINE_SECONDS"]:  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    settings = read_settings()
    assert settings.provider == "mock"
    assert settings.mock_mode == "normal"
    assert settings.ollama_url == "http://127.0.0.1:11434"
    assert settings.ollama_model == "llama3.2:3b"
    assert settings.timeout_seconds == 30
    assert settings.deadline_seconds == 60


def test_ollama_is_chosen_by_setting(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "tiny:1b")
    provider = get_provider()
    assert isinstance(provider, OllamaProvider)
    assert provider.model == "tiny:1b"


@pytest.mark.parametrize(
    "name, value, message",
    [
        ("LLM_PROVIDER", "olama", "LLM_PROVIDER must be one of mock, ollama, not 'olama'"),
        ("LLM_MOCK_MODE", "fast", "LLM_MOCK_MODE must be one of"),
        ("LLM_TIMEOUT_SECONDS", "soon", "LLM_TIMEOUT_SECONDS must be a number"),
        ("LLM_DEADLINE_SECONDS", "0", "LLM_DEADLINE_SECONDS must be above zero"),
    ],
)
def test_wrong_setting_is_refused(monkeypatch, name, value, message):
    monkeypatch.setenv(name, value)
    with pytest.raises(SettingsError, match=message):
        read_settings()


# An unknown provider stops the API at start, with a clear message.
@pytest.mark.parametrize("name, value", [("LLM_PROVIDER", "olama"), ("LLM_MOCK_MODE", "fast")])
def test_api_does_not_start_with_a_wrong_setting(name, value):
    env = dict(os.environ)
    env[name] = value
    finished = subprocess.run(
        [sys.executable, "-c", "import main"],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert finished.returncode != 0
    assert f"{name} must be one of" in finished.stderr


# ---------- The mock ----------


def test_mock_writes_only_the_numbers_it_was_given():
    answer = MockProvider("normal").complete(PROMPT, SCHEMA, timeout=30)
    explanation = json.loads(answer.text)["explanation"]
    assert "1.10" in explanation and "1.20" in explanation
    assert answer.model == "mock"
    assert answer.tokens_in == len(PROMPT.split())
    assert answer.tokens_out == len(explanation.split())


def test_mock_invents_a_number_in_invent_mode():
    answer = MockProvider("invent_number").complete(PROMPT, SCHEMA, timeout=30)
    assert "9999" in json.loads(answer.text)["explanation"]


def test_mock_breaks_the_json_in_broken_mode():
    answer = MockProvider("broken_json").complete(PROMPT, SCHEMA, timeout=30)
    with pytest.raises(json.JSONDecodeError):
        json.loads(answer.text)


def test_slow_mock_times_out():
    with pytest.raises(ProviderTimeout):
        MockProvider("slow").complete(PROMPT, SCHEMA, timeout=0.01)


def test_mock_never_writes_more_than_300_words():
    long_name = "Word " * 400
    data = dict(DATA)
    data["company_name"] = long_name
    prompt = build_prompt(load_prompt("explain_ratio"), data)
    answer = MockProvider("normal").complete(prompt, SCHEMA, timeout=30)
    assert len(json.loads(answer.text)["explanation"].split()) == 300


def test_mock_keeps_what_it_received():
    mock = MockProvider()
    mock.complete(PROMPT, SCHEMA, timeout=30)
    assert mock.prompts_received == [PROMPT]


# ---------- Ollama ----------


# The mock ignores the attempt number: it invents on every attempt, so the
# withheld case stays withheld even with retries.
@pytest.mark.parametrize("attempt", [1, 2, 3])
def test_mock_invents_on_every_attempt(attempt):
    answer = MockProvider("invent_number").complete(PROMPT, SCHEMA, timeout=30, attempt=attempt)
    assert "9999" in json.loads(answer.text)["explanation"]


# A retry prompt ends with a repair note after </data>; the mock still reads the data.
def test_mock_reads_the_data_from_a_retry_prompt():
    prompt = PROMPT + "\n\nYour last answer could not be used: it contained numbers 9999."
    answer = MockProvider("normal").complete(prompt, SCHEMA, timeout=30, attempt=2)
    assert "Al Noor Foods LLC" in json.loads(answer.text)["explanation"]


def ollama_with(handler) -> OllamaProvider:
    transport = httpx2.MockTransport(handler)
    return OllamaProvider("http://ollama.test/", "llama3.2:3b", transport=transport)


def test_ollama_request_has_the_limits():
    requests = []

    def answer(request):
        requests.append(request)
        body = {
            "message": {"role": "assistant", "content": '{"explanation": "Fine."}'},
            "prompt_eval_count": 120,
            "eval_count": 7,
        }
        return httpx2.Response(200, json=body)

    result = ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "http://ollama.test/api/chat"
    sent = json.loads(request.content)
    assert sent["model"] == "llama3.2:3b"
    assert sent["stream"] is False
    assert sent["format"] == SCHEMA
    assert sent["options"] == {"temperature": 0, "seed": 42, "num_predict": 300}
    assert sent["messages"] == [{"role": "user", "content": PROMPT}]

    assert result.text == '{"explanation": "Fine."}'
    assert result.tokens_in == 120
    assert result.tokens_out == 7
    assert result.model == "llama3.2:3b"


def options_sent_for(attempt: int) -> dict:
    requests = []

    def answer(request):
        requests.append(request)
        body = {"message": {"role": "assistant", "content": '{"explanation": "Fine."}'}}
        return httpx2.Response(200, json=body)

    ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30, attempt=attempt)
    return json.loads(requests[0].content)["options"]


# Attempt 1 is fully repeatable. A retry gets a little randomness and its own fixed
# seed, so it can differ from the failed answer but is still repeatable for evals.
@pytest.mark.parametrize(
    "attempt, temperature, seed",
    [(1, 0, 42), (2, 0.3, 44), (3, 0.3, 45)],
)
def test_ollama_options_for_each_attempt(attempt, temperature, seed):
    options = options_sent_for(attempt)
    assert options == {"temperature": temperature, "seed": seed, "num_predict": 300}


def test_ollama_model_not_downloaded_is_refused():
    def answer(request):
        return httpx2.Response(404, json={"error": "model 'llama3.2:3b' not found"})

    with pytest.raises(ProviderRefused, match="404.*not found"):
        ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)


def test_ollama_server_error_is_unavailable():
    def answer(request):
        return httpx2.Response(500, text="crashed")

    with pytest.raises(ProviderUnavailable, match="500"):
        ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)


def test_ollama_not_running_is_unavailable():
    def answer(request):
        raise httpx2.ConnectError("Connection refused", request=request)

    with pytest.raises(ProviderUnavailable, match="Could not reach Ollama"):
        ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)


def test_ollama_too_slow_is_a_timeout():
    def answer(request):
        raise httpx2.ReadTimeout("too slow", request=request)

    with pytest.raises(ProviderTimeout):
        ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)


def test_ollama_answer_we_cannot_read_is_unavailable():
    def answer(request):
        return httpx2.Response(200, json={"something": "else"})

    with pytest.raises(ProviderUnavailable, match="could not read"):
        ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)
