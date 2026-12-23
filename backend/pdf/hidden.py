# Finds text on a PDF page that a person cannot see (spec 10b, R1).
#
# A PDF can hold text that is drawn white on white, in 1-point letters, with no ink,
# or under a white box. Nobody reading the page would notice it, but a text reader
# returns it like any other line. Such text could carry instructions for the AI, so
# reader.py removes it before the page text is stored.
#
# Each rule is one plain check on what PyMuPDF already knows about the page:
# - page.get_texttrace(): every span of text with its size, colour, opacity,
#   render type, box and drawing order (seqno),
# - page.get_drawings(): every shape with its fill colour and drawing order,
# - page.get_image_info(): the box of every picture,
# - page.get_text("rawdict"): text drawn only as a clipping shape (render type 7),
#   which get_texttrace() leaves out (PyMuPDF 1.28).
# No model, no OCR and no picture rendering.

from dataclasses import dataclass

import pymupdf

# Letters smaller than this many points cannot be read (the samples use 9).
TINY_POINTS = 3.0
# A colour whose every channel (0 to 1) is at least this much looks white.
NEAR_WHITE = 0.95
# Text with an opacity below this cannot be seen.
MOST_OPACITY = 0.1
# A shape must be at least this solid to hide the text under it.
LEAST_FILL_OPACITY = 0.9
# "Covers" and "lies over" mean: at least half of the text's box.
HALF = 0.5
# Comparing every span with every filled area costs spans x areas steps. A page with
# more pairs than this is not checked span by span: it loses all of its text and is
# listed as "too_complex" (PR review finding 4). Real statement pages stay far below.
MAX_PAIRS = 1_000_000

# PDF render type 3 draws text with no ink at all.
INVISIBLE_RENDER_TYPE = 3

# In a texttrace span, each character is a tuple (code, glyph, origin, box).
CHAR_CODE = 0
CHAR_ORIGIN = 2
CHAR_BOX = 3


# A span of hidden text: its kind, its box, the direction its line runs in (x, y),
# and the box of each of its characters. reader.py needs the direction and the
# character boxes to remove a turned or slanted line completely (verifier finding F1).
@dataclass
class HiddenSpan:
    kind: str
    box: pymupdf.Rect
    direction: tuple
    char_boxes: list[pymupdf.Rect]


# A solid filled area of the page: one rectangle a shape fills, its fill colour and
# its drawing order (seqno). A table frame drawn as one shape of four thin
# rectangles gives four areas, not one big box (PR review finding 2).
@dataclass
class FilledArea:
    box: pymupdf.Rect
    fill: tuple
    seqno: int


# ---------- Small helpers ----------


# The text of a span, from its character codes.
def span_text(span: dict) -> str:
    letters = []
    for char in span["chars"]:
        letters.append(chr(char[CHAR_CODE]))
    return "".join(letters)


# The box of each character of a texttrace span.
def char_boxes_of(span: dict) -> list[pymupdf.Rect]:
    boxes = []
    for char in span["chars"]:
        boxes.append(pymupdf.Rect(char[CHAR_BOX]))
    return boxes


# True when the text has at least one character that is not a space. Only spaces
# never count as hidden text. Punctuation does: two white brackets around a visible
# "4,200" would make it read "(4,200)", a negative number (PR review finding 1).
def has_visible_character(text: str) -> bool:
    for letter in text:
        if not letter.isspace():
            return True
    return False


# The share (0 to 1) of `box` that lies inside `other`.
# An empty box (for example text of size 0) has nothing inside anything, so it gives 0.
# Plain sums, no new Rect: a dense page calls this up to MAX_PAIRS times.
def share_inside(box: pymupdf.Rect, other: pymupdf.Rect) -> float:
    area = box.width * box.height
    if area <= 0:
        return 0.0
    overlap_width = min(box.x1, other.x1) - max(box.x0, other.x0)
    if overlap_width <= 0:
        return 0.0
    overlap_height = min(box.y1, other.y1) - max(box.y0, other.y0)
    if overlap_height <= 0:
        return 0.0
    return (overlap_width * overlap_height) / area


# True when every channel of a colour is near white. No colour is not white.
def is_near_white(color) -> bool:
    if color is None:
        return False
    if len(color) == 0:
        return False
    for channel in color:
        if channel < NEAR_WHITE:
            return False
    return True


# The opacity of a drawing's fill. A missing value means fully solid.
def fill_opacity(drawing: dict) -> float:
    opacity = drawing.get("fill_opacity")
    if opacity is None:
        return 1.0
    return opacity


# The page box in the same coordinates as the text boxes. On a turned page
# (rotation 90, 180 or 270) page.rect is turned too, but the text boxes are not.
def unturned_page_box(page: pymupdf.Page) -> pymupdf.Rect:
    box = page.rect * page.derotation_matrix
    box.normalize()
    return box


# ---------- One check per rule ----------


# Invisible text (render type 3) that does not lie over a picture. A scanned page
# that was run through OCR keeps its words as invisible text over the picture: that
# text is kept.
def is_invisible(span: dict, box: pymupdf.Rect, image_boxes: list) -> bool:
    if span["type"] != INVISIBLE_RENDER_TYPE:
        return False
    return not is_over_a_picture(box, image_boxes)


# True when at least half of the box lies over one picture.
def is_over_a_picture(box: pymupdf.Rect, image_boxes: list) -> bool:
    for image_box in image_boxes:
        if share_inside(box, image_box) >= HALF:
            return True
    return False


def is_transparent(span: dict) -> bool:
    return span["opacity"] < MOST_OPACITY


def is_tiny(span: dict) -> bool:
    size = span["size"]
    return size > 0 and size < TINY_POINTS


def is_off_page(box: pymupdf.Rect, page_box: pymupdf.Rect) -> bool:
    return share_inside(box, page_box) < HALF


# One solid filled area drawn after the text covers at least half of it.
def is_covered(span: dict, box: pymupdf.Rect, areas: list[FilledArea]) -> bool:
    for area in areas:
        if area.seqno <= span["seqno"]:
            continue
        if share_inside(box, area.box) >= HALF:
            return True
    return False


# Near-white text, unless it sits on one solid area that is not near-white and was
# drawn before it (white text on a dark table-header bar is visible). The dark
# areas are found once per page (dark_areas_of).
def is_white(span: dict, box: pymupdf.Rect, dark_areas: list[FilledArea]) -> bool:
    if not is_near_white(span["color"]):
        return False
    for area in dark_areas:
        if area.seqno >= span["seqno"]:
            continue
        if share_inside(box, area.box) >= HALF:
            return False
    return True


# The kind of hidden text a span is, or "" when a person can see it.
# The rules are checked in a fixed order; the first match wins.
def hidden_kind(span: dict, page_box: pymupdf.Rect, areas: list, dark_areas: list, image_boxes: list) -> str:
    box = pymupdf.Rect(span["bbox"])
    if is_invisible(span, box, image_boxes):
        return "invisible"
    if is_transparent(span):
        return "transparent"
    if is_tiny(span):
        return "tiny"
    if is_off_page(box, page_box):
        return "off_page"
    if is_covered(span, box, areas):
        return "covered"
    if is_white(span, box, dark_areas):
        return "white"
    return ""


# ---------- Filled areas, found once per page ----------


# The rectangles a shape fills: one per rectangle ("re") or four-sided ("qu") part
# of its path. A shape made only of lines and curves gives its whole box.
def filled_boxes_of(drawing: dict) -> list[pymupdf.Rect]:
    boxes = []
    for item in drawing["items"]:
        if item[0] == "re":
            boxes.append(pymupdf.Rect(item[1]))
        elif item[0] == "qu":
            boxes.append(item[1].rect)
    if not boxes:
        boxes.append(pymupdf.Rect(drawing["rect"]))
    return boxes


# Every solid filled area of the page. Shapes with no fill, or a see-through fill
# (verifier finding F2), hide nothing and are no background, so they are left out.
def filled_areas_of(drawings: list) -> list[FilledArea]:
    areas = []
    for drawing in drawings:
        fill = drawing.get("fill")
        if fill is None:
            continue
        if fill_opacity(drawing) < LEAST_FILL_OPACITY:
            continue
        for box in filled_boxes_of(drawing):
            areas.append(FilledArea(box=box, fill=fill, seqno=drawing["seqno"]))
    return areas


# The areas that are not near-white: only these can be a background for white text.
def dark_areas_of(areas: list[FilledArea]) -> list[FilledArea]:
    dark = []
    for area in areas:
        if not is_near_white(area.fill):
            dark.append(area)
    return dark


# The boxes of every picture on the page.
def image_boxes_of(page: pymupdf.Page) -> list:
    boxes = []
    for image in page.get_image_info():
        boxes.append(pymupdf.Rect(image["bbox"]))
    return boxes


# ---------- Text drawn only as a clipping shape (render type 7) ----------
#
# get_texttrace() lists every text that is filled, stroked or drawn with no ink,
# but not text that only sets a clipping shape (render type 7). Such text is never
# seen, yet the text reader returns it. The text reader marks it with alpha 0.
# Render type 4 (fill and clip) gives the same alpha-0 copy, but its letters are
# also drawn, at the same starting points: those letters are visible.


# The starting point of a character, rounded, so two readers of the page agree.
def origin_key(x: float, y: float) -> tuple:
    return (round(x, 1), round(y, 1))


# The starting points of every character that get_texttrace() saw.
def traced_origins(trace: list) -> set:
    origins = set()
    for span in trace:
        for char in span["chars"]:
            origin = char[CHAR_ORIGIN]
            origins.add(origin_key(origin[0], origin[1]))
    return origins


# The box around a list of character boxes.
def box_around(boxes: list) -> pymupdf.Rect:
    around = pymupdf.Rect(boxes[0])
    for box in boxes[1:]:
        around = around | box
    return around


# The letters of a text-reader span that get_texttrace() did not see, as
# (letters, character boxes).
def untraced_letters(span: dict, origins: set) -> tuple:
    letters = []
    boxes = []
    for char in span["chars"]:
        origin = char["origin"]
        if origin_key(origin[0], origin[1]) in origins:
            continue
        letters.append(char["c"])
        boxes.append(pymupdf.Rect(char["bbox"]))
    return "".join(letters), boxes


# Text drawn only as a clipping shape. It is "invisible", with the same picture
# exception as render type 3 (verifier finding F5).
def clip_only_spans(page: pymupdf.Page, trace: list, image_boxes: list) -> list[HiddenSpan]:
    origins = traced_origins(trace)
    found = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if span["alpha"] != 0:
                    continue
                letters, boxes = untraced_letters(span, origins)
                if not has_visible_character(letters):
                    continue
                box = box_around(boxes)
                if is_over_a_picture(box, image_boxes):
                    continue
                hidden = HiddenSpan(kind="invisible", box=box, direction=tuple(line["dir"]), char_boxes=boxes)
                found.append(hidden)
    return found


# What one look at a page found: the hidden spans, and the texttrace spans a person
# can see (reader.py checks that no redaction touches them, PR review finding 3).
@dataclass
class PageScan:
    hidden: list[HiddenSpan]
    visible: list[dict]


# The spans of the trace that hold more than spaces.
def countable_spans(trace: list) -> list[dict]:
    spans = []
    for span in trace:
        if has_visible_character(span_text(span)):
            spans.append(span)
    return spans


# The one span given for a page that is too complex to check: the whole page.
def too_complex_span(page_box: pymupdf.Rect) -> HiddenSpan:
    return HiddenSpan(kind="too_complex", box=page_box, direction=(1.0, 0.0), char_boxes=[])


# Look at the page once: which spans are hidden, and which can be seen.
def scan_page(page: pymupdf.Page) -> PageScan:
    page_box = unturned_page_box(page)
    areas = filled_areas_of(page.get_drawings())
    image_boxes = image_boxes_of(page)
    trace = page.get_texttrace()
    spans = countable_spans(trace)

    # Too many span and area pairs: checking them would take minutes.
    if len(spans) * len(areas) > MAX_PAIRS:
        return PageScan(hidden=[too_complex_span(page_box)], visible=[])

    dark_areas = dark_areas_of(areas)
    hidden = []
    visible = []
    for span in spans:
        kind = hidden_kind(span, page_box, areas, dark_areas, image_boxes)
        if kind == "":
            visible.append(span)
            continue
        box = pymupdf.Rect(span["bbox"])
        hidden.append(HiddenSpan(kind=kind, box=box, direction=tuple(span["dir"]), char_boxes=char_boxes_of(span)))

    hidden.extend(clip_only_spans(page, trace, image_boxes))
    return PageScan(hidden=hidden, visible=visible)


# Every span of text on the page that a person cannot see.
def hidden_spans(page: pymupdf.Page) -> list[HiddenSpan]:
    return scan_page(page).hidden
