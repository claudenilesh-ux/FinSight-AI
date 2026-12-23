# Tests for the search index job, its sweep and the worker's time limits (spec 05, R8, R10 to R16).

import ast
import asyncio
import logging
import math
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import redis
from arq import Retry
from arq.connections import RedisSettings, create_pool
from arq.worker import Worker
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.orm import Session

import ai.gateway
import jobs.indexing
import worker
from ai.mock_embedding import mock_vector
from ai.providers import MOCK_EMBEDDING_MODEL, EmbeddingAnswer, Embedder, ProviderUnavailable
from database.connection import engine
from database.tables import CaseRow, ChunkRow, DocumentRow, PageRow
from jobs.documents import DocumentGone, process_document, run_write
from jobs.indexing import (
    FIXED_INDEX_ERROR,
    INDEX_ARQ_MOST_TRIES,
    TOO_MUCH_TEXT_ERROR,
    IndexingTurn,
    busy_retry_seconds,
    index_document,
    save_chunks,
    sweep_search_index,
)
from jobs.queue import INDEX_DOCUMENT, PROCESS_DOCUMENT, index_job_id_for, job_id_for
from jobs.settings import JobSettings, SettingsError, read_job_settings
from jobs.time_limits import arq_index_timeout, arq_job_timeout, worker_lock_seconds
from pdf.reader import PageRead, read_document
from rag.chunking import ChunkDraft

BACKEND = Path(__file__).parents[1]
SAMPLE = (Path(__file__).parents[2] / "samples" / "dubai-star-trading-2025.pdf").read_bytes()

# Three pages, three chunks. The words are made up for the tests.
PAGES = [
    "Note 1. General information\nDubai Star Trading LLC sells kitchen equipment.",
    "Note 2. Bank facilities\nThe company has a working capital line from Gulf Crescent Bank.",
    "Note 3. Going concern\nThe directors expect trading to continue.",
]


# ---------- Helpers ----------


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


# A document whose pages were read: status "ready", search_status "waiting".
def new_ready_document(case_id: UUID, pages: list[str] = PAGES, filename: str = "notes.pdf") -> UUID:
    with Session(engine) as session:
        document = DocumentRow(
            case_id=case_id,
            filename=filename,
            sha256=uuid4().hex,
            size_bytes=len(SAMPLE),
            pages_without_text=[],
            content=SAMPLE,
            status="ready",
            page_count=len(pages),
        )
        session.add(document)
        session.flush()
        for number in range(len(pages)):
            session.add(PageRow(document_id=document.id, page_number=number + 1, text=pages[number]))
        session.commit()
        return document.id


# A document as the upload route leaves it: queued, no pages yet.
def new_queued_document(case_id: UUID) -> UUID:
    with Session(engine) as session:
        document = DocumentRow(
            case_id=case_id,
            filename="statement.pdf",
            sha256=uuid4().hex,
            size_bytes=len(SAMPLE),
            pages_without_text=[],
            content=SAMPLE,
        )
        session.add(document)
        session.commit()
        return document.id


def get_document(document_id: UUID) -> DocumentRow | None:
    with Session(engine, expire_on_commit=False) as session:
        return session.get(DocumentRow, document_id)


def get_chunks(document_id: UUID) -> list[ChunkRow]:
    query = select(ChunkRow).where(ChunkRow.document_id == document_id).order_by(ChunkRow.chunk_index)
    with Session(engine, expire_on_commit=False) as session:
        return list(session.scalars(query))


def count_chunks(document_id: UUID) -> int:
    with Session(engine) as session:
        query = select(func.count()).select_from(ChunkRow).where(ChunkRow.document_id == document_id)
        return session.scalar(query)


def run_sql(statement: str, values: dict) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement), values)


def set_columns(document_id: UUID, **values) -> None:
    for column, value in values.items():
        run_sql(f"UPDATE case_documents SET {column} = :value WHERE id = :id", {"id": document_id, "value": value})


def job_settings(
    index_timeout: float = 600, job_timeout: float = 120, agent_timeout: float = 300
) -> JobSettings:
    return JobSettings(
        redis_url="redis://unused",
        job_timeout_seconds=job_timeout,
        processing_delay_seconds=0,
        index_timeout_seconds=index_timeout,
        agent_timeout_seconds=agent_timeout,
    )


class FakeEmbedder(Embedder):
    """An embedding model for tests. It counts calls and calls in flight (across jobs).

    answer: "good" (the mock's vectors), "nan" (unusable), "huge" (too big for float32),
    "wrong_size" (size numbers),
    or an exception to raise.
    """

    name = "fake"

    def __init__(self, answer="good", seconds: float = 0, model: str = MOCK_EMBEDDING_MODEL, size: int = 384):
        self.answer = answer
        self.seconds = seconds
        self.model = model
        self.size = size
        self.calls = 0
        self.in_flight = 0
        self.most_in_flight = 0
        self.ended_at = []
        self.lock = threading.Lock()

    def input_prefix(self, purpose: str) -> str:
        return ""

    def embed(self, texts: list[str], purpose: str, timeout: float) -> EmbeddingAnswer:
        with self.lock:
            self.calls = self.calls + 1
            self.in_flight = self.in_flight + 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            time.sleep(self.seconds)
            return self.make_answer(texts)
        finally:
            with self.lock:
                self.in_flight = self.in_flight - 1
                self.ended_at.append(time.monotonic())

    def make_answer(self, texts: list[str]) -> EmbeddingAnswer:
        if isinstance(self.answer, Exception):
            raise self.answer
        vectors = []
        for one_text in texts:
            if self.answer == "nan":
                vectors.append([math.nan] * 768)
            elif self.answer == "huge":
                # Finite, but too big for pgvector's 32-bit floats.
                vectors.append([1e39] * 768)
            elif self.answer == "wrong_size":
                vectors.append([0.5] * self.size)
            else:
                vectors.append(mock_vector(one_text))
        return EmbeddingAnswer(vectors=vectors, tokens_in=len(texts), model=self.model)


def make_ctx(embedder=None, index_timeout: float = 600, turn: IndexingTurn | None = None) -> dict:
    ctx = {"settings": job_settings(index_timeout)}
    if embedder is not None:
        ctx["embedder"] = embedder
    if turn is not None:
        ctx["indexing"] = turn
    return ctx


def run_index(ctx: dict, document_id: UUID) -> str:
    return asyncio.run(index_document(ctx, str(document_id)))


# The gateway waits 1 s and 2 s between attempts; the tests do not wait.
@pytest.fixture
def no_gateway_waits(monkeypatch):
    def do_not_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(ai.gateway, "wait", do_not_wait)


# ---------- The normal path (R10) ----------


def test_a_ready_document_is_indexed(index_now):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    assert index_now(document_id) == "indexed"

    document = get_document(document_id)
    assert document.search_status == "indexed"
    assert document.search_model == MOCK_EMBEDDING_MODEL
    assert document.chunk_count == 3
    assert document.indexed_at is not None
    assert document.search_error is None
    assert document.search_tries == 1
    # Indexing never changes the reading status.
    assert document.status == "ready"

    chunks = get_chunks(document_id)
    assert len(chunks) == 3
    pages = []
    for chunk in chunks:
        # The case id comes from the document row.
        assert chunk.case_id == case_id
        assert chunk.embedding_model == MOCK_EMBEDDING_MODEL
        assert len(chunk.embedding) == 768
        pages.append(chunk.page_number)
    assert pages == [1, 2, 3]
    assert chunks[1].section == "Note 2. Bank facilities"
    assert "Gulf Crescent Bank" in chunks[1].text


def test_running_twice_never_doubles_the_chunks(index_now):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    assert index_now(document_id) == "indexed"
    # Already indexed with the current model: nothing to do.
    assert index_now(document_id) == "skipped"
    # Forced to run again (as after a lost job): the old chunks are replaced.
    set_columns(document_id, search_status="indexing")
    assert index_now(document_id) == "indexed"
    assert count_chunks(document_id) == 3


def test_a_missing_document_is_gone(index_now):
    assert index_now(uuid4()) == "gone"


@pytest.mark.parametrize("status", ["queued", "processing", "failed"])
def test_a_document_that_is_not_ready_is_skipped(index_now, status):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, status=status)
    assert index_now(document_id) == "skipped"
    document = get_document(document_id)
    assert document.search_status == "waiting"
    assert document.search_tries == 0


def test_a_failed_index_is_skipped(index_now):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, search_status="failed", search_model=MOCK_EMBEDDING_MODEL)
    assert index_now(document_id) == "skipped"
    assert count_chunks(document_id) == 0


def test_a_document_indexed_with_another_model_is_indexed_again(index_now):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, search_status="indexed", search_model="old-model")
    assert index_now(document_id) == "indexed"
    assert get_document(document_id).search_model == MOCK_EMBEDDING_MODEL


def test_three_tries_used_sets_failed_without_embedding():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, search_tries=3)
    embedder = FakeEmbedder()
    assert run_index(make_ctx(embedder), document_id) == "failed"
    document = get_document(document_id)
    assert document.search_status == "failed"
    assert document.search_error == FIXED_INDEX_ERROR
    assert document.search_model == MOCK_EMBEDDING_MODEL
    assert embedder.calls == 0


def test_a_document_without_text_is_indexed_with_no_chunks(index_now):
    case_id = new_case()
    document_id = new_ready_document(case_id, pages=["", "  "])
    assert index_now(document_id) == "indexed"
    assert get_document(document_id).chunk_count == 0


def test_the_trace_id_is_the_job_id_and_each_run_logs_one_line(index_now, caplog):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    with caplog.at_level(logging.INFO):
        assert index_now(document_id) == "indexed"

    embedding_lines = []
    job_lines = []
    for record in caplog.records:
        if record.name == "ai.gateway":
            embedding_lines.append(record.getMessage())
        if record.name == "jobs":
            job_lines.append(record.getMessage())
    assert len(embedding_lines) == 1
    assert "purpose=document" in embedding_lines[0]
    assert f"trace_id=index-document:{document_id}" in embedding_lines[0]
    assert len(job_lines) == 1
    assert str(document_id) in job_lines[0]
    assert str(case_id) in job_lines[0]
    assert "chunks=3" in job_lines[0]
    assert "try=1" in job_lines[0]
    assert "result=indexed" in job_lines[0]
    for line in embedding_lines + job_lines:
        assert "Gulf Crescent" not in line


# ---------- The indexing turn (R11) ----------


def test_at_most_two_embedding_requests_are_in_flight():
    case_id = new_case()
    # 40 pages give 40 chunks (a chunk never spans two pages): 3 batches of 16.
    pages = []
    for number in range(1, 41):
        pages.append(f"Line {number} of the test file")
    document_id = new_ready_document(case_id, pages=pages)
    embedder = FakeEmbedder(seconds=0.3)
    assert run_index(make_ctx(embedder, turn=IndexingTurn()), document_id) == "indexed"
    assert get_document(document_id).chunk_count == 40
    assert embedder.calls == 3
    assert embedder.most_in_flight == 2


def test_busy_retry_seconds_lie_between_15_and_20_and_vary():
    values = set()
    for _ in range(200):
        seconds = busy_retry_seconds()
        assert seconds >= 15
        assert seconds <= 20
        values.add(seconds)
    assert len(values) > 1


def test_a_second_document_leaves_at_once_while_the_turn_is_busy():
    case_id = new_case()
    first = new_ready_document(case_id, filename="first.pdf")
    second = new_ready_document(case_id, filename="second.pdf")
    embedder = FakeEmbedder(seconds=1)
    turn = IndexingTurn()

    async def both():
        first_job = asyncio.create_task(index_document(make_ctx(embedder, turn=turn), str(first)))
        # Let the first job take the turn and start embedding.
        while embedder.calls == 0:
            await asyncio.sleep(0.01)
        started = time.monotonic()
        with pytest.raises(Retry) as busy:
            await index_document(make_ctx(embedder, turn=turn), str(second))
        waited = time.monotonic() - started
        first_result = await first_job
        return busy.value, waited, first_result

    busy, waited, first_result = asyncio.run(both())
    # arq stores the defer in milliseconds.
    assert 15_000 <= busy.defer_score <= 20_000
    assert waited < 0.5
    assert first_result == "indexed"
    document = get_document(second)
    assert document.search_tries == 0
    assert document.search_status == "indexing"

    # Run again once the first has ended: both end indexed.
    assert run_index(make_ctx(embedder, turn=turn), second) == "indexed"
    assert get_document(first).search_status == "indexed"
    assert get_document(second).search_status == "indexed"


def test_a_timeout_keeps_the_turn_until_its_requests_return():
    case_id = new_case()
    # 20 pages: two batches, so two requests in flight.
    pages = []
    for number in range(1, 21):
        pages.append(f"Line {number} of the test file")
    first = new_ready_document(case_id, pages=pages, filename="first.pdf")
    second = new_ready_document(case_id, filename="second.pdf")
    embedder = FakeEmbedder(seconds=2)
    turn = IndexingTurn()

    async def both():
        first_job = asyncio.create_task(index_document(make_ctx(embedder, index_timeout=1, turn=turn), str(first)))
        # Wait for job 1's own timeout (1 s), while its requests still run (2 s).
        await asyncio.sleep(1.2)
        assert embedder.in_flight == 2
        with pytest.raises(Retry) as busy:
            await index_document(make_ctx(embedder, turn=turn), str(second))
        assert embedder.in_flight == 2
        with pytest.raises(Retry) as timed_out:
            await first_job
        return busy.value, timed_out.value

    busy, timed_out = asyncio.run(both())
    assert 15_000 <= busy.defer_score <= 20_000
    assert timed_out.defer_score == 10_000
    # The turn was released only after both requests had returned.
    assert len(embedder.ended_at) == 2
    assert turn.released_at >= max(embedder.ended_at)
    assert embedder.most_in_flight == 2
    assert embedder.calls == 2
    assert get_document(first).search_tries == 1
    assert get_document(second).search_tries == 0


def test_a_cancel_waits_for_the_requests_then_releases_the_turn():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    embedder = FakeEmbedder(seconds=1)
    turn = IndexingTurn()

    async def cancel_twice():
        job = asyncio.create_task(index_document(make_ctx(embedder, turn=turn), str(document_id)))
        await asyncio.sleep(0.3)
        job.cancel()
        await asyncio.sleep(0.2)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(cancel_twice())
    assert turn.released_at >= max(embedder.ended_at)
    assert turn.turn.locked() is False


# R11 (d): index jobs that find the turn busy leave their arq slots at once,
# so an upload is still read.
def test_blocked_index_jobs_never_block_uploads(redis_db_3):
    case_id = new_case()
    waiting_ids = []
    for number in range(6):
        waiting_ids.append(new_ready_document(case_id, filename=f"waiting-{number}.pdf"))
    upload_id = new_queued_document(case_id)
    settings = read_job_settings()
    redis_settings = RedisSettings.from_dsn(settings.redis_url)

    async def read_in_thread(content, pool):
        return await asyncio.to_thread(read_document, content)

    async def run():
        turn = IndexingTurn()
        # The test holds the turn for the whole run.
        assert await turn.try_take() is True
        pool = await create_pool(redis_settings)
        try:
            for document_id in waiting_ids:
                await pool.enqueue_job(INDEX_DOCUMENT, str(document_id), _job_id=index_job_id_for(document_id))
            await pool.enqueue_job(PROCESS_DOCUMENT, str(upload_id), _job_id=job_id_for(upload_id))
        finally:
            await pool.aclose()

        ctx = {"settings": settings, "reader": read_in_thread, "indexing": turn}
        arq_worker = Worker(
            functions=worker.worker_functions(settings),
            redis_settings=redis_settings,
            max_jobs=4,
            handle_signals=False,
            keep_result=0,
            ctx=ctx,
            poll_delay=0.1,
        )
        running = asyncio.create_task(arq_worker.main())
        # R11(d): the upload must be ready within 20 s. Alone this takes under 1 s.
        deadline = time.monotonic() + 20
        status = None
        try:
            while time.monotonic() < deadline:
                document = await asyncio.to_thread(get_document, upload_id)
                status = document.status
                if status == "ready":
                    break
                await asyncio.sleep(0.2)
        finally:
            running.cancel()
            try:
                await running
            except asyncio.CancelledError:
                pass
            # close() waits for the job tasks it cancels. A task cancelled while it was
            # reading from Redis ends with CancelledError, and close() passes it on.
            # That is the expected end of the worker, not a test failure (CI, PR 9).
            try:
                await arq_worker.close()
            except asyncio.CancelledError:
                pass
        return status

    status = asyncio.run(run())
    upload = get_document(upload_id)
    assert status == "ready", f"status={status} tries={upload.tries} error={upload.error}"
    for document_id in waiting_ids:
        assert get_document(document_id).search_tries == 0


@pytest.fixture
def redis_db_3():
    url = os.environ["REDIS_URL"]
    assert url.endswith("/3")
    client = redis.Redis.from_url(url)
    client.flushdb()
    yield client
    client.flushdb()
    client.close()


# ---------- Failures (R12) ----------


ERROR_KINDS = ["model_down", "unusable_vectors", "unexpected", "timeout"]


# A context whose embedding fails in the given way.
def failing_ctx(kind: str) -> tuple[dict, FakeEmbedder]:
    if kind == "model_down":
        embedder = FakeEmbedder(answer=ProviderUnavailable("connection refused"))
        return make_ctx(embedder), embedder
    if kind == "unusable_vectors":
        embedder = FakeEmbedder(answer="nan")
        return make_ctx(embedder), embedder
    if kind == "unexpected":
        # The gateway logs it as an error attempt and ends with ModelUnavailableError.
        embedder = FakeEmbedder(answer=KeyError("Gulf Crescent Bank"))
        return make_ctx(embedder), embedder
    # The job's own timeout, shorter than one request.
    embedder = FakeEmbedder(seconds=0.5)
    return make_ctx(embedder, index_timeout=0.2), embedder


@pytest.mark.parametrize("kind", ERROR_KINDS)
def test_an_error_on_try_1_is_retried_in_10_seconds(no_gateway_waits, kind):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    ctx, embedder = failing_ctx(kind)
    with pytest.raises(Retry) as retry:
        run_index(ctx, document_id)
    assert retry.value.defer_score == 10_000
    document = get_document(document_id)
    assert document.search_tries == 1
    assert document.search_status == "indexing"
    assert embedder.calls >= 1


@pytest.mark.parametrize("kind", ERROR_KINDS)
def test_an_error_on_try_3_fails_the_index(no_gateway_waits, kind):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, search_tries=2)
    ctx, _ = failing_ctx(kind)
    assert run_index(ctx, document_id) == "failed"
    document = get_document(document_id)
    assert document.search_tries == 3
    assert document.search_status == "failed"
    assert document.search_error == FIXED_INDEX_ERROR
    assert document.search_model == MOCK_EMBEDDING_MODEL
    # Ratios are not affected: the reading status stays ready.
    assert document.status == "ready"
    assert count_chunks(document_id) == 0


def test_a_wrong_vector_size_fails_at_once(no_gateway_waits):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    embedder = FakeEmbedder(answer="wrong_size", size=384)
    assert run_index(make_ctx(embedder), document_id) == "failed"
    assert embedder.calls == 1
    document = get_document(document_id)
    assert document.search_error == "The embedding model gives 384 numbers; 768 are needed. Ratios are not affected."
    assert document.search_tries == 1


def job_warnings(caplog) -> list[str]:
    warnings = []
    for record in caplog.records:
        if record.name == "jobs" and record.levelno == logging.WARNING:
            warnings.append(record.getMessage())
    return warnings


# An unexpected error from the embedding model: the gateway turns it into
# ModelUnavailableError (its own log line names only "KeyError").
def test_the_warning_line_holds_only_id_try_and_error_type(no_gateway_waits, caplog):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    ctx, _ = failing_ctx("unexpected")
    # The last set_level also sets the capture level, so INFO comes last.
    caplog.set_level(logging.WARNING, logger="jobs")
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(Retry):
        run_index(ctx, document_id)
    warnings = job_warnings(caplog)
    assert len(warnings) == 1
    assert str(document_id) in warnings[0]
    assert "try 1" in warnings[0]
    assert "ModelUnavailableError" in warnings[0]
    assert "detail=unexpected error: KeyError" in caplog.text
    # Not the error's message (here: text from the file), and no chunk text.
    assert "Gulf Crescent" not in caplog.text
    assert "working capital" not in caplog.text


# An unexpected error in the job itself, outside the gateway (R12).
def test_an_unexpected_error_in_the_job_is_named_by_type_only(monkeypatch, caplog):
    case_id = new_case()
    document_id = new_ready_document(case_id)

    def broken_chunking(pages):
        raise KeyError("Gulf Crescent Bank")

    monkeypatch.setattr(jobs.indexing, "make_chunks", broken_chunking)
    with caplog.at_level(logging.WARNING, logger="jobs"):
        with pytest.raises(Retry):
            run_index(make_ctx(FakeEmbedder()), document_id)
    warnings = job_warnings(caplog)
    assert len(warnings) == 1
    assert "try 1" in warnings[0]
    assert "KeyError" in warnings[0]
    assert "Gulf Crescent" not in caplog.text
    assert get_document(document_id).search_tries == 1


def test_a_database_error_before_the_turn_retries_without_counting(monkeypatch):
    case_id = new_case()
    document_id = new_ready_document(case_id)

    def database_down(document_id):
        raise OperationalError("SELECT", {}, Exception("database is down"))

    monkeypatch.setattr(jobs.indexing, "load_index_state", database_down)
    with pytest.raises(Retry) as retry:
        run_index(make_ctx(FakeEmbedder()), document_id)
    assert retry.value.defer_score == 10_000
    assert get_document(document_id).search_tries == 0


def test_a_database_error_counting_the_try_releases_the_turn(monkeypatch):
    case_id = new_case()
    document_id = new_ready_document(case_id)

    def database_down(session, document_id):
        raise OperationalError("UPDATE", {}, Exception("database is down"))

    monkeypatch.setattr(jobs.indexing, "start_index_try", database_down)
    turn = IndexingTurn()
    embedder = FakeEmbedder()
    with pytest.raises(Retry) as retry:
        run_index(make_ctx(embedder, turn=turn), document_id)
    assert retry.value.defer_score == 10_000
    assert get_document(document_id).search_tries == 0
    assert embedder.calls == 0
    assert turn.turn.locked() is False


def test_a_database_error_loading_the_pages_on_try_3_gives_the_try_back(monkeypatch):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, search_tries=2)

    def database_down(document_id):
        raise OperationalError("SELECT", {}, Exception("database is down"))

    monkeypatch.setattr(jobs.indexing, "load_page_texts", database_down)
    turn = IndexingTurn()
    embedder = FakeEmbedder()
    with pytest.raises(Retry) as retry:
        run_index(make_ctx(embedder, turn=turn), document_id)
    assert retry.value.defer_score == 10_000
    document = get_document(document_id)
    assert document.search_tries == 2
    assert document.search_status != "failed"
    assert embedder.calls == 0
    assert turn.turn.locked() is False


def test_a_database_error_while_saving_gives_the_try_back(monkeypatch):
    case_id = new_case()
    document_id = new_ready_document(case_id)

    def database_down(session, document_id, drafts, vectors, model):
        raise OperationalError("INSERT", {}, Exception("database is down"))

    monkeypatch.setattr(jobs.indexing, "save_chunks", database_down)
    with pytest.raises(Retry) as retry:
        run_index(make_ctx(FakeEmbedder()), document_id)
    assert retry.value.defer_score == 10_000
    assert get_document(document_id).search_tries == 0
    assert count_chunks(document_id) == 0


# The premise of the next tests: pgvector keeps 32-bit floats and refuses 1e39.
def test_pgvector_refuses_a_value_too_big_for_float32():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    drafts = [ChunkDraft(page_number=1, chunk_index=0, section=None, text="chunk 0")]
    vector = mock_vector("big")
    vector[5] = 1e39
    with pytest.raises(DataError):
        run_write(save_chunks, document_id, drafts, [vector], MOCK_EMBEDDING_MODEL)
    assert count_chunks(document_id) == 0


# The largest float32 is stored, so the gateway's limit is not too strict.
def test_pgvector_stores_the_float32_maximum():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    drafts = [ChunkDraft(page_number=1, chunk_index=0, section=None, text="chunk 0")]
    vector = mock_vector("big")
    vector[5] = ai.gateway.FLOAT32_MAX
    vector[6] = -ai.gateway.FLOAT32_MAX
    assert run_write(save_chunks, document_id, drafts, [vector], MOCK_EMBEDDING_MODEL) == "indexed"
    assert count_chunks(document_id) == 1


# A model that gives values too big for float32: retried, then failed (never a loop).
def test_values_too_big_for_float32_end_failed(no_gateway_waits):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    embedder = FakeEmbedder(answer="huge")
    for expected_tries in [1, 2]:
        with pytest.raises(Retry):
            run_index(make_ctx(embedder), document_id)
        assert get_document(document_id).search_tries == expected_tries
    assert run_index(make_ctx(embedder), document_id) == "failed"
    document = get_document(document_id)
    assert document.search_status == "failed"
    assert document.search_error == FIXED_INDEX_ERROR
    assert count_chunks(document_id) == 0


def data_error_on_save(session, document_id, drafts, vectors, model):
    raise DataError("INSERT", {}, Exception("value out of range"))


# A DataError is the data's fault, not the database's: the same save fails the
# same way every time, so the try stays counted and the document ends "failed".
def test_a_data_error_while_saving_counts_the_try(monkeypatch):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    monkeypatch.setattr(jobs.indexing, "save_chunks", data_error_on_save)
    with pytest.raises(Retry) as retry:
        run_index(make_ctx(FakeEmbedder()), document_id)
    assert retry.value.defer_score == 10_000
    assert get_document(document_id).search_tries == 1


# A save that takes longer than the time limit would take as long again, so it counts too.
def test_a_save_stopped_by_the_time_limit_counts_the_try(monkeypatch):
    def too_slow(session, document_id, drafts, vectors, model):
        session.execute(text("SET LOCAL statement_timeout = 50"))
        session.execute(text("SELECT pg_sleep(5)"))

    document_id = new_ready_document(new_case())
    monkeypatch.setattr(jobs.indexing, "save_chunks", too_slow)
    for expected_tries in [1, 2]:
        with pytest.raises(Retry):
            run_index(make_ctx(FakeEmbedder()), document_id)
        assert get_document(document_id).search_tries == expected_tries
    assert run_index(make_ctx(FakeEmbedder()), document_id) == "failed"


# A big document is sent in several short queries, still in one transaction: when the last
# part fails, the parts before it are undone too.
def test_chunks_are_sent_in_parts_and_saved_all_or_nothing(monkeypatch):
    monkeypatch.setattr(jobs.indexing, "CHUNKS_PER_QUERY", 2)
    document_id = new_ready_document(new_case())
    drafts = []
    vectors = []
    for number in range(5):
        drafts.append(ChunkDraft(page_number=1, chunk_index=number, section=None, text=f"chunk {number}"))
        vectors.append(mock_vector(f"chunk {number}"))
    good_vector = vectors[4]
    vectors[4] = [1e39] * len(good_vector)
    with pytest.raises(DataError):
        run_write(save_chunks, document_id, drafts, vectors, MOCK_EMBEDDING_MODEL)
    assert count_chunks(document_id) == 0

    vectors[4] = good_vector
    assert run_write(save_chunks, document_id, drafts, vectors, MOCK_EMBEDDING_MODEL) == "indexed"
    assert count_chunks(document_id) == 5


def test_a_data_error_while_saving_on_try_3_fails_the_document(monkeypatch, caplog):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, search_tries=2)
    monkeypatch.setattr(jobs.indexing, "save_chunks", data_error_on_save)
    caplog.set_level(logging.WARNING, logger="jobs")
    assert run_index(make_ctx(FakeEmbedder()), document_id) == "failed"
    document = get_document(document_id)
    assert document.search_status == "failed"
    assert document.search_error == FIXED_INDEX_ERROR
    assert document.search_tries == 3
    assert document.search_model == MOCK_EMBEDDING_MODEL
    assert "DataError" in caplog.text
    # Never the error's message (it could hold a value or text).
    assert "out of range" not in caplog.text


# Drafts that are made up, so a test can ask for any number of chunks.
def many_drafts(count: int) -> list[ChunkDraft]:
    drafts = []
    for number in range(count):
        drafts.append(ChunkDraft(page_number=1, chunk_index=number, section=None, text=f"chunk {number}"))
    return drafts


@pytest.mark.parametrize("count, expected", [(3000, "indexed"), (3001, "failed")])
def test_at_most_3000_chunks(monkeypatch, count, expected):
    case_id = new_case()
    document_id = new_ready_document(case_id)

    def made_up_chunks(pages):
        return many_drafts(count)

    monkeypatch.setattr(jobs.indexing, "make_chunks", made_up_chunks)
    embedder = FakeEmbedder()
    assert run_index(make_ctx(embedder), document_id) == expected
    document = get_document(document_id)
    if expected == "failed":
        assert document.search_error == TOO_MUCH_TEXT_ERROR
        assert embedder.calls == 0
    else:
        assert document.chunk_count == 3000


# ---------- Delete during the job (R16) ----------


def delete_document(document_id: UUID) -> None:
    with Session(engine) as session:
        session.delete(session.get(DocumentRow, document_id))
        session.commit()


class DeletingEmbedder(FakeEmbedder):
    """Deletes the document while it embeds, the way the delete route does."""

    def __init__(self, document_id: UUID):
        super().__init__()
        self.document_id = document_id

    def make_answer(self, texts):
        delete_document(self.document_id)
        return super().make_answer(texts)


def test_a_document_deleted_during_the_embedding_is_gone():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    assert run_index(make_ctx(DeletingEmbedder(document_id)), document_id) == "gone"
    assert get_document(document_id) is None
    assert count_chunks(document_id) == 0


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


def drafts_and_vectors() -> tuple[list[ChunkDraft], list[list[float]]]:
    drafts = many_drafts(2)
    vectors = []
    for draft in drafts:
        vectors.append(mock_vector(draft.text))
    return drafts, vectors


def test_a_delete_that_commits_first_makes_the_save_gone():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    drafts, vectors = drafts_and_vectors()
    with Session(engine) as deleting:
        deleting.delete(deleting.get(DocumentRow, document_id))
        deleting.flush()
        # The save waits for the delete's lock on the row.
        save = Background(run_write, save_chunks, document_id, drafts, vectors, MOCK_EMBEDDING_MODEL)
        time.sleep(0.5)
        assert save.thread.is_alive()
        deleting.commit()
    save.wait()
    assert isinstance(save.error, DocumentGone)
    assert count_chunks(document_id) == 0


def test_a_save_that_commits_first_leaves_no_chunks_after_the_delete():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    drafts, vectors = drafts_and_vectors()
    with Session(engine) as saving:
        assert save_chunks(saving, document_id, drafts, vectors, MOCK_EMBEDDING_MODEL) == "indexed"
        saving.flush()
        # The delete waits for the save's lock on the row.
        deleting = Background(delete_document, document_id)
        time.sleep(0.5)
        assert deleting.thread.is_alive()
        saving.commit()
    deleting.wait()
    assert deleting.error is None
    assert get_document(document_id) is None
    # ON DELETE CASCADE removed the chunks that were just saved.
    assert count_chunks(document_id) == 0


def test_a_document_read_again_meanwhile_is_skipped_at_the_save():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    set_columns(document_id, status="processing")
    drafts, vectors = drafts_and_vectors()
    assert run_write(save_chunks, document_id, drafts, vectors, MOCK_EMBEDDING_MODEL) == "skipped"
    assert count_chunks(document_id) == 0


# ---------- Hand-off from the reading job (R13) ----------


class FakeRedis:
    """Writes down the jobs queued. mode: "ok", "fails" (Redis down) or "hangs"."""

    def __init__(self, mode: str = "ok", already_queued: set | None = None):
        self.mode = mode
        self.jobs = []
        self.already_queued = already_queued or set()

    async def enqueue_job(self, function_name, document_id, _job_id):
        if self.mode == "fails":
            raise redis.ConnectionError("Redis is down")
        if self.mode == "hangs":
            await asyncio.sleep(10)
        self.jobs.append((function_name, document_id, _job_id))
        if _job_id in self.already_queued:
            return None
        return "queued"


async def read_in_thread(content: bytes, pool) -> list[PageRead]:
    return await asyncio.to_thread(read_document, content)


def read_ctx(fake_redis: FakeRedis) -> dict:
    return {"settings": job_settings(), "reader": read_in_thread, "redis": fake_redis}


def test_a_ready_document_is_handed_to_the_index_job():
    case_id = new_case()
    document_id = new_queued_document(case_id)
    fake_redis = FakeRedis()
    assert asyncio.run(process_document(read_ctx(fake_redis), str(document_id))) == "ready"
    assert fake_redis.jobs == [("index_document", str(document_id), f"index-document:{document_id}")]


def test_a_failed_read_is_not_handed_off():
    case_id = new_case()
    document_id = new_queued_document(case_id)
    set_columns(document_id, tries=3)
    fake_redis = FakeRedis()
    assert asyncio.run(process_document(read_ctx(fake_redis), str(document_id))) == "failed"
    assert fake_redis.jobs == []


@pytest.mark.parametrize("mode", ["fails", "hangs"])
def test_a_redis_problem_in_the_hand_off_keeps_the_document_ready(mode, caplog):
    case_id = new_case()
    document_id = new_queued_document(case_id)
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="jobs"):
        result = asyncio.run(process_document(read_ctx(FakeRedis(mode)), str(document_id)))
    assert result == "ready"
    assert time.monotonic() - started < 2.5
    assert "Could not queue the index job" in caplog.text
    assert str(document_id) in caplog.text
    document = get_document(document_id)
    assert document.status == "ready"
    assert document.search_status == "waiting"


def test_reading_again_deletes_the_chunks_and_resets_the_index(index_now, process_now):
    case_id = new_case()
    document_id = new_queued_document(case_id)
    assert process_now(document_id) == "ready"
    assert index_now(document_id) == "indexed"
    assert count_chunks(document_id) > 0
    set_columns(document_id, search_tries=2, search_error="old error")

    # The file is read again (for example after a lost job).
    set_columns(document_id, status="processing")
    run_sql("UPDATE case_documents SET search_status_changed_at = now() - interval '1 hour' WHERE id = :id",
            {"id": document_id})
    assert process_now(document_id) == "ready"
    document = get_document(document_id)
    assert count_chunks(document_id) == 0
    assert document.search_status == "waiting"
    assert document.search_tries == 0
    assert document.search_error is None
    assert document.search_model is None
    assert document.chunk_count is None
    assert document.indexed_at is None
    with engine.connect() as connection:
        query = "SELECT search_status_changed_at > now() - interval '1 minute' FROM case_documents WHERE id = :id"
        assert connection.execute(text(query), {"id": document_id}).scalar() is True


# ---------- The index sweep (R14) ----------


def run_sweep(fake_redis: FakeRedis, embedder: Embedder | None = None, settings: JobSettings | None = None) -> int:
    if settings is None:
        settings = job_settings()
    ctx = {"settings": settings, "redis": fake_redis}
    if embedder is not None:
        ctx["embedder"] = embedder
    return asyncio.run(sweep_search_index(ctx))


def make_search_old(document_id: UUID, seconds: float, search_status: str) -> None:
    values = {"id": document_id, "age": timedelta(seconds=seconds), "status": search_status}
    statement = (
        "UPDATE case_documents SET search_status = :status, "
        "search_status_changed_at = now() - :age WHERE id = :id"
    )
    run_sql(statement, values)


def queued_ids(fake_redis: FakeRedis) -> list[str]:
    ids = []
    for function_name, document_id, job_id in fake_redis.jobs:
        assert function_name == "index_document"
        assert job_id == f"index-document:{document_id}"
        ids.append(document_id)
    return ids


def test_the_sweep_queues_waiting_documents_older_than_30_seconds():
    case_id = new_case()
    young = new_ready_document(case_id, filename="young.pdf")
    old = new_ready_document(case_id, filename="old.pdf")
    make_search_old(young, 29, "waiting")
    make_search_old(old, 31, "waiting")
    fake_redis = FakeRedis()
    assert run_sweep(fake_redis) == 1
    assert queued_ids(fake_redis) == [str(old)]


def test_the_sweep_queues_stuck_indexing_documents(monkeypatch):
    # The agent job's timeout uses one model call's deadline (spec 07, R13).
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    case_id = new_case()
    young = new_ready_document(case_id, filename="young.pdf")
    stuck = new_ready_document(case_id, filename="stuck.pdf")
    # Twice the worker lock: 2 x (max(570, 750, 450) + 10) = 1520 seconds.
    make_search_old(young, 1519, "indexing")
    make_search_old(stuck, 1521, "indexing")
    fake_redis = FakeRedis()
    assert run_sweep(fake_redis) == 1
    assert queued_ids(fake_redis) == [str(stuck)]


@pytest.mark.parametrize(
    "agent_timeout, threshold",
    [
        # The jobs eval's settings: the review's 30 + 60 + 30 + 30 + 120 + 30 = 300 s
        # wins (spec 08b), 2 x (max(130, 210, 180, 300) + 10) = 620 seconds.
        (30, 620),
        # The default agent timeout: the review's 570 s wins, 2 x (570 + 10) = 1160 seconds.
        (300, 1160),
    ],
)
def test_the_stuck_threshold_follows_the_worker_lock(monkeypatch, agent_timeout, threshold):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    case_id = new_case()
    document_id = new_ready_document(case_id)
    settings = job_settings(index_timeout=60, job_timeout=10, agent_timeout=agent_timeout)
    make_search_old(document_id, threshold - 1, "indexing")
    assert run_sweep(FakeRedis(), settings=settings) == 0
    make_search_old(document_id, threshold + 1, "indexing")
    assert run_sweep(FakeRedis(), settings=settings) == 1


def test_the_sweep_leaves_documents_that_are_not_ready_alone():
    case_id = new_case()
    document_ids = []
    for status in ["queued", "processing", "failed"]:
        document_id = new_ready_document(case_id, filename=f"{status}.pdf")
        set_columns(document_id, status=status)
        make_search_old(document_id, 3600, "waiting")
        document_ids.append(document_id)
    fake_redis = FakeRedis()
    assert run_sweep(fake_redis) == 0
    assert fake_redis.jobs == []


def test_the_sweep_leaves_indexed_and_failed_documents_of_the_current_model_alone():
    case_id = new_case()
    indexed = new_ready_document(case_id, filename="indexed.pdf")
    failed = new_ready_document(case_id, filename="failed.pdf")
    make_search_old(indexed, 3600, "indexed")
    make_search_old(failed, 3600, "failed")
    set_columns(indexed, search_model=MOCK_EMBEDDING_MODEL)
    set_columns(failed, search_model=MOCK_EMBEDDING_MODEL, search_tries=3, search_error=FIXED_INDEX_ERROR)
    fake_redis = FakeRedis()
    assert run_sweep(fake_redis) == 0
    assert get_document(failed).search_status == "failed"


def test_a_model_switch_reindexes_an_indexed_document(index_now):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    assert index_now(document_id) == "indexed"
    new_model = FakeEmbedder(model="nomic-embed-text")
    fake_redis = FakeRedis()
    assert run_sweep(fake_redis, embedder=new_model) == 1
    assert queued_ids(fake_redis) == [str(document_id)]
    document = get_document(document_id)
    assert document.search_status == "waiting"
    assert document.search_tries == 0

    assert run_index(make_ctx(new_model), document_id) == "indexed"
    assert get_document(document_id).search_model == "nomic-embed-text"
    for chunk in get_chunks(document_id):
        assert chunk.embedding_model == "nomic-embed-text"


@pytest.mark.parametrize("old_model", ["old-model", None])
def test_a_failed_document_of_another_model_is_reset_and_indexed(old_model):
    case_id = new_case()
    document_id = new_ready_document(case_id)
    make_search_old(document_id, 10, "failed")
    set_columns(document_id, search_model=old_model, search_tries=3, search_error=FIXED_INDEX_ERROR)
    fake_redis = FakeRedis()
    assert run_sweep(fake_redis) == 1
    document = get_document(document_id)
    assert document.search_status == "waiting"
    assert document.search_tries == 0
    assert document.search_error is None
    # The job the sweep queued now indexes it with the current model.
    assert run_index(make_ctx(), document_id) == "indexed"
    assert get_document(document_id).search_model == MOCK_EMBEDDING_MODEL


def test_a_job_that_is_still_queued_is_not_counted_twice():
    case_id = new_case()
    document_id = new_ready_document(case_id)
    make_search_old(document_id, 60, "waiting")
    fake_redis = FakeRedis(already_queued={f"index-document:{document_id}"})
    assert run_sweep(fake_redis) == 0
    assert len(fake_redis.jobs) == 1


# ---------- Worker settings and time limits (R8, R11 e, R15) ----------


def lock_of_a_real_worker(settings: JobSettings) -> float:
    async def build():
        # arq builds its worker inside a running event loop. No Redis connection is made.
        arq_worker = Worker(
            functions=worker.worker_functions(settings),
            redis_settings=RedisSettings.from_dsn("redis://127.0.0.1:6379/3"),
            handle_signals=False,
            job_timeout=arq_job_timeout(settings.job_timeout_seconds),
        )
        return arq_worker.in_progress_timeout_s

    return asyncio.run(build())


@pytest.mark.parametrize(
    "job_timeout, index_timeout, agent_timeout, expected",
    [
        # The defaults: the index job's 750 s wins over 570, the agent's 450 and the
        # review's 570.
        (120, 600, 300, 760),
        # The reading job's 570 s and the review's 570 s win over 210 and 450.
        (120, 60, 300, 580),
        # The jobs eval's settings: the review's 300 s wins, max(130, 210, 180, 300) + 10.
        (10, 60, 30, 310),
        # Why the eval sets AGENT_TIMEOUT_SECONDS=30: at 300 the review's 570 s wins.
        (10, 60, 300, 580),
    ],
)
def test_arqs_lock_is_worker_lock_seconds(monkeypatch, job_timeout, index_timeout, agent_timeout, expected):
    # The agent job's timeout uses one model call's deadline (spec 07, R13).
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    settings = job_settings(
        index_timeout=index_timeout, job_timeout=job_timeout, agent_timeout=agent_timeout
    )
    assert worker_lock_seconds(settings) == expected
    assert lock_of_a_real_worker(settings) == expected


def test_the_worker_uses_worker_functions_of_its_settings(monkeypatch):
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "60")
    functions = worker.WorkerSettings.functions
    expected = worker.worker_functions(worker.SETTINGS)
    assert len(functions) == len(expected)
    for number in range(len(functions)):
        assert functions[number].name == expected[number].name
        assert functions[number].timeout_s == expected[number].timeout_s
        assert functions[number].max_tries == expected[number].max_tries

    by_name = {}
    for function in functions:
        by_name[function.name] = function
    assert by_name["process_document"].timeout_s == 570
    # No own cap: the worker's 50 applies.
    assert by_name["process_document"].max_tries is None
    assert by_name["index_document"].timeout_s == 750
    assert by_name["index_document"].max_tries == INDEX_ARQ_MOST_TRIES == 500
    assert arq_index_timeout(600) == 750
    # The cron sweeps use job_timeout, which must never raise the lock (F32).
    assert worker.WorkerSettings.job_timeout <= worker_lock_seconds(worker.SETTINGS) - 10


@pytest.mark.parametrize("value", ["60", "1800", "600", "90.5"])
def test_index_timeout_inside_the_limits_is_accepted(monkeypatch, value):
    monkeypatch.setenv("INDEX_TIMEOUT_SECONDS", value)
    assert read_job_settings().index_timeout_seconds == float(value)


@pytest.mark.parametrize("value", ["59.9", "1800.1", "0", "abc", "", "nan", "inf"])
def test_a_wrong_index_timeout_gives_a_clear_error(monkeypatch, value):
    monkeypatch.setenv("INDEX_TIMEOUT_SECONDS", value)
    with pytest.raises(SettingsError, match="INDEX_TIMEOUT_SECONDS"):
        read_job_settings()


def test_the_index_timeout_defaults_to_600(monkeypatch):
    monkeypatch.delenv("INDEX_TIMEOUT_SECONDS", raising=False)
    assert read_job_settings().index_timeout_seconds == 600


def start_worker_module(extra_env: dict) -> subprocess.CompletedProcess:
    env = {**os.environ, **extra_env}
    return subprocess.run(
        [sys.executable, "-c", "import worker"], cwd=BACKEND, env=env, capture_output=True, text=True
    )


def test_the_worker_does_not_start_with_a_wrong_embedding_provider():
    result = start_worker_module({"EMBEDDING_PROVIDER": "olama"})
    assert result.returncode == 1
    assert "Worker settings in .env: EMBEDDING_PROVIDER must be one of mock, ollama" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_worker_does_not_start_with_a_wrong_index_timeout():
    result = start_worker_module({"INDEX_TIMEOUT_SECONDS": "30"})
    assert result.returncode == 1
    assert "INDEX_TIMEOUT_SECONDS must be between 60 and 1800 seconds" in result.stderr
    assert "Traceback" not in result.stderr


def test_time_limits_never_imports_a_job_module():
    source = (BACKEND / "jobs" / "time_limits.py").read_text()
    imported = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            imported.append(node.module)
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append(alias.name)
    # ai.settings gives LLM_DEADLINE_SECONDS for the agent job's timeout (spec 07, R13).
    assert imported == ["ai.settings", "jobs.settings", "pdf.parallel"]
    assert "jobs.documents" not in imported
    assert "jobs.indexing" not in imported
