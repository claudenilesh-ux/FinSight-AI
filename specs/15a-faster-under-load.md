# 15a: Faster under load

- **Status:** Approved (2026-12-25, after one spec check; its findings are applied below)
- **Roadmap item:** Phase 12 follow-up: the two next steps named in `docs/performance.md`
- **Branch:** `feat/15a-faster-under-load` (starts after the API rate limiting pull request is merged)

## Goal

Several people can use FinSight at once without waiting for each other. The Docker API runs as several processes instead of one, and a case's calculated ratios are kept until one of its documents changes, instead of being worked out again on every request.

Measured before writing this (cloud container, 4 CPUs, `deploy/perf.py`, 10 users): 1 process 80 requests per second (p95 188 ms), 2 processes 153 (123 ms), 4 processes 268 (89 ms). Memory of the `api` container: 110, 246 and 454 MB. `/analysis` alone takes 28 ms, the two other reads 4 to 5 ms.

## User steps

1. Nothing changes on the screen. `docker compose --profile app up -d --build --wait` starts the API with 2 processes.
2. On a bigger server, set `API_PROCESSES=4` in `.env` and start again.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **Start script** `backend/start_api.py`, the image's new `CMD`. It (1) reads `API_PROCESSES` (default 2; a whole number 1 to 4, anything else stops with one clear line and exit code 1), (2) imports `main` once, so a wrong setting ends the container with its own message and exit code 1 (Docker then tries again, as today), instead of uvicorn replacing a dying process forever while the container looks alive, (3) empties and creates the metrics folder (R3), (4) replaces itself (`os.execvpe`) with `uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log --no-proxy-headers --workers N --timeout-worker-healthcheck 30`. The most is 4 because each process may open 15 database connections and PostgreSQL allows 100 (4 × 15 for the API, 15 for the worker). `compose.yaml` passes `API_PROCESSES` to `api` only. The local start (`uvicorn main:app`) does not change. | `test_start_api.py`: the values, the refusals and the command; Docker: `LLM_PROVIDER=gemini` without a key, with `docker compose run`, exits 1 with the settings message |
| R2 | **Shared Gemini pace.** The pace of `GEMINI_SECONDS_BETWEEN_CALLS` is now kept in Redis (new `backend/ai/pace.py`), so all API processes and the worker together stay under Google's per-minute limit; today each process has its own pace. One Lua script, using Redis's own clock, takes the next free turn and returns the wait, or refuses when the wait is not under the caller's limit (the turn is then not taken), exactly like `reserve_turn`. The key is `gemini-pace`; it expires only after the next free turn has passed, so the pace never resets early, and it never holds the API key. When Redis fails, the process uses its own pace as today and logs one WARNING with the error type only. | `test_pace.py` against the test Redis: two callers get turns one gap apart; a turn that does not fit is refused and not taken; Redis down falls back to `reserve_turn`; `gemini-pace` is cleared before each of these tests. The existing pace tests test the process's own pace, so they force that path and stay as they are |
| R3 | **Metrics of all processes.** With several processes each one has its own counters, so `/metrics` would show one of them at random. When `PROMETHEUS_MULTIPROC_DIR` is set (only by `start_api.py`, `/tmp/finsight-metrics`), `metrics_page()` adds up the counters and histograms of all processes with `prometheus_client`'s `MultiProcessCollector`, and still adds the queue depth. Without it nothing changes. The folder is emptied at each start. Prometheus's own process and Python metrics are not shown in this mode (the board does not use them). | `test_metrics.py`: a child process with the folder set, the queue depth is there; smoke S10: 20 requests to `/version` raise its counter by exactly 20 |
| R4 | **Saved analysis** (new `backend/analysis_cache.py`). `analyse_case` reads the case row and its document list on every request, as today, and works out a **fingerprint**: SHA-256 of a JSON list, in list order, of the case id, company name, requested amount, currency, loan months and interest rate, then for each document its id, filename, status and `processed_at`, and the **code fingerprint** (R5). When Redis holds an analysis of this case with the same fingerprint, it is returned without reading the pages. Otherwise the analysis is worked out from that same document list and saved. Nothing has to be cleared for correctness: any upload, finished read, failure, delete or change of the case gives another fingerprint. All callers of `analyse_case` (the ratios screen, explanations, questions, memos, both agents, the graph, MCP) use it. `/trends` does not. | `test_analysis_cache.py`: second read does not load pages (counted) and is equal; upload, ready, failed, delete and each case field each give a fresh result |
| R5 | **Code fingerprint**: SHA-256 of every `.py` file under `calculations/`, `pdf/`, `checks/`, and of `validations/results.py`, `routes/cases.py`, in sorted order, each with its relative path, worked out when the module is imported at process start (never on first use: a `git pull` before the first analysis would name the new files while the old rules are loaded). A new version with changed rules therefore never shows ratios saved by the old rules. | test: a changed code fingerprint is a miss; a file changed after the import does not change the value |
| R6 | **Exact.** The saved value is `Analysis.model_dump_json()`, read back with `model_validate_json`. The answer is the same as without the cache, to the last character, amounts included (hard rule 2: the numbers are still Python's). | test over every sample statement: saved and fresh JSON are identical |
| R7 | **Case isolation** (hard rule 5). One Redis key per case, `analysis-cache:<SHA-256 of the case id>`, holding `{"fingerprint", "analysis"}`. The case id is in the key and in the fingerprint. | test: two cases with the same company, loan and file never share; an entry copied to another case's key is not used |
| R8 | **Expiry and delete.** An entry lives one day. Deleting a document also removes its case's entry, so a deleted file's figures normally leave Redis at once. An analysis already running at that moment can still save its entry afterwards; it is never used and is gone within a day. | test: TTL is set; delete removes the key |
| R9 | **Redis failing never fails a request**: the analysis is worked out as today; one WARNING with the error type. A failed read skips the write, so a frozen Redis costs at most one 0.5 s wait. A broken or old-shaped entry counts as missing. | test: Redis down, invalid JSON, wrong shape |
| R10 | **Switch** `ANALYSIS_CACHE` = `on` (default) or `off`; anything else stops the API and the worker at start. The API tests run with it off (many change rows by hand), except the tests of this spec. The evals run with it on. `compose.yaml` passes it to the containers. Documented in `.env.example`. | settings test; smoke S7 compares it; eval gate unchanged |
| R11 | **Measured.** `deploy/perf.py` runs before and after on the same machine; `docs/performance.md` gets the new numbers for 1, 2 and 4 processes. The budgets stay. | the document |

## Edge cases

- A document finishes while the analysis is being worked out: it was "processing" in the list, so the saved fingerprint says "processing"; the next request sees "ready" and works it out again.
- A document is deleted while the analysis is being worked out: the entry is saved under a fingerprint that names a document that no longer exists, so it is never used, and it expires within a day.
- Two processes work out the same analysis at once: both save the same value.
- A case without documents: saved like any other.
- The circuit breaker (spec 11a) stays per process: each process finds out by itself that a model is down, at most 3 failed calls each. Accepted.
- One process dies: uvicorn starts a new one, the others keep answering.

## Shared contract

No address, field or table changes. New settings: `API_PROCESSES` (Docker only) and `ANALYSIS_CACHE`.

## Out of scope

Saving trends, the graph or search results; several `api` containers or a load balancer; several workers.

## Evals

| Suite | Case | Expected result |
|---|---|---|
| All suites | the gate against `evals/baseline.json`, with the analysis cache on | no metric drops |
| Smoke | S10: 20 × `GET /version` on the API port | the sum over processes rises by exactly 20 |
| Smoke | S11: the `api` container has `API_PROCESSES` processes serving | 2 by default |
| Performance | `deploy/perf.py` full run | 4 of 4 within budget; read rate higher than with 1 process |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `backend/start_api.py`, `backend/Dockerfile`, `compose.yaml`, `backend/observability/metrics.py`, `deploy/smoke.py`, their tests | nothing | R1, R3 |
| 2 | `backend/ai/pace.py`, `backend/ai/providers.py`, tests | nothing | R2 |
| 3 | `backend/analysis_cache.py`, `backend/routes/cases.py`, `routes/trends.py`, `routes/documents.py`, `backend/main.py`, `backend/worker.py`, `backend/tests/conftest.py`, `evals/run.py`, tests | nothing | R4 to R10 |
| 4 | `.env.example`, `docs/performance.md`, `docs/deployment.md`, `docs/architecture.md`, tracker | 1 to 3 | R11 |

## Result

Built as PR 48. The build verifier passed it (one round; three small points, fixed): a 45 second stress run with 3 processes and a real worker compared 374 saved analyses with fresh ones and found none out of date; 6 processes took 30 Gemini turns with an even gap. Smoke 11 of 11, performance 4 of 4, reads from 80 to 433 a second with 2 processes. Known gaps are in the tracker.
