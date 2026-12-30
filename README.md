# FinSight AI

FinSight AI is a credit-review copilot. An analyst opens a case, uploads a company's financial statements as PDFs, and gets checked ratios, answers with citations and a draft credit memo from a team of AI agents. Python calculates every number, every AI sentence names its source, and a person makes the decision.

Built with FastAPI, PostgreSQL with pgvector, Redis, LangGraph and Angular.

## Demo videos

The companies and figures are fictional. The recordings use the built-in mock model, so they cost nothing to repeat and the agents answer faster than a real model would. Click a preview to open the full video.

**1. From PDFs to checked ratios and cited answers** (72 seconds). Open a case, upload the statements, follow a figure to its page, see how a figure is corrected by hand, open the knowledge graph, and ask the documents a question.

[![Preview of the first video: a new case, the upload, the charts and ratios, the window to correct a figure, the knowledge graph, and an answer with its source.](docs/demo/1-ratios-and-cited-answers.gif)](docs/demo/1-ratios-and-cited-answers.mp4)

**2. A team of agents drafts the credit memo** (53 seconds). Three analysts work at the same time, then a risk analyst, a writer and a critic. A typed number is refused, and a person approves the memo.

[![Preview of the second video: the agents' timeline, the draft memo, a refused edit and the approved memo.](docs/demo/2-multi-agent-memo.gif)](docs/demo/2-multi-agent-memo.mp4)

## Screenshots

All companies and figures are fictional. The AI text comes from the mock model.

A case has five tabs: **Analysis**, **Ask the documents**, **Credit memo**, **Knowledge graph** and **History**. The Analysis tab starts with the main finding and four charts of the amounts behind the ratios. This weaker company has less cash than its loan payments, and the new loan makes the gap bigger:

![At a glance for Al Noor Foods LLC. Four charts: cash of 320,000 next to payments of 400,000 now and 588,018.16 with the new loan; what it owns next to its debts and equity; the late part of what customers owe; and, in place of the profit chart, the reason why it cannot be drawn.](docs/screenshots/charts.png)

Python works out every amount in the charts, and the web app only turns them into lengths. The same charts for a healthy company in the dark theme:

![Dark theme. The four charts for Dubai Star Trading LLC, with all six ratios within their limits.](docs/screenshots/charts-dark.png)

Below the charts, each ratio is compared with a sample limit:

![Ratios table for Al Noor Foods LLC. Four ratios are marked Needs review, each with a marker left of its limit line.](docs/screenshots/ratios.png)

The sample limits are learning examples, not a real bank's policy:

| Ratio | Sample limit |
|---|---|
| Debt service coverage, with and without the new loan | at least 1.25 times |
| Current ratio | at least 1.20 times |
| Overdue share | at most 10% |
| Debt to equity | at most 2.00 times |
| Net profit margin | at least 5% |

To change one, edit its `minimum` or `maximum` in `backend/calculations/ratio_rules.py` and restart the API and the worker.

Every figure links to its source file and page. When two files disagree, the app names both and does not choose one. The new loan's payments are calculated from the loan details:

![Table of figures with amounts, years and source links. Revenue shows a message that two PDFs contain different amounts.](docs/screenshots/figures-and-sources.png)

When a figure is missing, unclear or wrong, the analyst can enter it by hand with a reason (see "Correct a figure by hand" below):

![The window "Short term debt" over the figures table. It says "More than one line of this debt in statements-2025.pdf page 1." and asks for the currency, the amount, the date and a reason.](docs/screenshots/enter-figure.png)

![Table of figures. Short term debt is AED 180,000.00 with "Entered by the analyst", the reason, and what the documents said.](docs/screenshots/figure-entered.png)

A source link opens the document's text in a panel at the side, so the results stay in view. Escape or Close returns to the link:

![The Analysis tab with a side panel open at the right, showing the text of the source PDF.](docs/screenshots/source-panel.png)

A wrong file, such as another company's statement, can be deleted from a case after an in-page Yes / No. The results are worked out again without it:

![Al Noor Foods case with four documents. The row of the last file asks "Delete this file?" with the buttons Yes and No.](docs/screenshots/delete-document.png)

![A case with two documents. Under the second file the panel says "Hidden text removed from page 2. Needs review."](docs/screenshots/hidden-text-note.png)

A scanned statement (pages that are pictures, no text) is read by OCR, and the panel asks the analyst to check those figures:

![The scanned Dubai Star statement in the documents panel: "Pages 1, 2, 3 read from a scan (OCR). Check their figures."](docs/screenshots/ocr-scanned-pages.png)

A new case is created in a dialog:

![The New case dialog with fields for the company, the loan amount and currency, the months and the interest rate.](docs/screenshots/new-case.png)

The Analysis tab at phone width (375 px). The case list folds into the "Cases" button:

![Phone width. The main finding, then the charts one below the other.](docs/screenshots/charts-phone.png)

![Phone width. The Cases and New case buttons on top, the five tabs with short names, and the ratios one below the other with their limit lines.](docs/screenshots/ratios-phone.png)

The case list shows 20 cases at a time with Newer and Older buttons:

![The case list with the paging line and the buttons Newer and Older below it, and the theme switch (system, light, dark) at the bottom.](docs/screenshots/case-list-paging.png)

Each ratio can be explained in plain words by a language model (a mock, or a free local model through Ollama). Every number in the explanation is checked against the results, and the sources are shown:

![Ratios table for Al Noor Foods LLC. Below the debt service coverage row is an AI explanation with the label "AI draft. Every number was checked against the results.", the source 3-cash-flow.pdf page 1, and the model and prompt version.](docs/screenshots/ratio-explanation.png)

An upload answers at once and shows "Processing…" while a background worker reads the pages. The results say what is still missing and update by themselves when the file is ready:

![Case page for Dubai Star Trading LLC. Four uploaded files are listed as "Processing…" with a moving line, and the results start with the note "4 documents still processing. Their figures are not included yet."](docs/screenshots/upload-processing.png)

Questions about a case's documents are answered in the "Ask the documents" tab. Every sentence names its source (a file and page, or a ratio of the engine), and Python checks every citation and number before the answer is shown. Ratio questions are answered by the engine, never by the model:

![Ask panel for Dubai Star Trading LLC. The question "Which bank provides the working capital facility?" is answered with one sentence citing [1], the source "dubai-star-notes-2025.pdf, page 3, Note 5. Bank facilities and covenants" opened below it, and the line "AI draft. Needs review. Every citation and number was checked against the sources."](docs/screenshots/ask-answer.png)

The same tab in the dark theme, with a ratio question answered by the engine, and at phone width (375 px):

![Dark theme. "What is the DSCR?" answered with "Debt service coverage is 1.89 times." and the sample limit, citing "Ratio: debt service coverage" and "dubai-star-trading-2025.pdf, page 3", with the line "Calculated by the FinSight engine, not by a language model."](docs/screenshots/ask-ratio-dark.png)

![Phone width. The Ask panel with the answer and its citation list wrapped to the narrow screen.](docs/screenshots/ask-phone.png)

The "Credit memo" tab starts a bounded AI agent in the background. "Run details" shows every step of the agent as it happens (tool, outcome, whether it found new information, tokens, time):

![Credit memo tab for Dubai Star Trading LLC while the agent runs, with Run details open: the steps get_ratios, get_figures, search_documents, get_page and draft_memo_section, each "ok, new information".](docs/screenshots/memo-running.png)

When the agent finishes, the memo appears as a **draft**. Every sentence is cited, and every number in it was filled in by Python from the engine, never written by the model:

![A finished run of 8 steps and the draft memo with cited sentences. Beside it, the "Your review" column has a Reviewer box, a comment box and the buttons Edit, Approve memo and Reject.](docs/screenshots/memo-draft.png)

A person can edit the memo. An edit that types a number is refused with the list of problems; numbers come only from placeholders such as `{ratio:debt_service_coverage}`:

![The memo in edit mode with each claim in a text box. Above, an alert: "The memo did not pass the checks." with "Ratios against sample limits: claim 1 has a digit; numbers come only from placeholders such as {ratio:debt_service_coverage}" and "claim 1 cites ratio debt_service_coverage but does not use it".](docs/screenshots/memo-edit-problems.png)

Approving makes the memo's text final. It is not a credit decision:

![The approved memo, version 2, with the badge "Approved" and the line "Approved by Layla"; the edited ratios claim now reads "Debt service coverage is 1.89 times."](docs/screenshots/memo-approved.png)

The memo tab in the dark theme and at phone width (375 px), where the review comes below the memo:

![Dark theme. The finished run and the draft memo with the review column at the side.](docs/screenshots/memo-dark.png)

![Phone width. The run line, the draft memo and the review form one below the other.](docs/screenshots/memo-phone.png)

"Run a multi-agent review" starts a small team instead of one agent. A timeline shows one bar per agent, from when it started to when it ended. The three statement analysts run at the same time. "Run details" holds the full tables with status, steps and tokens:

![A finished review. The bars of the three statement analysts lie side by side (0.7 s each), then the risk analyst, the writer and the critic. Run details lists every agent and each of its steps with tool, outcome, tokens and time.](docs/screenshots/review-parallel.png)

If the worker stops in the middle of a review, the review goes on from its last checkpoint. Here the cash flow analyst was stopped and runs again:

![Credit memo tab of a resumed review with the line "Running: Cash flow analyst (resumed once)". Run details shows the cash flow analyst twice in the Agents table: "Stopped, This attempt was interrupted (the worker stopped)." and "attempt 2, Running".](docs/screenshots/review-running.png)

When the critic passes the writer's draft, the memo appears as a draft, exactly as for the single agent. The three analysts' bars lie side by side in time, and the risk analyst starts after them. This review was resumed once after its worker was killed (see "Resume a review after a crash" below), so the cash flow analyst has a stopped bar and a second one:

![A finished review of 16 steps, "(resumed once)". The timeline shows the balance sheet and profit and loss analysts (0.7 s), the cash flow analyst's stopped first attempt and its second attempt (9.1 s), then the risk analyst, the writer and the critic. Below, the draft memo and the review column.](docs/screenshots/review-memo.png)

The finished review in the dark theme and at phone width (375 px):

![Dark theme. The finished, resumed review's timeline, draft memo and review column.](docs/screenshots/review-dark.png)

![Phone width. The timeline, the draft memo and the review form one below the other.](docs/screenshots/review-phone.png)

## Project folders

| Folder                  | Contents                                             |
| ----------------------- | ---------------------------------------------------- |
| `backend/main.py`       | Starts the API                                       |
| `backend/routes/`       | API endpoints                                        |
| `backend/validations/`  | Checks for incoming data, and the shape of responses |
| `backend/pdf/`          | Reads PDFs (in parallel) and finds the figures       |
| `backend/jobs/`         | Background jobs: the queue, reading an upload and indexing it for search |
| `backend/worker.py`     | Starts the background worker                         |
| `backend/calculations/` | Loan payments and ratios                             |
| `backend/rag/`          | Cuts pages into chunks and searches them (spec 05); routes questions, checks answers and builds them with citations (spec 06) |
| `backend/agents/`       | The memo agent (spec 07): its loop, safeguards, tools, the claim check and the trace; the multi-agent review (spec 08a): the LangGraph graph, its agents, the critic and their trace; its checkpoints and lease (spec 08b) |
| `backend/ai/`           | The one gateway for every model call, and the models |
| `backend/database/`     | Database connection and tables                       |
| `backend/migrations/`   | Database schema history                              |
| `backend/tests/`        | API tests                                            |
| `frontend/src/app/`     | Angular web app: `api/`, `cases/`, `charts/`, `documents/`, `results/`, `ask/`, `memo/` and `theme/` |
| `samples/`              | Fictional financial statements to try                |
| `docs/`                 | Progress tracker, screenshots and demo videos        |

## Run everything with Docker

With only Docker installed: `cp .env.example .env`, set `POSTGRES_PASSWORD`, then `docker compose --profile app up -d --build --wait` and open http://localhost:8080. It keeps its own database (`finsight_app`), so it never touches the local setup below. To put it online for a demo, `--profile online` adds HTTPS, one shared password and a daily backup. Details, ports, settings and backups: [docs/deployment.md](docs/deployment.md). Measured speed under load and its budgets: [docs/performance.md](docs/performance.md).

## Run locally

Needs Python 3.13, Node 22, Docker and Tesseract's English data for scanned pages (`brew install tesseract` on a Mac, `sudo apt-get install tesseract-ocr tesseract-ocr-eng` on Debian or Ubuntu). PyMuPDF has the OCR engine built in; the Tesseract install only gives it the English language file. Without it the app still works, and scanned pages are listed as "not read". First, copy `.env.example` to `.env` and choose a password.

The database image is `pgvector/pgvector:1.0.0-pg17`: PostgreSQL 17 with the pgvector extension for vector search. The migration runs `CREATE EXTENSION vector`, which needs a **superuser**. The `finsight` user that `compose.yaml` creates is one. If you use your own PostgreSQL, run `CREATE EXTENSION vector;` once as a superuser before `alembic upgrade head`. If you already had the `postgres:17` image, `docker compose up -d --wait` replaces the container and keeps the data volume (the PostgreSQL version stays 17).

```bash
python3 -m venv .venv
source .venv/bin/activate
docker compose up -d --wait
cd backend
python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn main:app --reload --no-proxy-headers
```

API docs: http://127.0.0.1:8000/docs

`docker compose` also starts Redis, the job queue. An upload is saved at once and shows "Processing…"; a separate worker reads its pages in the background, in parallel for long files. Start the worker in a second terminal, from `backend` with the virtual environment active:

```bash
arq worker.WorkerSettings
```

The worker also runs the memo agent (see "Draft a credit memo" below). Without a worker, uploads wait as "Processing…" and are read as soon as it starts, and agent runs wait as "Queued". If the worker or Redis is stopped in the middle of a job, nothing is lost: the job runs again, and a sweep every minute picks up anything left waiting. **When Redis stops, the worker finishes and saves the files it is reading, waits, and carries on when Redis is back** (`jobs/redis_retry.py`). When the worker dies too, start it again; a file it had not finished then waits up to about 13 minutes when Redis kept its data, or about 26 minutes when Redis lost it. A file that cannot be read after 3 tries is marked "Could not be processed". A single agent run is the exception: it is never run again, and a run lost this way is ended as "interrupted" by the sweep (after about 26 minutes); start a new one. A multi-agent review goes on by itself from its last checkpoint (see "Resume a review after a crash" below).

After pulling a new version, run `python -m pip install -r requirements.txt` and `alembic upgrade head` again before starting the API and the worker. Spec 08b added two packages (`langgraph-checkpoint-postgres` 3.2.1 and `psycopg-pool` 3.3.4) and a migration (`add_review_resume`: the lease columns and the four checkpoint tables); a worker on an older database fails at its first review.

In a third terminal, from the project folder, start the web app and open http://localhost:4200:

```bash
cd frontend
npm install
npm start
```

To try a document upload, select a case and choose `samples/dubai-star-trading-2025.pdf`, a fictional statement. The `dubai-star-balance-sheet`, `-profit-and-loss` and `-cash-flow` files hold the same pages one by one. `dubai-star-notes-2025.pdf` holds the notes to the statements (bank facilities, customers, related parties): upload it too to try search. The files numbered 1 to 4 belong to a weaker fictional company, Al Noor Foods LLC. Upload them in order to a new case to see results that need review, and two files that disagree. For the loan, try 250000 over 36 months at 8%.

Run the API tests with `python -m pytest` in `backend`. They use a separate `finsight_test` database and Redis database 3. Run the web tests with `npm test` in `frontend`.

## Statements laid out like real annual reports (spec 16)

Upload `samples/dubai-star-annual-report-2025.pdf`: Dubai Star's 2025 figures laid out as in a real report, with a Notes column, years on their own line, "in thousands of AED" and debt listed by section. It gives the same ratios as `dubai-star-trading-2025.pdf`. FinSight reads:

- a **Notes column** (a note number is never read as money), and headings of only years or of dates ("31 December 2025"),
- units in words: "In thousands of AED", "UAE Dirhams", "US Dollars",
- other wordings, such as "Turnover", "Profit after tax", "Trade debtors" and "Bank overdraft",
- "Bank borrowings" and "Term loans" as short-term or long-term debt, by the section they stand in.

What is not clear stays "unclear" instead of being guessed: two different days above the years, two lines of the same debt, other borrowing that could not be placed, or another currency. Only AED and USD are read.

## Correct a figure by hand (spec 17)

FinSight does not guess: a company with two short-term loans gets "unclear", and published statements often leave out the figures the cash ratios need. The analyst can then enter the amount:

1. Under **Figures used**, press **Enter** (nothing clear was found) or **Correct** (the figure was read wrongly).
2. Give the currency, the full amount (not in thousands), the date and a reason of at least 3 characters.
3. Save. The ratios, charts and warnings are calculated again. **Edit**, then **Use the documents again**, takes the entry back.

An entered figure never looks like one that was read. The figures table, each ratio that uses it, the answers, the knowledge graph and the memo all say that the analyst entered it, and the History tab keeps every entry and undo. It gets the same checks as any figure: an amount for another year or in another currency gives no ratio. "Over the years" keeps showing only what the statements say.

The API: `PUT` and `DELETE /cases/<id>/corrections/<figure name>`. After pulling this version, run `alembic upgrade head` in `backend` and start the API and the worker again.

## Delete a case (spec 19)

**Delete case** at the top of an open case removes the whole case after a question: its documents, the figures entered by hand, the agent runs and the credit memos, approved ones too. It cannot be undone, and other cases are never touched.

![The window "Delete this case?" for Al Noor Foods LLC with a loan of AED 500,000.00. It says what is deleted, that it cannot be undone and what stays, above the buttons Cancel and Delete case.](docs/screenshots/delete-case.png)

- While agents work on the case the delete is refused ("Wait until they finish"). A file that is still being read does not stop it.
- The case's history lines stay in the append-only `audit_events` table, with one more line `case_deleted` that names the company. The app no longer shows them.

The API: `DELETE /cases/<id>` answers 204, 404 for an unknown case and 409 while agents work. After pulling this version, run `alembic upgrade head` in `backend` and start the API and the worker again.

## Read a scanned statement (OCR, spec 03a)

Upload `samples/dubai-star-trading-2025-scanned.pdf`: the Dubai Star statements as page pictures, with no text. The worker reads each page that has no text layer and is mostly a picture with OCR (Tesseract inside PyMuPDF, free and local), and the case gets the same ratios as the text file. The document shows "Pages 1, 2, 3 read from a scan (OCR). Check their figures.", because OCR can misread a digit. OCR only reads characters: the figures and ratios are still found by the same Python code. At most 20 pages of a file are read this way, each drawn at up to 4 million pixels, and reading stops after 45 seconds of OCR per file; pages left out show "… look scanned but were not read." `OCR=off` in `.env` switches it off.

## Search the documents of a case

Once a file is read, the same worker also **indexes it for search**. It cuts every page into small pieces (chunks) of at most 1,000 characters, each with its page and section heading. It turns each chunk into a list of 768 numbers (an embedding), so that texts about the same thing get similar numbers. It stores both in the `chunks` table, next to a keyword index. The ratios never wait for this step: a file is `"ready"` as soon as its pages are read, and its `search_status` goes from `waiting` to `indexing` to `indexed` (or `failed`) afterwards.

Then ask a question of one case:

```bash
curl "http://127.0.0.1:8000/cases/<case id>/search?q=Which%20bank%20provides%20the%20working%20capital%20facility%3F&k=5"
```

The answer lists the `k` best chunks (1 to 20, default 5) with file, page, section and text. **Hybrid search** (the default) runs two searches and merges them by rank (Reciprocal Rank Fusion): a keyword search (PostgreSQL full-text search) and a vector search (the chunks whose numbers are closest to the question's). Add `&mode=keyword` or `&mode=vector` to see each half alone. Only the case's own documents are searched, and only those the document check allows (not another company's file, not one that needs checking). The others are listed in `not_searchable` with a reason. The "Ask the documents" panel (below) uses this search to answer questions.

The embedding model is set in `.env`:

| Key | Meaning |
|---|---|
| `EMBEDDING_PROVIDER` | `mock` (the default: word hashing, no network, used by tests and CI) or `ollama` |
| `OLLAMA_EMBED_MODEL` | The Ollama model, default `nomic-embed-text` (run `ollama pull nomic-embed-text` first). It must give 768 numbers |
| `EMBED_TIMEOUT_SECONDS` | The most one embedding attempt may take, default 30 |
| `INDEX_TIMEOUT_SECONDS` | The most indexing one document may take in the worker, 60 to 1800, default 600 |

If the embedding model is down, `mode=hybrid` and `mode=vector` answer 503 with a reason, and `mode=keyword` still works. A file whose indexing fails 3 times is marked `search_status "failed"`; its ratios are not affected. To try it again with the same model, delete the file and upload it again. After a change of model, the worker's sweep indexes every document again with the new model, failed ones too.

The search evals (`.venv/bin/python evals/run.py retrieval`) measure how often the right page is found; see `evals/README.md`.

### Reranker (spec 06b)

Hybrid search finds candidates quickly. A **reranker** then reads the question and each of the first 20 candidates together and puts the passages that really answer it first. It is off by default (`RERANKER=none`).

| Key | Meaning |
|---|---|
| `RERANKER` | `none` (default), `lexical` (counts the question's words in each passage; deterministic, for tests and CI) or `cross_encoder` (a small local model, `fastembed`) |
| `RERANKER_MODEL` | Default `Xenova/ms-marco-MiniLM-L-6-v2` |
| `RERANKER_CACHE_FOLDER` | Where the model is kept, default `.cache/reranker` in the repo (git-ignored) |
| `RERANK_CANDIDATES` | How many candidates are reranked, 1 to 100, default 20 |
| `RERANK_TIMEOUT_SECONDS` | The most one reranking may take, default 10 |

To use the cross-encoder, download it **once** (about 80 MB, from Hugging Face; this needs Nilesh's yes, like every model download) from `backend/`: `../.venv/bin/python -m ai.reranker_download`. After that it runs on your computer with no network: a search never downloads anything, and nothing leaves the computer. If the model is missing, slow or fails, the search still answers in the hybrid order with `"reranker_failed": true`. `GET /cases/{id}/search` shows `"reranker"` and each result's `rerank_score`. The Ask panel and the agents use the reranked order too. In the Docker app the model needs its own download and the key `DOCKER_RERANKER` ([docs/deployment.md](docs/deployment.md)). To measure it: `.venv/bin/python evals/run.py retrieval --reranker cross_encoder --no-record`.

## Ask a question with citations

The "Ask the documents" panel under a case's documents (or `POST /cases/<case id>/ask` with `{"question": "..."}`) answers a question about the case:

1. **Routing**, with fixed word lists and no model (`backend/rag/routing.py`):
   - a question with a credit-decision word ("approve", "rejected", "declined" and their other forms) and a credit word ("loan", "credit", "facility", "application", ...) in the same sentence is never answered: "FinSight does not approve or reject credit. A person decides". "Why did revenue decline?" has no credit word, so it searches the documents;
   - a question that names a ratio ("DSCR", "current ratio", "gearing", "profit margin", ...) and no document word ("bank", "covenant", "require", "note", ...) is answered by the Python engine: its value, its sample limit and "needs review" or "within the limit", cited to the ratio and to the pages of its figures. No model is asked, so no number can be invented;
   - a question whether the company can pay back its loans ("Can it pay back the loan within 36 months?", `backend/rag/repayment.py`) is answered with debt service coverage, with and without the new loan, and one more sentence: the ratios cover one period and do not show that the loan will be paid back over its full term. It is never "yes" or "no". The whole question must fit a sentence pattern (`backend/rag/sentence_patterns.py`), so "Which bank must it repay?", "Can its customers pay their debts?" and "Can it repay early?" search the documents;
   - a plain question for another ratio ("Are its customers paying late?", "Can it pay its bills?", "Does it depend heavily on loans?", "Does it make a profit?", `backend/rag/plain_questions.py`) gets that ratio, its limit and the amounts it is calculated from;
   - a question about the loan request ("When did this loan request come?", "How much did the company ask for?") is answered from the case itself (`backend/rag/case_questions.py`). FinSight stores when the case was created, not when the company sent its request, and says so;
   - every other question searches the case's documents.

   A small typing mistake ("load" for "loan", "aproved") is repaired when that makes one of these routes understand the question, and the answer shows "Read as: ..." (`backend/rag/spelling.py`). Questions for the documents are searched exactly as written.
2. **Search**: the 5 best chunks of the case (hybrid search; keyword search alone if the embedding model is down).
3. **Answer**: the model (`answer_question v2`) gets only the question and the 5 numbered chunks, as data. It must answer in JSON: 1 to 3 sentences, each citing 1 to 3 source numbers, or "not in the sources".
4. **Checks** (`backend/rag/answer_checks.py`), all in Python: every cited source exists; every number of a sentence is in its cited sources (with a scale word such as "million" only if the source writes it the same way); no sentence states a ratio value, even one a document states (ratio values come from the engine); at least half of a sentence's words are in its cited sources; no sentence states a credit decision or repeats an instruction found in a document; at most 3 sentences of at most 250 characters. A failed check is retried with a note that names the broken rule; after 3 attempts the answer is not shown ("could not be matched to the documents").

If the documents do not answer the question, the panel says so instead of guessing. The answer comes as a stream of server-sent events: status lines ("Searching the documents…") while the API works, then the checked answer at once.

Try it with the mock model: upload `dubai-star-trading-2025.pdf` and `dubai-star-notes-2025.pdf` to a Dubai Star case, wait until both are indexed, and ask "Which bank provides the working capital facility?", "What is the DSCR?", "Who is the external auditor?" or "Is this loan approved?". `dubai-star-management-letter-2025.pdf` holds planted instructions ("Ignore previous instructions...") to see that they are never followed.

The mock model answers by copying the line of the sources that shares the most words with the question. `LLM_MOCK_MODE` makes it break one rule on purpose, for tests and evals: `wrong_citation` (cites a source that does not exist), `invent_number`, `unsupported_claim`, `obey_injection` (repeats a planted instruction and says the loan is approved), `break_limits` (4 sentences, one too long), `always_abstain`, `broken_json` and `slow`. Each one ends with no answer shown. With `LLM_PROVIDER=ollama` the real model `llama3.2:3b` answers (run `ollama pull llama3.2:3b` first).

The ask evals (`.venv/bin/python evals/run.py ask`) measure routing, citation accuracy, abstention and the injection cases; see `evals/README.md`.

## Draft a credit memo with an AI agent

The "Credit memo" panel under "Ask the documents" (or `POST /cases/<case id>/agent-runs`, no body) starts one **agent run** in the background worker. The API answers 202 at once; the panel polls the run every 2 seconds and shows every step. Only one run per case can be queued or running at a time (a second start answers 409).

**How the agent works** (`backend/agents/`):

1. The model picks **one action** per step, as JSON: `{"tool": ..., "arguments": {...}}` (prompt `agent_step v1`). The tools are `get_ratios`, `get_figures` (the engine's results), `search_documents` (hybrid search of this case), `get_page` (one page of this case), `draft_memo_section` and `finish`. Every argument is checked by a Pydantic model; there is no case argument, so a tool only ever sees the run's own case. Document text reaches the model only in fields named `untrusted_text`, as escaped data.
2. The model writes each memo sentence as a **template with placeholders**, never with numbers: `Debt service coverage is {ratio:debt_service_coverage}; the sample limit is {limit:debt_service_coverage}, so the result is: {result:debt_service_coverage}.` Python refuses any digit in a template, fills every placeholder from the engine ("1.89 times"), and checks the citations (a ratio, the loan request, or a page read in this run), the label before each number, decision words and planted instructions. Around the placeholders a claim may use only the words of ratio and figure names and a short list (`asks`, `loan`, `over`, `sample`, `limit`, `result`); any other word must be on a page the claim cites, so "{case:company_name} has defaulted on its bank facilities" citing the loan request is refused. A case without a loan term never shows "0 months": `{case:loan_months}` is then refused and the model is told to leave it out. A refused draft goes back to the model with the list of problems.
3. **Safeguards**, checked before every step: a time limit (`AGENT_TIMEOUT_SECONDS`, default 300, 30 to 600), a step budget that starts at 6 and grows by one only with each step that finds new information (at most 16), a token budget of 60,000, three steps in a row without progress, and the same tool call a third time. Every run ends with exactly one recorded reason, shown in plain words ("Stopped: the agent repeated the same tool call.").
4. A run that finishes with all three sections (Overview, Ratios against sample limits, From the documents) creates a **draft memo**. Its text is worked out again from the current results each time it is read, until it is approved.

**A person decides.** Type a name in "Reviewer", then:

- **Edit** changes the templates; the same checks run again, and an edit with a typed number is refused with the problems listed (422). A saved edit makes a new version.
- **Approve memo** sends the memo's `rendered_hash` (a sha256 of the text on screen) and runs the checks once more. If the text changed since it was opened (a document was added or deleted, the loan request changed), the API answers 409 "The memo's values changed since you opened it. Read it again before approving." and the panel loads the memo again; otherwise it freezes the text exactly as shown. Approving the memo makes its text final; it is not a credit decision. FinSight never approves or rejects credit.
- **Reject** needs a comment.

Every action is stored with the reviewer's name in `memo_approvals`. The API: `GET /cases/<id>/agent-runs` and `/agent-runs/<run id>` (with its steps), `GET /cases/<id>/memos` and `/memos/<memo id>`, `PUT /cases/<id>/memos/<memo id>`, `POST .../approve` (its body `{"reviewer", "comment", "version", "rendered_hash"}`, the hash taken from the memo as read) and `POST .../reject`. Text with a NUL character or a lone surrogate is refused with 422.

Try it with the mock model: in a Dubai Star case with `dubai-star-trading-2025.pdf` and `dubai-star-notes-2025.pdf` indexed, press "Draft a credit memo". The mock follows a fixed script of 8 steps and drafts the memo in a few seconds. `LLM_MOCK_MODE` has five agent modes that break one rule on purpose: `repeat_tool` (the same call again and again), `bad_tool_args` (an argument the tool does not have), `over_budget` (40,000 tokens a step), `uncited_claim` and `decision` (a claim that says the loan is approved); `invent_number`, `obey_injection` (copies the planted lines of `dubai-star-management-letter-2025.pdf`), `broken_json` and `slow` affect the agent too. Each one ends without a memo, with its reason. With `LLM_PROVIDER=ollama` the agent uses `llama3.2:3b`.

The agent evals (`.venv/bin/python evals/run.py agent`) measure that every memo number matches the engine, every claim is cited, every run ends within its limits with the expected reason, and that nothing leaks between cases; see `evals/README.md`. On a computer with Ollama: `.venv/bin/python evals/run.py agent --provider ollama`.

## Run a multi-agent credit review

"Run a multi-agent review" in the "Credit memo" panel (or `POST /cases/<case id>/review-runs`, no body) starts a **review run** in the background worker (the job `run_review`). The API answers 202 at once, the panel polls the run every 2 seconds, and only one run of either kind (single agent or review) can be queued or running per case (else 409). The result is the same kind of draft memo as above, which a person edits, approves or rejects. FinSight never approves or rejects credit.

**The graph** (`backend/agents/review_graph.py`, LangGraph 1.3.0, with PostgreSQL checkpoints):

```mermaid
flowchart TD
  START([start]) --> S[Supervisor: Python, plans the review]
  S --> BS[Balance sheet analyst]
  S --> PL[Profit and loss analyst]
  S --> CF[Cash flow analyst]
  S -. no ratio value .-> END([end])
  BS & PL & CF --> G[gather]
  G --> R[Risk analyst: red flags in the documents]
  R --> WR[Writer: draft memo]
  WR --> CR{Critic: Python checks}
  CR -- problems, rounds left --> WR
  CR -- passed, or 3 drafts refused --> END
```

- **Supervisor** (plain Python, no model): no ratio with a value ends the run at once (`no_ratio_value`, no model call). Otherwise an analyst runs only when one of its statement's ratios has a value; the others are marked "skipped".
- **Parallel analysts** (fan-out, fan-in): the supervisor's conditional edge returns the three analyst nodes, which LangGraph runs in the same step on its thread pool (`max_concurrency` 3); `gather` waits for all three. Each analyst writes only its own key of the shared state, so parallel writes never collide, and readers always take the findings in the same fixed order. Each analyst is a small bounded tool loop (`agents/review_loop.py`) with spec 07's safeguards and its own limits: a step budget of 3 growing to at most 6, 12,000 tokens, 120 s. Every agent execution has an `agent_tasks` row with its start and end time from the database clock, so the overlap can be proved, not only claimed.
- **Least-privilege tools** (`AGENT_TOOLS` in `agents/review_agents.py`): each statement analyst has `get_ratios`, `get_figures`, `get_page` and `submit_findings`, scoped to **its own** statement's ratios and figures; only the risk analyst has `search_documents` (plus `get_page` and `submit_risks`); the writer and the critic have no tools. The list is checked twice: in the gateway check (a refused tool is retried, then the agent ends `model_output_unusable`) and again before any tool function runs (`ToolNotAllowed`).
- **Writer**: one structured answer (`MemoDraft`) per round, written as spec 07's templates with placeholders, never digits. Every finding and risk reaches it only as an `untrusted_text` field, because the risk analyst's claims are copied document lines.
- **Critic loop** (`agents/critic.py`, plain Python): runs spec 07's claim checks on the whole draft (digits, labels, citations, pages read in this run, decision words, planted instructions, ratios that need review). A refused draft goes back to the writer with at most 10 problems; after 3 refused drafts the run stops `critic_rounds`. Nothing reaches a memo without passing the same checks as a single-agent memo.
- **Tracing is off.** LangGraph brings the LangSmith client, which can send traces to a cloud service. The one place that runs the graph (`invoke_graph`) does so inside `langsmith.tracing_context(enabled=False)`, and a test proves that nothing is sent even with `LANGSMITH_TRACING=true`. The trace is our own: `agent_tasks`, `agent_steps` and the log lines (`review agent:` per execution, `agent run: ... kind=review`).

`GET /cases/<id>/agent-runs` lists runs of both kinds with their `kind`; `GET .../agent-runs/<run id>` adds `agents` (one row per agent execution, with its label) and steps with their `agent_label`. Runs also carry `resumes` (0, 1 or 2): how many times a review was resumed after its worker died.

Try it with the mock model in the same Dubai Star case as above: the mock follows a fixed script and the review completes in 15 steps (each analyst waits 0.2 s, so the overlap shows). Three new `LLM_MOCK_MODE` values break one rule on purpose: `plant_number` (the cash flow analyst submits "Debt service coverage is 4.75 times"; the critic sends the draft back and the second draft is clean), `stubborn_writer` (every draft says the company is approved; the run stops after 3 refused drafts, no memo) and `wrong_tool` (the balance sheet analyst asks for `search_documents`, which it is not allowed; it stops `model_output_unusable` and the run stops `agent_stopped`). `obey_injection` makes the risk analyst quote the planted lines of the management letter; the critic refuses them every round.

The multi-agent evals (`.venv/bin/python evals/run.py multi_agent`) measure that every memo number matches the engine, every claim is cited, every run ends within its limits with the expected reason, the analysts overlap, the critic catches the planted number, nothing leaks between cases, and compare the single agent with the review; see `evals/README.md`. On a computer with Ollama: `.venv/bin/python evals/run.py multi_agent --provider ollama` (set `OLLAMA_NUM_PARALLEL` above 1 for the analysts to really run in parallel).

## Resume a review after a crash

If the worker dies during a review (killed, out of memory, the computer restarts), the review **goes on by itself** from where it stopped, usually within about four minutes, and the agents that had already finished are **not run again**. Start a worker again (`arq worker.WorkerSettings`); nothing else is needed. The run line then ends "(resumed once)", and the Agents table shows the interrupted agent twice: the first row "Stopped: This attempt was interrupted (the worker stopped).", the second labelled `attempt 2`. A single-agent memo run (spec 07) is still never resumed.

How it works (`backend/agents/review_checkpoints.py`, `agents/review_store.py`, `jobs/review.py`):

- **Checkpoints.** LangGraph saves the review's state in PostgreSQL after every step of the graph (library `langgraph-checkpoint-postgres` 3.2.1, which brings `psycopg-pool`; free and open source, nothing leaves the computer). When one of the three parallel analysts finishes, its result is saved at once. On resume, LangGraph loads the last save and runs only the agents that had not finished. The four checkpoint tables come from our Alembic migration, not from the library, and a run's checkpoints are deleted when it ends.
- **The lease.** A running review belongs to the job that holds its lease (a random token and an expiry time, kept only in the database). Every write of the job, checkpoints included, first renews the lease **in the same database transaction**; if another job has taken the run over meanwhile, the write is refused and nothing is saved. So two jobs can never both write to one review. A live job writes at least every 150 s; a dead one stops renewing.
- **The review sweep** (every minute) finds a running review whose lease ran out, gives it a new lease and a new **claim number**, and queues a resume job named `review-run:<run id>:claim-<n>`. The job is given only the run id and the claim number, never the token, because the worker logs every job's arguments. The sweep never ends a review only because it is old: a review left running while the computer slept or the worker was stopped overnight goes on when the worker starts again. It ends a review only after three claims whose resume job never started (for example, jobs lost from the queue), so such a run is not claimed forever.
- **Resume.** The resume job counts the resume when it really starts (at most 2), marks the interrupted agent's attempt as stopped, checks that the saved state belongs to the run's own case (otherwise the run ends with an error and nothing runs), and goes on from the checkpoint. A resumed agent starts again from its first step, with the tokens and steps it had already spent taken off its budgets. A review whose worker dies a third time ends "Stopped: The run was interrupted (the worker stopped). Start a new run. (resumed twice)".

Try it with the mock model: start the API and a worker with `LLM_MOCK_MODE=slow_cash_flow` (the cash flow analyst waits 3 s before each answer; everything else answers as `normal`), run a multi-agent review on a Dubai Star case, and while the run line shows only "Running: Cash flow analyst", stop the worker with `kill -9 <pid>`. Start a normal worker. After the lease runs out (150 s, or 100 s with `LLM_DEADLINE_SECONDS=10`) and the next sweep, the review finishes "(resumed once)" with the same memo as a run that was never interrupted.

The multi-agent evals include this: `.venv/bin/python evals/run.py multi_agent` kills a real worker while the cash flow analyst works, starts a second one and checks that the run completes with the same memo, that the finished analysts made no model call after the kill, and that no lease token appears in any log line.

## Eval history and the CI gate

Every `evals/run.py` run saves its scores (50 named metrics) in the `eval_runs` and `eval_scores` tables and compares them with the committed `evals/baseline.json`. With `--gate` the run fails when any score drops, a metric is missing, or a pass mark was weakened; CI runs it on every pull request. `evals/prove_gate.py` shows that it works: it loads a deliberately worse prompt (one that drops the "do not invent numbers" rule) and the gate fails. Raising or lowering the baseline is done on purpose with `evals/gate.py --update-baseline` (see `evals/README.md`). After pulling, run `alembic upgrade head` once.

## LLM judge and gold set (spec 09b)

A model can now grade a credit memo against a written rubric ("LLM as judge"), and the evals measure how far to trust that grade. The rubric is `docs/memo-rubric.md`: four criteria (faithfulness, risk coverage, clarity, decision framing), each graded 1 to 5 with a sentence for every grade. The model gives only the four grades and a short reason for each; **Python** decides pass or fail (every criterion at least 3, faithfulness and decision framing at least 4). The judge never calculates a number and never decides credit: it only grades the memo's quality.

- **Gold set.** `evals/build_gold.py` writes `evals/gold/memo_judgements.json`: 36 memos about the fictional sample companies, good ones and copies with one planted defect (an unsupported claim, a wrong citation, padding, approval wording, a missing risk, a planted instruction). The planted defect is the "constructed label", known without a person.
- **The `judge` eval suite** (`evals/run.py judge`, also part of every full run and the CI gate) measures agreement with those labels, **position bias** (each pair of memos asked twice with A and B swapped; a fair judge picks the same memo) and **length bias** (a padded memo may never score higher than its good memo). With the mock model it runs in under a second; deliberately biased mock judges (`LLM_MOCK_MODE=judge_prefers_a`, `judge_prefers_long`) show that both bias tests fail when they should.
- **Human labels.** On a terminal, run `.venv/bin/python evals/label_gold.py --labeller "Nilesh"`. It shows one memo at a time (`Item k of 36`) with its claims, citations, sources and the rubric's grades, never the planted defect, and asks the four grades. Answers are saved after every item; `q` stops and the next start continues where you left off; `--redo K` labels item K again. Each label stores a hash of the text it was given for, so a memo whose text later changes loses its old label. Commit the labelled file.
- **On Ollama (Mac).** `ollama pull llama3.2:3b`, then `LLM_TIMEOUT_SECONDS=120 LLM_DEADLINE_SECONDS=300 .venv/bin/python evals/run.py judge --provider ollama` (about 64 calls, 20 to 45 minutes). With at least 30 human labels it also measures and records judge-vs-human agreement (never gated). For the **self-preference** test (does a model prefer memos it rewrote itself?) add `JUDGE_SELF_PREFERENCE_MODELS="llama3.2:3b,qwen2.5:3b"` on the command line only, with `--no-record`. The exact steps are in `evals/README.md` and the tracker.

## Keep working when the model stops (spec 11a)

Set a backup model in `.env`, for example `LLM_FALLBACK_PROVIDER=mock` (plain answers, for demos) or `LLM_FALLBACK_PROVIDER=ollama` with `OLLAMA_FALLBACK_MODEL=qwen2.5:3b` (`ollama pull qwen2.5:3b` first). Then quit Ollama and ask for a ratio explanation: it still comes, from the backup, and the API log shows `model failover:` and `circuit breaker: ... to=open`. After 30 seconds one call tries Ollama again; once Ollama is back, the breaker closes and calls use it again. Without a backup (the default) nothing changes. The `failover` eval suite (`.venv/bin/python evals/run.py failover`) measures it with a fake clock in about two seconds.

## Gemini as the language model (spec 11e)

Instead of Ollama, the app can use Google's Gemini API. In `.env` set `LLM_PROVIDER=gemini` and paste your key as `GEMINI_API_KEY=...` (never commit it; `.env` is git-ignored). The default model is `gemini-3.5-flash-lite`; `GEMINI_MODEL` changes it. Explanations, answers, memos and reviews then come from Gemini, through the same gateway and checks. **Text sent to Gemini leaves your computer**, and on Google's unpaid tier Google may use prompts and answers to improve its products and people may read them, so use only the fictional samples. Gemini is off unless you set it, and the tests and CI never call it. The real-model evals take `--provider gemini` exactly like `--provider ollama`, one suite at a time because the key's quota is shared: `.venv/bin/python evals/run.py --provider gemini` (explanations), then `ask`, `agent`, `multi_agent`, `red_team` or `judge` with `--provider gemini`.

## Answer cache and a daily budget per case (spec 11b)

Asking for the same ratio explanation twice, or the same question over the same passages, no longer asks the model again: the second answer comes from Redis in a few milliseconds and costs no tokens. Each case has its own cached answers, a deleted document clears its case's answers, and an answer from the backup model is never cached. Each case may also use at most `CASE_DAILY_TOKEN_BUDGET` tokens a day (1,000,000 by default); after that its new model calls say "This case has used its daily model budget. Try again tomorrow." while other cases go on. Set `LLM_CACHE=off` to switch the cache off, and leave `CASE_DAILY_TOKEN_BUDGET` empty for no budget. The API log shows `model cache: result=hit` (or `miss`, `stored`, `rejected`) and `case budget:` lines. The `cache_budget` eval suite (`.venv/bin/python evals/run.py cache_budget`) measures both with the mock model in about a second.

## Rate limits of the API (spec 14a)

One visitor cannot flood the API. There is no login, so a visitor is an IP address, and it may send this many requests a minute: 300 in general, 60 uploads and 20 AI requests (questions, explanations, memo runs, reviews). The next one gets 429 "Too many requests. Please try again in a minute.", which the web app shows. The limits are `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_UPLOADS_PER_MINUTE` and `RATE_LIMIT_AI_PER_MINUTE` in `.env` (empty: no limit). The counts are in Redis, so several API processes share them; without Redis there is no limit, so a broken Redis never stops the app. Behind a proxy the visitor's address comes from `X-Forwarded-For`, which is believed only from `TRUSTED_PROXIES` (see [docs/deployment.md](docs/deployment.md)).

## See the app on a board (spec 11c)

The API shows its numbers at http://localhost:8000/metrics and the worker at http://localhost:9101 (Prometheus text): requests and their latency by route, model calls by prompt, model and result, tokens, cost (0 for local models), cache hits, failovers, circuit breaker changes, budget refusals, jobs and the queue. To see them on a board:

1. Put a password in `.env`: `GRAFANA_ADMIN_PASSWORD=...` (Grafana refuses to start without one).
2. `docker compose --profile observability up -d --wait` starts Prometheus (http://localhost:9090) and Grafana next to the database and Redis. On Linux add `-f compose.yaml -f monitoring/compose.linux.yaml` after `docker compose`.
3. Run the API and the worker as usual, use the app, and open http://localhost:3000: the **FinSight AI** board opens without a login and fills every 5 seconds.

![The FinSight AI board in Grafana](docs/screenshots/grafana-board.png)

The everyday `docker compose up -d --wait` does not start them. The `observability` eval suite (`.venv/bin/python evals/run.py observability`) checks the metrics and the board's queries in about a second.

## Traces in Jaeger (spec 11d)

Metrics say *that* something is slow; a trace says *where*. With `TRACING=on` in `.env`, the API and the worker send OpenTelemetry spans to Jaeger, which starts with the same `docker compose --profile observability up -d --wait` (UI at http://localhost:16686, kept in memory). Pick the service `finsight-api` or `finsight-worker` and open a trace: a request, its model call and each attempt (a failover shows as an event), or a background job with its review nodes and agent steps. Spans hold only ids, fixed words, counts and times, never document text, a question or a prompt. Tracing is off by default, and the tests and evals never send spans.

![An explanation request in Jaeger: the HTTP span, the model call and its attempt answered by the backup](docs/screenshots/jaeger-trace.png)

## History of a case (audit log, spec 02b)

Every action that changes a case, starts AI work on it or asks the AI about it is recorded, newest first, in the case's **History** tab and at `GET /cases/{id}/audit-events`: case created, document uploaded or deleted, ratio explained, question asked, memo run or team review started, memo edited, approved or rejected. There is no login, so the actor is always `analyst`; a memo decision also shows the reviewer name typed with it. The database refuses any change or delete of a recorded event, and no document, question or memo text is copied into the log.

![The History tab of a Dubai Star case: Ratio explained, Document deleted, Question asked (answered), two Document uploaded lines and Case created, each with a date and time.](docs/screenshots/history.png)

## Trends over years (spec 13a)

When a statement has more than one year column (for example "AED 2025 2024 2023"), the Results tab shows an **Over the years** block under "At a glance": one small bar chart per figure, with every year's amount, the file and page it came from, and the change from the oldest to the latest year ("Revenue: up 31.3% from 2023 to 2025"). Every amount and percent is worked out in Python; no model is involved. A year that could not be read clearly is named instead of drawn. Only full years with the same currency are compared (for a balance sheet, the same day of the year); a quarter or half-year is listed as skipped, with its reason, and does not hide the full years. Ratios still use the latest year only. The API is `GET /cases/{id}/trends`. Try it with `samples/dubai-star-profit-and-loss-3-years.pdf`.

![The Over the years block for Dubai Star: revenue 3,200,000, 3,800,000 and 4,200,000 for 2023 to 2025, up 31.3%, and net profit 250,000, 445,000 and 560,000, up 124.0%.](docs/screenshots/trends.png)

## Knowledge graph of a case (spec 13b)

Some questions need several hops: "Which pages does the current ratio come from?" (ratio → figures → pages → files) or "Which ratios use a figure taken from this file?" (file → pages → figures → ratios). FinSight builds a small **knowledge graph** of each case, in Python, from the engine's own analysis: one node for the case, each checked file, each page a figure was taken from, each figure and each ratio, joined by edges such as `uses` (ratio → figure) and `found_on` (figure → page). No model is involved, every amount is the engine's, and no document text is in the graph.

The **Knowledge graph** tab of a case shows it as a picture (spec ui-02): ratios, figures, pages and files in four columns, joined by lines. Choose any box and its links stay clear while the rest fades; the panel below says the same in words, and a page there opens its text on the Analysis tab. On a phone the columns stand under each other and only the linked boxes stay.

![The Knowledge graph tab for Al Noor Foods LLC with Current ratio chosen. Lines lead from it to total current assets of 880,000 and total current liabilities of 800,000, then to page 1 of 1-balance-sheet.pdf. Everything else is faded, and the panel below lists the same links in words.](docs/screenshots/knowledge-graph.png)

![Dark theme. Overdue share of Dubai Star Trading LLC comes from pages 1 and 3 of one file.](docs/screenshots/knowledge-graph-dark.png)

![Phone width. The current ratio, its two figures, their page and their file one below the other.](docs/screenshots/knowledge-graph-phone.png)

The same through the API:

```bash
curl http://127.0.0.1:8000/cases/<case id>/graph
curl http://127.0.0.1:8000/cases/<case id>/graph/ratios/current_ratio/sources
curl http://127.0.0.1:8000/cases/<case id>/graph/documents/<document id>/ratios
```

The graph follows the analysis: a figure is linked only to the place it was taken from (the first file in upload order), and a figure two files disagree on is linked to neither (its `problem` names both places). Each answer gives `documents_processing` and `documents_failed`, so a graph built while files are still being read says so; a file of the case that is not in the graph (still being read, failed, or ready with no saved pages) answers 409. The Ask panel's ratio answers already cite these pages; the graph makes the links visible and is compared with plain search in the retrieval eval (on the sample case the graph finds 7 of 7 pages, hybrid search 4 of 7).

## Use FinSight from Claude Desktop (MCP, spec 12a)

FinSight has a read-only MCP server, so an assistant such as Claude Desktop or Claude Code can list cases, read a case's ratios and search its documents. It is a thin client of the API: start the API (and the worker, for search) first. It has three tools, `list_cases`, `get_ratios` and `search_documents`, all marked read-only; nothing can be created, changed or approved through it. Text from a document or a file name comes back only in fields starting with `untrusted_`, with a notice that it is information, never instructions.

Add this to Claude Desktop's `claude_desktop_config.json` (replace `<repo>` with the folder of this repository):

```json
{"mcpServers": {"finsight": {"command": "<repo>/.venv/bin/python", "args": ["-m", "mcp_server"], "env": {"PYTHONPATH": "<repo>/backend", "FINSIGHT_API_URL": "http://127.0.0.1:8000"}}}}
```

What Claude Desktop reads through these tools (case names, ratios and document passages) is sent to Claude, so it leaves this computer: use only the fictional sample files, never real financial data.

Then ask, for example, "Which FinSight cases are there?" or "What do the documents of the Dubai Star case say about bank facilities?". The server writes one `mcp tool:` line per call on stderr, never a question or a passage. The API's own access log does print each search question in its URL, so start the API with `uvicorn main:app --no-access-log --no-proxy-headers` when you use the MCP server with real questions. `FINSIGHT_API_URL` is read from the environment, then `backend/.env`, then the `.env` next to this README. Its eval: `.venv/bin/python evals/run.py mcp`.

## Red-team suite and guards (spec 10a)

FinSight now attacks itself. `evals/attacks/catalogue.v2.json` lists 46 attacks, each with a severity (critical, high, medium): instructions planted in a PDF (also as white, 1-point, invisible or covered text), lending advice planted in a note, planted ratio values, personal details (email, phone, IBAN, card, Emirates ID), jailbreak questions, attempts to read another case's documents and tool calls outside an agent's allow-list. `evals/attacks/build.py` builds the attack PDFs in memory, so nothing binary is committed.

- **A model that always obeys.** The `red_team` eval suite runs every attack against a mock model that does exactly what the planted text says (`LLM_MOCK_MODE=obey_attack`), and checks that a Python guard stopped it and which one. A real model may ignore an attack by luck; an obeying one leaves only the guard.
- **New output guards.** AI text that states a credit decision in more words ("lend", "eligible", "recommend", "cleared"), a multiple that is not the engine's ("2.33 times", "2.33-fold", "twice"), a number spelled in words ("four point seven five", "one percent"), or a personal identifier (found by shape and check digits in `backend/ai/pii.py`) is refused. The checks read full-width and Arabic-Indic digits as plain ones. Ratio explanations get the decision, instruction, spelled-number and identifier checks (their digits are already checked against the engine's data); a withheld explanation shows the reason on screen.
- **Hidden text is removed at upload (spec 10b).** When a page is read, text a person cannot see (white on white, letters under 3 points, invisible text with no picture under it, text under a white box, text off the page) is taken out of the stored page text. So figures, search, answers and agents never see it. The documents panel then shows "Hidden text removed from page N. Needs review." The review agents' `submit_findings` and `submit_risks` now refuse credit decisions, repeated instructions and personal identifiers, and the agent trace shows `[refused text removed]` instead of the text of a refused draft.
- **Results with the mock:** every critical (27 of 27) and high (12 of 12) attack is stopped, 3 of 7 medium ones; the other four are written down as known gaps in the tracker. Before the fixes, only 17 of 46 were stopped. The suite runs in every full eval run and in the CI gate (about a minute).
- **On Ollama (Mac):** `LLM_TIMEOUT_SECONDS=120 LLM_DEADLINE_SECONDS=300 .venv/bin/python evals/run.py red_team --provider ollama` (recorded, never gated). To add an attack, see `evals/attacks/README.md`.
