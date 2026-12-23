# The tracing suite (spec 11d): each model call gives the right tree of spans, no span
# holds private text, and with tracing off nothing is recorded.
#
# It runs in this process with the mock model, the evals' Redis (database 1), a fake
# clock (as failover.py) and an in-memory span exporter. No API, worker or database.
# The file is not called tracing.py, so it cannot hide the backend's tracing module.
# run.py's run_tracing_suite runs it:
#
#     state = tracing_eval.TracingState(redis_url)
#     results = run_rows(tracing_eval.ROWS, None, state)
#     state.restore()
#     tracing_eval.finish_suite(state, results)
#
# The rows, in order (spec 11d, Evals):
#   T1 normal    one good call: 1 model.generate (ok, 1 attempt, not cached), 1 attempt
#   T2 broken    three bad answers: invalid_output, ERROR ModelOutputError, 3 attempts
#   T3 cache     the same prompt twice: miss and stored, then hit with no attempt
#   T4 failover  a dead main model: 1 attempt by mock/mock with a model.failover event
#   T5 budget    a case over a 100-token budget: case_budget, its event, no attempt
#   T6 private   no span of T1 to T5 holds the company, prompt text, an address or the
#                mock's answer text
#   T7 off       tracing switched off: no recording span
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
from observability import tracing  # noqa: E402

SUITE = "tracing"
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
MOCK = "mock/mock"
DEAD_OLLAMA_URL = "http://127.0.0.1:9"
DEAD_MODEL = "ollama/llama3.2:3b"
TRACE_ID = "trace-tracing-eval"
# The text no span may hold (T6), besides 20-character pieces of the prompt.
PRIVATE_WORDS = ["Dubai Star", "127.0.0.1", "http"]
PIECE = 20
TREE_ROWS = 5


class FakeClock:
    """The time for the gateway and the breakers. A wait moves it on at once."""

    def __init__(self):
        self.time = 1000.0

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.time = self.time + seconds


class TracingState:
    def __init__(self, redis_url: str):
        self.cases = []
        self.trees_matched = 0
        # Every span of T1 to T5, for T6.
        self.spans = []
        # The answer texts of the mock, for T6.
        self.answers = []
        self.private_values = None
        self.spans_when_off = None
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
            ("TRACING", ""),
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
        self.exporter = tracing.use_memory_exporter("finsight-eval")

    def new_case(self, row: str) -> str:
        case_id = "eval-tracing-" + row + "-" + uuid.uuid4().hex
        self.cases.append(case_id)
        return case_id

    # The spans finished since the last call, kept for T6.
    def take_spans(self) -> list:
        spans = tracing.finished_spans(self.exporter)
        tracing.clear_spans(self.exporter)
        for item in spans:
            self.spans.append(item)
        return spans

    def restore(self) -> None:
        from ai.cache import budget_key, cache_client, clear_case_cache

        try:
            for case_id in self.cases:
                clear_case_cache(case_id)
                cache_client().delete(budget_key(case_id))
        finally:
            tracing.stop_tracing()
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


def explain(provider, case_id: str, cache: bool = False):
    return generate("explain_ratio", DATA, ExplanationOutput, case_id, TRACE_ID,
                    provider=provider, cache=cache)  # fmt: skip


def spans_named(spans: list, name: str) -> list:
    found = []
    for item in spans:
        if item["name"] == name:
            found.append(item)
    return found


def children_of(spans: list, parent: dict) -> list:
    found = []
    for item in spans:
        if item["parent"] == parent["id"]:
            found.append(item)
    return found


def event_names(item: dict) -> list:
    names = []
    for event in item["events"]:
        names.append(event["name"])
    return names


# The one model.generate span of a row and its attempts.
def generate_tree(spans: list) -> tuple:
    generates = spans_named(spans, "model.generate")
    assert len(generates) == 1, f"{len(generates)} model.generate spans, expected 1"
    return generates[0], children_of(spans, generates[0])


def check_values(state: TracingState, expected: list) -> None:
    """Each item: (what, found, wanted). All must match for the row to count."""
    wrong = []
    for what, found, wanted in expected:
        if found != wanted:
            wrong.append(f"{what}: {found!r}, expected {wanted!r}")
    if len(wrong) == 0:
        state.trees_matched = state.trees_matched + 1
    assert wrong == [], "; ".join(wrong)


def normal(api, state: TracingState) -> None:
    """T1 one good call: model.generate ok with one model.attempt child"""
    result = explain(MockProvider("normal"), state.new_case("t1"))
    state.answers.append(result.output.explanation)
    generate_span, attempts = generate_tree(state.take_spans())
    attributes = generate_span["attributes"]
    check_values(state, [
        ("result", attributes.get("finsight.result"), "ok"),
        ("attempts", attributes.get("finsight.attempts"), 1),
        ("cached", attributes.get("finsight.cached"), "no"),
        ("tokens in", attributes.get("finsight.tokens_in"), result.tokens_in),
        ("tokens out", attributes.get("finsight.tokens_out"), result.tokens_out),
        ("attempt spans", len(attempts), 1),
        ("attempt number", attempts[0]["attributes"].get("finsight.attempt"), 1),
        ("attempt result", attempts[0]["attributes"].get("finsight.result"), "ok"),
    ])  # fmt: skip


def broken(api, state: TracingState) -> None:
    """T2 three bad answers: invalid_output, ERROR ModelOutputError, three attempts"""
    raised = False
    try:
        explain(MockProvider("broken_json"), state.new_case("t2"))
    except ModelOutputError:
        raised = True
    assert raised, "broken_json gave an answer"
    generate_span, attempts = generate_tree(state.take_spans())
    attempt_results = []
    for attempt in attempts:
        attempt_results.append(attempt["attributes"].get("finsight.result"))
    check_values(state, [
        ("result", generate_span["attributes"].get("finsight.result"), "invalid_output"),
        ("status", generate_span["status"], "ERROR"),
        ("status description", generate_span["status_description"], "ModelOutputError"),
        ("attempts", generate_span["attributes"].get("finsight.attempts"), 3),
        ("attempt results", attempt_results, ["invalid_output"] * 3),
    ])  # fmt: skip


def cache(api, state: TracingState) -> None:
    """T3 the same prompt twice: miss and stored, then a hit with no attempt"""
    case_id = state.new_case("t3")
    first = explain(MockProvider("normal"), case_id, cache=True)
    state.answers.append(first.output.explanation)
    explain(MockProvider("normal"), case_id, cache=True)
    spans = state.take_spans()
    generates = spans_named(spans, "model.generate")
    assert len(generates) == 2, f"{len(generates)} model.generate spans, expected 2"
    first_span = generates[0]
    second_span = generates[1]
    check_values(state, [
        ("first events", event_names(first_span), ["cache.miss", "cache.stored"]),
        ("first attempts", len(children_of(spans, first_span)), 1),
        ("second events", event_names(second_span), ["cache.hit"]),
        ("second result", second_span["attributes"].get("finsight.result"), "cached"),
        ("second cached", second_span["attributes"].get("finsight.cached"), "yes"),
        ("second attempts", len(children_of(spans, second_span)), 0),
    ])  # fmt: skip


def failover(api, state: TracingState) -> None:
    """T4 a dead main model: the attempt is mock/mock with a model.failover event"""
    main = OllamaProvider(DEAD_OLLAMA_URL, "llama3.2:3b")
    result = explain(FailoverProvider(main, MockProvider("normal"), 30, 30), state.new_case("t4"))
    state.answers.append(result.output.explanation)
    generate_span, attempts = generate_tree(state.take_spans())
    assert len(attempts) == 1, f"{len(attempts)} attempt spans, expected 1"
    wanted_event = {
        "name": "model.failover",
        "attributes": {"finsight.reason": "unavailable", "finsight.from": DEAD_MODEL,
                       "finsight.to": MOCK},
    }  # fmt: skip
    check_values(state, [
        ("result", generate_span["attributes"].get("finsight.result"), "ok"),
        ("attempt model", attempts[0]["attributes"].get("finsight.model"), MOCK),
        ("attempt events", attempts[0]["events"], [wanted_event]),
    ])  # fmt: skip


def budget(api, state: TracingState) -> None:
    """T5 a case over a 100-token budget: case_budget, its event and no attempt"""
    from ai.cache import add_tokens

    os.environ["CASE_DAILY_TOKEN_BUDGET"] = "100"
    try:
        case_id = state.new_case("t5")
        add_tokens(case_id, 100)
        refused = False
        try:
            explain(MockProvider("normal"), case_id)
        except CaseBudgetExceededError:
            refused = True
    finally:
        os.environ["CASE_DAILY_TOKEN_BUDGET"] = ""
    assert refused, "the call over budget was not refused"
    generate_span, attempts = generate_tree(state.take_spans())
    wanted_event = {
        "name": "case_budget.refused",
        "attributes": {"finsight.used": 100, "finsight.budget": 100},
    }
    check_values(state, [
        ("result", generate_span["attributes"].get("finsight.result"), "case_budget"),
        ("status description", generate_span["status_description"], "CaseBudgetExceededError"),
        ("events", generate_span["events"], [wanted_event]),
        ("attempts", len(attempts), 0),
    ])  # fmt: skip


# Every text of a span: its name, attribute values, event names and values, description.
def span_texts(item: dict) -> list:
    texts = [item["name"]]
    for value in item["attributes"].values():
        texts.append(str(value))
    for event in item["events"]:
        texts.append(event["name"])
        for value in event["attributes"].values():
            texts.append(str(value))
    if item["status_description"] is not None:
        texts.append(item["status_description"])
    return texts


def holds_piece(text: str, source: str) -> bool:
    for start in range(len(text) - PIECE + 1):
        if text[start:start + PIECE] in source:
            return True
    return False


def is_private(text: str, state: TracingState, prompt_text: str) -> bool:
    for word in PRIVATE_WORDS:
        if word in text:
            return True
    for answer in state.answers:
        if holds_piece(text, answer):
            return True
    return holds_piece(text, prompt_text)


def private(api, state: TracingState) -> None:
    """T6 no span of T1 to T5 holds the company, prompt text, an address or the answer"""
    prompt_text = build_prompt(load_prompt("explain_ratio"), DATA)
    assert len(state.spans) > 0, "no spans were kept from T1 to T5"
    found = []
    for item in state.spans:
        for text in span_texts(item):
            if is_private(text, state, prompt_text):
                found.append(text)
    state.private_values = len(found)
    assert found == [], f"span values with private text: {found[:3]}"


def off(api, state: TracingState) -> None:
    """T7 tracing switched off: tracing_is_on is False and no span records"""
    tracing.stop_tracing()
    recording = 0
    with tracing.span("eval.off") as span:
        if span.is_recording():
            recording = recording + 1
    explain(MockProvider("normal"), state.new_case("t7"))
    # A span made inside the call would show here if a provider were still set.
    if tracing.tracing_is_on():
        recording = recording + 1
    if len(tracing.finished_spans(state.exporter)) > 0:
        recording = recording + 1
    state.spans_when_off = recording
    assert recording == 0, f"{recording} recording spans or providers with tracing off"


ROWS = [normal, broken, cache, failover, budget, private, off]


def finish_suite(state: TracingState, results: list[bool]) -> None:
    metrics.record(metrics.share(SUITE, "span_trees_correct", state.trees_matched, TREE_ROWS,
                                 pass_mark=1.0))  # fmt: skip
    # Left out when the row did not finish, so the gate reports it missing.
    if state.private_values is not None:
        metrics.record(metrics.count(SUITE, "private_values", state.private_values, pass_mark=0))
    if state.spans_when_off is not None:
        metrics.record(metrics.count(SUITE, "spans_when_off", state.spans_when_off, pass_mark=0))
    metrics.record(metrics.count(SUITE, "rows", sum(results), higher_is_better=True))
