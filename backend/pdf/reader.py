# Opens a PDF safely and returns the text of each page.

from threading import Lock

import pymupdf

MAX_PAGES = 200

# The PDF library cannot read two files at the same time. A lock is like a key to a room:
# only one thread can hold it, and the others wait for their turn.
# Each process has its own lock, so the worker's process pool (pdf/parallel.py)
# reads several parts of a long file at the same time.
pdf_lock = Lock()

NOT_A_PDF = "The file is not a PDF."
PASSWORD = "The PDF is password protected."
DAMAGED = "The PDF is damaged and cannot be read."


# Remove characters that PostgreSQL cannot save.
def clean_text(text: str) -> str:
    return text.replace("\x00", "").encode("utf-8", "replace").decode()


# The text of one page, the same way everywhere (here and in pdf/parallel.py).
def page_text(page: pymupdf.Page) -> str:
    # sort=True reads from top to bottom and from left to right.
    text = page.get_text(sort=True)
    return clean_text(text).strip()


# Every real PDF starts with these characters. The file name alone proves nothing.
def require_pdf_start(content: bytes) -> None:
    if not content.startswith(b"%PDF-"):
        raise ValueError(NOT_A_PDF)


# Raise a ValueError when an opened PDF cannot be used.
def require_usable(pdf: pymupdf.Document) -> None:
    if pdf.needs_pass:
        raise ValueError(PASSWORD)
    if pdf.page_count < 1 or pdf.page_count > MAX_PAGES:
        raise ValueError(f"The PDF must have 1 to {MAX_PAGES} pages.")


# The quick check for an upload: open the PDF and return its page count,
# without reading any text. Raises a ValueError with a message for the user.
def check_pdf(content: bytes) -> int:
    require_pdf_start(content)

    # "with" gives the key back and closes the file by itself, even after an error.
    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                require_usable(pdf)
                return pdf.page_count
        except (pymupdf.FileDataError, pymupdf.mupdf.FzErrorBase) as error:
            raise ValueError(DAMAGED) from error


# Return a list with the text of each page.
# If the file cannot be used, raise a ValueError with a message for the user.
def extract_pages(content: bytes) -> list[str]:
    require_pdf_start(content)

    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                require_usable(pdf)
                pages = []
                for page in pdf:
                    pages.append(page_text(page))
                return pages
        except (pymupdf.FileDataError, pymupdf.mupdf.FzErrorBase) as error:
            raise ValueError(DAMAGED) from error
