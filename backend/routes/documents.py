# The endpoints for PDFs: upload one, list them, get the text of each page, delete one.

import hashlib
from pathlib import PurePath
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from database.connection import DbSession
from database.tables import CaseRow, DocumentRow, PageRow
from pdf.reader import clean_text, extract_pages
from validations.documents import Document, Page

# The largest PDF we accept: 10 MB (10,485,760 bytes). The web app uses the same limit.
MAX_FILE_BYTES = 10 * 1024 * 1024
# A request holds the file plus a little extra: the form field names, the file name and
# the separators between parts. We allow 64 KB for that, so a file of exactly 10 MB fits.
# If a request is bigger than this, FastAPI stops reading it and answers 413.
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 64 * 1024
TOO_BIG = "The file is larger than 10 MB."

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


# Upload one PDF to a case.
@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=Document,
    max_body_size=MAX_REQUEST_BYTES,
)
def upload_document(case_id: UUID, file: UploadFile, session: DbSession) -> DocumentRow:
    require_case(session, case_id)

    # Step 1: read the file and get the text of each page.
    # Read at most one byte more than the limit, which is enough to know it is too big.
    content = file.file.read(MAX_FILE_BYTES + 1)
    # The request limit above leaves room for the extra parts, so check the file itself.
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=TOO_BIG)
    try:
        page_texts = extract_pages(content)
    except ValueError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error

    # Step 2: prepare one database row for each page. Page numbers start at 1.
    pages = []
    pages_without_text = []
    for page_number, text in enumerate(page_texts, start=1):
        pages.append(PageRow(page_number=page_number, text=text))
        # A page without text is probably a scanned picture.
        if text == "":
            pages_without_text.append(page_number)

    # Step 3: prepare the row for the document itself.
    document = DocumentRow(
        case_id=case_id,
        filename=clean_filename(file.filename),
        # A fingerprint of the file, so we notice when the same file is sent twice.
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        page_count=len(pages),
        pages_without_text=pages_without_text,
        content=content,
        pages=pages,
    )

    # Step 4: save it. This also saves the pages.
    session.add(document)
    try:
        session.commit()
    # The database refused the row, because this case already has the same file.
    except IntegrityError as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="This file is already attached to the case."
        ) from error
    return document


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
@router.get("/{document_id}/pages", response_model=list[Page])
def list_pages(case_id: UUID, document_id: UUID, session: DbSession) -> list[PageRow]:
    document = find_document(session, case_id, document_id)
    return document.pages


# Delete one document and its pages. 204 means "done, nothing to send back".
# The analysis is worked out on every request, so it stops using the file at once.
@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(case_id: UUID, document_id: UUID, session: DbSession) -> Response:
    # Check the case first, then the document, so the error says what is missing.
    require_case(session, case_id)
    document = find_document(session, case_id, document_id)
    # The pages go too: see cascade on DocumentRow.pages.
    session.delete(document)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
