# 02b: Audit log of a case

- **Status:** Approved (verifier passed the second version, 2026-12-24; auto-approval rule)
- **Roadmap item:** Phase 2, "Audit log for views, uploads, runs and approvals" (login and roles stay out: Nilesh chose to skip them, 2026-12-21)
- **Branch:** `feat/02b-audit-log`

## Goal

Every action that changes a case, starts AI work on it, or asks the AI about it is written to an append-only log. The analyst can read a case's history in a "History" tab. A credit file must show what was done and when; without login the actor is the fixed word `analyst` (a memo decision also keeps the reviewer name the person typed), and the log proves what happened, in what order, and that nothing was changed afterwards.

## User steps

1. Create a case, upload two files, delete one, ask a question, start a memo run, edit and approve the memo.
2. Open the case's "History" tab: one line per action, newest first, for example "Memo approved by Sara · 24 Dec 2026, 10:42", "Document deleted: dubai-star-notes-2025.pdf".

## Decisions

- **Same transaction**, except the ask (which changes nothing, R9). An event is added to the action's own session and committed with it, so an action that is refused writes no event, and an action that is saved always has one.
- **Append-only in the database.** A trigger refuses `UPDATE` and `DELETE` on `audit_events`, so even code with a bug cannot rewrite history. `TRUNCATE` still works (row triggers do not fire on it); only the test database uses it.
- **The history outlives the case.** `case_id` is a plain indexed uuid, **not** a foreign key: some tests (and the review jobs) delete a case, and a cascade would hit the trigger.
- **Order by a sequence, not a uuid.** Each row has a `bigint` identity `seq`; the list is ordered by `seq` descending, and `happened_at` is `clock_timestamp()` (the moment of the insert, not the transaction's start).
- **No document or question text in the log.** An event keeps ids, the fixed action word, the actor, a time, and a short `detail`: a file name (already shown everywhere), a ratio name with its outcome, an ask's outcome, or a memo reviewer's name. Never a question, a memo text or a comment (hard rule 4 and the logging rule).
- **No AI.** The log is plain code.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | Table `audit_events`: `id` uuid pk (set in Python), `seq` bigint `GENERATED ALWAYS AS IDENTITY` unique, `case_id` uuid not null (no FK), `happened_at` timestamptz not null default `clock_timestamp()`, `actor` text not null (check `actor = 'analyst'`), `action` text not null (check against R2's list), `subject_id` uuid null, `detail` text null (check `char_length(detail) <= 255`). Index on `(case_id, seq)`. Alembic migration; `alembic check` passes on `finsight_test`. `backend/tests/conftest.py` empties it with `TRUNCATE audit_events`, guarded by `to_regclass` like `empty_eval_tables`. | migration test |
| R2 | `backend/audit.py`: `record_event(session, case_id, action, subject_id=None, detail=None)` adds one row to the session (no commit). The fixed actions and where each is recorded: `case_created` (POST /cases; subject = case id); `document_uploaded` (POST documents; subject = document id; detail = `document.filename`, already at most 255 characters); `document_deleted` (DELETE document; same subject and detail); `explanation_asked` (POST explanation, every 200 answer, also `unavailable` and `withheld` on purpose; detail = `<ratio name>: <status>`, e.g. `current_ratio: ok`; the route gains a `session.commit()`); `question_asked` (POST ask, R9; detail = the final status word, e.g. `answered`); `memo_run_started` and `review_run_started` (POST agent run / review run; subject = run id; recorded inside `insert_run`, which takes the action word, before its commit and inside its `IntegrityError` try); `memo_edited` (PUT memo; subject = memo id); `memo_approved` and `memo_rejected` (subject = memo id; detail = the reviewer name as saved in `memo_approvals.reviewer`, cut to 255). | one API test per action. Each route that adds an event in an `except IntegrityError` block tells its own refusal (a duplicate, an active run) apart from any other integrity error by `diag.constraint_name`, like `is_one_active_run_error`, so a refused audit row is never shown as a 409 duplicate. The explanation route records the event on each of its five 200 return paths. |
| R3 | A row's id exists before its event: the routes set `id=uuid4()` when they build the case, document or run row (or `session.flush()` inside the existing `IntegrityError` try). A refused action writes no event: 404 missing case or document, 409 duplicate upload, 409 active run, 409 memo version or stale hash, 413 too large, 422 bad input or bad PDF, 503 PDF library. One exception, on purpose: a run whose job could not be queued (503 `queue_unavailable`) keeps its `memo_run_started` / `review_run_started` event, because the run row exists and is listed as stopped. | API tests: a duplicate upload, a stale approve, a missing case, an active run (409), a queue-down run (503 keeps one event) |
| R4 | A named function `audit_events_refuse_change()` (plpgsql) raises "audit events cannot be changed or deleted"; trigger `audit_events_append_only` BEFORE UPDATE OR DELETE FOR EACH ROW calls it. The upgrade creates the function, then the trigger. The downgrade drops the trigger, the function, then the table. | migration test: UPDATE and DELETE raise; INSERT works; downgrade to the revision before this one (by id) removes the function (`pg_proc`), upgrade again works |
| R5 | `GET /cases/{case_id}/audit-events?limit=50&offset=0` returns `AuditEvent` items ordered by `seq` descending; `limit` 1 to 100 (default 50), `offset` 0 to 100,000 (422 outside); 404 for an unknown case; another case's events never appear; a request body is refused (`reject_body`). | API tests, including two cases |
| R6 | `AuditEvent` (Pydantic, unknown fields forbidden): `id`, `seq`, `happened_at`, `actor`, `action`, `subject_id` (uuid or null), `detail` (string or null). | API test |
| R7 | A 300-character file name is saved cut to 255 (as today) and the event's `detail` equals the saved `filename`. | API test |
| R8 | Web: a fourth tab "History" (new `frontend/src/app/history/`, loaded with the same `@defer … @error` pattern as the other panels) lists the events with a fixed label per action: "Case created", "Document uploaded: <name>", "Document deleted: <name>", "Ratio explained: <ratio display name> (<status>)" (the display names from `titleOf` in `results/ratio-text.ts`), "Question asked (<status>)", "Memo run started", "Team review started", "Memo edited", "Memo approved by <reviewer>", "Memo rejected by <reviewer>", and the local date and time. "Show older" loads the next 50 and skips ids already shown. Empty: "Nothing has happened in this case yet."; failed load: "The history could not be loaded." The list reloads when the tab is opened and when the selected case changes; a late answer for another case is ignored. Only `api/cases-api.ts` calls the API. Light and dark themes; no overflow at 375 px. | web tests (one per label, empty, error, show older without duplicates, case A→B switch with a slow A answer shows only B); browser check |
| R9 | The ask: the event is written in its own short session just before the final `answer` event is yielded. If that write fails, the stream sends the `error` event instead of the answer, so no answer is shown without a record. A stream that ends with an `error` event, and an answer with reason `case_not_found`, write no event. | API tests (answered, abstained, a failing write gives the error event, case_not_found writes nothing) |

## Edge cases

- Two quick uploads of the same file: the second is refused (409), one event.
- Delete of a document that is still processing: one `document_deleted` event.
- A memo edit that fails the checks (422): no event.
- A case deleted (only tests and the review jobs do this): its events stay; the API's 404 for the case hides them.
- Another case's id in the URL: 404 as today, and no event.
- A file name with a NUL or a lone surrogate: refused at upload as today, so never logged.
- A client that disconnects during the ask's model call: the server's generator may still finish its step and record `question_asked`. Recorded as a known gap.

## Shared contract

- `GET /cases/{case_id}/audit-events?limit&offset` → `AuditEvent[]`.
- `AuditEvent`: `{ id: uuid, seq: int, happened_at: datetime, actor: "analyst", action: string, subject_id: uuid | null, detail: string | null }`.
- Actions: `case_created`, `document_uploaded`, `document_deleted`, `explanation_asked`, `question_asked`, `memo_run_started`, `review_run_started`, `memo_edited`, `memo_approved`, `memo_rejected`.
- Table `audit_events` (R1) with the append-only trigger and its function (R4).

## Out of scope

Users, login and roles; recording views (GET requests) and `POST /cases/{id}/search` (a read), although the roadmap item names views: a known gap; background job events (a document becoming ready, an agent stopping), which the job tables already keep; exporting the log; a hash chain.

## Evals

| Suite | Case | Expected result |
|---|---|---|
| End to end | A1: create a case, upload `dubai-star-trading-2025.pdf` and `dubai-star-notes-2025.pdf`, `wait_for_documents`, delete the notes, ask "Which bank provides the working capital facility?" and read the stream to its last event, explain `current_ratio` | events, newest first: `explanation_asked` (detail `current_ratio: ok`), `question_asked` (detail = the final status of the stream's answer), `document_deleted` (detail `dubai-star-notes-2025.pdf`), `document_uploaded` ×2, `case_created`; every `actor` is `analyst`; `seq` strictly decreasing |
| End to end | A2: a second case | its history has only its own `case_created` |
| End to end | A3: upload the same file twice | the second answers 409; one `document_uploaded` |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/end_to_end.py` (A1, A2, A3) | spec | evals fail |
| 1 | migration, `backend/database/tables.py`, `backend/audit.py`, `backend/validations/audit.py`, `backend/routes/audit.py`, `backend/main.py`, the routes of R2 (`routes/cases.py`, `documents.py`, `explanations.py`, `ask.py`, `agent_runs.py`, `review_runs.py`, `memos.py`, and `rag/ask.py`), `backend/tests/conftest.py`, `backend/tests/test_audit.py` | 0 | API tests pass; `alembic check` |
| 2 | `frontend/src/app/api/cases-api.ts`, `frontend/src/app/history/` (component, template, styles, spec), `frontend/src/app/app.ts`, `app.html`, `app.css`, `app.spec.ts` | 1 (contract) | web tests pass |
| 3 | README, roadmap, architecture, tracker, screenshot of the History tab, `evals/baseline.json` | 1, 2 | gate passes |

## Spec checks

- Check 1 (2026-12-24): FAIL, 3 serious (FK vs case deletes in tests, ask event order, trigger function left after downgrade), 5 medium, 7 small. All fixed in version 2.
- Check 2 (2026-12-24): PASS; notes N8 to N10 applied.
