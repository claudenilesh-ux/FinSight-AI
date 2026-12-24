# 03a: Read scanned pages (OCR)

- **Status:** Approved (four spec checks; the fourth passed, 2026-12-24)
- **Roadmap item:** Phase 3, "OCR for scanned pages (Tesseract or OCRmyPDF)"; done when "a scanned sample gives the same ratios as the text sample"
- **Branch:** `feat/03a-ocr`

## Goal

An analyst can upload a scanned statement (a PDF whose pages are pictures, with no text layer). FinSight reads it, finds the figures and works out the same ratios as for the text version. Every page read this way is marked, because OCR can misread a digit, and the analyst is asked to check its figures against the page.

## User steps

1. Upload `samples/dubai-star-trading-2025-scanned.pdf` (the Dubai Star statements as page pictures).
2. The document shows "Processing…", then "Pages 1, 2, 3 read from a scan (OCR). Check their figures."
3. The ratios are the same as for `samples/dubai-star-trading-2025.pdf`, and each figure still points to its page.

## Decisions

- **Tesseract through PyMuPDF** (`page.get_textpage_ocr`), which the project already uses. The OCR engine is MuPDF's built-in Tesseract inside the PyMuPDF wheel; the system packages (`tesseract-ocr`, `tesseract-ocr-eng` on Debian/Ubuntu; `brew install tesseract` on a Mac) only supply `eng.traineddata` and the `tesseract` program that `pymupdf.get_tessdata()` uses to find it. No new Python library. Free and local, so hard rule 1 holds. Measured (spec check): the 3-page Dubai Star file rendered at 200 dpi grey and read back by OCR gives exactly the text file's 17 figures, pages and ratios; one page takes about 1 s.
- **OCR is deterministic code, not a model.** It reads characters; figures are still found by `pdf/figures.py` and ratios by `calculations/` (hard rule 2). OCR text is document text, untrusted like any other (hard rule 4).
- **Only pages with no text layer at all.** A page is a scan when its plain `page.get_text()` is empty (after `strip()`) **and** pictures cover at least half of it. Any page with a text layer is read exactly as today, hidden-text removal (spec 10b) included, and never OCR'd. So a page that 10b blanked on purpose (`too_complex`, too many bands, `overlap`) is never OCR'd, and nothing changes for the existing samples.
- **One plan per file, made before reading.** The pages to OCR are chosen once per file, in page order, before any page is read: the first 20 scan pages are `read`, the rest `skipped`. Both readers (one by one and the parallel pool) get the same plan, so they give the same result.
- **A size cap per page.** The page is drawn at 300 dpi, or lower so the picture has at most 4 million pixels (A4 then comes out at 203 dpi; the sample reads exactly at 200 dpi). A running OCR call cannot be stopped, so this cap is what bounds one page: a page of pure noise takes about 30 s at 4 million pixels, against about 108 s at 8.7 million. A page that would need less than 100 dpi is `too_large` and not read.
- **One time limit per file.** Before reading starts, the reader sets `ocr_deadline = time.time() + OCR_SECONDS_BUDGET` (45 s) and gives it to every range. A planned page is passed as `skipped` once `time.time() >= ocr_deadline`. `time.time()` is the same clock in every pool process on one machine, so ranges that wait for a free process are covered too. The worst case is the plan, plus 45 s, plus one page per process (about 30 s alone, about 37 s when four run at once), so about 80 to 85 s, inside the job's 120 s: a slow scan does not fail the text pages of its file.
- **An OCR failure is a page problem, not a damaged file.** A library error from the OCR call (missing language data, a broken picture) gives that page `unavailable`; the file still finishes. Only errors that mean the computer failed (out of memory, the existing `COMPUTER_ERRORS`) are raised as today, so the job retries.
- **Mark, do not block.** Figures from OCR pages are used, and the document is marked for review (like hidden text): the app never decides, a person checks (hard rule 6).

## Requirements

| Id | Requirement | How it is checked |
|---|---|---|
| R1 | `backend/pdf/ocr.py`: `picture_share(page)` is the share of the page area covered by its pictures (from `page.get_image_info()`), 0.0 to 1.0, the true covered area: each box turned into page space (`Rect(bbox) * page.rotation_matrix`) and clipped to the page, then the page divided into a 100 × 100 grid and a cell counted when its centre is inside any box (row by row: for each of the 100 rows, every box that covers the row's centre sets its column range in a list of 100 flags with one slice assignment, `cells[first:last + 1] = [True] * count`, then `cells.count(True)` is added). Zero-size boxes and boxes fully off the page count nothing. A page with more than `MAX_PICTURE_BOXES = 100` picture boxes is not a scan (share not worked out). `is_scan_page(page)` runs the cheap checks first, in this order: the page has at least one picture (`page.get_images()`), no form XObject (`page.get_xobjects()` empty), a content stream of at most `MAX_SCAN_CONTENT_BYTES = 20_000` bytes, no text (`page.get_text().strip() == ""`), at most `MAX_SCAN_DRAWINGS = 100` drawn shapes (`page.get_cdrawings()`), and then `picture_share(page) >= 0.5` (PR 36 review: a shared form on every page made the plan take 1 s a page, so a page with a form is not a scan) (verifier finding OCR-S1: drawing a picture page with 130,000 shapes for OCR took 120 s and failed the file). | unit tests: one full-page picture (1.0), the same picture drawn twice over the left half (0.5, not 1.0), a picture half off the page, a zero-size box (written as a content stream, since `insert_image` refuses an empty rect), a small logo (below 0.5), a vector-only page (0.0), a full-page scan on a `/Rotate 90` page (1.0), a page with 101 boxes (not a scan, under 0.2 s); a 200-page file with 100 full-page boxes per page and no text: the plan takes under 10 s |
| R2 | `ocr_plan(pdf, ocr_on: bool) -> dict[int, str]` maps the 0-based index of every scan page, in page order, to `"read"` (the first `MAX_OCR_PAGES = 20`), `"skipped"` (the rest), or, when `ocr_on` is false or `ocr_available()` is false, `"unavailable"` for all. Pages that are not scans are not in the plan. | unit tests: 25 scan pages give 20 `read` then 5 `skipped`; off gives all `unavailable`; text pages are absent |
| R3 | `PageRead` gains `ocr: str = "no"`, `ocr_seconds: float = field(default=0.0, compare=False)` and `ocr_error: str = ""` (defaults, so every existing `PageRead(text=..., hidden_kinds=...)` still works, and equality ignores the time). `read_page(page, planned: str = "")`: with `""` it reads exactly as today (`ocr "no"`). With `"skipped"` or `"unavailable"` it returns `text ""`, `hidden_kinds []` and `ocr` = `planned`. With `"read"` it calls `ocr_text(page)`: `ocr "read"` with the text, or `"too_large"`, or `"unavailable"` with `ocr_error` = the error type's name. A range passes `"skipped"` instead of `"read"` once `time.time() >= ocr_deadline` (the file's deadline, R6; `OCR_SECONDS_BUDGET = 45` is a module constant; tests replace the clock). | unit tests, including the budget with a fake clock |
| R4 | `ocr_text(page)`: the dpi is `min(300, floor(sqrt(4_000_000 / (width_inches * height_inches))))`; below 100 the page is `too_large` (not drawn). Otherwise `clean_text(page.get_text(textpage=page.get_textpage_ocr(language=OCR_LANGUAGE, dpi=dpi, full=True, tessdata=<cached path>), sort=True)).strip()`, with the module constant `OCR_LANGUAGE = "eng"`. A `pymupdf.mupdf.FzErrorBase` or `RuntimeError` from these calls gives `unavailable` when `is_file_error(error)` is true; otherwise (a computer error) it is raised as today. `ocr_seconds` is the time of the OCR call, rounded to 0.1 s. | unit tests: `OCR_LANGUAGE` monkeypatched to `"xxx"` gives `unavailable`, and through `process_now` (in-process, where the monkeypatch reaches) the document still becomes `ready`; the OCR call made to raise `FzErrorFormat` (a damaged picture) gives `unavailable`; a computer error is raised; a 14,400 × 14,400 pt page is `too_large` without drawing |
| R5 | `ocr_available()` runs once per process (cached): true when `pymupdf.get_tessdata()` returns a folder (it catches `RuntimeError` and `OSError` from it) and `eng.traineddata` is in that folder; that folder is the cached `tessdata` path for R4. | unit tests (monkeypatched) |
| R6 | Both readers use the plan. `read_document(content, ocr_on=True)` makes the plan, then calls `read_page(page, plan.get(index, ""))` for each page. The parallel reader `read_pages(content, pool, ocr_on=True)` runs `plan_in_pool(content, ocr_on)` in the pool (like `check_in_pool`), then gives each `read_range(content, start, end, plan, ocr_deadline)` the same plan and the same deadline, worked out once before any range starts. Below the time limit both give equal `PageRead`s for every page. `JobSettings` gains `ocr_on: bool = True` (with a default, since tests build `JobSettings` directly). The test reader signature `reader(content, pool)` stays. In `read_with_timeout` a plain `if` picks: no test reader in `ctx` means `await read_pages(content, pool, ocr_on=settings.ocr_on)`, else `await reader(content, pool)`. The test helper `conftest.read_in_thread` calls `read_document(content, ocr_on=read_job_settings().ocr_on)`, and `conftest.py` sets `os.environ["OCR"] = "on"` next to `TRACING`, so a developer's `.env` cannot switch OCR off in the tests. | unit test: the 25-page scan file (OCR stubbed) and the Dubai Star scan through both readers |
| R7 | Setting `OCR`, read with the job settings: missing or empty means `on` (the "missing" test turns off `.env` loading, since `load_dotenv` refills a removed variable); exactly `on` or `off`; anything else (also `ON` and ` on`) stops the worker at start with "OCR must be on or off, not '<value>'." The job passes `ocr_on` to the readers. At worker start, when OCR is on and `ocr_available()` is false, one WARNING: "OCR is not available: install tesseract-ocr and tesseract-ocr-eng. Scanned pages will not be read." With `off`, no warning. `.env.example` documents `OCR`. | unit tests, one per value |
| R8 | Log lines, written by the job in `jobs/documents.py` (not in pool processes), one per page with `ocr` other than `"no"`: `"read"` gives INFO `ocr page: document_id=<id> page=<n> characters=<count> seconds=<s.s>`; `"unavailable"` gives WARNING `ocr page: document_id=<id> page=<n> result=unavailable error=<type or setting>` (`setting` when OCR is off or not installed); `"skipped"` and `"too_large"` give INFO with `result=skipped` / `result=too_large`. Never the text. | unit tests; one check in a real worker log (eval E1: `api.lab.workers[0].log()`, lines matched by E1's `document_id`) |
| R9 | Migration: `case_documents` gains `pages_read_by_ocr` and `pages_without_ocr`, both `int[]`, not null, server default `{}` (copying `a7c3e9f1b250`). The job fills them, 1-based and in order: `"read"` into the first; `"skipped"`, `"unavailable"` and `"too_large"` into the second. `alembic check` passes. | migration test |
| R10 | API `Document` gains `pages_read_by_ocr: list[int]` and `pages_without_ocr: list[int]`, always present (`[]` on a new upload, set explicitly in `routes/documents.py` like `pages_with_hidden_text`). | API test |
| R11 | Web, in the same place and style as the hidden-text line: "Pages 1, 2, 3 read from a scan (OCR). Check their figures." (one page: "Page 2 read from a scan (OCR). Check its figures."); for `pages_without_ocr`: "Pages 21, 22 look scanned but were not read." (one page: "Page 21 looks scanned but was not read."). Pages in `pages_without_ocr` are left out of the existing "No readable text on page …" line, so a page has one line, not two. | web tests |
| R12 | `samples/make_sample.py` also writes `samples/dubai-star-trading-2025-scanned.pdf`: each page of `dubai-star-trading-2025.pdf` drawn at 200 dpi in grey and placed as one picture filling the page, no text layer, saved with `deflate=True, garbage=3, no_new_id=True`. The committed file is under 1 MB. | test: size, 3 pages, no text, picture share 1.0 |
| R13 | The backend Docker image installs `tesseract-ocr` and `tesseract-ocr-eng` (apt, `--no-install-recommends`, lists removed). The CI "API tests and evals" job installs them too. `deploy/smoke.py` gains S8: `python -c "from pdf.ocr import ocr_available; assert ocr_available()"` run in the worker container. README's "Run locally" says to install Tesseract. | CI, smoke S8 |

## Edge cases

- A text page: never OCR'd, `ocr "no"`; every existing sample and eval unchanged.
- A blank page (no text, no picture): `ocr "no"`, empty text, as today.
- A page with a small logo and no text: picture share below 0.5, not a scan.
- A vector-only page (text drawn as outlines, no picture): not a scan, `ocr "no"`, empty text as today.
- A page with any text layer over a picture, hidden or not (10b's cases, a "searchable" scan with an invisible text layer): read as today, never OCR'd.
- A blank scan (a white picture): `ocr "read"`, empty text; listed in `pages_read_by_ocr` and in `pages_without_text`, so the web shows both lines for it on purpose: it was read, and nothing was found.
- A scan picture holding planted instructions: the OCR text is document text; the existing guards apply. No new red-team attack in this spec.
- 25 scanned pages: pages 1 to 20 read, 21 to 25 `skipped`, listed in `pages_without_ocr`.
- Tesseract missing or `OCR=off`: every scan page is `unavailable`; the document is `ready`, those pages listed; no 500, no retry loop.
- A damaged picture stream on a scan page: an OCR library error makes that page `unavailable`; the file still finishes (MuPDF often draws broken picture data anyway). The fuzz test feeds 500 byte-flipped copies of the scanned sample through `read_document` with the OCR call stubbed (the stub still calls `page.get_pixmap(dpi=dpi)`, the part that reads the picture data), plus 10 copies with real OCR. Each gives a result, a `ValueError` with one of the reader's four messages (not a PDF, password, damaged, 1 to 200 pages), or one of `COMPUTER_ERRORS`; nothing else.
- A hostile page (noise) that OCR reads slowly: the file's time limit turns the remaining planned pages into `skipped`; the text pages of the file are read as usual.
- A file with hundreds of tiny pictures per page: more than 100 boxes, not a scan, no grid work.
- A picture page that also draws many shapes (more than 100) or has a content stream over 20,000 bytes: not a scan, read as today (no text), so it shows "No readable text"; the 20,000-triangle page is read in under 2 s.
- A huge page (14,400 pt square): `too_large`, not drawn.

## Shared contract

- Every `Document`: two new fields `pages_read_by_ocr`, `pages_without_ocr` (lists of 1-based page numbers).
- Table `case_documents`: two new `int[]` columns.
- `PageRead`: three new fields with defaults; `read_page(page, planned="")`; `read_range(content, start, end, plan, ocr_deadline)`; `read_document(content, ocr_on=True)`; `read_pages(content, pool, ocr_on=True)`; `JobSettings.ocr_on: bool = True`.

## Out of scope

Languages other than English, handwriting, rotated or skewed scans, table structure detection, OCR of a picture inside a text page, checking a searchable scan's own text layer against its picture, a confidence score per figure, label synonyms and lender limits (the rest of Phase 3).

## Known gaps (written down now)

- **Time.** Measured: a page of pure noise at the 4 million pixel cap takes about 30 s of OCR and under about 400 MB per pool process. The file's limit keeps reading to about 80 to 85 s at worst, inside the default 120 s; a `JOB_TIMEOUT_SECONDS` below about 90 s can still time out a hostile scan.
- **Skipped by time.** A slow scan can leave planted or real pages `skipped`; they are listed in `pages_without_ocr` and the analyst sees it.
- **Sample bytes.** `make_sample.py` writes a new trailer id each run unless saved with `no_new_id=True` (it is), so regenerating gives no binary diff.
- **Tesseract's own messages.** When the language data cannot be loaded, Tesseract writes "Error opening data file ..." to the worker's standard error, outside the log format.

## Evals

Expected values worked out before code (spec check: the scanned file read by OCR gives the text file's exact figures and ratios).

| Suite | Case | Expected result |
|---|---|---|
| End to end | E1: upload the scanned Dubai Star file to a new "Dubai Star Trading LLC" case (loan 250,000 AED, 36 months, 8%) | document `ready`; `pages_read_by_ocr` `[1, 2, 3]`; `pages_without_ocr` `[]`; every ratio's `value` and `needs_review` equal those of the text file in another new case with the same loan (DSCR 1.89, with new loan 1.40, current 2.33); figure `revenue` 4200000 on page 2; the worker log has three `ocr page:` lines with `page=1`, `page=2`, `page=3` |
| End to end | E2: the text file | `pages_read_by_ocr` `[]` and `pages_without_ocr` `[]` |
| Jobs | E3: a worker started with `OCR=off` (`lab.start_worker({"OCR": "off"})` in `evals/job_stories.py`) and the scanned file | `ready`; `pages_without_ocr` `[1, 2, 3]`; `pages_without_text` `[1, 2, 3]`; every ratio's `value` null; a warning that starts "dubai-star-trading-2025-scanned.pdf is not used for the ratios." |

`evals/run.py` sets `OCR=on` for every eval API and worker unless a story's own settings say otherwise, so an `OCR=off` in `.env` cannot change E1 (the `load_dotenv` mistake).

## Tasks

| Task | Files | Depends on | Done when |
|---|---|---|---|
| 0 | `evals/end_to_end.py` (E1, E2), `evals/job_stories.py` (E3), `evals/run.py`, `evals/red_team.py` (`NO_HIDDEN_TEXT_FILE_COUNT` 41, the RT11 docstring), `evals/README.md` (its "the 10 samples … (40 files)" line too), `backend/tests/test_hidden_text.py` (the sample count line only: 11), `samples/make_sample.py`, `samples/dubai-star-trading-2025-scanned.pdf` | spec | E1 and E3 fail (no OCR yet); E2 passes once the fields exist |
| 1 | `backend/pdf/ocr.py`, `backend/pdf/reader.py`, `backend/pdf/parallel.py`, `backend/tests/test_pdf_ocr.py` | 0 | unit tests pass |
| 2 | `backend/jobs/settings.py`, `backend/jobs/documents.py`, `backend/worker.py`, migration, `backend/database/tables.py`, `backend/validations/documents.py`, `backend/routes/documents.py`, `backend/tests/conftest.py`, `backend/tests/test_ocr_documents.py`, `.env.example` | 1 | API tests pass; `alembic check` |
| 3 | `frontend/src/app/api/cases-api.ts`, `frontend/src/app/documents/case-documents.html`, `.ts`, `.spec.ts` | 2 | web tests pass |
| 4 | `backend/Dockerfile`, `.github/workflows/checks.yml`, `deploy/smoke.py`, `evals/baseline.json`, README, roadmap, architecture, tracker (also its "0 of 40 files" red-team wording), screenshot of the document list | 2, 3 | CI green; evals pass; gate passes |

## Spec checks

1. FAIL, 9 serious: the sample over 10 MB, the parallel OCR limit, OCR errors as a damaged file, no pixel cap, logs in pool processes, E3 could not run, broken tests, 10b pages OCR'd, picture area counted twice.
2. FAIL, 5 serious: unbounded picture-share work, the red-team file count, how `ocr_on` reaches the readers, a 27-minute fuzz test, slow noisy pages.
3. FAIL, 3 serious: one noisy page at 10 MP took 108 s, the time limit per range did not cover queued ranges, the cell grid took 60 s on a 200-page file.
4. PASS: the sample still reads exactly at 203 dpi; worst case about 76 to 85 s; the 200-page plan takes 2.7 s.

## Verifier

FAIL, one serious finding (OCR-S1): a white full-page picture under 130,000 drawn triangles passed as a scan, and drawing it for OCR (before the pixel cap helps) took 120 s, so the file failed after three tries. Fixed in R1: a scan also has at most 100 drawn shapes and a content stream of at most 20,000 bytes. Small finding OCR-M1: R12's test was missing; added.
