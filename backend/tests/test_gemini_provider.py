# Spec 11e, R2 to R9: the Gemini provider. There is no Gemini here and no key:
# httpx2.MockTransport answers in its place, and the key is a made-up test value.

import json
import logging

import httpx2
import pytest
from prometheus_client import REGISTRY

import ai.providers
from ai.explanations import ExplanationOutput
from ai.gateway import ModelOutputError, ModelQuotaUsedUpError, generate
from ai.judge import MemoJudgement, PairJudgement
from ai.pace import SharedPaceUnavailable
from ai.providers import (
    FailoverProvider,
    GeminiProvider,
    MockProvider,
    ProviderQuotaUsedUp,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
    backup_provider,
    inline_schema,
    main_provider,
    provider_label,
)
from ai.settings import SettingsError, read_settings
from agents.review_loop import MemoDraft
from agents.tools import AgentAction, ReviewAction
from observability import metrics
from rag.answer_checks import AnswerOutput

TEST_KEY = "test-key-0123456789abcdefABCDEF"
URL = "https://generativelanguage.googleapis.com"
MODEL = "gemini-3.5-flash-lite"
SCHEMA = ExplanationOutput.model_json_schema()
GOOD_TEXT = '{"explanation": "The current ratio is 2.33 times."}'
# A marker that stands for text Gemini repeats from the prompt in an error message.
MARKER = "PROMPT-ECHO-MARKER"


def answer_body(text: str = GOOD_TEXT, reason: str = "STOP") -> dict:
    return {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": text}]},
                "finishReason": reason,
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 120,
            "candidatesTokenCount": 30,
            "thoughtsTokenCount": 5,
        },
    }


# A provider whose fake Gemini answers with the given responses, one per request.
# Every request it receives is kept in `seen`.
def provider_with(responses: list, seen: list | None = None) -> GeminiProvider:
    if seen is None:
        seen = []
    remaining = list(responses)

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        response = remaining.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    return GeminiProvider(URL, MODEL, TEST_KEY, transport=httpx2.MockTransport(handler))


def ok(body: dict | None = None) -> httpx2.Response:
    if body is None:
        body = answer_body()
    return httpx2.Response(200, json=body)


def error_response(code: int, status: str = "", headers: dict | None = None, details=None):
    error = {"code": code, "message": MARKER + " " + TEST_KEY}
    if status != "":
        error["status"] = status
    if details is not None:
        error["details"] = details
    return httpx2.Response(code, json={"error": error}, headers=headers or {})


@pytest.fixture
def waits(monkeypatch):
    found = []

    def fake_wait(seconds):
        found.append(seconds)

    monkeypatch.setattr(ai.providers, "rate_limit_wait", fake_wait)
    return found


# ---------- The seed of the repeated evals ----------


@pytest.mark.parametrize("text, seed", [("", 42), ("142", 142), ("0", 0)])
def test_the_eval_seed_reaches_the_request(monkeypatch, text, seed):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    monkeypatch.setenv("GEMINI_API_KEY", TEST_KEY)
    monkeypatch.setenv("EVAL_GEMINI_SEED", text)
    provider = ai.providers.main_provider(read_settings())
    first = provider.request_body("p", SCHEMA)
    retry = provider.request_body("p", SCHEMA, attempt=2)
    assert first["generationConfig"]["seed"] == seed
    assert retry["generationConfig"]["seed"] == seed + 2


@pytest.mark.parametrize("text", ["-1", "1.5", "many", "1000000", "\u0664"])
def test_a_wrong_eval_seed_is_refused(monkeypatch, text):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("EVAL_GEMINI_SEED", text)
    with pytest.raises(SettingsError, match="EVAL_GEMINI_SEED"):
        read_settings()


# ---------- R2: the request ----------


def test_the_request_has_the_stated_shape():
    seen = []
    provider = provider_with([ok()], seen)
    provider.complete("the prompt", SCHEMA, timeout=10, attempt=1, answer_tokens=300)

    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == f"{URL}/v1beta/models/{MODEL}:generateContent"
    assert request.headers["x-goog-api-key"] == TEST_KEY
    assert TEST_KEY not in str(request.url)
    body = json.loads(request.content)
    assert body["contents"] == [{"role": "user", "parts": [{"text": "the prompt"}]}]
    config = body["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == inline_schema(SCHEMA)
    assert config["seed"] == 42
    assert config["maxOutputTokens"] == 300 + 1024
    assert config["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert "temperature" not in config


def test_a_retry_uses_its_own_seed():
    seen = []
    provider = provider_with([ok(), ok()], seen)
    provider.complete("p", SCHEMA, timeout=10, attempt=2)
    provider.complete("p", SCHEMA, timeout=10, attempt=3)
    assert json.loads(seen[0].content)["generationConfig"]["seed"] == 44
    assert json.loads(seen[1].content)["generationConfig"]["seed"] == 45


def test_the_provider_never_prints_its_key():
    provider = GeminiProvider(URL, MODEL, TEST_KEY)
    assert TEST_KEY not in repr(provider)
    assert TEST_KEY not in str(provider)
    assert TEST_KEY not in provider_label(provider)


# ---------- R3: answers ----------


def test_an_answer_is_read_with_its_tokens():
    answer = provider_with([ok()]).complete("p", SCHEMA, timeout=10)
    assert answer.text == GOOD_TEXT
    assert answer.tokens_in == 120
    assert answer.tokens_out == 35
    assert answer.model == MODEL


def test_thought_parts_are_skipped_and_text_parts_joined():
    body = answer_body()
    body["candidates"][0]["content"]["parts"] = [
        {"text": "thinking about it", "thought": True},
        {"text": '{"explanation": '},
        {"text": '"Fine."}'},
    ]
    answer = provider_with([ok(body)]).complete("p", SCHEMA, timeout=10)
    assert answer.text == '{"explanation": "Fine."}'


def test_missing_token_counts_are_zero():
    body = answer_body()
    body["usageMetadata"] = {"promptTokenCount": "many"}
    answer = provider_with([ok(body)]).complete("p", SCHEMA, timeout=10)
    assert answer.tokens_in == 0
    assert answer.tokens_out == 0


@pytest.mark.parametrize("reason", ["MAX_TOKENS", "STOP", "OTHER", "FINISH_REASON_UNSPECIFIED"])
def test_no_text_for_an_ordinary_reason_gives_empty_text(reason):
    body = answer_body()
    body["candidates"][0]["content"]["parts"] = []
    body["candidates"][0]["finishReason"] = reason
    answer = provider_with([ok(body)]).complete("p", SCHEMA, timeout=10)
    assert answer.text == ""


def test_a_cut_answer_counts_as_invalid_output_in_the_gateway(caplog):
    body = answer_body()
    body["candidates"][0]["content"] = {"role": "model"}
    body["candidates"][0]["finishReason"] = "MAX_TOKENS"
    provider = provider_with([ok(body), ok(body), ok(body)])
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelOutputError):
        generate(
            "explain_ratio", {"value": "2.33 times"}, ExplanationOutput, "case-1",
            "trace-1", provider=provider,
        )  # fmt: skip
    results = []
    for record in caplog.records:
        if record.getMessage().startswith("model call:"):
            results.append(record.getMessage())
    assert len(results) == 3
    for line in results:
        assert "result=invalid_output" in line


@pytest.mark.parametrize("reason", ["SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"])
def test_a_refusal_stop_is_refused(reason):
    body = answer_body()
    body["candidates"][0]["content"] = {}
    body["candidates"][0]["finishReason"] = reason
    with pytest.raises(ProviderRefused) as caught:
        provider_with([ok(body)]).complete("p", SCHEMA, timeout=10)
    assert str(caught.value) == f"Gemini refused the request: {reason}."


def test_a_blocked_prompt_is_refused():
    body = {"promptFeedback": {"blockReason": "SAFETY"}}
    with pytest.raises(ProviderRefused) as caught:
        provider_with([ok(body)]).complete("p", SCHEMA, timeout=10)
    assert str(caught.value) == "Gemini refused the request: SAFETY."


def test_no_candidate_is_refused():
    with pytest.raises(ProviderRefused):
        provider_with([ok({"candidates": []})]).complete("p", SCHEMA, timeout=10)


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, content=b"not json"),
        httpx2.Response(200, json=["a list"]),
        httpx2.Response(200, json={"candidates": "x"}),
        httpx2.Response(200, json={"candidates": [{"content": {"parts": [{"text": 5}]}}]}),
        httpx2.Response(200, json={"candidates": [{"content": {"parts": "x"}}]}),
    ],
)
def test_a_broken_answer_is_unavailable(response):
    with pytest.raises(ProviderUnavailable) as caught:
        provider_with([response]).complete("p", SCHEMA, timeout=10)
    assert str(caught.value) == "Gemini sent an answer we could not read."


# ---------- R4: errors ----------


def test_a_timeout():
    provider = provider_with([httpx2.ReadTimeout("slow")])
    with pytest.raises(ProviderTimeout):
        provider.complete("p", SCHEMA, timeout=10)


def test_no_time_left():
    with pytest.raises(ProviderTimeout):
        provider_with([]).complete("p", SCHEMA, timeout=0)


@pytest.mark.parametrize(
    "error", [httpx2.ConnectError("no " + TEST_KEY), httpx2.DecodingError("bad " + MARKER)]
)
def test_a_connection_error_names_only_its_kind(error):
    with pytest.raises(ProviderUnavailable) as caught:
        provider_with([error]).complete("p", SCHEMA, timeout=10)
    assert str(caught.value) == f"Could not reach Gemini: {type(error).__name__}."


def test_a_server_error_is_unavailable():
    with pytest.raises(ProviderUnavailable) as caught:
        provider_with([error_response(500, "INTERNAL")]).complete("p", SCHEMA, timeout=10)
    assert str(caught.value) == "Gemini answered 500."


@pytest.mark.parametrize(
    "response, message",
    [
        (error_response(400, "INVALID_ARGUMENT"), "Gemini answered 400 INVALID_ARGUMENT."),
        (error_response(400), "Gemini answered 400."),
        (error_response(403, "PERMISSION_DENIED"), "Gemini answered 403 PERMISSION_DENIED."),
        (error_response(400, "not a word " + MARKER), "Gemini answered 400."),
        (httpx2.Response(404, content=MARKER.encode()), "Gemini answered 404."),
    ],
)
def test_a_client_error_is_refused_without_its_message(response, message):
    with pytest.raises(ProviderRefused) as caught:
        provider_with([response]).complete("p", SCHEMA, timeout=10)
    assert str(caught.value) == message
    assert MARKER not in str(caught.value)
    assert TEST_KEY not in str(caught.value)


# ---------- R5: rate limits ----------


def retry_info(delay: str) -> list:
    return [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]


def test_a_429_with_retry_after_is_waited_out_once(waits):
    seen = []
    first = error_response(429, "RESOURCE_EXHAUSTED", headers={"Retry-After": "2"})
    provider = provider_with([first, ok()], seen)
    answer = provider.complete("p", SCHEMA, timeout=30)
    assert answer.text == GOOD_TEXT
    assert waits == [2]
    assert len(seen) == 2


@pytest.mark.parametrize("delay, expected", [("13s", 13), ("1.5s", 2)])
def test_a_429_with_retry_info_is_waited_out_once(waits, delay, expected):
    first = error_response(429, "RESOURCE_EXHAUSTED", details=retry_info(delay))
    provider = provider_with([first, ok()])
    provider.complete("p", SCHEMA, timeout=30)
    assert waits == [expected]


def test_the_retry_gets_only_the_time_that_is_left(waits, monkeypatch):
    # now() is read three times: at the start (100), before the wait (103) and after
    # it (106). The retry gets 30 - 6 = 24 seconds.
    times = [100.0, 103.0, 106.0]

    def fake_now():
        return times.pop(0)

    given = []

    def fake_send(body, timeout):
        given.append(timeout)
        if len(given) == 1:
            return error_response(429, headers={"Retry-After": "2"})
        return ok()

    monkeypatch.setattr(ai.providers, "now", fake_now)
    provider = provider_with([])
    monkeypatch.setattr(provider, "send", fake_send)
    provider.complete("p", SCHEMA, timeout=30)
    assert given == [30, 24.0]
    assert waits == [2]


@pytest.mark.parametrize(
    "first",
    [
        error_response(429, "RESOURCE_EXHAUSTED"),  # no delay given
        error_response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        error_response(429, details=retry_info("forever")),
    ],
)
def test_a_429_without_a_usable_delay_waits_3_seconds(waits, first):
    seen = []
    provider = provider_with([first, ok()], seen)
    answer = provider.complete("p", SCHEMA, timeout=30)
    assert answer.text == GOOD_TEXT
    assert waits == [3]
    assert len(seen) == 2


def test_a_per_minute_429_is_waited_out_when_the_attempt_has_time(waits):
    # A per-minute limit asks for up to a minute; 60 s is the longest wait.
    seen = []
    first = error_response(429, headers={"Retry-After": "45"})
    provider = provider_with([first, ok()], seen)
    answer = provider.complete("p", SCHEMA, timeout=90)
    assert answer.text == GOOD_TEXT
    assert waits == [45]
    assert len(seen) == 2


def test_a_429_asking_for_too_long_a_wait_fails_at_once(waits):
    seen = []
    first = error_response(429, headers={"Retry-After": "61"})
    provider = provider_with([first, ok()], seen)
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete("p", SCHEMA, timeout=120)
    assert str(caught.value) == "Gemini rate limit (429)."
    assert waits == []
    assert len(seen) == 1


def test_a_429_without_enough_time_fails_at_once(waits):
    seen = []
    first = error_response(429, headers={"Retry-After": "10"})
    provider = provider_with([first, ok()], seen)
    with pytest.raises(ProviderUnavailable):
        provider.complete("p", SCHEMA, timeout=14)
    assert waits == []
    assert len(seen) == 1


def test_a_busy_gemini_is_asked_at_most_three_times(waits):
    seen = []
    busy = error_response(429, headers={"Retry-After": "1"})
    provider = provider_with([busy, busy, busy, ok()], seen)
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete("p", SCHEMA, timeout=30)
    assert str(caught.value) == "Gemini rate limit (429)."
    assert len(seen) == 3
    assert waits == [1, 1]


def test_a_503_is_asked_again_after_3_then_8_seconds(waits):
    seen = []
    overloaded = error_response(503, "UNAVAILABLE")
    provider = provider_with([overloaded, overloaded, ok()], seen)
    answer = provider.complete("p", SCHEMA, timeout=30)
    assert answer.text == GOOD_TEXT
    assert waits == [3, 8]
    assert len(seen) == 3


def test_a_503_that_stays_fails_as_unavailable(waits):
    seen = []
    overloaded = error_response(503, "UNAVAILABLE")
    provider = provider_with([overloaded, overloaded, overloaded, ok()], seen)
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete("p", SCHEMA, timeout=30)
    assert str(caught.value) == "Gemini answered 503."
    assert len(seen) == 3


def test_a_503_without_time_for_the_wait_fails_at_once(waits):
    seen = []
    provider = provider_with([error_response(503), ok()], seen)
    with pytest.raises(ProviderUnavailable):
        provider.complete("p", SCHEMA, timeout=7)
    assert waits == []
    assert len(seen) == 1


def test_a_500_is_not_asked_again(waits):
    seen = []
    provider = provider_with([error_response(500), ok()], seen)
    with pytest.raises(ProviderUnavailable):
        provider.complete("p", SCHEMA, timeout=30)
    assert len(seen) == 1


# ---------- R6: the schema ----------

GOOGLE_KEYWORDS = {
    "type", "title", "description", "properties", "required", "additionalProperties",
    "enum", "format", "minimum", "maximum", "items", "prefixItems", "minItems",
    "maxItems", "anyOf", "minLength", "maxLength",
}  # fmt: skip


# Every keyword used in a schema (not the field names under "properties").
def keywords(part, found: set) -> set:
    if isinstance(part, list):
        for item in part:
            keywords(item, found)
        return found
    if not isinstance(part, dict):
        return found
    for key, value in part.items():
        found.add(key)
        if key == "properties":
            for field_schema in value.values():
                keywords(field_schema, found)
        elif key not in ["enum", "required"]:
            keywords(value, found)
    return found


def test_defs_and_nested_refs_are_inlined():
    schema = {
        "type": "object",
        "properties": {
            "outer": {"$ref": "#/$defs/Outer", "description": "kept"},
            "format": {"type": "string", "format": "uuid"},
            "when": {"type": "string", "format": "date"},
            "kind": {"const": "memo"},
        },
        "$defs": {
            "Outer": {"type": "object", "properties": {"inner": {"$ref": "#/$defs/Inner"}}},
            "Inner": {"type": "integer", "minimum": 0},
        },
    }
    result = inline_schema(schema)
    assert "$defs" not in json.dumps(result)
    assert "$ref" not in json.dumps(result)
    outer = result["properties"]["outer"]
    assert outer["description"] == "kept"
    assert outer["properties"]["inner"] == {"type": "integer", "minimum": 0}
    # A field named "format" stays; a format Gemini does not know is left out.
    assert result["properties"]["format"] == {"type": "string"}
    assert result["properties"]["when"] == {"type": "string", "format": "date"}
    assert result["properties"]["kind"] == {"enum": ["memo"]}


def test_keys_next_to_a_ref_are_changed_like_any_other():
    schema = {
        "$defs": {"A": {"type": "string", "default": "x"}},
        "properties": {
            "x": {"$ref": "#/$defs/A", "format": "uuid"},
            "y": {"$ref": "#/$defs/A", "const": "memo"},
        },
    }
    result = inline_schema(schema)
    assert result["properties"]["x"] == {"type": "string"}
    assert result["properties"]["y"] == {"type": "string", "enum": ["memo"]}


def test_a_schema_that_refers_to_itself_is_refused():
    schema = {
        "$ref": "#/$defs/Node",
        "$defs": {"Node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}}}},
    }
    with pytest.raises(ProviderRefused) as caught:
        inline_schema(schema)
    assert "refers to itself" in str(caught.value)


@pytest.mark.parametrize(
    "model",
    [AgentAction, MemoDraft, ReviewAction, AnswerOutput, ExplanationOutput, MemoJudgement,
     PairJudgement],
)  # fmt: skip
def test_every_output_model_uses_only_google_keywords(model):
    result = inline_schema(model.model_json_schema())
    assert "$ref" not in json.dumps(result)
    assert keywords(result, set()) <= GOOGLE_KEYWORDS


# ---------- R7: built from the settings ----------


@pytest.fixture
def gemini_settings(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", TEST_KEY)
    monkeypatch.setenv("GEMINI_MODEL", MODEL)
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")
    monkeypatch.setenv("GEMINI_URL", URL)
    return monkeypatch


def test_main_and_backup_are_built_from_the_settings(gemini_settings):
    settings = read_settings()
    main = main_provider(settings)
    backup = backup_provider(settings)
    assert isinstance(main, GeminiProvider)
    assert main.model == MODEL
    assert isinstance(backup, GeminiProvider)
    assert backup.model == "gemini-3.1-flash-lite"
    assert provider_label(main) == f"gemini/{MODEL}@{URL}"


def test_a_gemini_backup_of_ollama_uses_the_main_gemini_model(gemini_settings):
    gemini_settings.setenv("LLM_PROVIDER", "ollama")
    backup = backup_provider(read_settings())
    assert isinstance(backup, GeminiProvider)
    assert backup.model == MODEL


# ---------- R8 and R9: through the gateway, and the key in no log or metric ----------


def cost_metric() -> float:
    label = metrics.metric_model_label(f"gemini/{MODEL}")
    found = REGISTRY.get_sample_value("finsight_model_cost_dollars_total", {"model": label})
    if found is None:
        return 0.0
    return found


def test_an_explanation_through_the_gateway_logs_cost_and_no_key(gemini_settings, caplog):
    gemini_settings.setenv("GEMINI_PRICE_IN_PER_MILLION", "1")
    gemini_settings.setenv("GEMINI_PRICE_OUT_PER_MILLION", "2")
    before = cost_metric()
    caplog.set_level(logging.INFO, logger="ai.gateway")
    provider = provider_with([ok()])
    result = generate(
        "explain_ratio", {"value": "2.33 times"}, ExplanationOutput, "case-1", "trace-1",
        provider=provider,
    )  # fmt: skip
    assert result.output.explanation == "The current ratio is 2.33 times."

    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("model call:"):
            lines.append(record.getMessage())
    assert len(lines) == 1
    # 120 tokens in at $1 a million and 35 out at $2 a million: $0.00019.
    assert f"provider=gemini model={MODEL} tokens_in=120 tokens_out=35" in lines[0]
    assert "cost=0.000190 " in lines[0]
    assert TEST_KEY not in lines[0]
    assert cost_metric() - before == pytest.approx(0.00019)


# R9: every logger at DEBUG (httpx2's too), the lowest level set last, during requests
# that succeed, fail and are refused: the key is in no record, exception or metric label.
def test_the_key_is_in_no_log_record_exception_or_metric(gemini_settings, caplog, waits):
    caplog.set_level(logging.DEBUG, logger="httpx2")
    caplog.set_level(logging.DEBUG, logger="httpcore")
    caplog.set_level(logging.DEBUG, logger="httpx")
    caplog.set_level(logging.DEBUG)
    messages = []
    responses = [
        ok(),
        error_response(400, "INVALID_ARGUMENT"),
        error_response(500),
        error_response(429, headers={"Retry-After": "1"}),
        ok(),
        httpx2.ConnectError(TEST_KEY),
    ]
    provider = provider_with(responses)
    for _ in range(5):
        try:
            generate(
                "explain_ratio", {"value": "2.33 times"}, ExplanationOutput, "case-1",
                "trace-1", provider=provider,
            )  # fmt: skip
        except Exception as error:
            messages.append(repr(error))
            messages.append(str(error))

    for record in caplog.records:
        messages.append(record.getMessage())
        if record.exc_text:
            messages.append(record.exc_text)
    for message in messages:
        assert TEST_KEY not in message
    for family in REGISTRY.collect():
        for sample in family.samples:
            for label_value in sample.labels.values():
                assert TEST_KEY not in label_value


# ---------- Review of PR 27: a content refusal never opens the breaker ----------


def test_content_refusals_never_open_the_breaker(gemini_settings):
    from ai.breaker import CLOSED
    from ai.providers import FailoverProvider

    body = answer_body()
    body["candidates"][0]["content"] = {}
    body["candidates"][0]["finishReason"] = "SAFETY"
    main = provider_with([ok(body), ok(body), ok(body), ok(body)])
    main.model = "gemini-breaker-test"
    # The backup answers each time the main model refuses the content.
    backup = provider_with([ok(), ok(), ok(), ok()])
    backup.model = "gemini-breaker-backup"
    failover = FailoverProvider(main, backup, 30, 30)
    for _ in range(4):
        failover.complete("p", SCHEMA, timeout=10)
    assert failover.main_breaker.state == CLOSED


# ---------- Busy waits and the failover (PR 28 review) ----------


def test_a_gemini_main_model_leaves_half_the_attempt_for_the_backup(waits):
    seen = []
    busy = error_response(429, headers={"Retry-After": "20"})
    main = provider_with([busy, ok()], seen)
    FailoverProvider(main, MockProvider("normal"), 30, 30)
    assert main.keep_for_backup_seconds == 15
    # 20 s + 5 s + 15 s is more than the 30 s: no wait, the backup takes over at once.
    with pytest.raises(ProviderUnavailable):
        main.complete("p", SCHEMA, timeout=30)
    assert waits == []
    assert len(seen) == 1


def test_a_short_wait_still_fits_with_a_backup(waits):
    main = provider_with([error_response(503), ok()])
    FailoverProvider(main, MockProvider("normal"), 30, 30)
    answer = main.complete("p", SCHEMA, timeout=30)
    assert answer.text == GOOD_TEXT
    assert waits == [3]


# ---------- Busy log lines and pacing (Gemini real runs, 2026-12-23) ----------


def busy_lines(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("gemini busy:"):
            lines.append(record.getMessage())
    return lines


def test_a_busy_answer_writes_a_line_with_its_numbers(waits, caplog):
    caplog.set_level(logging.INFO, logger="ai.providers")
    first = error_response(429, headers={"Retry-After": "45"})
    provider = provider_with([first, ok()])
    with pytest.raises(ProviderUnavailable):
        provider.complete("p", SCHEMA, timeout=30)
    lines = busy_lines(caplog)
    assert len(lines) == 1
    assert f"model={MODEL} status=429 asked_wait=45 wait=45 seconds_left=" in lines[0]
    assert lines[0].endswith(" waits=False")
    assert TEST_KEY not in lines[0]


def test_a_503_line_says_it_waited(waits, caplog):
    caplog.set_level(logging.INFO, logger="ai.providers")
    provider = provider_with([error_response(503, "UNAVAILABLE"), ok()])
    provider.complete("p", SCHEMA, timeout=30)
    lines = busy_lines(caplog)
    assert len(lines) == 1
    assert "status=503 asked_wait=None wait=3 " in lines[0]
    assert lines[0].endswith(" waits=True")


@pytest.fixture
def pace_clock(monkeypatch):
    clock = {"now": 1000.0}

    def fake_now():
        return clock["now"]

    def fake_wait(seconds):
        clock.setdefault("waits", []).append(seconds)
        clock["now"] = clock["now"] + seconds

    monkeypatch.setattr(ai.providers, "now", fake_now)
    monkeypatch.setattr(ai.providers, "rate_limit_wait", fake_wait)
    monkeypatch.setitem(ai.providers.PACE, "next_request_at", 0.0)

    # These tests check the process's own pace (test_pace.py checks the shared one).
    def no_redis(gap, longest_wait):
        raise SharedPaceUnavailable

    monkeypatch.setattr(ai.providers, "take_shared_turn", no_redis)
    return clock


def paced_provider(gap: float, responses: list) -> GeminiProvider:
    provider = provider_with(responses)
    provider.seconds_between_calls = gap
    return provider


def test_requests_are_spaced_by_the_pace(pace_clock):
    provider = paced_provider(4.0, [ok(), ok(), ok()])
    provider.complete("p", SCHEMA, timeout=30)
    provider.complete("p", SCHEMA, timeout=30)
    provider.complete("p", SCHEMA, timeout=30)
    # The first request goes at once; each next one waits for its turn.
    assert pace_clock["waits"] == [4.0, 4.0]


def test_no_pace_means_no_wait(pace_clock):
    provider = paced_provider(0.0, [ok(), ok()])
    provider.complete("p", SCHEMA, timeout=30)
    provider.complete("p", SCHEMA, timeout=30)
    assert "waits" not in pace_clock


def test_two_providers_of_one_process_share_the_pace(pace_clock):
    first = paced_provider(4.0, [ok()])
    second = paced_provider(4.0, [ok()])
    first.complete("p", SCHEMA, timeout=30)
    second.complete("p", SCHEMA, timeout=30)
    assert pace_clock["waits"] == [4.0]


def test_a_turn_later_than_the_attempt_is_busy_not_a_timeout(pace_clock):
    ai.providers.PACE["next_request_at"] = pace_clock["now"] + 50
    seen = []
    provider = provider_with([ok()], seen)
    provider.seconds_between_calls = 4.0
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete("p", SCHEMA, timeout=30)
    assert not isinstance(caught.value, ProviderTimeout)
    assert str(caught.value) == "Gemini is busy at this process's pace."
    assert seen == []


def test_a_turn_that_does_not_fit_is_not_taken(pace_clock):
    # PR 30 review: a caller that gives up must not push the queue further out.
    ai.providers.PACE["next_request_at"] = pace_clock["now"] + 50
    provider = paced_provider(4.0, [])
    for _ in range(3):
        with pytest.raises(ProviderUnavailable):
            provider.complete("p", SCHEMA, timeout=30)
    assert ai.providers.PACE["next_request_at"] == pace_clock["now"] + 50


def test_the_pace_wait_leaves_the_backup_its_time(pace_clock):
    ai.providers.PACE["next_request_at"] = pace_clock["now"] + 20
    provider = paced_provider(4.0, [ok()])
    provider.keep_for_backup_seconds = 15.0
    # 20 s of the 30 s would leave the backup less than its 15 s.
    with pytest.raises(ProviderUnavailable):
        provider.complete("p", SCHEMA, timeout=30)


def test_a_missed_turn_after_a_busy_wait_stays_the_busy_answer(pace_clock, monkeypatch):
    seen = []
    provider = provider_with([error_response(429, headers={"Retry-After": "10"}), ok()], seen)
    provider.seconds_between_calls = 4.0
    real_wait = ai.providers.rate_limit_wait

    def wait_while_others_queue(seconds):
        real_wait(seconds)
        # Other threads take every turn while this one waits out the 429.
        ai.providers.PACE["next_request_at"] = pace_clock["now"] + 100

    monkeypatch.setattr(ai.providers, "rate_limit_wait", wait_while_others_queue)
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete("p", SCHEMA, timeout=60)
    assert str(caught.value) == "Gemini rate limit (429)."
    assert len(seen) == 1


def test_the_pace_wait_comes_off_the_request_time(pace_clock, monkeypatch):
    ai.providers.PACE["next_request_at"] = pace_clock["now"] + 4
    provider = paced_provider(4.0, [])
    given = []

    async def fake_post(body, timeout):
        given.append(timeout)
        return ok()

    monkeypatch.setattr(provider, "post", fake_post)
    provider.complete("p", SCHEMA, timeout=30)
    assert given == [26.0]


def test_the_pace_comes_from_the_settings(gemini_settings):
    assert main_provider(read_settings()).seconds_between_calls == 4.0
    gemini_settings.setenv("GEMINI_SECONDS_BETWEEN_CALLS", "0")
    settings = read_settings()
    assert main_provider(settings).seconds_between_calls == 0.0
    assert backup_provider(settings).seconds_between_calls == 0.0


@pytest.mark.parametrize("value", ["-1", "61", "nan", "inf", "fast"])
def test_a_bad_pace_stops_with_a_message(gemini_settings, value):
    gemini_settings.setenv("GEMINI_SECONDS_BETWEEN_CALLS", value)
    with pytest.raises(SettingsError) as caught:
        read_settings()
    assert "GEMINI_SECONDS_BETWEEN_CALLS must be a number of seconds from 0 to 60" in str(caught.value)
    assert TEST_KEY not in str(caught.value)


# ---------- A used-up daily quota (Mac run, 2026-12-24) ----------
# The real answer: 429 RESOURCE_EXHAUSTED with a QuotaFailure naming
# GenerateRequestsPerDayPerProjectPerModel-FreeTier and a retryDelay of 16546s.


def quota_failure(quota_id: str, delay: str = "16546s") -> list:
    return [
        {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [
                {
                    "quotaMetric": "generativelanguage.googleapis.com/generate_requests",
                    "quotaId": quota_id,
                }
            ],
        },
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
    ]


DAILY_ID = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
MINUTE_ID = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"


def daily_429() -> httpx2.Response:
    return error_response(429, "RESOURCE_EXHAUSTED", details=quota_failure(DAILY_ID))


def test_a_daily_quota_429_ends_the_call_at_once(waits, caplog):
    caplog.set_level(logging.INFO, logger="ai.providers")
    seen = []
    provider = provider_with([daily_429(), ok()], seen)
    with pytest.raises(ProviderQuotaUsedUp) as caught:
        provider.complete("p", SCHEMA, timeout=120)
    assert str(caught.value) == "Gemini's daily quota is used up (429). Try again tomorrow."
    assert waits == []
    assert len(seen) == 1
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("gemini quota:"):
            lines.append(record.getMessage())
    assert lines == [f"gemini quota: model={MODEL} quota=daily retried=no"]
    assert busy_lines(caplog) == []


def test_a_daily_quota_is_refused_so_it_is_not_retried():
    assert issubclass(ProviderQuotaUsedUp, ProviderRefused)


def test_a_daily_quota_after_a_busy_wait_also_ends_the_call(waits):
    seen = []
    busy = error_response(429, headers={"Retry-After": "1"})
    provider = provider_with([busy, daily_429(), ok()], seen)
    with pytest.raises(ProviderQuotaUsedUp):
        provider.complete("p", SCHEMA, timeout=30)
    assert waits == [1]
    assert len(seen) == 2


def test_a_per_minute_quota_is_still_waited_out(waits):
    seen = []
    minute = error_response(
        429, "RESOURCE_EXHAUSTED", details=quota_failure(MINUTE_ID, delay="13s")
    )
    provider = provider_with([minute, ok()], seen)
    answer = provider.complete("p", SCHEMA, timeout=60)
    assert answer.text == GOOD_TEXT
    assert waits == [13]


@pytest.mark.parametrize(
    "details",
    [
        None,
        "not a list",
        [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": "x"}],
        [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [7]}],
        [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
          "violations": [{"quotaId": 7}]}],
        [{"@type": "type.googleapis.com/google.rpc.Other",
          "violations": [{"quotaId": DAILY_ID}]}],
    ],
)  # fmt: skip
def test_an_odd_quota_body_counts_as_an_ordinary_rate_limit(waits, details):
    response = error_response(429, details=details, headers={"Retry-After": "61"})
    with pytest.raises(ProviderUnavailable) as caught:
        provider_with([response]).complete("p", SCHEMA, timeout=120)
    assert not isinstance(caught.value, ProviderQuotaUsedUp)
    assert str(caught.value) == "Gemini rate limit (429)."


def test_a_daily_quota_on_another_status_is_not_a_quota_stop(waits):
    response = error_response(503, details=quota_failure(DAILY_ID))
    with pytest.raises(ProviderUnavailable) as caught:
        provider_with([response, response, response]).complete("p", SCHEMA, timeout=60)
    assert not isinstance(caught.value, ProviderQuotaUsedUp)


def test_the_gateway_asks_once_when_the_daily_quota_is_used_up(gemini_settings, waits):
    seen = []
    provider = provider_with([daily_429(), daily_429(), daily_429()], seen)
    with pytest.raises(ModelQuotaUsedUpError) as caught:
        generate(
            "explain_ratio", {"value": "2.33 times"}, ExplanationOutput, "case-1", "trace-1",
            provider=provider,
        )  # fmt: skip
    assert "daily quota is used up" in str(caught.value)
    assert caught.value.attempts == 1
    assert len(seen) == 1


def test_a_daily_quota_hands_over_to_the_backup(gemini_settings):
    main = provider_with([daily_429()])
    main.model = "gemini-quota-test"
    backup = provider_with([ok()])
    backup.model = "gemini-quota-backup"
    failover = FailoverProvider(main, backup, 30, 30)
    answer = failover.complete("p", SCHEMA, timeout=30)
    assert answer.from_backup is True
