# The failover suite (spec 11a): a main model that stops, a backup that answers, and a
# circuit breaker that stops asking the main model until it may be back.
#
# It runs in this process, like the judge: no API, no worker, no database. The clock is
# a fake one (the gateway's waits and the breakers' cool-down), so it takes a second or
# two. run.py's run_failover_suite runs it:
#
#     state = failover.FailoverState()
#     results = run_rows(failover.ROWS, None, state)
#     state.restore()
#     failover.finish_suite(state, results)
#
# The rows, in order (spec 11a, Evals):
#   F1 dead_main      main = Ollama on a closed port: 10 calls, all answered by the mock
#   F2 hanging_main   main = a model that always times out: 5 calls, all answered
#   F3 recovery       main fails until its breaker opens; after the cool-down it is back
#
# Expected values are worked out by hand in the spec, never copied from a run.

import logging
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import metrics  # noqa: E402
import ai.gateway  # noqa: E402
import ai.providers  # noqa: E402
from ai.breaker import set_breaker_clock  # noqa: E402
from ai.explanations import ExplanationOutput  # noqa: E402
from ai.gateway import generate  # noqa: E402
from ai.providers import (  # noqa: E402
    FailoverProvider,
    MockProvider,
    OllamaProvider,
    Provider,
    ProviderAnswer,
    ProviderTimeout,
    ProviderUnavailable,
)

SUITE = "failover"
# What the explanation prompt gets for one ratio (as ai/explanations.py build_data makes
# it), so the mock backup answers as it does in the app.
DATA = {
    "company_name": "Dubai Star Trading LLC",
    "ratio": "current_ratio",
    "question": "Can the company pay its bills due within a year?",
    "formula": "current assets / current liabilities",
    "value": "2.33 times",
    "unit": "times",
    "limit": "At least 1.20 times",
    "result_against_limit": "Within limit",
    "figures": [],
}
GOOD = '{"explanation": "The current ratio is 2.33 times."}'
# Nothing listens on port 9 (the "discard" port is never served on a normal computer).
DEAD_OLLAMA_URL = "http://127.0.0.1:9"
COOLDOWN_SECONDS = 30.0
FULL_TIMEOUT_SECONDS = 30.0


class FakeClock:
    """The time for the gateway and the breakers. A wait moves it on at once."""

    def __init__(self):
        self.time = 1000.0

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.time = self.time + seconds


class HangingMain(Provider):
    """A main model that never answers in time: each call uses its whole timeout."""

    name = "hanging"
    model = "hanging-model"

    def __init__(self, clock: FakeClock):
        self.clock = clock
        self.calls = 0

    def complete(self, prompt, schema, timeout, attempt=1, **limits) -> ProviderAnswer:
        self.calls = self.calls + 1
        self.clock.time = self.clock.time + timeout
        raise ProviderTimeout(f"no answer within {timeout:.1f} s")


class SwitchableMain(Provider):
    """A main model that is down until `up` is set, then answers well."""

    name = "switchable"
    model = "switchable-model"
    url = "http://127.0.0.1:9"

    def __init__(self):
        self.up = False
        self.calls = 0

    def complete(self, prompt, schema, timeout, attempt=1, **limits) -> ProviderAnswer:
        self.calls = self.calls + 1
        if not self.up:
            raise ProviderUnavailable("connection refused")
        return ProviderAnswer(text=GOOD, tokens_in=100, tokens_out=10, model=self.model)


class CountingOllama(OllamaProvider):
    """The real Ollama provider, counting how often it is asked."""

    def __init__(self, url: str, model: str):
        super().__init__(url, model)
        self.calls = 0

    def complete(self, *arguments, **limits) -> ProviderAnswer:
        self.calls = self.calls + 1
        return super().complete(*arguments, **limits)


class LogLines(logging.Handler):
    """Keeps the WARNING lines of ai.providers (failover and breaker lines)."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.lines = []

    def emit(self, record) -> None:
        self.lines.append(record.getMessage())


class FailoverState:
    def __init__(self):
        self.clock = FakeClock()
        self.log = LogLines()
        self.calls_to_open_main = 0
        self.rows_passed = 0
        # The gateway sizes each attempt from these two settings; the rows' numbers are
        # worked out for 30 and 60, whatever .env says (PR 22 review). Given values,
        # never removed, so load_dotenv cannot bring .env's back.
        self.saved_env = {}
        for name, value in [("LLM_TIMEOUT_SECONDS", "30"), ("LLM_DEADLINE_SECONDS", "60")]:
            self.saved_env[name] = os.environ.get(name)
            os.environ[name] = value
        # The fake clock for the gateway's waits and every breaker made from now on.
        self.saved_now = ai.gateway.now
        self.saved_wait = ai.gateway.wait
        self.saved_provider_now = ai.providers.now
        ai.gateway.now = self.clock.now
        ai.gateway.wait = self.clock.wait
        ai.providers.now = self.clock.now
        set_breaker_clock(self.clock.now)
        logger = logging.getLogger("ai.providers")
        logger.addHandler(self.log)
        if logger.level == logging.NOTSET or logger.level > logging.WARNING:
            logger.setLevel(logging.WARNING)

    def restore(self) -> None:
        for name, value in self.saved_env.items():
            if value is None:
                # It was not set before this suite: leave it unset again.
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        ai.gateway.now = self.saved_now
        ai.gateway.wait = self.saved_wait
        ai.providers.now = self.saved_provider_now
        set_breaker_clock(ai.providers.time.monotonic)
        logging.getLogger("ai.providers").removeHandler(self.log)

    def lines_with(self, text: str) -> list[str]:
        found = []
        for line in self.log.lines:
            if text in line:
                found.append(line)
        return found


def ask(provider: Provider) -> bool:
    try:
        generate("explain_ratio", DATA, ExplanationOutput, "case-failover", "trace-failover",
                 provider=provider)
    except Exception:
        return False
    return True


def make_failover(main: Provider) -> FailoverProvider:
    return FailoverProvider(main, MockProvider("normal"), COOLDOWN_SECONDS, FULL_TIMEOUT_SECONDS)


def dead_main(api, state: FailoverState) -> None:
    """F1 a main model that refuses every connection: 10 of 10 answered by the backup"""
    main = CountingOllama(DEAD_OLLAMA_URL, "llama3.2:3b")
    answered = 0
    calls_while_open = 0
    for number in range(1, 11):
        provider = make_failover(main)
        calls_before = main.calls
        breaker_was_open = provider.main_breaker.state == "open"
        if ask(provider):
            answered = answered + 1
        if breaker_was_open:
            calls_while_open = calls_while_open + (main.calls - calls_before)
    state.calls_to_open_main = state.calls_to_open_main + calls_while_open
    metrics.record(metrics.share(SUITE, "answered_with_dead_main", answered, 10, pass_mark=1.0))
    assert answered == 10, f"{answered} of 10 answered"
    # Calls 1 to 3 reach the main model; the third failure opens its breaker.
    assert main.calls == 3, f"the dead main model was asked {main.calls} times, not 3"
    assert calls_while_open == 0
    assert len(state.lines_with("to=open")) == 1
    assert len(state.lines_with("model failover:")) == 3


def hanging_main(api, state: FailoverState) -> None:
    """F2 a main model that always times out: 5 of 5 answered, the main asked once"""
    main = HangingMain(state.clock)
    answered = 0
    calls_while_open = 0
    for number in range(1, 6):
        provider = make_failover(main)
        calls_before = main.calls
        breaker_was_open = provider.main_breaker.state == "open"
        if ask(provider):
            answered = answered + 1
        if breaker_was_open:
            calls_while_open = calls_while_open + (main.calls - calls_before)
    state.calls_to_open_main = state.calls_to_open_main + calls_while_open
    metrics.record(metrics.share(SUITE, "answered_with_hanging_main", answered, 5, pass_mark=1.0))
    assert answered == 5, f"{answered} of 5 answered"
    # Call 1: attempt 1 times out (a full timeout opens the breaker), attempt 2 is the backup.
    assert main.calls == 1, f"the hanging main model was asked {main.calls} times, not 1"
    assert calls_while_open == 0


def recovery(api, state: FailoverState) -> None:
    """F3 after the cool-down, one trial call closes the breaker and the main answers"""
    main = SwitchableMain()
    # Three failures open the breaker.
    for number in range(1, 4):
        assert ask(make_failover(main))
    assert make_failover(main).main_breaker.state == "open"
    opened_lines = len(state.lines_with("model=switchable/switchable-model@http://127.0.0.1:9 from=closed to=open"))

    # The main model is back, and the cool-down passes.
    main.up = True
    state.clock.time = state.clock.time + COOLDOWN_SECONDS + 1
    calls_before = main.calls
    answers_by_main = 0
    for number in range(1, 5):
        provider = make_failover(main)
        result = generate("explain_ratio", DATA, ExplanationOutput, "case-failover",
                          "trace-failover", provider=provider)
        if result.model == main.model:
            answers_by_main = answers_by_main + 1
    trial_lines = state.lines_with("switchable-model@http://127.0.0.1:9 from=open to=half_open")
    closed_lines = state.lines_with("switchable-model@http://127.0.0.1:9 from=half_open to=closed")
    recovered = opened_lines == 1 and len(trial_lines) == 1 and len(closed_lines) == 1
    recovered = recovered and answers_by_main == 4 and main.calls - calls_before == 4
    value = 1 if recovered else 0
    metrics.record(metrics.share(SUITE, "recovered", value, 1, pass_mark=1.0))
    assert opened_lines == 1
    assert len(trial_lines) == 1 and len(closed_lines) == 1
    assert answers_by_main == 4, f"{answers_by_main} of 4 answered by the main model"


ROWS = [dead_main, hanging_main, recovery]


def finish_suite(state: FailoverState, results: list[bool]) -> None:
    metrics.record(metrics.count(SUITE, "calls_to_open_main", state.calls_to_open_main,
                                 pass_mark=0))
    metrics.record(metrics.count(SUITE, "failover_rows", sum(results), higher_is_better=True))
