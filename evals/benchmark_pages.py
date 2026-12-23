"""Measure parallel page reading (spec 04, R6): .venv/bin/python evals/benchmark_pages.py

Reads a made-up 50-page PDF twice: one page after the other in this process
(read_document), and split over a warm pool of 4 processes, the way the worker does it
(read_pages). Both give one PageRead per page (spec 10b, R3). Prints both times.
Passes when the pool is faster.
"""

import asyncio
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from pdf.parallel import new_pool  # noqa: E402
from pdf.parallel import read_pages  # noqa: E402
from pdf.reader import read_document  # noqa: E402

PAGE_COUNT = 50


# A page full of statement-like lines, so the reading takes realistic time.
def make_statement(page_count: int) -> bytes:
    import pymupdf

    with pymupdf.open() as pdf:
        for number in range(page_count):
            page = pdf.new_page()
            y = 50
            for line in range(45):
                amount = number * 1000 + line
                page.insert_text((40, y), f"Line {line} revenue AED 000 {amount:,} cost {line * 37:,}")
                y += 16
        return pdf.tobytes()


def main() -> None:
    content = make_statement(PAGE_COUNT)

    started = time.perf_counter()
    one_by_one = read_document(content)
    one_by_one_seconds = time.perf_counter() - started

    pool = new_pool()
    try:
        started = time.perf_counter()
        in_parallel = asyncio.run(read_pages(content, pool))
        parallel_seconds = time.perf_counter() - started
    finally:
        pool.shutdown()

    assert in_parallel == one_by_one, "the pool read different pages"
    print(f"{PAGE_COUNT} pages: one by one {one_by_one_seconds:.2f} s, "
          f"pool of 4 {parallel_seconds:.2f} s, {one_by_one_seconds / parallel_seconds:.1f}x faster")
    if parallel_seconds < one_by_one_seconds:
        print("PASS")
    else:
        print("FAIL")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
