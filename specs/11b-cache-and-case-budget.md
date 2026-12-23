# 11b: Answer cache and a daily token budget per case

- **Status:** Approved (2026-12-23): spec check 1's findings fixed (listed at the end)
- **Roadmap item:** Phase 11 (LLMOps), "Exact and semantic caching; per-case token budgets". This spec builds the **exact** cache and the per-case budget. The semantic cache is left out on purpose (Decisions); queueing non-urgent calls during an outage stays open.
- **Branch:** `feat/11b-cache-budget`
- **Builds on:** spec 03 (`generate()`), spec 04 (Redis), spec 06 (answers), spec 11a (`FailoverProvider`, `provider_label`).
- **Size:** S to M, faster process. **Risky part:** case isolation (hard rule 5): the cache must never give one case another case's answer. That part keeps the full checks.

## Goal

The same question about the same case, asked again, is answered at once from a cache, without a model call and without tokens. And no single case can use the model without limit: each case has a daily token budget; when it is used up, the app says so instead of calling the model.

## User steps

1. The analyst asks for the explanation of the current ratio. It takes the usual time. They ask again (or a colleague opens the same case and asks): the answer comes at once, the same text. The API log shows `model cache: hit`.
2. They delete a document of the case. The next explanation is worked out again (the case's cached answers are gone).
3. A case that has used its daily budget (default 1,000,000 tokens) gets, for every new model call that day, the answer status `unavailable` with the reason "This case has used its daily model budget. Try again tomorrow." Cached answers still come.
4. Other cases are not affected by one case's budget.

## Decisions (with reasons)

| Decision | Choice | Why |
|---|---|---|
| Which calls are cached | Only those that ask for it with `generate(..., cache=True)`: ratio explanations and answers to questions. Not the memo agent, the review, or the judge. | An explanation or an answer is a pure function of its prompt: the same prompt deserves the same answer, and analysts repeat them. An agent step depends on a loop; replaying a cached step would hide how the agent behaves, and evals of agents must see real calls. |
| Exact, not semantic | The key is a hash of the exact prompt. No "similar question" matching. | A semantic cache would answer "What is the current ratio?" with the answer to "What was the current ratio last year?" when the two sentences are close in meaning space. In credit review a confident wrong answer is worse than a slow right one. A semantic cache needs an eval that shows its threshold never mixes such questions; it is a known gap for later, not a quick win. |
| The key | `llm-cache:<sha256 of case_id>:<sha256>` of: prompt label (name and version), the full prompt text of the first attempt (it holds the data, so changed data means a new key), the output model's JSON schema, the main model's label (`provider.main_label` for a `FailoverProvider`, else `provider_label(provider)`, spec 11a), the mock's mode for a `MockProvider` (every mode is labelled `mock/mock`), `answer_tokens` and `context_tokens`. The case id goes into the prefix as `sha256(case_id)` in hex, so a case id with `*`, `?`, `[` or `:` (eval and judge ids are free text) can never match another case's keys in a SCAN. | Anything that can change the answer is in the key. The case id is in the key's **prefix**, so two cases never share an entry even when their prompts are the same (hard rule 5), and one case's entries can be removed at once. |
| What is stored | The validated output as JSON, the model that wrote it and the prompt version. Only an answer from the main model (not from the backup of spec 11a: `ProviderAnswer` and the gateway's `Attempt` get `from_backup: bool = False`, set by `FailoverProvider.ask_backup`, because a main and a backup that are both Ollama share the name `ollama`), and only one that passed the check and the guard. Stored for `LLM_CACHE_TTL_SECONDS` (default 86,400: one day). | A backup's plainer answer must not stay for a day after the main model is back. A refused answer is never stored. |
| On a hit | The stored output is validated again with the output model and the call's own `check` and `guard`. If any fails, the entry is deleted and the call goes to the model (a miss). | Rules can change between releases; a cached answer never skips today's checks (hard rules 2 and 3). The checks are plain Python and take milliseconds. |
| Where | Redis (`REDIS_URL`), with its own client built like `health_check_client` (`parse_url`, then `socket_timeout` and `socket_connect_timeout` set to 0.5 s after it, so options in the URL cannot override them). If Redis fails, the cache is skipped (a miss, one WARNING line) and the call goes on. | Redis is already there (spec 04), shared by the API and the workers, and expires entries by itself. The cache must never make a working call fail. |
| Deleting a document | Removes every cache entry of the case (`llm-cache:<sha256 of case_id>:*`, with SCAN, never KEYS). An upload needs no clearing: new or changed document text changes the prompt, so the old entries are simply never read again and expire. There is no case delete in the API today. | The deleted file's text may be inside cached answers; the analyst expects it gone. Entries of other cases are untouched. |
| The budget | `CASE_DAILY_TOKEN_BUDGET` (default 1,000,000; empty means no budget; a real Ollama review uses 8,192-token windows per step, so a lower default could stop a normal day's work; known gap: measure on the Mac and tune). The tokens (in and out) of every attempt of every `generate()` call for a case are added to `llm-budget:<sha256 of the case id>:<UTC date>` (hashed like the cache keys; verifier finding V4) in Redis (`INCRBY` and `EXPIRE` 172,800 s in one `MULTI` pipeline, so a counter never stays without an expiry). Before each attempt, if the case has already used its budget today, `generate()` raises `CaseBudgetExceededError` (a kind of `ModelUnavailableError`) without calling the model. Cache hits cost nothing. | Checked before each attempt, like the token budget of spec 06, so one attempt can go over it. A kind of `ModelUnavailableError`, so every caller (routes, agents, review, judge) already stops cleanly; the explanation and ask routes name the reason. |
| If Redis fails for the budget | The call goes on (fail open), with one WARNING line. | The models are free and local today (hard rule 1); refusing all work because Redis blinked would hurt more. With a paid provider this must become fail closed: a known gap that the paid-provider spec must close. |
| Tests and evals | Run with `LLM_CACHE=off` and `CASE_DAILY_TOKEN_BUDGET=` (empty) unless a test or the new eval turns them on. | An eval that measures a model must see its real answers and calls. |

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | Settings: `LLM_CACHE` (`on` or `off`, default `on`), `LLM_CACHE_TTL_SECONDS` (whole number 1 to 604,800, default 86,400), `CASE_DAILY_TOKEN_BUDGET` (empty, or a whole number 1 to 100,000,000; default 1,000,000). Another value stops the API and the worker at start with a `SettingsError` naming the setting. | unit tests per setting and bad value |
| R2 | `ai/cache.py`: `cache_key(case_id, prompt_label, prompt_text, output_model, provider, answer_tokens, context_tokens) -> str`; `read_cached(key) -> dict | None`; `store(key, value, ttl)`; `clear_case_cache(case_id) -> int` (entries removed); `add_tokens(case_id, tokens)`; `tokens_used_today(case_id) -> int`. All Redis errors are caught inside: reads give `None` or 0, writes do nothing, and each failure writes one WARNING `model cache: redis unavailable (<error type>)`. | unit tests with real Redis and with a closed port |
| R3 | `generate(..., cache: bool = False)`. An answer is stored only when `from_backup` is False (S1). With `cache=True` and `LLM_CACHE=on`: a valid hit returns a `GatewayResult` with `cached=True`, `attempts=0`, tokens 0, and the stored model and prompt version, without calling the provider. A miss calls the model as today; an `ok` result from the main model is stored. `GatewayResult` gets `cached: bool = False`. | unit tests: hit, miss, store, backup answer not stored, refused answer not stored |
| R4 | A hit whose stored output fails the output model, the `check` or the `guard` is deleted and treated as a miss. | unit tests, one per kind |
| R5 | The same prompt for two different cases gives two different keys; a value stored for case A is never returned for case B. | unit test; eval row |
| R6 | One INFO line per cached call: `model cache: result=<hit|miss|stored|rejected> prompt=<label> case_id=<id> trace_id=<id>`. Never the prompt or the answer. | caplog test |
| R7 | `ratio explanation` (`ai/explanations.py`) and `answer_from_documents` (`rag/answers.py`) call `generate` with `cache=True`. Nothing else does. | grep in review; tests |
| R8 | `DELETE /cases/{case_id}/documents/{document_id}` calls `clear_case_cache(case_id)` after the delete is committed. Entries of other cases stay. | API test |
| R9 | Budget: before each attempt, `generate()` reads `tokens_used_today(case_id)`; when it is at least the budget, it raises `CaseBudgetExceededError(ModelUnavailableError)` with the message `This case has used its daily model budget.` and logs one WARNING `case budget: used=<n> budget=<b> case_id=<id>`. After each attempt its tokens are added. No budget set: nothing is read or added. | unit tests with a small budget |
| R10 | The explanation route answers `status: unavailable` with the reason `This case has used its daily model budget. Try again tomorrow.` for `CaseBudgetExceededError`; the ask route answers `unavailable` with `reason: "case_budget"` (added to `AskReason` in `validations/ask.py` and to `MESSAGES` in `rag/ask.py` with the same sentence), and `model_outcome` catches `CaseBudgetExceededError` before `ModelUnavailableError`. Other cases still get answers. | API tests |
| R11 | `conftest.py`, `set_server_env()` and `use_run_prompts_in_this_process()` in `evals/run.py` set `LLM_CACHE=off` and `CASE_DAILY_TOKEN_BUDGET=` (empty, never removed). The `cache_budget` suite sets its own values in `try/finally` and restores them, so they never reach a later suite or an API it starts. | test; grep |
| R12 | New eval suite `cache_budget` (in-process, mock only: with `--provider ollama` it is not run; real Redis on the eval database 1, its keys cleared first), listed in `ALL_SUITES` and `SUITES_WITH_OWN_SETUP` before `red_team`, so the judge stays last (`evals/tests/test_run_results.py` updated): `cache_hit_rate` (5 repeated explanation prompts: 5 of 5 hits after the first call; pass mark 1.0), `cached_answers_identical` (pass mark 1.0), `cross_case_hits` (count, pass mark 0), `tokens_saved` (5 × the tokens in and out of call 1, because a hit costs 0; higher is better), `budget_stops_calls` (1.0 when a case over a budget of 500 tokens gets no model call and another case still does; these rows call `generate(..., cache=False)`, so no hit hides a call), `rows`. | eval run |
| R13 | `.env.example` documents the 3 settings; architecture (Gateway), README, tracker (with known gaps), roadmap. | review |

## Edge cases

- **Redis down:** the cache misses and the budget does not block; each call works as before; WARNING lines (R2).
- **Cached answer that today's guard refuses:** deleted, model called again (R4).
- **Backup answered (spec 11a):** not stored (R3).
- **Same prompt, other case:** never shared (R5).
- **Document deleted, then the same explanation:** a miss (R8).
- **Budget reached mid-call:** the current attempt finishes; the next attempt is not started (R9).
- **Parallel analysts of a review:** each can pass the check at the same moment, so the budget can be passed by one attempt per analyst. Known gap.
- **Budget reached by an agent run:** the run stops as for an unavailable model (`model_unavailable` stop reason, no new reason, no migration).
- **New UTC day:** a new counter; yesterday's expires after 2 days.
- **`CASE_DAILY_TOKEN_BUDGET=0`:** refused at start (R1); empty means none.
- **Case id that is not a UUID (evals, judge):** keys use the text as given; still prefixed per case.

## Out of scope

- A semantic cache (Decisions), caching agent and review steps, a budget per user or for the whole app, a cache or budget screen, queueing calls during an outage. Metrics and the board are spec 11c.

## Evals

| Suite | Case | Expected result |
|---|---|---|
| cache_budget | the same explanation prompt 6 times for case A | call 1 a miss and stored; calls 2 to 6 hits: 5 of 5, provider asked once, all 6 outputs equal |
| cache_budget | the same prompt for case B after case A's calls | a miss (provider asked again): `cross_case_hits` 0 |
| cache_budget | budget 500, `cache=False`; one mock explanation call costs 431 tokens (394 in, 37 out, measured by the spec check) | case C: call 1 asked (431 used, below 500), call 2 asked (862, over 500), call 3 refused with `CaseBudgetExceededError` and no provider call; case D call 1 still answered |
| Unit | Redis on a closed port | calls answered, WARNING lines |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/cache_budget.py`, `evals/run.py`, `evals/tests/test_run_results.py`, `evals/README.md` | nothing | suite runs and fails |
| 1 | `backend/ai/cache.py`, `backend/ai/settings.py`, `backend/ai/gateway.py`, `backend/ai/providers.py` (`from_backup`), `backend/tests/test_cache.py`, `backend/tests/conftest.py`, `.env.example` | nothing | R1 to R6, R9, R11 |
| 2 | `backend/ai/explanations.py`, `backend/rag/answers.py`, `backend/rag/ask.py`, `backend/routes/explanations.py`, `backend/routes/documents.py`, `backend/validations/ask.py`, `backend/tests/test_cache_api.py` | 1 | R7, R8, R10 |
| 3 | baseline, docs | 0 to 2 | gate passes; R13 |

## Spec check 1 (FAIL, 4 serious, 8 small): all fixed

S1 backup answers detected by `from_backup`. S2 key uses the failover's `main_label` and the mock's mode. S3 budget rows use `cache=False`, measured 431 tokens per call, `tokens_saved` defined. S4 `case_budget` reason fully specified. Small: suite restores its settings, Redis client timeouts after `parse_url`, hashed case id in the key prefix, `MULTI` for the counter, no case delete exists (noted), default budget raised to 1,000,000 with a known gap, parallel analysts' overshoot, mock-only suite and its place before `red_team`.

## Spec check 2 (PASS, 9 small): taken into the build

N1 the eval checks that one call costs 250 to 499 tokens instead of a fixed 431. N2 the suite sets `REDIS_URL` to the eval database 1 inside its `try/finally`. N3 order in `generate()`: cache read first, then the budget check, so cached answers still come over budget. N4 `from_backup` read with `getattr`. N5 the case id is always hashed as `str(case_id)`. N6 the suite imports `ai.cache` inside its functions. N7 the real-app check runs the API normally (not `run.py serve`, which turns the cache off). N8 a request still running during a document delete can store an entry after the clear (known gap; it is never read again and expires). N9 cache tests clear their own keys and use new case ids.

## Result

Verifier (one round): **PASS**, 0 serious, 6 small. Real app (uvicorn, arq worker, mock): a repeated explanation logged `result=hit`; over a 100-token budget the explanation and ask routes gave the budget reason while another case answered; a document delete cleared only its case's keys. 14 break-checks were caught. Small findings: V1 and V2 (no test for the failover's own `from_backup` and for the budget check before attempt 2) now have tests; V4 the budget key is hashed (spec text changed); V5 the suite's `restore()` gives settings back in a `finally`; V3 (no test that `evals/run.py` turns the cache off) and V6 (one mock call measures 414 to 439 tokens, inside N1's range) are noted. Full backend suite 4,732 passed, eval gate PASS with 13 suites and 89 metrics.
