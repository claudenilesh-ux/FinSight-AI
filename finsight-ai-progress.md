# FinSight AI progress tracker

Status values: **Verified** (checked by running it), **Implemented** (code written, not checked), **Learner-reported**, **Planned**.

**Working mode:** from 2026-12-21, Claude writes the code at Nilesh's request and explains it. "Verified" means the software works. It does not mean Nilesh has practised or been assessed on the topic.

## Current checkpoint

- **Position:** PDF upload and page text complete (first part of Phase 2)
- **Next step:** turn the page text into typed financial figures, each with its source page, then calculate ratios
- **Still open from Phase 1:** authentication and data ownership design
- **Still open for learning:** code walkthrough and interview questions, set 1

## Day 1

| Item | Status | Evidence (2026-12-21) |
|---|---|---|
| Virtual environment | Verified | `.venv` runs Python 3.13.13 |
| FastAPI and Uvicorn | Verified | App runs on port 8000, `GET /docs` returned 200 |
| `GET /health` | Verified | Live server returned 200 with `status` and `service` |
| Wrong method and unknown path | Verified | `POST /health` returned 405, `GET /unknown` returned 404 |
| Pydantic case models | Verified | Tests reject blank name, zero, negative or over-precise amount, unknown currency, client-set status, missing fields |
| `POST /cases` | Verified | Live server returned 201; a negative amount returned 422 |
| `GET /cases/{case_id}` | Verified | Live server returned 200 for the created case; tests cover 404 and a malformed id (422) |
| Pytest API tests | Verified | 11 passed |
| Code walkthrough with Nilesh | Planned | |
| Interview questions, set 1 | Planned | |

## PostgreSQL storage

| Item | Status | Evidence (2026-12-21) |
|---|---|---|
| Separate database container | Verified | `finsight-db-1` healthy on 127.0.0.1:5433 |
| First migration | Verified | `alembic upgrade head` applied; `alembic check` found no differences from the model |
| Case endpoints use PostgreSQL | Verified | Live server created a case, and the row is in `credit_cases` |
| Cases survive restarts | Verified | Same case returned after a database restart and from a newly started app process |
| Database rejects bad data itself | Verified | A test writes a negative amount directly and the check constraint refuses it |
| Tests on a separate database | Verified | 12 passed against `finsight_test` |

## Case list and Angular screen

| Item | Status | Evidence (2026-12-21) |
|---|---|---|
| `GET /cases` | Verified | Newest first, `limit` from 1 to 100; 15 API tests passed |
| Angular app builds | Verified | Production build succeeded; 8 web tests passed |
| Create a case in the browser | Verified | `POST /api/cases` returned 201 and the new case appeared in the list |
| Invalid amount in the browser | Verified | `-5` showed an error and sent no request |
| Phone-width layout | Verified | No page overflow at 375 px; the table scrolls sideways |
| Message when saving fails | Verified | Web test with a simulated 500; not tried against a stopped API |

## PDF upload

| Item | Status | Evidence (2026-12-21) |
|---|---|---|
| Upload and page-by-page text | Verified | Uploaded the sample in the browser; all 3 pages showed the right figures |
| Empty, non-PDF, damaged or locked files | Verified | API tests: refused with a reason, nothing stored |
| 10 MB and 200 page limits | Verified | API tests: 413 and 422 |
| Same file twice in one case | Verified | Refused with 409 in the browser |
| Pages without text are flagged | Verified | API and web tests |
| Document not reachable through another case | Verified | API test: 404 |
| Parallel uploads | Verified | One-off run: 24 uploads, 12 at a time, each kept its own text |
| Test totals | Verified | 26 API tests and 12 web tests passed |

## Files

- `main.py`: the API and its request and response models
- `db.py`: database connection, `credit_cases` table and per-request session
- `documents.py`: PDF upload, text extraction and document endpoints
- `samples/`: a fictional financial statement and the script that builds it
- `migrations/`, `alembic.ini`: schema history
- `compose.yaml`: local PostgreSQL
- `.env.example`: configuration template (`.env` holds the real password and is ignored by Git)
- `test_main.py`, `test_documents.py`, `conftest.py`: tests and their separate database
- `frontend/`: Angular app. `cases-api.ts` calls the API, `app.ts` is the main screen, `case-documents.ts` is the documents panel, `proxy.conf.json` forwards `/api` to FastAPI
- `requirements.txt`: pinned direct dependencies

## Decisions

- The project folder is this repository, not `~/finsight-ai`.
- Money uses `Decimal` and is returned as a JSON string, so no precision is lost in JavaScript clients.
- Unknown request fields are rejected, so a client cannot set server-owned values such as `status`.
- The API model (`Case`) and the table (`CaseRow`) are separate classes, so the database can change without changing the API.
- Schema changes go through Alembic migrations only. The app never creates tables itself.
- There is no repository or service layer yet, because each endpoint is one simple query.

- The Angular dev server forwards `/api` to FastAPI, so the API needs no CORS settings. Deployment will need the same routing.
- The form checks input for quick feedback, but the API stays the authority.
- The original PDF is kept in PostgreSQL next to its text, so extracted text can be checked against the source.
- PyMuPDF is not thread-safe, so PDFs are read one at a time behind a lock.

## Known gaps

- PyMuPDF is pinned to 1.28.2, the last release with a build for Intel Macs, so it will not get fixes on this Mac. `pypdf` is the likely replacement.
- PyMuPDF is licensed under AGPL or a paid licence. Check this before sharing the app as closed source.
- Scanned pages are flagged but not read, because there is no OCR.
- PDFs are read inside the API process with no time limit.
- Documents cannot be deleted yet.
- The list shows at most the 50 newest cases. There is no paging yet.

- `/health` only shows that the API process is up. It does not check the database.
- There is no authentication, so anyone who can reach the API can read any case. It must stay local until that is added.
- Currencies are limited to AED and USD.
