# 02: Health check with database, document delete, case list paging

- **Status:** Merged (https://github.com/claudenilesh-ux/FinSight-AI/pull/4)
- **Roadmap item:** Phase 2, "`/health` checks the database; document delete; case list paging". Login and the audit log were skipped by Nilesh on 2026-12-21.
- **Branch:** `feat/02-health-delete-paging`

## Goal

Three small things that finish Phase 2:

1. `/health` tells the truth: it says "error" when the database cannot be reached, so a monitor (and later Docker) knows the app is not really working.
2. An analyst can remove a wrong PDF from a case, for example another company's statement, and the results are worked out again without it.
3. The case list shows 20 cases at a time with "Newer" and "Older" buttons, so it stays fast and readable with hundreds of cases.

## User steps

1. Anyone (or a monitor) calls `GET /health`. With the database reachable: 200 and `"database": "ok"`. Without it: 503 and `"database": "unreachable"`, within about 3 seconds.
2. In a case, the analyst clicks "Delete" next to a document. The row asks "Delete this file? Yes / No" in the page (no browser pop-up). "Yes" removes it; the document list and the results update. "No" changes nothing.
3. The same file can be uploaded again after it was deleted.
4. The case list shows the 20 newest cases. "Older" shows the next 20, "Newer" goes back. A line says which cases are shown, such as "Cases 21 to 40". "Older" is disabled on the last page and "Newer" on the first.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `GET /health` runs `SELECT 1` on the database. If it works: 200 `{"status": "ok", "service": "finsight-ai", "database": "ok"}` | API test, live call |
| R2 | If the database cannot be reached or the query fails: 503 `{"status": "error", "service": "finsight-ai", "database": "unreachable"}`. The error text (which can contain the host or user name) is not in the answer. It is logged on the server at warning level, without the password | API test patching `main.database_is_reachable`; a separate API started with `DATABASE_URL` pointing at the closed port `127.0.0.1:1` answers 503 |
| R3 | `database_is_reachable()` returns `True` when `SELECT 1` works and `False` on any database error, and gives up after about 3 seconds: connections use `connect_timeout=3` | Tests of the real function: with the test database (`True`), with an engine on `127.0.0.1:1` (`False`) and with an engine on `192.0.2.1`, an address that never answers (`False` in under 5 seconds) |
| R4 | `DELETE /cases/{case_id}/documents/{document_id}` deletes the document and all its pages, and answers 204 with no body. The other documents of the case and their pages are untouched | API test reads the tables afterwards |
| R5 | The delete checks in this order: (1) the case exists, else 404 "Case not found"; (2) the document exists and belongs to that case, else 404 "Document not found". Nothing is deleted on a 404 | Three API tests: unknown case, unknown document, another case's document |
| R6 | After a delete, the analysis no longer uses that document: its figures, its document check and its warning are gone. If another document has the same figure, that document becomes the source | API test, eval |
| R7 | After a delete, the same file can be uploaded to that case again (201, not 409) | API test, eval |
| R8 | `GET /cases` takes `offset` (0 to 100,000, default 0) next to `limit` (1 to 100, default 50, as today). It skips `offset` cases in the existing order: newest first, then by id. The answer is still a plain list | API test, eval |
| R9 | Web, delete: each document row has a "Delete" button with an in-page "Yes / No" step. Only one row asks at a time, and the question goes away when another case is opened. While a delete runs, every Delete, Yes and No button and the upload are disabled, and during an upload every Delete button is disabled. After "Yes", the document list and the results reload, and focus moves to the Documents heading. After "No", focus returns to that row's Delete button | Web tests, browser |
| R10 | Web, delete problems: a failed delete shows "Could not delete the file. Please try again." and keeps the row. A 404 (already deleted elsewhere) reloads the list without an error. If the opened document is deleted, its text panel closes. If the analyst opens another case while the delete runs, nothing is shown on the new case | Web tests |
| R11 | Web, paging: the list asks for 21 cases and shows 20. If 21 came back there is an older page. "Older" adds 20 to the offset, "Newer" takes 20 off and never goes below 0. The line reads "Cases {offset + 1} to {offset + shown}". Both buttons are disabled while a page loads. "Try again" after a failed load reloads the same page. An empty first page says "No cases yet" as today; an empty later page says "No more cases" with "Newer" enabled | Web tests, browser |
| R12 | Web: when the open case is not on the shown page, it stays open and no row is marked current. Creating a case goes back to the first page so the new case is visible | Web test |
| R13 | Web: light and dark themes, and 375 px with no page overflow, with the new buttons | Browser, screenshot |

## Edge cases

- **Database not reachable:** `/health` answers 503 within 5 seconds. Other endpoints keep their current behaviour (500). Checked with a closed port or an address that never answers, never by stopping Nilesh's database.
- **Health after the database comes back:** 200 again without restarting the API (`pool_pre_ping` already replaces dead connections).
- **Delete the same document twice:** the second answers 404 "Document not found".
- **Delete with a malformed id:** 422, as other endpoints.
- **Delete the last document of a case:** 204; the analysis shows no figures and no document checks, as for a new case.
- **Delete the document whose figure was used, leaving a second one with the same figure:** upload `dubai-star-trading-2025.pdf`, then `dubai-star-balance-sheet-2025.pdf`, delete the first: the `total_current_assets` source moves to the balance sheet, page 1.
- **`offset` past the end:** an empty list, 200.
- **`offset` negative, over 100,000, or not a number:** 422.
- **Exactly 20 cases:** the web asks for 21, gets 20, so "Older" is disabled.
- **Exactly 21 cases:** page 1 shows 20 with "Older" enabled; page 2 shows 1 ("Cases 21 to 21").
- **Double click on "Older":** the button is disabled while loading, so only one page is skipped.
- **A case is created elsewhere while on page 2:** the pages shift by one, so a case can appear twice or be skipped. Accepted, written down as a known gap (keyset paging would fix it).

## Shared contract

```
GET /health
  200 {"status": "ok", "service": "finsight-ai", "database": "ok"}
  503 {"status": "error", "service": "finsight-ai", "database": "unreachable"}

DELETE /cases/{case_id}/documents/{document_id}
  204 (no body)
  404 {"detail": "Case not found"} | {"detail": "Document not found"}

GET /cases?limit=21&offset=20
  200 [Case, ...]          (same Case fields as today)
  422 when limit or offset is out of range
```

- `database/connection.py`: `create_engine(..., pool_pre_ping=True, connect_args={"connect_timeout": 3})`, and `database_is_reachable(engine_to_check=engine) -> bool`, which runs `SELECT 1` and returns `False` on any `SQLAlchemyError` after logging a warning. `main.py` imports it by name (`from database.connection import database_is_reachable`), so tests patch `main.database_is_reachable`.
- `DocumentRow.pages` gets `cascade="all, delete-orphan"`, so deleting a document also deletes its pages. No table change, so no migration.
- Frontend `api/cases-api.ts`: `list(limit: number, offset: number): Observable<CreditCase[]>` and `deleteDocument(caseId: string, documentId: string): Observable<void>`. Page size 20 is a constant in `app.ts`.

## Out of scope

- Deleting a case. Undo after a delete. Keeping deleted files (soft delete).
- Page numbers, a total count, or keyset paging.
- Health checks for the queue and model provider (they do not exist yet).
- Login and the audit log (skipped).

## Known gaps (to copy into the tracker)

- Offset paging can show a case twice or skip one when cases are added while paging.
- A delete cannot be undone and is not logged anywhere, because there is no audit log.

## Evals

Expected results worked out by hand from the samples (`samples/make_sample.py`) and the existing story `story_documents_of_two_companies_are_not_mixed`. All are stories in `evals/end_to_end.py`, because the JSON suites always create a case and upload files. Stories share one eval database, so paging is compared with the full list, not with fixed positions.

| Suite | Case | Expected result |
|---|---|---|
| End to end | Al Noor case: upload `1-balance-sheet.pdf` and `dubai-star-cash-flow-2025.pdf` (mismatch). Delete the cash flow | Before: 1 warning, current ratio 1.10 (880,000 / 800,000). After: 0 warnings, 1 document check, current ratio still 1.10 |
| End to end | Then delete the balance sheet too | Current ratio has no value; no documents listed; deleting it again gives 404 |
| End to end | Upload `1-balance-sheet.pdf` again after deleting it | 201, current ratio 1.10 again |
| End to end | Dubai Star case: upload the trading statement, then the balance sheet, delete the trading statement | `total_current_assets` now comes from the balance sheet, page 1 |
| End to end | A document of case A deleted through case B's address | 404, and case A still has the document |
| End to end | Create 3 cases A, B, C in this order. Get the full list with `limit=100` | C, B, A are next to each other in that order; `limit=2&offset=N` equals the full list's slice from N for N = position of C and C + 2; `offset=100000` is empty |
| End to end | `GET /cases?offset=-1` and `offset=100001` | 422 both |
| End to end | `GET /health` | 200, `database` is `ok` |

## Tasks

Each file belongs to one task only.

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 | `backend/main.py`, `backend/database/connection.py`, `backend/database/tables.py`, `backend/routes/cases.py`, `backend/routes/documents.py`, `backend/tests/test_main.py`, `backend/tests/test_documents.py`, new `backend/tests/test_health.py` | nothing | R1 to R8 pass; all old tests pass |
| 2 | `frontend/src/app/**` | nothing (builds from the contract) | R9 to R13, `npm test` and the build pass |

The orchestrator writes the evals (`evals/end_to_end.py`) before the workers start, and updates the README, tracker and screenshots at the end.

## Result

- **Pull request:** https://github.com/claudenilesh-ux/FinSight-AI/pull/4
- **Tests:** 160 API tests, 46 web tests, evals 30 of 30 (5 new end-to-end stories, written first and seen failing).
- **Judge:** PASS, 13 of 13 requirements.
- **Review:** `/code-review` found 3 problems. Two were real and fixed: the health check could wait on a pooled connection (it now has its own engine with no pool and a 3-second statement limit), and a retry after a failed delete kept the old error. The third (two deletes at once give a 500) was shown wrong by a test: when two deletes race, the losing one answers 204 (a delete after the first one has finished answers 404). It was logged by mistake in round 3; it should have been left out. CodeRabbit gave no findings on the first commit and was rate limited on the later ones.
- **Quick path:** Nilesh chose the quick path for small features during this feature. It is written into `docs/workflow.md`.
- **Known gaps:** see the tracker. The real 3-second hang could not be reproduced in the build container.

| Round | Step | Details | Answer |
|---|---|---|---|
| 1 | verifier | Open: chosen-during-delete; Fixed: none; New: chosen-during-delete; Returned: none | CONTINUE (3 rounds left) |
| - | verifier | Open: none; Fixed: chosen-during-delete; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (judge is clean) |
| 2 | review | Open: health-pool-hang, delete-retry-error; Fixed: none; New: health-pool-hang, delete-retry-error; Returned: none | CONTINUE (3 rounds left) |
| 3 | review | Open: delete-race-500; Fixed: health-pool-hang, delete-retry-error; New: delete-race-500; Returned: none | CONTINUE (3 rounds left) |
| - | review | Open: none; Fixed: delete-race-500; New: none; Returned: none | STOP: DONE |
