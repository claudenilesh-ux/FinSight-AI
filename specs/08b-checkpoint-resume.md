# 08b: Resume a multi-agent review after a crash

- **Status:** Draft (2026-12-22), short on purpose. Split from the draft spec 08 after verifier round 1. It is written in full detail, verified and built **after spec 08a is merged**; until then it records what moved out of 08a and the verifier findings that belong here.
- **Roadmap item:** Phase 8, "Multi-agent orchestration": "a PostgreSQL checkpointer so a run resumes after a restart". Architecture §2.6, Level 2.
- **Branch:** `feat/08b-checkpoint-resume`
- **Builds on:** spec 08a (the graph, `agent_tasks`, `ReviewNodes`, `invoke_graph`, the review job).
- **Size:** L (a new library, new tables, a lease, a sweep, a subprocess test), full path with a separate judge.

## Goal

A review whose worker dies goes on from its last checkpoint within about two minutes, without repeating the analysts that had finished. In spec 08a it ends `interrupted` after about 25 minutes and its work is lost.

## Moved here from the draft spec 08 (verifier round 1, "split")

These parts of the draft spec 08 are requirements of 08b. The draft's text (kept unchanged in the project files as `specs/08-multi-agent-review.md`) is the starting point; each must be re-checked against 08a as merged.

| Draft id | What | Notes for 08b |
|---|---|---|
| Decisions "Checkpoints" | `PostgresSaver` on **one dedicated psycopg connection per review job** (`autocommit=True`, `prepare_threshold=0`, `row_factory=dict_row`, `connect_timeout=3`; URL = `DATABASE_URL` without `+psycopg`), `thread_id` = run id, `durability="sync"`; the checkpointer never calls `setup()`; checkpoints deleted when the run ends. | `invoke_graph` (08a) gains the checkpointer config and still wraps every invoke in `tracing_context(enabled=False)`. |
| Decisions "Resume" | Review runs get a **lease** (`lease_token`, `lease_until`, renewed at every step and node start and end); a review sweep claims a run whose lease expired and queues `run_review(run_id, lease_token)` with job id `review-run:<run id>:<token>`; the resume is counted when the job really starts, at most `MOST_RESUMES` = 2; resume with `graph.invoke(None, config)`; `max_tries=1`. | `REVIEW_LEASE_SECONDS` = `LLM_DEADLINE_SECONDS` + `AGENT_TOOL_SECONDS` + `DATABASE_WORK_SECONDS` (120 s at the defaults). Spec 07's sweep then handles only `kind 'single'` runs (08a's R14 changes back to single only). |
| R12 (part) | `agent_runs` gains `lease_token` uuid NULL, `lease_until` timestamptz NULL, `resumes` int NOT NULL default 0 (≥ 0). **Checkpoint tables** `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` created by our Alembic migration from the frozen SQL of `langgraph.checkpoint.postgres.base.MIGRATIONS` at the pinned version (`CREATE INDEX CONCURRENTLY` written as `CREATE INDEX IF NOT EXISTS`), with `checkpoint_migrations` rows `v = 0 … len(MIGRATIONS) - 1`; `migrations/env.py` gains an `include_object` that skips them (`CHECKPOINT_TABLES`). | Tests as in the draft: frozen SQL equals the library's apart from `CONCURRENTLY`; `PostgresSaver(connection).setup()` adds no row; `alembic check` clean. |
| R13 (5), (6) | The resume step (`UPDATE ... SET resumes = resumes + 1 WHERE id AND lease_token AND resumes < 2`; mark `running` tasks `interrupted`; log `review resumed:`; `invoke(None, config)` when a checkpoint exists, else the initial state) and the **heartbeat** (`renew_lease`; `LeaseLost` makes the job return `"lease_lost"` without changing the run). | Must include S3 and S4 below. |
| R14 (a), (c) | (a) The review sweep claims expired leases in one `UPDATE ... RETURNING` and enqueues; a failed enqueue is logged and claimed again after the lease. (c) Checkpoint rows whose `thread_id` is not a `queued` or `running` review run are deleted. | |
| R15 | Resume without repeating finished agents: a run killed while the cash flow analyst works goes on with one execution each for the two finished analysts, execution 2 for the cash flow analyst, `resumes` 1 and the same memo. A run killed after the graph ended but before the run row was ended ends on resume with no node run again. | The **real-process** test (`subprocess`, mock mode `slow_cash_flow`, SIGKILL when the database shows the two analysts `completed` and the cash flow analyst with a step; setup check, never a skip). |
| R17 (part) | Mock mode `slow_cash_flow` (the cash flow analyst waits 3 s before each answer): `MOCK_MODES` 17 → 18. | |
| R19 (part) | `review resumed: run_id=… trace_id=… resume=…` line; the `agent run:` line gains `resumes=…`. | |
| R20 (b), (d), (f), R21 (part) | A run's graph reads only its own checkpoints; no checkpoint row of case B's thread contains "Gulf Crescent" or "Star Logistics" while it runs; checkpoints of ended runs and deleted cases are removed; no checkpoint blob holds a page line that is not in a claim. | |
| R22 (part) | The run line adds ` (resumed once)` / ` (resumed twice)`; `AgentRun` gains `resumes`. | |
| Evals | The resume row (`slow_cash_flow`, kill, a `normal` worker; within 240 s `completed`, `resumes` 1, no `model call:` line of the second worker for the finished analysts, no checkpoint row afterwards); the eval workers of that row get `LLM_DEADLINE_SECONDS=10` (lease 70 s). | |
| New library | `langgraph-checkpoint-postgres==3.2.1`. A dry run on top of 08a's pins (2026-12-22) adds exactly **`langgraph-checkpoint-postgres` 3.2.1 and `psycopg-pool` 3.3.4**; psycopg stays 3.3.10; no `meteorjson`. 08a's `test_requirements.py` assertion "checkpoint-postgres is not installed" is then replaced by its pinned version. | |

## Verifier round 1 findings that belong here

Each becomes a requirement with a test, or a known gap, when 08b is written in detail.

| Finding | Requirement or known gap |
|---|---|
| **S3** Case check on resume | Before `graph.invoke(None, config)`, the job reads the saved state with `graph.get_state(config)` and compares its `case_id` (08b adds `case_id` to the saved state only for this check; nodes keep taking the case from `ReviewNodes`) with the run row's. A different or missing case id → the run ends `error`, the thread's checkpoints are deleted, no node and no tool runs. Test: a checkpoint written for another case's id → `error`, 0 provider calls, 0 tool calls. |
| **S4** One owner at a time | The lease check and the step insert happen **in one transaction** (`UPDATE agent_runs SET lease_until = … WHERE id AND lease_token AND status = 'running'` and the `agent_steps` insert commit together; no row updated → rollback and `LeaseLost`). The checkpointer is a small **`PostgresSaver` subclass** that checks the token in the same way before `put` and `put_writes`, so a stalled old job can write neither a step nor a checkpoint after another job claimed the run. Tests: a token changed by the test between two steps → no later step and no later checkpoint row of the old job. |
| **S5** Tokens per step on `agent_tasks` | 08a already increases each task row's `steps_used`, `tokens_in` and `tokens_out` with every step (08a R18). 08b must count an interrupted execution's tokens from those rows against the agent's budget on resume, and state the over-count (a resumed analyst repeats its steps). |
| **M1** | A finished analyst can run again after a kill: if the worker dies between the `end_task(completed)` commit and the checkpoint write, the analyst runs again as execution 2. Known gap; the kill test waits until the cash flow analyst has at least one step, which avoids it. |
| **M2** | The run's 32-step limit is not enforced across resumes, so `steps_used` can pass `step_budget`. State it, or count steps from `agent_steps` on resume. |
| **M3** | Count the writer's limit in drafts (rounds), not executions, so an interrupted execution does not use up a round. |
| **M4** | A resume job waiting behind 4 busy worker slots (reading jobs up to 570 s) outlives a 120 s lease; the sweep then claims the run again every 2 minutes and older queued jobs end `not_mine`. Give a claimed lease the worker-lock length, or record it. |
| **M7** | `conftest.py`'s TRUNCATE does not clear the checkpoint tables (no foreign key), so resume and isolation tests see other tests' rows. Assign `conftest.py` to a task, or filter checkpoints by thread id. |

## Known gaps carried from the draft (to re-check)

- A resumed analyst starts again from its first step: LangGraph checkpoints after each node, not inside one, so the interrupted execution's steps are repeated and their tokens counted twice against that agent's budget.
- Each review job keeps one dedicated database connection open for the checkpointer, also while models work (not from the app's pool).
- While Redis is down, a review whose worker died stays `running` until a sweep can queue its resume.
- The lease assumes a heartbeat at least every `LLM_DEADLINE_SECONDS` + 60 s; a tool query stuck longer lets a second job claim the run (S4 makes the first job unable to write afterwards).

## Out of scope

Everything 08a lists as out of scope except checkpoints and resume; LangGraph's `interrupt()`, time travel and keeping checkpoints after a run ends.

## Result

Filled in at the end.
