# The Prometheus metrics (spec 11c, R1 to R3, R5, R6).
# The registry is shared by every test of the run, so each test compares a value
# before and after its event, never an absolute value.

import asyncio
import logging
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from arq import Retry
from prometheus_client import REGISTRY

import ai.gateway
import worker
from ai.breaker import reset_breakers
from ai.explanations import ExplanationOutput
from ai.gateway import CaseBudgetExceededError, ModelOutputError, generate
from ai.providers import FailoverProvider, MockProvider, Provider, ProviderAnswer, ProviderUnavailable
from jobs.settings import SettingsError, read_worker_metrics_port
from observability import metrics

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


def value(name: str, labels: dict | None = None) -> float:
    found = REGISTRY.get_sample_value(name, labels or {})
    if found is None:
        return 0.0
    return found


@pytest.fixture
def no_wait(monkeypatch):
    def skip(seconds):
        return None

    monkeypatch.setattr(ai.gateway, "wait", skip)


def explain(provider, case_id="test-metrics-case", cache=False):
    return generate("explain_ratio", DATA, ExplanationOutput, case_id, "trace-metrics",
                    provider=provider, cache=cache)


# ---------- R1: one module ----------


def test_only_the_metrics_module_imports_the_library():
    found = []
    for path in BACKEND.rglob("*.py"):
        if ".venv" in path.parts or "tests" in path.parts:
            continue
        if "prometheus_client" in path.read_text():
            found.append(str(path.relative_to(BACKEND)))
    assert found == ["observability/metrics.py"]


def test_requirements_pin_the_library():
    assert "prometheus-client==0.27.0" in (BACKEND / "requirements.txt").read_text().splitlines()


# ---------- Labels ----------


@pytest.mark.parametrize(
    "label, expected",
    [
        ("mock/mock", "mock/mock"),
        ("ollama/llama3.2:3b@http://127.0.0.1:11434", "ollama/llama3.2:3b"),
        ("ollama/x@http://user:secret@host:1", "ollama/x"),
    ],
)
def test_the_model_label_never_keeps_a_url(label, expected):
    assert metrics.metric_model_label(label) == expected


@pytest.mark.parametrize(
    "method, expected",
    [("GET", "GET"), ("post", "POST"), ("OPTIONS", "OPTIONS"), ("FOO1", "other"), ("", "other")],
)
def test_the_method_label_is_a_fixed_list(method, expected):
    assert metrics.method_label(method) == expected


@pytest.mark.parametrize(
    "code, expected",
    [(101, "1xx"), (200, "2xx"), (307, "3xx"), (404, "4xx"), (503, "5xx"), (99, "other"), (600, "other")],
)
def test_the_status_label_is_its_class(code, expected):
    assert metrics.status_label(code) == expected


# ---------- R3: the gateway's events ----------


def test_a_request_is_timed_in_its_histogram():
    labels = {"method": "GET", "route": "/test-route"}
    count_before = value("finsight_http_request_seconds_count", labels)
    sum_before = value("finsight_http_request_seconds_sum", labels)
    fast_before = value("finsight_http_request_seconds_bucket", {**labels, "le": "0.05"})
    metrics.count_request("GET", "/test-route", 200, 0.2)
    assert value("finsight_http_request_seconds_count", labels) == count_before + 1
    assert value("finsight_http_request_seconds_sum", labels) == pytest.approx(sum_before + 0.2)
    assert value("finsight_http_request_seconds_bucket", {**labels, "le": "0.25"}) >= 1
    assert value("finsight_http_request_seconds_bucket", {**labels, "le": "0.05"}) == fast_before


def test_one_good_call_counts_one_ok_and_its_tokens(no_wait):
    labels = {"prompt": PROMPT, "model": "mock/mock"}
    ok_before = value("finsight_model_calls_total", {**labels, "result": "ok"})
    in_before = value("finsight_model_tokens_total", {**labels, "direction": "in"})
    out_before = value("finsight_model_tokens_total", {**labels, "direction": "out"})
    count_before = value("finsight_model_call_seconds_count", labels)
    result = explain(MockProvider("normal"))
    assert value("finsight_model_calls_total", {**labels, "result": "ok"}) == ok_before + 1
    assert value("finsight_model_tokens_total", {**labels, "direction": "in"}) == in_before + result.tokens_in
    assert value("finsight_model_tokens_total", {**labels, "direction": "out"}) == out_before + result.tokens_out
    assert value("finsight_model_call_seconds_count", labels) == count_before + 1
    assert value("finsight_model_cost_dollars_total", {"model": "mock/mock"}) == 0


def test_every_failed_attempt_is_counted_with_its_tokens(no_wait):
    labels = {"prompt": PROMPT, "model": "mock/mock"}
    bad_before = value("finsight_model_calls_total", {**labels, "result": "invalid_output"})
    in_before = value("finsight_model_tokens_total", {**labels, "direction": "in"})
    with pytest.raises(ModelOutputError) as error:
        explain(MockProvider("broken_json"))
    assert value("finsight_model_calls_total", {**labels, "result": "invalid_output"}) == bad_before + 3
    assert value("finsight_model_tokens_total", {**labels, "direction": "in"}) == in_before + error.value.tokens_in


def test_the_cache_events_are_counted(no_wait, monkeypatch):
    import ai.cache

    monkeypatch.setenv("LLM_CACHE", "on")
    case_id = "test-metrics-cache-" + str(id(monkeypatch))
    before = {}
    for result in ["hit", "miss", "stored"]:
        before[result] = value("finsight_cache_events_total", {"result": result})
    calls_before = value("finsight_model_calls_total", {"prompt": PROMPT, "model": "mock/mock", "result": "ok"})
    try:
        explain(MockProvider("normal"), case_id, cache=True)
        explain(MockProvider("normal"), case_id, cache=True)
    finally:
        ai.cache.clear_case_cache(case_id)
    for result in ["hit", "miss", "stored"]:
        assert value("finsight_cache_events_total", {"result": result}) == before[result] + 1
    # The hit is no model call.
    assert value("finsight_model_calls_total", {"prompt": PROMPT, "model": "mock/mock", "result": "ok"}) == calls_before + 1


def test_a_budget_refusal_is_counted_and_is_no_model_call(no_wait, monkeypatch):
    import ai.cache

    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "100")
    case_id = "test-metrics-budget-" + str(id(monkeypatch))
    ai.cache.add_tokens(case_id, 100)
    refusals_before = value("finsight_case_budget_refusals_total")
    calls_before = value("finsight_model_calls_total", {"prompt": PROMPT, "model": "mock/mock", "result": "ok"})
    try:
        with pytest.raises(CaseBudgetExceededError):
            explain(MockProvider("normal"), case_id)
    finally:
        ai.cache.cache_client().delete(ai.cache.budget_key(case_id))
    assert value("finsight_case_budget_refusals_total") == refusals_before + 1
    assert value("finsight_model_calls_total", {"prompt": PROMPT, "model": "mock/mock", "result": "ok"}) == calls_before


class Down(Provider):
    name = "down"
    model = "down-model"
    url = "http://user:secret@127.0.0.1:9"

    def complete(self, prompt, schema, timeout, attempt=1, **limits) -> ProviderAnswer:
        raise ProviderUnavailable("connection refused")


def test_failovers_backup_answers_and_the_breaker_are_counted(no_wait):
    reset_breakers()
    failovers_before = value("finsight_model_failovers_total", {"reason": "unavailable"})
    backup_before = value("finsight_model_backup_answers_total", {"model": "mock/mock"})
    open_before = value("finsight_circuit_breaker_transitions_total", {"model": "down/down-model", "to": "open"})
    try:
        for number in range(3):
            explain(FailoverProvider(Down(), MockProvider("normal"), 30, 30))
        # The breaker is open now: straight to the backup, no failover line.
        explain(FailoverProvider(Down(), MockProvider("normal"), 30, 30))
    finally:
        reset_breakers()
    assert value("finsight_model_failovers_total", {"reason": "unavailable"}) == failovers_before + 3
    assert value("finsight_model_backup_answers_total", {"model": "mock/mock"}) == backup_before + 4
    assert value("finsight_circuit_breaker_transitions_total", {"model": "down/down-model", "to": "open"}) == open_before + 1


def test_no_label_holds_a_url_case_id_or_trace_id(no_wait):
    explain(MockProvider("normal"), case_id="test-metrics-secret-case")
    for family in REGISTRY.collect():
        for sample in family.samples:
            for label_value in sample.labels.values():
                assert "test-metrics-secret-case" not in label_value
                assert "trace-metrics" not in label_value
                assert "secret" not in label_value
                assert "127.0.0.1" not in label_value
                assert "Dubai Star" not in label_value


def test_every_provider_costs_zero_for_now():
    for provider in ["mock", "ollama", "failover", "scripted"]:
        assert metrics.cost_in_dollars(provider, 1000, 1000) == 0.0


# ---------- Jobs (R6) ----------


def run_job(job_function):
    wrapped = worker.counted_job("process_document", job_function)
    return asyncio.run(wrapped({}))


@pytest.mark.parametrize(
    "raised, result",
    [(None, "ok"), (Retry(defer=1), "retry"), (asyncio.CancelledError(), "timeout"),
     (TimeoutError(), "timeout"), (ValueError("x"), "error")],
)
def test_each_job_end_is_counted_and_raised_again(raised, result):
    async def job(ctx):
        if raised is not None:
            raise raised
        return "ready"

    labels = {"job_name": "process_document", "result": result}
    before = value("finsight_jobs_total", labels)
    if raised is None:
        assert run_job(job) == "ready"
    else:
        with pytest.raises(type(raised)):
            run_job(job)
    assert value("finsight_jobs_total", labels) == before + 1


def test_the_four_jobs_are_wrapped_and_the_sweeps_are_not():
    for function in worker.WorkerSettings.functions:
        assert hasattr(function.coroutine, "__wrapped__")
    for cron_job in worker.WorkerSettings.cron_jobs:
        assert not hasattr(cron_job.coroutine, "__wrapped__")


def test_the_worker_start_opens_its_metrics_page_only_with_a_port(monkeypatch):
    started = []

    def fake_start(port):
        started.append(port)
        return True

    monkeypatch.setattr(metrics, "start_worker_metrics_server", fake_start)
    monkeypatch.setattr(worker, "METRICS_PORT", 9555)
    worker.start_metrics_page()
    monkeypatch.setattr(worker, "METRICS_PORT", None)
    worker.start_metrics_page()
    assert started == [9555]


def test_the_worker_start_calls_the_metrics_page():
    import inspect

    assert "start_metrics_page()" in inspect.getsource(worker.startup)


# ---------- The worker's port setting (R6) ----------


@pytest.mark.parametrize("text, expected", [("9101", 9101), ("1024", 1024), ("65535", 65535), ("", None)])
def test_a_good_worker_port_is_read(monkeypatch, text, expected):
    monkeypatch.setenv("WORKER_METRICS_PORT", text)
    assert read_worker_metrics_port() == expected


def test_the_default_worker_port_is_9101(monkeypatch):
    monkeypatch.delenv("WORKER_METRICS_PORT", raising=False)
    assert read_worker_metrics_port() == 9101


@pytest.mark.parametrize("text", ["1023", "65536", "0", "-1", "91.01", "port", " 9101", "９１０１", "٩١٠١"])
def test_a_bad_worker_port_is_refused(monkeypatch, text):
    monkeypatch.setenv("WORKER_METRICS_PORT", text)
    with pytest.raises(SettingsError, match="WORKER_METRICS_PORT"):
        read_worker_metrics_port()


def test_a_taken_port_gives_one_warning_and_no_error(caplog):
    caplog.set_level(logging.WARNING, logger="observability.metrics")
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    try:
        port = taken.getsockname()[1]
        assert metrics.start_worker_metrics_server(port) is False
    finally:
        taken.close()
    assert f"worker metrics: port {port} not available" in caplog.text


# ---------- Several API processes (spec 15a, R3) ----------

# One API process: it counts some requests and ends.
COUNT_IN_A_PROCESS = """
import sys
from observability import metrics
for number in range(int(sys.argv[1])):
    metrics.count_request("GET", "/version", 200, 0.02)
"""


def test_the_page_adds_up_all_processes(tmp_path, monkeypatch):
    environment = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}
    for requests in ["3", "4"]:
        command = [sys.executable, "-c", COUNT_IN_A_PROCESS, requests]
        subprocess.run(command, cwd=BACKEND, env=environment, check=True)
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setattr(metrics, "queue_collector", metrics.QueueDepthCollector(lambda: 5))

    lines = metrics.metrics_page()[0].decode().splitlines()

    counted = 'finsight_http_requests_total{method="GET",route="/version",status="2xx"} 7.0'
    assert counted in lines
    # The histogram too: all 7 requests took 0.02 s, so the 0.025 s bucket holds them.
    bucket = 'finsight_http_request_seconds_bucket{le="0.025",method="GET",route="/version"} 7.0'
    assert bucket in lines
    assert "finsight_queue_depth 5.0" in lines
