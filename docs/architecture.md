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
- Tables today: `credit_cases`, `case_documents` (original PDF bytes, plus `status`, `tries` and `error` for background processing), `document_pages` (page text).
- Planned tables: `chunks` (text, page, embedding `vector`, tsvector), `agent_runs`, `agent_steps`, `memos`, `memo_approvals`, `llm_calls`, `eval_runs`, `eval_results`, `users`, `audit_log`.

### 2.2 Ingestion pipeline
1. Upload *(built)*: size, page and type checks and duplicate detection in the request; the page text is read afterwards by a background worker (step 6).
2. **OCR** for pages without text (Tesseract / OCRmyPDF, free) so scanned statements work.
3. **Table extraction** so figures come from table cells, not only lines of text.
4. **Chunking**: split each page into chunks that keep the page number and section heading; overlap is small and measured by eval, not guessed.
5. **Embeddings** with a free local model through Ollama (for example `nomic-embed-text`), stored in pgvector.
6. *(built)* Runs as a **background job** (Redis + arq; the document row holds the status, so no separate `jobs` table). Pages are processed **in parallel** in a process pool (PyMuPDF is not thread-safe, so processes, not threads), and embeddings are sent in batches with bounded concurrency.

### 2.3 Deterministic analysis engine *(built)*
`backend/pdf/figures.py` and `backend/calculations/`: typed figures with source page and year, conflict detection, six ratios (four with limits), "Needs review" flags. Exposed to agents as **tools**, so agents ask for numbers instead of computing them. Coverage is also calculated with the requested loan. Next: configurable limits per lender or industry, label synonyms.

### 2.4 Retrieval (RAG)
- **Hybrid search**: PostgreSQL full-text search (keyword) plus pgvector similarity (meaning), merged with Reciprocal Rank Fusion.
- **Reranking** of the top results with a local cross-encoder.
- **Filters**: always by `case_id` (case isolation), optionally by document, year or statement type.
- **Grounded answers**: the model gets numbered sources and must cite them; a check confirms every citation exists and supports the sentence; otherwise the answer **abstains**.
- **Query rewriting** for vague questions, and routing: questions about a ratio go to the deterministic tool, questions about text go to retrieval.
- Optional extension: a small **knowledge graph** (company → statement → line item → ratio) for multi-hop questions, compared against plain vector RAG.

### 2.5 LLM gateway
One module that every model call goes through:
- **Provider interface**: `mock` (deterministic, used in tests), `ollama` (default real model, free), paid provider only with approval.
- **Structured output**: JSON validated by Pydantic; bounded repair retries.
- **Reliability**: timeouts, retries with backoff, circuit breaker, **failover** to the next provider, queueing of non-urgent calls during an outage.
- **Cost and speed**: token counting, per-case budgets, response **caching** (exact, then semantic), **streaming** to the UI with server-sent events.
- **Prompt registry**: versioned prompt files; the version is logged with every call.

Built so far (spec 03): `backend/ai/gateway.py` with the `mock` and `ollama` providers, versioned prompt files, Pydantic-checked JSON, a number check, one budget of 3 attempts and a 60-second deadline per call, and one log line per attempt. Failover, caching, streaming and budgets per case come in Phase 11.

### 2.6 Agents and multi-agent orchestration
Built with **LangGraph** (open source). Two levels:

**Level 1: single tool-calling agent.** Tools: `get_figures`, `get_ratios`, `search_documents`, `get_page`, `draft_memo_section`. Bounded loop (step limit, timeout, token budget) with repeated action detection, a step budget that grows only with progress, progress monitoring and one recorded reason for every end. Level 2 uses the same safeguards for each agent and for the critic loop.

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
- **Retrieval metrics**: Precision@K, Recall@K, MRR, citation accuracy, abstention correctness.
- **Answer and memo quality**: **LLM-as-judge** with a written rubric, calibrated against human labels (Nilesh labels a small set); measure agreement; test for position, length and self-preference bias.
- **Agent metrics**: task success, steps used, tool errors, critic rejections, cost and time per run.
- **Regression gate**: CI fails when a score drops below its threshold. Results are stored in `eval_runs` and shown on a page.

### 2.9 Observability and LLMOps
- Structured JSON logs with a trace id per request and per agent run.
- **OpenTelemetry** traces across API, workers, gateway and tools.
- **Prometheus** metrics (latency, errors, tokens, cost, cache hits, failovers, queue depth) and a **Grafana** board, all in local Docker.
- `/health` checks the database, queue and model provider.

### 2.10 Interfaces
- Angular app *(built)*: cases, documents, figures with sources, ratios against limits. Next: ask-the-documents chat with streaming and citations, agent run view with trace, memo review and approval, eval dashboard.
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
