# This is the starting point of the API. It creates the app and connects the routes.
#
# Where to find things:
#   routes/        the web addresses ("endpoints") the web app calls
#   validations/   the rules for data coming in and the shape of data going out
#   pdf/           opening PDFs and finding figures in their text
#   calculations/  loan payments and ratios
#   database/      the connection and the tables
#   migrations/    the history of table changes
#   tests/         the automated tests
#
# New to this project? Read the files in this order:
#   1. routes/cases.py              the simplest endpoints
#   2. validations/cases.py         the rules for a new case
#   3. database/tables.py           what we save
#   4. routes/documents.py          what happens when a PDF is uploaded
#   5. pdf/reader.py                how we get the text out of it
#   6. pdf/figures.py               how we find the figures in that text
#   7. calculations/ratios.py       how we turn the figures into results

from fastapi import FastAPI

from routes.cases import router as cases_router
from routes.documents import router as documents_router

# Create the web application. Uvicorn runs this "app" object.
app = FastAPI(
    title="FinSight AI",
    version="1.0.0"
)
# Add the endpoints from the routes folder.
app.include_router(cases_router)
app.include_router(documents_router)


# A quick way to check that the API is running.
@app.get("/health")
def health_check():
    return {"status": "ok", "service": "finsight-ai"}


# Shows which version of the API is running.
@app.get("/version")
def get_version():
    return {"version": "1.0.0", "stage": "dev"}
