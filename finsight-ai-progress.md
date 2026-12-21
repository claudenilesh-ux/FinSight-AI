# FinSight AI progress tracker

Status values: **Verified** (checked by running it), **Implemented** (code written, not checked), **Learner-reported**, **Planned**.

**Working mode:** from 2026-12-21, Claude writes the code at Nilesh's request and explains it. "Verified" means the software works. It does not mean Nilesh has practised or been assessed on the topic.

## Current checkpoint

- **Position:** Case list and Angular screen complete
- **Next step:** upload a text PDF to a case and extract its text by page (start of Phase 2)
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

## Files

- `main.py`: the API and its request and response models
- `db.py`: database connection, `credit_cases` table and per-request session
- `migrations/`, `alembic.ini`: schema history
- `compose.yaml`: local PostgreSQL
- `.env.example`: configuration template (`.env` holds the real password and is ignored by Git)
- `test_main.py`, `conftest.py`: tests and their separate database
- `frontend/`: Angular app. `cases-api.ts` calls the API, `app.ts` is the screen, `proxy.conf.json` forwards `/api` to FastAPI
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

## Known gaps

- The list shows at most the 50 newest cases. There is no paging yet.

- `/health` only shows that the API process is up. It does not check the database.
- There is no authentication, so anyone who can reach the API can read any case. It must stay local until that is added.
- Currencies are limited to AED and USD.
