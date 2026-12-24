# 11e: Gemini as a language model provider

- **Status:** Approved (2026-12-23) after two spec checks: check 1 FAIL (6 serious, 10 small), check 2 FAIL (1 serious: the eval dispatch paths still passed "ollama"; 9 small), all fixed in the spec. Nilesh's standing rule: build once the spec checks' findings are fixed.
- **Roadmap item:** Phase 11, "a paid provider only behind the provider interface and only after approval" (Nilesh asked for Gemini on 2026-12-23: "Use gemini LLM model api key from ARCHLOOM project"; this is the approval of hard rule 1 for Gemini).
- **Branch:** `feat/11e-gemini-provider`

## Goal

FinSight can use Google's Gemini API as its main or backup language model, behind the same gateway as the mock and Ollama, so the real-model evals can run against Gemini on Nilesh's Mac. Gemini stays off by default; the cloud build and CI never call it.

## User steps

1. Nilesh pastes the key into `.env` on the Mac himself: `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=<key>` (never committed), optionally `GEMINI_MODEL` (default `gemini-3.5-flash-lite`). No agent reads, copies or searches the ARCHLOOM folder for it (hard rule 7).
2. Start the API and the worker as usual; explanations, answers, memos and reviews come from Gemini.
3. `evals/run.py --provider gemini` runs the explanations eval against Gemini, and `evals/run.py ask --provider gemini` (also `agent`, `multi_agent`, `red_team`, `judge`) one suite at a time, because the key's quota is shared. These are exactly the forms accepted today for `ollama`.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| API | `POST {GEMINI_URL}/v1beta/models/{model}:generateContent` (checked in Google's API reference 2026-12-23: still the standard endpoint; the newer Interactions API is not needed). Body: `contents=[{"role": "user", "parts": [{"text": prompt}]}]`, `generationConfig={"responseMimeType": "application/json", "responseJsonSchema": <schema>, "seed": ..., "maxOutputTokens": ..., "thinkingConfig": {"thinkingLevel": "MINIMAL"}}` (no temperature; see Sampling). | Same shape as Ollama's call: one prompt, JSON out against a schema. |
| Key | Sent only in the `x-goog-api-key` header, never in the URL (labels, logs and error text contain the URL). `GEMINI_API_KEY`: required when `LLM_PROVIDER` or `LLM_FALLBACK_PROVIDER` is `gemini`; 20 to 200 printable ASCII characters with no space; else the start is refused with a message that names the setting but never shows the value. In `Settings` it is a field with `repr=False`; the provider keeps it in `self.api_key_header` only, and has its own `__repr__` without it. | The key must never reach a repr, an error, a log, a trace or a metric. |
| Settings | `LLM_PROVIDER` and `LLM_FALLBACK_PROVIDER` accept `gemini`. `GEMINI_MODEL` (default `gemini-3.5-flash-lite`, 1 to 100 characters, letters, digits, `.`, `-`, `_` only, so it is safe in the URL path), `GEMINI_FALLBACK_MODEL` (default `gemini-3.1-flash-lite`; a Gemini backup must differ from a Gemini main), `GEMINI_URL` (default `https://generativelanguage.googleapis.com`; `https` only, except `http` to `127.0.0.1` or `localhost` for tests; no user, password, query or fragment), `GEMINI_PRICE_IN_PER_MILLION` and `GEMINI_PRICE_OUT_PER_MILLION` (US dollars per million tokens, default `0`: the free tier; plain decimal digits with at most one `.`, ASCII only, from 0 to 1000; `nan`, `inf`, exponents such as `1e3`, signs and Unicode digits are refused). | Same rules as the other settings (empty is missing; Unicode digits refused). |
| Schema | Pydantic schemas with `$defs` and `$ref` are inlined before sending (a small function `inline_schema`), and `$defs` is dropped; `maxLength`, `minLength` and similar keywords are kept (Gemini accepts and ignores them; the gateway's Pydantic check enforces them, as with Ollama). Whether Google accepts every FinSight schema is checked only on the Mac (a known gap until then). | Gemini's schema support is narrower than Pydantic's output; inlining removes the riskiest part. |
| Sampling | No `temperature` is sent: Google strongly recommends the default for every Gemini 3.x model, and 3.6+ ignores it. Retries still differ (mistakes.md): seed 42 on attempt 1, 42 + attempt after, plus the gateway's repair note. Thinking is set to `MINIMAL` so the answer budget goes to the answer; `maxOutputTokens = answer_tokens + 1024` leaves room for any thinking that still happens. `context_tokens` is ignored (Gemini's window is far larger). | Google's guidance for Gemini 3.5 (checked 2026-12-23); an empty answer from spent thinking is avoided. |
| Answer | The text is every `candidates[0].content.parts[].text` that is not a thought (`thought` not true), joined. Tokens in = `usageMetadata.promptTokenCount`; tokens out = `candidatesTokenCount + thoughtsTokenCount` (missing counts are 0). A candidate with no text and any `finishReason` other than the refusal words below (`MAX_TOKENS`, `STOP`, `OTHER`, unspecified ...) gives the text `""`, which the gateway counts as `invalid_output` and retries (the one rule for a cut answer; a cut answer with some text is also invalid JSON, so the same result). No candidate, or `promptFeedback.blockReason` set, or a candidate with no text and `finishReason` `SAFETY`, `RECITATION`, `PROHIBITED_CONTENT`, `BLOCKLIST` or `SPII`: `ProviderRefused("Gemini refused the request: <reason word>.")`. Any other unreadable answer: `ProviderUnavailable("Gemini sent an answer we could not read.")`. | The gateway then checks the JSON as for every model. |
| Errors | Timeout: `ProviderTimeout`. Any `httpx2.HTTPError` or `httpx2.InvalidURL`: `ProviderUnavailable("Could not reach Gemini: <error type>.")`. 5xx: `ProviderUnavailable("Gemini answered <code>.")`. 429: see Rate limits. Other 4xx: `ProviderRefused("Gemini answered <code> <status word>.")` where the status word is `error.status` from the JSON body (such as `INVALID_ARGUMENT`, `PERMISSION_DENIED`) if it is 1 to 40 capital letters and `_`, else nothing. The body's `message` is **never** copied (unlike Ollama's `response.text[:200]`): it can repeat the prompt. | No text from the request or the key can reach a log line. |
| Rate limits | A 429 is `ProviderUnavailable("Gemini rate limit (429).")`, so the gateway retries and the failover takes over if a backup is set. Before raising, the provider waits once if the answer says how long (`Retry-After` in whole seconds, or a `google.rpc.RetryInfo` detail's `retryDelay` such as `"13s"` or `"1.5s"`, rounded up to whole seconds; neither is documented by Google, so both are read if present, and a `Retry-After` date counts as no delay), the wait is at most 30 s, and the attempt's time left covers the wait plus 5 s; then it sends the request once more with only the time that is left (the attempt's timeout minus the first request and the wait). **Changed after the real runs (2026-12-23):** a 429 or a 503 is asked again at most twice (3 requests in all) while the attempt has time for the wait plus 5 s; the wait is the 429's own delay when it gives one (at most 30 s; more fails at once), else 3 s, then 8 s. Still busy: `ProviderUnavailable` as above. **Changed after the second real run (2026-12-23):** the longest wait is 60 s (a per-minute limit asks for up to a minute; the 30 s cap made most 429s fail in under a second); every busy answer writes a `gemini busy:` line with only the model, status, asked wait, wait, seconds left and whether it waits; and each process paces its Gemini requests, at most one per `GEMINI_SECONDS_BETWEEN_CALLS` (default 4 s, 0 to 60, 0 turns it off), shared by all its threads. A turn that would leave less than the backup's share of the attempt is not taken (the queue does not grow) and is `ProviderUnavailable("Gemini is busy at this process's pace.")`, so the failover asks the backup; a turn missed after a busy wait keeps the busy answer's own message (PR 30 review). | Pacing for a shared free-tier quota without changing the gateway. |
| Cost | `ai/pricing.py` `cost_of(provider, tokens_in, tokens_out) -> Decimal`: Gemini uses the two price settings (read as `Decimal`); every other provider costs `Decimal("0")`. The gateway's `model call:` line prints `cost=0` when the cost is zero (so today's lines and tests are unchanged) and else `cost=<dollars, 6 decimals>`; `metrics.cost_in_dollars` stays and returns `float(cost_of(...))` for the Prometheus counter. One price pair is shared by a Gemini main and a Gemini backup (known gap). | Money is `Decimal` (CLAUDE.md); free tier by default. |
| Embeddings | Not changed: `EMBEDDING_PROVIDER` stays mock or Ollama. | The chunks column is 768 numbers and a model change re-indexes every document; a separate step if wanted. |
| Evals | `evals/run.py --provider gemini` is accepted in exactly the forms `--provider ollama` is (`choose_suites`, `asks_for_ollama` becomes `asks_for_real_model`). Every place that checks the word uses `is_real_model(provider)` (`ollama` or `gemini`) for the choice of rows, and every place that **builds** a model or writes the provider passes the word through: `LLM_PROVIDER=<provider>` in `run_ask`, `run_ollama` (renamed `run_real_model`), `agent.worker_env` and `multi_agent.worker_env`; `judge.make_provider` and `red_team.make_provider` return `main_provider(read_settings())` with `LLM_PROVIDER=<provider>` set for the call; `llm_model(provider)` returns `GEMINI_MODEL` for Gemini. The provider word from `choose_suites` is passed down every dispatch path, never a literal `"ollama"`: `run_suite_with_ollama(suite)` becomes `run_suite_with_real_model(suite, provider)`; `run_explanations_with_ollama()` → `ollama_explanation_rows()` → `run_ollama()` become `run_explanations_with_real_model(provider)` → `real_model_explanation_rows(provider)` → `run_real_model(provider)`; `red_team.ollama_attacks()` takes the provider and passes it as the mode. The red team's two metrics named `ollama_...` keep their names (the baseline and history use them) and mean "the real model's"; README says so. The judge's self-preference study is skipped in a Gemini run and prints "not measured (Gemini run)". The judge's self-preference study (`judge_runner.py`, Ollama model names) stays Ollama only (out of scope). Mock runs stay mock with `LLM_PROVIDER=gemini` in `.env`: every in-process suite that calls `generate()` without a provider is checked to pass one or set `LLM_PROVIDER=mock`. The run's recorded provider is `gemini`: a migration adds it to `ck_eval_runs_provider`. The cloud build and CI never run it. | Same real-model branch; the gate compares mock runs only. |
| Privacy | `.env.example`, README and `evals/README.md` say that text sent to Gemini leaves the computer, and that on Google's unpaid tier Google may use prompts and answers to improve its products and people may read them (Gemini API terms), so only the fictional samples are used; Gemini is off unless set. | Hard rule 1 and the data rule. |

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | Settings of the Decisions table, each rule with a test (missing key, short key, key with a space, non-ASCII key; model with `/` or `?`; `http://` URL to a non-loopback host; URL with a query; prices `-1`, `1001`, `１`, `nan`, `inf`, `1e3`, `+1` refused, empty = 0, `0.075` accepted; Gemini main and backup with the same model refused). No error message, repr or `str()` of `Settings` or of the provider holds the key. | unit tests |
| R2 | `GeminiProvider.complete` sends exactly the request of the Decisions table (path, header, body with seed, `maxOutputTokens`, `thinkingConfig.thinkingLevel` `MINIMAL` and no `temperature`) to a fake transport; the key is in no part of the URL. | unit test with `httpx2.MockTransport` |
| R3 | Answers: JSON text read; thought parts skipped; tokens as stated; `MAX_TOKENS` with no text gives `""` (and through the gateway `invalid_output`); a blocked prompt and a `SAFETY` stop refused; a broken body unavailable. | unit tests |
| R4 | Errors: timeout, connection error, 500, 400 with and without a status word, 403; the body's `message` (holding a marker text) appears in no exception text. | unit tests |
| R5 | 429: with `Retry-After: 2` and enough time it waits (the wait function is replaceable) and the next answer is used; with too long a delay or too little time it raises `ProviderUnavailable` at once; with no delay it waits 3 s. 503: waits 3 s, then 8 s. Never more than two extra requests (changed after the real runs, 2026-12-23). A 45 s delay is waited out when the attempt has the time; more than 60 s fails at once; requests of one process are spaced by the pace; a bad pace setting stops with a message (second real run, 2026-12-23). | unit tests |
| R6 | `inline_schema`: a schema with `$defs` and nested `$ref` gives one without either and the same meaning; `const: x` becomes `enum: [x]`; `format` other than `date-time`, `date`, `time` is dropped (the gateway still checks it); a recursive `$ref` is refused with a clear error. Every output model the gateway is called with (AgentAction, MemoDraft, ReviewAction, AnswerOutput, ExplanationOutput, MemoJudgement, PairJudgement) inlines to a schema using only Google's listed keywords (`type`, `title`, `description`, `properties`, `required`, `additionalProperties`, `enum`, `format`, `minimum`, `maximum`, `items`, `prefixItems`, `minItems`, `maxItems`, `anyOf`, plus the ignored `minLength`, `maxLength`). | unit tests |
| R7 | `main_provider`/`backup_provider` build Gemini from the settings; `provider_label` of a Gemini provider is `gemini/<model>@<url>` with no key. | unit test |
| R8 | Through the gateway with a fake transport: an explanation is answered; the `model call:` line shows `provider=gemini`, the model, tokens and the cost from the price settings, and no key; the 11c cost metric grows by the same amount. | unit test with `caplog` and the registry |
| R9 | A log-wide check, with `caplog` at DEBUG for every logger (also `httpx`, `httpcore`; the lowest level set last): during R2 to R8, no log record, exception text or metric label holds the key. | unit test |
| R10 | Migration: `ck_eval_runs_provider` allows `gemini`; the downgrade deletes nothing and renames such rows' provider to `ollama` (as PR 24's downgrade did for its reason); `alembic check` clean on `finsight_test`. | migration test |
| R11 | Evals: `--provider gemini` accepted in the same forms as `ollama`; with it, `judge.make_provider` and `red_team.make_provider` return a `GeminiProvider` (key from a test value), `run_ask`'s, `agent.worker_env`'s and `multi_agent.worker_env`'s environments hold `LLM_PROVIDER=gemini`, and `llm_model` returns the Gemini model; `--provider gemini --gate` is refused like Ollama; with a spy on each `run_<suite>` function (as `test_run_results.py` does), `--provider gemini` gives each of ask, agent, multi_agent, red_team, judge and explanations the provider `gemini`; red team's attacks get the mode `gemini`; the self-preference study is skipped; a mock in-process suite (failover, cache_budget) run with `LLM_PROVIDER=gemini` and a test key in the environment passes all its rows and makes no Gemini call. | `evals/tests` |
| R12 | `.env.example`, README, `evals/README.md`, architecture 2.5, tracker. | read |

## Shared contract

Table change: `ck_eval_runs_provider` becomes `provider IN ('mock', 'ollama', 'gemini')` (migration after `b8d2f4a6c913`). No API change. New settings: `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL`, `GEMINI_URL`, `GEMINI_PRICE_IN_PER_MILLION`, `GEMINI_PRICE_OUT_PER_MILLION`; `LLM_PROVIDER` and `LLM_FALLBACK_PROVIDER` accept `gemini`.

## Edge cases

- Key missing while Gemini is chosen: the API and the worker refuse to start: "GEMINI_API_KEY is needed when LLM_PROVIDER or LLM_FALLBACK_PROVIDER is gemini."
- The key is set but Gemini is not chosen: nothing checks or uses it.
- A 4xx for a schema Gemini does not accept: `ProviderRefused` naming `INVALID_ARGUMENT`; not retried (as Ollama's 4xx).
- An answer cut by `MAX_TOKENS`: the text is not valid JSON, so the gateway counts `invalid_output` and retries.
- Gemini down with a mock or Ollama backup: the 11a failover answers.
- A `GEMINI_MODEL` that does not support `thinkingLevel` `MINIMAL` (some Pro models) is refused with 400 on every call, not retried (known gap; the default models support it).
- A `SAFETY` or `RECITATION` refusal still reports tokens, but `ProviderRefused` drops them, so cost and budget under-count such calls (known gap).
- Downgrade of the migration renames `gemini` eval rows to `ollama` and leaves their `llm_model` (a Gemini name), as PR 24's downgrade did.

## Out of scope

Gemini embeddings. The judge's self-preference study with Gemini. The Interactions API. Streaming. Function calling (our agents ask for JSON actions, as with Ollama). Vertex AI. Real calls in CI or in the cloud container (no key there).

## Evals

The real-model runs need the key, so they run on the Mac only (Nilesh, through the Mac thread), one at a time, with the same pass marks as the Ollama runs (they share the real-model rows):

| Suite | Command | Pass mark |
|---|---|---|
| Explanations | `evals/run.py --provider gemini` | at least 10 of 12 explanations `ok` (spec 03, R17) |
| Ask | `evals/run.py ask --provider gemini` | the suite's real-model marks (spec 06) |
| Agent, multi-agent, red team, judge | `evals/run.py <suite> --provider gemini` | each suite's real-model marks |

The scores are recorded in the tracker when the Mac thread runs them. The cloud build adds no new mock suite (the provider is covered by unit tests with a fake transport, R2 to R9); the full mock gate must stay unchanged.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `backend/ai/settings.py`, `backend/ai/pricing.py`, `backend/tests/test_gemini_settings.py` | nothing | R1 |
| 2 | `backend/ai/providers.py`, `backend/ai/gateway.py`, `backend/observability/metrics.py`, `backend/tests/test_gemini_provider.py`, `backend/tests/test_metrics.py` (if its cost test changes) | 1 | R2 to R9 |
| 3 | `backend/database/tables.py`, a migration, `backend/tests/test_migration_gemini.py` | nothing | R10 |
| 4 | `evals/run.py`, `evals/ask.py`, `evals/agent.py`, `evals/multi_agent.py`, `evals/judge.py`, `evals/red_team.py`, `evals/tests/`, `evals/README.md`, `.env.example`, README, docs | 1 to 3 | R11, R12; gate unchanged; `python -m pytest evals/tests` and `.claude/loop` pass |

## Result

Filled in at the end.
