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
- Review tables *(built, spec 08a)*, in the migration `add_review_runs`:
  - `agent_runs` gains `kind` (`single` or `review`, default `single`) and `stopped_agent` (the agent that stopped a review, set exactly when the stop reason is `agent_stopped`); the stop reasons grow from 13 to 15 (`agent_stopped`, `critic_rounds`). The partial unique index still allows one `queued` or `running` run per case, of either kind.
  - `agent_steps` gains `agent` (default `memo_agent`) and `execution` (default 1); the unique step number is per `(run_id, agent, execution)`.
  - `agent_tasks`: one row per agent execution of a review: `run_id` (`ON DELETE CASCADE`), `agent`, `execution` (unique per run and agent), `status` (`running`, `completed`, `stopped`, `skipped`), `stop_reason` (set exactly when not running), `steps_used`, `step_budget`, `tokens_in`, `tokens_out`, `model` and `prompt_version` (of the execution's first successful model call), `started_at` and `finished_at` from the database clock. The rows prove that the analysts overlapped.
- Resume columns and checkpoint tables *(built, spec 08b)*, in the migration `add_review_resume`:
  - `agent_runs` gains `lease_token` (uuid), `lease_until` (time), `resumes` (0 to 2, shown in the API) and `claims` (how many times the review sweep has claimed the run; internal, never returned). A check allows a lease, a resume or a claim only on a review run. The lease token never leaves the database: it is not in the API, a job id, a job argument or a log line.
  - Four tables of `langgraph-checkpoint-postgres` 3.2.1: `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`. Their SQL is **copied into our migration** (frozen; `CREATE INDEX CONCURRENTLY` written without `CONCURRENTLY`, because Alembic runs in one transaction), and `checkpoint_migrations` gets the rows 0 to 9, so the library's own `setup()` finds nothing to do (and our saver refuses to call it). A test compares the frozen SQL with the library's, so an upgrade that adds a migration fails it. `migrations/env.py` leaves these tables out of `alembic check`. They have no foreign key: `thread_id` is the run id as text, and the rows are deleted when the run ends (and by the review sweep for runs that are gone).
- All tables today: `credit_cases`, `case_documents`, `document_pages`, `chunks`, `agent_runs`, `agent_steps`, `agent_tasks`, `memos`, `memo_approvals`, and the four checkpoint tables.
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

**arq's lock is one value per worker.** arq keeps a lock on every running job for `max(timeout of every function) + 10` seconds, the same for all jobs. So `worker_lock_seconds` in `backend/jobs/time_limits.py` is the longest of the four job timeouts + 10: `max(arq_job_timeout, arq_index_timeout, arq_agent_timeout, arq_review_timeout) + 10` = max(570, 750, 450, 570) + 10 = **760 s** at the defaults (310 s at the jobs eval's `AGENT_TIMEOUT_SECONDS=30`, where the review's 300 s wins). The index job's arq timeout is `INDEX_TIMEOUT_SECONDS` + 90 s (waiting for embedding requests still running after a timeout) + 30 s database work + 30 s margin = 750 s.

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
Two levels. Level 1 is a **plain Python loop**; Level 2 uses **LangGraph** (open source), where its graph pays for itself (Phase 8; with PostgreSQL checkpoints so a review resumes after a crash, spec 08b).

**Level 1: single tool-calling agent** *(built, spec 07)*. Package `backend/agents/`, run by the arq worker as the job `run_agent` (started by `POST /cases/{id}/agent-runs`, 202; the web app polls the run every 2 s).
- **The loop** (`agents/loop.py`): load the run, mark it `running`, a pre-check (no ratio with a value ends the run at once with `no_ratio_value` and no model call), then repeat: check the limits, build the prompt data, ask the model for one action, run the tool, save the step. No database connection is held during the model call; every database step has its own short session.
- **The JSON action instead of native tool calls**: the model answers `{"tool": ..., "arguments": {...}}` through the existing `generate()` (prompt `agent_step v1`), so it gets schema-checked JSON, the bounded repair retry that names the broken rule, the token budget and one log line per attempt. The tools are described to the model as data (`tools`: name, purpose, arguments). Each tool's arguments are a Pydantic model with `extra="forbid"`; there is no `case_id` argument anywhere, so every tool takes the case from the run. A native tool-calling provider can replace this later behind the same tools and loop.
- **Tools** (`agents/tools.py`): `get_ratios` and `get_figures` (the engine's results), `search_documents` (spec 05's hybrid search of this case, k = 4, keyword search if the embedding fails), `get_page` (only a page of a searchable document of this case; anything else gives the same `page_not_found`), `draft_memo_section` (checks and keeps a section of this run's draft) and `finish`. All are read-only except the draft. Document text appears only in fields named `untrusted_text` and `untrusted_section`, cut to size counting characters as they appear after escaping; the whole prompt is at most 9,000 characters (oldest history dropped first).
- **Safeguards** (`agents/safeguards.py`), checked in this order before each model call: time (`AGENT_TIMEOUT_SECONDS`, default 300), steps (the budget starts at 6 and grows by 1 only after a step with progress, at most 16), tokens (60,000); after each step, 3 steps in a row without progress. Progress has a fixed meaning (the first `get_ratios` or `get_figures`, a search with a new chunk, a page not fetched before, a newly accepted section). The second identical call (tool plus arguments as sorted JSON) is answered "you already made this call"; the third ends the run. Every run ends with exactly one of 13 stop reasons, each with a fixed message, enforced by database checks.
- **Structured claims** (`agents/claims.py`): each memo sentence is a template with placeholders (`{ratio:x}`, `{limit:x}`, `{result:x}`, `{figure:x}`, `{case:company_name}`, `{case:requested_amount}`, `{case:loan_months}`) and 1 to 3 citations. Python refuses any digit in a template (hard rule 2 by construction, instead of another word list), checks that each number's own label stands right before it, that result words come only from `{result:x}`, that every citation is used and every value cited, that document citations are pages read in the run, and, on the rendered text, spec 06's decision, instruction and word-support guards. Rendering fills every placeholder from the current engine results.
- **Trace**: one `agent_steps` row per model call, written right after the step, so the screen shows the run live. Summaries never hold page text; the arguments are shown only as plain text.
- **Human in the loop**: a completed run creates a draft memo in the same transaction. A person (a typed reviewer name) edits it (the same checks, with "a page of this case" instead of "a page read in this run"), approves it (checks again, then the rendered text is frozen) or rejects it with a comment. Approving the memo is not a credit decision. Every write locks the memo row and checks its `version`.
- **Lost runs** are never resumed (unchanged by spec 08b, which resumes only reviews): a run that the job finds not `queued`, or that spec 07's sweep (single runs only) finds stuck for 2 × the worker lock, ends `interrupted`. The agent job's arq timeout is the agent timeout + one model deadline + 90 s (450 s at the defaults) with `max_tries=1`.

Level 2 uses the same safeguards for each agent and for the critic loop.

**Level 2: multi-agent credit review** *(built, spec 08a; checkpoints and resume, spec 08b)*. Run by the arq worker as the job `run_review` (started by `POST /cases/{id}/review-runs`, 202; arq timeout 570 s at the defaults, `max_tries=1`, the worker lock unchanged at 760 s).

```mermaid
flowchart TD
  S[Supervisor: Python, plans the review] --> BS[Balance sheet analyst]
  S --> PL[Profit and loss analyst]
  S --> CF[Cash flow analyst]
  BS & PL & CF --> G[gather]
  G --> R[Risk analyst: red flags]
  R --> WR[Writer: draft memo]
  WR --> CR{Critic: numbers and citations check}
  CR -- fails, rounds left --> WR
  CR -- passes --> M[Draft memo]
  M --> H[Human approval: spec 07's memo API]
```

- **The graph** (`agents/review_graph.py`): a `StateGraph`, compiled with the job's checkpointer (`GuardedSaver`, below; tests may compile it without one). Every conditional edge is added with its list of targets, so `get_graph()` shows the 16 edges and a test checks them exactly. Every path to the end sets one stop reason. The node functions are methods of `ReviewNodes`, built from the run row, so the case id is never in the shared state and no node can take it from there (hard rule 5). Graph steps are capped (`recursion_limit` 25).
- **Shared state** (`ReviewState`, a `TypedDict` of plain JSON values): the plan, each agent's claims (templates and citations), pages read as `[document_id, page]` pairs, the draft, the critic's problems, the round and the stop reason. No page or chunk text and no provider object.
- **Supervisor** (plain Python): the pre-check (no ratio with a value → stop, no model call) and the plan (an analyst runs when its statement has a ratio with a value; otherwise its node records it `skipped` and returns at once, so the join never waits for a node that did not start).
- **Parallel analysts** (fan-out, fan-in): the three analyst nodes run in the same LangGraph superstep on its thread pool (`max_concurrency` 3); `add_edge([three analysts], "gather")` waits for all three. Each writes only its own key of dict channels with a merge reducer, and readers iterate the fixed `ANALYSTS` order, so the result never depends on who finished first. A unit test makes the overlap strict with a `threading.Barrier(3)`; in a run, the `agent_tasks` times show it (latest start before earliest end).
- **Least privilege**: `AGENT_TOOLS` gives each agent only the tools it needs, checked in the gateway check and again in `run_review_tool`. Analysts' tools are scoped to their own statement's ratios and figures; only the risk analyst searches; the writer and the critic have no tools. Review agents answer their own `ReviewAction`; spec 07's tools and action model are unchanged.
- **Per-agent limits** (`AGENT_LIMITS`): analysts 3 → 6 steps, 12,000 tokens, 120 s; risk analyst 4 → 8 steps, 15,000 tokens, 120 s; writer one call per round, 18,000 tokens over all rounds; each limited also by the run's deadline (`AGENT_TIMEOUT_SECONDS`). Whole run: 32 steps, 69,000 tokens.
- **Writer and critic loop**: the writer gives one structured `MemoDraft` per round (spec 07's templates and citations; every finding and risk reaches it only as `untrusted_text`). The critic (`agents/critic.py`, plain Python) runs spec 07's `check_section` on the whole draft, with only pages of this case read in this run; a refused draft goes back with at most 10 problems, at most 3 drafts, then `critic_rounds`. Content rules run only here; the analysts' submit tools check scope and shape.
- **Human in the loop**: the graph ends by producing the draft; the job creates the memo in the transaction that completes the run, and spec 07's memo API handles edits, approval and rejection. LangGraph's `interrupt()` is not used, because a memo can wait days for a person.
- **Trace**: one `agent_tasks` row per agent execution and one `agent_steps` row per step (with `agent` and `execution`), both shown live in the web app's Agents and step tables; log lines `review agent:` per execution and `agent run: ... kind=review stopped_agent=...`.
- **No cloud tracing** (hard rule 1): `invoke_graph` is the only caller of `graph.invoke` and runs it inside `langsmith.tracing_context(enabled=False)`; a subprocess test with the LangSmith variables set to `true` proves nothing is sent.
- **Resume after a crash** *(built, spec 08b)*: a review whose worker dies (killed, out of memory, restart) goes on by itself from its last checkpoint, within about four minutes, **without running again the agents that had finished**. In plain words:
  - **Checkpoints** (LangGraph's `PostgresSaver`, `agents/review_checkpoints.py`): after every superstep LangGraph saves the whole state, and when one analyst of the parallel superstep finishes, its own writes are saved at once ("pending writes"). The graph runs with `durability="sync"`, so each save is finished before it goes on. On resume, `graph.invoke(None, config)` loads the last checkpoint, applies the finished analysts' writes and runs **only the nodes that had not finished**. The thread id is the run id. The state gains one key, `case_id`, written and read only by the job (nodes still take the case from `ReviewNodes`).
  - **The guarded saver** (`GuardedSaver`, a `PostgresSaver` subclass on one dedicated psycopg connection per job, connect timeout 3 s, statement timeout 30 s, the URL's own `connect_timeout` and `options` removed): only the five methods the graph uses work (`put`, `put_writes`, `get_tuple`, `list`, `delete_thread`, plus the pure `get_next_version`); every other public method raises, and a test compares the library's list of methods with ours. Each of the five refuses another run's thread (`WrongThread`); each save first renews the lease (below) in the same transaction. A node's error is saved as its type only (`RuntimeError("ValueError")`), never with its message, and the serializer is strict (only plain types are rebuilt from a stored row).
  - **The lease: one owner at a time.** A running review has a `lease_token` and a `lease_until`. A live job renews the lease with **every write**: the first statement of each write's transaction is `UPDATE agent_runs SET lease_until = now() + 150 s WHERE id = run AND lease_token = token AND status = 'running'`; no row means another job owns the run, so the transaction rolls back with `LeaseLost` and nothing is written. Doing the check and the write in **one transaction** is what makes it safe: the `UPDATE` locks the run row, so a sweep that claims the run at the same moment waits and then sees the renewed lease (race tests: in 20 rounds exactly one of the two wins). `lease` is a required keyword of every review write, so a forgotten one is a `TypeError`, never an unguarded write. The lease (150 s) = one model deadline (60) + one tool call (30) + one save (30) + a margin (30): the longest a healthy job can go without writing.
  - **The review sweep** (`sweep_review_runs`, every minute and at worker start) **claims** each running review whose lease expired, in one `UPDATE … RETURNING` that sets a new token, a long lease (one worker lock, 760 s, so a resume job can wait for a free slot) and **`claims = claims + 1`**, then queues a **resume job** with job id `review-run:<run id>:claim-<n>`. The job gets only the run id and the claim number `n`, never the token (arq logs every job's arguments). The resume job takes the token from the database only when `n` still matches the row's `claims`. If Redis is down, the claim is undone (the lease set back to expired) and the next sweep claims again. The sweep also ends a run that was already resumed twice (`interrupted`), queued or lease-less runs after 2 × the worker lock, a running review whose lease ran out after 3 claims whose resume job never started (`claims - resumes >= 3`, a backstop against endless re-claims when resume jobs are lost; such a run is no longer claimed; changed after the PR 13 review, 2026-12-22: the old backstop counted 4,560 s from the run's start and ended a review left running overnight in the same sweep that had just claimed it), and deletes checkpoints whose run is no longer queued or running.
  - **The claims counter** answers "is this job still the one that should resume the run?" without passing the token around: an older resume job that waited too long finds a newer claim number and returns `not_mine`.
  - **Resume**: the resume job counts the resume **when it really starts** (`resumes = resumes + 1`, at most 2; a claim that never ran counts nothing), ends the interrupted `agent_tasks` rows as `stopped` / `interrupted` (each with its `review agent:` line), reads the saved state and checks that its `case_id` is the run's case (else the run ends `error` and no node runs: hard rule 5), then invokes the graph from the checkpoint. A resumed agent starts again from its first step (as a new execution, `attempt 2` on screen) and its token and step budgets are reduced by what its earlier executions spent. Each job has its own 300 s time limit; the review's arq timeout is 300 + 60 + 30 + 30 + 4 × 30 (checkpoint saves after the deadline) + 30 = 570 s.
  - **Ending**: the run's checkpoints are deleted in the same transaction that ends the run, so "ended" and "no checkpoint" never disagree. A third crash (already resumed twice) ends the run `interrupted`. The API shows `resumes`; the web app adds "(resumed once)" or "(resumed twice)" to the run line.

### 2.7 Guardrails and security
- **Input**: document text is wrapped and labelled as untrusted; detection of injection patterns; file checks *(built)*.
- **Tools**: allow-list per agent; arguments validated; tools are always scoped to the current case.
- **Output**: schema validation; number check against the engine; citation check; PII check; refusal to give a credit decision.
- **Access**: authentication, users own cases, role checks, audit log of every view, upload, run and approval.
- **Red-team suite**: PDFs with hidden instructions, cross-case leakage attempts, PII extraction attempts, jailbreak prompts; run in CI and after every fix.

### 2.8 Evals
- **Golden set**: fictional cases (generated by `samples/make_sample.py`) with known figures, questions, expected answers and expected citations.
- **Retrieval metrics**: Precision@K, Recall@K, MRR, citation accuracy, abstention correctness. *Built (spec 05):* `evals/retrieval.py` with 17 golden questions and 2 no-answer questions; Precision@5, Recall@5 and MRR@5 for all three modes, and a leak check between cases.
- **Answer and memo quality**: **LLM-as-judge** with a written rubric, calibrated against human labels (Nilesh labels a small set); measure agreement; test for position, length and self-preference bias. *Built (spec 09b):*
  - **Judge**: `backend/ai/judge.py` sends a memo's rendered claims, the sources they cite and the engine's Needs-review ids (all memo and source text as escaped `untrusted_text`) through the gateway with the prompt `judge_memo` (rubric in `docs/memo-rubric.md`). The model gives four scores 1–5 and short reasons (no number but `claim N`); Python applies the pass rule. A pairwise prompt `judge_pair` compares two memos of the same case.
  - **Gold set**: `evals/gold/memo_judgements.json`, 36 memos built by Python (`evals/build_gold.py`) from three fictional scenarios with planted defects and their constructed labels; Nilesh's own labels (`evals/label_gold.py`) count only while the item's text hash matches.
  - **Judge suite** (`evals/judge.py`, run in-process by `evals/run.py`, last): verdict accuracy and Cohen's kappa against the constructed labels, agreement per criterion, **position bias** (14 pairs asked in both orders), **length bias** (padded memos never score higher), checks that the bias tests catch a biased mock judge, that a planted `</data>` stays data and that the log lines carry no text. Suite limits: 150 calls, 1,200,000 tokens, 5,400 s. 13 metrics; the mock's 1.0 proves the plumbing only.
  - **On the Mac only** (recorded, never gated): judge-vs-human agreement (at least 30 labels) and **self-preference** (two local models rewrite the good memos' wording and judge each other's; a difference-in-differences index).
- **Agent metrics**: task success, steps used, tool errors, critic rejections, cost and time per run.
- **Regression gate**: CI fails when a score drops below its threshold. Results are stored in `eval_runs` and shown on a page. *Built (spec 09a):*
  - **Metrics**: every suite reports `rows_passed` and `rows_total`, plus its named scores (`evals/metrics.py`): 50 metrics in a full run (63 with the judge suite of spec 09b). Each has a value (4 decimals), a detail ("13 of 17"), a pass mark or none, and a direction (higher or lower is better). A suite records its scores before its asserts, so a failing row still reports them; a score whose row did not run is not recorded.
  - **History in the app database**: `evals/run.py` writes a results file, then records one `eval_runs` row (commit, provider, models, prompt versions, whether the default prompts folder was used, rows, the gate's result) and one `eval_scores` row per metric, in one transaction, in the app database (`DATABASE_URL`, at the Alembic head; checked before the first suite). Not in `finsight_eval`, which every suite rebuilds. `--no-record` skips it. Agents record only into the scratch database `finsight_evalcheck`, never into the `finsight` dev database.
  - **Baseline file**: CI starts with an empty database, so it compares with a committed file, `evals/baseline.json`, written by `evals/gate.py --update-baseline` from a clean full mock run. A change to a baseline value is a line in the pull request's diff.
  - **Gate rules** (`evals/gate.py`, pure, no database): a metric fails when it is missing, below its pass mark, worse than the baseline at all (the mock is deterministic, so the margin is 0), or when its pass mark got weaker or its direction changed. New and better metrics are reported, not failures. Prompt version changes are printed; only scores decide. Exit 0 pass, 1 a score problem, 2 not comparable (another provider or embedding model, an unreadable file). Ollama runs are recorded but never gated.
  - **Baseline changes**: CI compares the pull request's `baseline.json` with `main`'s (`gate.py --check-baseline-change`); a lowered value, a weaker pass mark or a removed metric needs an `accepted_drops` entry.
  - **Proof**: `evals/prove_gate.py` runs the explanations suite with `explain_ratio` v900 (v1 without its "do not invent a number" rule, loaded through `LLM_PROMPTS_FOLDER`) and checks that the gate fails it. CI runs it on every pull request.

### 2.9 Observability and LLMOps
- Structured JSON logs with a trace id per request and per agent run.
- **OpenTelemetry** traces across API, workers, gateway and tools.
- **Prometheus** metrics (latency, errors, tokens, cost, cache hits, failovers, queue depth) and a **Grafana** board, all in local Docker.
- `/health` checks the database, queue and model provider.

### 2.10 Interfaces
- Angular app *(built)*: cases, documents, figures with sources, ratios against limits, the "Ask the documents" panel (spec 06), and the credit memo panel with the agent run, its trace, and memo review and approval (spec 07), plus the multi-agent review with its Agents table (spec 08a). Next: eval dashboard.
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
| Multi-agent orchestration, fan-out/fan-in, supervisor | LangGraph credit review (built, spec 08a) | 8 |
| Agent state, memory, checkpoints | Typed shared state (built, spec 08a); PostgreSQL checkpointer (spec 08b) | 8 |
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
