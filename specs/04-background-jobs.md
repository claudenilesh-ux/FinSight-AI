# 04: Background processing of uploaded PDFs

- **Status:** Merged (2026-12-22)
- **Roadmap item:** Phase 5, background jobs and parallel processing
- **Branch:** `feat/04-background-jobs`

## Goal

An upload answers at once, and reading the pages runs as a background job in a separate worker process (Redis + arq). Pages of one PDF are read in parallel in a process pool, so a long statement is ready sooner, and a job is never lost when the worker or Redis restarts. Slow AI work in later phases (embeddings, agents) will use the same queue.

## User steps

1. The analyst uploads a PDF. The list shows it at once with the label "Processing…".
2. A few seconds later the label goes away, the page count appears, and the ratios update by themselves. An open explanation is not wiped while nothing changes.
3. If the file cannot be read, the document shows "Could not be processed: <reason>" and can be deleted.
4. If the worker is stopped, uploads still work and wait as "Processing…". When the worker starts again, they are processed.

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `POST /cases/{id}/documents` answers **202** with the document: `status "queued"`, `page_count null`, `pages_without_text []`, `tries 0`. It does not extract page text. | API test |
| R2 | The quick checks stay in the request with today's answers and messages: over 10 MB 413, not a PDF 422, password 422, damaged 422, 0 or over 200 pages 422, same file twice 409. They call the new `check_pdf(content) -> int`, which opens the PDF (under `pdf_lock`) and returns the page count without extracting text. | Existing API tests, with 202 instead of 201 |
| R3 | After the commit, the route calls `enqueue_document(document_id) -> bool`. It puts the job `process_document` on arq with job id `process-document:<uuid>`. If Redis cannot be reached it returns `False` and logs a warning (id only, no text); the upload still answers 202 **within 2 s**, and the document stays `queued`. | API test with a fake queue; API test with a closed Redis port, timed |
| R4 | The job runs these steps in order. (1) Load the document; if it is missing, return `"gone"`; if `ready` or `failed`, return `"skipped"`. (2) If `tries >= 3`, set `failed` with the fixed error and return `"failed"`. (3) `status = "processing"`, `status_changed_at = now`, commit. A database error here raises `Retry(defer=10)`. (4) Once the job has its reading turn (R8), `tries += 1` and commit, so a stop while it only waits uses no try (review round 5, R-17); then read the pages (R5), inside the job's own `asyncio.timeout(JOB_TIMEOUT_SECONDS)`. (5) In **one transaction**: delete any old pages, save the new ones, and set `ready`, `page_count`, `pages_without_text`, `processed_at`, `error = null`. A foreign-key or stale-row error in step 5, or in any write of `failed`, means the document was deleted: roll back and return `"gone"`. Every status write also sets `status_changed_at`. The database steps (1–3, 5 and writes of `failed`) use the normal sync session inside `asyncio.to_thread`, so they never block the event loop. Running the job twice gives the pages once. | Job tests in `test_jobs.py` |
| R5 | All page reading in the job runs in the worker's process pool, including the job's `check_pdf`: a file with 8 or more pages is split into up to 4 page ranges, and a file with fewer than 8 pages is read as one range. So no worker thread ever holds `pdf_lock`, and a timeout can always end stuck work by replacing the pool (the API still calls `check_pdf` under `pdf_lock` in the request). The pool has `min(4, cpu count)` processes, start method `spawn`, created and warmed in `startup` and kept in `ctx`. Each pool process gets an `initializer` that starts a daemon thread: once a second it compares `os.getppid()` with the parent pid saved at start, and if they differ it calls `os._exit(1)`, so pool processes never outlive a killed worker. The text is the same, in page order, as `extract_pages`. | `test_parallel_reading.py`: 50 pages, the 7/8 page edge while the worker's `pdf_lock` is held |
| R6 | Measured on a 50-page generated PDF with a warm pool: parallel reading is faster than one by one. The numbers go in the tracker. | `evals/benchmark_pages.py` |
| R7 | Failures. Only three PDF library errors are about the computer and not the file: `FzErrorSystem` (for example out of memory), `FzErrorTrylater` and `FzErrorAbort`, or a plain `RuntimeError` starting with their codes 2, 9 or 10. Every other library error (including `FileDataError`, format, syntax, unsupported and limit errors, a plain `RuntimeError` with another code, and a page the file's page list names but cannot give, `IndexError`) becomes the damaged `ValueError` (review rounds 5 and 6, R-16 and R-18). The computer errors are unexpected errors, sent back from the pool as a `PdfLibraryError`, and an upload request answers them with 503 "The PDF could not be read right now. Try again." (review round 5, R-16). A `ValueError` from the reader sets `failed` with its message, cut to 300 characters, without a retry. A timeout in step 4, a `BrokenProcessPool` or any other unexpected error: if `tries < 3`, raise `Retry(defer=2)`; on try 3, set `failed` with the fixed error "Processing failed. Delete the file and upload it again." After a timeout or a `BrokenProcessPool`, the job replaces the shared pool, but only if the shared pool's generation still equals the one it read before starting (arq gives each job a copy of `ctx`, so the pool, its generation and a lock live in one shared object, `ctx["shared_pool"]`), so 4 jobs failing together rebuild it once. Replacing means `shutdown(wait=False, cancel_futures=True)`, then `terminate()` on each process in the old pool's process list, then a new warmed pool and generation + 1. A job whose read failed with any error other than its own timeout while another job replaced the pool (generation changed) gives back its try (`tries -= 1`) and raises `Retry(defer=2)`, so good files are not failed by someone else's timeout. A timeout always counts, so slow bad files still reach `failed`. The job never catches `CancelledError`, so a stop with Ctrl+C or SIGTERM is retried by arq. A database error while saving the pages, writing `failed` or giving a try back never escapes the job: it raises `Retry(defer=10)`, and the save step first gives its try back (a give-back that itself fails leaves the try counted) (review round 3, R-11 and R-13). | `test_jobs.py`: a slow read (fake reader) gives a retry and then `failed` on try 3; a killed pool process, then a good PDF is read; two jobs at once where one times out and the other still becomes `ready`; a `ValueError` |
| R8 | Worker settings: `functions=[process_document]`, `max_jobs=4`, `max_tries=50`, a safety cap only against an endless loop: arq counts every Retry, including retries that give the try back and database retries, so the document's `tries` column (3) decides when a file has failed (changed after review round 3, R-12), `keep_result=0` **at worker level**, `retry_jobs=True`, `job_timeout = 4 × JOB_TIMEOUT_SECONDS + 2 × 30 (two pool starts) + 30 (database work)`, 570 s at the default (only a backstop that covers waiting for a reading turn, a pool start, reading, a pool replacement and saving; arq's in-progress lock therefore lasts that + 10 s, 580 s; review round 4, R-14). Only one job reads in the shared pool at a time (a reading turn; each read already uses every process). A job waits at most `3 × JOB_TIMEOUT_SECONDS` for its turn, and otherwise retries in 2 s without counting a try. Its own read timeout and the eval delay start only once it has the turn (changed after the GitHub review, R-5 and R-8). Redis settings: `conn_retries=0`, `conn_timeout=1` for the API; arq defaults for the worker. | `test_queue.py` reads `WorkerSettings` |
| R9 | No job is lost. (a) Uploads made while no worker runs are processed when it starts. (b) After a SIGKILL during a job, a new worker finishes it once the lock runs out, and no pool process of the killed worker is still running. (c) After SIGTERM during a job, a new worker finishes it at once. (d) **Sweep:** at startup and then every minute (arq `cron`), the worker re-queues every document that is `queued` and older than 30 s, by `uploaded_at`, or `processing` with `status_changed_at` older than 2 × arq's lock (1160 s at the default), by document id with the same job id. This also covers an upload made while Redis was down, and Redis losing its data. | Eval stories; `test_jobs.py`: each threshold just under and just over, and a document arq gave up on |
| R10 | Analysis uses only `ready` documents and returns `documents_processing` (the number of `queued` + `processing` documents). Document checks and ratios ignore unfinished and failed documents. | API test |
| R11 | Delete works in every status. `document_pages.document_id` gets `ON DELETE CASCADE` (migration) and the relationship gets `passive_deletes=True`, so a delete during a job never answers 500 and never leaves pages behind, whichever transaction commits first. | `test_jobs.py`: two sessions in both orders; eval story |
| R12 | `GET /health` adds `"queue": "ok" \| "unreachable"`: a Redis `PING` on its own connection with a 3 s timeout. The 3 s limits are set after reading `REDIS_URL`, so options in the URL cannot raise them (review round 5, R-15). The status code still depends only on the database, so a down queue gives 200 with `"queue": "unreachable"`. | `test_health.py` |
| R13 | Each job writes one info line to the `jobs` logger: document id, case id, pages, seconds, try, result. Never page text. `worker.py` sets up the `jobs` logger at INFO, so the line shows in the real worker's output. | End-to-end evals read the worker's output and check the line is there with no page text |
| R14 | Setup. `compose.yaml` adds `redis` (`redis:7`, `127.0.0.1:6379`, `--appendonly yes`, a `redis-data` volume). `.env.example` gets `REDIS_URL`, `JOB_TIMEOUT_SECONDS` and `PROCESSING_DELAY_SECONDS` (marked eval only). `requirements.txt` pins `arq==0.28.0` and `redis==5.3.1` (arq needs redis below 6). The worker starts with `arq worker.WorkerSettings` from `backend`, and the README explains both processes. CI gets a Redis service. | Read the files; CI green |
| R15 | Case isolation. The job and the sweep work only by document id. Two cases with documents: processing one never touches the other's rows. | `test_jobs.py` |
| R16 | Migration from the previous revision, starting with one existing document row: `status = 'ready'`, `tries = 0`, `status_changed_at` set to `uploaded_at`, `page_count` nullable, the status check constraint, and `ON DELETE CASCADE` on pages. The model uses `default="queued"` and `server_default="ready"`, and `alembic check` is clean on `finsight_test`. | `test_migration_jobs.py`; `alembic check` |
| R17 | `PROCESSING_DELAY_SECONDS` (eval only, 0–30, default 0) waits inside step 4, so inside the timeout. `JOB_TIMEOUT_SECONDS` is 5–600, default 120. Both are checked when the worker starts, with a clear error. A delay above 0 logs a warning. | `test_queue.py` |
| R18 | Web, document list. `queued` and `processing` show "Processing…" and no page count. `failed` shows "Could not be processed: <error>". While any document is unfinished, the list is fetched every 2 s. Polling stops when none are unfinished, when the case changes, during a delete, and 5 minutes after the last upload or case change (then "Still processing. Refresh to check again."). | Web tests |
| R19 | Web, analysis. The analysis reloads only when a document's status changes to `ready` or `failed`, not on every poll, so an open explanation survives a poll that changes nothing. When `documents_processing > 0`, it shows "N document(s) still processing. Their figures are not included yet." | Web tests |
| R20 | Web, page viewer. For a document that is not `ready`, it shows "Pages are not ready yet." (or the error if `failed`), and it loads the pages when that document becomes `ready`. | Web test + browser check |

## Edge cases

- **Same file uploaded again while the first is still queued:** 409, as today.
- **Deleted before the job runs:** the job returns `"gone"`.
- **Deleted while the job reads:** step 5 fails on the missing row, rolls back, returns `"gone"`; the delete answers 204 (R11).
- **Job runs twice:** old pages are deleted in the same transaction, so pages are never doubled.
- **Redis down at upload:** 202 within 2 s, document `queued`, picked up by the sweep within about a minute after Redis is back.
- **Redis restarts and loses data:** the sweep re-queues from the database.
- **Worker killed three times on one file:** the fourth run sees `tries` 3 and sets `failed`, so a bad file cannot loop forever.
- **Pool process dies:** the pool is recreated; other documents still work.
- **Exactly 7 pages:** read in the pool as one range. **Exactly 8 pages:** split into ranges. **200 pages:** 4 ranges of 50.
- **Error message longer than 300 characters:** cut to 300.
- **Eval or serve run beside Nilesh's dev worker:** each uses its own Redis database, so no worker takes another's jobs.

## Shared contract

**Table `case_documents`** (migration):
- `status` `String(20)`, not null, model default `"queued"`, server default `'ready'`, check `status IN ('queued','processing','ready','failed')`
- `error` `String(300)`, null
- `processed_at` `DateTime(timezone=True)`, null
- `tries` `Integer`, not null, server default `0`
- `status_changed_at` `DateTime(timezone=True)`, not null, server default `now()` (the migration copies `uploaded_at` into it for old rows)
- `page_count` becomes nullable

**Table `document_pages`:** the foreign key to `case_documents.id` gets `ON DELETE CASCADE`.

**`Document` response** adds `status: "queued" | "processing" | "ready" | "failed"`, `error: str | null`, `processed_at: datetime | null` and `tries: int`. `page_count` becomes `int | null`.

**`POST /cases/{id}/documents`:** 202 with `Document`. Errors are unchanged, plus 503 "The PDF could not be read right now. Try again." when the PDF library fails for a reason that is not the file (R7).

**`GET /cases/{id}/documents/{doc}/pages`:** unchanged. It returns `[]` for a document that is not ready.

**`GET /cases/{id}/analysis`** reads the case's document statuses once and uses that one list for the pages and both counts (R-7). It adds `documents_processing: int` and `documents_failed: int` (added after the GitHub review, R-3: a failed file is never left out silently; the web app says "N document(s) could not be processed and are not included.").

**`GET /health`:** 200 `{"status":"ok","service":"finsight-ai","database":"ok","queue":"ok"|"unreachable"}`. It answers 503 only when the database is down, and still reports `queue`.

**Python interfaces:**
- `pdf/reader.py`: `check_pdf(content: bytes) -> int` and `extract_pages` raise `ValueError` with today's messages for a bad file, including any MuPDF error except the computer errors in R7 (`is_file_error`); the computer errors are raised as they are (R7).
- `pdf/parallel.py`: `new_pool() -> ProcessPoolExecutor` (spawn, `min(4, cpu count)` processes, the parent-watch initializer, warmed before it returns), `page_ranges(page_count: int, parts: int) -> list[tuple[int, int]]`, `read_range(content, start, end) -> list[str]` (runs in a pool process), `async read_pages(content, pool) -> list[str]`.
- `jobs/settings.py`: `read_job_settings() -> JobSettings` (`redis_url`, `job_timeout_seconds`, `processing_delay_seconds`), `SettingsError`.
- `jobs/queue.py`: `enqueue_document(document_id: UUID) -> bool` (sync, for routes; a short-lived connection with `conn_retries=0`, `conn_timeout=1`) and `queue_is_reachable() -> bool`. It is a FastAPI dependency `get_queue`, so tests can swap in `FakeQueue`.
- `jobs/documents.py`: `async process_document(ctx, document_id: str) -> str`, which returns `"ready" | "failed" | "gone" | "skipped"`; `async sweep_documents(ctx) -> int`.
- `worker.py`: `WorkerSettings` (R8), `startup` (pool, logging, first sweep), `shutdown` (pool), `cron` sweep every minute.

**Redis databases:** dev uses `/0` (`.env`), the API tests use a fake queue and `/3` for the reachability tests, the evals use `/1`, and `evals/run.py serve` uses `/2`. The runner runs `FLUSHDB` only on its own database, at start. `serve` starts the API and a worker together and stops both.

**Tests (`conftest.py`, task 2 only):** the fixture `fake_queue` records enqueued ids and replaces `get_queue`. The helper `process_now(document_id)` runs `process_document` inline with a thread-only reader (no pool). Route tests upload, call `process_now`, then read pages or the analysis.

**Frontend:** `CaseDocument` gets `status`, `error`, `processed_at` and `tries`, and `page_count` becomes `number | null`. `Analysis` gets `documents_processing`.

## Out of scope

- OCR for scanned pages (Phase 3, deferred).
- Embeddings (Phase 6 adds a second job type to this queue).
- Moving the explanation call (spec 03) into a job.
- A job list page, or cancelling a job.
- Running the API and the worker in Docker (Phase 12).

## Evals

Expected values are worked out by hand, before the code. The runner starts its own workers on Redis database `/1`.

| Suite | Case | Expected result |
|---|---|---|
| Correctness | Upload the 3 Dubai Star statements and wait until all are `ready` (at most 30 s) | The same 6 ratios as today: 1.89, 1.40, 2.33, 7.50, 0.88 and 13.33; `documents_processing` is 0 |
| Correctness | Upload Al Noor `1-balance-sheet.pdf` and wait until it is `ready` | `page_count` 1, current ratio as today |
| Edge cases | Damaged PDF | 422 at upload, no document saved |
| Edge cases | Same file twice while the first is `queued` (worker stopped) | 409 |
| Edge cases | Upload with the worker stopped, then read the analysis | `documents_processing` 1, no figures from that file |
| End to end | Worker stopped, upload, start the worker | `ready` within 30 s (R9a) |
| End to end | `JOB_TIMEOUT_SECONDS=10`, `PROCESSING_DELAY_SECONDS=6`, upload a 20-page PDF (so the pool is used), wait for `processing`, SIGKILL the worker, start a worker with no delay | `ready` within 180 s (lock 140 s with T=10), `tries` 2, pages not doubled, no process of the old worker left (R9b) |
| End to end | Same, but SIGTERM | `ready` within 20 s, `tries` 2 (R9c) |
| End to end | Worker stopped, upload, delete, start the worker | The document is gone, its job returns `"gone"`, no error in the worker log (R11) |
| End to end | Set a `queued` document's `tries` to 3, start the worker | `failed` with the fixed error, no pages |
| End to end | Upload with the API's Redis URL on a closed port, then move its `uploaded_at` 31 s back and start a worker on `/1` | 202 within 2 s, then `ready` through the startup sweep within 20 s (R9d) |
| End to end | Upload a generated 50-page PDF | `ready`, `page_count` 50, page 50's text present |
| Benchmark | 50-page PDF, warm pool of 4 | Parallel faster than one by one (draft measurement here: 1.02 s and 0.34 s) |

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 1 Table, migration, models | `database/tables.py`, `migrations/versions/<new>.py`, `validations/documents.py`, `validations/results.py`, `tests/test_migration_jobs.py` | nothing | Migration test and `alembic check` pass |
| 2 Queue, job, worker, parallel reading | `jobs/*`, `worker.py`, `pdf/parallel.py`, `pdf/reader.py`, `requirements.txt`, `.env.example`, `compose.yaml`, `.github/workflows/checks.yml`, `tests/conftest.py`, `tests/test_jobs.py`, `tests/test_parallel_reading.py`, `tests/test_queue.py` | 1 | Those tests pass |
| 3 Routes | `routes/documents.py`, `routes/cases.py`, `main.py`, `tests/test_documents.py`, `tests/test_analysis.py`, `tests/test_data_mixing.py`, `tests/test_explanations.py`, `tests/test_health.py`, `tests/test_main.py` | 1, 2 | All API tests pass |
| 4 Frontend | `api/cases-api.ts`, `documents/*`, `results/*` | contract only | `npm test` and the build pass |
| 5 Evals and benchmark (orchestrator, before tasks 2–4) | `evals/run.py`, `evals/end_to_end.py`, `evals/explanations.py`, `evals/job_stories.py` (the new `jobs` suite), `evals/README.md`, `evals/benchmark_pages.py` | nothing | The new evals fail before the code and pass after |
| 6 Docs (orchestrator, at the end) | README, `docs/architecture.md`, the tracker, screenshots | 1–4 | Updated |

## Result

- **Pull request:** https://github.com/claudenilesh-ux/FinSight-AI/pull/6
- **Tests:** 556 API tests, 72 web tests; evals correctness 4/4, edge cases 18/18, end to end 9/9, jobs 7/7, explanations 6/6 (the jobs suite was written first and seen failing, 0 of 7).
- **Benchmark:** a 50-page file is read 2.5 to 4.3 times faster in the 4-process pool than one page after another.
- **Verifier:** found 17 problems over its rounds, all fixed, including a 4,000-file fuzz test of damaged PDFs through the quick check and the pool.
- **Judge:** PASS on R1 to R20; its one finding (a library error came back from the pool without the PdfLibraryError wrapper) was fixed.
- **Review (`/code-review`):** six rounds, 18 findings. 17 were fixed; R-6 (a stopped worker counts a try) was answered on the PR as by design (R9b, R9c). The 12-round limit stopped the log once; Nilesh chose one more review round and to merge after fixing what it found. R-18 (rare library errors told "try again" instead of "damaged") was fixed and checked by tests and evals, without a further review.
- **Known gaps:** see the tracker.

| Round | Step | Details | Answer |
|---|---|---|---|
| 1 | verifier | Open: v-1 pool-replaced-before-submit, v-2 readme-and-ci, v-3 workflow-changes-bundled, v-4 thread-read-holds-lock, v-5 poll-stops-after-error; Fixed: none; New: v-1 pool-replaced-before-submit, v-2 readme-and-ci, v-3 workflow-changes-bundled, v-4 thread-read-holds-lock, v-5 poll-stops-after-error; Returned: none | CONTINUE (4 rounds left) |
| 2 | verifier | Open: v-6 replace-window-runtimeerror, v-7 spec-edge-text; Fixed: v-1 pool-replaced-before-submit, v-2 readme-and-ci, v-3 workflow-changes-bundled, v-4 thread-read-holds-lock, v-5 poll-stops-after-error; New: v-6 replace-window-runtimeerror, v-7 spec-edge-text; Returned: none | CONTINUE (4 rounds left) |
| - | verifier | Open: none; Fixed: v-6 replace-window-runtimeerror, v-7 spec-edge-text; New: none; Returned: none | CONTINUE (verifier is clean) |
| 3 | judge | Open: eval-c1 dubai-star-three-files-case-missing; Fixed: none; New: eval-c1 dubai-star-three-files-case-missing; Returned: none | CONTINUE (4 rounds left) |
| - | verifier | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: eval-c1 dubai-star-three-files-case-missing; New: none; Returned: none | CONTINUE (judge is clean) |
| 4 | review | Open: r-1 replace-pool-cancel-leaves-stopped-pool, r-2 page-error-not-damaged, r-3 failed-document-silent, r-4 bad-redis-url-500; Fixed: none; New: r-1 replace-pool-cancel-leaves-stopped-pool, r-2 page-error-not-damaged, r-3 failed-document-silent, r-4 bad-redis-url-500; Returned: none | CONTINUE (4 rounds left) |
| 5 | verifier | Open: r-4 bad-redis-url-500; Fixed: none; New: none; Returned: none | CONTINUE (4 rounds left) |
| - | verifier | Open: none; Fixed: r-4 bad-redis-url-500; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (judge is clean) |
| 6 | review | Open: r-5 arq-timeout-margin, r-7 analysis-status-race, r-8 timeout-counts-queue-wait; Fixed: r-1 replace-pool-cancel-leaves-stopped-pool, r-2 page-error-not-damaged, r-3 failed-document-silent, r-4 bad-redis-url-500; New: r-5 arq-timeout-margin, r-7 analysis-status-race, r-8 timeout-counts-queue-wait; Returned: none | CONTINUE (4 rounds left) |
| - | verifier | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (judge is clean) |
| 7 | review | Open: r-10 pages-refetch-every-poll, r-11 save-db-error-counts-try, r-12 arq-max-tries-drops-job, r-13 fail-db-error-drops-job; Fixed: r-5 arq-timeout-margin, r-7 analysis-status-race, r-8 timeout-counts-queue-wait; New: r-10 pages-refetch-every-poll, r-11 save-db-error-counts-try, r-12 arq-max-tries-drops-job, r-13 fail-db-error-drops-job; Returned: none | CONTINUE (3 rounds left) |
| - | verifier | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (judge is clean) |
| 8 | review | Open: r-14 backstop-two-warmups; Fixed: r-10 pages-refetch-every-poll, r-11 save-db-error-counts-try, r-12 arq-max-tries-drops-job, r-13 fail-db-error-drops-job; New: r-14 backstop-two-warmups; Returned: none | CONTINUE (2 rounds left) |
| - | verifier | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (verifier is clean) |
| - | judge | Open: none; Fixed: none; New: none; Returned: none | CONTINUE (judge is clean) |
| 9 | review | Open: r-15 health-timeout-overridden-by-url, r-16 mupdf-system-error-marked-damaged, r-17 try-counted-before-turn; Fixed: r-14 backstop-two-warmups; New: r-15 health-timeout-overridden-by-url, r-16 mupdf-system-error-marked-damaged, r-17 try-counted-before-turn; Returned: none | CONTINUE (1 round left) |
| 10 | verifier | Open: r5-v1 runtime-error-code7-500, r5-v2 turn-timeout-test-gap, r5-v3 check-in-pool-test-gap, r5-v4 spec-lines-stale; Fixed: none; New: r5-v1 runtime-error-code7-500, r5-v2 turn-timeout-test-gap, r5-v3 check-in-pool-test-gap, r5-v4 spec-lines-stale; Returned: none | CONTINUE (2 rounds left) |
| 11 | verifier | Open: r6-v1 indexerror-not-damaged, r6-v2 pool-runtime-error-test-gap; Fixed: r5-v1 runtime-error-code7-500, r5-v2 turn-timeout-test-gap, r5-v3 check-in-pool-test-gap, r5-v4 spec-lines-stale; New: r6-v1 indexerror-not-damaged, r6-v2 pool-runtime-error-test-gap; Returned: none | CONTINUE (1 round left) |
| 12 | judge | Open: j-1 plain-runtime-error-not-pdf-library-error; Fixed: none; New: j-1 plain-runtime-error-not-pdf-library-error; Returned: none | STOP: BUDGET |
| - | resume | Nilesh chose one more review round, then merge (2026-12-22) | CONTINUE (5 rounds left) |
| 1 | judge | Open: j-1 plain-runtime-error-not-pdf-library-error; Fixed: none; New: none; Returned: none | CONTINUE (4 rounds left) |
| - | judge | Open: none; Fixed: j-1 plain-runtime-error-not-pdf-library-error; New: none; Returned: none | CONTINUE (judge is clean) |
| 2 | review | Open: r-18 unknown-library-errors-not-damaged; Fixed: r-15 health-timeout-overridden-by-url, r-16 mupdf-system-error-marked-damaged, r-17 try-counted-before-turn; New: r-18 unknown-library-errors-not-damaged; Returned: none | CONTINUE (4 rounds left) |
| - | stop | R-18 fixed in aa331f2 and checked (556 API, 72 web tests, 44/44 evals); merged without a further review, as Nilesh chose on 2026-12-22 (one more review, fix only what it finds, then merge) | STOP: BLOCKED |
STOP: BLOCKED
