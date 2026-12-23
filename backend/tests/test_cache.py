"""The answer cache and the daily case budget (spec 11b, R1 to R6, R9, R11).

These tests use the real Redis of the tests (database 3, see conftest.py). Each test
uses new case ids, and its keys are removed afterwards."""

import logging
import os
import uuid

import pytest

import ai.cache
import ai.providers
import ai.gateway
from ai.cache import (
    cache_key,
    case_prefix,
    clear_case_cache,
    read_cached,
    store,
    tokens_used_today,
)
from ai.explanations import ExplanationOutput
from ai.gateway import CaseBudgetExceededError, generate
from ai.providers import FailoverProvider, MockProvider, Provider, ProviderAnswer
from ai.settings import SettingsError, read_settings

GOOD = '{"explanation": "The current ratio is 2.33 times."}'
OTHER = '{"explanation": "The current ratio of 2.33 times is within the limit."}'
REAL_REDIS_URL = os.environ["REDIS_URL"]
DATA = {"company_name": "Dubai Star Trading LLC", "value": "2.33 times"}


class Counting(Provider):
    """Answers every call with the same text, and counts the calls."""

    name = "counting"
    model = "counting-model"

    def __init__(self, text: str = GOOD, tokens_in: int = 100, tokens_out: int = 20):
        self.text = text
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.calls = 0

    def complete(self, prompt, schema, timeout, attempt=1, **limits) -> ProviderAnswer:
        self.calls = self.calls + 1
        return ProviderAnswer(
            text=self.text, tokens_in=self.tokens_in, tokens_out=self.tokens_out, model=self.model
        )


# The cache on, no budget, waits skipped; every key of the test's cases removed after.
@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "on")
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "")
    monkeypatch.setattr(ai.gateway, "wait", no_wait)
    cases = []
    yield cases
    # The test may have pointed REDIS_URL at a closed port; clean up on the real one.
    monkeypatch.setenv("REDIS_URL", REAL_REDIS_URL)
    for case_id in cases:
        clear_case_cache(case_id)
        ai.cache.cache_client().delete(ai.cache.budget_key(case_id))


def no_wait(seconds: float) -> None:
    return None


def new_case(cases: list) -> str:
    case_id = "test-cache-" + uuid.uuid4().hex
    cases.append(case_id)
    return case_id


def ask(provider, case_id: str, check=None, guard=None, cache=True):
    return generate(
        "explain_ratio", DATA, ExplanationOutput, case_id, "trace-1",
        check=check, guard=guard, provider=provider, cache=cache,
    )  # fmt: skip


# ---------- Settings (R1) ----------


def test_the_defaults(monkeypatch):
    for name in ["LLM_CACHE", "LLM_CACHE_TTL_SECONDS", "CASE_DAILY_TOKEN_BUDGET"]:
        monkeypatch.delenv(name, raising=False)
    # load_dotenv is not called again here, so the defaults are read.
    settings = read_settings()
    assert settings.cache_on is True
    assert settings.cache_ttl_seconds == 86_400
    assert settings.case_daily_token_budget == 1_000_000


def test_an_empty_budget_means_none(monkeypatch):
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "")
    assert read_settings().case_daily_token_budget is None


@pytest.mark.parametrize("value", ["yes", "ON", "", "1"])
def test_a_bad_cache_switch_is_refused(monkeypatch, value):
    monkeypatch.setenv("LLM_CACHE", value)
    with pytest.raises(SettingsError, match="LLM_CACHE"):
        read_settings()


@pytest.mark.parametrize("value", ["0", "-5", "604801", "1.5", "day", "", "١٠", "½"])
def test_a_bad_ttl_is_refused(monkeypatch, value):
    monkeypatch.setenv("LLM_CACHE_TTL_SECONDS", value)
    with pytest.raises(SettingsError, match="LLM_CACHE_TTL_SECONDS"):
        read_settings()


@pytest.mark.parametrize("value", ["0", "-1", "100000001", "2e5", "lots", "١٠"])
def test_a_bad_budget_is_refused(monkeypatch, value):
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", value)
    with pytest.raises(SettingsError, match="CASE_DAILY_TOKEN_BUDGET"):
        read_settings()


def test_the_tests_run_without_cache_and_budget():
    assert os.environ["LLM_CACHE"] == "off"
    assert os.environ["CASE_DAILY_TOKEN_BUDGET"] == ""


# ---------- The key (R2, R5) ----------


def key_for(case_id, provider, text="prompt", answer_tokens=None):
    return cache_key(case_id, "explain_ratio v1", text, ExplanationOutput, provider,
                     answer_tokens, None)


def test_the_key_starts_with_a_hash_of_the_case():
    provider = Counting()
    key = key_for("case-a", provider)
    assert key.startswith(case_prefix("case-a"))
    assert "case-a" not in key


def test_two_cases_never_share_a_key():
    provider = Counting()
    assert key_for("case-a", provider) != key_for("case-b", provider)


def test_a_case_id_with_glob_characters_cannot_match_another_case():
    assert not case_prefix("case-a").startswith(case_prefix("case-*"))
    assert "*" not in case_prefix("case-*")


def test_everything_that_changes_an_answer_changes_the_key():
    provider = Counting()
    first = key_for("case-a", provider)
    assert key_for("case-a", provider, text="other prompt") != first
    assert key_for("case-a", provider, answer_tokens=700) != first
    assert key_for("case-a", MockProvider("normal")) != key_for("case-a", MockProvider("slow"))


def test_a_failover_key_uses_the_main_model_and_its_url():
    main = MockProvider("normal")
    backup = Counting()
    wrapped = FailoverProvider(main, backup, 30, 30)
    assert ai.cache.provider_key(wrapped) == "mock/mock#mode=normal"


# ---------- The cache in generate() (R3, R4, R6) ----------


def test_a_repeated_call_is_answered_from_the_cache(cache_on, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    case_id = new_case(cache_on)
    provider = Counting()
    first = ask(provider, case_id)
    second = ask(provider, case_id)
    assert provider.calls == 1
    assert first.cached is False
    assert second.cached is True
    assert second.output == first.output
    assert second.model == "counting-model"
    assert second.attempts == 0
    assert second.tokens_in == 0 and second.tokens_out == 0
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("model cache:"):
            lines.append(record.getMessage())
    assert lines == [
        f"model cache: result=miss prompt=explain_ratio v1 case_id={case_id} trace_id=trace-1",
        f"model cache: result=stored prompt=explain_ratio v1 case_id={case_id} trace_id=trace-1",
        f"model cache: result=hit prompt=explain_ratio v1 case_id={case_id} trace_id=trace-1",
    ]
    for line in lines:
        assert "2.33" not in line


def test_another_case_never_gets_the_answer(cache_on):
    provider = Counting()
    ask(provider, new_case(cache_on))
    result = ask(provider, new_case(cache_on))
    assert result.cached is False
    assert provider.calls == 2


def test_without_cache_true_nothing_is_cached(cache_on):
    case_id = new_case(cache_on)
    provider = Counting()
    ask(provider, case_id, cache=False)
    ask(provider, case_id, cache=False)
    assert provider.calls == 2


def test_with_the_cache_off_nothing_is_cached(cache_on, monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "off")
    case_id = new_case(cache_on)
    provider = Counting()
    ask(provider, case_id)
    ask(provider, case_id)
    assert provider.calls == 2


def test_a_backup_answer_is_not_stored(cache_on):
    class Backup(Counting):
        def complete(self, *arguments, **limits):
            answer = super().complete(*arguments, **limits)
            answer.from_backup = True
            return answer

    case_id = new_case(cache_on)
    provider = Backup()
    ask(provider, case_id)
    ask(provider, case_id)
    assert provider.calls == 2


def test_a_refused_answer_is_not_stored(cache_on):
    case_id = new_case(cache_on)
    provider = Counting()

    def always_refuse(output):
        return ["broke a rule"]

    with pytest.raises(ai.gateway.ModelOutputError):
        ask(provider, case_id, guard=always_refuse)
    calls = provider.calls
    ask(provider, case_id)
    assert provider.calls == calls + 1


def test_a_cached_answer_that_fails_todays_guard_is_deleted(cache_on, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    case_id = new_case(cache_on)
    provider = Counting()
    ask(provider, case_id)
    seen = []

    def refuse_once(output):
        seen.append(output)
        if len(seen) == 1:
            return ["a new rule"]
        return []

    result = ask(provider, case_id, guard=refuse_once)
    assert result.cached is False
    assert provider.calls == 2
    assert any("result=rejected" in record.getMessage() for record in caplog.records)


def test_a_cached_answer_that_fails_todays_check_is_deleted(cache_on):
    case_id = new_case(cache_on)
    provider = Counting()
    ask(provider, case_id)
    seen = []

    def check_once(output):
        seen.append(output)
        if len(seen) == 1:
            return ["9.99"]
        return []

    assert ask(provider, case_id, check=check_once).cached is False
    assert provider.calls == 2


def test_a_cached_value_of_the_wrong_shape_is_deleted(cache_on):
    case_id = new_case(cache_on)
    provider = Counting()
    ask(provider, case_id)
    key = key_for_call(case_id, provider)
    store(key, {"output": {"wrong": 1}, "model": "x", "prompt_version": "y"}, 60)
    assert ask(provider, case_id).cached is False
    assert read_cached(key)["output"] == {"explanation": "The current ratio is 2.33 times."}


def key_for_call(case_id, provider):
    from ai.prompts import build_prompt, load_prompt

    prompt = load_prompt("explain_ratio")
    text = build_prompt(prompt, DATA)
    return cache_key(case_id, prompt.label, text, ExplanationOutput, provider, None, None)


# ---------- Clearing a case (R2) ----------


def test_clear_case_cache_removes_only_that_case(cache_on):
    case_a = new_case(cache_on)
    case_b = new_case(cache_on)
    provider = Counting()
    ask(provider, case_a)
    ask(provider, case_b)
    assert clear_case_cache(case_a) == 1
    assert ask(provider, case_a).cached is False
    assert ask(provider, case_b).cached is True


# ---------- The budget (R9) ----------


def test_the_budget_stops_new_attempts(cache_on, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="ai.gateway")
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "200")
    case_id = new_case(cache_on)
    provider = Counting(tokens_in=100, tokens_out=20)
    ask(provider, case_id, cache=False)
    assert tokens_used_today(case_id) == 120
    ask(provider, case_id, cache=False)
    assert tokens_used_today(case_id) == 240
    with pytest.raises(CaseBudgetExceededError, match="daily model budget"):
        ask(provider, case_id, cache=False)
    assert provider.calls == 2
    lines = [record.getMessage() for record in caplog.records]
    assert f"case budget: used=240 budget=200 case_id={case_id}" in lines


def test_a_budget_error_is_a_model_unavailable_error():
    assert issubclass(CaseBudgetExceededError, ai.gateway.ModelUnavailableError)


def test_one_case_over_budget_does_not_stop_another(cache_on, monkeypatch):
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "100")
    case_a = new_case(cache_on)
    case_b = new_case(cache_on)
    provider = Counting()
    ask(provider, case_a, cache=False)
    with pytest.raises(CaseBudgetExceededError):
        ask(provider, case_a, cache=False)
    assert ask(provider, case_b, cache=False).output is not None


def test_a_cached_answer_still_comes_over_budget(cache_on, monkeypatch):
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "100")
    case_id = new_case(cache_on)
    provider = Counting()
    ask(provider, case_id)
    result = ask(provider, case_id)
    assert result.cached is True
    assert provider.calls == 1


def test_no_budget_reads_and_adds_nothing(cache_on, monkeypatch):
    case_id = new_case(cache_on)
    called = []

    def counting_read(case_id):
        called.append(case_id)
        return 0

    monkeypatch.setattr(ai.cache, "tokens_used_today", counting_read)
    ask(Counting(), case_id, cache=False)
    assert called == []
    assert ai.cache.cache_client().get(ai.cache.budget_key(case_id)) is None


def test_the_counter_expires(cache_on, monkeypatch):
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "1000")
    case_id = new_case(cache_on)
    ask(Counting(), case_id, cache=False)
    seconds = ai.cache.cache_client().ttl(ai.cache.budget_key(case_id))
    assert 0 < seconds <= 172_800


# ---------- Redis down (R2) ----------


def test_redis_down_never_stops_a_call(cache_on, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="ai.cache")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:9/0")
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "10")
    case_id = new_case(cache_on)
    provider = Counting()
    for number in range(3):
        assert ask(provider, case_id).output is not None
    assert provider.calls == 3
    warnings = []
    for record in caplog.records:
        if record.getMessage().startswith("model cache: redis unavailable"):
            warnings.append(record.getMessage())
    assert len(warnings) > 0
    assert clear_case_cache(case_id) == 0


# ---------- Verifier findings V1 and V2 ----------


class Down(Provider):
    """A main model that refuses every call."""

    name = "down"
    model = "down-model"
    url = "http://127.0.0.1:9"

    def complete(self, prompt, schema, timeout, attempt=1, **limits) -> ProviderAnswer:
        raise ai.providers.ProviderUnavailable("connection refused")


def test_a_real_failover_backup_answer_is_not_stored(cache_on):
    # V1: FailoverProvider itself marks the backup's answer, not a fake.
    case_id = new_case(cache_on)
    backup = Counting()
    wrapped = FailoverProvider(Down(), backup, 30, 30)
    first = ask(wrapped, case_id)
    second = ask(wrapped, case_id)
    assert first.cached is False and second.cached is False
    assert backup.calls == 2


def test_the_budget_is_checked_before_every_attempt(cache_on, monkeypatch):
    # V2: attempt 1 brings the case over the budget with a bad answer; attempt 2 is
    # never started.
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "100")
    case_id = new_case(cache_on)
    provider = Counting(text="not json", tokens_in=100, tokens_out=20)
    with pytest.raises(CaseBudgetExceededError):
        ask(provider, case_id, cache=False)
    assert provider.calls == 1
