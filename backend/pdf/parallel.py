# Reads the pages of a PDF in a pool of separate processes; a long one in parallel parts.
#
# The PDF library can only read one file at a time in one process (see pdf_lock in
# reader.py). Separate processes each have their own copy of the library, so four
# processes can read four parts of a long statement at the same time.
#
# Used by the background worker (worker.py). The API itself never reads pages.

import asyncio
import math
import multiprocessing
import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

import pymupdf

from pdf import ocr
from pdf.reader import (
    DAMAGED,
    PageRead,
    check_pdf,
    is_file_error,
    new_ocr_deadline,
    pdf_lock,
    planned_for,
    read_page,
    require_usable,
)

# A file with fewer pages is read as one range: splitting it costs more than it saves.
FEWEST_PAGES_FOR_POOL = 8
# The most parts one file is split into, and the most processes in the pool.
MOST_PARTS = 4
# The most a new pool may take to start and warm up. It normally takes about a second.
WARM_UP_SECONDS = 30


class PoolNotReady(Exception):
    """A new pool did not start in time, or one of its processes died while starting."""


class PdfLibraryError(RuntimeError):
    """A PDF library error that is not about the file, for example out of memory.

    The library's own error cannot be sent from a pool process back to the worker
    (it cannot be pickled), so read_range sends this one with the error's name.
    It is not a ValueError: the job counts the try and runs again later (R-16).
    """


# ---------- Runs inside each pool process ----------


# Stop this pool process when the worker that started it is gone (for example after
# a SIGKILL), so no reading process is left running on its own.
def stop_when_parent_is_gone(parent_pid: int) -> None:
    while True:
        time.sleep(1)
        if os.getppid() != parent_pid:
            # _exit stops at once, without cleanup that could wait for the dead parent.
            os._exit(1)


# The initializer: runs once when a pool process starts.
def watch_parent(parent_pid: int) -> None:
    # A daemon thread does not keep the process alive on its own.
    watcher = threading.Thread(target=stop_when_parent_is_gone, args=(parent_pid,), daemon=True)
    watcher.start()


# A tiny task that makes a pool process start and load the PDF library.
def warm_up() -> int:
    # A short pause, so each of the first tasks goes to a different process.
    time.sleep(0.05)
    return os.getpid()


# Read pages start to end - 1 (counted from 0, like Python's range), each with
# read_page, so hidden text is removed here too (spec 10b, R3).
# plan is the file's OCR plan (spec 03a, R6), made once by plan_in_pool, and
# ocr_deadline the file's OCR time limit, the same for every range. A planned page
# is "skipped" once the time is up, also in a range that waited for a free process.
# Without a plan (tests that read a range directly) no page is read by OCR.
# A page the PDF library cannot read gives the same ValueError as read_document,
# so a damaged file fails at once with its message instead of being tried again.
# Other library errors (for example out of memory) come back as a PdfLibraryError.
def read_range(
    content: bytes,
    start: int,
    end: int,
    plan: dict[int, str] | None = None,
    ocr_deadline: float = math.inf,
) -> list[PageRead]:
    if plan is None:
        plan = {}
    pages = []
    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                for number in range(start, end):
                    planned = planned_for(plan, number, ocr_deadline)
                    pages.append(read_page(pdf[number], planned))
        except pymupdf.mupdf.FzErrorBase as error:
            if is_file_error(error):
                raise ValueError(DAMAGED) from error
            raise library_error(error) from None
        except RuntimeError as error:
            if is_file_error(error):
                raise ValueError(DAMAGED) from error
            raise library_error(error) from None
        except IndexError as error:
            # The file says it has more pages than it really has (a broken page
            # list): the file is damaged (verifier, review round 5).
            raise ValueError(DAMAGED) from error
    return pages


# The quick check (check_pdf), run in a pool process. A library error that is not
# about the file comes back as a PdfLibraryError, like in read_range.
def check_in_pool(content: bytes) -> int:
    try:
        return check_pdf(content)
    except (pymupdf.mupdf.FzErrorBase, RuntimeError) as error:
        raise library_error(error) from None


# The file's OCR plan (spec 03a, R2), made in a pool process, since it opens the PDF.
# Errors are sorted like in read_range: a damaged file gives a ValueError, any other
# library error a PdfLibraryError.
def plan_in_pool(content: bytes, ocr_on: bool) -> dict[int, str]:
    with pdf_lock:
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                require_usable(pdf)
                return ocr.ocr_plan(pdf, ocr_on)
        except pymupdf.mupdf.FzErrorBase as error:
            if is_file_error(error):
                raise ValueError(DAMAGED) from error
            raise library_error(error) from None
        except RuntimeError as error:
            if is_file_error(error):
                raise ValueError(DAMAGED) from error
            raise library_error(error) from None
        except IndexError as error:
            # A broken page list, like in read_range.
            raise ValueError(DAMAGED) from error


# A PdfLibraryError with only the name of the error, never text from the file.
def library_error(error: Exception) -> PdfLibraryError:
    return PdfLibraryError(f"The PDF library failed: {type(error).__name__}.")


# ---------- Runs in the worker ----------


# How many processes the pool gets: at most 4, and never more than the computer has.
def pool_size() -> int:
    cpu_count = os.cpu_count()
    if cpu_count is None:
        cpu_count = 1
    return min(MOST_PARTS, cpu_count)


# Start a pool of processes and wait until every process is ready.
# "spawn" starts each process fresh, which is safe with the threads the worker uses.
# Raises PoolNotReady if the pool is not warm within WARM_UP_SECONDS; the half-started
# pool is stopped, so no process is left behind.
def new_pool() -> ProcessPoolExecutor:
    size = pool_size()
    pool = ProcessPoolExecutor(
        max_workers=size,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=watch_parent,
        initargs=(os.getpid(),),
    )
    try:
        warm_up_pool(pool, size)
    except Exception as error:
        stop_pool(pool)
        raise PoolNotReady(f"The page-reading pool did not start: {type(error).__name__}.") from error
    return pool


# One tiny task per process, so the first real file does not wait for processes to start.
# All the tasks together may take at most WARM_UP_SECONDS.
def warm_up_pool(pool: ProcessPoolExecutor, size: int) -> None:
    deadline = time.monotonic() + WARM_UP_SECONDS
    warm_ups = []
    for _ in range(size):
        warm_ups.append(pool.submit(warm_up))
    for task in warm_ups:
        seconds_left = deadline - time.monotonic()
        if seconds_left < 0:
            seconds_left = 0
        # Raises TimeoutError when the time is up.
        task.result(timeout=seconds_left)


# The pool's processes. Read them before shutdown, which forgets them.
def pool_processes(pool: ProcessPoolExecutor) -> list:
    # _processes is the pool's own list; Python 3.13 has no public way to reach it.
    processes = pool._processes
    if processes is None:
        return []
    return list(processes.values())


# Stop a pool without waiting for its work: cancel what has not started and
# stop every process, also one that is stuck on a page.
# None (no pool) is allowed and does nothing.
def stop_pool(pool: ProcessPoolExecutor | None) -> None:
    if pool is None:
        return
    processes = pool_processes(pool)
    pool.shutdown(wait=False, cancel_futures=True)
    for process in processes:
        process.terminate()


# Split pages 0 .. page_count - 1 into up to `parts` ranges of nearly equal size.
# For example page_ranges(10, 4) gives [(0, 3), (3, 6), (6, 8), (8, 10)].
def page_ranges(page_count: int, parts: int) -> list[tuple[int, int]]:
    if parts > page_count:
        parts = page_count
    base_size = page_count // parts
    # The first `extra` ranges get one page more, so all pages are used.
    extra = page_count % parts

    ranges = []
    start = 0
    for index in range(parts):
        size = base_size
        if index < extra:
            size = size + 1
        ranges.append((start, start + size))
        start = start + size
    return ranges


# The page ranges for one file. A short file is one range: splitting it costs more
# than it saves. A longer file is split into up to 4 ranges.
def ranges_for(page_count: int) -> list[tuple[int, int]]:
    if page_count < FEWEST_PAGES_FOR_POOL:
        return [(0, page_count)]
    return page_ranges(page_count, MOST_PARTS)


# Read every page, in page order, without blocking the event loop.
# Gives the same pages as read_document. Raises a ValueError for a file that cannot be used.
#
# All the PDF work, also the first check and a short file, runs in the pool, never in
# a thread of the worker. A thread cannot be stopped: after a timeout it would go on
# holding the worker's pdf_lock. A pool process is stopped when the job replaces the pool.
#
# Scanned pages are read by OCR when ocr_on is true (spec 03a, R6). The plan and the
# OCR time limit are made once, before any range starts, and every range gets the
# same ones, so the pool gives the same pages as read_document.
async def read_pages(content: bytes, pool: ProcessPoolExecutor, ocr_on: bool = True) -> list[PageRead]:
    tasks = start_in_pool(pool, [(check_in_pool, (content,))])
    page_count = (await finish_in_pool(tasks))[0]

    tasks = start_in_pool(pool, [(plan_in_pool, (content, ocr_on))])
    plan = (await finish_in_pool(tasks))[0]
    ocr_deadline = new_ocr_deadline()

    work = []
    for start, end in ranges_for(page_count):
        work.append((read_range, (content, start, end, plan, ocr_deadline)))
    tasks = start_in_pool(pool, work)
    parts = await finish_in_pool(tasks)

    pages = []
    for part in parts:
        pages.extend(part)
    return pages


# Send each (function, arguments) pair to the pool. Returns one task per pair.
# A pool that was already stopped raises RuntimeError here.
def start_in_pool(pool: ProcessPoolExecutor, work: list) -> list:
    loop = asyncio.get_running_loop()
    tasks = []
    for function, arguments in work:
        tasks.append(loop.run_in_executor(pool, function, *arguments))
    return tasks


# Wait for every task and return their results in order.
async def finish_in_pool(tasks: list) -> list:
    try:
        # asyncio.wait never raises for one task, so a task that the pool cancelled is
        # reported below as a broken pool instead of looking like a stop of the whole job.
        await asyncio.wait(tasks)
    except asyncio.CancelledError:
        # The job itself was stopped (a timeout, Ctrl+C or SIGTERM): drop the work
        # that has not started yet, and let the stop go on to the caller.
        for task in tasks:
            task.cancel()
        raise

    # Look at every task's error, so none is left unread (asyncio warns about those).
    first_error = None
    for task in tasks:
        if task.cancelled():
            error = BrokenProcessPool("The page-reading pool was stopped during the read.")
        else:
            error = task.exception()
        if error is not None and first_error is None:
            first_error = error
    # For example a ValueError for a damaged file, or BrokenProcessPool.
    if first_error is not None:
        raise first_error

    results = []
    for task in tasks:
        results.append(task.result())
    return results
