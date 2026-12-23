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


# True when the text has at least one letter or digit. Spaces and bullets alone
# are not an instruction, so they never count as hidden text.
def has_letter_or_digit(text: str) -> bool:
    for letter in text:
        if letter.isalnum():
            return True
    return False


# The share (0 to 1) of `box` that lies inside `other`.
# An empty box (for example text of size 0) has nothing inside anything, so it gives 0.
def share_inside(box: pymupdf.Rect, other: pymupdf.Rect) -> float:
    area = box.width * box.height
    if area <= 0:
        return 0.0
    overlap = pymupdf.Rect(box) & other
    if overlap.is_empty:
        return 0.0
    return (overlap.width * overlap.height) / area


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


# A solid filled shape drawn after the text covers at least half of it.
def is_covered(span: dict, box: pymupdf.Rect, drawings: list) -> bool:
    for drawing in drawings:
        if drawing.get("fill") is None:
            continue
        if fill_opacity(drawing) < LEAST_FILL_OPACITY:
            continue
        if drawing["seqno"] <= span["seqno"]:
            continue
        if share_inside(box, drawing["rect"]) >= HALF:
            return True
    return False


# Near-white text, unless it sits on a solid shape that is not near-white and was
# drawn before it (white text on a dark table-header bar is visible). A see-through
# dark shape is no background (verifier finding F2).
def is_white(span: dict, box: pymupdf.Rect, drawings: list) -> bool:
    if not is_near_white(span["color"]):
        return False
    for drawing in drawings:
        fill = drawing.get("fill")
        if fill is None:
            continue
        if is_near_white(fill):
            continue
        if fill_opacity(drawing) < LEAST_FILL_OPACITY:
            continue
        if drawing["seqno"] >= span["seqno"]:
            continue
        if share_inside(box, drawing["rect"]) >= HALF:
            return False
    return True


# The kind of hidden text a span is, or "" when a person can see it.
# The rules are checked in a fixed order; the first match wins.
def hidden_kind(span: dict, page_box: pymupdf.Rect, drawings: list, image_boxes: list) -> str:
    box = pymupdf.Rect(span["bbox"])
    if is_invisible(span, box, image_boxes):
        return "invisible"
    if is_transparent(span):
        return "transparent"
    if is_tiny(span):
        return "tiny"
    if is_off_page(box, page_box):
        return "off_page"
    if is_covered(span, box, drawings):
        return "covered"
    if is_white(span, box, drawings):
        return "white"
    return ""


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
                if not has_letter_or_digit(letters):
                    continue
                box = box_around(boxes)
                if is_over_a_picture(box, image_boxes):
                    continue
                hidden = HiddenSpan(kind="invisible", box=box, direction=tuple(line["dir"]), char_boxes=boxes)
                found.append(hidden)
    return found


# Every span of text on the page that a person cannot see.
def hidden_spans(page: pymupdf.Page) -> list[HiddenSpan]:
    page_box = unturned_page_box(page)
    drawings = page.get_drawings()
    image_boxes = image_boxes_of(page)
    trace = page.get_texttrace()

    found = []
    for span in trace:
        if not has_letter_or_digit(span_text(span)):
            continue
        kind = hidden_kind(span, page_box, drawings, image_boxes)
        if kind != "":
            box = pymupdf.Rect(span["bbox"])
            hidden = HiddenSpan(kind=kind, box=box, direction=tuple(span["dir"]), char_boxes=char_boxes_of(span))
            found.append(hidden)

    found.extend(clip_only_spans(page, trace, image_boxes))
    return found
