# Scanned documents in the job, the database and the API (spec 03a, R4 and R6 to R10).
# The scanned sample is the Dubai Star statements as page pictures, with no text layer.

import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

import jobs.documents
import pdf.ocr
import worker
from database.connection import engine
from jobs.documents import log_ocr_pages, pages_read_by_ocr, pages_without_ocr, run_write, save_pages
from jobs.settings import JobSettings, SettingsError, read_job_settings, read_ocr_on
from pdf.reader import PageRead
from test_documents import client, new_case, upload, upload_ready

BACKEND = Path(__file__).parents[1]
SAMPLES = BACKEND.parent / "samples"
SCANNED = (SAMPLES / "dubai-star-trading-2025-scanned.pdf").read_bytes()
TEXT = (SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()
SCANNED_NAME = "dubai-star-trading-2025-scanned.pdf"

ALEMBIC_CONFIG = Config(BACKEND / "alembic.ini")
# The migration of this spec and the one before it.
PREVIOUS_REVISION = "d1e5a8c3f702"
THIS_REVISION = "f4b8d2a6c913"


# ---------- Helpers ----------


# The "jobs" log lines that start with "ocr page:", as (level, message).
def ocr_lines(caplog) -> list[tuple[int, str]]:
    lines = []
    for record in caplog.records:
        message = record.getMessage()
        if record.name == "jobs" and message.startswith("ocr page:"):
            lines.append((record.levelno, message))
    return lines


# A case with the loan the ratio tests use.
def case_with_loan() -> str:
    return new_case("Dubai Star Trading LLC")


# The ratios of a case, by name: (value, needs_review).
def ratios_of(case_id: str) -> dict:
    response = client.get(f"/cases/{case_id}/analysis")
    assert response.status_code == 200, response.text
    ratios = {}
    for ratio in response.json()["ratios"]:
        ratios[ratio["name"]] = (ratio["value"], ratio["needs_review"])
    return ratios


# ---------- R7: the OCR setting ----------


def test_ocr_missing_means_on(monkeypatch):
    # The setting is read from the environment only; .env was loaded once at import,
    # so removing the variable here is not refilled from .env (load_dotenv).
    monkeypatch.delenv("OCR", raising=False)
    assert read_ocr_on() is True
    assert read_job_settings().ocr_on is True


def test_ocr_empty_means_on(monkeypatch):
    monkeypatch.setenv("OCR", "")
    assert read_ocr_on() is True


def test_ocr_on_is_on(monkeypatch):
    monkeypatch.setenv("OCR", "on")
    assert read_job_settings().ocr_on is True


def test_ocr_off_is_off(monkeypatch):
    monkeypatch.setenv("OCR", "off")
    assert read_job_settings().ocr_on is False


@pytest.mark.parametrize("value", ["ON", " on", "on ", "Off", "yes", "true", "1", "0"])
def test_any_other_ocr_value_is_refused(monkeypatch, value):
    monkeypatch.setenv("OCR", value)
    with pytest.raises(SettingsError) as error:
        read_job_settings()
    assert str(error.value) == f"OCR must be on or off, not '{value}'."


def test_job_settings_have_ocr_on_by_default():
    settings = JobSettings(redis_url="redis://unused", job_timeout_seconds=120, processing_delay_seconds=0)
    assert settings.ocr_on is True


def test_the_worker_does_not_start_with_a_wrong_ocr_value():
    env = dict(os.environ)
    env["OCR"] = "ON"
    result = subprocess.run(
        [sys.executable, "-c", "import worker"], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "Worker settings in .env: OCR must be on or off, not 'ON'." in result.stderr
    assert "Traceback" not in result.stderr


# The worker's OCR warnings, as messages.
def ocr_warnings(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.levelno == logging.WARNING and "OCR is not available" in record.getMessage():
            lines.append(record.getMessage())
    return lines


def job_settings_with_ocr(ocr_on: bool) -> JobSettings:
    return JobSettings(
        redis_url="redis://unused", job_timeout_seconds=120, processing_delay_seconds=0, ocr_on=ocr_on
    )


def answer(value: bool):
    def give_answer() -> bool:
        return value

    return give_answer


def test_the_worker_warns_once_when_ocr_is_on_but_not_installed(monkeypatch, caplog):
    monkeypatch.setattr(worker, "ocr_available", answer(False))
    with caplog.at_level(logging.WARNING, logger="jobs"):
        worker.warn_if_ocr_missing(job_settings_with_ocr(True))
    assert ocr_warnings(caplog) == [
        "OCR is not available: install tesseract-ocr and tesseract-ocr-eng. Scanned pages will not be read."
    ]


def test_the_worker_does_not_warn_when_ocr_is_off(monkeypatch, caplog):
    monkeypatch.setattr(worker, "ocr_available", answer(False))
    with caplog.at_level(logging.WARNING, logger="jobs"):
        worker.warn_if_ocr_missing(job_settings_with_ocr(False))
    assert ocr_warnings(caplog) == []


def test_the_worker_does_not_warn_when_ocr_is_installed(monkeypatch, caplog):
    monkeypatch.setattr(worker, "ocr_available", answer(True))
    with caplog.at_level(logging.WARNING, logger="jobs"):
        worker.warn_if_ocr_missing(job_settings_with_ocr(True))
    assert ocr_warnings(caplog) == []


def test_worker_startup_calls_the_ocr_warning():
    # startup itself changes the shared loggers (mistakes.md), so its source is checked.
    import inspect as source_inspect

    assert "warn_if_ocr_missing(SETTINGS)" in source_inspect.getsource(worker.startup)


# ---------- R6: the job gives ocr_on to the reader ----------


def test_without_a_test_reader_the_job_reads_with_the_ocr_setting(monkeypatch):
    seen = []

    async def fake_read_pages(content, pool, ocr_on=True):
        seen.append(ocr_on)
        return []

    monkeypatch.setattr(jobs.documents, "read_pages", fake_read_pages)
    for ocr_on in (False, True):
        ctx = {"settings": job_settings_with_ocr(ocr_on)}
        asyncio.run(jobs.documents.read_with_timeout(ctx, b"%PDF-", None))
    assert seen == [False, True]


def test_a_test_reader_is_still_called_with_content_and_pool():
    seen = []

    async def test_reader(content, pool):
        seen.append((content, pool))
        return []

    ctx = {"settings": job_settings_with_ocr(False), "reader": test_reader}
    asyncio.run(jobs.documents.read_with_timeout(ctx, b"%PDF-", "the pool"))
    assert seen == [(b"%PDF-", "the pool")]


# ---------- R8 and R9: the lists and the log lines ----------


def test_the_page_lists_follow_each_pages_ocr_result():
    pages = [
        PageRead("text page", []),
        PageRead("OCR text", [], ocr="read"),
        PageRead("", [], ocr="skipped"),
        PageRead("", [], ocr="unavailable", ocr_error="FzErrorFormat"),
        PageRead("", [], ocr="too_large"),
        PageRead("", [], ocr="read"),
    ]
    assert pages_read_by_ocr(pages) == [2, 6]
    assert pages_without_ocr(pages) == [3, 4, 5]


def test_each_scanned_page_writes_one_line_without_its_text(caplog):
    document_id = UUID("00000000-0000-0000-0000-000000000001")
    pages = [
        PageRead("Revenue 4,200,000", []),
        PageRead("Revenue 4,200,000", [], ocr="read", ocr_seconds=1.25),
        PageRead("", [], ocr="skipped"),
        PageRead("", [], ocr="unavailable", ocr_error="FzErrorFormat"),
        PageRead("", [], ocr="unavailable"),
        PageRead("", [], ocr="too_large"),
    ]
    with caplog.at_level(logging.INFO, logger="jobs"):
        log_ocr_pages(document_id, pages)
    assert ocr_lines(caplog) == [
        (logging.INFO, f"ocr page: document_id={document_id} page=2 characters=17 seconds=1.2"),
        (logging.INFO, f"ocr page: document_id={document_id} page=3 result=skipped"),
        (logging.WARNING, f"ocr page: document_id={document_id} page=4 result=unavailable error=FzErrorFormat"),
        (logging.WARNING, f"ocr page: document_id={document_id} page=5 result=unavailable error=setting"),
        (logging.INFO, f"ocr page: document_id={document_id} page=6 result=too_large"),
    ]


def test_save_pages_stores_both_lists_and_a_rerun_replaces_them(process_now):
    case_id = new_case()
    document = upload(case_id, TEXT).json()
    document_id = UUID(document["id"])
    pages = [
        PageRead("text page", []),
        PageRead("OCR text", [], ocr="read"),
        PageRead("", [], ocr="skipped"),
        PageRead("", [], ocr="too_large"),
    ]
    run_write(save_pages, document_id, pages)
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT pages_read_by_ocr, pages_without_ocr FROM case_documents WHERE id = :id"),
            {"id": document_id},
        ).one()
    assert row.pages_read_by_ocr == [2]
    assert row.pages_without_ocr == [3, 4]

    run_write(save_pages, document_id, [PageRead("text page", [])])
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT pages_read_by_ocr, pages_without_ocr FROM case_documents WHERE id = :id"),
            {"id": document_id},
        ).one()
    assert row.pages_read_by_ocr == []
    assert row.pages_without_ocr == []


# ---------- R10 with the real job: the API lists the pages ----------


def test_the_upload_response_gives_two_empty_lists():
    case_id = new_case()
    response = upload(case_id, SCANNED, SCANNED_NAME)
    assert response.status_code == 202
    assert response.json()["pages_read_by_ocr"] == []
    assert response.json()["pages_without_ocr"] == []


def test_the_scanned_sample_is_read_by_ocr_and_gives_the_text_files_ratios(process_now, caplog):
    scanned_case = case_with_loan()
    with caplog.at_level(logging.INFO, logger="jobs"):
        scanned = upload_ready(process_now, scanned_case, SCANNED, SCANNED_NAME)
    assert scanned["status"] == "ready"
    assert scanned["pages_read_by_ocr"] == [1, 2, 3]
    assert scanned["pages_without_ocr"] == []
    assert scanned["pages_without_text"] == []

    # One INFO line per page, with ids and counts only.
    lines = ocr_lines(caplog)
    assert len(lines) == 3
    for number, line in enumerate(lines, start=1):
        level, message = line
        assert level == logging.INFO
        assert message.startswith(f"ocr page: document_id={scanned['id']} page={number} characters=")
        assert " seconds=" in message
        assert "4,200,000" not in message
        assert "Revenue" not in message

    text_case = case_with_loan()
    plain = upload_ready(process_now, text_case, TEXT)
    assert plain["pages_read_by_ocr"] == []
    assert plain["pages_without_ocr"] == []

    scanned_ratios = ratios_of(scanned_case)
    assert scanned_ratios == ratios_of(text_case)
    values = []
    for value, needs_review in scanned_ratios.values():
        values.append(value)
    assert values.count(None) < len(values)


def test_with_ocr_off_the_scan_is_listed_and_not_read(process_now, monkeypatch, caplog):
    monkeypatch.setenv("OCR", "off")
    case_id = new_case()
    with caplog.at_level(logging.INFO, logger="jobs"):
        document = upload_ready(process_now, case_id, SCANNED, SCANNED_NAME)
    assert document["status"] == "ready"
    assert document["pages_read_by_ocr"] == []
    assert document["pages_without_ocr"] == [1, 2, 3]
    assert document["pages_without_text"] == [1, 2, 3]
    lines = ocr_lines(caplog)
    assert len(lines) == 3
    for number, line in enumerate(lines, start=1):
        expected = f"ocr page: document_id={document['id']} page={number} result=unavailable error=setting"
        assert line == (logging.WARNING, expected)


def test_without_tesseract_the_scan_is_listed_and_the_document_is_ready(process_now, monkeypatch):
    monkeypatch.setattr(pdf.ocr, "ocr_available", answer(False))
    case_id = new_case()
    document = upload_ready(process_now, case_id, SCANNED, SCANNED_NAME)
    assert document["status"] == "ready"
    assert document["pages_without_ocr"] == [1, 2, 3]


def test_a_missing_language_makes_pages_unavailable_and_the_document_ready(process_now, monkeypatch, caplog):
    monkeypatch.setattr(pdf.ocr, "OCR_LANGUAGE", "xxx")
    case_id = new_case()
    with caplog.at_level(logging.INFO, logger="jobs"):
        document = upload_ready(process_now, case_id, SCANNED, SCANNED_NAME)
    assert document["status"] == "ready"
    assert document["tries"] == 1
    assert document["pages_read_by_ocr"] == []
    assert document["pages_without_ocr"] == [1, 2, 3]
    lines = ocr_lines(caplog)
    assert len(lines) == 3
    for level, message in lines:
        assert level == logging.WARNING
        assert message.endswith("result=unavailable error=FzErrorLibrary")


# ---------- R9: the migration ----------


# The columns of case_documents, by name.
def document_columns() -> dict:
    with engine.connect() as connection:
        columns = {}
        for column in inspect(connection).get_columns("case_documents"):
            columns[column["name"]] = column
        return columns


# A case made through the API at head, then a step back. The case is made first,
# because creating a case also writes to tables of later migrations (spec 02b).
@pytest.fixture
def a_case_at_previous_revision():
    case_id = new_case()
    command.downgrade(ALEMBIC_CONFIG, PREVIOUS_REVISION)
    try:
        yield case_id
    finally:
        command.upgrade(ALEMBIC_CONFIG, "head")


def test_both_columns_exist_at_head_with_an_empty_default():
    columns = document_columns()
    for name in ("pages_read_by_ocr", "pages_without_ocr"):
        assert name in columns
        assert columns[name]["nullable"] is False
        assert "{}" in str(columns[name]["default"])


def test_downgrade_removes_both_columns_and_upgrade_gives_old_documents_empty_lists(
    a_case_at_previous_revision,
):
    columns = document_columns()
    assert "pages_read_by_ocr" not in columns
    assert "pages_without_ocr" not in columns

    # A document saved before the migration, the way that schema stored it.
    case_id = a_case_at_previous_revision
    document_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO case_documents "
                "(id, case_id, filename, sha256, size_bytes, page_count, pages_without_text, content) "
                "VALUES (:id, :case_id, 'old.pdf', :sha, 10, 1, '{}', 'x')"
            ),
            {"id": document_id, "case_id": case_id, "sha": "c" * 64},
        )

    command.upgrade(ALEMBIC_CONFIG, THIS_REVISION)
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT pages_read_by_ocr, pages_without_ocr FROM case_documents WHERE id = :id"),
            {"id": document_id},
        ).one()
    assert row.pages_read_by_ocr == []
    assert row.pages_without_ocr == []
