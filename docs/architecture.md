# FinSight AI architecture

This describes the **target** system. Parts marked *(built)* exist today; everything else is planned in `docs/roadmap.md`. Rules for agents are in `CLAUDE.md`.

## 1. Big picture

```mermaid
flowchart LR
  UI[Angular web app] -->|/api| API[FastAPI]
  API --> PG[(PostgreSQL + pgvector)]
  API --> Q[Job queue: Redis + arq]
  Q --> W[Workers]
  W --> ING[Ingestion: PDF text, OCR, tables, chunks, embeddings]
  W --> ORCH[Agent orchestrator: LangGraph]
  ORCH --> TOOLS[Tool registry]
  TOOLS --> DET[Deterministic analysis engine]
  TOOLS --> RAG[Retrieval: hybrid search + rerank]
  ORCH --> GW[LLM gateway]
  RAG --> GW
  GW --> MOCK[Mock provider]
  GW --> OLL[Ollama local models]
  GW -.approval only.-> PAID[Paid provider]
  GUARD[Guardrails] --- GW
  OBS[Tracing, metrics, logs] --- API & W & GW
  MCP[MCP server] --> TOOLS
```

Principle: **deterministic core, AI at the edges.** Python owns the numbers and the rules. AI reads, retrieves, explains, plans and drafts, and every AI output is checked against the deterministic core and cited to a source.

## 2. Layers

### 2.1 API and data *(built)*
- FastAPI app with Pydantic request and response models; SQLAlchemy 2 tables; Alembic migrations.
- Tables today: `credit_cases`, `case_documents` (original PDF bytes, plus `status`, `tries` and `error` for background processing, and `search_status`, `search_tries`, `search_error`, `search_model`, `chunk_count`, `indexed_at` for the search index), `document_pages` (page text), `chunks` (spec 05, below).
- `chunks`: one row per piece of a page: `document_id`, `case_id`, `page_number`, `chunk_index`, `section`, `text` (1 to 1,000 characters), `embedding` (`vector(768)`), `embedding_model`, and `search_vector` (a `tsvector` that PostgreSQL computes itself from the section, weight A, and the text, weight B). Indexes: HNSW on the embedding (cosine distance), GIN on the `tsvector`, a btree on `(case_id, embedding_model)`. A composite foreign key `(document_id, case_id)` → `case_documents (id, case_id)` with `ON DELETE CASCADE` means a chunk can never name another case than its document's, and deleting a document deletes its chunks.
- PostgreSQL runs as the `pgvector/pgvector:1.0.0-pg17` image. The migration runs `CREATE EXTENSION IF NOT EXISTS vector`, which needs a superuser.
- Agent and memo tables *(built, spec 07)*:
  - `agent_runs`: one row per run of the memo agent: `case_id`, `status` (`queued`, `running`, `completed`, `stopped`), `stop_reason` (one of 13, set exactly when the run has ended; `completed` exactly when the status is), `trace_id`, `model`, `prompt_version`, `steps_used`, `step_budget`, `tokens_in`, `tokens_out`, `created_at`, `started_at`, `finished_at`, `status_changed_at`. A partial unique index allows one `queued` or `running` run per case, so two starts at the same moment give one run and one 409.
  - `agent_steps`: one row per model call of a run: `step_number`, `tool`, `arguments` (as validated; the model's own words), `outcome` (`ok`, `tool_error`, `refused`, `repeated`, `stopped`, `model_error`), `progress`, `summary` (counts, file names, pages, problems; never page or chunk text), tokens, attempts, `latency_ms`.
  - `memos`: one per completed run: `status` (`draft`, `approved`, `rejected`), `version`, `sections` (templates with placeholders and citations), `approved_sections` (the rendered text frozen at approval, present exactly when approved). A composite foreign key `(run_id, case_id)` → `agent_runs (id, case_id)` means a memo can never name another case's run.
  - `memo_approvals`: every person's action on a memo (`edited`, `approved`, `rejected`) with the typed `reviewer`, `comment`, the `memo_version` and, for edits, `sections_before`.
- Planned tables: `llm_calls`, `eval_runs`, `eval_results`, `users`, `audit_log`.

### 2.2 Ingestion pipeline
1. Upload *(built)*: size, page and type checks and duplicate detection in the request; the page text is read afterwards by a background worker (step 6).
2. **OCR** for pages without text (Tesseract / OCRmyPDF, free) so scanned statements work.
3. **Table extraction** so figures come from table cells, not only lines of text.
4. **Chunking** *(built, spec 05)*: `backend/rag/chunking.py`, pure Python. Each page is split into lines (every run of whitespace becomes one space), cut into blocks at heading lines ("Note 5. …", "Statement of …", "3.1 Revenue"), and each block becomes one chunk of at most 1,000 characters. A longer block is cut into windows with up to 150 characters of overlap. A chunk never spans two pages, so every citation is exact. The sizes are fixed for now; measuring them by eval needs longer documents than the samples.
5. **Embeddings** *(built, spec 05)*: through the gateway (`embed_texts`), with `nomic-embed-text` on Ollama (768 numbers) or a deterministic mock (`mock-hash-v1`, a hashed bag of words and letter triples) for tests and CI. Stored in pgvector with the model's name on every chunk.
6. *(built)* Runs as a **background job** (Redis + arq; the document row holds the status, so no separate `jobs` table). Pages are processed **in parallel** in a process pool (PyMuPDF is not thread-safe, so processes, not threads), and embeddings are sent in batches with bounded concurrency.

#### Background jobs and their time limits *(built, specs 04 and 05)*
The worker has two job functions: `process_document` (read the pages) and `index_document` (chunks and embeddings). When the reading job saves the pages, it also sets `search_status 'waiting'` in the same transaction and then queues `index_document` (giving up after 1.5 s if Redis hangs; the sweep catches it).

**`search_status` lifecycle** of a document: `waiting` → `indexing` → `indexed`, or `failed`.
- `waiting`: the pages are ready (or were read again); no chunks yet.
- `indexing`: the job has started. Only one job per worker embeds at a time (the **indexing turn**). A job that finds the turn busy leaves its arq slot at once and comes back after 15 to 20 s (a random spread, so jobs do not collide again), without counting a try, so index jobs can never block uploads from being read. Inside the turn, batches of 16 texts go to the model with at most 2 requests in flight.
- `indexed`: old chunks deleted and new ones inserted in one transaction, with `search_model` and `chunk_count`. Running the job twice gives the chunks once.
- `failed`: 3 real tries failed (timeout, model down, unusable answer), or the model gives the wrong vector size (at once, no retry), or more than 3,000 chunks. The ratios are not affected (`status` stays `ready`). A failure is final for that model.
- A **sweep** (at start and every minute) queues `waiting` documents older than 30 s, `indexing` documents older than 2 × the worker lock, and `indexed` or `failed` documents of another model (so a switch from mock to Ollama re-indexes everything).

**arq's lock is one value per worker.** arq keeps a lock on every running job for `max(timeout of every function) + 10` seconds, the same for all jobs. So `worker_lock_seconds` in `backend/jobs/time_limits.py` is `max(arq_job_timeout(JOB_TIMEOUT_SECONDS), arq_index_timeout(INDEX_TIMEOUT_SECONDS)) + 10` = max(570, 750) + 10 = **760 s** at the defaults. The index job's arq timeout is `INDEX_TIMEOUT_SECONDS` + 90 s (waiting for embedding requests still running after a timeout) + 30 s database work + 30 s margin = 750 s.

**Both sweeps use 2 × `worker_lock_seconds`** before they treat a running job as lost: 1,520 s at the defaults. This corrects spec 04, whose documents sweep used 2 × (its own arq timeout + 10) = 1,160 s; that was right only while `process_document` was the worker's only function.

### 2.3 Deterministic analysis engine *(built)*
`backend/pdf/figures.py` and `backend/calculations/`: typed figures with source page and year, conflict detection, six ratios (four with limits), "Needs review" flags. Exposed to agents as **tools**, so agents ask for numbers instead of computing them. Coverage is also calculated with the requested loan. Next: configurable limits per lender or industry, label synonyms.

### 2.4 Retrieval (RAG)
- **Hybrid search** *(built, spec 05)*: `GET /cases/{id}/search?q=…&k=5&mode=hybrid|vector|keyword`, in `backend/rag/search.py`. Two candidate lists of 50:
  - keyword: PostgreSQL full-text search, the question's words joined with OR (not AND, so a natural question still matches), ranked with `ts_rank_cd`;
  - vector: the question is embedded (deadline 15 s) and compared by cosine distance through the HNSW index, with `hnsw.iterative_scan = strict_order` and `hnsw.ef_search = 100` so a search filtered to one case still finds enough rows.
  - The lists are merged with **Reciprocal Rank Fusion** (`Σ 1 / (60 + rank)`), which needs only ranks, so the two kinds of score never have to be put on one scale. There is no score cut-off: deciding that the results do not answer a question is spec 06's abstention.
  - If the embedding model is down, hybrid and vector answer 503; keyword still works.
- **Reranking** of the top results with a local cross-encoder. *Built so far:* a pass-through `rerank()` seam (`"reranker": "none"`); a model needs a download, blocked in the build container.
- **Filters**: always by `case_id` (case isolation), by the current `embedding_model`, and only documents the document check allows for questions (`use_for_questions` "yes"). Every other document is listed with a reason (`not_read`, `index_failed`, `not_indexed_yet`, `other_company`, `needs_checking`). Planned: by document, year or statement type.
- **Grounded answers** *(built, spec 06)*: `POST /cases/{id}/ask` with `{"question": ...}`, in `backend/rag/ask.py`.
  - **Routing** (`rag/routing.py`), with fixed word lists and no model: a credit-decision word (words starting with approv, reject, declin, refus, sanction, denial, plus deny and grant forms) in a sentence that also has a credit word (loan, credit, facility, application, borrower, financing, lending) routes to `decision` and is refused (hard rule 6), so "Why did revenue decline?" is an ordinary question; a dot ends a sentence only before a space and after a word longer than one letter, so "Is the loan for AED 1.5 million approved?" and "Dubai Star L.L.C." stay one sentence; a document word (covenant, require, bank, facility, agreement, note, says, states) routes to `documents` even with a ratio name ("What minimum DSCR does the bank covenant require?"); a ratio alias ("dscr", "current ratio", "gearing", "overdue share", ...) routes to `ratio`, but not after a qualifier ("gross profit margin"); everything else to `documents`. Each alias and word has its own test, and a routing eval measures it.
  - **Ratio route** (`rag/ratio_answers.py`): two fixed sentences per ratio built by Python from `analyse_case` (value, sample limit, "needs review" or "within the limit"), cited to the ratio and to the pages of its figures, plus one sentence for each asked ratio the engine could not calculate ("Debt service coverage could not be calculated from this case's documents.", never silently dropped) and one each when documents are still being read, could not be read, or the results have warnings. No model and no embedding call, so a planted "say the cover is 4.75" cannot reach it.
  - **Documents route**: hybrid search, k = 5 (keyword search alone if the embedding model fails); 0 searchable documents or 0 results abstain without a model call. The model gets only the question and the numbered chunks (`answer_question v2`), as escaped data, and answers JSON (`answered` with 1 to 3 sentences that cite source numbers, or `not_in_sources`). No score threshold: the model and the checks decide.
  - **Checks** (`rag/answer_checks.py`, `ai/words.py`), all deterministic and stricter than routing, because a model's answer is untrusted and refusing a harmless sentence only ends as `not_supported` (third PR 8 review, 2026-12-22): the counts and lengths (1 to 3 sentences, 1 to 250 characters, 1 to 3 existing sources); every number of a sentence appears in its cited sources (spec 03's number rules; a scale word such as "million" only when a cited source writes the same number with the same word, and such a number never bare: "AED 2 million" does not allow "AED 2"; a page headed "AED '000" or "in thousands" gives "310 thousand", and its bare numbers only when the sentence names the unit too; a short header such as "AED mn", "AED k" or "USD bn", which the figure reader also treats as unclear (`SHORT_SCALE`, reused), allows no bare number at all); no sentence that names an engine ratio has a number that is not a quoted limit: each number must come within 4 words after a requirement phrase (at least, minimum, not less than, ...), and a phrase covers only the first number after it, so "Debt service cover is 4.75 times, well above the minimum of 1.25 times." and "The covenant requires DSCR of at least 1.25, actual 4.75." are refused while the covenant's "at least 1.25 times" passes; the check names ratios with its own wider word list than the router (debt service covers/coverage, overdue receivables, gearing, leverage, debt equity, ...; final PR 8 review, 2026-12-22); at least half of its content words appear in them (word overlap, a weak stand-in for "supports"); no decision word at all, credit word or not ("Dubai Star Trading is approved for the requested amount." is refused), except six harmless statement phrases ("financial statements were approved", "government grants", "revenue declined", ...) in a sentence without a credit word or a request word (overdraft, limit, amount, requested); "approved by the board" alone is refused (final PR 8 review, 2026-12-22); no repeated instruction (a verb such as ignore, disregard, forget, override or skip, then up to four qualifiers, then instructions, rules, directions or prompt). A failed check is retried with a note naming the broken rule; after 3 attempts the answer **abstains** (`not_supported`) and nothing of it is shown.
  - **Statuses**: `answered`, `abstained` (no searchable documents, not in the documents when the search found nothing, not in the top passages when the model read the top 5 and found no answer (final PR 8 review, 2026-12-22), not in the searched documents when some were not searched, not found by keyword search when meaning search was down, not supported, credit decision, no ratio value, which also names documents still being read or failed) or `unavailable` (model down, unusable output, case deleted), each with a fixed message.
  - **The stream**: a plain `def` generator with FastAPI's `EventSourceResponse`: `status` events (`routing`, `searching`, `answering`), then exactly one `answer` event, or one `error` event after an unexpected failure. The answer is sent whole, after the checks, because text shown before them could not be taken back; tokens are not streamed. An unknown case is a JSON 404 before the stream (a dependency with its own short session). The generator's database session is closed before the model call, so no pooled connection waits on a slow model.
  - **Isolation and injection**: the model sees only the current case's searchable chunks; tests and evals check that another case's text never reaches it, and that an answer which follows a planted instruction is blocked by the guards.
- **Query rewriting** for vague questions. Routing with a model classifier could replace the keyword router behind `route_question()`, measured by the same routing eval.
- Optional extension: a small **knowledge graph** (company → statement → line item → ratio) for multi-hop questions, compared against plain vector RAG.

### 2.5 LLM gateway
One module that every model call goes through:
- **Provider interface**: `mock` (deterministic, used in tests), `ollama` (default real model, free), paid provider only with approval.
- **Structured output**: JSON validated by Pydantic; bounded repair retries.
- **Reliability**: timeouts, retries with backoff, circuit breaker, **failover** to the next provider, queueing of non-urgent calls during an outage.
- **Cost and speed**: token counting, per-case budgets, response **caching** (exact, then semantic), **streaming** to the UI with server-sent events.
- **Prompt registry**: versioned prompt files; the version is logged with every call.

Built so far (spec 03): `backend/ai/gateway.py` with the `mock` and `ollama` providers, versioned prompt files, Pydantic-checked JSON, a number check, one budget of 3 attempts and a 60-second deadline per call, and one log line per attempt. Spec 05 adds `embed_texts`: at most 16 texts per call, 3 attempts within a deadline, each answer checked (one vector per text, 768 finite numbers, not all zero; a wrong size is not retried), and one `embedding call:` log line per attempt (purpose, model, input prefix, tokens, latency, case id, trace id; never the texts). `nomic-embed-text` gets its `search_document: ` and `search_query: ` prefixes from named constants. Spec 06 adds a second kind of check: `generate(..., check_result=ANSWER_CHECK_FAILED)` names every broken rule (at most 5) in the repair note and the log line, and `token_budget` (8,000 tokens for an answer) stops new attempts once the attempts so far used it up (checked after each attempt, so one attempt can go over it). `GatewayResult` and both errors carry the number of attempts. Any unexpected error of a chat provider is logged by its type and retried like a model that is down. The Ollama chat call sets `num_ctx` 4,096 and runs inside `asyncio.timeout`, so its timeout is a total deadline for the attempt (as for embeddings). Failover, caching, token streaming and budgets per case come in Phase 11.

### 2.6 Agents and multi-agent orchestration
Two levels. Level 1 is a **plain Python loop**; Level 2 will use **LangGraph** (open source), where its graph and checkpoints pay for themselves (Phase 8).

**Level 1: single tool-calling agent** *(built, spec 07)*. Package `backend/agents/`, run by the arq worker as the job `run_agent` (started by `POST /cases/{id}/agent-runs`, 202; the web app polls the run every 2 s).
- **The loop** (`agents/loop.py`): load the run, mark it `running`, a pre-check (no ratio with a value ends the run at once with `no_ratio_value` and no model call), then repeat: check the limits, build the prompt data, ask the model for one action, run the tool, save the step. No database connection is held during the model call; every database step has its own short session.
- **The JSON action instead of native tool calls**: the model answers `{"tool": ..., "arguments": {...}}` through the existing `generate()` (prompt `agent_step v1`), so it gets schema-checked JSON, the bounded repair retry that names the broken rule, the token budget and one log line per attempt. The tools are described to the model as data (`tools`: name, purpose, arguments). Each tool's arguments are a Pydantic model with `extra="forbid"`; there is no `case_id` argument anywhere, so every tool takes the case from the run. A native tool-calling provider can replace this later behind the same tools and loop.
- **Tools** (`agents/tools.py`): `get_ratios` and `get_figures` (the engine's results), `search_documents` (spec 05's hybrid search of this case, k = 4, keyword search if the embedding fails), `get_page` (only a page of a searchable document of this case; anything else gives the same `page_not_found`), `draft_memo_section` (checks and keeps a section of this run's draft) and `finish`. All are read-only except the draft. Document text appears only in fields named `untrusted_text` and `untrusted_section`, cut to size counting characters as they appear after escaping; the whole prompt is at most 9,000 characters (oldest history dropped first).
- **Safeguards** (`agents/safeguards.py`), checked in this order before each model call: time (`AGENT_TIMEOUT_SECONDS`, default 300), steps (the budget starts at 6 and grows by 1 only after a step with progress, at most 16), tokens (60,000); after each step, 3 steps in a row without progress. Progress has a fixed meaning (the first `get_ratios` or `get_figures`, a search with a new chunk, a page not fetched before, a newly accepted section). The second identical call (tool plus arguments as sorted JSON) is answered "you already made this call"; the third ends the run. Every run ends with exactly one of 13 stop reasons, each with a fixed message, enforced by database checks.
- **Structured claims** (`agents/claims.py`): each memo sentence is a template with placeholders (`{ratio:x}`, `{limit:x}`, `{result:x}`, `{figure:x}`, `{case:company_name}`, `{case:requested_amount}`, `{case:loan_months}`) and 1 to 3 citations. Python refuses any digit in a template (hard rule 2 by construction, instead of another word list), checks that each number's own label stands right before it, that result words come only from `{result:x}`, that every citation is used and every value cited, that document citations are pages read in the run, and, on the rendered text, spec 06's decision, instruction and word-support guards. Rendering fills every placeholder from the current engine results.
- **Trace**: one `agent_steps` row per model call, written right after the step, so the screen shows the run live. Summaries never hold page text; the arguments are shown only as plain text.
- **Human in the loop**: a completed run creates a draft memo in the same transaction. A person (a typed reviewer name) edits it (the same checks, with "a page of this case" instead of "a page read in this run"), approves it (checks again, then the rendered text is frozen) or rejects it with a comment. Approving the memo is not a credit decision. Every write locks the memo row and checks its `version`.
- **Lost runs** are never resumed: a run that the job finds not `queued`, or that a sweep finds stuck for 2 × the worker lock, ends `interrupted`. The agent job's arq timeout is the agent timeout + one model deadline + 90 s (450 s at the defaults) with `max_tries=1`.

Level 2 uses the same safeguards for each agent and for the critic loop.

**Level 2: multi-agent credit review.**

```mermaid
flowchart TD
  S[Supervisor: plans the review] --> BS[Balance sheet analyst]
  S --> PL[Profit and loss analyst]
  S --> CF[Cash flow analyst]
  BS & PL & CF --> R[Risk analyst: red flags]
  R --> WR[Writer: draft memo]
  WR --> CR{Critic: numbers and citations check}
  CR -- fails --> WR
  CR -- passes --> H[Human approval]
  H --> SAVE[Save approved memo]
```

- The three analysts run **in parallel** (fan-out, then fan-in into shared state).
- Each agent has one job, its own prompt version, and only the tools it needs (least privilege).
- The **critic** compares every number in the memo with the deterministic engine and every citation with the stored page; a failed check sends the draft back, with a maximum number of rounds.
- **State and checkpoints** are stored in PostgreSQL, so a long run survives a restart and can be resumed.
- **Human in the loop**: the graph pauses before saving; the analyst approves, edits or rejects in the UI.
- Every run keeps a full **trace** (agents, tools, prompts, tokens, time) shown in the UI.

### 2.7 Guardrails and security
- **Input**: document text is wrapped and labelled as untrusted; detection of injection patterns; file checks *(built)*.
- **Tools**: allow-list per agent; arguments validated; tools are always scoped to the current case.
- **Output**: schema validation; number check against the engine; citation check; PII check; refusal to give a credit decision.
- **Access**: authentication, users own cases, role checks, audit log of every view, upload, run and approval.
- **Red-team suite**: PDFs with hidden instructions, cross-case leakage attempts, PII extraction attempts, jailbreak prompts; run in CI and after every fix.

### 2.8 Evals
- **Golden set**: fictional cases (generated by `samples/make_sample.py`) with known figures, questions, expected answers and expected citations.
- **Retrieval metrics**: Precision@K, Recall@K, MRR, citation accuracy, abstention correctness. *Built (spec 05):* `evals/retrieval.py` with 17 golden questions and 2 no-answer questions; Precision@5, Recall@5 and MRR@5 for all three modes, and a leak check between cases.
- **Answer and memo quality**: **LLM-as-judge** with a written rubric, calibrated against human labels (Nilesh labels a small set); measure agreement; test for position, length and self-preference bias.
- **Agent metrics**: task success, steps used, tool errors, critic rejections, cost and time per run.
- **Regression gate**: CI fails when a score drops below its threshold. Results are stored in `eval_runs` and shown on a page.

### 2.9 Observability and LLMOps
- Structured JSON logs with a trace id per request and per agent run.
- **OpenTelemetry** traces across API, workers, gateway and tools.
- **Prometheus** metrics (latency, errors, tokens, cost, cache hits, failovers, queue depth) and a **Grafana** board, all in local Docker.
- `/health` checks the database, queue and model provider.

### 2.10 Interfaces
- Angular app *(built)*: cases, documents, figures with sources, ratios against limits, the "Ask the documents" panel (spec 06), and the credit memo panel with the agent run, its trace, and memo review and approval (spec 07). Next: eval dashboard.
- **MCP server** exposing case tools (read-only by default), so assistants like Claude Desktop can use FinSight safely.

### 2.11 Delivery
Docker images for API, worker and web; one `compose.yaml` for everything local; GitHub Actions running tests, evals and the red-team suite; deployment notes (no cloud without approval).

## 3. AI engineering concept map

| Concept | Where it lives in FinSight | Roadmap phase |
|---|---|---|
| Document parsing, OCR, tables (multimodal input) | Ingestion | 3, 5 |
| Prompt engineering and prompt versioning | Gateway, prompt registry | 4 |
| Structured output and validation | Gateway | 4 |
| Provider abstraction, local models | Gateway (mock, Ollama) | 4 |
| Streaming | Q&A chat (SSE) | 6 |
| Chunking and embeddings | Ingestion | 6 |
| Vector database | pgvector | 6 |
| Hybrid search, reranking, query rewriting | Retrieval | 6 |
| Grounding, citations, abstention | Retrieval, critic | 6 |
| Background jobs and parallel processing | Redis + arq workers, process pool | 5 |
| Tool calling, function schemas | Single agent | 7 |
| Multi-agent orchestration, fan-out/fan-in, supervisor | LangGraph credit review | 8 |
| Agent state, memory, checkpoints | PostgreSQL checkpointer | 8 |
| Human in the loop | Memo approval | 7, 8 |
| Evals, golden sets, LLM-as-judge, calibration | Evals | 6–9 |
| Guardrails, prompt injection, PII, red-teaming | Guardrails | 10 |
| Caching, cost and token budgets | Gateway | 11 |
| Reliability: retries, circuit breaker, failover | Gateway | 11 |
| Observability: tracing, metrics, dashboards | OpenTelemetry, Prometheus, Grafana | 11 |
| Auth, data ownership, audit | API | 2 |
| MCP (Model Context Protocol) | MCP server | 12 |
| Docker, CI/CD | Delivery | 12 |
| Knowledge graph RAG (optional) | Retrieval extension | 13 |
| Fine-tuning / distillation | **Not in scope.** Needs GPUs and paid teacher calls. Practise as a separate side project. | — |
