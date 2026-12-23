# Tests for reading pages in a process pool (spec 04, R5). No database needed.

import asyncio
import os
import pickle
import signal
import subprocess
import sys
import time
from pathlib import Path

import pymupdf
import pytest

import pdf.parallel
from concurrent.futures.process import BrokenProcessPool

from pdf.parallel import (
    PdfLibraryError,
    PoolNotReady,
    check_in_pool,
    page_ranges,
    pool_processes,
    pool_size,
    ranges_for,
    read_pages,
    read_range,
    stop_pool,
)
from pdf.reader import DAMAGED, PageRead, check_pdf, extract_pages, is_file_error, pdf_lock, read_document

BACKEND = Path(__file__).parents[1]


# A made-up PDF. Page n says "Page n of the test file"; every third page is empty.
def make_pdf(page_count: int) -> bytes:
    with pymupdf.open() as pdf:
        for number in range(1, page_count + 1):
            page = pdf.new_page()
            if number % 3 != 0:
                page.insert_text((60, 60), f"Page {number} of the test file")
        return pdf.tobytes()


# make_pdf, with a white line on one page (counted from 1).
def make_pdf_with_a_white_line(page_count: int, white_page: int) -> bytes:
    with pymupdf.open(stream=make_pdf(page_count), filetype="pdf") as pdf:
        page = pdf[white_page - 1]
        page.insert_text((60, 120), "A secret white line", color=(1, 1, 1))
        return pdf.tobytes()


# A real PDF with one broken page. The page count says 3, so check_pdf accepts it, but
# the page tree holds "null" in place of page 2, so the library fails on that page only.
def make_pdf_with_a_broken_page() -> bytes:
    with pymupdf.open(stream=make_pdf(3), filetype="pdf") as pdf:
        # The catalog points to the page tree: "Pages" is for example "2 0 R".
        page_tree_link = pdf.xref_get_key(pdf.pdf_catalog(), "Pages")[1]
        page_tree = int(page_tree_link.split()[0])
        first_page = pdf[0].xref
        third_page = pdf[2].xref
        pdf.xref_set_key(page_tree, "Kids", f"[{first_page} 0 R null {third_page} 0 R]")
        return pdf.tobytes()


# A warm-up that never finishes in time. It runs in a pool process, which finds it
# by its name in this file.
def warm_up_that_hangs() -> int:
    time.sleep(60)
    return os.getpid()


# One warm pool for the whole file: starting one takes about a second.
@pytest.fixture(scope="module")
def pool():
    started_pool = pdf.parallel.new_pool()
    yield started_pool
    stop_pool(started_pool)


# Hold the worker's own pdf_lock during a test. A read that needed it in this
# process would wait for ever; a read in the pool does not need it.
@pytest.fixture
def worker_lock_held():
    pdf_lock.acquire()
    yield
    pdf_lock.release()


def test_page_ranges_cover_every_page_once():
    assert page_ranges(10, 4) == [(0, 3), (3, 6), (6, 8), (8, 10)]
    assert page_ranges(8, 4) == [(0, 2), (2, 4), (4, 6), (6, 8)]
    assert page_ranges(200, 4) == [(0, 50), (50, 100), (100, 150), (150, 200)]
    # Fewer pages than parts: one page per part.
    assert page_ranges(3, 4) == [(0, 1), (1, 2), (2, 3)]
    for page_count in range(1, 60):
        pages = []
        for start, end in page_ranges(page_count, 4):
            pages.extend(range(start, end))
        assert pages == list(range(page_count))


def test_new_pool_is_warm_and_the_right_size(pool):
    assert pool_size() == min(4, os.cpu_count())
    # Warmed: every process is already running before the first file.
    processes = pool_processes(pool)
    assert len(processes) == pool_size()
    for process in processes:
        assert process.is_alive()


def test_ranges_for_a_short_and_a_long_file():
    # Fewer than 8 pages: one range. 8 or more: up to 4 ranges.
    assert ranges_for(1) == [(0, 1)]
    assert ranges_for(7) == [(0, 7)]
    assert ranges_for(8) == [(0, 2), (2, 4), (4, 6), (6, 8)]
    assert ranges_for(50) == page_ranges(50, 4)


def test_the_pool_gives_the_same_pages_on_50_pages(pool):
    content = make_pdf(50)
    expected = read_document(content)
    assert len(expected) == 50
    assert expected[49] == PageRead(text="Page 50 of the test file", hidden_kinds=[])
    assert expected[2] == PageRead(text="", hidden_kinds=[])
    assert asyncio.run(read_pages(content, pool)) == expected


# The pool removes hidden text like read_document does, and sends back the kinds
# (spec 10b, R3). Page 2 of 9 has a white line; the file is split over the pool.
def test_the_pool_removes_hidden_text_like_read_document(pool):
    content = make_pdf_with_a_white_line(9, 2)
    expected = read_document(content)
    assert expected[1].hidden_kinds == ["white"]
    assert "secret" not in expected[1].text
    assert expected[1].text == "Page 2 of the test file"
    pages = asyncio.run(read_pages(content, pool))
    assert pages == expected
    for page in pages:
        assert type(page) is PageRead


# The 7/8 page edge: both are read in the pool (one range or four), never in a
# thread of the worker, so they never take the worker's pdf_lock.
def test_seven_and_eight_pages_are_read_in_the_pool(pool, worker_lock_held):
    for page_count in [7, 8]:
        content = make_pdf(page_count)
        pages = asyncio.run(asyncio.wait_for(read_pages(content, pool), 10))
        assert len(pages) == page_count
        assert pages[0].text == "Page 1 of the test file"


def test_a_file_that_cannot_be_used_raises_value_error(pool, worker_lock_held):
    # The first check runs in the pool too, so it never takes the worker's pdf_lock.
    with pytest.raises(ValueError, match="damaged"):
        asyncio.run(asyncio.wait_for(read_pages(b"%PDF-1.7 this is not a real PDF", pool), 10))
    with pytest.raises(ValueError, match="not a PDF"):
        asyncio.run(asyncio.wait_for(read_pages(b"hello", pool), 10))
    with pytest.raises(ValueError, match="1 to 200 pages"):
        asyncio.run(asyncio.wait_for(read_pages(make_pdf(201), pool), 10))


# A page the library cannot read fails like extract_pages does: a ValueError with the
# reader's message, so the job fails at once instead of trying 3 times (GitHub review R-2).
def test_a_broken_page_raises_the_damaged_message(pool, worker_lock_held):
    content = make_pdf_with_a_broken_page()
    with pytest.raises(ValueError, match="The PDF is damaged and cannot be read."):
        asyncio.run(asyncio.wait_for(read_pages(content, pool), 10))
    # The pool still works after it.
    assert len(asyncio.run(asyncio.wait_for(read_pages(make_pdf(3), pool), 10))) == 3


def test_the_broken_page_test_file_passes_the_quick_check():
    content = make_pdf_with_a_broken_page()
    assert check_pdf(content) == 3
    with pytest.raises(ValueError, match="damaged"):
        extract_pages(content)


# A pool whose warm-up hangs gives up after WARM_UP_SECONDS instead of waiting for ever,
# and stops its processes (verifier V-8).
def test_a_warm_up_that_hangs_gives_pool_not_ready(monkeypatch):
    monkeypatch.setattr(pdf.parallel, "WARM_UP_SECONDS", 2)
    monkeypatch.setattr(pdf.parallel, "warm_up", warm_up_that_hangs)
    stopped = []
    real_stop_pool = pdf.parallel.stop_pool

    def record_stop(pool):
        stopped.append(pool_processes(pool))
        real_stop_pool(pool)

    monkeypatch.setattr(pdf.parallel, "stop_pool", record_stop)
    started = time.monotonic()
    with pytest.raises(PoolNotReady):
        pdf.parallel.new_pool()
    assert time.monotonic() - started < 10
    # The half-started pool was stopped, with every process it had.
    assert len(stopped) == 1
    pids = []
    for process in stopped[0]:
        pids.append(process.pid)
    assert processes_still_running(pids, 5) == []


def test_stop_pool_with_no_pool_does_nothing():
    stop_pool(None)


def test_reading_with_a_stopped_pool_raises_at_once():
    stopped_pool = pdf.parallel.new_pool()
    stop_pool(stopped_pool)
    with pytest.raises(RuntimeError, match="after shutdown"):
        asyncio.run(read_pages(make_pdf(20), stopped_pool))


# A read still waiting for a free process when the pool is stopped gets a
# BrokenProcessPool, not a CancelledError that would look like a stop of the job.
def test_a_read_cancelled_by_a_stopped_pool_is_a_broken_pool():
    busy_pool = pdf.parallel.new_pool()

    async def read_then_stop_the_pool():
        loop = asyncio.get_running_loop()
        busy = []
        for _ in range(pool_size()):
            busy.append(loop.run_in_executor(busy_pool, time.sleep, 2))
        read = asyncio.create_task(read_pages(make_pdf(20), busy_pool))
        await asyncio.sleep(0.5)
        stop_pool(busy_pool)
        try:
            return await read
        finally:
            await asyncio.gather(*busy, return_exceptions=True)

    with pytest.raises(BrokenProcessPool):
        asyncio.run(read_then_stop_the_pool())


def test_check_pdf_returns_the_page_count():
    assert check_pdf(make_pdf(12)) == 12
    with pytest.raises(ValueError, match="1 to 200 pages"):
        check_pdf(make_pdf(201))


def test_stop_pool_ends_every_process():
    pool = pdf.parallel.new_pool()
    pids = []
    for process in pool_processes(pool):
        pids.append(process.pid)
    assert len(pids) == pool_size()
    stop_pool(pool)
    assert processes_still_running(pids, 5) == []


# Wait up to `seconds` for the processes to end. Returns the ones still running.
def processes_still_running(pids: list[int], seconds: float) -> list[int]:
    deadline = time.monotonic() + seconds
    still_running = pids
    while still_running and time.monotonic() < deadline:
        time.sleep(0.2)
        still_running = []
        for pid in pids:
            if is_running(pid):
                still_running.append(pid)
    return still_running


# A script that starts a pool, prints the pool's process ids and then waits forever.
POOL_SCRIPT = """
import time
from pdf.parallel import new_pool, pool_processes
pool = new_pool()
print(" ".join(str(process.pid) for process in pool_processes(pool)), flush=True)
time.sleep(600)
"""


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    status = state.stdout.strip()
    # A "Z" (zombie) process has ended; it only waits to be collected.
    return status != "" and not status.startswith("Z")


def test_pool_processes_stop_when_the_worker_is_killed():
    parent = subprocess.Popen(
        [sys.executable, "-c", POOL_SCRIPT], cwd=BACKEND, stdout=subprocess.PIPE, text=True
    )
    try:
        pids = []
        for word in parent.stdout.readline().split():
            pids.append(int(word))
        assert len(pids) == pool_size()
        for pid in pids:
            assert is_running(pid)
    finally:
        parent.send_signal(signal.SIGKILL)
        parent.wait()

    # Each pool process checks its parent once a second.
    assert processes_still_running(pids, 10) == []


# ---------- Which library errors mean "the file is damaged" (GitHub review R-16) ----------

# Errors about the file itself: the file is damaged, and trying again would not help.
FILE_ERROR_CLASSES = [
    pymupdf.FileDataError,
    pymupdf.mupdf.FzErrorFormat,
    pymupdf.mupdf.FzErrorSyntax,
    pymupdf.mupdf.FzErrorUnsupported,
    pymupdf.mupdf.FzErrorLimit,
    pymupdf.mupdf.FzErrorGeneric,
    pymupdf.mupdf.FzErrorLibrary,
    pymupdf.mupdf.FzErrorArgument,
    pymupdf.mupdf.FzErrorRepaired,
]
# Errors about the computer, not the file (out of memory, try later, a stop).
# They must not fail a good file at once as "damaged".
OTHER_LIBRARY_ERROR_CLASSES = [
    pymupdf.mupdf.FzErrorSystem,
    pymupdf.mupdf.FzErrorTrylater,
    pymupdf.mupdf.FzErrorAbort,
]


# A plain RuntimeError like the one PyMuPDF's page-count helper raises.
def code_7_error(message):
    return RuntimeError("code=7: Invalid number of pages")


# Make the PDF library raise this error class when a file is opened.
def open_raises(monkeypatch, error_class) -> None:
    def broken_open(*arguments, **options):
        raise error_class("made-up error from the test")

    monkeypatch.setattr(pymupdf, "open", broken_open)


# The three places that open a PDF. read_range is called here directly, in this
# process, because a monkeypatch does not reach the pool's processes.
def open_check(content: bytes):
    return check_pdf(content)


def open_extract(content: bytes):
    return extract_pages(content)


def open_range(content: bytes):
    return read_range(content, 0, 1)


READERS = [open_check, open_extract, open_range]


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("error_class", FILE_ERROR_CLASSES)
def test_a_file_error_gives_the_damaged_message(monkeypatch, reader, error_class):
    # The file is made before the library is broken: make_pdf opens a PDF too.
    content = make_pdf(1)
    open_raises(monkeypatch, error_class)
    with pytest.raises(ValueError, match=DAMAGED):
        reader(content)


# In the API's own process (check_pdf, extract_pages) the error is raised as it is.
@pytest.mark.parametrize("reader", [open_check, open_extract])
@pytest.mark.parametrize("error_class", OTHER_LIBRARY_ERROR_CLASSES)
def test_another_library_error_is_raised_as_it_is(monkeypatch, reader, error_class):
    content = make_pdf(1)
    open_raises(monkeypatch, error_class)
    with pytest.raises(error_class):
        reader(content)


# In a pool process the library's own error cannot be sent back to the worker
# (it cannot be pickled), so the pool's two steps send a PdfLibraryError that names it.
@pytest.mark.parametrize("reader", [open_range, check_in_pool])
@pytest.mark.parametrize("error_class", OTHER_LIBRARY_ERROR_CLASSES)
def test_another_library_error_in_the_pool_is_a_pdf_library_error(monkeypatch, reader, error_class):
    content = make_pdf(1)
    open_raises(monkeypatch, error_class)
    with pytest.raises(PdfLibraryError, match=error_class.__name__):
        reader(content)


# A file error in the pool's first check still gives the damaged message.
@pytest.mark.parametrize("error_class", FILE_ERROR_CLASSES)
def test_a_file_error_in_the_pools_check_gives_the_damaged_message(monkeypatch, error_class):
    content = make_pdf(1)
    open_raises(monkeypatch, error_class)
    with pytest.raises(ValueError, match=DAMAGED):
        check_in_pool(content)


# Some library helpers raise a plain RuntimeError that starts with the error code,
# for example when a damaged file gives an invalid page count (verifier, round 5).
# Every code is a file error except the computer codes 2, 9 and 10 (review R-18).
@pytest.mark.parametrize(
    "message",
    ["code=1: generic", "code=4: bad argument", "code=5: nesting too deep", "code=6: unsupported", "code=7: Invalid number of pages", "code=8: syntax error", "code=11: repaired"],
)
def test_a_plain_runtime_error_with_a_file_code_is_a_file_error(message):
    assert is_file_error(RuntimeError(message))


@pytest.mark.parametrize(
    "message",
    ["code=2: out of memory", "code=9: try later", "code=10: aborted", "code=7 without a colon", "something else", "cannot schedule new futures after shutdown"],
)
def test_a_plain_runtime_error_with_a_computer_code_is_not_a_file_error(message):
    assert not is_file_error(RuntimeError(message))


# The same plain error gives the damaged message in every reader.
@pytest.mark.parametrize("reader", READERS + [check_in_pool])
def test_a_plain_runtime_error_with_code_7_gives_the_damaged_message(monkeypatch, reader):
    content = make_pdf(1)
    open_raises(monkeypatch, code_7_error)
    with pytest.raises(ValueError, match=DAMAGED):
        reader(content)


# In the pool, a plain RuntimeError that is not about the file comes back as a
# PdfLibraryError with only its name, so the job retries it instead of failing a
# good file as damaged, and no library text crosses to the worker.
@pytest.mark.parametrize("reader", [open_range, check_in_pool])
def test_a_plain_runtime_error_with_another_code_in_the_pool_is_a_pdf_library_error(monkeypatch, reader):
    content = make_pdf(1)

    def out_of_memory(*arguments, **options):
        raise RuntimeError("code=2: out of memory")

    monkeypatch.setattr(pymupdf, "open", out_of_memory)
    with pytest.raises(PdfLibraryError) as raised:
        reader(content)
    assert type(raised.value) is PdfLibraryError
    assert "out of memory" not in str(raised.value)


# A page list that claims more pages than the file has gives the damaged message.
def test_a_page_that_is_not_in_the_file_gives_the_damaged_message():
    content = make_pdf(1)
    with pytest.raises(ValueError, match=DAMAGED):
        read_range(content, 0, 2)


# Only a plain RuntimeError counts, and only when the message starts with the code.
def test_a_subclass_of_runtime_error_is_not_read_as_a_code():
    class OtherError(RuntimeError):
        pass

    assert not is_file_error(OtherError("code=7: looks like a file error"))


def test_a_code_in_the_middle_of_the_message_is_not_a_file_error():
    assert not is_file_error(RuntimeError("note: code=7: inside the text"))


# read_pages sends the quick check to the pool as check_in_pool (not check_pdf),
# so a library error in it can be sent back to the worker.
def test_read_pages_checks_the_file_with_check_in_pool(monkeypatch):
    sent = []

    def record(pool, work):
        for function, arguments in work:
            sent.append(function)
        raise RuntimeError("stop after recording")

    monkeypatch.setattr(pdf.parallel, "start_in_pool", record)
    with pytest.raises(RuntimeError, match="stop after recording"):
        asyncio.run(read_pages(make_pdf(1), pool=None))
    assert sent == [check_in_pool]


# The error that a pool process sends back survives the trip between processes.
# read_range sends back PageRead objects, which survive the trip between processes.
def test_read_range_gives_page_reads_that_can_be_sent_between_processes():
    pages = read_range(make_pdf_with_a_white_line(3, 1), 0, 3)
    assert pages[0] == PageRead(text="Page 1 of the test file", hidden_kinds=["white"])
    assert pages[2] == PageRead(text="", hidden_kinds=[])
    copy = pickle.loads(pickle.dumps(pages))
    assert copy == pages


# extract_pages still gives plain strings: the text of read_document.
def test_extract_pages_gives_the_text_of_read_document():
    content = make_pdf_with_a_white_line(3, 1)
    texts = []
    for page in read_document(content):
        texts.append(page.text)
    assert extract_pages(content) == texts
    assert texts[0] == "Page 1 of the test file"


def test_a_pdf_library_error_can_be_sent_between_processes():
    error = PdfLibraryError("The PDF library failed: FzErrorSystem.")
    copy = pickle.loads(pickle.dumps(error))
    assert type(copy) is PdfLibraryError
    assert str(copy) == "The PDF library failed: FzErrorSystem."
    # It is not a ValueError, so the job never takes it for a damaged file.
    assert not isinstance(copy, ValueError)
