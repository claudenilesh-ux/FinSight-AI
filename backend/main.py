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

app = FastAPI(
    title="FinSight AI",
    version="1.0.0"
)
app.include_router(documents_router)


class CaseCreate(BaseModel):
    """What the client sends to open a credit review case."""

    # Reject unknown fields, so a client cannot set server-owned values such as status.
    model_config = ConfigDict(extra="forbid")

    company_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    # Decimal, not float: money must stay exact.
    requested_amount: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]
    currency: Literal["AED", "USD"]


class Case(CaseCreate):
    """What the API returns: the client's fields plus the ones the server sets."""

    id: UUID
    status: Literal["draft"]
    created_at: datetime


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "finsight-ai"}


@app.get("/version")
def get_version():
    return {"version": "1.0.0", "stage": "dev"}


@app.post("/cases", status_code=status.HTTP_201_CREATED, response_model=Case)
def create_case(payload: CaseCreate, session: DbSession) -> CaseRow:
    case = CaseRow(**payload.model_dump())
    session.add(case)
    session.commit()
    return case


@app.get("/cases", response_model=list[Case])
def list_cases(
    session: DbSession, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[CaseRow]:
    """The newest cases first, never more than 100 at a time."""
    newest_first = select(CaseRow).order_by(CaseRow.created_at.desc(), CaseRow.id)
    return list(session.scalars(newest_first.limit(limit)))


@app.get("/cases/{case_id}", response_model=Case)
def get_case(case_id: UUID, session: DbSession) -> CaseRow:
    case = session.get(CaseRow, case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")
    return case


@app.get("/cases/{case_id}/analysis")
def analyse_case(case_id: UUID, session: DbSession) -> Analysis:
    """Figures and ratios from all of the case's documents together."""
    require_case(session, case_id)
    pages = (
        select(DocumentRow.id, DocumentRow.filename, PageRow.page_number, PageRow.text)
        .join(PageRow, PageRow.document_id == DocumentRow.id)
        .where(DocumentRow.case_id == case_id)
        .order_by(DocumentRow.uploaded_at, DocumentRow.id, PageRow.page_number)
    )
    # Worked out from the stored text on every request, so it can never be out of date.
    return analyse([PageText(*row) for row in session.execute(pages)])
