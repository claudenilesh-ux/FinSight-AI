# Tests for reading pages in a process pool (spec 04, R5). No database needed.

import asyncio
import os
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
    PoolNotReady,
    page_ranges,
    pool_processes,
    pool_size,
    ranges_for,
    read_pages,
    stop_pool,
)
from pdf.reader import check_pdf, extract_pages, pdf_lock

BACKEND = Path(__file__).parents[1]


# A made-up PDF. Page n says "Page n of the test file"; every third page is empty.
def make_pdf(page_count: int) -> bytes:
    with pymupdf.open() as pdf:
        for number in range(1, page_count + 1):
            page = pdf.new_page()
            if number % 3 != 0:
                page.insert_text((60, 60), f"Page {number} of the test file")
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


def test_the_pool_gives_the_same_text_on_50_pages(pool):
    content = make_pdf(50)
    expected = extract_pages(content)
    assert len(expected) == 50
    assert expected[49] == "Page 50 of the test file"
    assert expected[2] == ""
    assert asyncio.run(read_pages(content, pool)) == expected


# The 7/8 page edge: both are read in the pool (one range or four), never in a
# thread of the worker, so they never take the worker's pdf_lock.
def test_seven_and_eight_pages_are_read_in_the_pool(pool, worker_lock_held):
    for page_count in [7, 8]:
        content = make_pdf(page_count)
        pages = asyncio.run(asyncio.wait_for(read_pages(content, pool), 10))
        assert len(pages) == page_count
        assert pages[0] == "Page 1 of the test file"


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
