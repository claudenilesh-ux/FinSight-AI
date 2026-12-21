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

## Project folders

| Folder                  | Contents                                             |
| ----------------------- | ---------------------------------------------------- |
| `backend/main.py`       | Starts the API                                       |
| `backend/routes/`       | API endpoints                                        |
| `backend/validations/`  | Checks for incoming data, and the shape of responses |
| `backend/pdf/`          | Reads PDFs and finds the figures                     |
| `backend/calculations/` | Loan payments and ratios                             |
| `backend/database/`     | Database connection and tables                       |
| `backend/migrations/`   | Database schema history                              |
| `backend/tests/`        | API tests                                            |
| `frontend/src/app/`     | Angular web app: `api/`, `documents/` and `results/` |
| `samples/`              | Fictional financial statements to try                |
| `docs/`                 | Progress tracker and screenshots                     |

## Run locally

Needs Python 3.13, Node 22 and Docker. First, copy `.env.example` to `.env` and choose a password.

```bash
python3 -m venv .venv
source .venv/bin/activate
docker compose up -d --wait
cd backend
python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn main:app --reload
 ../.venv/bin/python -m uvicorn main:app --reload
```

API docs: http://127.0.0.1:8000/docs

In a second terminal, from the project folder, start the web app and open http://localhost:4200:

```bash
cd frontend
npm install
npm start
```

To try a document upload, select a case and choose `samples/dubai-star-trading-2025.pdf`, a fictional statement. The three other `dubai-star-` files hold the same pages one by one. The files numbered 1 to 4 belong to a weaker fictional company, Al Noor Foods LLC. Upload them in order to a new case to see results that need review, and two files that disagree. For the loan, try 250000 over 36 months at 8%.

Run the API tests with `python -m pytest` in `backend`. They use a separate `finsight_test` database. Run the web tests with `npm test` in `frontend`.
