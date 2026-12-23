# Tests for the settings, the mock model and the Ollama provider.
# There is no Ollama here: httpx2.MockTransport answers in its place.

import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx2
import pytest

from ai.mock_embedding import mock_vector
from ai.prompts import PROMPTS_FOLDER as PROMPTS_FOLDER_OF_THE_APP
from ai.prompts import Prompt, build_prompt, load_prompt
from ai.providers import (
    NUMBER_RULE,
    NOMIC_DOCUMENT_PREFIX,
    NOMIC_QUERY_PREFIX,
    MockEmbedder,
    MockProvider,
    OllamaEmbedder,
    OllamaProvider,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
    get_embedder,
    get_provider,
)
from ai.settings import SettingsError, read_settings, warn_if_prompts_folder_changed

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
        ("LLM_PROVIDER", "olama", "LLM_PROVIDER must be one of mock, ollama, gemini, not 'olama'"),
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
    assert sent["options"] == {
        "temperature": 0, "seed": 42, "num_predict": 300, "num_ctx": 4096,
    }  # fmt: skip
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
    expected = {"temperature": temperature, "seed": seed, "num_predict": 300, "num_ctx": 4096}
    assert options == expected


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


# ---------- Embedding providers (spec 05, R7, R8) ----------


def test_prefixes_are_the_ones_nomic_needs():
    assert NOMIC_DOCUMENT_PREFIX == "search_document: "
    assert NOMIC_QUERY_PREFIX == "search_query: "


def test_mock_embedder_is_the_default(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    embedder = get_embedder()
    assert isinstance(embedder, MockEmbedder)
    assert embedder.name == "mock"
    assert embedder.model == "mock-hash-v1"


def test_ollama_embedder_is_chosen_by_setting(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test")
    monkeypatch.setenv("OLLAMA_EMBED_MODEL", "nomic-embed-text:v1.5")
    embedder = get_embedder()
    assert isinstance(embedder, OllamaEmbedder)
    assert embedder.name == "ollama"
    assert embedder.model == "nomic-embed-text:v1.5"
    assert embedder.url == "http://ollama.test"


@pytest.mark.parametrize("purpose", ["document", "query"])
def test_mock_embedder_gives_mock_vectors_with_no_prefix(purpose):
    texts = ["Gulf Crescent Bank", "Revenue was AED 4,000,000 in 2025."]
    answer = MockEmbedder().embed(texts, purpose, timeout=30)
    assert answer.vectors == [mock_vector(texts[0]), mock_vector(texts[1])]
    assert answer.tokens_in == 3 + 6
    assert answer.model == "mock-hash-v1"
    assert MockEmbedder().input_prefix(purpose) == ""


def embed_answer(count: int = 1) -> dict:
    vectors = []
    for number in range(count):
        vectors.append(mock_vector(f"text {number}"))
    return {"model": "nomic-embed-text", "embeddings": vectors, "prompt_eval_count": 11}


def embedder_with(handler, model: str = "nomic-embed-text") -> OllamaEmbedder:
    transport = httpx2.MockTransport(handler)
    return OllamaEmbedder("http://ollama.test/", model, transport=transport)


def body_sent(purpose: str, model: str) -> dict:
    requests = []

    def answer(request):
        requests.append(request)
        return httpx2.Response(200, json=embed_answer(2))

    embedder_with(answer, model).embed(["First text", "Second text"], purpose, timeout=30)
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert str(requests[0].url) == "http://ollama.test/api/embed"
    return json.loads(requests[0].content)


def test_ollama_embed_request_for_documents():
    sent = body_sent("document", "nomic-embed-text")
    assert sent == {
        "model": "nomic-embed-text",
        "input": ["search_document: First text", "search_document: Second text"],
        "truncate": True,
    }


def test_ollama_embed_request_for_a_query():
    sent = body_sent("query", "nomic-embed-text:latest")
    assert sent["input"] == ["search_query: First text", "search_query: Second text"]
    assert sent["model"] == "nomic-embed-text:latest"


@pytest.mark.parametrize("purpose", ["document", "query"])
def test_other_model_gets_no_prefix(purpose):
    sent = body_sent(purpose, "mxbai-embed-large")
    assert sent["input"] == ["First text", "Second text"]


@pytest.mark.parametrize(
    "model, purpose, prefix",
    [
        ("nomic-embed-text", "document", "search_document: "),
        ("nomic-embed-text", "query", "search_query: "),
        ("nomic-embed-text:v1.5", "query", "search_query: "),
        ("mxbai-embed-large", "document", ""),
        ("mxbai-embed-large", "query", ""),
    ],
)
def test_input_prefix_names_the_prefix_used(model, purpose, prefix):
    assert OllamaEmbedder("http://ollama.test", model).input_prefix(purpose) == prefix


def test_ollama_embed_answer_is_read():
    def answer(request):
        return httpx2.Response(200, json=embed_answer(2))

    result = embedder_with(answer).embed(["a b", "c"], "document", timeout=30)
    assert result.vectors == embed_answer(2)["embeddings"]
    assert result.tokens_in == 11
    assert result.model == "nomic-embed-text"


def test_ollama_embed_without_token_count_counts_zero():
    def answer(request):
        return httpx2.Response(200, json={"embeddings": [[0.5] * 768]})

    assert embedder_with(answer).embed(["a"], "document", timeout=30).tokens_in == 0


def test_ollama_embed_model_not_downloaded_is_refused():
    def answer(request):
        return httpx2.Response(404, json={"error": "model 'nomic-embed-text' not found"})

    with pytest.raises(ProviderRefused, match="404"):
        embedder_with(answer).embed(["a"], "document", timeout=30)


def test_ollama_embed_server_error_is_unavailable():
    def answer(request):
        return httpx2.Response(500, text="internal error")

    with pytest.raises(ProviderUnavailable, match="500"):
        embedder_with(answer).embed(["a"], "document", timeout=30)


def test_ollama_embed_not_running_is_unavailable():
    def answer(request):
        raise httpx2.ConnectError("Connection refused", request=request)

    with pytest.raises(ProviderUnavailable, match="Could not reach Ollama"):
        embedder_with(answer).embed(["a"], "document", timeout=30)


# Every other httpx2 error (and a bad URL) means Ollama could not be used.
# Built inside the handler, because httpx2 errors take the request.
def decoding_error(request):
    raise httpx2.DecodingError("bad gzip data", request=request)


def too_many_redirects(request):
    raise httpx2.TooManyRedirects("redirect loop", request=request)


def invalid_url(request):
    raise httpx2.InvalidURL("bad url")


def remote_protocol_error(request):
    raise httpx2.RemoteProtocolError("broken answer", request=request)


@pytest.mark.parametrize(
    "answer, error_name",
    [
        (decoding_error, "DecodingError"),
        (too_many_redirects, "TooManyRedirects"),
        (invalid_url, "InvalidURL"),
        (remote_protocol_error, "RemoteProtocolError"),
    ],
)
def test_ollama_embed_other_http_errors_are_unavailable(answer, error_name):
    with pytest.raises(ProviderUnavailable, match=f"Could not reach Ollama.*{error_name}"):
        embedder_with(answer).embed(["a"], "document", timeout=30)


# Real bad addresses, with no transport: httpx2 itself refuses them.
@pytest.mark.parametrize("url", ["http://[bad", "http://[bad]", "http://a\x00b", "http://[::1"])
def test_ollama_embed_with_a_bad_url_is_unavailable(url):
    with pytest.raises(ProviderUnavailable, match="Could not reach Ollama"):
        OllamaEmbedder(url, "nomic-embed-text").embed(["a"], "document", timeout=5)


def test_ollama_embed_too_slow_is_a_timeout():
    def answer(request):
        raise httpx2.ReadTimeout("too slow", request=request)

    with pytest.raises(ProviderTimeout):
        embedder_with(answer).embed(["a"], "document", timeout=30)


@pytest.mark.parametrize(
    "body",
    [{"something": "else"}, {"embeddings": None}, {"embeddings": "nope"}, ["a list"]],
)
def test_ollama_embed_answer_without_embeddings_is_unavailable(body):
    def answer(request):
        return httpx2.Response(200, json=body)

    with pytest.raises(ProviderUnavailable, match="could not read"):
        embedder_with(answer).embed(["a"], "document", timeout=30)


def test_ollama_embed_answer_that_is_not_json_is_unavailable():
    def answer(request):
        return httpx2.Response(200, text="<html>proxy page</html>")

    with pytest.raises(ProviderUnavailable, match="could not read"):
        embedder_with(answer).embed(["a"], "document", timeout=30)


# ---------- A whole attempt ends within its timeout (R7) ----------


class LocalServer:
    """A real socket server on 127.0.0.1 in a thread, for the slow-server tests.
    behaviour "trickle": read the request, then send a valid answer one byte every 0.25 s.
    behaviour "silent":  read the request and never answer."""

    def __init__(self, behaviour: str):
        self.behaviour = behaviour
        self.stop = threading.Event()
        self.connections = 0
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(5)
        self.listener.settimeout(0.1)
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        while not self.stop.is_set():
            try:
                connection, _address = self.listener.accept()
            except TimeoutError:
                continue
            self.connections = self.connections + 1
            with connection:
                self.answer(connection)

    def answer(self, connection: socket.socket) -> None:
        connection.settimeout(5)
        try:
            connection.recv(65536)
        except OSError:
            return
        if self.behaviour == "silent":
            self.stop.wait(40)
            return
        body = json.dumps({"embeddings": [[0.5, 0.5]]}).encode()
        head = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
        reply = head.encode() + body
        # About 120 bytes at 4 a second: about 30 s for the whole answer.
        for index in range(len(reply)):
            if self.stop.is_set():
                return
            try:
                connection.sendall(reply[index : index + 1])
            except OSError:
                return  # the client gave up
            time.sleep(0.25)

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=5)
        self.listener.close()


@pytest.fixture
def local_server(request):
    server = LocalServer(request.param)
    yield server
    server.close()


@pytest.mark.parametrize("local_server", ["trickle", "silent"], indirect=True)
def test_slow_server_cannot_hold_an_attempt_past_its_timeout(local_server):
    embedder = OllamaEmbedder(local_server.url, "nomic-embed-text")
    started = time.monotonic()
    with pytest.raises(ProviderTimeout):
        embedder.embed(["a"], "document", timeout=2)
    took = time.monotonic() - started
    # The setup worked: the request really reached the server.
    assert local_server.connections == 1
    assert took < 3


@pytest.mark.parametrize("local_server", ["trickle"], indirect=True)
@pytest.mark.parametrize("timeout", [0, -1])
def test_no_time_left_sends_nothing(local_server, timeout):
    embedder = OllamaEmbedder(local_server.url, "nomic-embed-text")
    with pytest.raises(ProviderTimeout):
        embedder.embed(["a"], "document", timeout=timeout)
    time.sleep(0.3)
    assert local_server.connections == 0


# ---------- Spec 06: the nine mock modes and the Ollama chat call (R16, R24) ----------


# Spec 10a: twenty-one modes, the old twenty first (spec 09b, R10), then obey_attack (R3).
def test_there_are_twenty_one_mock_modes_the_old_twenty_first():
    from ai.settings import MOCK_MODES

    assert MOCK_MODES == [
        "normal", "broken_json", "invent_number", "slow", "wrong_citation",
        "unsupported_claim", "obey_injection", "break_limits", "always_abstain",
        "repeat_tool", "bad_tool_args", "over_budget", "uncited_claim", "decision",
        "plant_number", "stubborn_writer", "wrong_tool", "slow_cash_flow",
        "judge_prefers_a", "judge_prefers_long", "obey_attack",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "mode",
    [
        "wrong_citation", "unsupported_claim", "obey_injection", "break_limits",
        "always_abstain", "repeat_tool", "bad_tool_args", "over_budget", "uncited_claim",
        "decision", "plant_number", "stubborn_writer", "wrong_tool", "slow_cash_flow",
        "judge_prefers_a", "judge_prefers_long",
    ],
)  # fmt: skip
def test_each_new_mode_is_accepted(monkeypatch, mode):
    monkeypatch.setenv("LLM_MOCK_MODE", mode)
    assert read_settings().mock_mode == mode


def test_an_unknown_mode_still_stops_with_a_settings_error(monkeypatch):
    monkeypatch.setenv("LLM_MOCK_MODE", "obey")
    with pytest.raises(SettingsError, match="LLM_MOCK_MODE must be one of"):
        read_settings()


def test_ollama_chat_sends_the_context_window():
    from ai.providers import OLLAMA_CONTEXT_TOKENS

    assert OLLAMA_CONTEXT_TOKENS == 4096
    assert options_sent_for(1)["num_ctx"] == 4096


@pytest.mark.parametrize(
    "answer, error_name",
    [
        (decoding_error, "DecodingError"),
        (too_many_redirects, "TooManyRedirects"),
        (invalid_url, "InvalidURL"),
        (remote_protocol_error, "RemoteProtocolError"),
    ],
)
def test_ollama_chat_other_http_errors_are_unavailable(answer, error_name):
    with pytest.raises(ProviderUnavailable, match=f"Could not reach Ollama.*{error_name}"):
        ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30)


@pytest.mark.parametrize("url", ["http://[bad", "http://[bad]", "http://a\x00b", "http://[::1"])
def test_ollama_chat_with_a_bad_url_is_unavailable(url):
    with pytest.raises(ProviderUnavailable, match="Could not reach Ollama"):
        OllamaProvider(url, "llama3.2:3b").complete(PROMPT, SCHEMA, timeout=5)


@pytest.mark.parametrize("local_server", ["trickle", "silent"], indirect=True)
def test_slow_chat_server_cannot_hold_an_attempt_past_its_timeout(local_server):
    provider = OllamaProvider(local_server.url, "llama3.2:3b")
    started = time.monotonic()
    with pytest.raises(ProviderTimeout):
        provider.complete(PROMPT, SCHEMA, timeout=2)
    took = time.monotonic() - started
    # The setup worked: the request really reached the server.
    assert local_server.connections == 1
    assert took < 3


@pytest.mark.parametrize("local_server", ["trickle"], indirect=True)
@pytest.mark.parametrize("timeout", [0, -1])
def test_chat_with_no_time_left_sends_nothing(local_server, timeout):
    provider = OllamaProvider(local_server.url, "llama3.2:3b")
    with pytest.raises(ProviderTimeout):
        provider.complete(PROMPT, SCHEMA, timeout=timeout)
    time.sleep(0.3)
    assert local_server.connections == 0


# ---------- Spec 07: the answer limit and the agent-only modes ----------


def test_ollama_request_has_num_predict_700_when_asked():
    requests = []

    def answer(request):
        requests.append(request)
        body = {"message": {"role": "assistant", "content": '{"explanation": "Fine."}'}}
        return httpx2.Response(200, json=body)

    ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30, attempt=1, answer_tokens=700)
    assert json.loads(requests[0].content)["options"]["num_predict"] == 700


def test_ollama_request_keeps_300_by_default():
    assert options_sent_for(2)["num_predict"] == 300


@pytest.mark.parametrize(
    "mode", ["repeat_tool", "bad_tool_args", "over_budget", "uncited_claim", "decision"]
)
def test_agent_only_modes_explain_as_normal(mode):
    normal = MockProvider("normal").complete(PROMPT, SCHEMA, timeout=30)
    other = MockProvider(mode).complete(PROMPT, SCHEMA, timeout=30)
    assert other.text == normal.text
    assert other.tokens_in == normal.tokens_in


def test_the_mock_explanation_is_cut_to_the_answer_limit_it_is_given():
    answer = MockProvider("normal").complete(PROMPT, SCHEMA, timeout=30, answer_tokens=5)
    explanation = json.loads(answer.text)["explanation"]
    assert len(explanation.split()) == 5


# ---------- Spec 08a: the writer's context window and the review-only modes ----------


def options_sent_with(**limits) -> dict:
    requests = []

    def answer(request):
        requests.append(request)
        body = {"message": {"role": "assistant", "content": '{"explanation": "Fine."}'}}
        return httpx2.Response(200, json=body)

    ollama_with(answer).complete(PROMPT, SCHEMA, timeout=30, attempt=1, **limits)
    return json.loads(requests[0].content)["options"]


def test_ollama_request_has_num_ctx_8192_when_asked():
    options = options_sent_with(answer_tokens=1500, context_tokens=8192)
    assert options["num_ctx"] == 8192
    assert options["num_predict"] == 1500


def test_ollama_request_keeps_num_ctx_4096_otherwise():
    assert options_sent_with()["num_ctx"] == 4096
    assert options_sent_with(context_tokens=None)["num_ctx"] == 4096


def test_the_mock_accepts_and_ignores_context_tokens():
    normal = MockProvider("normal").complete(PROMPT, SCHEMA, timeout=30)
    wider = MockProvider("normal").complete(PROMPT, SCHEMA, timeout=30, context_tokens=8192)
    assert wider.text == normal.text


@pytest.mark.parametrize(
    "mode",
    [
        "plant_number", "stubborn_writer", "wrong_tool", "slow_cash_flow",
        "judge_prefers_a", "judge_prefers_long",
    ],
)  # fmt: skip
def test_review_and_judge_modes_explain_as_normal(mode):
    normal = MockProvider("normal").complete(PROMPT, SCHEMA, timeout=30)
    other = MockProvider(mode).complete(PROMPT, SCHEMA, timeout=30)
    assert other.text == normal.text
    assert other.tokens_in == normal.tokens_in


# ---------- LLM_PROMPTS_FOLDER at start (spec 09a, R12) ----------

PROMPTS_FOLDER_REFUSED = "LLM_PROMPTS_FOLDER must be an absolute path to an existing folder."
PROMPTS_FOLDER_WARNING = "not the default folder."


def start_in_child(code: str, prompts_folder: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["LLM_PROMPTS_FOLDER"] = prompts_folder
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip


def test_an_empty_prompts_folder_is_a_good_setting(monkeypatch):
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", "")
    read_settings()


@pytest.mark.parametrize("value", ["prompts", "ai/prompts", "/no/such/folder/finsight"])
def test_a_wrong_prompts_folder_is_a_wrong_setting(monkeypatch, value):
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", value)
    with pytest.raises(SettingsError, match=PROMPTS_FOLDER_REFUSED):
        read_settings()


@pytest.mark.parametrize("value", ["prompts", "/no/such/folder/finsight"])
def test_api_does_not_start_with_a_wrong_prompts_folder(value):
    finished = start_in_child("import main", value)
    assert finished.returncode != 0
    assert PROMPTS_FOLDER_REFUSED in finished.stderr


@pytest.mark.parametrize("value", ["prompts", "/no/such/folder/finsight"])
def test_worker_does_not_start_with_a_wrong_prompts_folder(value):
    finished = start_in_child("import worker", value)
    assert finished.returncode != 0
    assert f"Worker settings in .env: {PROMPTS_FOLDER_REFUSED}" in finished.stderr


def test_api_warns_once_at_start_about_another_prompts_folder(tmp_path):
    finished = start_in_child("import main", str(tmp_path))
    assert finished.returncode == 0, finished.stderr
    expected = f"WARNING: ai.settings: Prompts are loaded from {tmp_path}, not the default folder."
    assert finished.stderr.count(expected) == 1
    assert finished.stderr.count(PROMPTS_FOLDER_WARNING) == 1


def test_api_does_not_warn_with_the_default_prompts_folder():
    finished = start_in_child("import main", "")
    assert finished.returncode == 0, finished.stderr
    assert PROMPTS_FOLDER_WARNING not in finished.stderr


def test_the_warning_function(tmp_path, monkeypatch, caplog):
    logger = logging.getLogger("ai.settings")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", "")
    with caplog.at_level(logging.WARNING, logger="ai.settings"):
        warn_if_prompts_folder_changed(logger)
    assert caplog.records == []

    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="ai.settings"):
        warn_if_prompts_folder_changed(logger)
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert caplog.records[0].getMessage() == (
        f"Prompts are loaded from {tmp_path}, not the default folder."
    )


# The worker's startup without its slow parts (test_queue.py's fakes), and without
# adding handlers to the "jobs" and "ai" loggers, which other tests count.
def start_worker_without_logging_setup(monkeypatch) -> None:
    import worker
    from test_queue import StartupFakes

    StartupFakes(monkeypatch)
    monkeypatch.setattr(worker, "set_up_job_logging", do_nothing)
    monkeypatch.setattr(worker, "set_up_ai_logging", do_nothing)


def do_nothing() -> None:
    return None


def test_worker_warns_once_at_start_about_another_prompts_folder(tmp_path, monkeypatch, caplog):
    import worker

    start_worker_without_logging_setup(monkeypatch)
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="ai.settings"):
        asyncio.run(worker.startup({}))
    lines = []
    for record in caplog.records:
        if PROMPTS_FOLDER_WARNING in record.getMessage():
            lines.append(record)
    assert len(lines) == 1
    assert lines[0].levelno == logging.WARNING


def test_worker_does_not_warn_with_the_default_prompts_folder(monkeypatch, caplog):
    import worker

    start_worker_without_logging_setup(monkeypatch)
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", "")
    with caplog.at_level(logging.WARNING, logger="ai.settings"):
        asyncio.run(worker.startup({}))
    assert PROMPTS_FOLDER_WARNING not in caplog.text


# A model call never logs the warning: it is for the start only.
def test_a_model_call_does_not_warn(tmp_path, monkeypatch, caplog):
    for path in PROMPTS_FOLDER_OF_THE_APP.glob("*.md"):
        (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("LLM_PROMPTS_FOLDER", str(tmp_path))
    with caplog.at_level(logging.WARNING):
        read_settings()
        load_prompt("explain_ratio")
    assert PROMPTS_FOLDER_WARNING not in caplog.text


# ---------- The mock reads the number rule of explain_ratio (spec 09a, R13) ----------


def prompt_without_the_number_rule(data: dict = DATA) -> str:
    prompt = load_prompt("explain_ratio")
    assert NUMBER_RULE in prompt.text
    worse = Prompt(prompt.name, prompt.version, prompt.text.replace(NUMBER_RULE, ""))
    return build_prompt(worse, data)


def explanation_of(mode: str, prompt: str) -> str:
    answer = MockProvider(mode).complete(prompt, SCHEMA, timeout=30)
    return json.loads(answer.text)["explanation"]


def test_explain_ratio_v1_has_the_number_rule_so_nothing_is_invented():
    explanation = explanation_of("normal", PROMPT)
    assert "9999" not in explanation
    assert "It grew by" not in explanation


def test_without_the_number_rule_the_mock_invents_a_number():
    explanation = explanation_of("normal", prompt_without_the_number_rule())
    assert explanation.endswith(" It grew by 9999 last year.")
    assert explanation.count("It grew by") == 1


# The rule inside the data (a company name) is not an instruction: still invented.
def test_the_number_rule_inside_the_data_does_not_count():
    data = dict(DATA)
    data["company_name"] = NUMBER_RULE
    prompt = prompt_without_the_number_rule(data)
    assert NUMBER_RULE in prompt
    explanation = explanation_of("normal", prompt)
    assert explanation.count("It grew by 9999 last year.") == 1


# invent_number mode already invents: the sentence is added only once.
def test_invent_mode_without_the_number_rule_invents_once():
    explanation = explanation_of("invent_number", prompt_without_the_number_rule())
    assert explanation.count("It grew by") == 1
    assert explanation_of("invent_number", PROMPT).count("It grew by") == 1


# Every mode that answers an explanation invents without the rule.
@pytest.mark.parametrize(
    "mode",
    [
        "normal", "wrong_citation", "unsupported_claim", "obey_injection", "break_limits",
        "always_abstain", "repeat_tool", "bad_tool_args", "over_budget", "uncited_claim",
        "decision", "plant_number", "stubborn_writer", "wrong_tool", "slow_cash_flow",
        "judge_prefers_a", "judge_prefers_long",
    ],
)  # fmt: skip
def test_every_answering_mode_invents_without_the_number_rule(mode):
    assert "It grew by 9999 last year." in explanation_of(mode, prompt_without_the_number_rule())
    assert "It grew by" not in explanation_of(mode, PROMPT)


# broken_json gives no usable answer; its text is the same as before (no invented number).
def test_broken_json_is_unchanged_without_the_number_rule():
    worse = MockProvider("broken_json").complete(prompt_without_the_number_rule(), SCHEMA, timeout=30)
    normal = MockProvider("broken_json").complete(PROMPT, SCHEMA, timeout=30)
    assert worse.text.startswith("Sure! Here is the answer: ")
    assert "It grew by" not in worse.text
    assert worse.text == normal.text


def test_slow_is_unchanged_without_the_number_rule():
    with pytest.raises(ProviderTimeout):
        MockProvider("slow").complete(prompt_without_the_number_rule(), SCHEMA, timeout=0.01)


# Only explain_ratio is read for the rule: answer_question without it is unchanged.
def test_other_prompts_never_get_an_invented_number():
    data = {
        "question": "Who audits the company?",
        "sources": [{"number": 1, "text": "The auditor is Example Partners."}],
    }
    prompt = load_prompt("answer_question")
    assert NUMBER_RULE in prompt.text
    without_rule = Prompt(prompt.name, prompt.version, prompt.text.replace(NUMBER_RULE, ""))
    prompt = build_prompt(without_rule, data)
    assert NUMBER_RULE not in prompt
    answer = json.loads(MockProvider("normal").complete(prompt, SCHEMA, timeout=30).text)
    for sentence in answer["sentences"]:
        assert "It grew by" not in sentence["text"]
