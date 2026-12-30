# The endpoints for PDFs: upload one, list them, get the text of each page, delete one.
#
# An upload only checks the file and saves it. Reading the text of the pages is slow,
# so it runs later as a background job in the worker (jobs/documents.py, spec 04).

import hashlib
import logging
from pathlib import PurePath
from uuid import UUID, uuid4

import pymupdf
from fastapi import APIRouter, HTTPException, Response, UploadFile, status
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ai.cache import clear_case_cache
from analysis_cache import forget_analysis
from audit import record_event
from database.connection import DbSession
from database.tables import CaseRow, DocumentRow, PageRow
from jobs.queue import JobQueue
from pdf.reader import check_pdf, clean_text
from validations.documents import Document, Page

logger = logging.getLogger(__name__)

# The largest PDF we accept: 10 MB (10,485,760 bytes). The web app uses the same limit.
MAX_FILE_BYTES = 10 * 1024 * 1024
# A request holds the file plus a little extra: the form field names, the file name and
# the separators between parts. We allow 64 KB for that, so a file of exactly 10 MB fits.
# If a request is bigger than this, FastAPI stops reading it and answers 413.
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 64 * 1024
# The database rule that refuses the same file twice in one case.
SAME_FILE_CONSTRAINT = "uq_case_documents_case_file"
TOO_BIG = "The file is larger than 10 MB."
READ_LATER = "The PDF could not be read right now. Try again."

# A router is a group of endpoints. All addresses here start with this prefix.
router = APIRouter(prefix="/cases/{case_id}/documents", tags=["documents"])


# Used by several endpoints: answer 404 if the case does not exist.
def require_case(session: DbSession, case_id: UUID) -> None:
    if session.get(CaseRow, case_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")


# Get one document, but only if it belongs to the given case.
def find_document(session: DbSession, case_id: UUID, document_id: UUID) -> DocumentRow:
    document = session.get(DocumentRow, document_id)
    # A document id from another case must look exactly like one that does not exist.
    if document is None or document.case_id != case_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    return document


# True when the error is the "same file twice" rule. Any other refusal (such as a
# refused audit row) is not a duplicate and must not be shown as one (spec 02b, R2).
def is_same_file_error(error: IntegrityError) -> bool:
    diagnostics = getattr(error.orig, "diag", None)
    if diagnostics is None:
        return False
    return diagnostics.constraint_name == SAME_FILE_CONSTRAINT


# Get a safe name to show on the screen. We never use it as a path on disk.
def clean_filename(filename: str | None) -> str:
    if filename is None:
        return "document.pdf"
    # PurePath("folder/report.pdf").name is "report.pdf".
    name = clean_text(PurePath(filename).name)
    # The database column holds 255 characters.
    name = name[:255]
    if name == "":
        return "document.pdf"
    return name


# Upload one PDF to a case. 202 means "accepted, the work happens later":
# the document starts as "queued" and the worker reads its pages.
@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Document,
    max_body_size=MAX_REQUEST_BYTES,
)
def upload_document(
    case_id: UUID, file: UploadFile, session: DbSession, queue: JobQueue
) -> Document:
    require_case(session, case_id)

    # Step 1: read the file and run the quick checks. No page text is read here.
    # Read at most one byte more than the limit, which is enough to know it is too big.
    content = file.file.read(MAX_FILE_BYTES + 1)
    # The request limit above leaves room for the extra parts, so check the file itself.
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=TOO_BIG)
    try:
        # Opens the PDF and checks it: a PDF, no password, not damaged, 1 to 200 pages.
        check_pdf(content)
    except ValueError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error
    except (pymupdf.mupdf.FzErrorBase, RuntimeError) as error:
        # Not a damaged file (check_pdf already turned those into a ValueError):
        # the PDF library itself had a problem, for example it ran out of memory.
        # The file may be fine, so ask to try again. Only the error's name is
        # logged, never text from the file.
        logger.warning("PDF library error during upload: %s", type(error).__name__)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=READ_LATER
        ) from error

    # Step 2: prepare the row for the document. The page count and the pages without
    # text stay empty until the worker has read the pages.
    # The id is set here, so the audit event can name the document.
    document = DocumentRow(
        id=uuid4(),
        case_id=case_id,
        filename=clean_filename(file.filename),
        # A fingerprint of the file, so we notice when the same file is sent twice.
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        page_count=None,
        pages_without_text=[],
        pages_with_hidden_text=[],
        pages_read_by_ocr=[],
        pages_without_ocr=[],
        content=content,
        status="queued",
    )

    # Step 3: save it, together with its audit event (spec 02b).
    session.add(document)
    record_event(
        session, case_id, "document_uploaded", subject_id=document.id, detail=document.filename
    )
    try:
        session.flush()
        # Built before the commit: right after it, the case and its documents may be deleted.
        answer = Document.model_validate(document, from_attributes=True)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        # The database refused the row, because this case already has the same file.
        if is_same_file_error(error):
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="This file is already attached to the case."
            ) from error
        raise

    # Step 4: ask the worker to read it. Only after the commit, so the worker always
    # finds the row. If Redis is down, the document stays "queued" and the worker's
    # sweep picks it up later, so the upload still succeeds.
    queued = queue.enqueue_document(answer.id)
    if not queued:
        # The id only: never anything from the file.
        logger.warning("Document %s was saved but not queued.", answer.id)
    return answer


# List the documents of a case, oldest first.
@router.get("", response_model=list[Document])
def list_documents(case_id: UUID, session: DbSession) -> list[DocumentRow]:
    require_case(session, case_id)
    query = (
        select(DocumentRow)
        .where(DocumentRow.case_id == case_id)
        .order_by(DocumentRow.uploaded_at, DocumentRow.id)
    )
    return list(session.scalars(query))


# Return the text of every page of one document.
# A document that is not "ready" has no pages to show yet, so the answer is [].
@router.get("/{document_id}/pages", response_model=list[Page])
def list_pages(case_id: UUID, document_id: UUID, session: DbSession) -> list[PageRow]:
    document = find_document(session, case_id, document_id)
    if document.status != "ready":
        return []
    return document.pages


# Delete one document and its pages. 204 means "done, nothing to send back".
# The next analysis sees another document list, so it stops using the file at once.
@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(case_id: UUID, document_id: UUID, session: DbSession) -> Response:
    # Check the case first, then the document, so the error says what is missing.
    require_case(session, case_id)
    document = find_document(session, case_id, document_id)
    # The database deletes the pages too (ON DELETE CASCADE, see DocumentRow.pages).
    # This works in every status, even while the worker is reading the file: its save
    # then finds no document and gives up (jobs/documents.py).
    filename = document.filename
    deleted = session.execute(delete(DocumentRow).where(DocumentRow.id == document.id))
    # Two deletes at the same moment: only the first one removes the row. The second
    # finds nothing left, so it answers 404 and writes no event.
    if deleted.rowcount == 0:
        session.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
    record_event(session, case_id, "document_deleted", subject_id=document_id, detail=filename)
    session.commit()
    # Spec 11b: cached answers may hold the deleted file's text, so the case's cached
    # answers go too. Other cases' answers stay.
    clear_case_cache(str(case_id))
    # Spec 15a: and so does the saved analysis, which holds its figures.
    forget_analysis(case_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
