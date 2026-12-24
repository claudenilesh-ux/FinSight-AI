# Opens a PDF safely and returns the text of each page.

import time
from dataclasses import dataclass, field
from threading import Lock

import pymupdf

from pdf import ocr
from pdf.hidden import CHAR_BOX, CHAR_CODE, scan_page

MAX_PAGES = 200

# The PDF library cannot read two files at the same time. A lock is like a key to a room:
# only one thread can hold it, and the others wait for their turn.
# Each process has its own lock, so the worker's process pool (pdf/parallel.py)
# reads several parts of a long file at the same time.
pdf_lock = Lock()

NOT_A_PDF = "The file is not a PDF."
PASSWORD = "The PDF is password protected."
DAMAGED = "The PDF is damaged and cannot be read."

# Only a few PDF library errors are about the computer, not the file: out of memory
# or another system error, "try again later", and a stop. The file may be fine, so
# they are raised as they are and the background job tries again later (GitHub
# review R-16). Every other library error comes from the file's content (a broken
# structure, a limit such as "nesting too deep", a bad value), so it means the file
# is damaged: trying again would not help (GitHub review R-18).
COMPUTER_ERRORS = (
    pymupdf.mupdf.FzErrorSystem,
    pymupdf.mupdf.FzErrorTrylater,
    pymupdf.mupdf.FzErrorAbort,
)

# Some library helpers raise a plain RuntimeError that starts with the MuPDF error
# code, for example "code=7: Invalid number of pages". These are the codes of the
# computer errors above: 2 system, 9 try later, 10 abort.
COMPUTER_ERROR_CODES = ("code=2:", "code=9:", "code=10:")


# True when a plain RuntimeError message starts with a MuPDF error code,
# such as "code=7: ..." (the word "code=", a number, then a colon).
def has_error_code(message: str) -> bool:
    if not message.startswith("code="):
        return False
    rest = message[len("code="):]
    number, colon, _ = rest.partition(":")
    if colon == "":
        return False
    return number.isdigit()


# True when a plain RuntimeError message carries one of the computer error codes.
def has_computer_code(message: str) -> bool:
    for code in COMPUTER_ERROR_CODES:
        if message.startswith(code):
            return True
    return False


# True when a library error is about the file itself (the file is damaged).
def is_file_error(error: Exception) -> bool:
    if isinstance(error, COMPUTER_ERRORS):
        return False
    if isinstance(error, pymupdf.FileDataError):
        return True
    if isinstance(error, pymupdf.mupdf.FzErrorBase):
        return True
    # Only a plain RuntimeError with a MuPDF code at the start counts. Other
    # RuntimeErrors (for example a stopped pool) are not about the file.
    if type(error) is RuntimeError:
        message = str(error)
        if has_error_code(message) and not has_computer_code(message):
            return True
    return False


# Remove characters that PostgreSQL cannot save.
def clean_text(text: str) -> str:
    return text.replace("\x00", "").encode("utf-8", "replace").decode()


# The text of one page, the same way everywhere (here and in pdf/parallel.py).
def page_text(page: pymupdf.Page) -> str:
    # sort=True reads from top to bottom and from left to right.
    text = page.get_text(sort=True)
    return clean_text(text).strip()


# A redaction covers this share of a hidden line's height, above and below its middle:
# 0.2 up and 0.2 down, so 40% in all. It does not reach the lines above and below.
BAND_HALF_HEIGHT = 0.2

# A part of a line's direction smaller than this counts as zero: the line is level
# (it runs left or right) or upright (it runs up or down).
STRAIGHT = 0.01

# Each redaction costs more on a page that already has many, so a page with more
# hidden pieces than this loses all of its text instead (it is still listed).
MAX_BANDS = 200


# The text of one page as stored, and the kinds of hidden text removed from it
# (spec 10b, R2). A module-level dataclass, so it can come back from a pool process.
# The OCR fields (spec 03a, R3) have defaults, so PageRead(text, hidden_kinds) still works:
#   ocr           "no" (not a scan), "read", "skipped", "unavailable" or "too_large"
#   ocr_seconds   the time of the OCR call; two reads are equal whatever it took
#   ocr_error     the name of the library error when OCR failed on this page
@dataclass
class PageRead:
    text: str
    hidden_kinds: list[str]
    ocr: str = "no"
    ocr_seconds: float = field(default=0.0, compare=False)
    ocr_error: str = ""


# The middle band of a box: its full width, 40% of its height around the centre.
def middle_band(box: pymupdf.Rect) -> pymupdf.Rect:
    centre = (box.y0 + box.y1) / 2
    half = BAND_HALF_HEIGHT * box.height
    return pymupdf.Rect(box.x0, centre - half, box.x1, centre + half)


# The middle column of a box: its full height, 40% of its width around the centre.
# An upright line's letters sit side by side across its width.
def middle_column(box: pymupdf.Rect) -> pymupdf.Rect:
    centre = (box.x0 + box.x1) / 2
    half = BAND_HALF_HEIGHT * box.width
    return pymupdf.Rect(centre - half, box.y0, centre + half, box.y1)


# The boxes to redact for one hidden span, across the middle of its line.
# A level line gets one band over the whole span, an upright line one column.
# A slanted line has a span box that is a large square, so one band over it would
# miss most letters (verifier finding F1): each character gets its own band.
def bands_of(span) -> list[pymupdf.Rect]:
    across, down = span.direction
    if abs(down) < STRAIGHT:
        return [middle_band(span.box)]
    if abs(across) < STRAIGHT:
        return [middle_column(span.box)]
    bands = []
    for char_box in span.char_boxes:
        bands.append(middle_band(char_box))
    return bands


# Every box to redact on the page.
def bands_of_page(spans: list) -> list[pymupdf.Rect]:
    bands = []
    for span in spans:
        bands.extend(bands_of(span))
    return bands


# ---------- A redaction must never touch visible text (PR review finding 3) ----------
#
# A redaction removes every character it touches. Hidden text drawn over a visible
# line (1-point letters over "Revenue 4,200", or a white-out correction) would take
# visible characters with it: "venue 4,200", or a figure with fewer digits. So when
# a band touches a visible character, the page loses all of its text instead, and
# it is listed with the kind "overlap": the analyst reviews it, and no figure is
# read from it.

OVERLAP = "overlap"
# A page whose hidden-text check was skipped (too many pairs, see pdf/hidden.py).
TOO_COMPLEX = "too_complex"


# True when a band shares some area with a visible character that is not a space.
def band_touches_span(band: pymupdf.Rect, span: dict) -> bool:
    if not band.intersects(pymupdf.Rect(span["bbox"])):
        return False
    for char in span["chars"]:
        if chr(char[CHAR_CODE]).isspace():
            continue
        if band.intersects(pymupdf.Rect(char[CHAR_BOX])):
            return True
    return False


# True when any band touches any visible character of the page.
def bands_touch_visible_text(bands: list, visible_spans: list) -> bool:
    for band in bands:
        for span in visible_spans:
            if band_touches_span(band, span):
                return True
    return False


# The kinds, with one more kind added, sorted and without repeats.
def kinds_with(kinds: list[str], extra: str) -> list[str]:
    together = list(kinds)
    if extra not in together:
        together.append(extra)
    together.sort()
    return together


# Remove the hidden text inside the bands from this in-memory page. Pictures and
# lines stay; the file itself is never changed.
def remove_text(page: pymupdf.Page, bands: list) -> None:
    for band in bands:
        page.add_redact_annot(band)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )


# The kinds of the hidden spans, sorted and without repeats.
def kinds_of(spans: list) -> list[str]:
    kinds = []
    for span in spans:
        if span.kind not in kinds:
            kinds.append(span.kind)
    kinds.sort()
    return kinds


# ---------- Scanned pages (spec 03a) ----------


# The clock for the file's OCR time limit. time.time() is the same clock in every pool
# process on one computer. A function of its own, so tests can replace it.
def now() -> float:
    return time.time()


# The time limit for OCR in one file, set once before any page is read.
def new_ocr_deadline() -> float:
    return now() + ocr.OCR_SECONDS_BUDGET


# What to do with page `index`: its entry in the plan ("" when it is not a scan),
# with "read" turned into "skipped" once the file's OCR time is used up.
def planned_for(plan: dict[int, str], index: int, ocr_deadline: float) -> str:
    planned = plan.get(index, "")
    if planned == ocr.READ and now() >= ocr_deadline:
        return ocr.SKIPPED
    return planned


# Read one scanned page by OCR (R4). A page too large for the pixel cap is not drawn.
# A library error about the page (missing language data, a broken picture) makes the
# page "unavailable"; the rest of the file is still read. An error that means the
# computer failed (out of memory) is raised as it is, so the job tries again.
def ocr_text(page: pymupdf.Page) -> PageRead:
    dpi = ocr.ocr_dpi(page)
    if dpi < ocr.LOWEST_DPI:
        return PageRead(text="", hidden_kinds=[], ocr=ocr.TOO_LARGE)
    started = time.monotonic()
    try:
        text = ocr.text_by_ocr(page, dpi)
    except (pymupdf.mupdf.FzErrorBase, RuntimeError) as error:
        if not is_file_error(error):
            raise
        return PageRead(text="", hidden_kinds=[], ocr=ocr.UNAVAILABLE, ocr_error=type(error).__name__)
    seconds = round(time.monotonic() - started, 1)
    return PageRead(
        text=clean_text(text).strip(),
        hidden_kinds=[],
        ocr=ocr.READ,
        ocr_seconds=seconds,
    )


# Read one page without the text a person cannot see. A page with no hidden text
# is read exactly as page_text reads it; it is never redacted.
# Three cases give the page no text at all (it is still listed with its kinds):
# a page too complex to check, a page that would need too many redactions, and a
# page where a redaction would touch visible text (kind "overlap").
#
# planned is the page's entry in the file's OCR plan (spec 03a, R3): "" for a page
# that is not a scan (read as above), "read" to read it by OCR, and "skipped" or
# "unavailable" for a scan page that is not read (it gets no text).
def read_page(page: pymupdf.Page, planned: str = "") -> PageRead:
    if planned == ocr.READ:
        return ocr_text(page)
    if planned == ocr.SKIPPED or planned == ocr.UNAVAILABLE:
        return PageRead(text="", hidden_kinds=[], ocr=planned)
    scan = scan_page(page)
    spans = scan.hidden
    if not spans:
        return PageRead(text=page_text(page), hidden_kinds=[])
    kinds = kinds_of(spans)
    if TOO_COMPLEX in kinds:
        return PageRead(text="", hidden_kinds=kinds)
    bands = bands_of_page(spans)
    if len(bands) > MAX_BANDS:
        return PageRead(text="", hidden_kinds=kinds)
    if bands_touch_visible_text(bands, scan.visible):
        return PageRead(text="", hidden_kinds=kinds_with(kinds, OVERLAP))
    remove_text(page, bands)
    return PageRead(text=page_text(page), hidden_kinds=kinds)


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
        except Exception as error:
            if is_file_error(error):
                raise ValueError(DAMAGED) from error
            raise


# Read every page (one PageRead per page, in order), without hidden text.
# Scanned pages are read by OCR when ocr_on is true (spec 03a): the plan is made
# once, before any page is read, and the file's OCR time limit starts then.
# If the file cannot be used, raise a ValueError with a message for the user.
def read_document(content: bytes, ocr_on: bool = True) -> list[PageRead]:
    require_pdf_start(content)

    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                require_usable(pdf)
                plan = ocr.ocr_plan(pdf, ocr_on)
                ocr_deadline = new_ocr_deadline()
                pages = []
                for index in range(pdf.page_count):
                    planned = planned_for(plan, index, ocr_deadline)
                    pages.append(read_page(pdf[index], planned))
                return pages
        except Exception as error:
            if is_file_error(error):
                raise ValueError(DAMAGED) from error
            raise


# Return a list with the text of each page (the text read_document stores).
# If the file cannot be used, raise a ValueError with a message for the user.
def extract_pages(content: bytes) -> list[str]:
    texts = []
    for page in read_document(content):
        texts.append(page.text)
    return texts
