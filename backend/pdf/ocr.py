# Finds scanned pages (pictures with no text layer) and reads them with OCR (spec 03a).
#
# OCR (optical character recognition) turns a picture of text back into text. It is
# done by Tesseract, which is built into the PDF library (PyMuPDF). The system
# packages tesseract-ocr and tesseract-ocr-eng only give it the English language
# data. OCR is plain code, not an AI model: it reads characters, and the figures are
# still found by pdf/figures.py (hard rule 2). Its text is document text, untrusted
# like any other (hard rule 4).
#
# This module has no link to pdf/reader.py: the reader calls it, never the other way.

import math
import os
from functools import cache

import pymupdf

# The language of the OCR. Only English is read (the spec's "out of scope").
OCR_LANGUAGE = "eng"
# The most scanned pages read by OCR in one file. Later scan pages are "skipped".
MAX_OCR_PAGES = 20
# The most seconds OCR may take for one file. Once they are used, the scan pages not
# yet read are "skipped", so a slow scan cannot make the whole file time out.
OCR_SECONDS_BUDGET = 45
# A page with more picture boxes than this is not a scan (and its share is not worked
# out): a real scan has one picture per page, and many boxes would be slow to count.
MAX_PICTURE_BOXES = 100
# A scan is only pictures. A page that also draws many shapes, or has a long content
# stream, is not one: drawing it before OCR could take minutes, and a running draw
# cannot be stopped (verifier, 2026-12-24: 130,000 triangles over a white picture took
# 120 s and failed the whole file). The scanned sample has 0 drawings and about 60 bytes.
MAX_SCAN_DRAWINGS = 100
MAX_SCAN_CONTENT_BYTES = 20_000
# A page is a scan when pictures cover at least this share of it.
SCAN_SHARE = 0.5
# The page is divided into GRID x GRID cells to measure how much the pictures cover.
GRID = 100

# The page picture is drawn at this many dots per inch, or fewer for a large page...
BEST_DPI = 300
# ...so that it has at most this many pixels. A running OCR call cannot be stopped,
# so this cap is what limits the time of one page.
MOST_PIXELS = 4_000_000
# A page that would need fewer dots per inch than this is too large to read.
LOWEST_DPI = 100

# What happens to a page. "no" means the page is not a scan, so OCR is not used.
NO = "no"
READ = "read"
SKIPPED = "skipped"
UNAVAILABLE = "unavailable"
TOO_LARGE = "too_large"

# The language data file that OCR needs.
LANGUAGE_FILE = "eng.traineddata"


# ---------- Is the page a scan? ----------


# The range of grid columns whose centre lies inside the box, from first to last.
# last is below first when the box holds no centre.
def column_range(box: pymupdf.Rect, page_rect: pymupdf.Rect) -> tuple[int, int]:
    cell_width = page_rect.width / GRID
    # Column c has its centre at x0 + (c + 0.5) * cell_width.
    first = math.ceil((box.x0 - page_rect.x0) / cell_width - 0.5)
    last = math.floor((box.x1 - page_rect.x0) / cell_width - 0.5)
    if first < 0:
        first = 0
    if last > GRID - 1:
        last = GRID - 1
    return first, last


# The picture boxes of the page in page space, clipped to the page.
# Zero-size boxes and boxes fully off the page are left out.
def picture_boxes(page: pymupdf.Page, infos: list) -> list[pymupdf.Rect]:
    boxes = []
    for info in infos:
        # The box is given without the page's rotation; the matrix turns it like the page.
        box = pymupdf.Rect(info["bbox"]) * page.rotation_matrix
        box = box & page.rect
        if not box.is_empty:
            boxes.append(box)
    return boxes


# How many cells of one grid row are covered by any box.
# row_middle is the y of the centre of the row's cells.
def covered_cells_in_row(boxes: list, page_rect: pymupdf.Rect, row_middle: float) -> int:
    cells = [False] * GRID
    for box in boxes:
        if box.y0 <= row_middle and row_middle <= box.y1:
            first, last = column_range(box, page_rect)
            if last >= first:
                count = last - first + 1
                # One slice sets the whole range at once: fast, even for many boxes.
                cells[first:last + 1] = [True] * count
    return cells.count(True)


# The share of the page covered by its pictures, from 0.0 to 1.0.
# A cell of a 100 x 100 grid counts when its centre is inside any picture, so a
# picture drawn twice, or two pictures that overlap, are not counted twice.
# A page with more than MAX_PICTURE_BOXES boxes gives 0.0: it is not a scan.
def picture_share(page: pymupdf.Page) -> float:
    infos = page.get_image_info()
    if len(infos) > MAX_PICTURE_BOXES:
        return 0.0
    boxes = picture_boxes(page, infos)
    if not boxes:
        return 0.0
    page_rect = page.rect
    row_height = page_rect.height / GRID
    covered = 0
    for row in range(GRID):
        row_middle = page_rect.y0 + (row + 0.5) * row_height
        covered = covered + covered_cells_in_row(boxes, page_rect, row_middle)
    return covered / (GRID * GRID)


# True when the page is only pictures: no text layer at all, and pictures cover at
# least half of it. The cheap checks come first, so the plan stays quick on any file
# (PR 36 review: a form drawn on every page made the plan take 1 s a page):
#   1. no picture in the page's resources: not a scan (most text and vector pages);
#   2. a form (a drawing kept apart and reused): not a scan, since its content is not
#      in the page's own content stream and could be very long;
#   3. a content stream longer than MAX_SCAN_CONTENT_BYTES: not a scan;
#   4. any text: not a scan, read as usual;
#   5. more than MAX_SCAN_DRAWINGS drawn shapes: not a scan;
#   6. the share of the page the pictures cover.
def is_scan_page(page: pymupdf.Page) -> bool:
    if len(page.get_images()) == 0:
        return False
    if len(page.get_xobjects()) > 0:
        return False
    if len(page.read_contents()) > MAX_SCAN_CONTENT_BYTES:
        return False
    if page.get_text().strip() != "":
        return False
    if len(page.get_cdrawings()) > MAX_SCAN_DRAWINGS:
        return False
    return picture_share(page) >= SCAN_SHARE


# ---------- Is OCR installed? ----------


# The folder of Tesseract's language data, or "" when it cannot be found.
def find_tessdata() -> str:
    try:
        folder = pymupdf.get_tessdata()
    except (RuntimeError, OSError):
        return ""
    if not folder:
        return ""
    if not os.path.isdir(folder):
        return ""
    if not os.path.isfile(os.path.join(folder, LANGUAGE_FILE)):
        return ""
    return folder


# The language data folder, looked up once per process ("" when OCR is not installed).
# get_tessdata may start the tesseract program to find it, so it is kept.
@cache
def tessdata_folder() -> str:
    return find_tessdata()


# True when OCR can run in this process: Tesseract's English data was found.
def ocr_available() -> bool:
    return tessdata_folder() != ""


# ---------- The plan: which pages to read ----------


# The plan for one file, made once before any page is read: the 0-based index of
# every scan page, in page order, with what to do with it. The first MAX_OCR_PAGES
# are "read", the rest "skipped". With OCR off or not installed, all are
# "unavailable". Pages that are not scans are not in the plan.
def ocr_plan(pdf: pymupdf.Document, ocr_on: bool) -> dict[int, str]:
    can_read = ocr_on and ocr_available()
    plan = {}
    read_count = 0
    for index in range(pdf.page_count):
        if not is_scan_page(pdf[index]):
            continue
        if not can_read:
            plan[index] = UNAVAILABLE
        elif read_count < MAX_OCR_PAGES:
            plan[index] = READ
            read_count = read_count + 1
        else:
            plan[index] = SKIPPED
    return plan


# ---------- Reading one page by OCR ----------


# The dots per inch for the page picture: 300, or fewer so the picture has at most
# MOST_PIXELS pixels. An A4 page comes out at 203.
def ocr_dpi(page: pymupdf.Page) -> int:
    # A PDF point is 1/72 of an inch.
    width_inches = page.rect.width / 72
    height_inches = page.rect.height / 72
    dpi = math.floor(math.sqrt(MOST_PIXELS / (width_inches * height_inches)))
    if dpi > BEST_DPI:
        dpi = BEST_DPI
    return dpi


# The OCR call itself: draw the page at dpi and read its text. Raises the library's
# errors as they are; pdf/reader.py (ocr_text) sorts them.
def text_by_ocr(page: pymupdf.Page, dpi: int) -> str:
    textpage = page.get_textpage_ocr(
        language=OCR_LANGUAGE,
        dpi=dpi,
        full=True,
        tessdata=tessdata_folder(),
    )
    return page.get_text(textpage=textpage, sort=True)
