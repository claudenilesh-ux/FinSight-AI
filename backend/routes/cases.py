# The endpoints for cases: create one, list them, open one, and get its results.

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select

from calculations.loan import loan_payments
from calculations.ratios import analyse
from checks.document_checks import check_document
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


# Return the saved cases, newest first. ge and le are the smallest and largest value
# the client may ask for ("greater or equal" and "less or equal").
# offset skips that many cases, so the web app can show one page at a time.
@router.get("/cases", response_model=list[Case])
def list_cases(
    session: DbSession,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> list[CaseRow]:
    """The newest cases first, never more than 100 at a time."""
    # Build the query first. desc() means newest first. The id breaks ties, so the
    # order is always the same and no case is skipped between pages.
    query = (
        select(CaseRow)
        .order_by(CaseRow.created_at.desc(), CaseRow.id)
        .offset(offset)
        .limit(limit)
    )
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


# Documents whose pages the worker has not read yet ("queued" or "processing").
UNFINISHED = ("queued", "processing")


# Count the unfinished documents of one case, so the screen can say they are missing.
def count_documents_processing(session: DbSession, case_id: UUID) -> int:
    query = (
        select(func.count())
        .select_from(DocumentRow)
        .where(DocumentRow.case_id == case_id)
        .where(DocumentRow.status.in_(UNFINISHED))
    )
    return session.scalar(query)


# Count the failed documents of one case, so the screen can say they are left out.
def count_documents_failed(session: DbSession, case_id: UUID) -> int:
    query = (
        select(func.count())
        .select_from(DocumentRow)
        .where(DocumentRow.case_id == case_id)
        .where(DocumentRow.status == "failed")
    )
    return session.scalar(query)


# Return the figures and ratios for one case.
@router.get("/cases/{case_id}/analysis")
def analyse_case(case_id: UUID, session: DbSession) -> Analysis:
    """Figures and ratios from the case's ready documents and the requested loan."""
    # Step 1: get the case. This stops with a 404 error if it does not exist.
    case = get_case(case_id, session)

    # Step 2: work out what the new loan costs.
    new_loan = loan_payments(
        case.requested_amount, case.currency, case.loan_months, case.interest_rate
    )

    # Step 3: get every page of every ready PDF in this case, oldest upload first.
    # join() connects each page with the document it belongs to.
    # Documents that are still being read, or that failed, are left out.
    query = (
        select(DocumentRow.id, DocumentRow.filename, PageRow.page_number, PageRow.text)
        .join(PageRow, PageRow.document_id == DocumentRow.id)
        .where(DocumentRow.case_id == case_id)
        .where(DocumentRow.status == "ready")
        .order_by(DocumentRow.uploaded_at, DocumentRow.id, PageRow.page_number)
    )
    # Group the pages by document, so each document can be checked on its own.
    pages_by_document = {}
    filenames = {}
    for row in session.execute(query):
        page = PageText(
            document_id=row.id,
            filename=row.filename,
            page_number=row.page_number,
            text=row.text,
        )
        if row.id not in pages_by_document:
            pages_by_document[row.id] = []
            filenames[row.id] = row.filename
        pages_by_document[row.id].append(page)

    # Step 4: check each document. Only financial documents of this company are used.
    checks = []
    usable_pages = []
    for document_id, document_pages in pages_by_document.items():
        page_texts = []
        for page in document_pages:
            page_texts.append(page.text)
        check = check_document(
            document_id, filenames[document_id], page_texts, case.company_name
        )
        checks.append(check)
        if check.use_for_calculations:
            usable_pages.extend(document_pages)

    # Step 5: find the figures and calculate the ratios.
    # We do this on every request, so the results are never out of date.
    analysis = analyse(usable_pages, new_loan, checks)

    # Step 6: say how many documents are not included, and why:
    # still being read, or failed (an analyst must know a file was left out).
    analysis.documents_processing = count_documents_processing(session, case_id)
    analysis.documents_failed = count_documents_failed(session, case_id)
    return analysis
