# 19: Delete a case

- **Status:** Approved (2026-12-30, after one spec check; its 9 findings are applied below)
- **Roadmap item:** item 4 of the missing features review ("Cases: no delete"), asked for by Nilesh on 2026-12-30
- **Branch:** `feat/19-delete-case`

## Goal

An analyst can delete a whole case, with everything that belongs to it. Today only single documents can be deleted, so test cases and mistakes stay in the list for ever.

## User steps

1. At the top of an open case there is a button "Delete case".
2. A window opens: "Delete this case?". It names the company and the loan amount, says what is deleted (documents, figures entered by hand, credit memos, approved ones too), that the record of what was done stays, and that this cannot be undone. "Cancel" has the focus.
3. After "Delete case" the window closes, the message says "Case deleted: Dubai Star Trading LLC.", and the newest remaining case opens. With no case left, the "No cases yet" page shows.
4. While agents work on the case, the window says to wait until they finish, and nothing is deleted.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | **Delete.** `DELETE /cases/{case_id}` answers 204 without a body. The case is gone from the list, and every address under it answers 404. A second delete, or an unknown id, is 404. A request body is refused with 422, and nothing is deleted | API test |
| R2 | **Nothing stays behind.** In one transaction: the case, its documents with file, pages and search pieces, entered figures, agent runs with steps and tasks, memos with their approvals, and the runs' review checkpoints. A test counts the rows of every table in `tables.py` except the audit log and the eval history, and of the three checkpoint tables, so a table added later without cleaning up makes it fail | API test on a case that has a row in every one of them |
| R3 | **Redis too.** After the commit the case's saved answers (spec 11b) and saved analysis (spec 15a) are removed. If Redis is down the delete still succeeds; the entries expire by themselves (after a day by default) and can never be reached, because their case is gone | API test with real Redis, and with Redis down |
| R4 | **Case isolation** (hard rule 5). Another case with the same file, an entered figure, a memo and saved answers keeps all of its rows and its analysis | API test |
| R5 | **Agents at work.** With a queued or running run of either kind the answer is 409 "Agents are working on this case. Wait until they finish, then delete it.", and nothing is deleted | API test per status and kind |
| R6 | **A file being read does not block.** Queued, processing and indexing documents are deleted like the others; the worker's job then finds no document and ends as "gone", as after a document delete. Only while the worker is saving a file is its row locked: the delete then waits up to 8 s and answers 503 "The app is still working on this" | API tests, one with a held lock |
| R7 | **At the same moment.** The delete locks the case row first. An upload, a run, an entered figure or a memo decision that comes in between is either saved first and then deleted with the case, or gets 404, never a 500 or a row without its case. This also holds when the delete runs right after the other request's commit, before it has built its answer. Two deletes at once: one 204, one 404, one event | API tests with two threads |
| R8 | **History.** One event `case_deleted` with the company name as detail, saved in the same transaction. The case's older events stay in the append-only table, as spec 02b planned ("the history outlives the case"); the API does not show them, because the case answers 404. A refused delete writes no event | API test |
| R9 | **Database.** One migration adds the word `case_deleted` to the audit log's check. Down and up keep the history (the old check comes back as NOT VALID). `alembic check` is clean | migration test |
| R10 | **Screen.** The window works by keyboard (Escape and "Cancel" close it, except while deleting), in light and dark, and at 375 px without overflow. The button cannot send two deletes. Nothing of the deleted case stays on the screen, and a question that is still being answered, the history, the graph and the agents' progress are no longer waited for | web tests, browser |
| R11 | **When it fails.** 409 shows the API's own sentence in the window. No clear answer (no connection, any 5xx) says that the case may not have been deleted, with the API's sentence when it sent one (503); trying again is safe. 404 means it is already gone and is treated like a success, with the message "This case was already deleted." After an unclear answer, closing the window loads the list again and opens the newest case, so a case that is gone cannot stay open | web tests |

## Edge cases

- A case on a later page of the list: the list always goes back to the first page, as after creating a case.
- A very large case (200-page files, many search pieces): one transaction within the API's 10 s query limit; past it the answer is 503 and nothing is deleted.
- An approved memo: deleted with the case. The window says so, and the history keeps "memo_approved" with the reviewer's name.
- A question, an explanation or an analysis that is still being worked out: it is not stopped. It can leave a `question_asked` event after `case_deleted`, and a saved answer or analysis in Redis (for a day by default). Nobody can reach either.
- The case's token counter of the day (spec 11b) stays in Redis for two days. It is only a number, under a hash of the case id.
- A worker that is off leaves a run "queued": the delete stays refused until the worker is on again; its sweep then ends the run.

## Shared contract

```
DELETE /cases/{case_id}      no body
204  deleted
404  {"detail": "Case not found"}
409  {"detail": "Agents are working on this case. Wait until they finish, then delete it."}
```

`AUDIT_ACTIONS` gets `case_deleted`. No new table or column. `case_documents` has no cascade on its link to the case; the route deletes the documents itself, so no migration of the link is needed.

Every route answers 404 instead of 500 when the case was deleted meanwhile (for uploads a known gap of spec 02b): "Case not found" when a new row has no case any more, "This was deleted in the meantime." when a row it had just saved is gone. Two handlers in `main.py` do this. Upload and corrections build their answer before the commit.

## Out of scope

Undo or a recycle bin; deleting several cases at once; a screen for the history of deleted cases; deleting through the MCP server (it stays read-only); editing or searching cases.

## Evals

No AI. Expected values:

| Suite | Case | Expected result |
|---|---|---|
| End to end | D1: two cases get the same file; the first is deleted | 204; first case 404 on case, documents, analysis and history; not in the list; second case keeps its document and the same analysis; deleting again 404 |

The story is one more end-to-end row: 18 becomes 19 in `evals/baseline.json`, and nothing else changes there.

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 Backend | `backend/main.py`, `backend/audit.py`, `backend/routes/{cases,documents,corrections,common}.py`, `backend/database/tables.py`, the migration, `backend/tests/test_delete_case.py`, `backend/tests/test_migration_delete_case.py`, `evals/end_to_end.py`, `evals/baseline.json` | nothing | R1 to R9 pass |
| 2 Frontend | `frontend/src/app/cases/delete-case.*`, `app.*`, `api/cases-api.ts`, `history/case-history.*` | the contract | R10 and R11 pass |
| 3 Docs | `README.md`, `docs/`, screenshots | 1 and 2 | they match the app |

## Result

Built on 2026-12-30; the evidence is in the tracker ("Delete a case"). Known gaps are listed there too.
