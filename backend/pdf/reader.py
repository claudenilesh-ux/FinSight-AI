# Opens a PDF safely and returns the text of each page.

from threading import Lock

import pymupdf

MAX_PAGES = 200

# The PDF library cannot read two files at the same time. A lock is like a key to a room:
# only one upload can hold it, and the others wait for their turn.
# ponytail: one file at a time. Move to a worker process if uploads start to queue.
pdf_lock = Lock()


# Remove characters that PostgreSQL cannot save.
def clean_text(text: str) -> str:
    return text.replace("\x00", "").encode("utf-8", "replace").decode()


# Return a list with the text of each page.
# If the file cannot be used, raise a ValueError with a message for the user.
def extract_pages(content: bytes) -> list[str]:
    # Every real PDF starts with these characters. The file name alone proves nothing.
    if not content.startswith(b"%PDF-"):
        raise ValueError("The file is not a PDF.")

    # "with" gives the key back and closes the file by itself, even after an error.
    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ValueError("The PDF is password protected.")
                if pdf.page_count < 1 or pdf.page_count > MAX_PAGES:
                    raise ValueError(f"The PDF must have 1 to {MAX_PAGES} pages.")

                pages = []
                for page in pdf:
                    # sort=True reads from top to bottom and from left to right.
                    text = page.get_text(sort=True)
                    pages.append(clean_text(text).strip())
                return pages
        except (pymupdf.FileDataError, pymupdf.mupdf.FzErrorBase) as error:
            raise ValueError("The PDF is damaged and cannot be read.") from error
