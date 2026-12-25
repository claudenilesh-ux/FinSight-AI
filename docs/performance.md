# Performance tests (spec 12c)

`deploy/perf.py` measures how fast the main paths of FinSight are under load, against the Docker app (spec 12b, `docs/deployment.md`) with the free **mock** model and embeddings. So the numbers measure FinSight's own code, PostgreSQL and the queue, not a model. A real model's latency is on the Grafana board (spec 11c).

## Run it

```bash
# the smoke project from docs/deployment.md must be up
python deploy/perf.py            # full run, under a minute here
python deploy/perf.py --quick    # the smaller run CI uses after the smoke checks
```

It creates its own cases in the smoke project (named "Al Noor Foods LLC", like the sample's company, so the ownership check keeps the sample in use); they stay in the smoke database until its `down -v`. Without `--mine` it only loads the smoke project's addresses (18080 and 18001). The smoke project must run with `RATE_LIMIT_PER_MINUTE=100000` (as in `docs/deployment.md`), or the rate limit (spec 14a) refuses most of the requests and they count as errors; the same goes for your own app with `--mine`. With `--mine` (for example `--mine --web http://127.0.0.1:8080 --api http://127.0.0.1:8001`) it runs against your own Docker app and adds cases to your data: 11 per full run, 5 per `--quick` run.

## What it measures

| Scenario | What runs | Users | Requests (full / quick) |
|---|---|---|---|
| setup | one case, one upload of `samples/1-balance-sheet.pdf`, wait until read and indexed, check `current_ratio` 1.10 and one search result | 1 | – |
| read | each of `GET /api/cases?limit=20`, `/api/cases/{id}`, `/api/cases/{id}/analysis` alone (one after another), then all three in turn | 1, then 10 | 10 each alone, then 300 / 90 |
| search | hybrid search with 5 questions in the sample's own words | 5 | 100 / 30 |
| upload | new cases, then one upload each, all at once; then the time until every document is read | at once | 10 / 4 |

All requests go through the web address (nginx), as the browser's would. An error is any answer that is not 2xx, a connection error, or a 30 s timeout. Percentiles are nearest-rank (the value at rank `(p × N + 99) // 100` of the sorted times); only answered requests count in them. Requests per second is the count divided by the scenario's wall-clock time.

The sample has one page, so search always finds its one chunk: the search scenario measures the whole hybrid path (query embedding, keyword search, vector search, merge), not ranking over many chunks.

## Budgets

| Check | Budget | Measured (full run) |
|---|---|---|
| read p95, 10 users | ≤ 1,500 ms | 42 ms |
| search p95, 5 users | ≤ 1,500 ms | 49 ms |
| upload answer p95 | ≤ 2,000 ms | 60 ms |
| upload processing | all ready within 120 s, none failed | 10 in 1.8 s |

Any error in a scenario also breaks its budget. The budgets are far above the measured values on purpose: a CI machine can be twice as slow or shared, and a budget that fails by chance would soon be loosened (mistakes.md). They catch a real slowdown, such as a missing index or an extra query per row, not small changes. The script ends with `perf: N of 4 within budget` and exits 1 below 4.

## After spec 15a: several processes and a saved analysis

Cloud container, 4 CPUs, Docker 29.10.2, 2026-12-25, one full run each. "Before" is the code of spec 14a's start (one process, everything worked out on every request).

| | Before | 1 process | 2 processes (default) | 4 processes |
|---|---|---|---|---|
| Read, 10 users: requests per second | 80 | 197 | 433 | 424 |
| Read, 10 users: p50 / p95 | 123 / 188 ms | 49 / 74 ms | 22 / 42 ms | 15 / 49 ms |
| `/analysis` alone: p50 | 28 ms | 7 ms | 7 ms | 8 ms |
| Search, 5 users: requests per second | 80 | 80 | 169 | 175 |
| Memory of the `api` container | 110 MB | 112 MB | 247 MB | 455 MB |

- **Saved analysis:** the ratios of a case are kept in Redis until the case, one of its documents or our own rules change (`backend/analysis_cache.py`). This run asks for the same case again and again, so nearly every request finds a saved analysis. The first request after a change still takes about 28 ms.
- **Processes:** `API_PROCESSES` (1 to 4). Four were not faster than two here, because the test itself, nginx, PostgreSQL and Redis share the same 4 CPUs. Use more only on a computer with more CPUs.

The two sections below are the measurements before these changes and explain why they were made.

## One measured run (before spec 15a)

Cloud container, 4 CPUs, Docker 29.9.3, Compose v5.7.1, 2026-12-24, `finsight-smoke` project, two full runs back to back:

| Path | Alone (p50 / p95) | Under 10 users (p50 / p95) |
|---|---|---|
| `GET /cases?limit=20` | 6 / 6 ms | 106 / 145 ms |
| `GET /cases/{id}` | 5 / 5 ms | 100 / 138 ms |
| `GET /cases/{id}/analysis` | 27 / 28 ms | 144 / 198 ms |

- Read, all three under load: p50 115–119 ms, p95 185–187 ms, max 243 ms, about 81–84 requests per second, 0 errors.
- Search: p50 56–62 ms, p95 74–80 ms, about 78–86 requests per second, 0 errors.
- Upload: answers p95 118–119 ms; 10 documents read in 1.9 s (about 310 per minute), 0 failed.
- On the second run, setup waited 0.5 s for indexing: the first run's 10 uploads were already indexed. The worker has one indexing turn, and a job that finds it busy comes back 15 to 20 s later, so a run started while many documents are still being indexed can wait longer; setup allows 120 s.

## The slowest path, and why (before spec 15a)

`/analysis` is the slowest endpoint: 27 ms alone against 5–6 ms for the other two, because it reads every document's figures and works out all ratios in Python on each request. But under load the bigger effect is **waiting, not work**: with 10 users, even the 5 ms endpoints take about 100 ms (p50), 20 times their time alone, while the total rate stays near 80–85 requests per second. The API runs as **one uvicorn process**, and Python runs one thread's code at a time, so requests queue behind each other, and the CPU-heavy `/analysis` calls hold the others up most. The numbers point to the next steps if more speed were needed: more API processes (`uvicorn --workers` or more `api` containers behind nginx), and caching the analysis per case until a document changes. Both are done since spec 15a (above).

## Not measured

- A real model or real embeddings (mock only).
- Search indexing time after an upload (upload processing waits for "ready", not "indexed").
- Many users on many different cases, and larger statements with many chunks.
- The frontend's own speed in the browser, and the MCP server.
