# 11d: OpenTelemetry tracing with Jaeger

- **Status:** Approved (2026-12-23, two spec checks; check 2's findings N1, N2 and n1 to n13 fixed in the spec). Built after the Gemini provider (Nilesh's request, 2026-12-23).
- **Roadmap item:** Phase 11, "OpenTelemetry tracing"
- **Branch:** `feat/11d-tracing`

## Goal

A developer can open one request or one background job in Jaeger and see where its time went: the API request, each model call and each of its attempts, the cache, the failover to the backup model, each embedding call, each agent step (with its tool), and each node of a multi-agent review. Metrics (11c) say *that* something is slow or failing; a trace says *where*.

## User steps

1. `docker compose --profile observability up -d --wait` now also starts Jaeger (UI on http://localhost:16686).
2. In `.env`: `TRACING=on` (the API and the worker send spans to `TRACING_URL`, by default `http://127.0.0.1:4318`).
3. Use the app, for example ask for a ratio explanation or run a review.
4. In Jaeger, pick service `finsight-api` or `finsight-worker` and open a trace: a tree of spans with their times and attributes.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Libraries | `opentelemetry-api==1.46.2`, `opentelemetry-sdk==1.46.2`, `opentelemetry-exporter-otlp-proto-http==1.46.2` (latest stable, checked 2026-12-23). No instrumentation package: the spans are written by hand where the code already logs. | Stable versions only; one place to read. |
| One module, own provider | `backend/observability/tracing.py` is the only file in `backend/` (tests included) that imports `opentelemetry`. It keeps its **own** `TracerProvider` in the module and never calls `trace.set_tracer_provider` (the global provider can be set only once per process, and setting it would switch on FastAPI 0.168's built-in tracing, which records `url.query`, such as a search question). `main.py` also builds the app with `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})`, so FastAPI never traces by itself. | One place to test; on and off can be switched in one process (tests, evals); no leak through FastAPI. |
| The module's functions | `set_up_tracing(service_name, exporter=None)`: with `exporter` given it always sets up (whatever `TRACING` says; tests and evals); without it, only when `TRACING` is on, builds the provider with a `BatchSpanProcessor` over the OTLP HTTP exporter; with `exporter` given (tests, evals) it uses a `SimpleSpanProcessor` over that exporter instead, so spans are there at once. `stop_tracing()`: shuts down and drops the provider (back to off). `tracing_is_on()`: True while a provider is set. `use_memory_exporter(service_name)`: calls `set_up_tracing` with the SDK's in-memory exporter and returns it (so tests need no `opentelemetry` import). `finished_spans(exporter)`: the spans as plain dicts (`name`, `parent`, `attributes`, `events`, `status`, `status_description`). `span(name, attributes=None, parent=None)`: context manager that makes the span current and yields an object with `set_attributes(dict)` and `rename(name)`; it uses the no-op tracer when tracing is off. `add_event(name, attributes)`: on the current span. `current_context()`. | Values known only at the end (result, tokens, the route template) are set with `set_attributes`; the HTTP span is renamed once the route is known. |
| Exceptions | Every span is started with `record_exception=False` and `set_status_on_exception=False` (the SDK's defaults would record the exception message and stack trace). `span()` catches `BaseException` (so also `asyncio.CancelledError`, an arq timeout), sets status ERROR with the exception **type name only** as description, and raises it again unchanged. It takes `not_errors=(...)`: exception types that leave the span without ERROR (the job span passes `arq.Retry`). | Exception messages can hold document text (hard rule 4). |
| Settings | `TRACING`: `on` or `off`; empty or missing means off; anything else (`yes`, `ON `, `on ` with a space is refused too) refuses the start. `TRACING_URL`: the OTLP HTTP base address (default `http://127.0.0.1:4318`), read and checked only when tracing is on: `http` or `https`, a host, no user or password in it; a trailing `/` is removed and `/v1/traces` appended by our code; a query, a fragment or a port outside 1 to 65535 is refused. The exporter is given its address, `headers={}`, `timeout=5` and `compression=Compression.NoCompression` in code, so the standard `OTEL_EXPORTER_OTLP_*` address, headers and compression variables have no effect; the TLS certificate variables and `OTEL_SDK_DISABLED` are still read by the libraries (documented in `.env.example`, not used by us). Read by `read_tracing_settings()` in `tracing.py`, which raises `TracingSettingsError`; `worker.py` reads it at import next to its other settings and stops with "Worker settings in .env: ..."; `main.py` reads it at import like `read_settings()`. Tests and evals set `TRACING=""` (set to empty, never removed: `load_dotenv`). | Same rules as every other setting (mistakes.md: empty is missing; set, never remove). Our own names avoid the exporter's own rules for its variables. |
| Export | `BatchSpanProcessor` over `OTLPSpanExporter(endpoint=<TRACING_URL>/v1/traces, timeout=5)`. Export runs in the processor's thread; a stopped Jaeger never slows a request, and the SDK logs its export error at WARNING. At exit, `stop_tracing()` (registered with `atexit` and called from the worker's `shutdown`) calls only `provider.shutdown()`, which flushes; with a collector that never answers this takes up to 10 s (two 5 s exporter timeouts measured by the spec check), so the limit is 10 s. | Local, free, never blocks the app. |
| Services | `finsight-api` (set up when `main.py` is imported) and `finsight-worker` (set up in `worker.py` `startup`). | Jaeger lists them apart. |
| Attributes | Only the keys of the Shared contract. Ids are given as `str(...)` (the SDK warns about a UUID object). Never prompt text, document text, model output, a question, a file name, a URL, an exception message. The model label is cut at `@` as in 11c. | Traces leave the process. Case ids are fine in a local trace (they are how a trace is found), unlike metric labels. |
| Threads | `span(parent=...)` makes the new span current, so model spans of a node nest under it. `ReviewNodes` keeps `current_context()` when it is built (inside the job span) and passes it as `parent=` to every node span, so the three parallel analysts are children of the job span whatever thread runs them. `asyncio.to_thread` copies the context already. | Context does not always follow a thread pool. |
| Jobs | A job's trace starts in the worker (a new root span). It carries the document or run id from the job's arguments; the request that queued it is a different trace, found by the same id. Passing a `traceparent` through the queue is not done (it would change every job's arguments, and arq logs them). | Small and safe; a known gap. |
| Jaeger | `jaegertracing/jaeger:2.23.0` (exists, checked 2026-12-23) under the profile `observability`, UI `127.0.0.1:16686`, OTLP HTTP `127.0.0.1:4318`, in-memory storage (gone after a restart), health check `wget` on `http://127.0.0.1:13133/status` (the image has `wget`, checked). It stays on the compose network on Linux too (the API and worker push to the published `127.0.0.1:4318`), so `monitoring/compose.linux.yaml` is not changed. | Free, local, loopback only. |

## Shared contract

Spans (name: attributes; `int` and `str` only):

| Span | Attributes | Set when |
|---|---|---|
| `HTTP <METHOD> <route>` (started as `HTTP <METHOD>`, renamed after `call_next` with the 11c `method_label` and `route_template`) | `http.request.method` (the 11c method label), `http.route` (template or `unmatched`), `http.response.status_code` (int, the real code such as 404; 500 when an exception escaped; none when the client went away, `CancelledError`, which gives ERROR only) | end |
| `model.generate` | `finsight.prompt` (prompt label, e.g. `explain_ratio v1`), `finsight.case_id`, `finsight.trace_id`, `finsight.model` (11c model label of the provider), `finsight.attempts` (int), `finsight.result` (`ok`; `cached` for a cache hit; for a `ModelOutputError` its `problem` word: `invalid_output`, `number_check_failed`, `answer_check_failed`, `guard_check_failed`; `unavailable` for `ModelUnavailableError`; `case_budget` for `CaseBudgetExceededError`; `error` for any other exception), `finsight.tokens_in`, `finsight.tokens_out` (int), `finsight.cached` (`yes`/`no`) | start: prompt, case, trace, model; end: the rest |
| `model.attempt` | `finsight.attempt` (int), `finsight.result` (the gateway's attempt result word), `finsight.model` (the label of the model that answered, `mock/mock` after a failover), `finsight.tokens_in`, `finsight.tokens_out`, `finsight.latency_ms` (int) | end |
| `model.embed` | `finsight.purpose`, `finsight.model`, `finsight.inputs` (int), `finsight.result` (`ok`, or the embedding error's word: `invalid_output`, `wrong_size`, `unavailable`; `error` for any other exception) | end |
| `job <name>` (name one of `process_document`, `index_document`, `run_agent`, `run_review`) | `finsight.job`, `finsight.try` (int, arq's `job_try`), `finsight.document_id` or `finsight.run_id` (from the arguments), `finsight.result` (`ok`, `retry`, `timeout`, `error`) | start: job, try, id; end: result |
| `agent.step` (memo agent `one_step`, review agents `one_tool_step`) | `finsight.run_id`, `finsight.step` (int), `finsight.tool` (the fixed tool name, or `none` when the model gave no valid action), `finsight.outcome` (the step's status word) | end |
| `review.node <node>` (node one of the 8 graph nodes) | `finsight.run_id`, `finsight.node` | start |

Events (on the current span):

| Event | Attributes | On |
|---|---|---|
| `model.failover` | `finsight.reason` (11a reason word), `finsight.from`, `finsight.to` (11c model labels) | the attempt span |
| `cache.hit`, `cache.miss`, `cache.stored`, `cache.rejected` | none | the generate span |
| `case_budget.refused` | `finsight.used`, `finsight.budget` (int) | the generate span |

Status: ERROR with description = exception type name (`ModelOutputError`, `CaseBudgetExceededError`, `CancelledError` ...) on every span an exception leaves; a job span with result `retry` is not an error.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | The three libraries pinned in `backend/requirements.txt`; only `backend/observability/tracing.py` imports `opentelemetry` in `backend/` (tests included; a test greps). | test |
| R2 | `read_tracing_settings()`: `TRACING` on/off/empty/missing, every other value refused (each with a test, also `on ` and `ＯＮ`); `TRACING_URL` checked only when on (bad scheme, no host, user:password, query, fragment, bad port, trailing slash stripped, empty → default). | unit tests |
| R2b | The worker stops with "Worker settings in .env: ..." on a bad tracing setting (Task 2). | unit test |
| R3 | Off: `span()` works (yields an object whose `set_attributes` and `rename` do nothing), nothing is exported, no processor thread is started; `stop_tracing()` then `use_memory_exporter()` then `stop_tracing()` in one process switches on and off again. | unit tests |
| R4 | Every span and event of the Shared contract, with exactly those names, keys and words, made at the place named there. | unit tests with `use_memory_exporter` |
| R5 | No span name, attribute value, event attribute or status description holds prompt text, document text, model output, a question, a URL, a file name or an exception message; a `GET /cases/{id}/search?q=<question>` request on a case with one indexed document (hybrid mode) gives our HTTP span and its `model.embed` child, and the question appears in neither; a test checks that `main.app` is built with FastAPI's telemetry switched off (`tracing`, `metrics`, `logs` all False), and a subprocess test with a global provider set shows FastAPI makes no span. | test scanning every span of the R4 tests; API test; eval row T6 |
| R6 | The HTTP span is named with the route template and has the status code (int); `/metrics` gets no span; an exception gives status code 500 and ERROR. | API test |
| R7 | Each of the four jobs gives one root `job <name>` span with its result; ERROR on `error` and `timeout` (also `CancelledError`), not on `retry`; model and embedding spans made during the job are its children. | unit test |
| R8 | Memo agent: one `agent.step` per step; review: one `review.node` per node that ran, and one `agent.step` per review agent step, all under the job span, the three analysts included. | unit tests |
| R9 | `compose.yaml` service `jaeger` (profile `observability`, pinned image, loopback ports, health check); `.env.example` (`TRACING`, `TRACING_URL`); README section; architecture 2.9; roadmap Phase 11; tracker; screenshot `docs/screenshots/jaeger-trace.png` of a real explanation trace with a failover. | real check |

## Edge cases

- Jaeger not running with `TRACING=on`: requests and jobs behave exactly as before; the SDK logs its export failure at WARNING.
- Bad settings: the start is refused, naming the setting (R2).
- An exception inside a span: ERROR with the type name only, the exception raised again unchanged.
- A span with no parent (a direct call in a test): a root span.
- Exit: `stop_tracing()` takes at most about 10 s with a collector that never answers.
- A streamed `/ask` answer: the HTTP span ends when the response starts (the 11c middleware), so its model and embedding calls become children of an HTTP span that has already ended (Starlette copies the context into the stream); Jaeger shows them past the end of their parent (known gap, as in 11c).

## Out of scope

Passing the trace from the request to the job. Frontend traces. Sampling. Logs in Jaeger. Exemplars. Tracing eval runs. Tool spans inside a step (the step span names its tool).

## Evals

New in-process suite `tracing`, mock only, placed before `red_team` (the judge stays last). It calls `use_memory_exporter("finsight-evals")` at its start (no `TRACING` needed) and `stop_tracing()` at its end. Every row uses `generate("explain_ratio", failover.DATA, ExplanationOutput, ...)`, `cache=False` except T3. It sets, and gives back at the end (set, never removed): `LLM_CACHE=on`, `CASE_DAILY_TOKEN_BUDGET=""`, `LLM_FALLBACK_PROVIDER=""`, `REDIS_URL` to the evals' database 1; it uses the fake clock of `failover.py` (gateway `now` and `wait`, `ai.providers.now`, `set_breaker_clock`) and `reset_breakers()` at start and end. Every row has its own case id `eval-tracing-<row>-<uuid>` and clears the exporter first. T4 really tries `127.0.0.1:9` (refused at once, reason `unavailable`).

| Row | Case | Expected (worked out by hand from the gateway) |
|---|---|---|
| T1 normal | one `generate()` with `MockProvider("normal")`, `cache=False` | 1 `model.generate` (result `ok`, attempts 1, cached `no`) with 1 `model.attempt` child (attempt 1, result `ok`); its tokens equal the `GatewayResult`'s |
| T2 broken | `MockProvider("broken_json")` | 1 `model.generate`, result `invalid_output`, status ERROR `ModelOutputError`, attempts 3, with 3 `model.attempt` children, each result `invalid_output` |
| T3 cache | the same prompt twice, `cache=True` | first `model.generate`: events `cache.miss` and `cache.stored`, 1 attempt; second: event `cache.hit`, result `cached`, cached `yes`, 0 attempt children |
| T4 failover | `FailoverProvider(OllamaProvider("http://127.0.0.1:9", "llama3.2:3b"), MockProvider("normal"), 30, 30)` | 1 `model.generate` result `ok`; its 1 attempt has model `mock/mock` and 1 `model.failover` event: reason `unavailable`, from `ollama/llama3.2:3b`, to `mock/mock` |
| T5 budget | `CASE_DAILY_TOKEN_BUDGET=100` for the row, `add_tokens(case, 100)` first | 1 `model.generate`, result `case_budget`, status ERROR `CaseBudgetExceededError`, event `case_budget.refused` (used 100, budget 100), 0 attempts |
| T6 private | every span of T1 to T5 | 0 names, values or descriptions holding `Dubai Star`, any 20-character piece of the built prompt text, `127.0.0.1`, `http` or the mock's answer text |
| T7 off | `stop_tracing()`, one `generate()` | `tracing_is_on()` is False and the object `span()` yields is the no-op kind (its span is not recording); `spans_when_off` counts recording spans: 0. Broken once on purpose (a `stop_tracing` that keeps the provider), the row must fail |

Metrics: `span_trees_correct` = share of T1 to T5 matched (5 of 5, pass mark 1.0, higher is better), `private_values` (count, pass mark 0, `higher_is_better: false`), `spans_when_off` (count, pass mark 0, `higher_is_better: false`), `rows` (higher is better).

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/tracing_eval.py`, `evals/run.py` (suite and `set_server_env` `TRACING=""`), `evals/tests/test_run_results.py`, `evals/README.md` | nothing | suite runs and fails; `evals/tests` and `.claude/loop` pass |
| 1 | `backend/observability/tracing.py`, `backend/requirements.txt`, `backend/tests/test_tracing.py` | nothing | R1 to R3 |
| 2 | `backend/ai/gateway.py`, `backend/ai/providers.py`, `backend/routes/metrics.py`, `backend/main.py`, `backend/worker.py`, `backend/agents/loop.py`, `backend/agents/review_loop.py`, `backend/agents/review_graph.py`, `backend/tests/test_tracing_spans.py`, `backend/tests/test_tracing_api.py`, `backend/tests/conftest.py` | 1 | R2b, R4 to R8 |
| 3 | `compose.yaml`, `.env.example`, README, docs, screenshot, `evals/baseline.json` | 0 to 2 | R9; gate passes |

## Result

Filled in at the end.
