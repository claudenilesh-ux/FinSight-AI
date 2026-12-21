# This is the starting point of the API.
# It creates the app and defines the web addresses ("endpoints") for cases.

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from analysis import Analysis, PageText, analyse
from db import CaseRow, DbSession, DocumentRow, PageRow
from documents import require_case
from documents import router as documents_router

# Create the web application. Uvicorn runs this "app" object.
app = FastAPI(
    title="FinSight AI",
    version="1.0.0"
)
# Add the PDF endpoints, which live in documents.py.
app.include_router(documents_router)


# A Pydantic model describes the shape of some data and checks it for us.
# If the client sends wrong data, FastAPI answers with error 422 automatically.
class CaseCreate(BaseModel):
    """What the client sends to open a credit review case."""

    # Reject unknown fields, so a client cannot set server-owned values such as status.
    model_config = ConfigDict(extra="forbid")

    # Text of 1 to 200 characters. Spaces at the start and end are removed.
    company_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    # Decimal, not float: money must stay exact.
    requested_amount: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]
    # Only these two values are allowed.
    currency: Literal["AED", "USD"]


# Case has everything CaseCreate has, plus the three fields below.
class Case(CaseCreate):
    """What the API returns: the client's fields plus the ones the server sets."""

    id: UUID
    status: Literal["draft"]
    created_at: datetime


# A quick way to check that the API is running.
@app.get("/health")
def health_check():
    return {"status": "ok", "service": "finsight-ai"}


# Shows which version of the API is running.
@app.get("/version")
def get_version():
    return {"version": "1.0.0", "stage": "dev"}


# Create a new case. 201 is the web code for "created".
# FastAPI fills in both inputs: payload is the checked data the client sent,
# and session is our connection to the database.
@app.post("/cases", status_code=status.HTTP_201_CREATED, response_model=Case)
def create_case(payload: CaseCreate, session: DbSession) -> CaseRow:
    # Turn the checked input into a database row.
    case = CaseRow(**payload.model_dump())
    # add() prepares the row. commit() really saves it.
    session.add(case)
    session.commit()
    return case


# Return a list of saved cases. The client can ask for 1 to 100. The default is 50.
@app.get("/cases", response_model=list[Case])
def list_cases(
    session: DbSession, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[CaseRow]:
    """The newest cases first, never more than 100 at a time."""
    newest_first = select(CaseRow).order_by(CaseRow.created_at.desc(), CaseRow.id)
    return list(session.scalars(newest_first.limit(limit)))


# Return one case. {case_id} in the address becomes the case_id input below.
@app.get("/cases/{case_id}", response_model=Case)
def get_case(case_id: UUID, session: DbSession) -> CaseRow:
    # Look the case up by its id. We get None if it does not exist.
    case = session.get(CaseRow, case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")
    return case


# Return the figures and ratios for one case.
@app.get("/cases/{case_id}/analysis")
def analyse_case(case_id: UUID, session: DbSession) -> Analysis:
    """Figures and ratios from all of the case's documents together."""
    # Stop here with a 404 error if the case does not exist.
    require_case(session, case_id)
    # Build one database query: get every page of every PDF in this case,
    # in the order the files were uploaded.
    pages = (
        select(DocumentRow.id, DocumentRow.filename, PageRow.page_number, PageRow.text)
        .join(PageRow, PageRow.document_id == DocumentRow.id)
        .where(DocumentRow.case_id == case_id)
        .order_by(DocumentRow.uploaded_at, DocumentRow.id, PageRow.page_number)
    )
    # Worked out from the stored text on every request, so it can never be out of date.
    return analyse([PageText(*row) for row in session.execute(pages)])
