# Unit tests for reading scanned pages by OCR (spec 03a, R1 to R6, and the fuzz test).
# No database: these tests call pdf/ocr.py, pdf/reader.py and pdf/parallel.py directly.
# They still run through the test lock, like every backend test (conftest.py).

import asyncio
import random
import time
from pathlib import Path

import pymupdf
import pytest

import pdf.ocr
import pdf.parallel
import pdf.reader
from pdf.ocr import (
    MAX_OCR_PAGES,
    MAX_SCAN_CONTENT_BYTES,
    MAX_SCAN_DRAWINGS,
    is_scan_page,
    ocr_available,
    ocr_dpi,
    ocr_plan,
    picture_share,
)
from pdf.parallel import new_pool, plan_in_pool, read_pages, read_range, stop_pool
from pdf.reader import (
    COMPUTER_ERRORS,
    DAMAGED,
    NOT_A_PDF,
    PASSWORD,
    PageRead,
    ocr_text,
    page_text,
    read_document,
    read_page,
)

SAMPLES = Path(__file__).parents[2] / "samples"
SCANNED_SAMPLE = (SAMPLES / "dubai-star-trading-2025-scanned.pdf").read_bytes()
TEXT_SAMPLE = (SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()

A4 = (595, 842)
# A small page: OCR reads it in a few hundredths of a second.
SMALL_PAGE = (300, 100)
# The size of one side of the huge page (R4): 200 inches.
HUGE_SIDE = 14_400


@pytest.fixture(autouse=True)
def fresh_tessdata_cache():
    # ocr_available is kept once per process; tests that replace get_tessdata need a fresh look.
    pdf.ocr.tessdata_folder.cache_clear()
    yield
    pdf.ocr.tessdata_folder.cache_clear()


@pytest.fixture(scope="module")
def pool():
    started_pool = new_pool()
    yield started_pool
    stop_pool(started_pool)


# ---------- Builders ----------


# A small white picture: 50 x 50 grey pixels.
def white_picture() -> pymupdf.Pixmap:
    picture = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 50, 50), False)
    picture.set_rect(picture.irect, (255,))
    return picture


# A one-page PDF (kept open, so its page can be used) whose page shows the white
# picture as /fzImg0, drawn only by the given content stream. This draws pictures
# in ways insert_image refuses, such as a zero-size box.
def page_drawn_by(content: str, size: tuple = A4) -> pymupdf.Document:
    document = pymupdf.open()
    page = document.new_page(width=size[0], height=size[1])
    page.insert_image(page.rect, pixmap=white_picture())
    contents_xref = page.get_contents()[0]
    document.update_stream(contents_xref, content.encode())
    return document


# The content stream that draws the picture in the box (x, y, width, height).
def draw(x: float, y: float, width: float, height: float) -> str:
    return f"q {width} 0 0 {height} {x} {y} cm /fzImg0 Do Q\n"


# A picture of the text, drawn at 150 dpi in grey, the way a scanner would make it.
def picture_of_text(text: str, size: tuple) -> pymupdf.Pixmap:
    with pymupdf.open() as source:
        page = source.new_page(width=size[0], height=size[1])
        page.insert_text((20, 60), text, fontsize=28)
        return page.get_pixmap(dpi=150, colorspace=pymupdf.csGRAY)


# A PDF whose pages are given as ("scan", text) or ("text", text): a scan page is
# only a picture of its text, with no text layer; a text page has real text.
def pdf_of(pages: list, size: tuple = SMALL_PAGE) -> bytes:
    with pymupdf.open() as document:
        for kind, text in pages:
            page = document.new_page(width=size[0], height=size[1])
            if kind == "scan":
                page.insert_image(page.rect, pixmap=picture_of_text(text, size))
            else:
                page.insert_text((20, 60), text, fontsize=28)
        return document.tobytes(deflate=True, garbage=3)


# A PDF of `count` scan pages, "Page 1" to "Page <count>".
def scan_pages(count: int) -> bytes:
    pages = []
    for number in range(1, count + 1):
        pages.append(("scan", f"Page {number}"))
    return pdf_of(pages)


# Replace the OCR call with a quick stub that still draws the page picture, the part
# that reads the picture data, and gives "OCR <page number>" as the text. The stub's
# text has a NUL and spaces around it, which the reader removes.
def stub_ocr(monkeypatch) -> list:
    calls = []

    def fake_text_by_ocr(page, dpi):
        page.get_pixmap(dpi=dpi)
        calls.append(page.number)
        return f"\n OCR {page.number + 1}\x00 \n"

    monkeypatch.setattr(pdf.ocr, "text_by_ocr", fake_text_by_ocr)
    return calls


# Make OCR look installed (or not) without asking Tesseract.
def set_ocr_installed(monkeypatch, installed: bool) -> None:
    monkeypatch.setattr(pdf.ocr, "ocr_available", always(installed))


# A function that always gives the same answer.
def always(answer: bool):
    def answer_function() -> bool:
        return answer

    return answer_function


# ---------- R1: the share of the page covered by pictures ----------


def test_one_full_page_picture_covers_the_whole_page():
    with page_drawn_by(draw(0, 0, 595, 842)) as document:
        assert picture_share(document[0]) == 1.0


def test_the_same_picture_drawn_twice_over_the_left_half_counts_once():
    content = draw(0, 0, 297.5, 842) + draw(0, 0, 297.5, 842)
    with page_drawn_by(content) as document:
        assert len(document[0].get_image_info()) == 2
        assert picture_share(document[0]) == 0.5


def test_a_picture_half_off_the_page_counts_only_its_part_on_the_page():
    with page_drawn_by(draw(297.5, 0, 595, 842)) as document:
        assert picture_share(document[0]) == 0.5


def test_a_picture_fully_off_the_page_counts_nothing():
    with page_drawn_by(draw(1000, 1000, 595, 842)) as document:
        assert len(document[0].get_image_info()) == 1
        assert picture_share(document[0]) == 0.0


def test_a_zero_size_box_counts_nothing():
    # insert_image refuses an empty rectangle, so the content stream draws it.
    with page_drawn_by("q 0 0 0 0 100 100 cm /fzImg0 Do Q\n") as document:
        assert len(document[0].get_image_info()) == 1
        assert picture_share(document[0]) == 0.0
        assert not is_scan_page(document[0])


def test_a_small_logo_is_not_a_scan():
    with page_drawn_by(draw(40, 760, 120, 60)) as document:
        share = picture_share(document[0])
        assert share > 0.0
        assert share < 0.5
        assert not is_scan_page(document[0])


def test_a_vector_only_page_is_not_a_scan():
    with pymupdf.open() as document:
        page = document.new_page()
        page.draw_rect(page.rect, color=(0, 0, 0), fill=(0.5, 0.5, 0.5))
        assert page.get_text().strip() == ""
        assert picture_share(page) == 0.0
        assert not is_scan_page(page)


def test_a_full_page_scan_on_a_rotated_page_covers_the_whole_page():
    with page_drawn_by(draw(0, 0, 595, 842)) as document:
        page = document[0]
        page.set_rotation(90)
        assert page.rect.width == 842
        assert picture_share(page) == 1.0
        assert is_scan_page(page)


def test_a_full_page_picture_is_a_scan():
    with page_drawn_by(draw(0, 0, 595, 842)) as document:
        assert is_scan_page(document[0])


def test_half_a_page_of_pictures_is_a_scan_and_less_is_not():
    with page_drawn_by(draw(0, 0, 297.5, 842)) as document:
        assert is_scan_page(document[0])
    with page_drawn_by(draw(0, 0, 290, 842)) as document:
        assert not is_scan_page(document[0])


def test_a_page_with_text_over_a_full_page_picture_is_not_a_scan(monkeypatch):
    # The text is checked first: the picture share is never worked out.
    asked = []

    def counting_share(page):
        asked.append(page.number)
        return 1.0

    monkeypatch.setattr(pdf.ocr, "picture_share", counting_share)
    with page_drawn_by(draw(0, 0, 595, 842)) as document:
        page = document[0]
        page.insert_text((60, 60), "Revenue 4,200,000", fontsize=11)
        assert not is_scan_page(page)
    assert asked == []


def test_a_page_with_101_boxes_is_not_a_scan_and_is_quick():
    content = ""
    for _ in range(101):
        content = content + draw(0, 0, 595, 842)
    with page_drawn_by(content) as document:
        page = document[0]
        assert len(page.get_image_info()) == 101
        started = time.perf_counter()
        assert picture_share(page) == 0.0
        assert not is_scan_page(page)
        assert time.perf_counter() - started < 0.2


def test_a_page_with_100_boxes_is_still_measured():
    content = ""
    for _ in range(100):
        content = content + draw(0, 0, 595, 842)
    with page_drawn_by(content) as document:
        assert picture_share(document[0]) == 1.0


def test_the_plan_of_200_pages_with_100_boxes_each_takes_under_10_seconds():
    content = ""
    for _ in range(100):
        content = content + draw(0, 0, 595, 842)
    with page_drawn_by(content) as document:
        for _ in range(199):
            document.fullcopy_page(0)
        assert document.page_count == 200
        started = time.perf_counter()
        plan = ocr_plan(document, True)
        seconds = time.perf_counter() - started
    assert len(plan) == 200
    assert seconds < 10, f"the plan took {seconds:.1f} s"


# ---------- R2: the plan ----------


def test_25_scan_pages_give_20_read_then_5_skipped(monkeypatch):
    set_ocr_installed(monkeypatch, True)
    with pymupdf.open(stream=scan_pages(25), filetype="pdf") as document:
        plan = ocr_plan(document, True)
    assert list(plan.keys()) == list(range(25))
    for index in range(MAX_OCR_PAGES):
        assert plan[index] == "read"
    for index in range(MAX_OCR_PAGES, 25):
        assert plan[index] == "skipped"


def test_with_ocr_off_every_scan_page_is_unavailable(monkeypatch):
    set_ocr_installed(monkeypatch, True)
    with pymupdf.open(stream=scan_pages(25), filetype="pdf") as document:
        plan = ocr_plan(document, False)
    assert len(plan) == 25
    for index in range(25):
        assert plan[index] == "unavailable"


def test_without_tesseract_every_scan_page_is_unavailable(monkeypatch):
    set_ocr_installed(monkeypatch, False)
    with pymupdf.open(stream=scan_pages(3), filetype="pdf") as document:
        plan = ocr_plan(document, True)
    assert plan == {0: "unavailable", 1: "unavailable", 2: "unavailable"}


def test_text_pages_are_not_in_the_plan(monkeypatch):
    set_ocr_installed(monkeypatch, True)
    content = pdf_of([("text", "Balance sheet"), ("scan", "Page 2"), ("text", "Notes"), ("scan", "Page 4")])
    with pymupdf.open(stream=content, filetype="pdf") as document:
        assert ocr_plan(document, True) == {1: "read", 3: "read"}


def test_the_text_sample_has_an_empty_plan():
    with pymupdf.open(stream=TEXT_SAMPLE, filetype="pdf") as document:
        assert ocr_plan(document, True) == {}


# ---------- R3: read_page with the plan ----------


def test_a_page_read_has_ocr_no_by_default():
    read = PageRead(text="Revenue", hidden_kinds=[])
    assert read.ocr == "no"
    assert read.ocr_seconds == 0.0
    assert read.ocr_error == ""


def test_equal_page_reads_ignore_the_ocr_time():
    first = PageRead(text="Revenue", hidden_kinds=[], ocr="read", ocr_seconds=0.4)
    second = PageRead(text="Revenue", hidden_kinds=[], ocr="read", ocr_seconds=1.3)
    assert first == second
    assert first != PageRead(text="Revenue", hidden_kinds=[], ocr="no")


def test_read_page_without_a_plan_reads_as_before():
    with pymupdf.open(stream=TEXT_SAMPLE, filetype="pdf") as document:
        page = document[0]
        expected = page_text(page)
        assert read_page(page) == PageRead(text=expected, hidden_kinds=[], ocr="no")


def test_a_scan_page_without_a_plan_is_not_read_by_ocr(monkeypatch):
    calls = stub_ocr(monkeypatch)
    with pymupdf.open(stream=scan_pages(1), filetype="pdf") as document:
        assert read_page(document[0]) == PageRead(text="", hidden_kinds=[], ocr="no")
    assert calls == []


@pytest.mark.parametrize("planned", ["skipped", "unavailable"])
def test_a_page_planned_but_not_read_gets_no_text(monkeypatch, planned):
    calls = stub_ocr(monkeypatch)
    with pymupdf.open(stream=scan_pages(1), filetype="pdf") as document:
        assert read_page(document[0], planned) == PageRead(text="", hidden_kinds=[], ocr=planned)
    assert calls == []


def test_a_page_planned_read_is_read_by_ocr(monkeypatch):
    calls = stub_ocr(monkeypatch)
    with pymupdf.open(stream=scan_pages(2), filetype="pdf") as document:
        read = read_page(document[1], "read")
    assert read == PageRead(text="OCR 2", hidden_kinds=[], ocr="read")
    assert calls == [1]


def test_real_ocr_reads_a_small_scan_and_times_it():
    assert ocr_available()
    with pymupdf.open(stream=scan_pages(1), filetype="pdf") as document:
        read = read_page(document[0], "read")
    assert read.ocr == "read"
    assert read.text.replace("  ", " ") == "Page 1"
    assert read.ocr_seconds >= 0.0
    # Rounded to 0.1 s.
    assert read.ocr_seconds == round(read.ocr_seconds, 1)


# A clock for the file's time limit that the test moves by hand.
class FakeClock:
    def __init__(self) -> None:
        self.seconds = 1000.0

    def now(self) -> float:
        return self.seconds


def test_planned_pages_are_skipped_once_the_files_ocr_time_is_used(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(pdf.reader, "now", clock.now)

    # Each OCR call takes 20 s of the fake clock. The limit is 45 s after the plan:
    # pages 1, 2 and 3 start at 0, 20 and 40 s; page 4 would start at 60 s.
    def slow_text_by_ocr(page, dpi):
        clock.seconds = clock.seconds + 20
        return f"OCR {page.number + 1}"

    monkeypatch.setattr(pdf.ocr, "text_by_ocr", slow_text_by_ocr)
    set_ocr_installed(monkeypatch, True)
    content = pdf_of([
        ("scan", "1"), ("scan", "2"), ("scan", "3"), ("text", "Notes"), ("scan", "5"), ("scan", "6"),
    ])
    pages = read_document(content)
    results = []
    for page in pages:
        results.append(page.ocr)
    assert results == ["read", "read", "read", "no", "skipped", "skipped"]
    # The text page is read as usual after the time is used.
    assert pages[3].text == "Notes"
    assert pages[4].text == ""


def test_a_range_skips_planned_pages_once_the_deadline_has_passed(monkeypatch):
    calls = stub_ocr(monkeypatch)
    content = pdf_of([("scan", "1"), ("text", "Notes"), ("scan", "3")])
    plan = {0: "read", 2: "read"}
    past = time.time() - 1
    pages = read_range(content, 0, 3, plan, past)
    assert pages == [
        PageRead(text="", hidden_kinds=[], ocr="skipped"),
        PageRead(text="Notes", hidden_kinds=[], ocr="no"),
        PageRead(text="", hidden_kinds=[], ocr="skipped"),
    ]
    assert calls == []

    future = time.time() + 60
    pages = read_range(content, 0, 3, plan, future)
    assert pages[0] == PageRead(text="OCR 1", hidden_kinds=[], ocr="read")
    assert pages[2] == PageRead(text="OCR 3", hidden_kinds=[], ocr="read")


# ---------- R4: one page by OCR ----------


# The dpi for one new page of the given size.
def dpi_for(width: float, height: float) -> int:
    with pymupdf.open() as document:
        page = document.new_page(width=width, height=height)
        return ocr_dpi(page)


def test_the_dpi_is_300_or_less_for_at_most_4_million_pixels():
    assert dpi_for(A4[0], A4[1]) == 203
    assert dpi_for(SMALL_PAGE[0], SMALL_PAGE[1]) == 300
    assert dpi_for(HUGE_SIDE, HUGE_SIDE) == 10
    # The lowest dpi still read is 100: a page of 20 x 20 inches.
    assert dpi_for(1440, 1440) == 100
    assert dpi_for(1460, 1460) == 98


def test_a_huge_page_is_too_large_and_never_drawn(monkeypatch):
    def must_not_run(page, dpi):
        raise AssertionError("the huge page was drawn")

    monkeypatch.setattr(pdf.ocr, "text_by_ocr", must_not_run)
    with pymupdf.open() as document:
        page = document.new_page(width=HUGE_SIDE, height=HUGE_SIDE)
        assert ocr_text(page) == PageRead(text="", hidden_kinds=[], ocr="too_large")


def test_a_missing_language_makes_the_page_unavailable(monkeypatch):
    monkeypatch.setattr(pdf.ocr, "OCR_LANGUAGE", "xxx")
    with pymupdf.open(stream=scan_pages(1), filetype="pdf") as document:
        read = ocr_text(document[0])
    assert read.ocr == "unavailable"
    assert read.text == ""
    assert read.ocr_error == "FzErrorLibrary"


# Make the PDF library's OCR call raise the given error.
def ocr_call_raises(monkeypatch, error: Exception) -> None:
    def failing_get_textpage_ocr(self, *args, **kwargs):
        raise error

    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", failing_get_textpage_ocr)


def test_a_damaged_picture_makes_the_page_unavailable(monkeypatch):
    ocr_call_raises(monkeypatch, pymupdf.mupdf.FzErrorFormat("made-up broken picture"))
    with pymupdf.open(stream=scan_pages(1), filetype="pdf") as document:
        read = ocr_text(document[0])
    assert read == PageRead(text="", hidden_kinds=[], ocr="unavailable", ocr_error="FzErrorFormat")


def test_a_plain_runtime_error_with_a_file_error_code_makes_the_page_unavailable(monkeypatch):
    ocr_call_raises(monkeypatch, RuntimeError("code=7: made-up error"))
    with pymupdf.open(stream=scan_pages(1), filetype="pdf") as document:
        read = ocr_text(document[0])
    assert read.ocr == "unavailable"
    assert read.ocr_error == "RuntimeError"


@pytest.mark.parametrize(
    "error",
    [
        pymupdf.mupdf.FzErrorSystem("made-up out of memory"),
        pymupdf.mupdf.FzErrorTrylater("made-up try later"),
        RuntimeError("code=2: made-up system error"),
        RuntimeError("a stopped pool"),
    ],
)
def test_a_computer_error_during_ocr_is_raised(monkeypatch, error):
    ocr_call_raises(monkeypatch, error)
    with pytest.raises(type(error)):
        read_document(scan_pages(1))


def test_one_unavailable_page_does_not_stop_the_file(monkeypatch):
    ocr_call_raises(monkeypatch, pymupdf.mupdf.FzErrorFormat("made-up broken picture"))
    pages = read_document(pdf_of([("text", "Balance sheet"), ("scan", "Page 2")]))
    assert pages[0] == PageRead(text="Balance sheet", hidden_kinds=[], ocr="no")
    assert pages[1].ocr == "unavailable"


# ---------- R5: is OCR installed? ----------


def test_ocr_is_available_here():
    # The project needs tesseract-ocr and tesseract-ocr-eng (README, Dockerfile).
    assert ocr_available()
    assert (Path(pdf.ocr.tessdata_folder()) / "eng.traineddata").is_file()


@pytest.mark.parametrize("error", [RuntimeError("Tesseract is not installed"), OSError("no such program")])
def test_ocr_is_not_available_when_tessdata_cannot_be_found(monkeypatch, error):
    def failing_get_tessdata(tessdata=None):
        raise error

    monkeypatch.setattr(pymupdf, "get_tessdata", failing_get_tessdata)
    assert not ocr_available()


def test_ocr_is_not_available_without_the_english_data(monkeypatch, tmp_path):
    def empty_folder(tessdata=None):
        return str(tmp_path)

    monkeypatch.setattr(pymupdf, "get_tessdata", empty_folder)
    assert not ocr_available()

    (tmp_path / "eng.traineddata").write_bytes(b"made-up")
    pdf.ocr.tessdata_folder.cache_clear()
    assert ocr_available()
    assert pdf.ocr.tessdata_folder() == str(tmp_path)


def test_ocr_available_looks_once_per_process(monkeypatch, tmp_path):
    (tmp_path / "eng.traineddata").write_bytes(b"made-up")
    looks = []

    def counting_get_tessdata(tessdata=None):
        looks.append(1)
        return str(tmp_path)

    monkeypatch.setattr(pymupdf, "get_tessdata", counting_get_tessdata)
    assert ocr_available()
    assert ocr_available()
    assert pdf.ocr.tessdata_folder() == str(tmp_path)
    assert len(looks) == 1


# ---------- R6: both readers use the same plan ----------


# The parallel reader's steps, run in this process so the OCR stub reaches them:
# the plan, one deadline, then four ranges.
def read_like_the_pool(content: bytes, ocr_on: bool) -> list:
    plan = plan_in_pool(content, ocr_on)
    deadline = time.time() + pdf.ocr.OCR_SECONDS_BUDGET
    with pymupdf.open(stream=content, filetype="pdf") as document:
        page_count = document.page_count
    pages = []
    for start, end in pdf.parallel.ranges_for(page_count):
        pages.extend(read_range(content, start, end, plan, deadline))
    return pages


def test_the_25_page_scan_gives_the_same_pages_in_both_readers_with_ocr_stubbed(monkeypatch):
    stub_ocr(monkeypatch)
    set_ocr_installed(monkeypatch, True)
    content = scan_pages(25)
    one_by_one = read_document(content)
    assert len(one_by_one) == 25
    for index in range(20):
        assert one_by_one[index] == PageRead(text=f"OCR {index + 1}", hidden_kinds=[], ocr="read")
    for index in range(20, 25):
        assert one_by_one[index] == PageRead(text="", hidden_kinds=[], ocr="skipped")
    assert read_like_the_pool(content, True) == one_by_one

    off = read_document(content, ocr_on=False)
    for page in off:
        assert page == PageRead(text="", hidden_kinds=[], ocr="unavailable")
    assert read_like_the_pool(content, False) == off


def test_the_25_page_scan_gives_the_same_pages_through_the_pool(pool):
    content = scan_pages(25)
    one_by_one = read_document(content)
    in_parallel = asyncio.run(read_pages(content, pool))
    assert in_parallel == one_by_one
    assert one_by_one[0].ocr == "read"
    assert one_by_one[0].text.replace("  ", " ") == "Page 1"
    assert one_by_one[24].ocr == "skipped"


def test_the_dubai_star_scan_gives_the_same_pages_through_both_readers(pool):
    one_by_one = read_document(SCANNED_SAMPLE)
    in_parallel = asyncio.run(read_pages(SCANNED_SAMPLE, pool))
    assert in_parallel == one_by_one
    assert len(one_by_one) == 3
    for page in one_by_one:
        assert page.ocr == "read"
        assert page.text != ""
    assert "4,200,000" in one_by_one[1].text


def test_ocr_off_reaches_the_pool(pool):
    pages = asyncio.run(read_pages(SCANNED_SAMPLE, pool, ocr_on=False))
    assert pages == read_document(SCANNED_SAMPLE, ocr_on=False)
    for page in pages:
        assert page == PageRead(text="", hidden_kinds=[], ocr="unavailable")


def test_the_pool_gets_the_one_deadline_made_before_the_ranges(pool, monkeypatch):
    # The deadline is made once in the worker and sent to every range: one already
    # passed makes every planned page "skipped", in every pool process.
    made = []

    def passed_deadline() -> float:
        made.append(1)
        return time.time() - 1

    monkeypatch.setattr(pdf.parallel, "new_ocr_deadline", passed_deadline)
    pages = asyncio.run(read_pages(scan_pages(9), pool))
    assert len(made) == 1
    assert len(pages) == 9
    for page in pages:
        assert page == PageRead(text="", hidden_kinds=[], ocr="skipped")


def test_the_text_sample_is_never_read_by_ocr(monkeypatch):
    calls = stub_ocr(monkeypatch)
    for page in read_document(TEXT_SAMPLE):
        assert page.ocr == "no"
        assert page.text != ""
    assert calls == []


# ---------- Fuzz: damaged copies of the scanned sample ----------

# What reading a damaged copy may give besides pages: a ValueError with one of the
# reader's four messages, or an error that means the computer failed.
READER_MESSAGES = [NOT_A_PDF, PASSWORD, DAMAGED, "The PDF must have 1 to 200 pages."]


# A copy of the content with 1 to 10 bytes changed at random places.
def flipped_copy(content: bytes, rng: random.Random) -> bytes:
    copy = bytearray(content)
    for _ in range(rng.randint(1, 10)):
        copy[rng.randrange(len(copy))] = rng.randrange(256)
    return bytes(copy)


# Read one damaged copy; fail the test on anything but the allowed outcomes.
def read_damaged_copy(content: bytes) -> str:
    try:
        pages = read_document(content)
    except ValueError as error:
        assert str(error) in READER_MESSAGES, repr(error)
        return "refused"
    except COMPUTER_ERRORS:
        return "computer error"
    for page in pages:
        assert isinstance(page, PageRead)
    return "read"


def test_500_damaged_copies_of_the_scan_give_only_allowed_results(monkeypatch):
    pymupdf.TOOLS.mupdf_display_errors(False)
    stub_ocr(monkeypatch)
    rng = random.Random(3)
    outcomes = {}
    try:
        for _ in range(500):
            outcome = read_damaged_copy(flipped_copy(SCANNED_SAMPLE, rng))
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
    finally:
        pymupdf.TOOLS.mupdf_display_errors(True)
    assert outcomes.get("read", 0) > 0, outcomes


def test_10_damaged_copies_with_real_ocr_give_only_allowed_results():
    pymupdf.TOOLS.mupdf_display_errors(False)
    rng = random.Random(4)
    try:
        for _ in range(10):
            read_damaged_copy(flipped_copy(SCANNED_SAMPLE, rng))
    finally:
        pymupdf.TOOLS.mupdf_display_errors(True)


# ---------- Pages that are more than pictures (verifier, 2026-12-24) ----------


# A page with a white picture over the whole page and `count` filled triangles: drawing
# it for OCR took 20 s for 20,000 triangles before this check.
def picture_page_with_shapes(count: int) -> bytes:
    document = pymupdf.open()
    page = document.new_page(width=A4[0], height=A4[1])
    white = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 50, 50), False)
    white.clear_with(255)
    page.insert_image(page.rect, pixmap=white)
    lines = []
    for number in range(count):
        x = (number * 7) % 590
        y = (number * 13) % 840
        lines.append(f"{x} {y} m {x + 300} {y + 5} l {x + 3} {y + 400} l h f")
    shapes = document.get_new_xref()
    document.update_object(shapes, "<<>>")
    document.update_stream(shapes, "\n".join(lines).encode())
    kind, value = document.xref_get_key(page.xref, "Contents")
    if kind == "array":
        contents = value.rstrip("]") + f" {shapes} 0 R]"
    else:
        contents = f"[{value} {shapes} 0 R]"
    document.xref_set_key(page.xref, "Contents", contents)
    content = document.tobytes(deflate=True)
    document.close()
    return content


def test_a_picture_page_with_many_shapes_is_not_a_scan_and_is_quick():
    content = picture_page_with_shapes(20_000)
    started = time.perf_counter()
    pages = read_document(content)
    assert time.perf_counter() - started < 2
    assert pages[0].ocr == "no"
    assert pages[0].text == ""


def test_a_picture_page_over_the_drawing_limit_is_not_a_scan():
    # Short lines, so the content stays under its byte limit and only the count decides.
    with pymupdf.open(stream=picture_page_with_shapes(MAX_SCAN_DRAWINGS + 1), filetype="pdf") as pdf:
        page = pdf[0]
        assert len(page.read_contents()) <= MAX_SCAN_CONTENT_BYTES
        assert len(page.get_cdrawings()) == MAX_SCAN_DRAWINGS + 1
        assert is_scan_page(page) is False
    with pymupdf.open(stream=picture_page_with_shapes(MAX_SCAN_DRAWINGS), filetype="pdf") as pdf:
        assert is_scan_page(pdf[0]) is True


def test_a_picture_page_with_a_long_content_stream_is_not_a_scan():
    with pymupdf.open(stream=picture_page_with_shapes(10), filetype="pdf") as pdf:
        page = pdf[0]
        assert is_scan_page(page) is True
    # The same picture with a content stream padded past the limit by a comment.
    document = pymupdf.open(stream=picture_page_with_shapes(10), filetype="pdf")
    page = document[0]
    padding = document.get_new_xref()
    document.update_object(padding, "<<>>")
    document.update_stream(padding, b"%" + b"x" * MAX_SCAN_CONTENT_BYTES + b"\n")
    kind, value = document.xref_get_key(page.xref, "Contents")
    document.xref_set_key(page.xref, "Contents", value.rstrip("]") + f" {padding} 0 R]")
    assert len(page.read_contents()) > MAX_SCAN_CONTENT_BYTES
    assert is_scan_page(page) is False
    document.close()


# R12: the committed sample.
def test_the_scanned_sample_is_small_with_three_picture_pages_and_no_text():
    assert len(SCANNED_SAMPLE) < 1_000_000
    with pymupdf.open(stream=SCANNED_SAMPLE, filetype="pdf") as pdf:
        assert pdf.page_count == 3
        for page in pdf:
            assert page.get_text().strip() == ""
            assert picture_share(page) == 1.0
            assert len(page.get_cdrawings()) == 0


# ---------- The plan stays quick (PR 36 review) ----------


# A page that draws one shared form of many small triangles, with no text.
def pages_drawing_one_form(page_count: int, triangles: int, with_picture: bool) -> bytes:
    document = pymupdf.open()
    lines = []
    for number in range(triangles):
        x = (number * 7) % 590
        y = (number * 13) % 840
        lines.append(f"{x} {y} m {x + 2} {y} l {x} {y + 2} l h f")
    form = document.get_new_xref()
    document.update_object(form, "<< /Type /XObject /Subtype /Form /BBox [0 0 595 842] >>")
    document.update_stream(form, "\n".join(lines).encode())
    for _ in range(page_count):
        page = document.new_page(width=A4[0], height=A4[1])
        if with_picture:
            white = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 50, 50), False)
            white.clear_with(255)
            page.insert_image(page.rect, pixmap=white)
        resources = document.xref_get_key(page.xref, "Resources")
        if resources[0] == "xref":
            holder = int(resources[1].split()[0])
            document.xref_set_key(holder, "XObject/Fm0", f"{form} 0 R")
        else:
            document.xref_set_key(page.xref, "Resources/XObject/Fm0", f"{form} 0 R")
        drawing = document.get_new_xref()
        document.update_object(drawing, "<<>>")
        document.update_stream(drawing, b"/Fm0 Do")
        kind, value = document.xref_get_key(page.xref, "Contents")
        if kind == "array":
            contents = value.rstrip("]") + f" {drawing} 0 R]"
        elif kind == "xref":
            contents = f"[{value} {drawing} 0 R]"
        else:
            contents = f"[{drawing} 0 R]"
        document.xref_set_key(page.xref, "Contents", contents)
    content = document.tobytes(deflate=True)
    document.close()
    return content


@pytest.mark.parametrize("with_picture", [False, True])
def test_the_plan_is_quick_on_pages_that_draw_a_large_form(with_picture):
    content = pages_drawing_one_form(20, 200_000, with_picture)
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        assert len(pdf[0].get_xobjects()) == 1
        started = time.perf_counter()
        plan = ocr_plan(pdf, True)
        assert time.perf_counter() - started < 1
    assert plan == {}


def test_a_page_without_a_picture_is_not_a_scan_before_its_text_is_read(monkeypatch):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=A4[0], height=A4[1])
        page.draw_rect(pymupdf.Rect(50, 50, 300, 300), fill=(0, 0, 0))
        read = []

        def counting_get_text(*arguments, **keywords):
            read.append(1)
            return ""

        monkeypatch.setattr(page, "get_text", counting_get_text)
        assert is_scan_page(page) is False
        assert read == []
