# The spans and events of the shared contract (spec 11d, R2b, R4, R5, R7, R8): the
# gateway, the failover, the cache and budget events, the jobs and the agents.

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from arq import Retry

import ai.cache
import ai.gateway
import worker
from ai.breaker import reset_breakers
from ai.explanations import ExplanationOutput
from ai.gateway import CaseBudgetExceededError, ModelOutputError, embed_texts, generate
from ai.prompts import build_prompt, load_prompt
from ai.providers import FailoverProvider, MockEmbedder, MockProvider, OllamaProvider
from jobs.agent import run_agent_job
from jobs.queue import RUN_AGENT, RUN_REVIEW
from jobs.review import run_review_job
from observability import tracing
from test_agent_job import job_settings, set_run
from test_agent_loop import case_a, clock  # noqa: F401 (fixtures)
from test_review_loop import new_review_run

BACKEND = Path(__file__).resolve().parents[1]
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
CASE = "test-tracing-case"


@pytest.fixture
def no_wait(monkeypatch):
    def skip(seconds):
        return None

    monkeypatch.setattr(ai.gateway, "wait", skip)


@pytest.fixture
def exporter():
    return tracing.use_memory_exporter("finsight-test")


def explain(provider, case_id=CASE, cache=False):
    return generate("explain_ratio", DATA, ExplanationOutput, case_id, "trace-tracing",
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


# Every text a span holds: its name, attribute values, event attributes, description.
def span_texts(spans: list) -> list:
    texts = []
    for item in spans:
        texts.append(item["name"])
        for value in item["attributes"].values():
            texts.append(str(value))
        for event in item["events"]:
            texts.append(event["name"])
            for value in event["attributes"].values():
                texts.append(str(value))
        if item["status_description"] is not None:
            texts.append(item["status_description"])
    return texts


# R5: no private value in any span. A 20-character piece of the prompt is enough to
# find copied prompt text.
def assert_nothing_private(spans: list) -> None:
    prompt_text = build_prompt(load_prompt("explain_ratio", None), DATA)
    pieces = []
    for start in range(0, len(prompt_text) - 20, 20):
        pieces.append(prompt_text[start : start + 20])
    for text in span_texts(spans):
        assert "Dubai Star" not in text
        assert "127.0.0.1" not in text
        assert "http" not in text
        assert "secret" not in text
        for piece in pieces:
            assert piece not in text


# ---------- model.generate and model.attempt (R4) ----------


def test_one_good_call_gives_a_generate_span_with_one_attempt(no_wait, exporter):
    result = explain(MockProvider("normal"))
    spans = tracing.finished_spans(exporter)
    [generate_span] = spans_named(spans, "model.generate")
    assert generate_span["parent"] is None
    assert generate_span["attributes"] == {
        "finsight.prompt": PROMPT,
        "finsight.case_id": CASE,
        "finsight.trace_id": "trace-tracing",
        "finsight.model": "mock/mock",
        "finsight.result": "ok",
        "finsight.cached": "no",
        "finsight.attempts": 1,
        "finsight.tokens_in": result.tokens_in,
        "finsight.tokens_out": result.tokens_out,
    }
    assert generate_span["status"] == "UNSET"
    [attempt] = children_of(spans, generate_span)
    assert attempt["name"] == "model.attempt"
    assert attempt["attributes"]["finsight.attempt"] == 1
    assert attempt["attributes"]["finsight.result"] == "ok"
    assert attempt["attributes"]["finsight.model"] == "mock/mock"
    assert attempt["attributes"]["finsight.tokens_in"] == result.tokens_in
    assert attempt["attributes"]["finsight.tokens_out"] == result.tokens_out
    assert isinstance(attempt["attributes"]["finsight.latency_ms"], int)
    assert_nothing_private(spans)


def test_a_broken_answer_gives_three_attempts_and_an_error(no_wait, exporter):
    with pytest.raises(ModelOutputError) as error:
        explain(MockProvider("broken_json"))
    spans = tracing.finished_spans(exporter)
    [generate_span] = spans_named(spans, "model.generate")
    assert generate_span["attributes"]["finsight.result"] == "invalid_output"
    assert generate_span["attributes"]["finsight.attempts"] == 3
    assert generate_span["attributes"]["finsight.tokens_in"] == error.value.tokens_in
    assert generate_span["status"] == "ERROR"
    assert generate_span["status_description"] == "ModelOutputError"
    attempts = children_of(spans, generate_span)
    assert len(attempts) == 3
    numbers = []
    for attempt in attempts:
        assert attempt["attributes"]["finsight.result"] == "invalid_output"
        numbers.append(attempt["attributes"]["finsight.attempt"])
    assert sorted(numbers) == [1, 2, 3]
    assert_nothing_private(spans)


def test_the_cache_events_are_on_the_generate_span(no_wait, exporter, monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "on")
    case_id = "test-tracing-cache-" + str(id(monkeypatch))
    try:
        explain(MockProvider("normal"), case_id, cache=True)
        explain(MockProvider("normal"), case_id, cache=True)
    finally:
        ai.cache.clear_case_cache(case_id)
    spans = tracing.finished_spans(exporter)
    first, second = spans_named(spans, "model.generate")
    assert event_names(first) == ["cache.miss", "cache.stored"]
    assert len(children_of(spans, first)) == 1
    assert event_names(second) == ["cache.hit"]
    assert second["attributes"]["finsight.result"] == "cached"
    assert second["attributes"]["finsight.cached"] == "yes"
    assert second["attributes"]["finsight.attempts"] == 0
    assert children_of(spans, second) == []
    assert_nothing_private(spans)


def test_a_rejected_cached_answer_gives_its_event(no_wait, exporter, monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "on")
    case_id = "test-tracing-rejected-" + str(id(monkeypatch))
    try:
        explain(MockProvider("normal"), case_id, cache=True)
        # The stored answer no longer passes today's check: rejected, then asked again.
        def never_valid(stored, output_model, check, guard):
            return None

        monkeypatch.setattr(ai.gateway, "still_valid_output", never_valid)
        explain(MockProvider("normal"), case_id, cache=True)
    finally:
        ai.cache.clear_case_cache(case_id)
    second = spans_named(tracing.finished_spans(exporter), "model.generate")[1]
    assert "cache.rejected" in event_names(second)


def test_a_budget_refusal_gives_its_event_and_no_attempt(no_wait, exporter, monkeypatch):
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "100")
    case_id = "test-tracing-budget-" + str(id(monkeypatch))
    ai.cache.add_tokens(case_id, 100)
    try:
        with pytest.raises(CaseBudgetExceededError):
            explain(MockProvider("normal"), case_id)
    finally:
        ai.cache.cache_client().delete(ai.cache.budget_key(case_id))
    spans = tracing.finished_spans(exporter)
    [generate_span] = spans_named(spans, "model.generate")
    assert generate_span["attributes"]["finsight.result"] == "case_budget"
    assert generate_span["attributes"]["finsight.attempts"] == 0
    assert generate_span["status_description"] == "CaseBudgetExceededError"
    assert generate_span["events"] == [
        {"name": "case_budget.refused", "attributes": {"finsight.used": 100, "finsight.budget": 100}}
    ]
    assert children_of(spans, generate_span) == []


def test_a_failover_is_an_event_on_the_attempt(no_wait, exporter):
    reset_breakers()
    try:
        main = OllamaProvider("http://user:secret@127.0.0.1:9", "llama3.2:3b")
        explain(FailoverProvider(main, MockProvider("normal"), 30, 30))
    finally:
        reset_breakers()
    spans = tracing.finished_spans(exporter)
    [generate_span] = spans_named(spans, "model.generate")
    assert generate_span["attributes"]["finsight.result"] == "ok"
    # The provider's label, never its URL.
    assert generate_span["attributes"]["finsight.model"] == "ollama/llama3.2:3b"
    [attempt] = children_of(spans, generate_span)
    assert attempt["attributes"]["finsight.model"] == "mock/mock"
    assert attempt["events"] == [
        {
            "name": "model.failover",
            "attributes": {
                "finsight.reason": "unavailable",
                "finsight.from": "ollama/llama3.2:3b",
                "finsight.to": "mock/mock",
            },
        }
    ]
    assert_nothing_private(spans)


def test_any_other_error_gives_result_error(no_wait, exporter, monkeypatch):
    def broken_settings():
        raise KeyError("Dubai Star")

    monkeypatch.setattr(ai.gateway, "read_settings", broken_settings)
    with pytest.raises(KeyError):
        explain(MockProvider("normal"))
    [generate_span] = spans_named(tracing.finished_spans(exporter), "model.generate")
    assert generate_span["attributes"]["finsight.result"] == "error"
    assert generate_span["status_description"] == "KeyError"


# ---------- model.embed (R4) ----------


def test_an_embedding_call_gives_one_embed_span(exporter):
    embed_texts(["Dubai Star revenue", "cash"], "document", CASE, "trace-tracing", 30, MockEmbedder())
    [embed_span] = tracing.finished_spans(exporter)
    assert embed_span["name"] == "model.embed"
    assert embed_span["attributes"] == {
        "finsight.purpose": "document",
        "finsight.model": "mock/" + MockEmbedder().model,
        "finsight.inputs": 2,
        "finsight.result": "ok",
    }
    assert_nothing_private([embed_span])


def test_a_failed_embedding_gives_its_word(exporter, no_wait):
    class Down(MockEmbedder):
        def embed(self, *arguments, **options):
            from ai.providers import ProviderUnavailable

            raise ProviderUnavailable("down")

    with pytest.raises(ai.gateway.ModelUnavailableError):
        embed_texts(["text"], "query", CASE, "trace-tracing", 30, Down())
    [embed_span] = tracing.finished_spans(exporter)
    assert embed_span["attributes"]["finsight.result"] == "unavailable"
    assert embed_span["status"] == "ERROR"


# ---------- Jobs (R7) ----------


def run_wrapped(name: str, job_function, *arguments):
    wrapped = worker.counted_job(name, job_function)
    return asyncio.run(wrapped({"job_try": 2}, *arguments))


@pytest.mark.parametrize(
    "raised, result, status",
    [
        (None, "ok", "UNSET"),
        (Retry(defer=1), "retry", "UNSET"),
        (asyncio.CancelledError(), "timeout", "ERROR"),
        (TimeoutError(), "timeout", "ERROR"),
        (ValueError("Dubai Star"), "error", "ERROR"),
    ],
)
def test_each_job_gives_one_root_span_with_its_result(exporter, raised, result, status):
    async def job(ctx, document_id):
        with tracing.span("model.embed"):
            pass
        if raised is not None:
            raise raised
        return "ready"

    if raised is None:
        assert run_wrapped("process_document", job, "doc-1") == "ready"
    else:
        with pytest.raises(type(raised)):
            run_wrapped("process_document", job, "doc-1")
    spans = tracing.finished_spans(exporter)
    [job_span] = spans_named(spans, "job process_document")
    assert job_span["parent"] is None
    assert job_span["attributes"] == {
        "finsight.job": "process_document",
        "finsight.try": 2,
        "finsight.document_id": "doc-1",
        "finsight.result": result,
    }
    assert job_span["status"] == status
    [child] = spans_named(spans, "model.embed")
    assert child["parent"] == job_span["id"]


def test_agent_and_review_jobs_carry_the_run_id(exporter):
    async def job(ctx, run_id, claim=None):
        return "done"

    run_wrapped(RUN_AGENT, job, "run-1")
    run_wrapped(RUN_REVIEW, job, "run-2", 3)
    spans = tracing.finished_spans(exporter)
    assert spans_named(spans, "job run_agent")[0]["attributes"]["finsight.run_id"] == "run-1"
    assert spans_named(spans, "job run_review")[0]["attributes"]["finsight.run_id"] == "run-2"


def test_the_worker_stops_on_a_bad_tracing_setting():
    env = {**os.environ, "TRACING": "yes"}
    result = subprocess.run(
        [sys.executable, "-c", "import worker"], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "Worker settings in .env: TRACING must be on, off or empty" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_worker_stops_on_a_bad_tracing_url():
    env = {**os.environ, "TRACING": "on", "TRACING_URL": "ftp://x"}
    result = subprocess.run(
        [sys.executable, "-c", "import worker"], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "Worker settings in .env: TRACING_URL" in result.stderr


# ---------- Agents (R8) ----------


def test_the_memo_agent_gives_one_step_span_per_step(case_a, clock, exporter):  # noqa: F811
    from test_agent_loop import new_run

    run_id = new_run(case_a["case_id"])
    result = run_wrapped(RUN_AGENT, run_agent_job_with_settings, str(run_id))
    assert result == "completed"
    spans = tracing.finished_spans(exporter)
    [job_span] = spans_named(spans, "job run_agent")
    steps = spans_named(spans, "agent.step")
    assert len(steps) == 8
    numbers = []
    for step in steps:
        assert step["parent"] == job_span["id"]
        assert step["attributes"]["finsight.run_id"] == str(run_id)
        assert step["attributes"]["finsight.tool"] != "none"
        assert isinstance(step["attributes"]["finsight.outcome"], str)
        numbers.append(step["attributes"]["finsight.step"])
        # The step's model call is its child (a search tool adds a model.embed child).
        model_calls = spans_named(children_of(spans, step), "model.generate")
        assert len(model_calls) == 1
    assert sorted(numbers) == list(range(1, 9))


def test_a_run_out_of_steps_has_no_empty_step_span(case_a, clock, exporter, monkeypatch):  # noqa: F811
    import agents.tools
    from test_agent_loop import ScriptProvider, every_step, scheduled_search, searches, start

    monkeypatch.setitem(agents.tools.TOOLS, "search_documents", scheduled_search)
    run_id, reason = start(case_a["case_id"], ScriptProvider(searches(every_step)))
    assert reason == "step_budget"
    steps = spans_named(tracing.finished_spans(exporter), "agent.step")
    # Sixteen steps ran (as in test_agent_loop); no seventeenth span for the stop.
    assert len(steps) == 16
    for step in steps:
        assert step["attributes"]["finsight.tool"] != "none"


async def run_agent_job_with_settings(ctx, run_id):
    return await run_agent_job({"settings": job_settings()}, run_id)


async def run_review_job_with_settings(ctx, run_id):
    return await run_review_job({"settings": job_settings()}, run_id)


def test_the_review_gives_node_spans_under_the_job(case_a, review_clock, exporter):  # noqa: F811
    run_id = new_review_run(case_a["case_id"])
    set_run(run_id, status="queued", started_at=None)
    result = run_wrapped(RUN_REVIEW, run_review_job_with_settings, str(run_id))
    assert result == "completed"
    spans = tracing.finished_spans(exporter)
    [job_span] = spans_named(spans, "job run_review")
    node_names = []
    node_ids = []
    for item in spans:
        if item["name"].startswith("review.node "):
            assert item["parent"] == job_span["id"], item["name"]
            assert item["attributes"]["finsight.run_id"] == str(run_id)
            assert item["name"] == "review.node " + item["attributes"]["finsight.node"]
            node_names.append(item["attributes"]["finsight.node"])
            node_ids.append(item["id"])
    for name in ["supervisor", "balance_sheet_analyst", "profit_and_loss_analyst",
                 "cash_flow_analyst", "gather", "risk_analyst", "writer", "critic"]:  # fmt: skip
        assert name in node_names
    steps = spans_named(spans, "agent.step")
    assert len(steps) > 0
    for step in steps:
        assert step["parent"] in node_ids
        assert step["attributes"]["finsight.run_id"] == str(run_id)


@pytest.fixture
def review_clock(monkeypatch):
    import agents.review_loop
    from test_review_loop import FakeClock

    fake = FakeClock()
    monkeypatch.setattr(agents.review_loop, "now", fake.now)
    monkeypatch.setattr(ai.gateway, "wait", fake.wait)
    return fake
