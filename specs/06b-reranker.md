# 06b: A reranker for document search

- **Status:** Approved (2026-12-24, after two spec checks; the second check's findings are applied below)
- **Roadmap item:** Phase 6, "local reranker" (the tracker shows "Hybrid search and reranking: Partial; the reranker is a pass-through seam"); an extra after Phase 12
- **Branch:** `feat/06b-reranker`

## Goal

Search and the cited answers (`/search`, `/ask`, the agents' `search_documents`) can reorder the hybrid search's candidates with a reranker. Hybrid search finds candidates quickly; a reranker reads the question and each passage together and puts the passages that really answer it first. A free local **cross-encoder** (`fastembed`, ONNX, on the analyst's computer) is the real model; a deterministic **lexical** reranker runs in tests and CI. The retrieval eval shows the scores with and without it.

## User steps

1. On the Mac, once (needs Nilesh's yes, about 80 MB): `python -m ai.reranker_download` from `backend/` downloads the model into `RERANKER_CACHE_FOLDER`. Then the analyst sets `RERANKER=cross_encoder` in `.env` (default `none`, so nothing changes until then). Requests never download anything.
2. Searches and answers then use the reranked order. `GET /cases/{id}/search` shows `"reranker": "cross_encoder"` and each result's `rerank_score`.
3. If the reranker fails (model missing, no network for the first download, an error), search still answers in the hybrid order, with `"reranker_failed": true`, and a WARNING log line.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **Settings** (`backend/ai/settings.py`): `RERANKER` in `none`, `lexical`, `cross_encoder` (default `none`; anything else stops start-up with a clear message); `RERANKER_MODEL` (default `Xenova/ms-marco-MiniLM-L-6-v2`; empty means the default; 1 to 100 characters of `[A-Za-z0-9._/-]`, else a start-up error); `RERANKER_CACHE_FOLDER` (default `<repo>/.cache/reranker`, worked out from `Path(__file__)`; a relative value is taken from the repo root; `.cache/` is added to `.gitignore`); `RERANK_CANDIDATES` (default 20, a whole number 1 to 100, `read_whole_number`); `RERANK_TIMEOUT_SECONDS` (default 10, above zero, `read_seconds`). `.env.example` documents each. `backend/tests/conftest.py` sets `RERANKER=none`, `RERANKER_MODEL=""`, `RERANK_CANDIDATES=20` and `RERANK_TIMEOUT_SECONDS=10`, and `evals/run.py` `set_server_env` sets the same keys (`RERANKER` to the chosen value, default `none`) plus `RERANKER_CACHE_FOLDER` (the default `<repo>/.cache/reranker`; the download command prints the folder it used, and the Mac row needs it to be the default) explicitly, so a value in `.env` never reaches tests or evals (mistakes.md, `load_dotenv`). | `test_rerank_settings.py`: each value and each refusal |
| R2 | **One gateway** (CLAUDE.md: all model calls go through `ai/gateway.py`): `gateway.rerank_scores(question, passages, *, case_id, trace_id, provider: Reranker \| None = None) -> RerankResult` (scores in the passages' order, model name, latency). The providers live in `ai/providers.py`: a `Reranker` base class (like `Embedder`), `LexicalReranker` and `CrossEncoderReranker`, behind `get_reranker()`; only `providers.py` imports `fastembed`, and only inside `CrossEncoderReranker` (a lazy import). **Time limit:** the gateway runs the provider in a worker thread and waits at most `RERANK_TIMEOUT_SECONDS`; on timeout it raises `ModelUnavailableError` (result `timeout`), and the thread's late result is thrown away. One shared `ThreadPoolExecutor(max_workers=2)` per process, never used as a `with` block (that would wait for the thread and undo the limit). One attempt, no retry (the same input gives the same scores). **Input cap:** at most `RERANK_CANDIDATES` passages, each cut to 2,000 characters (the model also cuts each pair at its own 512 tokens). **Errors:** the provider turns fastembed's generator into a list inside its own `try`; the gateway catches every exception from the provider (`except Exception`, the last catch), logs the error type name only, and raises `ModelUnavailableError`. **Output check:** one score per passage, each an `int` or `float` (not a `bool`) and finite, or `ModelOutputError`. **Log:** every call writes one INFO line `rerank call: provider=... model=... inputs=N tokens_in=0 latency_ms=... cost=0 case_id=... trace_id=... result=ok\|failed\|timeout\|invalid_output detail=<type name or reason>`, never the question, passage or exception text. No tracing span or metric is added (out of scope). | `test_rerank_gateway.py`: the log line (caplog, and once in a real uvicorn run by the verifier, mistakes.md); a wrong count, a NaN, an infinity and a `True` each refused; a provider raising a plain `RuntimeError` with text in its message gives `ModelUnavailableError` and a log line without that text; a provider that sleeps past the limit gives `timeout` within limit + 1 s; nothing but `providers.py` imports `fastembed` (a grep test) |
| R3 | **Lexical reranker** (deterministic, for tests and CI). Passage = `section + "\n" + text` (or `text` when the section is null), for both rerankers. Question and passage are NFKC-normalised and lower-cased; passage words are the `WORD_PATTERN` words. Score = the number of the question's content words (`ai/words.py` `content_words`) that match some passage word by `same_word`, divided by the number of question content words (0 when the question has none). Examples: "Which bank provides the working capital facility?" (bank, provides, working, capital, facility) against "The facility from Gulf Crescent Bank carries covenants." is 2/5 = **0.4**; "What covenant must the company meet?" against the same passage is 1/4 = **0.25** (covenant/covenants by `same_word`). | unit tests with these two values and a no-content-word question (0) |
| R4 | **Cross-encoder reranker**: `fastembed.rerank.cross_encoder.TextCrossEncoder(model_name=RERANKER_MODEL, cache_dir=RERANKER_CACHE_FOLDER, threads=1, local_files_only=True)`, so a request never contacts the network and a missing model fails at once. One instance per process, created under a `threading.Lock`; a failed creation is not cached. Scores from `list(rerank(question, passages))` (floats, any sign). **Download command** `backend/ai/reranker_download.py` (`python -m ai.reranker_download`): calls `providers.download_reranker_model(model, folder)` (it never imports `fastembed` itself), which creates the model once without `local_files_only` into `RERANKER_CACHE_FOLDER` and prints where; never run by tests, CI or the evals. **Pins** in `backend/requirements.txt`, each with a comment: `fastembed==0.10.0` (Apache-2.0) and `onnxruntime==1.23.2` (the last release with a Python 3.13 Intel Mac build; Nilesh's Mac is Intel). The verifier installs the requirements in a clean venv and runs the Docker smoke build (`-p finsight-smoke` only). Docker is out of scope for `cross_encoder`: there it reports `reranker_failed`. | `test_rerank_providers.py` with a fake `TextCrossEncoder`: the arguments passed (including `local_files_only=True`, `threads=1`), one creation for two calls, a failed creation tried again; the real model only on the Mac |
| R5 | **Search** (`rag/search.py`): `rerank(question, results, case_id, trace_id) -> RerankOutcome(results, failed: bool)` replaces the pass-through. With `none`, or 0 or 1 results, it makes no call and returns the list unchanged (`rerank_score` null). Otherwise it takes the first `RERANK_CANDIDATES` results of the RRF order, scores them through the gateway, sorts them by the exact score (highest first, ties keep the RRF order), and puts the rest after them unchanged with `rerank_score` null; then `k` are kept as today. `rerank_score` is the score rounded to 6 decimals. `search_case` catches `ModelUnavailableError` and `ModelOutputError` from reranking, keeps the RRF order, sets `reranker_failed`, writes one WARNING line from `rag/search.py` naming only the error type, and still answers 200, so no rerank error reaches `ask.search_with_fallback`. `answer.reranker` names the setting. Reranking runs inside `search_case`'s open transaction (accepted: at most `RERANK_TIMEOUT_SECONDS`). Case isolation is unchanged: only the case's own candidates are reranked (hard rule 5). | `test_search.py` additions: order changed by the lexical reranker on a hand-built case; only the first N reordered and the tail's score null; ties keep RRF order; a failing reranker keeps the RRF order with `reranker_failed`; another case's chunks never appear. The two existing seam tests (`test_rerank_returns_the_list_unchanged`, `test_rerank_runs_after_the_merge_and_before_the_cut`) are updated to the new signature |
| R6 | **Contract** (`validations/search.py`): `SearchAnswer.reranker` becomes `Literal["none", "lexical", "cross_encoder"]`; new `reranker_failed: bool = False`; `SearchResult.rerank_score: float \| None = None`. `/ask` and the agents' `search_documents` use the reranked order; the text they give a model is unchanged (passages stay `untrusted_text`, hard rule 4). `/ask` does not expose `reranker_failed` (log only). | a `test_ask.py` and a `test_agent_tools.py` test with `RERANKER=lexical`: sources come in the reranked order and the passage text sent is unchanged; the agent and ask evals still pass |
| R7 | **Docs**: README (how to turn it on, the one-time download, that the model runs locally and nothing leaves the computer after the download), tracker, architecture line updated. | review |

## Edge cases

- `RERANK_CANDIDATES` larger than the number of results: all are reranked.
- One result, or none: no gateway call.
- A question with no content words ("what is it?"): lexical scores are all 0, so the RRF order is kept (ties keep the RRF order).
- Equal scores: the RRF order decides.
- The model was never downloaded: `local_files_only` fails at once; `reranker_failed` true, RRF order, a WARNING line naming the error type only. The next search tries again (fast).
- A model that loads slowly on first use (over `RERANK_TIMEOUT_SECONDS`) gives `timeout`, and later calls also time out while waiting for the creation lock until loading ends; accepted, each logs `result=timeout`.
- Keyword mode and vector mode are reranked the same way as hybrid.

## Shared contract

`GET /cases/{case_id}/search?q=...&k=...&mode=...` (unchanged parameters) → 200

```json
{
  "question": "...", "mode": "hybrid", "k": 5, "embedding_model": "...",
  "reranker": "lexical", "reranker_failed": false,
  "documents_searched": 2, "documents_not_searchable": 0, "not_searchable": [],
  "results": [{"...": "as today", "rerank_score": 0.75}]
}
```

No table change, no migration. No frontend change (the web app does not show search scores).

## Out of scope

A reranker through Ollama or Gemini, reranking inside the RRF merge, a GPU, showing scores in the web app, `cross_encoder` inside Docker, a tracing span or metrics for rerank calls, MCP `search_documents` scores (it keeps reporting `rrf_score` while its order may be reranked; a known gap).

## Evals

The retrieval suite (`evals/retrieval.py`, golden set of spec 05, Recall@5 and MRR@5 worked out by the eval itself) gains two rows inside `MAIN_ROWS`, right after `golden_set_scores` and before `deleted_notes_are_not_searched` (both files of case A are still there). `run_retrieval` sets `state.database_url`, and each row opens its own `JobLab(state.database_url).extra_api(...)` with its own log path while the main API stays up:

| Suite | Case | Expected result |
|---|---|---|
| Retrieval | **RR1** `JobLab(database_url).extra_api({"RERANKER": "lexical"})` on the same data, no worker; the golden set, hybrid | Recall@5 **0.971**, MRR@5 **0.811** (measured by a prototype of R3 and R5 on 2026-12-24; pass marks 0.80 and 0.65); printed next to the main rows' scores, labelled with the main API's reranker (`none`: 0.912 and 0.781) with "lexical beats none on MRR@5: yes/no"; recorded as `retrieval/lexical_hybrid_recall_at_5` and `retrieval/lexical_hybrid_mrr_at_5`; every answer has `reranker == "lexical"`, `reranker_failed == false`, and a non-null `rerank_score` on every result |
| Retrieval | **RR2** `extra_api({"RERANKER": "cross_encoder", "RERANKER_CACHE_FOLDER": <a new empty temporary folder>})`: the model is missing, so it fails at once with no network (also as root) | for 3 golden questions: 200, `reranker == "cross_encoder"`, `reranker_failed == true`, every `rerank_score` null, and the chunk ids in exactly the order the `none` API gave in the main rows (kept in `RetrievalState`); the API log has one `rerank call:` line with `result=failed` per search, one WARNING naming only the error type, and no question text |
| Retrieval (Mac only) | `evals/run.py retrieval --reranker cross_encoder --no-record` after the download command | sets `RERANKER` for the main API; `first_answer_names_the_model` expects the chosen reranker; hybrid Recall@5 and MRR@5 printed, pass marks as above; recorded in the tracker |

The lexical reranker is a test double; no gain over `none` is promised, the eval only prints it.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/retrieval.py`, `evals/run.py` (`--reranker`, `set_server_env`), `evals/tests/` | contract | RR1 and RR2 fail before the code; `python -m pytest evals/tests` passes |
| 1 | `backend/ai/settings.py`, `backend/ai/gateway.py`, `backend/ai/providers.py`, `backend/ai/reranker_download.py`, `backend/rag/search.py`, `backend/validations/search.py`, `backend/requirements.txt`, `.env.example`, `.gitignore`, `backend/tests/conftest.py`, `test_rerank_settings.py`, `test_rerank_gateway.py`, `test_rerank_providers.py`, `test_search.py`, `test_ask.py`, `test_agent_tools.py` | contract | R1 to R6 pass; full backend suite passes |
| 2 | README (turning it on, the one-time download that needs Nilesh's yes, that the model then runs locally with no network), tracker, `docs/architecture.md`, `evals/baseline.json` | 0, 1 | docs match; gate passes |

## Result

Filled in at the end.
