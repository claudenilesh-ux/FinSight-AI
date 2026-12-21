# The endpoints for cases: create one, list them, open one, and get its results.

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from calculations.loan import loan_payments
from calculations.ratios import analyse
from database.connection import DbSession
from database.tables import CaseRow, DocumentRow, PageRow
from pdf.figures import PageText
from validations.cases import Case, CaseCreate
from validations.results import Analysis

# A router is a group of endpoints. main.py adds it to the app.
router = APIRouter()


# Create a new case. 201 is the web code for "created".
# FastAPI fills in both inputs: new_case is the checked data the client sent,
# and session is our connection to the database.
@router.post("/cases", status_code=status.HTTP_201_CREATED, response_model=Case)
def create_case(new_case: CaseCreate, session: DbSession) -> CaseRow:
    # Turn the checked input into a database row.
    case = CaseRow(
        company_name=new_case.company_name,
        requested_amount=new_case.requested_amount,
        currency=new_case.currency,
        loan_months=new_case.loan_months,
        interest_rate=new_case.interest_rate,
    )
    # add() prepares the row. commit() really saves it.
    session.add(case)
    session.commit()
    return case


# Return the saved cases, newest first. ge and le are the smallest and largest limit
# the client may ask for ("greater or equal" and "less or equal").
@router.get("/cases", response_model=list[Case])
def list_cases(
    session: DbSession, limit: int = Query(default=50, ge=1, le=100)
) -> list[CaseRow]:
    """The newest cases first, never more than 100 at a time."""
    # Build the query first. desc() means newest first.
    query = select(CaseRow).order_by(CaseRow.created_at.desc(), CaseRow.id).limit(limit)
    # Then run it. scalars() gives us CaseRow objects.
    return list(session.scalars(query))


# Return one case. {case_id} in the address becomes the case_id input below.
@router.get("/cases/{case_id}", response_model=Case)
def get_case(case_id: UUID, session: DbSession) -> CaseRow:
    # Look the case up by its id. We get None if it does not exist.
    case = session.get(CaseRow, case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")
    return case


# Return the figures and ratios for one case.
@router.get("/cases/{case_id}/analysis")
def analyse_case(case_id: UUID, session: DbSession) -> Analysis:
    """Figures and ratios from all of the case's documents and the requested loan."""
    # Step 1: get the case. This stops with a 404 error if it does not exist.
    case = get_case(case_id, session)

    # Step 2: work out what the new loan costs.
    new_loan = loan_payments(
        case.requested_amount, case.currency, case.loan_months, case.interest_rate
    )

    # Step 3: get every page of every PDF in this case, oldest upload first.
    # join() connects each page with the document it belongs to.
    query = (
        select(DocumentRow.id, DocumentRow.filename, PageRow.page_number, PageRow.text)
        .join(PageRow, PageRow.document_id == DocumentRow.id)
        .where(DocumentRow.case_id == case_id)
        .order_by(DocumentRow.uploaded_at, DocumentRow.id, PageRow.page_number)
    )
    pages = []
    for row in session.execute(query):
        page = PageText(
            document_id=row.id,
            filename=row.filename,
            page_number=row.page_number,
            text=row.text,
        )
        pages.append(page)

    # Step 4: find the figures and calculate the ratios.
    # We do this on every request, so the results are never out of date.
    return analyse(pages, new_loan)
