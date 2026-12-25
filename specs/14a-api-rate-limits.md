# 14a: API rate limits

- **Status:** Approved (2026-12-25, after one spec check; its findings V1 to V14 are applied)
- **Roadmap item:** Phase 12, getting ready to go online
- **Branch:** `feat/14a-api-rate-limits`

## Goal

One visitor cannot flood the API: each address may send a limited number of requests a minute, with stricter limits for uploads and AI requests. Above the limit the API answers 429 "too many requests" and the web app shows a clear sentence. There is no login, so a visitor is an IP address.

## User steps

1. Normal use: nothing changes, also while the web app asks for progress every 2 seconds.
2. An analyst who asks more than 20 AI questions within one minute sees "Too many requests. Please try again in a minute."

## Decisions

- **Fixed one-minute windows, counted in Redis.** One `INCR` per request on a key with the group, the address and the minute. Simple, and every API process shares the counts. Known trade-off: around the change of a minute, up to twice the limit can pass in a few seconds. A sliding window would avoid that for more code; not needed here.
- **Three groups, and each request counts in exactly one:** `uploads`, `ai`, `general`. So heavy page use never blocks an upload, and polling never uses up the AI limit.
- **Limits:** general 300, uploads 60, AI 20 a minute. The web app's polling sends at most about 60 requests a minute per open tab (documents and a memo run, every 2 s each), so three or four busy tabs still fit. The upload panel sends chosen files one after another, so a person can choose many small PDFs at once; 60 leaves room for that.
- **Redis down means no limit**, like the token budget and the cache: a protection must not stop the app. After a failure the process does not ask Redis again for 10 seconds, so a hanging Redis does not slow every request.
- **The visitor's address behind a proxy.** In the Docker app every request reaches the API from nginx. The API therefore reads `X-Forwarded-For`, but only when the request comes from a proxy listed in `TRUSTED_PROXIES`, and it takes the last address in the header that is not itself such a proxy. Each proxy adds the address it really saw at the end, so what a visitor writes in the header is never used. The setting is a list, so another proxy (HTTPS in front of nginx) can be added later.
- **No new library.** `slowapi` would add a dependency for about 100 lines of simple code.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | Groups: `uploads` is `POST /cases/{id}/documents`. `ai` is `POST` to `/cases/{id}/ask`, `/cases/{id}/ratios/{name}/explanation`, `/cases/{id}/agent-runs` and `/cases/{id}/review-runs`. Everything else, also an unknown path, `/health` and `/metrics`, is `general` (nginx passes `/api/health` on to everyone, so it is not left open; monitors ask far less than 300 times a minute). | a test per address; a test that every `POST` route of the app is in the expected group, so a new AI route is never forgotten |
| R2 | With a limit of N, requests 1 to N of one address in one minute pass and N+1 gets 429. The next minute starts at 0. Another address, and another group, has its own count. | API tests, real Redis; the tests set the clock |
| R3 | The 429 answer is `{"detail": "Too many requests. Please try again in a minute."}` with `Retry-After`: the whole seconds until the next minute, 1 to 60. It is sent before the body is read, so a refused upload is not parsed or saved, and a refused AI request makes no model call and no audit event. | API tests |
| R4 | Settings `RATE_LIMIT_PER_MINUTE` (300), `RATE_LIMIT_UPLOADS_PER_MINUTE` (60), `RATE_LIMIT_AI_PER_MINUTE` (20): whole numbers 1 to 1,000,000 in plain digits. Missing means the default; empty means no limit for that group. Anything else stops the API at start with a clear message. | unit tests |
| R5 | `TRUSTED_PROXIES`: empty (the default: the header is never read), or a list separated by commas of IP addresses, networks (`10.0.0.0/8`) and host names (`web`). Host names are looked up at most every 10 seconds; a name that cannot be found trusts nobody, writes one WARNING and is tried again after 1 second (nginx starts after the API; with 10 seconds the smoke check found all visitors sharing one count just after a start). A request without the header needs no lookup, so the container's health check never waits for one (PR review). The lookup does not block the event loop. A wrong entry, also `*`, stops the API at start. | unit tests |
| R6 | From a trusted proxy, the visitor is the last address in `X-Forwarded-For` that is not trusted; several header lines are read as one, in order. No header, or an entry that is not an IP address in that place: the proxy's own address is used. From anyone else the header is ignored. uvicorn has its own handling of this header, which trusts 127.0.0.1, so `backend/Dockerfile`, the README's start command and the evals start it with `--no-proxy-headers`. | unit and API tests (also two proxies in a row), and a test with a real uvicorn |
| R7 | One IPv6 network (/64) counts as one visitor, because one person usually has a whole /64. An IPv4 address written as IPv6 (`::ffff:1.2.3.4`) counts as the IPv4 address. | unit tests |
| R8 | Any Redis error, or no answer within 0.5 s: every request passes, one WARNING names only the error type, and Redis is not asked again for 10 s. When Redis is back, limits work again. The Redis call does not block the event loop. | tests, real run with Redis stopped |
| R9 | Counts have an expiry of 2 minutes, set in the same transaction. The address is never logged. | test |
| R10 | nginx sends `X-Forwarded-For` with the address it saw added at the end, and `compose.yaml` sets `TRUSTED_PROXIES=web` and passes the three limits to the API only. An empty limit in `.env` stays empty (no limit), and a `TRUSTED_PROXIES` value in `.env` replaces `web`. | smoke check S9; `docker compose config` |
| R11 | `deploy/smoke.py` S9, against the running Docker app: AI requests through the web address, each with a different made-up `X-Forwarded-For`, reach 429 within twice the limit plus one (the minute may change once); then the same request from another address (from inside the worker container, to `http://web:8080`) is not refused, which shows nginx passes on the real address, and a general request is still answered. It reads the limit from the `api` container. | CI |
| R12 | The metrics count a refused request with status `4xx` and the route word `rate_limited_<group>`, a fixed word, never the path; the trace's HTTP span uses the same word. | API test |
| R13 | The web app shows the API's sentence for a 429 wherever it does for a 503 (question, explanation, memo, lists, new case), and for an upload. Polling goes on after a 429. | web tests |
| R14 | The backend tests and the evals run with the limits off, whatever `.env` says, and with `TRUSTED_PROXIES` empty. The smoke project runs with `RATE_LIMIT_PER_MINUTE=100000`, because `deploy/perf.py` sends hundreds of requests at once. | CI green |

## Edge cases

- Requests with no client address (a Unix socket): all count as one visitor, `unknown`.
- Several people behind one office address share one limit. Accepted; the limits are settings.
- More than 60 files chosen at once: the rest get the 429 sentence and must be chosen again.
- A request refused with 404 or 422 still counts.
- The MCP server's requests count as `general`; above the limit its tool says "The FinSight API answered 429."

## Out of scope

Limits per user (needs a login), blocking addresses, limits in nginx or a firewall, protection against an attack from many addresses, search as an AI request (it uses only the embedding model).

## Evals

Not an AI feature, so no new eval suite. The existing eval gate must pass unchanged.

## Tasks

| Task | Files | Done when |
|---|---|---|
| 1 | `backend/rate_limits/`, `backend/routes/rate_limit.py`, `backend/routes/metrics.py`, `backend/main.py`, `backend/tests/conftest.py`, `backend/tests/test_rate_limit.py`, `backend/Dockerfile`, `evals/run.py`, `.env.example` | API tests pass |
| 2 | `frontend/nginx.conf`, `compose.yaml`, `deploy/smoke.py`, `.github/workflows/checks.yml`, `.claude/agents/verifier.md`, `.claude/agents/worker.md` | smoke 9 of 9, perf 4 of 4 |
| 3 | `frontend/src/app/api/try-again.ts` and web tests | web tests pass |
| 4 | `docs/`, `README.md` | written |

## Result

See "API rate limits" in `docs/finsight-ai-progress.md`.
