# The jobs suite (spec 04): uploads are read by a background worker.
#
# Each story gets a fresh, empty database and Redis database, and no worker.
# It starts, stops and kills workers itself through "lab" (see JobLab in run.py).
# Add a story by writing a function whose name starts with "story_".

import os
import signal
import subprocess
import time
from datetime import timedelta

import pymupdf
from sqlalchemy import create_engine, text

from end_to_end import create_case, find_by_name, get_analysis, upload_sample
from redis_gate import RedisGate

FIXED_ERROR = "Processing failed. Delete the file and upload it again."


# ---------- Helpers ----------


# A made-up PDF with the given number of pages. Page n says "Page n of the test file".
def make_long_pdf(page_count: int) -> bytes:
    with pymupdf.open() as pdf:
        for number in range(1, page_count + 1):
            page = pdf.new_page()
            page.insert_text((60, 60), f"Page {number} of the test file")
        return pdf.tobytes()


def upload_bytes(api, case_id: str, filename: str, content: bytes):
    return api.post(f"/cases/{case_id}/documents", files={"file": (filename, content)})


def get_document(api, case_id: str, document_id: str) -> dict | None:
    for document in api.get(f"/cases/{case_id}/documents").json():
        if document["id"] == document_id:
            return document
    return None


# Wait until the document has one of the wanted statuses. Returns the document.
def wait_for_status(api, case_id: str, document_id: str, wanted: tuple, seconds: int) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        document = get_document(api, case_id, document_id)
        assert document is not None, "the document disappeared"
        if document["status"] in wanted:
            return document
        message = f"status is still {document['status']!r} after {seconds} s, wanted {wanted}"
        assert time.monotonic() < deadline, message
        time.sleep(0.2)


def wait_for_log(worker, words: list[str], seconds: int) -> str:
    deadline = time.monotonic() + seconds
    while True:
        log = worker.log()
        found_all = True
        for word in words:
            if word not in log:
                found_all = False
        if found_all:
            return log
        assert time.monotonic() < deadline, f"the worker log has no line with {words}:\n{log}"
        time.sleep(0.2)


# Change a document row directly, to set up a situation the API cannot make.
def run_sql(lab, statement: str, values: dict) -> None:
    engine = create_engine(lab.database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text(statement), values)
    finally:
        engine.dispose()


# Wait until the document's search index has the wanted status.
def wait_for_search_status(api, case_id: str, document_id: str, wanted: str, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while True:
        status = get_document(api, case_id, document_id)["search_status"]
        if status == wanted:
            return
        assert time.monotonic() < deadline, f"search_status is still {status!r} after {seconds} s"
        time.sleep(0.2)


# The document has exactly these pages, once each: a job that ran twice doubled nothing.
def check_long_pdf_pages(api, case_id: str, document_id: str, page_count: int) -> None:
    pages = api.get(f"/cases/{case_id}/documents/{document_id}/pages").json()
    numbers = []
    for page in pages:
        numbers.append(page["page_number"])
        assert f"Page {page['page_number']} of the test file" in page["text"]
    assert numbers == list(range(1, page_count + 1))


# The process ids of a worker's child processes (its page-reading pool).
def child_processes(pid: int) -> list[int]:
    result = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    children = []
    for line in result.stdout.split():
        children.append(int(line))
    return children


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A finished child that nobody waited for is a "zombie": it no longer runs.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip() != "" and not state.stdout.strip().startswith("Z")


# ---------- Stories ----------


def story_uploads_wait_for_a_worker(api, lab):
    """Uploads made while no worker runs wait as "queued" and are read when a worker starts."""
    case_id = create_case(api, "Al Noor Foods LLC")
    uploaded = upload_sample(api, case_id, "1-balance-sheet.pdf")
    assert uploaded.status_code == 202, uploaded.text
    document = uploaded.json()
    assert document["status"] == "queued"
    assert document["page_count"] is None
    assert document["pages_without_text"] == []
    assert document["tries"] == 0

    # Edge cases while it waits: the same file again, and a damaged PDF.
    again = upload_sample(api, case_id, "1-balance-sheet.pdf")
    assert again.status_code == 409, again.text
    damaged = upload_bytes(api, case_id, "damaged.pdf", b"%PDF-1.7 this is not a real PDF")
    assert damaged.status_code == 422, damaged.text
    assert len(api.get(f"/cases/{case_id}/documents").json()) == 1

    # Not read yet: the analysis says so and uses nothing from the file.
    waiting = api.get(f"/cases/{case_id}/analysis").json()
    assert waiting["documents_processing"] == 1
    assert find_by_name(waiting["ratios"], "current_ratio")["value"] is None
    assert api.get(f"/cases/{case_id}/documents/{document['id']}/pages").json() == []

    worker = lab.start_worker()
    ready = wait_for_status(api, case_id, document["id"], ("ready",), 30)
    assert ready["page_count"] == 1
    assert ready["tries"] == 1
    assert ready["processed_at"] is not None
    analysis = get_analysis(api, case_id)
    assert analysis["documents_processing"] == 0
    # 880,000 / 800,000, worked out by hand from samples/make_sample.py.
    assert find_by_name(analysis["ratios"], "current_ratio")["value"] == "1.10"

    # One info line per job, with the ids and never the page text.
    log = wait_for_log(worker, [document["id"], case_id, "ready"], 10)
    assert "880,000" not in log


def story_a_killed_worker_loses_no_job(api, lab):
    """A worker killed in the middle of a job: a new worker finishes it, and no pool process is left."""
    # INDEX_TIMEOUT_SECONDS 60 and AGENT_TIMEOUT_SECONDS 30 (the lowest allowed) keep the
    # worker's lock short (see below). LLM_DEADLINE_SECONDS is pinned to 60, so a value in
    # .env cannot make the lock longer (spec 07, R13).
    short_lock = {
        "JOB_TIMEOUT_SECONDS": "10",
        "INDEX_TIMEOUT_SECONDS": "60",
        "AGENT_TIMEOUT_SECONDS": "30",
        "LLM_DEADLINE_SECONDS": "60",
    }
    slow = {**short_lock, "PROCESSING_DELAY_SECONDS": "6"}
    first = lab.start_worker(slow)
    case_id = create_case(api)
    # 20 pages, so the pages are read in the process pool.
    uploaded = upload_bytes(api, case_id, "long.pdf", make_long_pdf(20))
    assert uploaded.status_code == 202, uploaded.text
    document_id = uploaded.json()["id"]
    wait_for_status(api, case_id, document_id, ("processing",), 20)

    pool = child_processes(first.process.pid)
    assert pool, "the worker has no pool processes to check"
    first.process.send_signal(signal.SIGKILL)
    first.process.wait()

    # arq's lock on the job runs out after worker_lock_seconds (jobs/time_limits.py, spec 05 R15,
    # spec 07 R13 and spec 08b S6): max of the four job timeouts
    #   reading job 3 x 10 + 10 + 2 x 30 + 30 = 130,
    #   index job 60 + 90 + 30 + 30 = 210,
    #   agent job 30 + 60 + 30 + 30 + 30 = 180,
    #   review job 30 + 60 + 30 + 30 + 4 x 30 + 30 = 300 (the checkpoint saves, spec 08b)
    # plus 10 = 310 seconds. Then the new worker takes the job. We wait 360 s, a margin of 50 s.
    # (Before spec 08b's task 5 the lock is still 220 s, so the job is taken sooner.)
    lab.start_worker(short_lock)
    ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 360)
    assert ready["status"] == "ready", ready
    assert ready["tries"] == 2
    assert ready["page_count"] == 20
    pages = api.get(f"/cases/{case_id}/documents/{document_id}/pages").json()
    assert len(pages) == 20
    assert "Page 20 of the test file" in pages[19]["text"]

    # The old worker's pool processes notice that their parent is gone and stop.
    deadline = time.monotonic() + 10
    still_running = pool
    while still_running and time.monotonic() < deadline:
        time.sleep(0.5)
        still_running = []
        for pid in pool:
            if is_running(pid):
                still_running.append(pid)
    assert still_running == [], f"pool processes of the killed worker still run: {still_running}"


def story_a_stopped_worker_loses_no_job(api, lab):
    """A worker stopped with SIGTERM in the middle of a job: a new worker runs it again at once."""
    first = lab.start_worker({"JOB_TIMEOUT_SECONDS": "10", "PROCESSING_DELAY_SECONDS": "6"})
    case_id = create_case(api)
    uploaded = upload_bytes(api, case_id, "long.pdf", make_long_pdf(20))
    document_id = uploaded.json()["id"]
    wait_for_status(api, case_id, document_id, ("processing",), 20)

    first.process.send_signal(signal.SIGTERM)
    first.process.wait(timeout=20)

    lab.start_worker()
    ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 20)
    assert ready["status"] == "ready", ready
    assert ready["tries"] == 2
    assert len(api.get(f"/cases/{case_id}/documents/{document_id}/pages").json()) == 20


def story_a_deleted_document_ends_its_job_quietly(api, lab):
    """A document deleted before its job runs: the job ends as "gone", with no error."""
    case_id = create_case(api)
    document_id = upload_sample(api, case_id, "dubai-star-trading-2025.pdf").json()["id"]
    deleted = api.delete(f"/cases/{case_id}/documents/{document_id}")
    assert deleted.status_code == 204, deleted.text

    worker = lab.start_worker()
    log = wait_for_log(worker, [document_id, "gone"], 20)
    assert "Traceback" not in log
    assert api.get(f"/cases/{case_id}/documents").json() == []


def story_a_file_that_failed_three_times_stops(api, lab):
    """A document that already used its 3 tries is marked failed instead of being read again."""
    case_id = create_case(api)
    document_id = upload_sample(api, case_id, "dubai-star-trading-2025.pdf").json()["id"]
    run_sql(lab, "UPDATE case_documents SET tries = 3 WHERE id = :id", {"id": document_id})

    lab.start_worker()
    failed = wait_for_status(api, case_id, document_id, ("ready", "failed"), 20)
    assert failed["status"] == "failed", failed
    assert failed["error"] == FIXED_ERROR
    assert api.get(f"/cases/{case_id}/documents/{document_id}/pages").json() == []
    analysis = api.get(f"/cases/{case_id}/analysis").json()
    assert analysis["documents_processing"] == 0
    assert analysis["documents_failed"] == 1
    assert find_by_name(analysis["ratios"], "current_ratio")["value"] is None


def story_an_upload_while_redis_is_down_is_swept_up(api, lab):
    """With Redis down the upload still answers 202 at once; a worker's sweep reads it later."""
    with lab.extra_api({"REDIS_URL": "redis://127.0.0.1:1/1"}) as api_without_redis:
        health = api_without_redis.get("/health")
        assert health.status_code == 200, health.text
        assert health.json()["queue"] == "unreachable"

        case_id = create_case(api_without_redis)
        started = time.monotonic()
        uploaded = upload_sample(api_without_redis, case_id, "dubai-star-trading-2025.pdf")
        seconds = time.monotonic() - started
        assert uploaded.status_code == 202, uploaded.text
        assert seconds < 2, f"the upload took {seconds:.1f} s"
        document_id = uploaded.json()["id"]

    # The sweep picks up queued documents older than 30 s. Make this one older.
    older = {"id": document_id, "age": timedelta(seconds=31)}
    run_sql(lab, "UPDATE case_documents SET uploaded_at = uploaded_at - :age WHERE id = :id", older)

    lab.start_worker()
    ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 20)
    assert ready["status"] == "ready", ready


# Upload a 20-page and a 21-page file (the same file twice is refused) and wait until the
# worker has started both. Returns {document id: page count}.
def start_two_long_files(api, case_id: str) -> dict:
    page_counts = {}
    for page_count in (20, 21):
        uploaded = upload_bytes(api, case_id, f"{page_count}.pdf", make_long_pdf(page_count))
        assert uploaded.status_code == 202, uploaded.text
        page_counts[uploaded.json()["id"]] = page_count
    for document_id in page_counts:
        wait_for_status(api, case_id, document_id, ("processing",), 20)
    return page_counts


def story_redis_stops_in_the_middle_of_a_job(api, lab):
    """Redis stops while two files are read: both are saved, and the same worker carries on when it is back."""
    gate = RedisGate(lab.redis_url)
    try:
        worker = lab.start_worker({"PROCESSING_DELAY_SECONDS": "4"}, gate.url)
        case_id = create_case(api)
        page_counts = start_two_long_files(api, case_id)
        gate.close()

        # The pages go to PostgreSQL, so both jobs still finish.
        for document_id in page_counts:
            ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 20)
            assert ready["status"] == "ready", ready
            # The search index job cannot be queued now. The index sweep does it later.
            wait_for_log(worker, [f"Could not queue the index job for document {document_id}"], 10)
        assert "Redis is not reachable" in worker.log()
        assert worker.process.poll() is None, "the worker stopped"

        # The index sweep takes documents that wait longer than 30 s, so make these older.
        older = {"case_id": case_id, "age": timedelta(seconds=31)}
        run_sql(
            lab,
            "UPDATE case_documents SET search_status_changed_at = search_status_changed_at - :age"
            " WHERE case_id = :case_id",
            older,
        )
        # Redis is starting: it accepts connections and drops them. That is not "back".
        gate.open_but_hang_up()
        time.sleep(3)
        assert worker.process.poll() is None, "the worker stopped"
        assert "Redis is back" not in worker.log()
        gate.close()
        gate.open()
        wait_for_log(worker, ["Redis is back"], 10)
        for document_id, page_count in page_counts.items():
            # The sweep runs once a minute.
            wait_for_search_status(api, case_id, document_id, "indexed", 80)
            # Neither file was read a second time.
            assert get_document(api, case_id, document_id)["tries"] == 1
            check_long_pdf_pages(api, case_id, document_id, page_count)
        assert worker.process.poll() is None, "the worker stopped"
    finally:
        gate.close()


def story_redis_loses_its_data_and_the_worker_dies(api, lab):
    """Redis loses its data and the worker dies while two files are read: a new worker reads both again."""
    gate = RedisGate(lab.redis_url)
    try:
        first = lab.start_worker({"PROCESSING_DELAY_SECONDS": "4"}, gate.url)
        case_id = create_case(api)
        page_counts = start_two_long_files(api, case_id)
        gate.close()
        first.process.send_signal(signal.SIGKILL)
        first.process.wait()

        # Redis comes back empty: the files have no job any more. Only PostgreSQL knows
        # about them. The sweep takes them after 2 x the worker lock (1,520 s at the
        # defaults, jobs/time_limits.py), so make them older than the longest possible wait.
        lab.lose_redis_data()
        gate.open()
        older = {"age": timedelta(days=1)}
        run_sql(
            lab,
            "UPDATE case_documents SET status_changed_at = status_changed_at - :age"
            " WHERE status = 'processing'",
            older,
        )
        lab.start_worker(None, gate.url)
        for document_id, page_count in page_counts.items():
            ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 30)
            assert ready["status"] == "ready", ready
            check_long_pdf_pages(api, case_id, document_id, page_count)
    finally:
        gate.close()


def story_a_worker_can_be_stopped_while_redis_is_down(api, lab):
    """SIGTERM (or Ctrl+C) still stops a worker that waits for Redis, and its reading processes."""
    gate = RedisGate(lab.redis_url)
    try:
        worker = lab.start_worker({"PROCESSING_DELAY_SECONDS": "20"}, gate.url)
        case_id = create_case(api)
        start_two_long_files(api, case_id)
        pool = child_processes(worker.process.pid)
        assert pool, "the worker has no pool processes to check"
        gate.close()
        wait_for_log(worker, ["Redis is not reachable"], 10)
        worker.process.send_signal(signal.SIGTERM)
        # wait raises an error when the worker does not stop in time.
        worker.process.wait(timeout=10)
        for pid in pool:
            assert not is_running(pid), f"pool process {pid} still runs"
    finally:
        gate.close()


def story_a_scan_with_ocr_off_is_listed_not_read(api, lab):
    """E3: with OCR=off the scanned file is ready, its pages listed as not read, and no ratio has a value (spec 03a)"""
    lab.start_worker({"OCR": "off"})
    case_id = create_case(api)
    uploaded = upload_sample(api, case_id, "dubai-star-trading-2025-scanned.pdf")
    assert uploaded.status_code == 202, uploaded.text
    document_id = uploaded.json()["id"]
    ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 30)
    assert ready["status"] == "ready", ready
    assert ready["pages_without_ocr"] == [1, 2, 3]
    assert ready["pages_read_by_ocr"] == []
    assert ready["pages_without_text"] == [1, 2, 3]
    analysis = get_analysis(api, case_id)
    for ratio in analysis["ratios"]:
        assert ratio["value"] is None, ratio
    expected = "dubai-star-trading-2025-scanned.pdf is not used for the ratios."
    matching = []
    for warning in analysis["warnings"]:
        if warning.startswith(expected):
            matching.append(warning)
    assert len(matching) == 1, analysis


def story_a_long_statement_is_read_in_full(api, lab):
    """A 50-page PDF is read completely and in page order."""
    lab.start_worker()
    case_id = create_case(api)
    uploaded = upload_bytes(api, case_id, "fifty-pages.pdf", make_long_pdf(50))
    assert uploaded.status_code == 202, uploaded.text
    document_id = uploaded.json()["id"]
    ready = wait_for_status(api, case_id, document_id, ("ready", "failed"), 30)
    assert ready["status"] == "ready", ready
    assert ready["page_count"] == 50
    pages = api.get(f"/cases/{case_id}/documents/{document_id}/pages").json()
    assert len(pages) == 50
    for number, page in enumerate(pages, start=1):
        assert page["page_number"] == number
        assert f"Page {number} of the test file" in page["text"]
