# 11a: Model failover and circuit breaker

- **Status:** Approved (2026-12-23): spec checks 1 and 2's findings fixed (listed at the end)
- **Roadmap item:** Phase 11 (LLMOps), "Circuit breaker and failover between providers (mock and Ollama models)" and the first half of "Done when: stopping one provider fails over with no user error". The board (the second half) comes in 11c (OpenTelemetry, Prometheus, Grafana); caching and per-case budgets come in 11b.
- **Branch:** `feat/11a-failover`
- **Builds on:** spec 03 (the gateway, `ai/providers.py`, `ai/settings.py`), and every model call since (explanations, answers, memo agent, review, judge), which all go through `get_provider()` and `generate()`.
- **Size:** S, under the faster process (one spec check, one verifier round, one PR review). **Risky part:** none of the hard rules; the breaker is shared by threads, so its lock gets its own test.

## Goal

When the main model stops (Ollama quit, crashed or hanging), explanations, answers and agent runs keep working on a backup model, without an error for the analyst. A circuit breaker stops sending calls to a model that is down, so nobody waits 30 seconds per call for it, and it tries the model again by itself once it may be back.

## User steps

1. Nilesh sets `LLM_PROVIDER=ollama` and `LLM_FALLBACK_PROVIDER=mock` (or a second Ollama model, R2) in `.env` and starts the API and the worker.
2. He asks for a ratio explanation: it comes from Ollama, as before.
3. He quits Ollama and asks again: the explanation still comes, from the backup. The API log shows `model failover:` and, after enough failures, `circuit breaker: ... state=open`.
4. While the breaker is open, calls go straight to the backup with no wait for Ollama.
5. He starts Ollama again. After the cool-down (30 s), the next call tries Ollama once (`state=half_open`); it answers, the breaker closes (`state=closed`) and calls use Ollama again.
6. With no `LLM_FALLBACK_PROVIDER` (the default), everything works exactly as before this spec.

## Decisions (with reasons)

| Decision | Choice | Why |
|---|---|---|
| Where failover lives | A `FailoverProvider` in `ai/providers.py` that wraps a main and a backup provider and is itself a `Provider`. `get_provider()` returns it only when a backup is set. | Every model call already gets its provider from `get_provider()` (routes, jobs, judge), so all of them fail over with no change to their code, and `generate()` keeps its retries, checks and budget. |
| Which failures count | A timeout, an unavailable model (connection or 5xx), a refused request (4xx, such as a model that is not installed) and any unexpected error of the provider. **Not** a bad answer (invalid JSON, a failed check): the model is up, the answer was wrong, and `generate()` retries it as today. | A breaker that opened on bad answers would hide prompt problems behind the backup. |
| When the breaker opens | After **3 failures in a row**, or after **1 timeout**. A success resets the count. | Errors such as a refused connection come back at once, so 3 cost nothing and one blip does not switch models. A timeout costs a whole attempt (30 s); a second one would push a call past its 60 s deadline, so one is enough. |
| Within one call | When the main model fails with an error that is not a timeout, the backup is asked **in the same attempt**, with the same timeout. After a timeout, the breaker is open, so `generate()`'s next attempt goes to the backup. | The analyst never sees the first failure: an error is answered by the backup at once; a hang costs one attempt, and the deadline still leaves time for the backup. |
| Cool-down and trial | Open for `LLM_BREAKER_COOLDOWN_SECONDS` (default 30). Then **half-open**: exactly one call (the trial) goes to the main model; every other call meanwhile goes to the backup. The trial's success closes the breaker; its failure opens it again for another cool-down. | The classic three states. One trial call at a time means a model that is still down costs one call per cool-down, not a burst. |
| Evals and the judge | The eval suites that build a provider themselves (`evals/judge.py`, `evals/red_team.py`, `evals/judge_runner.py`) get **no** failover, and every API and worker the evals start, and every backend test, runs with `LLM_FALLBACK_PROVIDER` set to empty (R15). | An eval measures the model it names; a backup answering for a missing Ollama would give it a score it did not earn (spec check 1, finding 1). |
| Where the breaker state is kept | In the memory of each process (API, each worker), one breaker per model (provider name, URL and model), behind one `threading.Lock`. | Simple and enough for one computer. A breaker shared through Redis would let the worker learn from the API's failures; that is a known gap, not needed for the goal. |
| The backup | `LLM_FALLBACK_PROVIDER`: empty (none, the default), `mock` or `ollama`. An Ollama backup uses `OLLAMA_FALLBACK_MODEL` at `OLLAMA_FALLBACK_URL` (default: `OLLAMA_URL`). A mock backup always runs in the `normal` mode. | On a Mac, a second, smaller Ollama model (such as `qwen2.5:3b`) is a real backup when the first model fails to load; a second Ollama URL covers a stopped server. The mock backup is for demos and tests: it answers, but plainly (documented). |
| Embeddings | No failover. | Vectors from two different models cannot be compared, so search would silently break (spec 05 stores the model with each chunk). |
| What is logged | One `model failover:` WARNING line per switch inside a call (from, to, reason), and one `circuit breaker:` WARNING line per state change (model, old state, new state, failures). The `model call:` INFO line names the model that answered (`provider=` and `model=`). Never prompt text. | The failover is visible in the logs today and counted on the board in 11c. |

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `ai/settings.py` reads `LLM_FALLBACK_PROVIDER` (`""`, `mock` or `ollama`; an empty value means none), `OLLAMA_FALLBACK_MODEL` (default `qwen2.5:3b`, 1 to 100 characters), `OLLAMA_FALLBACK_URL` (empty means `OLLAMA_URL`) and `LLM_BREAKER_COOLDOWN_SECONDS` (default 30, a finite number above 0, `read_seconds`). Another value stops the API and the worker at start with a `SettingsError` naming the setting. | unit test per setting and per bad value |
| R2 | A backup that is the same model as the main one is refused at start: `mock` with `mock`, or `ollama` with `ollama` at the same URL (compared after `rstrip("/")`, so `http://x/` equals `http://x`; `localhost` and `127.0.0.1` count as different) with the same model. The message: `LLM_FALLBACK_PROVIDER must be a different model from LLM_PROVIDER.` An Ollama backup with a different model **or** a different URL is accepted. | unit tests: 3 refused (one with a trailing `/`), 2 accepted |
| R3 | `get_provider()` returns the plain main provider when no backup is set (exactly as before), and a `FailoverProvider(main, backup)` when one is. The mock backup is `MockProvider("normal")` whatever `LLM_MOCK_MODE` says. | unit tests |
| R4 | `CircuitBreaker` (in `ai/breaker.py`): states `closed`, `open`, `half_open`. `allow()` says whether a call may go to the model now; `record_success()` and `record_failure(timeout: bool)` update it. Closed: allows every call; 3 failures in a row open it, and so does 1 **full** timeout. `record_failure(timeout=True)` is passed only when the attempt was given the full `LLM_TIMEOUT_SECONDS`; a timeout cut short by the call's deadline (`min(timeout_seconds, deadline - now)`) counts as an ordinary failure, so two slow answers never switch off a working model (spec check 1, finding 4). The wrapper knows this by comparing the `timeout` it was given with `Settings.timeout_seconds`. Open: allows no call until the cool-down has passed since it opened; then it is half-open. Half-open: `allow()` is true for exactly **one** caller (the trial) until that trial records its result; success closes it (count 0), failure opens it again (a new cool-down). A success in closed state resets the count to 0. | unit tests for every transition, with a fake clock |
| R4b | The wrapper records the trial's result in `try/finally`: any exception it does not expect, also a `BaseException` such as a cancelled task, counts as a failure, so a half-open breaker never waits for a trial that will never report (finding 7). | unit test: the main raises `KeyboardInterrupt`-like `BaseException`; the breaker is open again, not stuck |
| R5 | The breaker is safe across threads: 20 threads calling `allow()` at the same moment on a half-open breaker get exactly one `True`. | unit test with threads and a barrier |
| R6 | Breakers are kept per model (provider name, URL, model) in one process-wide registry, so a new `FailoverProvider` per request shares the state of earlier ones. `reset_breakers()` empties it and `set_breaker_clock(clock)` empties the registry and sets the clock every breaker made afterwards uses (both for tests and the eval; default `time.monotonic`). | unit test: two wrappers, one breaker; fake clock |
| R7 | `FailoverProvider.complete()`: if the main breaker allows, ask the main model. On success, record it and return the answer. On a timeout, record a timeout and raise `ProviderTimeout` (no backup in this attempt: its time is used up). On any other failure (`ProviderUnavailable`, `ProviderRefused`, any other exception), record a failure, log `model failover:`, and ask the backup with the same arguments but with the time that is left of this attempt: `timeout - (seconds spent on the main model)`. When nothing is left, the main model's error is raised instead (the call's deadline holds; spec check 2, S2). A timeout cut short by the deadline records `timeout=False`, raises `ProviderTimeout` and does not ask the backup. If the main breaker does not allow the call, ask the backup at once (no `model failover:` line: nothing failed in this call). The label in every log line is `<name>/<model>@<url>` for Ollama (URL after `rstrip("/")`) and `<name>/<model>` for any provider without a `url` attribute (the mock, the eval's fakes; a fake with `url` gets the Ollama form), so two Ollama servers with the same model read differently (finding 8). | unit tests with fake providers |
| R8 | The backup has its own breaker with the same rules. When neither breaker allows a call, `complete()` raises `ProviderUnavailable("no model is available: the main and the backup model are both failing")` without asking either. When the backup fails, its own error is raised (so `generate()` treats it as today: a timeout, an error or a refusal). So when the main model was refused (4xx) and the backup is unavailable, `generate()` sees `ProviderUnavailable` and retries, where before this spec a refusal stopped the call at once; the retry goes to the backup while the main breaker counts towards open. Accepted and tested (finding 5). | unit tests, one for this order |
| R9 | `ProviderAnswer` gets a field `provider: str = ""`. The wrapper sets it to the name of the provider that answered. The gateway's `model call:` line writes `provider=` with that name when it is set, else the provider's own name, so a backup answer reads `provider=mock model=mock` (or the backup Ollama model). A failed attempt through the wrapper reads `provider=failover`. | caplog test |
| R10 | Log lines (WARNING, logger `ai.providers`): `model failover: from=<label> to=<label> reason=<timeout|unavailable|refused|unexpected>`; `circuit breaker: model=<label> from=<state> to=<state> failures=<n>`. No prompt or document text. Seen in the log of a real running API (uvicorn), not only in caplog. | caplog tests; verifier in a real API |
| R11 | `generate()` itself does not change, and nothing else in the backend imports `breaker.py` or `FailoverProvider` except `providers.py` (and tests). Embeddings (`get_embedder`) never fail over. | review; grep in the verifier's check |
| R12 | End to end: an API started with `LLM_PROVIDER=ollama`, `OLLAMA_URL=http://127.0.0.1:9` (nothing listens there) and `LLM_FALLBACK_PROVIDER=mock` answers 10 ratio explanations in a row with `status: ok` and `model: mock`; its log has `model failover:` lines and exactly one `circuit breaker: ... to=open` line. The same API without the backup answers `status: unavailable` with "The language model could not be reached." (as today; the explanation route never answers 503, build note). | backend API test (TestClient with the settings set); eval R13 |
| R13 | New eval suite `failover` (in `evals/failover.py`, run by `evals/run.py`, in this process with no API, like the judge) with 5 metrics, all in `evals/baseline.json`: `answered_with_dead_main` (share of 10 `generate()` calls answered while the main model refuses every connection; pass mark 1.0), `answered_with_hanging_main` (share of 5 calls answered while the main model times out every time; pass mark 1.0), `calls_to_open_main` (count of calls that reached the main model while its breaker was open; pass mark 0, lower is better), `recovered` (1.0 when, after the cool-down with the main model back, the trial succeeds and the next 3 calls are answered by the main model), `failover_rows` (rows that passed). The clock is a fake, so the suite runs in under 5 seconds. | eval run |
| R15 | `backend/tests/conftest.py` and every API and worker environment the evals build set `LLM_FALLBACK_PROVIDER` to empty (never removed: `load_dotenv` would bring the `.env` value back). The eval half is one line in `set_server_env()` of `evals/run.py`, which every eval API, worker and serve environment goes through. The test runs a subprocess with `LLM_FALLBACK_PROVIDER=mock` and `LLM_PROVIDER=mock` already in its environment that imports `conftest` and calls `read_settings()`: it starts, with no backup (finding 1, s7). `conftest.py` also gets an autouse fixture that calls `reset_breakers()` before each test, so an open breaker never carries over (s3). | test; grep of `evals/` |
| R14 | `.env.example` documents the 4 new settings; `docs/architecture.md` (Gateway) describes the breaker and failover; the README says how to try it (quit Ollama); the tracker gets 11a with its known gaps. No screen changes, so no screenshots. | review |

## Edge cases

- **No backup set:** `get_provider()` returns the main provider itself; every test from before this spec passes unchanged (R3).
- **Backup set to the same model:** refused at start (R2).
- **Main refuses at once, backup fine:** answered in the first attempt by the backup; after 3 such calls the breaker opens and later calls skip the main model (R7, R12).
- **Main hangs:** the first call's first attempt times out (30 s), the breaker opens, its second attempt goes to the backup: answered, no error. Calls in the next 30 s go to the backup at once (R7, R13).
- **Both down:** each attempt fails as today until both breakers are open; then `generate()` gets `ProviderUnavailable` at once and the route answers as it does today when the model cannot be reached (R8).
- **Main answers with bad JSON:** not a provider failure; the breaker stays closed and `generate()` retries on the main model, as today (Decisions).
- **Main comes back during the cool-down:** nothing changes until the cool-down ends; then one trial call closes the breaker (R4).
- **Trial call hangs:** only that call waits; every other call meanwhile goes to the backup (R4, R5). The trial's timeout opens the breaker again.
- **Many requests at once when the cool-down ends:** exactly one becomes the trial (R5).
- **A cool-down of 0, `nan`, `inf` or text:** refused at start (R1).
- **`LLM_TIMEOUT_SECONDS` close to or above `LLM_DEADLINE_SECONDS`:** a timeout of the main model leaves no time for the backup in that call; the next calls are answered. Known gap.
- **An agent run that switches model half-way:** `agent_runs.model` keeps the first step's model and `rag/ask.py` logs the wrapper's model name; the `model call:` lines say which model answered each step. Known gap (finding 6).
- **A changed `LLM_BREAKER_COOLDOWN_SECONDS`:** a breaker keeps the cool-down it was made with, so a new value takes effect after a restart of the API and the worker (verifier finding F3).
- **The API and the worker:** each process learns on its own; the worker may spend up to 3 fast failures (or 1 timeout) before its own breaker opens. Known gap.

## Shared contract

- New settings (all in `.env.example`): `LLM_FALLBACK_PROVIDER=` (empty), `OLLAMA_FALLBACK_MODEL=qwen2.5:3b`, `OLLAMA_FALLBACK_URL=` (empty: same as `OLLAMA_URL`), `LLM_BREAKER_COOLDOWN_SECONDS=30`.
- `Settings` gets `fallback_provider: str` (`""`, `mock`, `ollama`), `ollama_fallback_model: str`, `ollama_fallback_url: str` (already resolved: never empty) and `breaker_cooldown_seconds: float`.
- `ai/breaker.py`: `FAILURES_TO_OPEN = 3`, `CLOSED`, `OPEN`, `HALF_OPEN`, `class CircuitBreaker(label: str, cooldown_seconds: float, clock=time.monotonic)` with `allow() -> Ticket | None`, `record_success(ticket)`, `record_failure(ticket, timeout: bool)`, `state` (read-only); `Ticket(generation, trial)` (PR review: a result counts only when its call started in the current state period, and in the half-open state only the trial's result counts, so an older call can never end the trial or start a second one); `breaker_for(label, cooldown_seconds) -> CircuitBreaker`; `reset_breakers()`; `set_breaker_clock(clock)`.
- `ai/providers.py`: `ProviderAnswer.provider: str = ""`; `class FailoverProvider(Provider)` with `name = "failover"`, `model` = the main model's name, `__init__(main, backup, cooldown_seconds, full_timeout_seconds)`; `provider_label(provider) -> str`.
- No API, table, migration or frontend change.

## Out of scope

- A paid provider (hard rule 1); caching and per-case token budgets (11b); OpenTelemetry, Prometheus and the Grafana board (11c); queueing non-urgent calls during an outage (11b or later).
- A breaker shared between processes (Redis); failover for embeddings.
- Telling the analyst on screen which model answered (every `model call:` line names it; an agent run stores only its first step's model, a known gap).

## Evals

Worked out by hand before the code:

| Suite | Case | Expected result |
|---|---|---|
| failover | 10 calls, main = Ollama at `127.0.0.1:9`, backup = mock | 10 of 10 answered; main asked 3 times (calls 1 to 3), breaker opens after call 3, calls 4 to 10 go straight to the mock: `calls_to_open_main` 0 |
| failover | 5 calls, main = a fake that always raises `ProviderTimeout` | call 1: attempt 1 times out, breaker opens, attempt 2 answered by the backup; calls 2 to 5 go straight to the backup: 5 of 5 answered, main asked once |
| failover | one switchable fake main (fixed name, URL and model): it refuses connections until its breaker is open, then the clock moves 31 s and it answers | call 1 after the cool-down is the trial: exactly 1 call to the main model while half-open, log lines `to=half_open` then `to=closed`; calls 2 to 4 answered by the main model: `recovered` 1.0 (finding 2) |
| Unit | 20 threads on a half-open breaker | exactly 1 trial |
| API test | dead Ollama URL, mock backup, 10 explanations | 10 × 200 |
| API test | dead Ollama URL, no backup | `status: unavailable` |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/failover.py`, `evals/run.py` (the suite and the one `set_server_env` line), `evals/README.md` | nothing | the suite runs and fails (no breaker yet) |
| 1 | `backend/ai/breaker.py`, `backend/tests/test_breaker.py` | nothing | R4 to R6 pass |
| 2 | `backend/ai/settings.py`, `backend/ai/providers.py`, `backend/ai/gateway.py` (`Attempt` and `try_once` carry the answering provider's name, and `log_attempt` writes it), `backend/tests/test_failover.py`, `backend/tests/conftest.py`, `.env.example` | 1 | R1 to R3, R7 to R12, R15 pass |
| 3 | `evals/baseline.json`, docs (architecture, README, tracker, roadmap) | 0 to 2 | gate passes; R14 |

## Spec check 1 (FAIL, 4 serious, 4 small): all fixed

1. `.env` backup leaking into tests and evals: R15 and the Decisions row. 2. `recovered` row could not test recovery: one switchable fake main. 3. No way to set the clock: `set_breaker_clock`. 4. A deadline-shortened timeout opened a healthy breaker: only a full timeout opens at once (R4). 5. Refused then unavailable retries: stated in R8 with a test. 6. Mixed-model agent runs: known gap. 7. Trial never released: R4b. 8. Log labels with URL, URL compared after `rstrip`, timeout near the deadline: R7 and Edge cases.

## Spec check 2 (FAIL, 2 serious, 9 small): all fixed

S1. Task 0 and 2 shared `evals/run.py`: the env line belongs to task 0. S2. The backup could run past the deadline: it gets only what is left of the attempt (R7). Small: label wording in R10, URL comparison in R2, an autouse `reset_breakers()` fixture, `set_breaker_clock` empties the registry, a deadline-cut timeout in R7, labels for fakes, R15's subprocess test, `gateway.py` changes named in task 2, the status line.

## Result

- Verifier: the code passed every requirement, with a real API and worker on a dead Ollama URL (10 of 10 explanations from the backup, the log lines seen in uvicorn's log) and 15 break-checks, each caught. Two small findings fixed: type hints on `ask_with_breaker`, and the cool-down being kept from a breaker's first creation (Edge cases).
- Full backend suite 4,678 passed; eval gate PASS with all 12 suites, 81 metrics in the baseline.
- PR review (1 round, 2 findings, both fixed): an older call's late result could end a half-open trial and let a second trial start (now tickets with a generation, 4 new tests, one seen failing without the fix); the failover eval depended on `.env`'s `LLM_TIMEOUT_SECONDS` (now pinned to 30 and 60 inside the suite).
- Build note: the explanation route never answers 503; R12 was reworded to its real `status: unavailable` answer.
