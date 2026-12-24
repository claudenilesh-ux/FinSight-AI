# Tests for embeddings in the AI layer (spec 05, R4, R5, R6, R8, R9):
# the mock embedding, the embedding settings, and embed_texts() in the gateway.
# A fake clock replaces real waiting, so these tests run in a moment.

import ast
import logging
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ai.gateway
from ai.gateway import (
    MOST_TEXTS_PER_CALL,
    ModelOutputError,
    ModelUnavailableError,
    embed_texts,
)
from ai.mock_embedding import DIMENSIONS, STOP_WORDS, feature_slot, mock_vector
from ai.providers import (
    Embedder,
    EmbeddingAnswer,
    OllamaEmbedder,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
)
from ai.settings import SettingsError, read_settings

BACKEND = Path(__file__).parents[1]

# The stop words exactly as the spec lists them (written here, not read from the code).
SPEC_STOP_WORDS = (
    "a an and are as at be by did do does for from has have how in is it its of on or "
    "the this that to was were what when where which who whom will with"
).split()


def fixed_vector() -> list[float]:
    vector = [0.0] * 768
    vector[0] = 1.0
    return vector


def length_of(vector: list[float]) -> float:
    total = 0.0
    for number in vector:
        total = total + number * number
    return math.sqrt(total)


# ---------- Mock embedding (R4) ----------


def test_mock_vector_has_768_numbers_and_length_1():
    vector = mock_vector("The company has a revolving working capital line.")
    assert DIMENSIONS == 768
    assert len(vector) == 768
    assert abs(length_of(vector) - 1.0) < 1e-9


# The literals were worked out by hand with hashlib, outside the code under test.
def test_hash_is_pinned_to_known_values():
    assert feature_slot("w:covenant") == (144, -1)
    assert feature_slot("c:#co") == (174, -1)


def test_stop_words_are_the_ones_in_the_spec():
    assert sorted(STOP_WORDS) == sorted(SPEC_STOP_WORDS)


@pytest.mark.parametrize("word", SPEC_STOP_WORDS)
def test_each_stop_word_gives_no_feature(word):
    assert mock_vector(word) == fixed_vector()
    assert mock_vector(word.upper()) == fixed_vector()


@pytest.mark.parametrize("text", ["", "   ", "???", "what is the", "\u00e9\u00e9 \u2028"])
def test_text_without_features_gives_the_fixed_vector(text):
    assert mock_vector(text) == fixed_vector()


def test_same_text_same_vector_and_case_does_not_matter():
    assert mock_vector("Gulf Crescent Bank") == mock_vector("gulf crescent bank")
    assert mock_vector("covenant") != mock_vector("revenue")


def test_word_forms_share_pieces():
    covenant = mock_vector("covenant")
    covenants = mock_vector("covenants")
    revenue = mock_vector("revenue")
    similar = sum(a * b for a, b in zip(covenant, covenants, strict=True))
    different = sum(a * b for a, b in zip(covenant, revenue, strict=True))
    assert similar > 0.5
    assert similar > different


# Python's own hash() changes from process to process; blake2b does not.
def test_vector_is_the_same_in_another_process():
    text = "Note 5. Bank facilities and covenants #co"
    script = (
        "import json; from ai.mock_embedding import mock_vector; "
        f"print(json.dumps(mock_vector({text!r})))"
    )
    outputs = []
    for seed in ["1", "2"]:
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        finished = subprocess.run(
            [sys.executable, "-c", script],
            cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        assert finished.returncode == 0, finished.stderr
        outputs.append(finished.stdout.strip())
    assert outputs[0] == outputs[1]
    assert outputs[0] == str(mock_vector(text)).replace("'", '"')


# ---------- Settings (R8) ----------


def test_default_embedding_settings(monkeypatch):
    for name in ["EMBEDDING_PROVIDER", "OLLAMA_EMBED_MODEL", "EMBED_TIMEOUT_SECONDS"]:
        monkeypatch.delenv(name, raising=False)
    settings = read_settings()
    assert settings.embedding_provider == "mock"
    assert settings.ollama_embed_model == "nomic-embed-text"
    assert settings.embed_timeout_seconds == 30


@pytest.mark.parametrize(
    "name, value, message",
    [
        ("EMBEDDING_PROVIDER", "olama", "EMBEDDING_PROVIDER must be one of mock, ollama, not 'olama'"),
        ("EMBEDDING_PROVIDER", "", "EMBEDDING_PROVIDER must be one of"),
        ("OLLAMA_EMBED_MODEL", "", "OLLAMA_EMBED_MODEL must have 1 to 100 characters"),
        ("OLLAMA_EMBED_MODEL", "m" * 101, "OLLAMA_EMBED_MODEL must have 1 to 100 characters"),
        ("EMBED_TIMEOUT_SECONDS", "soon", "EMBED_TIMEOUT_SECONDS must be a number"),
        ("EMBED_TIMEOUT_SECONDS", "0", "EMBED_TIMEOUT_SECONDS must be above zero"),
        ("EMBED_TIMEOUT_SECONDS", "-1", "EMBED_TIMEOUT_SECONDS must be above zero"),
        ("EMBED_TIMEOUT_SECONDS", "nan", "EMBED_TIMEOUT_SECONDS must be a finite number"),
        ("EMBED_TIMEOUT_SECONDS", "inf", "EMBED_TIMEOUT_SECONDS must be a finite number"),
    ],
)
def test_wrong_embedding_setting_is_refused(monkeypatch, name, value, message):
    monkeypatch.setenv(name, value)
    with pytest.raises(SettingsError, match=message):
        read_settings()


@pytest.mark.parametrize("value", ["m", "m" * 100])
def test_model_name_of_1_and_100_characters_is_accepted(monkeypatch, value):
    monkeypatch.setenv("OLLAMA_EMBED_MODEL", value)
    assert read_settings().ollama_embed_model == value


def test_api_does_not_start_with_a_wrong_embedding_provider():
    env = dict(os.environ)
    env["EMBEDDING_PROVIDER"] = "olama"
    finished = subprocess.run(
        [sys.executable, "-c", "import main"],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert finished.returncode != 0
    assert "EMBEDDING_PROVIDER must be one of" in finished.stderr


# ---------- Only providers.py talks HTTP to a model (R5) ----------


def imports_httpx2(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "httpx2":
                    return True
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            if node.module.split(".")[0] == "httpx2":
                return True
    return False


def test_only_providers_imports_httpx2():
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", ".venv", "venv"):
            continue
        if imports_httpx2(path):
            found.append(relative.as_posix())
    # The MCP server calls FinSight's own API, never a model (spec 12a).
    assert found == ["ai/providers.py", "mcp_server/api_client.py"]


# ---------- The gateway: embed_texts (R5, R6, R9) ----------


class FakeClock:
    def __init__(self):
        self.time = 0.0
        self.waits = []

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.time = self.time + seconds


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setenv("EMBED_TIMEOUT_SECONDS", "30")
    fake = FakeClock()
    monkeypatch.setattr(ai.gateway, "now", fake.now)
    monkeypatch.setattr(ai.gateway, "wait", fake.wait)
    return fake


def good_vectors(count: int) -> list[list[float]]:
    vectors = []
    for number in range(count):
        vectors.append(mock_vector(f"text {number}"))
    return vectors


class ScriptedEmbedder(Embedder):
    """Gives the planned answers in order. A step is (seconds it takes, answer).
    The answer is a list of vectors, or an exception to raise."""

    name = "scripted"
    model = "scripted-model"

    def __init__(self, clock: FakeClock, steps: list, prefix: str = ""):
        self.clock = clock
        self.steps = steps
        self.prefix = prefix
        self.timeouts = []
        self.purposes = []

    def input_prefix(self, purpose: str) -> str:
        return self.prefix

    def embed(self, texts: list[str], purpose: str, timeout: float) -> EmbeddingAnswer:
        self.timeouts.append(timeout)
        self.purposes.append(purpose)
        seconds, answer = self.steps[len(self.timeouts) - 1]
        self.clock.time = self.clock.time + seconds
        if isinstance(answer, Exception):
            raise answer
        return EmbeddingAnswer(vectors=answer, tokens_in=7, model=self.model)


TEXTS = ["Gulf Crescent Bank provides the line.", "Revenue was AED 4,000,000."]


def run(provider, texts=None, purpose="document", deadline=90):
    if texts is None:
        texts = TEXTS
    return embed_texts(
        texts, purpose, case_id="case-1", trace_id="trace-1",
        deadline_seconds=deadline, provider=provider,
    )  # fmt: skip


def test_good_answer_is_returned(clock):
    vectors = good_vectors(2)
    provider = ScriptedEmbedder(clock, [(0.5, vectors)])
    result = run(provider)
    assert result.vectors == vectors
    assert result.model == "scripted-model"
    assert result.tokens_in == 7
    assert provider.timeouts == [30]
    assert provider.purposes == ["document"]


def test_16_texts_are_accepted_17_are_refused(clock):
    assert MOST_TEXTS_PER_CALL == 16
    provider = ScriptedEmbedder(clock, [(0, good_vectors(16))])
    assert len(run(provider, texts=["x"] * 16).vectors) == 16
    with pytest.raises(ValueError, match="16"):
        run(ScriptedEmbedder(clock, []), texts=["x"] * 17)


def test_no_texts_make_no_call(clock):
    provider = ScriptedEmbedder(clock, [])
    result = run(provider, texts=[])
    assert result.vectors == []
    assert provider.timeouts == []


@pytest.mark.parametrize("purpose", ["search", "", "Document"])
def test_unknown_purpose_is_refused(clock, purpose):
    with pytest.raises(ValueError, match="purpose"):
        run(ScriptedEmbedder(clock, []), purpose=purpose)


def test_query_purpose_is_passed_on(clock):
    provider = ScriptedEmbedder(clock, [(0, good_vectors(2))])
    run(provider, purpose="query")
    assert provider.purposes == ["query"]


@pytest.mark.parametrize(
    "problem",
    [ProviderTimeout("slow"), ProviderUnavailable("down")],
)
def test_timeouts_and_errors_are_retried_three_times(clock, problem):
    provider = ScriptedEmbedder(clock, [(1, problem), (1, problem), (1, problem)])
    with pytest.raises(ModelUnavailableError):
        run(provider)
    assert len(provider.timeouts) == 3
    assert clock.waits == [1, 2]


# Anything else a provider raises is logged as an error attempt and ends as
# ModelUnavailableError, so a route can answer 503 (never a 500).
@pytest.mark.parametrize("problem", [KeyError("secret text"), ValueError("secret text"), RuntimeError("x")])
def test_an_unexpected_provider_error_is_a_logged_error_attempt(clock, caplog, problem):
    provider = ScriptedEmbedder(clock, [(0, problem), (0, problem), (0, problem)])
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelUnavailableError):
        run(provider)
    assert len(provider.timeouts) == 3
    assert caplog.text.count("result=error") == 3
    assert f"detail=unexpected error: {type(problem).__name__}" in caplog.text
    # Only the type of error: never its message.
    assert "secret text" not in caplog.text


# A real Ollama embedder with a bad address, through the gateway.
@pytest.mark.parametrize("url", ["http://[bad", "http://[bad]", "http://localhost:99999"])
def test_a_bad_ollama_url_ends_as_model_unavailable(clock, caplog, url):
    provider = OllamaEmbedder(url, "nomic-embed-text")
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelUnavailableError):
        run(provider)
    assert caplog.text.count("result=error") == 3


def test_second_try_can_succeed(clock):
    provider = ScriptedEmbedder(clock, [(1, ProviderUnavailable("down")), (1, good_vectors(2))])
    result = run(provider)
    assert len(result.vectors) == 2
    assert clock.waits == [1]


def test_each_attempt_gets_at_most_the_time_left(clock):
    steps = [(20, ProviderTimeout("slow")), (20, ProviderTimeout("slow")), (0, good_vectors(2))]
    provider = ScriptedEmbedder(clock, steps)
    run(provider, deadline=50)
    # 50 s in all: 30 s, then 50 - 20 - 1 = 29 s, then 50 - 41 - 2 = 7 s.
    assert provider.timeouts == [30, 29, 7]


def test_short_deadline_limits_the_first_attempt(clock):
    provider = ScriptedEmbedder(clock, [(0, good_vectors(2))])
    run(provider, deadline=15)
    assert provider.timeouts == [15]


def test_no_retry_when_no_time_is_left_after_the_wait(clock):
    provider = ScriptedEmbedder(clock, [(15, ProviderTimeout("slow"))])
    with pytest.raises(ModelUnavailableError):
        run(provider, deadline=15)
    assert len(provider.timeouts) == 1


def test_refused_request_is_not_retried(clock):
    provider = ScriptedEmbedder(clock, [(0, ProviderRefused("Ollama answered 404"))])
    with pytest.raises(ModelUnavailableError, match="404"):
        run(provider)
    assert len(provider.timeouts) == 1


def nan_vector() -> list[float]:
    vector = mock_vector("nan")
    vector[3] = float("nan")
    return vector


def infinite_vector() -> list[float]:
    vector = mock_vector("inf")
    vector[5] = float("inf")
    return vector


# A good vector with one value replaced.
def value_at(index: int, value) -> list:
    vector = mock_vector("big")
    vector[index] = value
    return vector


# The largest float32 that pgvector stores (spec 05, R6). It and the whole number
# just below it are usable; only values beyond it are not.
FLOAT32_MAX = 3.4028234663852886e38


@pytest.mark.parametrize("value", [FLOAT32_MAX, -FLOAT32_MAX, 3 * 10**38, 1e-45, 0])
def test_values_up_to_the_float32_maximum_are_usable(clock, value):
    vectors = [mock_vector("ok"), value_at(5, value)]
    provider = ScriptedEmbedder(clock, [(0, vectors)])
    result = run(provider)
    assert len(provider.timeouts) == 1
    assert result.vectors[1][5] == value


def test_a_too_big_value_is_logged_as_invalid_output(clock, caplog):
    bad_answer = [mock_vector("ok"), value_at(5, 10**400)]
    provider = ScriptedEmbedder(clock, [(0, bad_answer), (0, bad_answer), (0, bad_answer)])
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelOutputError):
        run(provider)
    assert caplog.text.count("result=invalid_output") == 3


@pytest.mark.parametrize(
    "bad_answer",
    [
        [mock_vector("only one")],  # one vector for two texts
        [mock_vector("a1"), mock_vector("a2"), mock_vector("a3")],  # three for two
        [mock_vector("ok"), nan_vector()],
        [mock_vector("ok"), infinite_vector()],
        [mock_vector("ok"), [0.0] * 768],  # all zeros
        [mock_vector("ok"), value_at(5, 1e39)],  # too big for float32 (pgvector)
        [mock_vector("ok"), value_at(5, -1e39)],
        [mock_vector("ok"), value_at(5, 10**39)],  # a whole number too big for float32
        [mock_vector("ok"), value_at(5, 10**400)],  # too big even for a float
        [mock_vector("ok"), value_at(5, -(10**400))],
        [mock_vector("ok"), ["x"] * 768],  # not numbers
        [mock_vector("ok"), "not a list"],
        "not a list",
    ],
)
def test_unusable_vectors_are_retried_then_invalid_output(clock, bad_answer):
    provider = ScriptedEmbedder(clock, [(0, bad_answer), (0, bad_answer), (0, bad_answer)])
    with pytest.raises(ModelOutputError) as raised:
        run(provider)
    assert raised.value.problem == "invalid_output"
    assert len(provider.timeouts) == 3


@pytest.mark.parametrize("size", [767, 769, 384])
def test_wrong_size_is_not_retried(clock, size, caplog):
    wrong = [[0.1] * size, [0.1] * size]
    provider = ScriptedEmbedder(clock, [(0, wrong), (0, good_vectors(2))])
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelOutputError) as raised:
        run(provider)
    assert raised.value.problem == "wrong_size"
    assert raised.value.size == size
    assert raised.value.detail == f"The embedding model gave {size} numbers; 768 are needed."
    assert len(provider.timeouts) == 1
    assert "result=wrong_size" in caplog.text
    assert f"gave {size} numbers" in caplog.text


def test_log_line_for_each_attempt(clock, caplog):
    provider = ScriptedEmbedder(
        clock,
        [(0.25, ProviderUnavailable("down")), (0.5, good_vectors(2))],
        prefix="search_query: ",
    )
    with caplog.at_level(logging.INFO, logger="ai.gateway"):
        run(provider, purpose="query")
    lines = []
    for record in caplog.records:
        if record.name == "ai.gateway":
            lines.append(record.getMessage())
    assert len(lines) == 2
    assert lines[0].startswith(
        "embedding call: purpose=query provider=scripted model=scripted-model "
        "input_prefix=search_query inputs=2 tokens_in=0 latency_ms=250 cost=0 "
        "case_id=case-1 trace_id=trace-1 attempt=1 result=error detail=down"
    )
    assert lines[1] == (
        "embedding call: purpose=query provider=scripted model=scripted-model "
        "input_prefix=search_query inputs=2 tokens_in=7 latency_ms=500 cost=0 "
        "case_id=case-1 trace_id=trace-1 attempt=2 result=ok detail="
    )
    # Never the texts or the vectors.
    for line in lines:
        assert "Gulf Crescent" not in line
        assert "Revenue" not in line
        assert "0." not in line.split("latency_ms")[0]


@pytest.mark.parametrize(
    "prefix, name",
    [("search_document: ", "search_document"), ("search_query: ", "search_query"), ("", "none")],
)
def test_log_names_the_input_prefix(clock, caplog, prefix, name):
    provider = ScriptedEmbedder(clock, [(0, good_vectors(2))], prefix=prefix)
    with caplog.at_level(logging.INFO, logger="ai.gateway"):
        run(provider)
    assert f"input_prefix={name} " in caplog.text


def test_default_provider_is_the_mock(clock, monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    result = embed_texts(
        TEXTS, "document", case_id="case-1", trace_id="trace-1", deadline_seconds=90
    )
    assert result.model == "mock-hash-v1"
    assert result.vectors == [mock_vector(TEXTS[0]), mock_vector(TEXTS[1])]
    assert result.tokens_in == len(TEXTS[0].split()) + len(TEXTS[1].split())
