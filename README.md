# FinSight-AI

FinSight AI

## Screenshots

All companies and figures are fictional.

Each ratio is compared with a sample limit. This weaker company has four results that need review:

![Case page for Al Noor Foods LLC. Debt service coverage with and without the new loan, current ratio and overdue share are marked Needs review, with four uploaded PDFs listed on the right.](docs/screenshots/ratios.png)

Every figure links to its source file and page. When two files disagree, the app names both and does not choose one. The new loan's payments are calculated from the loan details:

![Table of figures with amounts, years and source links. Revenue shows a message that two PDFs contain different amounts.](docs/screenshots/figures-and-sources.png)

A wrong file, such as another company's statement, can be deleted from a case after an in-page Yes / No. The results are worked out again without it:

![Al Noor Foods case with four documents. The Dubai Star cash flow is flagged as another company's file and its row asks "Delete this file? Yes / No".](docs/screenshots/delete-document.png)

The case list shows 20 cases at a time with Newer and Older buttons:

![Sidebar of the case list ending with "Cases 1 to 20" and the buttons Newer (disabled) and Older.](docs/screenshots/case-list-paging.png)

Each ratio can be explained in plain words by a language model (a mock, or a free local model through Ollama). Every number in the explanation is checked against the results, and the sources are shown:

![Current ratio row for Al Noor Foods LLC with an AI explanation below it, the label "AI draft. Every number was checked against the results.", the source 1-balance-sheet.pdf page 1, and the model and prompt version.](docs/screenshots/ratio-explanation.png)

An upload answers at once and shows "Processing…" while a background worker reads the pages. The results say what is still missing and update by themselves when the file is ready:

![Case page for Dubai Star Trading LLC. The uploaded balance sheet is listed as "Processing…", and the results start with the note "1 document still processing. Its figures are not included yet."](docs/screenshots/upload-processing.png)

Questions about a case's documents are answered in the "Ask the documents" panel. Every sentence names its source (a file and page, or a ratio of the engine), and Python checks every citation and number before the answer is shown. Ratio questions are answered by the engine, never by the model:

![Ask panel for Dubai Star Trading LLC. The question "Which bank provides the working capital facility?" is answered with one sentence citing [1], the source "dubai-star-notes-2025.pdf, page 3, Note 5. Bank facilities and covenants" opened below it, and the line "AI draft. Needs review. Every citation and number was checked against the sources."](docs/screenshots/ask-answer.png)

The same panel in the dark theme, with a ratio question answered by the engine, and at phone width (375 px):

![Dark theme. "What is the DSCR?" answered with "Debt service coverage is 1.89 times." and the sample limit, citing "Ratio: debt service coverage" and "dubai-star-trading-2025.pdf, page 3", with the line "Calculated by the FinSight engine, not by a language model."](docs/screenshots/ask-ratio-dark.png)

![Phone width. The Ask panel with the answer and its citation list wrapped to the narrow screen.](docs/screenshots/ask-phone.png)

The "Credit memo" panel starts a bounded AI agent in the background. Every step of the agent is shown as it happens (tool, outcome, whether it found new information, tokens, time):

![Credit memo panel for Dubai Star Trading LLC with the line "Running: step 4 of at most 10" and a table of four steps: get_ratios, get_figures, search_documents (4 passages with their files and pages) and get_page (dubai-star-notes-2025.pdf, page 3), each "ok, new information".](docs/screenshots/memo-running.png)

When the agent finishes, the memo appears as a **draft**. Every sentence is cited, and every number in it was filled in by Python from the engine, never written by the model:

![A finished run of 8 steps and the draft memo: Overview, Ratios against sample limits and From the documents, each sentence with citation numbers, the citations listed below each section, a Reviewer box and the buttons Edit, Approve memo and Reject.](docs/screenshots/memo-draft.png)

A person can edit the memo. An edit that types a number is refused with the list of problems; numbers come only from placeholders such as `{ratio:debt_service_coverage}`:

![The memo in edit mode with each claim in a text box. Above, an alert: "The memo did not pass the checks." with "Ratios against sample limits: claim 1 has a digit; numbers come only from placeholders such as {ratio:debt_service_coverage}" and "claim 1 cites ratio debt_service_coverage but does not use it".](docs/screenshots/memo-edit-problems.png)

Approving makes the memo's text final. It is not a credit decision:

![The approved memo, version 2, with the badge "Approved" and the line "Approved by Layla, 22 Dec 2026 14:00"; the edited ratios claim now reads "Debt service coverage is 1.89 times."](docs/screenshots/memo-approved.png)

The memo panel in the dark theme and at phone width (375 px), where the step table scrolls inside its own box:

![Dark theme. The finished run's step table and the draft memo.](docs/screenshots/memo-dark.png)

![Phone width. The run line, the step table cut at the right edge of its own scrolling box, and the draft memo wrapped to the narrow screen with the review buttons below.](docs/screenshots/memo-phone.png)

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
| `backend/agents/`       | The memo agent (spec 07): its loop, safeguards, tools, the claim check and the trace |
| `backend/ai/`           | The one gateway for every model call, and the models |
| `backend/database/`     | Database connection and tables                       |
| `backend/migrations/`   | Database schema history                              |
| `backend/tests/`        | API tests                                            |
| `frontend/src/app/`     | Angular web app: `api/`, `documents/`, `results/`, `ask/` and `memo/` |
| `samples/`              | Fictional financial statements to try                |
| `docs/`                 | Progress tracker and screenshots                     |

## Run locally

Needs Python 3.13, Node 22 and Docker. First, copy `.env.example` to `.env` and choose a password.

The database image is `pgvector/pgvector:1.0.0-pg17`: PostgreSQL 17 with the pgvector extension for vector search. The migration runs `CREATE EXTENSION vector`, which needs a **superuser**. The `finsight` user that `compose.yaml` creates is one. If you use your own PostgreSQL, run `CREATE EXTENSION vector;` once as a superuser before `alembic upgrade head`. If you already had the `postgres:17` image, `docker compose up -d --wait` replaces the container and keeps the data volume (the PostgreSQL version stays 17).

```bash
python3 -m venv .venv
source .venv/bin/activate
docker compose up -d --wait
cd backend
python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn main:app --reload
```

API docs: http://127.0.0.1:8000/docs

`docker compose` also starts Redis, the job queue. An upload is saved at once and shows "Processing…"; a separate worker reads its pages in the background, in parallel for long files. Start the worker in a second terminal, from `backend` with the virtual environment active:

```bash
arq worker.WorkerSettings
```

The worker also runs the memo agent (see "Draft a credit memo" below). Without a worker, uploads wait as "Processing…" and are read as soon as it starts, and agent runs wait as "Queued". If the worker or Redis is stopped in the middle of a job, nothing is lost: the job runs again, and a sweep every minute picks up anything left waiting. A file that cannot be read after 3 tries is marked "Could not be processed". An agent run is the exception: it is never run again, and a run lost this way is ended as "interrupted" by the sweep (after about 26 minutes); start a new one.

In a third terminal, from the project folder, start the web app and open http://localhost:4200:

```bash
cd frontend
npm install
npm start
```

To try a document upload, select a case and choose `samples/dubai-star-trading-2025.pdf`, a fictional statement. The `dubai-star-balance-sheet`, `-profit-and-loss` and `-cash-flow` files hold the same pages one by one. `dubai-star-notes-2025.pdf` holds the notes to the statements (bank facilities, customers, related parties): upload it too to try search. The files numbered 1 to 4 belong to a weaker fictional company, Al Noor Foods LLC. Upload them in order to a new case to see results that need review, and two files that disagree. For the loan, try 250000 over 36 months at 8%.

Run the API tests with `python -m pytest` in `backend`. They use a separate `finsight_test` database and Redis database 3. Run the web tests with `npm test` in `frontend`.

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

## Ask a question with citations

The "Ask the documents" panel under a case's documents (or `POST /cases/<case id>/ask` with `{"question": "..."}`) answers a question about the case:

1. **Routing**, with fixed word lists and no model (`backend/rag/routing.py`):
   - a question with a credit-decision word ("approve", "rejected", "declined" and their other forms) and a credit word ("loan", "credit", "facility", "application", ...) in the same sentence is never answered: "FinSight does not approve or reject credit. A person decides". "Why did revenue decline?" has no credit word, so it searches the documents;
   - a question that names a ratio ("DSCR", "current ratio", "gearing", "profit margin", ...) and no document word ("bank", "covenant", "require", "note", ...) is answered by the Python engine: its value, its sample limit and "needs review" or "within the limit", cited to the ratio and to the pages of its figures. No model is asked, so no number can be invented;
   - every other question searches the case's documents.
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
