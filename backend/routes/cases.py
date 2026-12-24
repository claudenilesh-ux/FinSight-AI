# The endpoints for cases: create one, list them, open one, and get its results.

from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from audit import record_event
from calculations.loan import loan_payments
from calculations.ratios import analyse
from checks.document_checks import check_document
from database.connection import DbSession
from database.tables import CaseRow, DocumentRow, PageRow
from pdf.figures import PageText
from validations.cases import Case, CaseCreate
from validations.results import Analysis, DocumentCheck

# A router is a group of endpoints. main.py adds it to the app.
router = APIRouter()


# Create a new case. 201 is the web code for "created".
# FastAPI fills in both inputs: new_case is the checked data the client sent,
# and session is our connection to the database.
@router.post("/cases", status_code=status.HTTP_201_CREATED, response_model=Case)
def create_case(new_case: CaseCreate, session: DbSession) -> CaseRow:
    # Turn the checked input into a database row. The id is set here, so the audit
    # event below can name the case before anything is saved.
    case = CaseRow(
        id=uuid4(),
        company_name=new_case.company_name,
        requested_amount=new_case.requested_amount,
        currency=new_case.currency,
        loan_months=new_case.loan_months,
        interest_rate=new_case.interest_rate,
    )
    # add() prepares the row. commit() really saves it, together with its audit event.
    session.add(case)
    record_event(session, case.id, "case_created", subject_id=case.id)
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


# The documents of one case (id, filename and status), oldest upload first.
# The analysis reads this list once and decides everything from it. Reading the
# statuses twice could miss a document that turns "ready" in between (review R-7).
def list_case_documents(session: DbSession, case_id: UUID) -> list:
    query = (
        select(DocumentRow.id, DocumentRow.filename, DocumentRow.status)
        .where(DocumentRow.case_id == case_id)
        .order_by(DocumentRow.uploaded_at, DocumentRow.id)
    )
    return list(session.execute(query))


# The pages of the given documents, grouped by document id.
# Each document's pages are in page order.
def load_pages(session: DbSession, documents: list) -> dict:
    pages_by_document = {}
    filenames = {}
    for document in documents:
        pages_by_document[document.id] = []
        filenames[document.id] = document.filename
    if len(pages_by_document) == 0:
        return pages_by_document

    query = (
        select(PageRow.document_id, PageRow.page_number, PageRow.text)
        .where(PageRow.document_id.in_(list(pages_by_document)))
        .order_by(PageRow.document_id, PageRow.page_number)
    )
    for row in session.execute(query):
        page = PageText(
            document_id=row.document_id,
            filename=filenames[row.document_id],
            page_number=row.page_number,
            text=row.text,
        )
        pages_by_document[row.document_id].append(page)
    return pages_by_document


# The pages of a case that may be used for figures, and what was left out (spec 13a, R5).
@dataclass
class CasePages:
    # Pages of the ready documents that passed their check, in upload order.
    pages: list[PageText]
    # The check of every ready document with saved pages.
    checks: list[DocumentCheck]
    # Documents still being read, or that failed. They are left out but counted.
    documents_processing: int
    documents_failed: int


# Read the case's documents once, and keep the pages that may be used: ready documents
# of this company only. The analysis and the trends both use this, so excluded documents
# and other cases' documents never count (hard rule 5).
def usable_case_pages(session: DbSession, case: CaseRow) -> CasePages:
    # Sort the documents by status. Documents that are still being read, or that
    # failed, are left out but counted, so an analyst always knows a file is missing.
    ready_documents = []
    documents_processing = 0
    documents_failed = 0
    for document in list_case_documents(session, case.id):
        if document.status == "ready":
            ready_documents.append(document)
        elif document.status in UNFINISHED:
            documents_processing += 1
        elif document.status == "failed":
            documents_failed += 1

    # Get the pages of the ready documents only. A dict keeps the upload order.
    pages_by_document = load_pages(session, ready_documents)
    filenames = {}
    for document in ready_documents:
        filenames[document.id] = document.filename

    # Check each document. Only financial documents of this company are used.
    checks = []
    usable_pages = []
    for document_id, document_pages in pages_by_document.items():
        # A document with no saved pages has nothing to check (as before R-7).
        if len(document_pages) == 0:
            continue
        page_texts = []
        for page in document_pages:
            page_texts.append(page.text)
        check = check_document(
            document_id, filenames[document_id], page_texts, case.company_name
        )
        checks.append(check)
        if check.use_for_calculations:
            usable_pages.extend(document_pages)

    return CasePages(
        pages=usable_pages,
        checks=checks,
        documents_processing=documents_processing,
        documents_failed=documents_failed,
    )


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

    # Steps 3 and 4: read the case's documents once, and keep the usable pages.
    case_pages = usable_case_pages(session, case)

    # Step 5: find the figures and calculate the ratios.
    # We do this on every request, so the results are never out of date.
    analysis = analyse(case_pages.pages, new_loan, case_pages.checks)

    # Step 6: say how many documents are not included, and why:
    # still being read, or failed. These counts come from the same list as step 3.
    analysis.documents_processing = case_pages.documents_processing
    analysis.documents_failed = case_pages.documents_failed
    return analysis
