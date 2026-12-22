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
| `backend/ai/`           | The one gateway for every model call, and the models |
| `backend/database/`     | Database connection and tables                       |
| `backend/migrations/`   | Database schema history                              |
| `backend/tests/`        | API tests                                            |
| `frontend/src/app/`     | Angular web app: `api/`, `documents/`, `results/` and `ask/` |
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

Without a worker, uploads wait as "Processing…" and are read as soon as it starts. If the worker or Redis is stopped in the middle of a job, nothing is lost: the job runs again, and a sweep every minute picks up anything left waiting. A file that cannot be read after 3 tries is marked "Could not be processed".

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

