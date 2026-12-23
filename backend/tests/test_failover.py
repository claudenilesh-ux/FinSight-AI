"""Model failover (spec 11a): settings, get_provider, FailoverProvider, the gateway's log
line and one route end to end. The breaker itself is tested in test_breaker.py."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ai.gateway
import ai.providers
from ai.breaker import CLOSED, OPEN, set_breaker_clock
from ai.explanations import ExplanationOutput
from ai.gateway import generate
from ai.providers import (
    FailoverProvider,
    MockProvider,
    OllamaProvider,
    Provider,
    ProviderAnswer,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
    get_provider,
    provider_label,
)
from ai.settings import SettingsError, read_settings
from test_explanations import dubai_star_case, explain

BACKEND = Path(__file__).resolve().parent.parent
GOOD = '{"explanation": "The current ratio is 2.33 times."}'
DATA = {"company_name": "Dubai Star Trading LLC", "value": "2.33 times"}
DEAD_URL = "http://127.0.0.1:9"


class FakeClock:
    def __init__(self):
        self.time = 500.0

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.time = self.time + seconds


# The gateway's waits, the wrapper's time and every breaker use one fake clock.
@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(ai.gateway, "now", fake.now)
    monkeypatch.setattr(ai.gateway, "wait", fake.wait)
    monkeypatch.setattr(ai.providers, "now", fake.now)
    set_breaker_clock(fake.now)
    yield fake
    import time

    set_breaker_clock(time.monotonic)


class Fake(Provider):
    """Answers with the planned steps in order: an exception to raise, or "good".
    seconds is how long each call takes on the fake clock."""

    def __init__(self, name: str, steps: list, clock: FakeClock | None = None, seconds=0.0):
        self.name = name
        self.model = name + "-model"
        self.steps = steps
        self.clock = clock
        self.seconds = seconds
        self.calls = 0
        self.timeouts = []

    def complete(self, prompt, schema, timeout, attempt=1, **limits) -> ProviderAnswer:
        self.calls = self.calls + 1
        self.timeouts.append(timeout)
        if self.clock is not None:
            self.clock.time = self.clock.time + self.seconds
        step = self.steps[min(self.calls, len(self.steps)) - 1]
        if isinstance(step, BaseException):
            raise step
        return ProviderAnswer(text=GOOD, tokens_in=10, tokens_out=5, model=self.model)


def wrap(main, backup) -> FailoverProvider:
    return FailoverProvider(main, backup, cooldown_seconds=30, full_timeout_seconds=30)


def ask(provider, timeout=30.0) -> ProviderAnswer:
    return provider.complete("prompt", {}, timeout)


# ---------- Settings (R1, R2) ----------


def set_env(monkeypatch, values: dict) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_no_backup_is_the_default(monkeypatch):
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    settings = read_settings()
    assert settings.fallback_provider == ""
    assert settings.breaker_cooldown_seconds == 30


@pytest.mark.parametrize("value", ["openai", "Mock", " mock", "none"])
def test_an_unknown_backup_is_refused(monkeypatch, value):
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", value)
    with pytest.raises(SettingsError, match="LLM_FALLBACK_PROVIDER"):
        read_settings()


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "soon"])
def test_a_bad_cool_down_is_refused(monkeypatch, value):
    monkeypatch.setenv("LLM_BREAKER_COOLDOWN_SECONDS", value)
    with pytest.raises(SettingsError, match="LLM_BREAKER_COOLDOWN_SECONDS"):
        read_settings()


@pytest.mark.parametrize("value", ["", "x" * 101])
def test_a_bad_backup_model_name_is_refused(monkeypatch, value):
    monkeypatch.setenv("OLLAMA_FALLBACK_MODEL", value)
    with pytest.raises(SettingsError, match="OLLAMA_FALLBACK_MODEL"):
        read_settings()


def test_the_backup_url_defaults_to_the_main_url(monkeypatch):
    set_env(monkeypatch, {"OLLAMA_URL": "http://box:11434", "OLLAMA_FALLBACK_URL": ""})
    assert read_settings().ollama_fallback_url == "http://box:11434"


SAME = "LLM_FALLBACK_PROVIDER must be a different model from LLM_PROVIDER."


def test_mock_with_mock_is_refused(monkeypatch):
    set_env(monkeypatch, {"LLM_PROVIDER": "mock", "LLM_FALLBACK_PROVIDER": "mock"})
    with pytest.raises(SettingsError, match=SAME):
        read_settings()


@pytest.mark.parametrize("fallback_url", ["", "http://box:11434", "http://box:11434/"])
def test_the_same_ollama_model_at_the_same_url_is_refused(monkeypatch, fallback_url):
    set_env(monkeypatch, {
        "LLM_PROVIDER": "ollama", "OLLAMA_URL": "http://box:11434", "OLLAMA_MODEL": "llama3.2:3b",
        "LLM_FALLBACK_PROVIDER": "ollama", "OLLAMA_FALLBACK_MODEL": "llama3.2:3b",
        "OLLAMA_FALLBACK_URL": fallback_url,
    })  # fmt: skip
    with pytest.raises(SettingsError, match=SAME):
        read_settings()


def test_another_ollama_model_is_accepted(monkeypatch):
    set_env(monkeypatch, {
        "LLM_PROVIDER": "ollama", "OLLAMA_MODEL": "llama3.2:3b",
        "LLM_FALLBACK_PROVIDER": "ollama", "OLLAMA_FALLBACK_MODEL": "qwen2.5:3b",
    })  # fmt: skip
    assert read_settings().ollama_fallback_model == "qwen2.5:3b"


def test_the_same_model_on_another_server_is_accepted(monkeypatch):
    set_env(monkeypatch, {
        "LLM_PROVIDER": "ollama", "OLLAMA_URL": "http://localhost:11434",
        "OLLAMA_MODEL": "llama3.2:3b", "LLM_FALLBACK_PROVIDER": "ollama",
        "OLLAMA_FALLBACK_MODEL": "llama3.2:3b", "OLLAMA_FALLBACK_URL": "http://127.0.0.1:11434",
    })  # fmt: skip
    assert read_settings().ollama_fallback_url == "http://127.0.0.1:11434"


# ---------- get_provider (R3) ----------


def test_without_a_backup_get_provider_is_the_plain_model(monkeypatch):
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    assert type(get_provider()) is MockProvider


def test_with_a_backup_get_provider_wraps_both(monkeypatch):
    set_env(monkeypatch, {
        "LLM_PROVIDER": "ollama", "OLLAMA_URL": DEAD_URL, "LLM_FALLBACK_PROVIDER": "mock",
        "LLM_MOCK_MODE": "broken_json",
    })  # fmt: skip
    provider = get_provider()
    assert isinstance(provider, FailoverProvider)
    assert isinstance(provider.main, OllamaProvider)
    # A mock backup always answers normally, whatever LLM_MOCK_MODE says.
    assert isinstance(provider.backup, MockProvider)
    assert provider.backup.mode == "normal"


def test_an_ollama_backup_uses_its_own_model_and_url(monkeypatch):
    set_env(monkeypatch, {
        "LLM_PROVIDER": "mock", "LLM_FALLBACK_PROVIDER": "ollama",
        "OLLAMA_FALLBACK_MODEL": "qwen2.5:3b", "OLLAMA_FALLBACK_URL": "http://other:1/",
    })  # fmt: skip
    provider = get_provider()
    assert provider.backup.model == "qwen2.5:3b"
    assert provider_label(provider.backup) == "ollama/qwen2.5:3b@http://other:1"


def test_two_wrappers_share_one_breaker(clock):
    main = Fake("main", [ProviderUnavailable("down")])
    backup = Fake("backup", ["good"])
    for number in range(3):
        ask(wrap(main, backup))
    assert wrap(main, backup).main_breaker.state == OPEN


# ---------- FailoverProvider (R7, R8) ----------


def test_a_working_main_model_answers(clock):
    main = Fake("main", ["good"])
    backup = Fake("backup", ["good"])
    answer = ask(wrap(main, backup))
    assert answer.provider == "main"
    assert backup.calls == 0


@pytest.mark.parametrize(
    "error", [ProviderUnavailable("down"), ProviderRefused("404"), KeyError("bug")]
)
def test_an_error_is_answered_by_the_backup_in_the_same_call(clock, caplog, error):
    caplog.set_level(logging.WARNING, logger="ai.providers")
    main = Fake("main", [error])
    backup = Fake("backup", ["good"])
    answer = ask(wrap(main, backup))
    assert answer.provider == "backup"
    assert answer.model == "backup-model"
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 1
    assert lines[0].startswith("model failover: from=main/main-model to=backup/backup-model")


def test_the_reasons_in_the_failover_line(clock, caplog):
    caplog.set_level(logging.WARNING, logger="ai.providers")
    for error in [ProviderUnavailable("x"), ProviderRefused("x"), KeyError("x")]:
        ask(wrap(Fake("m" + type(error).__name__, [error]), Fake("backup", ["good"])))
    reasons = []
    for record in caplog.records:
        reasons.append(record.getMessage().split("reason=")[1])
    assert reasons == ["unavailable", "refused", "unexpected"]


def test_the_backup_gets_only_the_time_that_is_left(clock):
    main = Fake("main", [ProviderUnavailable("5xx")], clock, seconds=25)
    backup = Fake("backup", ["good"])
    ask(wrap(main, backup), timeout=29)
    assert backup.timeouts == [pytest.approx(4)]


def test_no_time_left_raises_the_main_error(clock):
    main = Fake("main", [ProviderUnavailable("5xx")], clock, seconds=30)
    backup = Fake("backup", ["good"])
    with pytest.raises(ProviderUnavailable, match="5xx"):
        ask(wrap(main, backup), timeout=29)
    assert backup.calls == 0


def test_a_full_timeout_opens_the_breaker_without_asking_the_backup(clock):
    main = Fake("main", [ProviderTimeout("slow")])
    backup = Fake("backup", ["good"])
    provider = wrap(main, backup)
    with pytest.raises(ProviderTimeout):
        ask(provider, timeout=30)
    assert backup.calls == 0
    assert provider.main_breaker.state == OPEN
    # The next call goes straight to the backup.
    assert ask(wrap(main, backup)).provider == "backup"
    assert main.calls == 1


def test_a_timeout_cut_short_by_the_deadline_is_an_ordinary_failure(clock):
    main = Fake("main", [ProviderTimeout("slow")])
    backup = Fake("backup", ["good"])
    provider = wrap(main, backup)
    with pytest.raises(ProviderTimeout):
        ask(provider, timeout=7)
    assert provider.main_breaker.state == CLOSED
    assert provider.main_breaker.failures == 1


def test_the_trial_is_recorded_even_for_a_base_exception(clock):
    class Stopped(BaseException):
        pass

    main = Fake("main", [ProviderUnavailable("down")])
    backup = Fake("backup", ["good"])
    for number in range(3):
        ask(wrap(main, backup))
    clock.time = clock.time + 30
    main.steps = [Stopped()]
    main.calls = 0
    provider = wrap(main, backup)
    with pytest.raises(Stopped):
        ask(provider)
    # Not stuck half-open: open again, and after the cool-down another trial may run.
    assert provider.main_breaker.state == OPEN
    clock.time = clock.time + 30
    assert provider.main_breaker.allow()


def test_both_open_raises_at_once_without_asking_either(clock):
    main = Fake("main", [ProviderUnavailable("down")])
    backup = Fake("backup", [ProviderUnavailable("down too")])
    for number in range(3):
        with pytest.raises(ProviderUnavailable):
            ask(wrap(main, backup))
    main_calls = main.calls
    backup_calls = backup.calls
    with pytest.raises(ProviderUnavailable, match="no model is available"):
        ask(wrap(main, backup))
    assert main.calls == main_calls
    assert backup.calls == backup_calls


def test_a_failing_backup_raises_its_own_error(clock):
    main = Fake("main", [ProviderUnavailable("down")])
    backup = Fake("backup", [ProviderTimeout("backup slow")])
    with pytest.raises(ProviderTimeout, match="backup slow"):
        ask(wrap(main, backup))


def test_main_refused_then_backup_unavailable_is_retried_by_the_gateway(clock):
    # Before spec 11a a refusal stopped the call at once. Now the gateway sees the
    # backup's ProviderUnavailable and tries again; the retries go to the backup.
    main = Fake("main", [ProviderRefused("404 model not found")])
    backup = Fake("backup", [ProviderUnavailable("down"), "good"])
    result = generate(
        "explain_ratio", DATA, ExplanationOutput, "case-1", "trace-1", provider=wrap(main, backup)
    )
    assert result.model == "backup-model"
    assert result.attempts == 2


def test_bad_json_from_the_main_model_does_not_count_as_a_failure(clock):
    class BrokenJson(Fake):
        def complete(self, prompt, schema, timeout, attempt=1, **limits):
            self.calls = self.calls + 1
            return ProviderAnswer(text="not json", tokens_in=1, tokens_out=1, model=self.model)

    main = BrokenJson("main", [])
    backup = Fake("backup", ["good"])
    provider = wrap(main, backup)
    with pytest.raises(ai.gateway.ModelOutputError):
        generate("explain_ratio", DATA, ExplanationOutput, "case-1", "trace-1", provider=provider)
    assert main.calls == 3
    assert backup.calls == 0
    assert provider.main_breaker.state == CLOSED


# ---------- The gateway's log line (R9) ----------


def test_the_model_call_line_names_the_model_that_answered(clock, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    main = Fake("main", [ProviderTimeout("slow")])
    backup = Fake("backup", ["good"])
    generate("explain_ratio", DATA, ExplanationOutput, "case-1", "trace-1",
             provider=wrap(main, backup))
    lines = []
    for record in caplog.records:
        if record.name == "ai.gateway":
            lines.append(record.getMessage())
    assert len(lines) == 2
    assert "provider=failover model=main-model" in lines[0]
    assert "result=timeout" in lines[0]
    assert "provider=backup model=backup-model" in lines[1]
    assert "result=ok" in lines[1]


# ---------- One route, end to end (R12) ----------


def test_a_dead_main_model_still_explains_ten_ratios(monkeypatch, caplog, process_now):
    caplog.set_level(logging.WARNING, logger="ai.providers")
    case_id = dubai_star_case(process_now)
    set_env(monkeypatch, {
        "LLM_PROVIDER": "ollama", "OLLAMA_URL": DEAD_URL, "LLM_FALLBACK_PROVIDER": "mock",
    })  # fmt: skip
    monkeypatch.setattr(ai.gateway, "wait", no_wait)
    for number in range(10):
        answer = explain(case_id, "current_ratio").json()
        assert answer["status"] == "ok", answer
        assert answer["model"] == "mock"
    lines = [record.getMessage() for record in caplog.records]
    failovers = [line for line in lines if line.startswith("model failover:")]
    opened = [line for line in lines if "to=open" in line]
    assert len(failovers) == 3
    assert opened == [
        "circuit breaker: model=ollama/llama3.2:3b@http://127.0.0.1:9 "
        "from=closed to=open failures=3"
    ]


def test_without_a_backup_a_dead_model_is_unavailable(monkeypatch, process_now):
    case_id = dubai_star_case(process_now)
    set_env(monkeypatch, {"LLM_PROVIDER": "ollama", "OLLAMA_URL": DEAD_URL})
    monkeypatch.setattr(ai.gateway, "wait", no_wait)
    answer = explain(case_id, "current_ratio").json()
    assert answer["status"] == "unavailable"
    assert answer["reason"] == "The language model could not be reached."


def no_wait(seconds: float) -> None:
    return None


# ---------- The tests never get a backup from .env (R15) ----------


def test_conftest_empties_a_backup_set_in_the_environment():
    environment = dict(os.environ)
    environment["LLM_PROVIDER"] = "mock"
    environment["LLM_FALLBACK_PROVIDER"] = "mock"
    code = (
        "import sys; sys.path.insert(0, 'tests'); import conftest; "
        "from ai.settings import read_settings; print(repr(read_settings().fallback_provider))"
    )
    finished = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert finished.returncode == 0, finished.stderr[-2000:]
    assert finished.stdout.strip().endswith("''")


def test_the_evals_give_every_server_no_backup():
    run_py = (BACKEND.parent / "evals" / "run.py").read_text()
    assert 'env["LLM_FALLBACK_PROVIDER"] = ""' in run_py
    assert 'os.environ["LLM_FALLBACK_PROVIDER"] = ""' in run_py
