# Every Prometheus metric of FinSight AI (spec 11c), and one small function per event.
#
# This is the only file that imports prometheus_client, like the LLM gateway is the only
# place that calls a model. Other code calls the functions below at the place where it
# already writes a log line ("model call:", "model cache:", ...).
#
# Labels only ever hold words from fixed lists and the model's name. Never a case id, a
# trace id, a file name or any text: every new label value makes a new time series, and
# ids would copy private data into the metrics store.

import logging
import os

from prometheus_client import (
    CONTENT_TYPE_PLAIN_0_0_4,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    start_http_server,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.multiprocess import MultiProcessCollector

from ai.pricing import cost_of

logger = logging.getLogger("observability.metrics")

# How long things take, in seconds. The library's default buckets stop at 10 s, and an
# Ollama call may take up to a minute.
HTTP_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
MODEL_BUCKETS = (0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60, 120)

# The HTTP methods that get their own label value. Any other word becomes "other",
# because a client can send any method word.
KNOWN_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")

# The providers whose tokens cost nothing: both run on this computer. The failover
# wrapper's failed attempts carry its own name. A paid provider (only with Nilesh's
# approval) must add its prices here.
FREE_PROVIDERS = ("mock", "ollama", "failover")

# The results of one background job (spec 11c, Decisions, "Jobs").
JOB_RESULTS = ("ok", "retry", "timeout", "error")

# ---------- The metrics ----------

HTTP_REQUESTS = Counter(
    "finsight_http_requests_total",
    "API requests, by method, route template and status class.",
    ["method", "route", "status"],
)
HTTP_SECONDS = Histogram(
    "finsight_http_request_seconds",
    "How long API requests take, by method and route template.",
    ["method", "route"],
    buckets=HTTP_BUCKETS,
)
MODEL_CALLS = Counter(
    "finsight_model_calls_total",
    "Model call attempts, by prompt, model and result.",
    ["prompt", "model", "result"],
)
MODEL_SECONDS = Histogram(
    "finsight_model_call_seconds",
    "How long one model call attempt takes, by prompt and model.",
    ["prompt", "model"],
    buckets=MODEL_BUCKETS,
)
MODEL_TOKENS = Counter(
    "finsight_model_tokens_total",
    "Tokens sent to (in) and written by (out) the model.",
    ["prompt", "model", "direction"],
)
MODEL_COST = Counter(
    "finsight_model_cost_dollars_total",
    "What the model calls cost, in US dollars (0 for local models).",
    ["model"],
)
FAILOVERS = Counter(
    "finsight_model_failovers_total",
    "Calls that went from the main model to the backup, by the main model's failure.",
    ["reason"],
)
BACKUP_ANSWERS = Counter(
    "finsight_model_backup_answers_total",
    "Attempts answered by the backup model.",
    ["model"],
)
BREAKER_CHANGES = Counter(
    "finsight_circuit_breaker_transitions_total",
    "Circuit breaker changes, by model and the new state.",
    ["model", "to"],
)
CACHE_EVENTS = Counter(
    "finsight_cache_events_total",
    "Answer cache events: hit, miss, stored, rejected.",
    ["result"],
)
BUDGET_REFUSALS = Counter(
    "finsight_case_budget_refusals_total",
    "Model calls refused because the case used its daily token budget.",
)
JOBS = Counter(
    "finsight_jobs_total",
    "Background jobs, by job and result (ok, retry, timeout, error).",
    # Not "job": Prometheus gives every series a "job" label of its own (the scrape
    # job), which would rename ours to "exported_job" (found in the real run).
    ["job_name", "result"],
)
QUEUE_DEPTH_NAME = "finsight_queue_depth"
QUEUE_DEPTH_HELP = "Jobs waiting in the queue, also deferred retries (read when scraped)."

# Every metric name a board query may use, with its labels. The board check
# (observability/dashboard.py) reads this list; a test compares it with the metrics above.
METRIC_LABELS = {
    "finsight_http_requests_total": ("method", "route", "status"),
    "finsight_http_request_seconds": ("method", "route"),
    "finsight_model_calls_total": ("prompt", "model", "result"),
    "finsight_model_call_seconds": ("prompt", "model"),
    "finsight_model_tokens_total": ("prompt", "model", "direction"),
    "finsight_model_cost_dollars_total": ("model",),
    "finsight_model_failovers_total": ("reason",),
    "finsight_model_backup_answers_total": ("model",),
    "finsight_circuit_breaker_transitions_total": ("model", "to"),
    "finsight_cache_events_total": ("result",),
    "finsight_case_budget_refusals_total": (),
    "finsight_jobs_total": ("job_name", "result"),
    QUEUE_DEPTH_NAME: (),
}
HISTOGRAMS = ("finsight_http_request_seconds", "finsight_model_call_seconds")


# ---------- Label helpers ----------


def metric_model_label(label: str) -> str:
    """'ollama/llama3.2:3b@http://user:secret@host' becomes 'ollama/llama3.2:3b'.
    A URL can hold a password, so it never reaches a label."""
    position = label.find("@")
    if position == -1:
        return label
    return label[:position]


def method_label(method: str) -> str:
    upper = method.upper()
    if upper in KNOWN_METHODS:
        return upper
    return "other"


def status_label(status_code: int) -> str:
    """200 becomes '2xx'. Anything outside 100 to 599 is 'other'."""
    if status_code < 100 or status_code > 599:
        return "other"
    return str(status_code // 100) + "xx"


# ---------- One function per event ----------


def count_request(method: str, route: str, status_code: int, seconds: float) -> None:
    method_word = method_label(method)
    HTTP_REQUESTS.labels(method_word, route, status_label(status_code)).inc()
    HTTP_SECONDS.labels(method_word, route).observe(seconds)


def count_model_call(
    prompt: str,
    provider: str,
    model: str,
    result: str,
    tokens_in: int,
    tokens_out: int,
    seconds: float,
) -> None:
    """One model call attempt, where the gateway writes its 'model call:' line."""
    model_word = metric_model_label(provider + "/" + model)
    MODEL_CALLS.labels(prompt, model_word, result).inc()
    MODEL_SECONDS.labels(prompt, model_word).observe(seconds)
    MODEL_TOKENS.labels(prompt, model_word, "in").inc(tokens_in)
    MODEL_TOKENS.labels(prompt, model_word, "out").inc(tokens_out)
    MODEL_COST.labels(model_word).inc(cost_in_dollars(provider, tokens_in, tokens_out))


# The cost as a float, because Prometheus counters are floats. The amount itself is a
# Decimal from ai/pricing.py (spec 11e): Gemini uses its price settings, every other
# provider (mock, Ollama, a test's fake model) costs 0.
def cost_in_dollars(provider: str, tokens_in: int, tokens_out: int) -> float:
    if provider in FREE_PROVIDERS:
        return 0.0
    return float(cost_of(provider, tokens_in, tokens_out))


def count_failover(reason: str) -> None:
    FAILOVERS.labels(reason).inc()


def count_backup_answer(provider: str, model: str) -> None:
    BACKUP_ANSWERS.labels(metric_model_label(provider + "/" + model)).inc()


def count_breaker_change(breaker_label: str, new_state: str) -> None:
    BREAKER_CHANGES.labels(metric_model_label(breaker_label), new_state).inc()


def count_cache(result: str) -> None:
    CACHE_EVENTS.labels(result).inc()


def count_budget_refusal() -> None:
    BUDGET_REFUSALS.inc()


def count_job(job: str, result: str) -> None:
    JOBS.labels(job, result).inc()


class QueueDepthCollector:
    """Reads the queue depth each time the metrics are scraped. `read_depth` returns
    the number of waiting jobs, or None when Redis did not answer: then the gauge is
    left out of that scrape."""

    def __init__(self, read_depth):
        self.read_depth = read_depth

    def describe(self):
        # Describing reads nothing: registering must not call Redis.
        return [GaugeMetricFamily(QUEUE_DEPTH_NAME, QUEUE_DEPTH_HELP)]

    def collect(self):
        depth = self.read_depth()
        if depth is None:
            return []
        family = GaugeMetricFamily(QUEUE_DEPTH_NAME, QUEUE_DEPTH_HELP)
        family.add_metric([], depth)
        return [family]


queue_collector: QueueDepthCollector | None = None


def watch_queue_depth(read_depth) -> None:
    """Called once by the API: from then on every scrape reads the queue depth."""
    global queue_collector
    if queue_collector is not None:
        REGISTRY.unregister(queue_collector)
    queue_collector = QueueDepthCollector(read_depth)
    REGISTRY.register(queue_collector)


# ---------- Serving the metrics ----------


# start_api.py sets this when the API runs as several processes (spec 15a, R3). Each
# process then writes its counters into this folder.
PROCESSES_FOLDER_KEY = "PROMETHEUS_MULTIPROC_DIR"


# The counters of all API processes added up, and the queue depth.
def registry_of_all_processes(folder: str) -> CollectorRegistry:
    registry = CollectorRegistry()
    MultiProcessCollector(registry, path=folder)
    if queue_collector is not None:
        registry.register(queue_collector)
    return registry


def metrics_page() -> tuple[bytes, str]:
    """The text Prometheus reads, and its content type (format 0.0.4, read everywhere)."""
    folder = os.environ.get(PROCESSES_FOLDER_KEY, "")
    registry = REGISTRY
    if folder != "":
        registry = registry_of_all_processes(folder)
    return generate_latest(registry), CONTENT_TYPE_PLAIN_0_0_4


def start_worker_metrics_server(port: int) -> bool:
    """Serves the worker's metrics on 127.0.0.1 only (the library's default is every
    address). A port that is taken gives one WARNING; the worker runs on without them."""
    try:
        start_http_server(port, addr="127.0.0.1")
    except OSError as error:
        logger.warning("worker metrics: port %d not available (%s)", port, type(error).__name__)
        return False
    return True
