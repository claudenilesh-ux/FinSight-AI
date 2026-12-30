# FinSight AI roadmap: next scope

Each phase lists its goal, what to build, the AI engineering concepts it teaches, and how we know it is done. Work through phases in order, one item at a time. Record progress only in `docs/finsight-ai-progress.md`. Rules are in `CLAUDE.md`; design is in `docs/architecture.md`.

Free by default: mock provider, then Ollama local models. Anything paid or in the cloud needs Nilesh's approval first.

## Phase 1: Foundations (done)
FastAPI, Pydantic, PostgreSQL with Alembic, PDF upload with page text, deterministic figures and ratios with sources and limits, Angular app, 64 API and 17 web tests. See the tracker.

## Phase 2: Finish the foundations
- Include the requested loan in debt service coverage.
- Authentication (local users, hashed passwords, JWT), case ownership, role checks (analyst, reviewer).
- Audit log for views, uploads, runs and approvals. **Done without login** (spec 02b): every action that changes a case, starts AI work or asks the AI is recorded, append-only, with the actor `analyst`; views are not recorded.
- `/health` checks the database; document delete; case list paging.
- **Concepts:** API security, data ownership, auditability.
- **Done when:** a user cannot see another user's case (test), every action is in the audit log.

## Phase 3: Read more kinds of documents
- OCR for scanned pages (Tesseract or OCRmyPDF). **Done (spec 03a):** Tesseract inside PyMuPDF; the scanned Dubai Star sample gives the text file's ratios.
- Table extraction. Label synonyms and real statement layouts: done in spec 16. Correcting or filling in a figure by hand: done in spec 17.
- Limits configurable per lender or industry, stored in the database.
- **Concepts:** document AI, multimodal input, data quality.
- **Done when:** a scanned sample gives the same ratios as the text sample.

## Phase 4: LLM gateway and first AI feature
- `backend/ai/gateway.py` with `mock` and `ollama` providers, timeouts, retries, structured output with Pydantic, call logging (tokens, latency, prompt version).
- Prompt registry in `backend/ai/prompts/`.
- First feature: plain-language explanation of each ratio. Numbers are filled in from the engine; a **number check** rejects any figure the model invents.
- **Concepts:** prompt engineering, structured output, provider abstraction, local models, hallucination control.
- **Done when:** tests pass with the mock provider; with Ollama, the number check passes on both sample companies.

## Phase 5: Background jobs and parallel processing
- Redis and an `arq` worker in `compose.yaml`; upload returns at once and processing runs as a job with status shown in the UI.
- Pages processed in parallel in a process pool; embeddings in batches with bounded concurrency; job timeouts and retries.
- **Concepts:** async I/O, concurrency vs parallelism, queues, idempotent jobs, back-pressure.
- **Done when:** a 50-page upload finishes faster than one-by-one (measured), and a worker restart does not lose a job.

## Phase 6: RAG with citations
- Chunking with page and section, local embeddings, pgvector, PostgreSQL full-text search, hybrid merge (RRF), local reranker.
- `POST /cases/{id}/ask`: answers with numbered citations or abstains; streamed to the UI (SSE); ratio questions routed to the engine.
- Golden question set and retrieval evals: Precision@K, Recall@K, MRR, citation accuracy, abstention.
- **Concepts:** embeddings, vector search, hybrid search, reranking, grounding, query routing, streaming, retrieval evals.
- **Done when:** eval scores recorded; hybrid beats vector-only on the golden set (or the reason is written down); a question with no answer abstains.

## Phase 7: Tool-calling agent and memo
- One agent with tools `get_figures`, `get_ratios`, `search_documents`, `get_page`, `draft_memo_section`.
- Step limit, timeout, token budget; trace of every step stored and shown.
- Loop safeguards, as in the development workflow (`docs/workflow.md`): repeated tool calls are detected, the step budget grows only with progress, progress is measured after every step, and every run ends with one recorded reason.
- Draft credit memo; human approves, edits or rejects; only approved memos are saved as final.
- **Concepts:** function calling, tool schemas, agent loops, bounded autonomy, human in the loop.
- **Done when:** memo numbers all match the engine, every sentence is cited, the agent stops within its limits on every sample, and a test agent that repeats itself is stopped with the right reason.

## Phase 8: Multi-agent orchestration
- LangGraph graph: supervisor, three statement analysts **in parallel**, risk analyst, writer, critic loop, human approval.
- Shared typed state; PostgreSQL checkpointer so runs resume after a restart.
- Agent run page: graph progress, per-agent trace, tokens, time.
- Compare single agent vs multi-agent on quality, time and cost; write the result down.
- **Concepts:** supervisor pattern, fan-out/fan-in, shared state, checkpoints, critic/reflection loop, least-privilege tools.
- **Done when:** the three analysts run concurrently (trace timestamps prove it), a killed run resumes, and the critic catches a planted wrong number.

## Phase 9: Evals and LLM-as-judge
- Rubric for memo quality; judge prompt; Nilesh labels a small gold set (30–50 items).
- Judge vs human agreement; tests for position, length and self-preference bias.
- Eval runner stored in `eval_runs`; GitHub Actions gate fails when scores drop.
- **Concepts:** offline evals, calibration, regression testing for AI.
- **Done when:** agreement measured and recorded; CI blocks a deliberately worse prompt.

## Phase 10: Guardrails and red-teaming (partly done)
**Status:** spec 10a built the attack suite (46 attacks with severity scores, run in CI against a mock model that obeys every attack) and the first output guards (decision words, personal identifiers, multiples, spelled numbers, explanation guard): every critical and high attack is stopped, 3 of 7 medium ones (four known gaps). Spec 10b built the input labelling: hidden text (white, tiny, invisible, transparent, covered or off the page) is removed when a PDF is read and the document is marked "Needs review"; the review agents' submit tools run the output guards; the agent trace no longer stores a refused draft's text. **Still open:** the four medium known gaps of 10a (RT-11, RT-12 planted figures and bare ratios, RT-13 instructions in other words, RT-20 identifiers written with words), text hidden in ways the rules do not see (clipping, behind an image, a colour that matches a coloured box), and the stronger structured-claim design for ask answers, so decision words stop being a word list. See the tracker.
- PDFs with hidden instructions, cross-case leakage attempts, PII extraction, jailbreaks.
- Input labelling, tool allow-lists, output checks (schema, numbers, citations, PII, no credit decision).
- Attack suite with severity scores, run in CI and after every fix.
- **Concepts:** prompt injection, data exfiltration, defence in depth, AI security testing.
- **Done when:** every attack in the suite is blocked or flagged, with results recorded.

## Phase 11: LLMOps (started)
**Status:** spec 11a built failover between a main and a backup model (mock or a second Ollama model) with a circuit breaker per model: stopping Ollama no longer gives the analyst an error. Spec 11b built an exact answer cache per case and a daily token budget per case. Spec 11c built Prometheus metrics for the API, the model calls, the cache and the jobs, and a Grafana board that shows failovers and breaker opens. Spec 11d built OpenTelemetry traces (requests, model calls and attempts, embeddings, jobs, agent steps and review nodes) shown in Jaeger. Spec 11e added Gemini as a provider. **Still open:** passing a trace from a request to its job, a semantic cache and queueing during an outage (not planned now).
- Circuit breaker and failover between providers (mock and Ollama models; a paid one only with approval).
- Exact and semantic caching; per-case token budgets; queue non-urgent calls during an outage.
- OpenTelemetry tracing; Prometheus metrics; Grafana board for latency, errors, tokens, cost, cache hits, failovers.
- **Concepts:** reliability engineering for LLMs, cost control, observability.
- **Done when:** stopping one provider fails over with no user error, and the board shows it.

## Phase 12: MCP server and delivery
- MCP server exposing read-only case tools (list cases, get ratios, search documents).
- Dockerfiles for API, worker and web; one compose file for all; GitHub Actions for tests, evals and red-team; deployment notes.
- **Concepts:** Model Context Protocol, containerisation, CI/CD.
- **Done when:** `docker compose --profile app up` runs the whole app from a clean clone and CI is green (a profile, so the plain `docker compose up` of the local setup stays as it was; spec 12b).

**Status:** spec 12a built the read-only MCP server (`python -m mcp_server`, stdio, three tools: `list_cases`, `get_ratios`, `search_documents`), a thin client of the API, with document text only in `untrusted_` fields. Spec 12b added the Dockerfiles, the `app` profile in `compose.yaml` (its own database `finsight_app`), `docs/deployment.md` and a CI job that starts the whole app and runs `deploy/smoke.py`. Spec 12c added `deploy/perf.py` (read, search and upload under load, with budgets checked in CI) and `docs/performance.md` with the measured numbers. Phase 12 is complete. Spec 14a then added API rate limits per visitor, a first step before going online.

## Phase 13: Optional extensions
- Knowledge-graph RAG (company → statement → line item → ratio), benchmarked against plain RAG.
- Comparison with a paid model (only with approval): quality vs cost vs speed.
- Fine-tuning / distillation: separate side project, not part of FinSight.
