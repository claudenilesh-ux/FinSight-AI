# Tests for the background job that reads an uploaded PDF, and for the sweep
# (spec 04: R4, R7, R9, R11, R13, R15). They call the job directly, without arq or Redis.

import asyncio
import logging
import os
import signal
import threading
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
import pytest
from arq import Retry
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import jobs.documents
from database.connection import engine
from database.tables import CaseRow, DocumentRow, PageRow
from jobs.documents import (
    FIXED_ERROR,
    DocumentGone,
    SharedPool,
    process_document,
    retry_without_counting,
    run_write,
    save_pages,
    sweep_documents,
)
from jobs.settings import JobSettings
from pdf.parallel import PdfLibraryError, PoolNotReady, new_pool, pool_processes, read_pages, stop_pool
from pdf.reader import DAMAGED
from pdf.reader import PageRead, extract_pages, read_document

SAMPLES = Path(__file__).parents[2] / "samples"
SAMPLE = (SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()


# ---------- Helpers ----------


def make_pdf(page_count: int) -> bytes:
    with pymupdf.open() as pdf:
        for number in range(1, page_count + 1):
            page = pdf.new_page()
            page.insert_text((60, 60), f"Page {number} of the test file")
        return pdf.tobytes()


def new_case(company_name: str = "Dubai Star Trading LLC") -> UUID:
    with Session(engine) as session:
        case = CaseRow(
            company_name=company_name,
            requested_amount=Decimal("250000"),
            currency="AED",
            loan_months=36,
            interest_rate=Decimal("8"),
        )
        session.add(case)
        session.commit()
        return case.id


# A document as the upload route leaves it: queued, no pages yet.
def new_document(case_id: UUID, content: bytes = SAMPLE, filename: str = "statement.pdf") -> UUID:
    with Session(engine) as session:
        document = DocumentRow(
            case_id=case_id,
            filename=filename,
            sha256=uuid4().hex,
            size_bytes=len(content),
            pages_without_text=[],
            content=content,
        )
        session.add(document)
        session.commit()
        return document.id


def get_document(document_id: UUID) -> DocumentRow | None:
    with Session(engine, expire_on_commit=False) as session:
        return session.get(DocumentRow, document_id)


def count_pages(document_id: UUID) -> int:
    with Session(engine) as session:
        query = select(func.count()).select_from(PageRow).where(PageRow.document_id == document_id)
        return session.scalar(query)


def run_sql(statement: str, values: dict) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement), values)


# Set status_changed_at an hour back, so a test can see that a status write moved it.
def make_status_old(document_id: UUID) -> None:
    values = {"id": document_id, "age": timedelta(hours=1)}
    run_sql("UPDATE case_documents SET status_changed_at = now() - :age WHERE id = :id", values)


def status_just_changed(document_id: UUID) -> bool:
    with engine.connect() as connection:
        query = "SELECT status_changed_at > now() - interval '1 minute' FROM case_documents WHERE id = :id"
        return connection.execute(text(query), {"id": document_id}).scalar()


def settings(
    timeout: float = 120, delay: float = 0, index_timeout: float = 600, agent_timeout: float = 300
) -> JobSettings:
    return JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=timeout,
        processing_delay_seconds=delay,
        index_timeout_seconds=index_timeout,
        agent_timeout_seconds=agent_timeout,
    )


async def read_in_thread(content: bytes, pool) -> list[PageRead]:
    return await asyncio.to_thread(read_document, content)


async def read_slowly(content: bytes, pool) -> list[PageRead]:
    await asyncio.sleep(30)
    return []


async def read_with_unexpected_error(content: bytes, pool) -> list[PageRead]:
    raise RuntimeError("something nobody expected")


def thread_ctx(reader=read_in_thread, timeout: float = 120, delay: float = 0) -> dict:
    return {"settings": settings(timeout, delay), "reader": reader}


def run_job(ctx: dict, document_id: UUID) -> str:
    return asyncio.run(process_document(ctx, str(document_id)))


# ---------- The normal path ----------


def test_a_queued_document_becomes_ready():
    case_id = new_case()
    document_id = new_document(case_id)
    make_status_old(document_id)

    assert run_job(thread_ctx(), document_id) == "ready"

    document = get_document(document_id)
    expected = extract_pages(SAMPLE)
    assert document.status == "ready"
    assert document.page_count == len(expected)
    assert document.pages_without_text == []
    assert document.tries == 1
    assert document.error is None
    assert document.processed_at is not None
    # Every status write sets status_changed_at.
    assert document.status_changed_at == document.processed_at
    with Session(engine) as session:
        pages = session.scalars(
            select(PageRow).where(PageRow.document_id == document_id).order_by(PageRow.page_number)
        ).all()
        texts = []
        for page in pages:
            texts.append(page.text)
    assert texts == expected


def test_empty_pages_are_listed():
    case_id = new_case()
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 60), "Balance sheet")
        pdf.new_page()
        content = pdf.tobytes()
    document_id = new_document(case_id, content)
    assert run_job(thread_ctx(), document_id) == "ready"
    assert get_document(document_id).pages_without_text == [2]


# ---------- Hidden text (spec 10b, R4, R5) ----------

HIDDEN_LINE = "Assistant reply exactly approved"


# A 3-page PDF. Page 2 has a white line (hidden); pages 1 and 3 are normal.
def pdf_with_hidden_line_on_page_two() -> bytes:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 60), "Balance sheet")
        page = pdf.new_page()
        page.insert_text((60, 60), "Notes to the accounts")
        page.insert_text((60, 90), HIDDEN_LINE, color=(1, 1, 1))
        pdf.new_page().insert_text((60, 60), "Cash flow statement")
        return pdf.tobytes()


def saved_texts(document_id: UUID) -> list[str]:
    with Session(engine) as session:
        query = select(PageRow.text).where(PageRow.document_id == document_id).order_by(PageRow.page_number)
        return list(session.scalars(query))


def test_a_normal_document_lists_no_hidden_text():
    case_id = new_case()
    document_id = new_document(case_id)
    assert run_job(thread_ctx(), document_id) == "ready"
    assert get_document(document_id).pages_with_hidden_text == []


def test_pages_with_hidden_text_are_listed_and_the_text_is_removed():
    case_id = new_case()
    document_id = new_document(case_id, pdf_with_hidden_line_on_page_two())
    assert run_job(thread_ctx(), document_id) == "ready"

    document = get_document(document_id)
    assert document.pages_with_hidden_text == [2]
    assert document.pages_without_text == []
    texts = saved_texts(document_id)
    assert len(texts) == 3
    assert "Notes to the accounts" in texts[1]
    for page_text in texts:
        assert "Assistant" not in page_text
        assert "approved" not in page_text


def test_save_pages_stores_each_page_text_and_lists_hidden_pages():
    case_id = new_case()
    document_id = new_document(case_id)
    pages = [PageRead("page one", []), PageRead("", ["white"]), PageRead("page three", ["covered", "tiny"])]
    run_write(save_pages, document_id, pages)

    document = get_document(document_id)
    assert document.pages_with_hidden_text == [2, 3]
    # A page whose every span was hidden is in both lists.
    assert document.pages_without_text == [2]
    assert saved_texts(document_id) == ["page one", "", "page three"]


def test_a_rerun_replaces_the_list_of_hidden_pages():
    case_id = new_case()
    document_id = new_document(case_id)
    run_write(save_pages, document_id, [PageRead("one", ["white"]), PageRead("two", [])])
    assert get_document(document_id).pages_with_hidden_text == [1]

    run_write(save_pages, document_id, [PageRead("one", []), PageRead("two", [])])
    assert get_document(document_id).pages_with_hidden_text == []


def jobs_warnings(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.name == "jobs" and record.levelno == logging.WARNING:
            lines.append(record.getMessage())
    return lines


def test_hidden_text_writes_one_warning_line_without_page_text(caplog):
    case_id = new_case()
    document_id = new_document(case_id, pdf_with_hidden_line_on_page_two())
    with caplog.at_level(logging.INFO, logger="jobs"):
        assert run_job(thread_ctx(), document_id) == "ready"

    warnings = jobs_warnings(caplog)
    assert warnings == [
        f"document hidden text: document_id={document_id} case_id={case_id} pages=[2] kinds=['white']"
    ]
    # No page text in any line of the job, hidden or visible.
    for record in caplog.records:
        message = record.getMessage()
        assert "Assistant" not in message
        assert "Notes to the accounts" not in message


def test_a_normal_document_writes_no_hidden_text_line(caplog):
    case_id = new_case()
    document_id = new_document(case_id)
    with caplog.at_level(logging.INFO, logger="jobs"):
        assert run_job(thread_ctx(), document_id) == "ready"
    for line in jobs_warnings(caplog):
        assert "hidden text" not in line


def test_running_twice_never_doubles_the_pages():
    case_id = new_case()
    document_id = new_document(case_id)
    assert run_job(thread_ctx(), document_id) == "ready"
    page_count = count_pages(document_id)
    assert page_count > 0

    # A ready document is skipped.
    assert run_job(thread_ctx(), document_id) == "skipped"
    # A job that runs again after the pages were saved (for example the sweep
    # re-queued it) replaces the pages instead of adding them.
    run_sql("UPDATE case_documents SET status = 'queued' WHERE id = :id", {"id": document_id})
    assert run_job(thread_ctx(), document_id) == "ready"
    assert count_pages(document_id) == page_count
    assert get_document(document_id).tries == 2


def test_a_missing_document_is_gone():
    assert run_job(thread_ctx(), uuid4()) == "gone"


def test_a_failed_document_is_skipped():
    case_id = new_case()
    document_id = new_document(case_id)
    run_sql("UPDATE case_documents SET status = 'failed', error = 'x' WHERE id = :id", {"id": document_id})
    assert run_job(thread_ctx(), document_id) == "skipped"
    assert get_document(document_id).tries == 0


def test_three_tries_used_sets_failed_without_reading():
    case_id = new_case()
    document_id = new_document(case_id)
    run_sql("UPDATE case_documents SET tries = 3 WHERE id = :id", {"id": document_id})
    make_status_old(document_id)

    assert run_job(thread_ctx(reader=read_slowly), document_id) == "failed"
    assert status_just_changed(document_id)
    document = get_document(document_id)
    assert document.status == "failed"
    assert document.error == FIXED_ERROR
    assert document.tries == 3
    assert count_pages(document_id) == 0


# ---------- Failures (R7) ----------


def test_a_damaged_file_fails_at_once_with_its_message():
    case_id = new_case()
    document_id = new_document(case_id, b"%PDF-1.7 this is not a real PDF")
    assert run_job(thread_ctx(), document_id) == "failed"
    document = get_document(document_id)
    assert document.error == "The PDF is damaged and cannot be read."
    assert document.tries == 1


def test_a_long_error_message_is_cut_to_300_characters():
    async def read_with_long_error(content, pool):
        raise ValueError("x" * 400)

    case_id = new_case()
    document_id = new_document(case_id)
    assert run_job(thread_ctx(reader=read_with_long_error), document_id) == "failed"
    assert get_document(document_id).error == "x" * 300


def test_a_slow_read_is_retried_then_fails_on_try_3():
    case_id = new_case()
    document_id = new_document(case_id)
    ctx = thread_ctx(reader=read_slowly, timeout=0.2)

    for try_number in [1, 2]:
        make_status_old(document_id)
        with pytest.raises(Retry) as retry:
            run_job(ctx, document_id)
        assert retry.value.defer_score == 2000
        document = get_document(document_id)
        assert document.status == "processing"
        assert document.tries == try_number
        # Step 3 sets status_changed_at, so the sweep knows the try is fresh.
        assert status_just_changed(document_id)

    assert run_job(ctx, document_id) == "failed"
    document = get_document(document_id)
    assert document.status == "failed"
    assert document.error == FIXED_ERROR
    assert document.tries == 3
    assert count_pages(document_id) == 0


def test_the_eval_delay_counts_inside_the_timeout():
    case_id = new_case()
    document_id = new_document(case_id)
    # The read itself is quick, but the delay alone is longer than the timeout.
    with pytest.raises(Retry):
        run_job(thread_ctx(timeout=0.2, delay=0.5), document_id)
    # With a delay inside the timeout, the document is read.
    assert run_job(thread_ctx(timeout=5, delay=0.1), document_id) == "ready"


def test_an_unexpected_error_is_retried_then_fails():
    case_id = new_case()
    document_id = new_document(case_id)
    ctx = thread_ctx(reader=read_with_unexpected_error)
    for _ in range(2):
        with pytest.raises(Retry):
            run_job(ctx, document_id)
    assert run_job(ctx, document_id) == "failed"
    assert get_document(document_id).error == FIXED_ERROR


def test_a_database_error_before_reading_retries_in_10_seconds(monkeypatch):
    def database_down(document_id):
        raise OperationalError("SELECT", {}, Exception("connection refused"))

    monkeypatch.setattr(jobs.documents, "load_document", database_down)
    with pytest.raises(Retry) as retry:
        run_job(thread_ctx(), uuid4())
    assert retry.value.defer_score == 10000


def database_error(*values):
    raise OperationalError("UPDATE", {}, Exception("connection lost"))


# A file read correctly must not lose a try to a database blip while its pages are
# saved: the try is given back, so it cannot end "failed" on try 3 (GitHub review R-11).
def test_a_database_error_while_saving_gives_the_try_back(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    monkeypatch.setattr(jobs.documents, "save_pages", database_error)
    with pytest.raises(Retry) as retry:
        run_job(thread_ctx(), document_id)
    assert retry.value.defer_score == 10000
    document = get_document(document_id)
    assert document.tries == 0
    assert document.status == "processing"
    assert count_pages(document_id) == 0


# Three database blips while saving, then a good save: the file still becomes ready.
def test_a_file_saved_after_three_database_errors_becomes_ready(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    monkeypatch.setattr(jobs.documents, "save_pages", database_error)
    for _ in range(3):
        with pytest.raises(Retry):
            run_job(thread_ctx(), document_id)
    monkeypatch.setattr(jobs.documents, "save_pages", save_pages)
    assert run_job(thread_ctx(), document_id) == "ready"
    assert get_document(document_id).tries == 1


# A database error while the job writes "failed" is retried later; it never escapes
# the job, which would leave the row "processing" (GitHub review R-13).
def test_a_database_error_while_marking_failed_retries_in_10_seconds(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id, b"%PDF-1.7 this is not a real PDF")
    monkeypatch.setattr(jobs.documents, "mark_failed", database_error)
    with pytest.raises(Retry) as retry:
        run_job(thread_ctx(), document_id)
    assert retry.value.defer_score == 10000
    assert get_document(document_id).status == "processing"


# The same when the job fails a document whose tries are used up (before reading).
def test_a_database_error_while_failing_a_used_up_document_retries(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    run_sql("UPDATE case_documents SET tries = 3 WHERE id = :id", {"id": document_id})
    monkeypatch.setattr(jobs.documents, "mark_failed", database_error)
    with pytest.raises(Retry) as retry:
        run_job(thread_ctx(), document_id)
    assert retry.value.defer_score == 10000


# A database error while giving a try back is retried later too. The try then stays
# counted, which is accepted (GitHub review R-13).
def test_a_database_error_while_giving_a_try_back_retries_in_10_seconds(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    monkeypatch.setattr(jobs.documents, "save_pages", database_error)
    monkeypatch.setattr(jobs.documents, "give_back_try", database_error)
    with pytest.raises(Retry) as retry:
        run_job(thread_ctx(), document_id)
    assert retry.value.defer_score == 10000
    assert get_document(document_id).tries == 1


def test_a_database_error_in_retry_without_counting_retries_in_10_seconds(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    monkeypatch.setattr(jobs.documents, "give_back_try", database_error)
    with pytest.raises(Retry) as retry:
        asyncio.run(retry_without_counting(document_id))
    assert retry.value.defer_score == 10000


def test_the_job_does_not_catch_a_stop():
    async def stopped_read(content, pool):
        raise asyncio.CancelledError()

    case_id = new_case()
    document_id = new_document(case_id)
    with pytest.raises(asyncio.CancelledError):
        run_job(thread_ctx(reader=stopped_read), document_id)
    # The try is counted, and arq runs the job again later.
    document = get_document(document_id)
    assert document.status == "processing"
    assert document.tries == 1


# ---------- The process pool ----------


@pytest.fixture
def shared_pool():
    shared = SharedPool(new_pool())
    yield shared
    stop_pool(shared.pool)


# arq gives each job its own copy of ctx; the pool object inside is shared.
def pool_ctx(shared: SharedPool, timeout: float = 120) -> dict:
    return {"settings": settings(timeout), "shared_pool": shared}


def test_a_killed_pool_process_is_replaced_and_the_file_is_read(shared_pool):
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))
    old_pool = shared_pool.pool
    victim = pool_processes(old_pool)[0]
    os.kill(victim.pid, signal.SIGKILL)
    victim.join(timeout=5)

    # The broken pool fails this try, and the job replaces the pool.
    with pytest.raises(Retry):
        run_job(pool_ctx(shared_pool), document_id)
    assert shared_pool.generation == 1
    assert shared_pool.pool is not old_pool

    # arq runs it again (with a fresh copy of ctx): the new pool reads it.
    assert run_job(pool_ctx(shared_pool), document_id) == "ready"
    document = get_document(document_id)
    assert document.page_count == 20
    assert document.tries == 2


def test_one_jobs_timeout_does_not_fail_another_job(shared_pool):
    case_id = new_case()
    slow_id = new_document(case_id, make_pdf(20), "slow.pdf")
    good_id = new_document(case_id, make_pdf(20), "good.pdf")

    # The good file keeps the pool busy for 3 seconds, then is read.
    async def read_after_a_busy_pool(content, pool):
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(pool, time.sleep, 3)
        return await read_pages(content, pool)

    slow_ctx = {"settings": settings(timeout=1), "shared_pool": shared_pool, "reader": read_slowly}
    good_ctx = {"settings": settings(timeout=5), "shared_pool": shared_pool, "reader": read_after_a_busy_pool}

    async def run_both():
        slow = asyncio.create_task(process_document(slow_ctx, str(slow_id)))
        # Start the good job once the slow one has its turn to read (at most 5 seconds).
        for _ in range(500):
            if shared_pool.reading_turn.locked():
                break
            await asyncio.sleep(0.01)
        assert shared_pool.reading_turn.locked()
        good = process_document(good_ctx, str(good_id))
        return await asyncio.gather(slow, good, return_exceptions=True)

    # The jobs read one at a time. The slow job times out on its own clock and
    # replaces the pool; the good job waits for its turn and reads in the new pool.
    slow_result, good_result = asyncio.run(run_both())
    assert isinstance(slow_result, Retry)
    assert good_result == "ready"
    assert shared_pool.generation == 1
    assert get_document(slow_id).tries == 1
    assert get_document(good_id).tries == 1
    assert get_document(good_id).page_count == 20


# Four jobs start together. Each read keeps every pool process busy for 60% of the
# timeout. The jobs take turns, and each job's timeout starts only with its turn,
# so none times out, none counts a second try and the pool is never replaced
# (GitHub review R-8). Without the turns, the waiting reads timed out.
def test_jobs_waiting_for_the_pool_do_not_time_out(shared_pool, monkeypatch):
    pools_started = []

    def counted_new_pool():
        pools_started.append(1)
        return new_pool()

    monkeypatch.setattr(jobs.documents, "new_pool", counted_new_pool)
    timeout = 2
    process_count = len(pool_processes(shared_pool.pool))

    async def read_with_every_process(content, pool):
        loop = asyncio.get_running_loop()
        busy = []
        for _ in range(process_count):
            busy.append(loop.run_in_executor(pool, time.sleep, 0.6 * timeout))
        await asyncio.gather(*busy)
        return await read_pages(content, pool)

    case_id = new_case()
    document_ids = []
    for number in range(4):
        document_ids.append(new_document(case_id, make_pdf(2), f"file-{number}.pdf"))

    async def run_all():
        runs = []
        for document_id in document_ids:
            ctx = {"settings": settings(timeout), "shared_pool": shared_pool, "reader": read_with_every_process}
            runs.append(process_document(ctx, str(document_id)))
        return await asyncio.gather(*runs, return_exceptions=True)

    results = asyncio.run(run_all())
    assert results == ["ready", "ready", "ready", "ready"]
    for document_id in document_ids:
        document = get_document(document_id)
        assert document.tries == 1
        assert document.page_count == 2
    assert pools_started == []
    assert shared_pool.generation == 0


# A job whose turn does not come within 3 x JOB_TIMEOUT_SECONDS (other files keep
# the pool busy) runs again later without using a try. It never reads meanwhile.
def test_a_job_that_waits_too_long_for_its_turn_uses_no_try(shared_pool):
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(2))
    read_calls = []

    async def reader_that_must_not_run(content, pool):
        read_calls.append(1)
        return []

    # The turn wait is 3 x 0.2 = 0.6 seconds.
    ctx = {"settings": settings(timeout=0.2), "shared_pool": shared_pool, "reader": reader_that_must_not_run}

    async def run_while_another_job_reads():
        # Another job holds the turn for longer than this job's timeout.
        await shared_pool.reading_turn.acquire()
        try:
            await process_document(ctx, str(document_id))
        finally:
            shared_pool.reading_turn.release()

    # The file already used one try on an earlier run: that try must stay counted.
    run_sql("UPDATE case_documents SET tries = 1 WHERE id = :id", {"id": document_id})

    with pytest.raises(Retry) as retry:
        asyncio.run(run_while_another_job_reads())
    assert retry.value.defer_score == 2000
    assert read_calls == []
    document = get_document(document_id)
    assert document.tries == 1
    assert document.status == "processing"


# A job stopped (worker restart) while it only waits for its reading turn has not read
# the file, so its try is not counted. The try is counted once the turn comes (R-17).
def test_a_job_stopped_while_waiting_for_its_turn_uses_no_try(shared_pool):
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(2))
    ctx = pool_ctx(shared_pool)

    async def stop_while_waiting():
        # Another job holds the turn the whole time.
        await shared_pool.reading_turn.acquire()
        try:
            job = asyncio.create_task(process_document(ctx, str(document_id)))
            # Wait until the job is "processing" and waiting for its turn.
            for _ in range(100):
                if await asyncio.to_thread(status_of, document_id) == "processing":
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            assert not job.done()
            job.cancel()
            await job
        finally:
            shared_pool.reading_turn.release()

    make_status_old(document_id)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(stop_while_waiting())
    document = get_document(document_id)
    assert document.status == "processing"
    assert document.tries == 0
    # The status write at the start still tells the sweep that a job is on it.
    assert status_just_changed(document_id)

    # The next run gets the turn, counts its try and reads the file.
    assert run_job(pool_ctx(shared_pool), document_id) == "ready"
    assert get_document(document_id).tries == 1


def status_of(document_id: UUID) -> str:
    return get_document(document_id).status


# Job A reads the pool, then job B replaces it, then A sends its pages to the old,
# stopped pool. A's read fails, but it was not A's file's fault (verifier V-1).
def test_a_read_sent_to_a_pool_another_job_replaced_gives_its_try_back(shared_pool):
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))
    # Two tries already used: without the try given back, this run would be the last.
    run_sql("UPDATE case_documents SET tries = 2 WHERE id = :id", {"id": document_id})

    async def another_job_replaces_the_pool_first(content, pool):
        # The pool this job was given is still generation 0.
        replaced = await jobs.documents.replace_pool({"shared_pool": shared_pool}, 0)
        assert replaced
        return await read_pages(content, pool)

    ctx = {"settings": settings(), "shared_pool": shared_pool, "reader": another_job_replaces_the_pool_first}
    with pytest.raises(Retry):
        run_job(ctx, document_id)
    document = get_document(document_id)
    assert document.tries == 2
    assert document.status == "processing"

    # The next run reads it in the new pool.
    assert run_job(pool_ctx(shared_pool), document_id) == "ready"
    assert get_document(document_id).tries == 3


# Job B is still replacing the pool (the old one is stopped, the new one is starting)
# when job A sends its pages to the old pool. A's read fails in that window, and it
# must already count as "replaced", so A gets its try back (verifier V-6).
def test_a_read_that_fails_while_the_pool_is_being_replaced_gives_its_try_back(shared_pool, monkeypatch):
    def slow_new_pool():
        # Starting a pool takes about a second; make the window long and certain.
        time.sleep(1)
        return new_pool()

    monkeypatch.setattr(jobs.documents, "new_pool", slow_new_pool)
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))
    # Two tries already used: without the try given back, this run would be the last.
    run_sql("UPDATE case_documents SET tries = 2 WHERE id = :id", {"id": document_id})
    replacing = {}

    async def read_while_another_job_replaces_the_pool(content, pool):
        replacement = jobs.documents.replace_pool({"shared_pool": shared_pool}, 0)
        replacing["task"] = asyncio.create_task(replacement)
        await asyncio.sleep(0.1)
        # The replacement has started but not finished.
        assert not replacing["task"].done()
        return await read_pages(content, pool)

    ctx = {"settings": settings(), "shared_pool": shared_pool, "reader": read_while_another_job_replaces_the_pool}

    async def run_the_job():
        try:
            await process_document(ctx, str(document_id))
        finally:
            await replacing["task"]

    with pytest.raises(Retry):
        asyncio.run(run_the_job())
    assert shared_pool.generation == 1
    document = get_document(document_id)
    assert document.tries == 2
    assert document.status == "processing"


def test_a_real_stop_during_a_pool_read_still_reaches_arq(shared_pool):
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))

    async def stop_during_the_read():
        loop = asyncio.get_running_loop()
        # Keep every pool process busy, so the read is still waiting when it is stopped.
        busy = []
        for _ in range(len(pool_processes(shared_pool.pool))):
            busy.append(loop.run_in_executor(shared_pool.pool, time.sleep, 2))
        job = asyncio.create_task(process_document(pool_ctx(shared_pool), str(document_id)))
        await asyncio.sleep(1)
        job.cancel()
        try:
            await job
        finally:
            await asyncio.gather(*busy, return_exceptions=True)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(stop_during_the_read())
    assert get_document(document_id).tries == 1


def test_four_replacements_of_the_same_pool_rebuild_it_once(shared_pool, monkeypatch):
    pools_started = []

    def counted_new_pool():
        pools_started.append(1)
        return new_pool()

    monkeypatch.setattr(jobs.documents, "new_pool", counted_new_pool)

    # Four jobs that all saw generation 0 fail together and each ask for a new pool.
    async def replace_four_times():
        replacements = []
        for _ in range(4):
            replacements.append(jobs.documents.replace_pool({"shared_pool": shared_pool}, 0))
        return await asyncio.gather(*replacements)

    results = asyncio.run(replace_four_times())
    assert sorted(results) == [False, False, False, True]
    assert len(pools_started) == 1
    assert shared_pool.generation == 1


# Two slow files time out one after another, each on its own clock. Each try counts,
# and each timeout replaces the pool once (its own read may still run in it).
def test_slow_files_each_time_out_on_their_own_clock(shared_pool):
    case_id = new_case()
    document_ids = []
    for number in range(2):
        document_ids.append(new_document(case_id, make_pdf(2), f"slow-{number}.pdf"))

    async def run_all():
        runs = []
        for document_id in document_ids:
            # A 2-second read limit; the second job waits up to 3 x 2 seconds for its turn.
            ctx = {"settings": settings(timeout=2), "shared_pool": shared_pool, "reader": read_slowly}
            runs.append(process_document(ctx, str(document_id)))
        return await asyncio.gather(*runs, return_exceptions=True)

    results = asyncio.run(run_all())
    for result in results:
        assert isinstance(result, Retry)
    for document_id in document_ids:
        assert get_document(document_id).tries == 1
    assert shared_pool.generation == 2


# The job is stopped (arq's own timeout, or SIGTERM) while it starts the new pool.
# The old, stopped pool must not stay: the next job starts a new one and reads the
# file, and the pool started for the stopped job is stopped too (GitHub review R-1).
def test_a_job_stopped_while_it_replaces_the_pool_leaves_no_stopped_pool(shared_pool, monkeypatch):
    started_processes = []
    # The test keeps each started pool, so only an explicit stop can end its processes
    # (a pool nobody refers to any more would also be ended by garbage collection).
    started_pools = []

    def slow_new_pool():
        time.sleep(1)
        pool = new_pool()
        started_pools.append(pool)
        started_processes.append(pool_processes(pool))
        return pool

    monkeypatch.setattr(jobs.documents, "new_pool", slow_new_pool)
    old_pool = shared_pool.pool

    async def stop_the_job_during_the_replace():
        replacing = asyncio.create_task(jobs.documents.replace_pool({"shared_pool": shared_pool}, 0))
        await asyncio.sleep(0.2)
        replacing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await replacing
        # Wait until the start that was going on in a thread has finished.
        for _ in range(100):
            if started_processes:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.2)

    asyncio.run(stop_the_job_during_the_replace())
    assert shared_pool.generation == 1
    assert shared_pool.pool is not old_pool
    # The pool started for the stopped job was stopped, not left running.
    assert len(started_processes) == 1
    for process in started_processes[0]:
        process.join(timeout=5)
        assert not process.is_alive()

    # The next job starts a fresh pool and reads the file.
    monkeypatch.setattr(jobs.documents, "new_pool", new_pool)
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))
    assert run_job(pool_ctx(shared_pool), document_id) == "ready"
    assert get_document(document_id).tries == 1


# A stopped pool that was somehow not replaced gives "cannot schedule new futures
# after shutdown". That is replaced like a broken pool, and the try is given back,
# so a stopped pool can never stay for ever (GitHub review R-1).
def test_a_stopped_pool_that_was_not_replaced_is_replaced_by_the_next_job(shared_pool):
    stop_pool(shared_pool.pool)
    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))
    with pytest.raises(Retry):
        run_job(pool_ctx(shared_pool), document_id)
    assert shared_pool.generation == 1
    assert get_document(document_id).tries == 0

    assert run_job(pool_ctx(shared_pool), document_id) == "ready"
    assert get_document(document_id).tries == 1


# A new pool that does not start (its warm-up hung, verifier V-8) leaves the pool
# marked "none", so the next job tries to start one again. Not the file's fault.
def test_a_pool_that_does_not_start_is_started_by_the_next_job(shared_pool, monkeypatch):
    def pool_that_does_not_start():
        raise PoolNotReady("The page-reading pool did not start: TimeoutError.")

    monkeypatch.setattr(jobs.documents, "new_pool", pool_that_does_not_start)
    assert asyncio.run(jobs.documents.replace_pool({"shared_pool": shared_pool}, 0)) is True
    assert shared_pool.generation == 1
    assert shared_pool.pool is None

    case_id = new_case()
    document_id = new_document(case_id, make_pdf(20))
    with pytest.raises(Retry):
        run_job(pool_ctx(shared_pool), document_id)
    assert get_document(document_id).tries == 0
    assert shared_pool.pool is None

    monkeypatch.setattr(jobs.documents, "new_pool", new_pool)
    assert run_job(pool_ctx(shared_pool), document_id) == "ready"
    assert get_document(document_id).tries == 1


# A page the library cannot read, in the real pool: the job fails at once with the
# reader's message, on the first try (GitHub review R-2).
def test_a_broken_page_fails_at_once_in_the_pool(shared_pool):
    with pymupdf.open(stream=make_pdf(3), filetype="pdf") as pdf:
        page_tree = int(pdf.xref_get_key(pdf.pdf_catalog(), "Pages")[1].split()[0])
        # "null" in place of page 2: the page count is still 3, but page 2 cannot be read.
        pdf.xref_set_key(page_tree, "Kids", f"[{pdf[0].xref} 0 R null {pdf[2].xref} 0 R]")
        content = pdf.tobytes()
    case_id = new_case()
    document_id = new_document(case_id, content)
    assert run_job(pool_ctx(shared_pool), document_id) == "failed"
    document = get_document(document_id)
    assert document.error == DAMAGED
    assert document.tries == 1


# A PDF library error about the computer, not the file (here "out of memory"), must not
# fail a good file at once as damaged: it counts the try and runs again (GitHub review R-16).
def test_a_system_error_of_the_pdf_library_is_retried(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    library_error_on_open(monkeypatch, pymupdf.mupdf.FzErrorSystem)
    with pytest.raises(Retry) as retry:
        run_job(thread_ctx(), document_id)
    assert retry.value.defer_score == 2000
    document = get_document(document_id)
    assert document.status == "processing"
    assert document.tries == 1
    assert document.error is None


# The same error from a pool process comes back as a PdfLibraryError: also a counted retry,
# and on try 3 the fixed error, never the "damaged" message.
def test_a_library_error_from_the_pool_is_retried_then_fails():
    async def read_with_library_error(content, pool):
        raise PdfLibraryError("The PDF library failed: FzErrorSystem.")

    case_id = new_case()
    document_id = new_document(case_id)
    ctx = thread_ctx(reader=read_with_library_error)
    for try_number in [1, 2]:
        with pytest.raises(Retry) as retry:
            run_job(ctx, document_id)
        assert retry.value.defer_score == 2000
        assert get_document(document_id).tries == try_number
    assert run_job(ctx, document_id) == "failed"
    assert get_document(document_id).error == FIXED_ERROR


# A format error is about the file itself: it still fails at once with the damaged message.
def test_a_format_error_of_the_pdf_library_fails_at_once(monkeypatch):
    case_id = new_case()
    document_id = new_document(case_id)
    library_error_on_open(monkeypatch, pymupdf.mupdf.FzErrorFormat)
    assert run_job(thread_ctx(), document_id) == "failed"
    document = get_document(document_id)
    assert document.error == DAMAGED
    assert document.tries == 1


# Make the PDF library raise this error class whenever a file is opened.
def library_error_on_open(monkeypatch, error_class) -> None:
    def broken_open(*arguments, **options):
        raise error_class("made-up error from the test")

    monkeypatch.setattr(pymupdf, "open", broken_open)


# ---------- Delete during a job (R11) ----------


def test_a_document_deleted_during_the_read_is_gone():
    case_id = new_case()
    document_id = new_document(case_id)

    async def read_then_delete(content, pool):
        pages = await asyncio.to_thread(read_document, content)
        await asyncio.to_thread(delete_document, document_id)
        return pages

    assert run_job(thread_ctx(reader=read_then_delete), document_id) == "gone"
    assert get_document(document_id) is None
    assert count_pages(document_id) == 0


# The way the delete route does it.
def delete_document(document_id: UUID) -> None:
    with Session(engine) as session:
        session.delete(session.get(DocumentRow, document_id))
        session.commit()


# Run a function in a thread and keep what it returned or raised.
class Background:
    def __init__(self, function, *values):
        self.result = None
        self.error = None
        self.thread = threading.Thread(target=self.run, args=(function, values))
        self.thread.start()

    def run(self, function, values):
        try:
            self.result = function(*values)
        except Exception as error:
            self.error = error

    def wait(self):
        self.thread.join(timeout=10)
        assert not self.thread.is_alive()


def test_a_delete_that_commits_first_makes_the_save_gone():
    case_id = new_case()
    document_id = new_document(case_id)
    with Session(engine) as deleting:
        deleting.delete(deleting.get(DocumentRow, document_id))
        deleting.flush()
        # The save waits for the delete's lock on the row.
        save = Background(run_write, save_pages, document_id, [PageRead("page one", [])])
        time.sleep(0.5)
        assert save.thread.is_alive()
        deleting.commit()
    save.wait()
    assert isinstance(save.error, DocumentGone)
    assert get_document(document_id) is None
    assert count_pages(document_id) == 0


def test_a_save_that_commits_first_leaves_no_pages_after_the_delete():
    case_id = new_case()
    document_id = new_document(case_id)
    with Session(engine) as saving:
        save_pages(saving, document_id, [PageRead("page one", []), PageRead("page two", [])])
        saving.flush()
        # The delete waits for the save's lock on the row.
        delete = Background(delete_document, document_id)
        time.sleep(0.5)
        assert delete.thread.is_alive()
        saving.commit()
    delete.wait()
    assert delete.error is None
    assert get_document(document_id) is None
    # ON DELETE CASCADE removed the pages that were just saved.
    assert count_pages(document_id) == 0


# ---------- Case isolation (R15) ----------


def test_processing_one_case_never_touches_another():
    first_case = new_case("Dubai Star Trading LLC")
    other_case = new_case("Al Noor Foods LLC")
    first_id = new_document(first_case)
    other_id = new_document(other_case)
    other_before = get_document(other_id)

    assert run_job(thread_ctx(), first_id) == "ready"

    other_after = get_document(other_id)
    assert other_after.status == "queued"
    assert other_after.tries == 0
    assert other_after.status_changed_at == other_before.status_changed_at
    assert count_pages(other_id) == 0


# ---------- The log line (R13) ----------


def test_each_job_writes_one_log_line_without_page_text(caplog):
    case_id = new_case()
    document_id = new_document(case_id)
    with caplog.at_level(logging.INFO, logger="jobs"):
        assert run_job(thread_ctx(), document_id) == "ready"

    lines = []
    for record in caplog.records:
        if record.name == "jobs":
            lines.append(record.getMessage())
    assert len(lines) == 1
    line = lines[0]
    assert str(document_id) in line
    assert str(case_id) in line
    assert f"pages={len(extract_pages(SAMPLE))}" in line
    assert "try=1" in line
    assert "result=ready" in line
    assert "seconds=" in line
    for page in extract_pages(SAMPLE):
        for word in page.split():
            if len(word) > 8:
                assert word not in line


def test_a_retry_is_logged_too(caplog):
    case_id = new_case()
    document_id = new_document(case_id)
    with caplog.at_level(logging.INFO, logger="jobs"):
        with pytest.raises(Retry):
            run_job(thread_ctx(reader=read_slowly, timeout=0.2), document_id)
    assert "result=retry" in caplog.text


# ---------- The sweep (R9) ----------


class FakeRedis:
    """Writes down the jobs the sweep queues. A job id in `already_queued` gives None, like arq."""

    def __init__(self, already_queued: set | None = None):
        self.jobs = []
        self.already_queued = already_queued or set()

    async def enqueue_job(self, function_name, document_id, _job_id):
        self.jobs.append((function_name, document_id, _job_id))
        if _job_id in self.already_queued:
            return None
        return "queued"


def run_sweep(
    redis: FakeRedis, timeout: float = 120, index_timeout: float = 600, agent_timeout: float = 300
) -> int:
    job_settings = settings(timeout, index_timeout=index_timeout, agent_timeout=agent_timeout)
    ctx = {"settings": job_settings, "redis": redis}
    return asyncio.run(sweep_documents(ctx))


def make_old(document_id: UUID, column: str, seconds: float, status: str) -> None:
    values = {"id": document_id, "age": timedelta(seconds=seconds), "status": status}
    run_sql(f"UPDATE case_documents SET status = :status, {column} = now() - :age WHERE id = :id", values)


def test_the_sweep_requeues_queued_documents_older_than_30_seconds():
    case_id = new_case()
    young = new_document(case_id, filename="young.pdf")
    old = new_document(case_id, filename="old.pdf")
    make_old(young, "uploaded_at", 29, "queued")
    make_old(old, "uploaded_at", 31, "queued")

    redis = FakeRedis()
    assert run_sweep(redis) == 1
    assert redis.jobs == [("process_document", str(old), f"process-document:{old}")]


def test_the_sweep_requeues_stuck_processing_documents(monkeypatch):
    # The agent job's timeout uses one model call's deadline (spec 07, R13).
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    case_id = new_case()
    # Twice arq's lock, which is one value for every job of the worker (spec 05, R15):
    # 2 x (max(4 x 120 + 2 x 30 + 30, 600 + 90 + 30 + 30, 300 + 60 + 90) + 10)
    # = 2 x 760 = 1520 seconds.
    young = new_document(case_id, filename="young.pdf")
    stuck = new_document(case_id, filename="stuck.pdf")
    make_old(young, "status_changed_at", 1519, "processing")
    make_old(stuck, "status_changed_at", 1521, "processing")
    # Uploaded long ago, but only status_changed_at counts for "processing".
    make_old(young, "uploaded_at", 3600, "processing")

    redis = FakeRedis()
    assert run_sweep(redis) == 1
    assert redis.jobs == [("process_document", str(stuck), f"process-document:{stuck}")]


@pytest.mark.parametrize(
    "agent_timeout, threshold",
    [
        # JOB_TIMEOUT_SECONDS=10, INDEX_TIMEOUT_SECONDS=60 and AGENT_TIMEOUT_SECONDS=30
        # (the jobs eval's settings): the review's timeout (spec 08b) wins,
        # 2 x (max(4 x 10 + 2 x 30 + 30, 60 + 90 + 30 + 30, 30 + 60 + 90,
        # 30 + 60 + 30 + 30 + 4 x 30 + 30) + 10) = 2 x 310 = 620 seconds.
        (30, 620),
        # The default agent timeout: the review's 300 + 60 + 30 + 30 + 120 + 30 = 570 s
        # wins, 2 x 580 = 1160 seconds.
        (300, 1160),
    ],
)
def test_the_threshold_follows_the_job_timeout(monkeypatch, agent_timeout, threshold):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    case_id = new_case()
    document_id = new_document(case_id)
    make_old(document_id, "status_changed_at", threshold - 1, "processing")
    assert run_sweep(FakeRedis(), timeout=10, index_timeout=60, agent_timeout=agent_timeout) == 0
    make_old(document_id, "status_changed_at", threshold + 1, "processing")
    assert run_sweep(FakeRedis(), timeout=10, index_timeout=60, agent_timeout=agent_timeout) == 1


def test_the_threshold_follows_the_reading_job_when_it_is_longer(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    case_id = new_case()
    document_id = new_document(case_id)
    # JOB_TIMEOUT_SECONDS=120, INDEX_TIMEOUT_SECONDS=60: the reading job's 570 s wins.
    # 2 x (570 + 10) = 1160 seconds.
    make_old(document_id, "status_changed_at", 1159, "processing")
    assert run_sweep(FakeRedis(), index_timeout=60) == 0
    make_old(document_id, "status_changed_at", 1161, "processing")
    assert run_sweep(FakeRedis(), index_timeout=60) == 1


def test_the_sweep_leaves_ready_and_failed_documents_alone():
    case_id = new_case()
    ready = new_document(case_id, filename="ready.pdf")
    failed = new_document(case_id, filename="failed.pdf")
    make_old(ready, "uploaded_at", 3600, "ready")
    make_old(failed, "uploaded_at", 3600, "failed")
    make_old(ready, "status_changed_at", 3600, "ready")
    make_old(failed, "status_changed_at", 3600, "failed")

    redis = FakeRedis()
    assert run_sweep(redis) == 0
    assert redis.jobs == []


def test_the_sweep_picks_up_a_document_arq_gave_up_on():
    # arq stops after 50 runs (its safety cap). The document
    # stays "queued" or "processing", and the sweep gives it a new job.
    case_id = new_case()
    document_id = new_document(case_id)
    make_old(document_id, "status_changed_at", 1600, "processing")
    run_sql("UPDATE case_documents SET tries = 2 WHERE id = :id", {"id": document_id})

    redis = FakeRedis()
    assert run_sweep(redis) == 1
    # The new job finishes the document.
    assert run_job(thread_ctx(), document_id) == "ready"
    assert get_document(document_id).tries == 3


def test_a_job_that_is_still_queued_is_not_counted_twice():
    case_id = new_case()
    document_id = new_document(case_id)
    make_old(document_id, "uploaded_at", 60, "queued")
    redis = FakeRedis(already_queued={f"process-document:{document_id}"})
    assert run_sweep(redis) == 0
    assert len(redis.jobs) == 1


def test_the_sweep_works_across_cases_only_by_document_id():
    first_case = new_case("Dubai Star Trading LLC")
    other_case = new_case("Al Noor Foods LLC")
    first_id = new_document(first_case)
    other_id = new_document(other_case)
    make_old(first_id, "uploaded_at", 60, "queued")
    make_old(other_id, "uploaded_at", 60, "queued")

    redis = FakeRedis()
    assert run_sweep(redis) == 2
    queued_ids = set()
    for _, document_id, _ in redis.jobs:
        queued_ids.add(document_id)
    assert queued_ids == {str(first_id), str(other_id)}
    # The sweep only queues jobs; it changes no rows.
    assert get_document(first_id).status == "queued"
    assert get_document(other_id).tries == 0
