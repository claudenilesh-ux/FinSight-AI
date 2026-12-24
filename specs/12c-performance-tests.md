# 12c: Performance tests

- **Status:** Approved (2026-12-24, after two spec checks; the second one's serious finding N1 and its small findings are applied)
- **Roadmap item:** Phase 12, "performance tests" (the last open part of Phase 12)
- **Branch:** `feat/12c-performance-tests`

## Goal

Know, with numbers, how fast the main paths of FinSight are and where they slow down under load: reading the case list and the analysis, hybrid search, and processing uploaded statements. A repeatable script measures them against the Docker app (spec 12b) with the free mock model, writes a report, and fails when a path is clearly slower than its budget. This gives Nilesh real p50/p95 numbers and one measured bottleneck to talk about in an interview.

## User steps

1. Start the Docker app in the smoke project (spec 12b, `docs/deployment.md`).
2. `python deploy/perf.py` (about 2 minutes).
3. Read the table it prints and `docs/performance.md`, where the last measured run is recorded.

## Decisions

- **No new library.** The load is made with `asyncio` and `httpx2.AsyncClient` (already pinned). Locust or k6 would add a tool for a few dozen lines of work.
- **Against the Docker app with the mock model and mock embeddings**, so the numbers measure FinSight's own code, the database and the queue, not a model's speed. A real model's latency is already in the Grafana board (spec 11c).
- **Its own data.** The script creates its own cases in the smoke project, named "Al Noor Foods LLC" like the sample's company (a different name would make the ownership check exclude the sample, and search and analysis would skip their real work), and keeps their ids. It refuses the project `finsight`, like `deploy/smoke.py`.
- **Budgets are loose on purpose** (about 7 or more times the value measured in the first spec check: read p95 about 200 ms, search p95 about 85 ms), so the CI job fails only on a real slowdown, not on a slow CI machine. The measured numbers are recorded in `docs/performance.md`; the budgets are the gate.
- **CI runs a short version** (fewer requests) inside the existing "Docker app" job, after the smoke checks.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `deploy/perf.py` takes `--project`, `--web`, `--api` (same defaults as `deploy/smoke.py`; the project `finsight` is refused with exit code 2 unless `--mine` is given) and `--quick` (CI size). It uses only the standard library and `httpx2`. | run it |
| R2 | Setup: creates one case with exactly `deploy/smoke.py`'s NEW_CASE ("Al Noor Foods LLC"), uploads `samples/1-balance-sheet.pdf`, waits up to 60 s until its `status` is `ready` and up to 120 s until its `search_status` is `indexed` (it stops at once if either is `failed`), then checks that the analysis has `current_ratio` `"1.10"` and that a search for "current assets" returns at least one result. Scenarios run in this order: setup, read, search, upload (so the upload scenario's indexing never competes with search). If setup fails, every scenario is reported `NOT RUN` and the script exits 1. | run it |
| R3 | Scenario **read**, through the web address: `GET /api/cases?limit=20`, `GET /api/cases/{id}` and `GET /api/cases/{id}/analysis` in turn, 10 concurrent users, 300 requests in all, 100 per endpoint (90 and 30 with `--quick`). Before it, a **single-user pass**: 10 requests of each of the three endpoints one after another (5 with `--quick`), so the report shows each endpoint's time without load next to its time under load. | report |
| R4 | Scenario **search**, through the web address: `GET /api/cases/{id}/search?q=...&mode=hybrid&k=5` with 5 fixed questions in turn, in the sample's own words ("current assets", "cash and bank balances", "trade receivables", "total equity", "inventory"), 5 concurrent users, 100 requests (30 with `--quick`). The sample is one page, one chunk, so each search returns that one chunk: this measures the whole hybrid path (query embedding, keyword and vector search, merge), not ranking over many chunks. | report |
| R5 | Scenario **upload**, through the web address: first create 10 new cases (the same body as setup; the name only matters for setup), then send one upload of `samples/1-balance-sheet.pdf` to each at once (4 with `--quick`). Measures each upload's answer time, and the time from sending the first upload until every document is `ready` (polled every 0.5 s), as total seconds and documents per minute. A non-202 answer counts against **upload answer**; a document that ends `failed` or is not `ready` within 120 s counts against **upload processing**. Search indexing is not waited for here. | report |
| R6 | For each request scenario it reports count, errors, p50, p95 and max latency in ms, and requests per second (count divided by the scenario's wall-clock seconds); the read scenario also reports p50 and p95 per endpoint, under load and in the single-user pass. An error is any status other than 2xx, a connection error or a 30 s timeout; only answered requests' times enter the percentiles. Percentiles are nearest-rank on the sorted list: the value at 1-based rank `(p * N + 99) // 100`. For the values 1..N: N=1 gives p50 1, p95 1; N=2 gives 1 and 2; N=10 gives 5 and 10; N=101 gives 51 and 96. An empty list has no percentile (shown as `-`, and that scenario fails). For upload: the p95 of the answer time, the total seconds until all are ready, and documents per minute. | unit tests |
| R7 | Budgets (the gate): errors 0 in every scenario; read p95 (all three endpoints together, under load) ≤ 1,500 ms; search p95 ≤ 1,500 ms; upload answer p95 ≤ 2,000 ms; all uploads ready within 120 s of the first upload sent. Any broken budget prints `FAIL` with the number and its budget, and the script exits 1. | run it; a test of the budget check |
| R8 | The last line is `perf: N of 4 within budget` (read, search, upload answer, upload processing). | run it |
| R9 | In the CI job "Docker app", the `setup-python` and pip steps move before "Start the whole app" and install `httpx2==2.18.1 pytest==9.2.0`; then `python -m pytest deploy/tests` from the repo root (no backend conftest or database is collected); then the app start, `deploy/smoke.py`, and `python deploy/perf.py --quick`. | CI |
| R10 | `docs/performance.md`: how to run it, what each scenario measures, the budgets and why they are loose, the numbers of one full run in this cloud container (date, machine CPU count, Docker versions), the slowest path found and why (one paragraph, from the numbers: each endpoint alone against under load), and what is not measured (a real model, search indexing time after an upload, many users on many cases, the frontend). `docs/deployment.md` and README link to it. | judge reads |
| R11 | `deploy/tests/conftest.py` puts `deploy/` on `sys.path` (as `evals/tests/conftest.py` does for `evals/`), so the tests `import perf`. `deploy/tests/test_perf.py` (run with `python -m pytest deploy/tests`): the percentile values listed in R6 and the empty list, the report line, the budget check (on the limit passes, 1 ms over fails), the `finsight` refusal (exit code 2). CI runs `deploy/tests` in the "Docker app" job. | tests |

## Edge cases

- The app is not up: setup fails with a clear "could not reach" line, scenarios `NOT RUN`, exit 1 (never counted as within budget).
- A request times out (30 s): counted as an error.
- Search not `indexed` within 120 s, or the sample not used (no `current_ratio` 1.10, or no search result): setup fails (R2), never a fast empty search.
- A scenario raises an exception: its line is `FAIL` with the error type, the other scenarios still run, and the script exits 1.
- A second run straight after a first: the worker has one indexing turn and a job that finds it busy comes back 15 to 20 s later, so setup may wait longer for `indexed`; it waits up to 120 s, and the measured wait of a second run is written in `docs/performance.md`. `docs/performance.md` says so.
- With `--mine`, each run adds 11 "Perf" cases to the person's own data; `docs/performance.md` says so.
- The perf cases stay in the smoke project's database; they are removed with `down -v` like everything else there.

## Out of scope

Real models, the frontend's own speed, many cases at once with many users, tuning (only measuring), a load test of the MCP server.

## Evals

Not an AI feature: the gate is the budget check (4 of 4), run in CI with `--quick`. The existing eval gate must still pass unchanged.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `deploy/tests/test_perf.py`, `deploy/tests/conftest.py` | spec | tests fail (no `perf.py`) |
| 1 | `deploy/perf.py` | 0 | tests pass; a full run against the smoke project prints 4 of 4 |
| 2 | `.github/workflows/checks.yml` | 1 | CI job green |
| 3 | `docs/performance.md`, `docs/deployment.md`, `README.md`, `docs/roadmap.md`, tracker | 1 | written, with the measured numbers |

## Verifier and PR review (2026-12-24)

The verifier passed the build with 5 small notes; the PR review found that the guard for the developer's own app looked only at `--project`, while every request goes to `--web`. Changed: without `--mine`, the script refuses (exit 2) any `--web` or `--api` other than the smoke addresses, as well as the project `finsight` (R1); setup first checks `GET API/health` and `GET WEB/api/health` and says "could not reach <address>" when the app is down, so `--api` is used; a case whose upload was refused counts as a failed document in upload processing, and documents per minute counts only ready ones; tests now cover error counting in `timed`, the processing judgement and the address refusal; `docs/performance.md` names the cases each run adds and when they go.
