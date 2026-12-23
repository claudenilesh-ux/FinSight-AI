# The observability suite (spec 11c): the metrics move exactly as the events happen, the
# Grafana board's queries name real metrics, and no label carries private text.
#
# It runs in this process with the mock model and the evals' Redis (database 1), and a
# fake clock (as failover.py). No API, worker or database. The file is not called
# observability.py, so it cannot hide the backend's `observability` package.
# run.py's run_observability_suite runs it:
#
#     state = observability_eval.ObservabilityState(redis_url)
#     results = run_rows(observability_eval.ROWS, None, state)
#     state.restore()
#     observability_eval.finish_suite(state, results)
#
# The rows, in order (spec 11c, Evals):
#   O1 normal     one good call: ok +1 and its tokens
#   O2 broken     three bad answers: invalid_output +3 and every attempt's tokens
#   O3 cache      the same prompt twice: miss, stored and hit +1 each; ok +1
#   O4 failover   three calls with a dead main model: failovers +3, backup answers +3,
#                 ok on mock/mock +3, the breaker opens once
#   O5 budget     a case over a 100-token budget: one refusal, no model call
#   O6 dashboard  every board query names known metrics and labels
#   O7 labels     no label value holds a case id, a trace id, a company, an address or
#                 a piece of a prompt
#
# Expected values are worked out by hand in the spec, never copied from a run.

import os
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import metrics  # noqa: E402  (the evals' own score list, evals/metrics.py)
import ai.gateway  # noqa: E402
import ai.providers  # noqa: E402
from ai.breaker import reset_breakers, set_breaker_clock  # noqa: E402
from ai.explanations import ExplanationOutput  # noqa: E402
from ai.gateway import CaseBudgetExceededError, ModelOutputError, generate  # noqa: E402
from ai.prompts import build_prompt, load_prompt  # noqa: E402
from ai.providers import FailoverProvider, MockProvider, OllamaProvider  # noqa: E402
from observability import dashboard  # noqa: E402
from prometheus_client import REGISTRY  # noqa: E402

SUITE = "observability"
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
PROMPT = "explain_ratio v1"
MOCK = "mock/mock"
DEAD_OLLAMA_URL = "http://127.0.0.1:9"
DEAD_MODEL = "ollama/llama3.2:3b"
TRACE_ID = "trace-observability"
# The text no label may hold (O7), besides the rows' case ids and the prompt's text.
PRIVATE_WORDS = ["trace", "Dubai Star", "127.0.0.1"]
PIECE = 20


class FakeClock:
    """The time for the gateway and the breakers. A wait moves it on at once."""

    def __init__(self):
        self.time = 1000.0

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.time = self.time + seconds


class ObservabilityState:
    def __init__(self, redis_url: str):
        self.cases = []
        self.rows_matched = 0
        self.queries_valid = None
        self.sensitive_labels = None
        self.clock = FakeClock()
        # Given values, never removed, so load_dotenv cannot bring .env's back.
        self.saved_env = {}
        wanted = [
            ("REDIS_URL", redis_url),
            ("LLM_CACHE", "on"),
            ("CASE_DAILY_TOKEN_BUDGET", ""),
            ("LLM_FALLBACK_PROVIDER", ""),
            ("LLM_TIMEOUT_SECONDS", "30"),
            ("LLM_DEADLINE_SECONDS", "60"),
        ]
        for name, value in wanted:
            self.saved_env[name] = os.environ.get(name)
            os.environ[name] = value
        self.saved_now = ai.gateway.now
        self.saved_wait = ai.gateway.wait
        self.saved_provider_now = ai.providers.now
        ai.gateway.now = self.clock.now
        ai.gateway.wait = self.clock.wait
        ai.providers.now = self.clock.now
        set_breaker_clock(self.clock.now)
        reset_breakers()

    def new_case(self, row: str) -> str:
        case_id = "eval-observability-" + row + "-" + uuid.uuid4().hex
        self.cases.append(case_id)
        return case_id

    def restore(self) -> None:
        from ai.cache import budget_key, cache_client, clear_case_cache

        try:
            for case_id in self.cases:
                clear_case_cache(case_id)
                cache_client().delete(budget_key(case_id))
        finally:
            for name, value in self.saved_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            ai.gateway.now = self.saved_now
            ai.gateway.wait = self.saved_wait
            ai.providers.now = self.saved_provider_now
            set_breaker_clock(ai.providers.time.monotonic)
            reset_breakers()


def value(name: str, labels: dict | None = None) -> float:
    found = REGISTRY.get_sample_value(name, labels or {})
    if found is None:
        return 0.0
    return found


def calls(result: str, model: str = MOCK) -> float:
    return value("finsight_model_calls_total", {"prompt": PROMPT, "model": model, "result": result})


def tokens(direction: str, model: str = MOCK) -> float:
    return value("finsight_model_tokens_total", {"prompt": PROMPT, "model": model, "direction": direction})


def cache_events(result: str) -> float:
    return value("finsight_cache_events_total", {"result": result})


def explain(provider, case_id: str, cache: bool = False):
    return generate("explain_ratio", DATA, ExplanationOutput, case_id, TRACE_ID,
                    provider=provider, cache=cache)


def check_increases(state: ObservabilityState, expected: list) -> None:
    """Each item: (what, before, after, wanted increase). All must match for the row."""
    wrong = []
    for what, before, after, wanted in expected:
        if after - before != wanted:
            wrong.append(f"{what}: +{after - before:g}, expected +{wanted:g}")
    if len(wrong) == 0:
        state.rows_matched = state.rows_matched + 1
    assert wrong == [], "; ".join(wrong)


def normal(api, state: ObservabilityState) -> None:
    """O1 one good call: ok +1, its tokens in and out, no cost, no cache event"""
    before = [calls("ok"), tokens("in"), tokens("out"),
              value("finsight_model_cost_dollars_total", {"model": MOCK}), cache_events("miss")]
    result = explain(MockProvider("normal"), state.new_case("o1"))
    after = [calls("ok"), tokens("in"), tokens("out"),
             value("finsight_model_cost_dollars_total", {"model": MOCK}), cache_events("miss")]
    check_increases(state, [
        ("ok calls", before[0], after[0], 1),
        ("tokens in", before[1], after[1], result.tokens_in),
        ("tokens out", before[2], after[2], result.tokens_out),
        ("cost", before[3], after[3], 0),
        ("cache misses", before[4], after[4], 0),
    ])


def broken(api, state: ObservabilityState) -> None:
    """O2 three bad answers: invalid_output +3 and the tokens of every attempt"""
    before = [calls("invalid_output"), tokens("in"), tokens("out")]
    error = None
    try:
        explain(MockProvider("broken_json"), state.new_case("o2"))
    except ModelOutputError as raised:
        error = raised
    assert error is not None, "broken_json gave an answer"
    after = [calls("invalid_output"), tokens("in"), tokens("out")]
    check_increases(state, [
        ("invalid_output calls", before[0], after[0], 3),
        ("tokens in", before[1], after[1], error.tokens_in),
        ("tokens out", before[2], after[2], error.tokens_out),
    ])


def cache(api, state: ObservabilityState) -> None:
    """O3 the same prompt twice with the cache: miss, stored, hit +1 each; one model call"""
    names = ["miss", "stored", "hit"]
    before = []
    for name in names:
        before.append(cache_events(name))
    ok_before = calls("ok")
    case_id = state.new_case("o3")
    explain(MockProvider("normal"), case_id, cache=True)
    second = explain(MockProvider("normal"), case_id, cache=True)
    assert second.cached is True, "the second call did not come from the cache"
    expected = []
    for number in range(len(names)):
        expected.append(("cache " + names[number], before[number], cache_events(names[number]), 1))
    expected.append(("ok calls", ok_before, calls("ok"), 1))
    check_increases(state, expected)


def failover(api, state: ObservabilityState) -> None:
    """O4 three calls with a dead main model: failovers +3, backup +3, the breaker opens once"""
    opened = {"model": DEAD_MODEL, "to": "open"}
    before = [value("finsight_model_failovers_total", {"reason": "unavailable"}),
              value("finsight_model_backup_answers_total", {"model": MOCK}),
              calls("ok"),
              value("finsight_circuit_breaker_transitions_total", opened)]
    case_id = state.new_case("o4")
    for number in range(3):
        main = OllamaProvider(DEAD_OLLAMA_URL, "llama3.2:3b")
        explain(FailoverProvider(main, MockProvider("normal"), 30, 30), case_id)
    after = [value("finsight_model_failovers_total", {"reason": "unavailable"}),
             value("finsight_model_backup_answers_total", {"model": MOCK}),
             calls("ok"),
             value("finsight_circuit_breaker_transitions_total", opened)]
    check_increases(state, [
        ("failovers", before[0], after[0], 3),
        ("backup answers", before[1], after[1], 3),
        ("ok calls on mock/mock", before[2], after[2], 3),
        ("breaker opened", before[3], after[3], 1),
    ])


def budget(api, state: ObservabilityState) -> None:
    """O5 a case over a 100-token budget: one refusal and no model call"""
    from ai.cache import add_tokens

    os.environ["CASE_DAILY_TOKEN_BUDGET"] = "100"
    try:
        case_id = state.new_case("o5")
        add_tokens(case_id, 100)
        before = [value("finsight_case_budget_refusals_total"), calls("ok")]
        refused = False
        try:
            explain(MockProvider("normal"), case_id)
        except CaseBudgetExceededError:
            refused = True
        after = [value("finsight_case_budget_refusals_total"), calls("ok")]
    finally:
        os.environ["CASE_DAILY_TOKEN_BUDGET"] = ""
    assert refused, "the call over budget was not refused"
    check_increases(state, [
        ("budget refusals", before[0], after[0], 1),
        ("ok calls", before[1], after[1], 0),
    ])


def board(api, state: ObservabilityState) -> None:
    """O6 every query of the Grafana board names known metrics and labels (15 of 15)"""
    queries = dashboard.board_queries()
    valid = 0
    for query in queries:
        if dashboard.query_problems(query) == []:
            valid = valid + 1
    state.queries_valid = valid
    metrics.record(metrics.share(SUITE, "dashboard_queries_valid", valid, len(queries),
                                 pass_mark=1.0))
    assert len(queries) == 15, f"the board has {len(queries)} queries, not 15"
    assert valid == len(queries), f"{len(queries) - valid} queries name unknown metrics or labels"


def holds_prompt_piece(label_value: str, prompt_text: str) -> bool:
    for start in range(len(label_value) - PIECE + 1):
        if label_value[start:start + PIECE] in prompt_text:
            return True
    return False


def is_sensitive(label_value: str, state: ObservabilityState, prompt_text: str) -> bool:
    for case_id in state.cases:
        if case_id in label_value:
            return True
    for word in PRIVATE_WORDS:
        if word in label_value:
            return True
    return holds_prompt_piece(label_value, prompt_text)


def labels(api, state: ObservabilityState) -> None:
    """O7 no label value holds a case id, a trace id, the company, an address or prompt text"""
    prompt_text = build_prompt(load_prompt("explain_ratio"), DATA)
    found = []
    for family in REGISTRY.collect():
        for sample in family.samples:
            for label_value in sample.labels.values():
                if is_sensitive(label_value, state, prompt_text):
                    found.append(label_value)
    state.sensitive_labels = len(found)
    assert found == [], f"labels with private text: {found[:3]}"


ROWS = [normal, broken, cache, failover, budget, board, labels]
EVENT_ROWS = 5


def finish_suite(state: ObservabilityState, results: list[bool]) -> None:
    metrics.record(metrics.share(SUITE, "metrics_match_events", state.rows_matched, EVENT_ROWS,
                                 pass_mark=1.0))
    # Left out when O7 did not finish, so the gate reports it missing.
    if state.sensitive_labels is not None:
        metrics.record(metrics.count(SUITE, "sensitive_labels", state.sensitive_labels,
                                     pass_mark=0))
    metrics.record(metrics.count(SUITE, "rows", sum(results), higher_is_better=True))
