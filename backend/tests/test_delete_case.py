# Deleting a whole case (spec 19): what goes, what stays, and what happens when something
# else works on the case at the same moment.

import threading
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

import ai.cache
import analysis_cache
import routes.agent_runs
import routes.documents
from database.connection import engine
from database.tables import AgentStepRow, AgentTaskRow, AuditEventRow, Base, DocumentRow
from routes.cases import AGENTS_WORKING
from test_agent_api import new_run, set_run
from test_cache_api import cached, cached_keys, explain  # noqa: F401 (fixture)
from test_corrections import save
from test_documents import SAMPLE, client, new_case, set_status, upload, upload_ready
from test_memo_api import approval, decision, edit_body, memo_case, memo_url  # noqa: F401 (fixture)

CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
# These do not belong to a case, or stay on purpose: the history outlives the case.
NOT_COUNTED = ("audit_events", "eval_runs", "eval_scores")
GONE = {"detail": "Case not found"}


# How many rows each table has: {"credit_cases": 1, ...}. A table added later is counted too.
def row_counts() -> dict:
    names = list(CHECKPOINT_TABLES)
    for name in Base.metadata.tables:
        if name not in NOT_COUNTED:
            names.append(name)
    counts = {}
    with engine.connect() as connection:
        for name in names:
            counts[name] = connection.scalar(text(f"SELECT count(*) FROM {name}"))
    return counts


# One row in each of the three checkpoint tables, as an interrupted review leaves them.
def add_checkpoints(run_id) -> None:
    values = {"thread": str(run_id)}
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) VALUES (:thread, 'c', '{}')"),
            values,
        )
        connection.execute(
            text("INSERT INTO checkpoint_blobs (thread_id, channel, version, type) VALUES (:thread, 'c', '1', 'x')"),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO checkpoint_writes (thread_id, checkpoint_id, task_id, idx, channel, blob) "
                "VALUES (:thread, 'c', 't', 0, 'c', '')"
            ),
            values,
        )


# Give the case of memo_case a row in every other table too.
def fill_every_table(case: dict) -> None:
    case_id = case["case_id"]
    save(case_id)
    edited = client.put(memo_url(case_id, case["memo_id"]), json=edit_body(case["document_id"]))
    assert edited.status_code == 200, edited.text
    run_id = new_run(UUID(case_id))
    set_run(run_id, status="stopped", stop_reason="error")
    with Session(engine) as session:
        session.add(AgentTaskRow(run_id=run_id, agent="writer", execution=1, status="running"))
        session.add(
            AgentStepRow(
                run_id=run_id, step_number=1, outcome="ok", progress=True, summary={},
                tokens_in=1, tokens_out=1, attempts=1, latency_ms=1,
            )
        )
        session.commit()
    add_checkpoints(run_id)


def events_of(case_id) -> list:
    query = select(AuditEventRow).where(AuditEventRow.case_id == UUID(case_id)).order_by(AuditEventRow.seq)
    with Session(engine) as session:
        return list(session.scalars(query))


def actions_of(case_id) -> list[str]:
    actions = []
    for row in events_of(case_id):
        actions.append(row.action)
    return actions


# ---------- What goes and what stays (R1, R2, R8) ----------


def test_nothing_of_the_case_stays_but_its_history(memo_case):  # noqa: F811
    fill_every_table(memo_case)
    case_id = memo_case["case_id"]
    # The test is only worth something when every table really has a row.
    for name, count in row_counts().items():
        assert count > 0, name
    before = actions_of(case_id)

    response = client.delete(f"/cases/{case_id}")

    assert response.status_code == 204
    assert response.content == b""
    for name, count in row_counts().items():
        assert count == 0, name
    assert actions_of(case_id) == before + ["case_deleted"]
    last = events_of(case_id)[-1]
    assert last.detail == "Dubai Star Trading LLC"
    assert last.subject_id == UUID(case_id)


def test_every_address_of_the_case_is_not_found():
    case_id = new_case()
    assert client.delete(f"/cases/{case_id}").status_code == 204
    for part in ("", "/documents", "/analysis", "/agent-runs", "/memos", "/graph", "/trends", "/audit-events"):
        response = client.get(f"/cases/{case_id}{part}")
        assert response.status_code == 404, part
    assert client.get("/cases").json() == []
    again = client.delete(f"/cases/{case_id}")
    assert again.status_code == 404
    assert again.json() == GONE
    assert actions_of(case_id) == ["case_created", "case_deleted"]


def test_an_unknown_case_is_not_found():
    case_id = str(uuid4())
    response = client.delete(f"/cases/{case_id}")
    assert response.status_code == 404
    assert response.json() == GONE
    assert events_of(case_id) == []


def test_a_body_is_refused():
    case_id = new_case()
    assert client.request("DELETE", f"/cases/{case_id}", json={"force": True}).status_code == 422
    assert client.get(f"/cases/{case_id}").status_code == 200


# ---------- Another case keeps everything (R4) ----------


def test_another_case_with_the_same_content_is_untouched(memo_case, process_now):  # noqa: F811
    other = new_case()
    upload_ready(process_now, other, SAMPLE)
    save(other)
    fill_every_table(memo_case)
    kept = memo_case["case_id"]
    kept_analysis = client.get(f"/cases/{kept}/analysis").json()
    kept_memos = client.get(f"/cases/{kept}/memos").json()
    kept_events = actions_of(kept)
    counts = row_counts()

    assert client.delete(f"/cases/{other}").status_code == 204

    after = row_counts()
    assert after["credit_cases"] == 1
    assert after["case_documents"] == 1
    assert after["figure_corrections"] == 1
    for name in ("chunks", "agent_runs", "agent_steps", "agent_tasks", "memos", "memo_approvals") + CHECKPOINT_TABLES:
        assert after[name] == counts[name], name
    assert client.get(f"/cases/{kept}/analysis").json() == kept_analysis
    assert client.get(f"/cases/{kept}/memos").json() == kept_memos
    assert actions_of(kept) == kept_events


# ---------- Redis (R3) ----------


# Two cases with a saved explanation and a saved analysis.
@pytest.fixture
def two_saved_cases(cached, process_now, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ANALYSIS_CACHE", "on")
    case_ids = []
    for _ in range(2):
        case_id = new_case()
        upload_ready(process_now, case_id, SAMPLE)
        cached["cases"].append(case_id)
        explain(case_id)
        assert client.get(f"/cases/{case_id}/analysis").status_code == 200
        assert len(cached_keys(case_id)) == 1
        assert ai.cache.cache_client().exists(analysis_cache.key_of(case_id)) == 1
        case_ids.append(case_id)
    yield case_ids
    for case_id in case_ids:
        analysis_cache.forget_analysis(case_id)


def test_saved_answers_go_too_but_only_of_this_case(two_saved_cases):
    deleted, kept = two_saved_cases
    assert client.delete(f"/cases/{deleted}").status_code == 204
    assert cached_keys(deleted) == []
    assert ai.cache.cache_client().exists(analysis_cache.key_of(deleted)) == 0
    assert len(cached_keys(kept)) == 1
    assert ai.cache.cache_client().exists(analysis_cache.key_of(kept)) == 1


def test_without_redis_the_delete_still_works(monkeypatch):
    case_id = new_case()
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:9/0")
    assert client.delete(f"/cases/{case_id}").status_code == 204
    assert client.get(f"/cases/{case_id}").status_code == 404


# ---------- Agents and files at work (R5, R6) ----------


@pytest.mark.parametrize("kind", ["agent-runs", "review-runs"])
@pytest.mark.parametrize("run_status", ["queued", "running"])
def test_a_case_with_agents_at_work_is_not_deleted(kind, run_status):
    case_id = new_case()
    upload(case_id, SAMPLE)
    run_id = client.post(f"/cases/{case_id}/{kind}").json()["id"]
    set_run(UUID(run_id), status=run_status)
    counts = row_counts()

    response = client.delete(f"/cases/{case_id}")

    assert response.status_code == 409
    assert response.json() == {"detail": AGENTS_WORKING}
    assert row_counts() == counts
    assert "case_deleted" not in actions_of(case_id)

    set_run(UUID(run_id), status="stopped", stop_reason="interrupted")
    assert client.delete(f"/cases/{case_id}").status_code == 204


@pytest.mark.parametrize("document_status", ["queued", "processing", "failed"])
def test_an_unfinished_file_does_not_block(document_status, process_now):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    set_status(document_id, document_status)
    assert client.delete(f"/cases/{case_id}").status_code == 204
    # The worker's job comes later and finds nothing.
    assert process_now(document_id) == "gone"
    assert row_counts()["document_pages"] == 0


def test_while_the_worker_saves_a_file_the_answer_is_try_again(monkeypatch):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    with Session(engine) as worker:
        worker.get(DocumentRow, UUID(document_id), with_for_update=True)
        response = client.delete(f"/cases/{case_id}")
        assert response.status_code == 503
        assert "still working" in response.json()["detail"]
    assert client.get(f"/cases/{case_id}").status_code == 200
    assert client.delete(f"/cases/{case_id}").status_code == 204


# ---------- At the same moment (R7) ----------


def test_two_deletes_at_once_give_one_event():
    case_id = new_case()
    start = threading.Barrier(2)
    answers = []

    def one_delete():
        start.wait()
        answers.append(client.delete(f"/cases/{case_id}").status_code)

    threads = [threading.Thread(target=one_delete), threading.Thread(target=one_delete)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == [204, 404]
    assert actions_of(case_id).count("case_deleted") == 1


# The case is deleted after the upload looked it up, but before it saves the file.
def test_an_upload_into_a_case_deleted_meanwhile_is_not_found(monkeypatch, fake_queue):
    case_id = new_case()

    def delete_first(content):
        assert client.delete(f"/cases/{case_id}").status_code == 204

    monkeypatch.setattr(routes.documents, "check_pdf", delete_first)
    response = upload(case_id, SAMPLE)
    assert response.status_code == 404
    assert response.json() == GONE
    assert row_counts()["case_documents"] == 0
    assert "document_uploaded" not in actions_of(case_id)
    assert fake_queue.enqueued == []


@pytest.mark.parametrize("kind", ["agent-runs", "review-runs"])
def test_a_run_for_a_case_deleted_meanwhile_is_not_found(kind, monkeypatch, fake_queue):
    case_id = new_case()

    def delete_first(*arguments, **keywords):
        assert client.delete(f"/cases/{case_id}").status_code == 204

    monkeypatch.setattr(routes.agent_runs, "record_event", delete_first)
    response = client.post(f"/cases/{case_id}/{kind}")
    assert response.status_code == 404
    assert response.json() == GONE
    assert row_counts()["agent_runs"] == 0
    assert fake_queue.enqueued_runs + fake_queue.enqueued_reviews == []


# The run is queued, ends at once, and the case is deleted before the answer is built.
@pytest.mark.parametrize("kind", ["agent-runs", "review-runs"])
def test_a_run_whose_case_is_deleted_after_queuing_still_gets_its_answer(kind, monkeypatch, fake_queue):
    case_id = new_case()

    def end_and_delete(run_id) -> bool:
        set_run(run_id, status="stopped", stop_reason="error")
        assert client.delete(f"/cases/{case_id}").status_code == 204
        return True

    monkeypatch.setattr(fake_queue, "enqueue_agent_run", end_and_delete)
    monkeypatch.setattr(fake_queue, "enqueue_review_run", end_and_delete)
    response = client.post(f"/cases/{case_id}/{kind}")
    assert response.status_code == 202
    assert response.json()["status"] == "queued"


# Delete the case right after the next commit of a session, as a delete that waited for
# that commit would.
@pytest.fixture
def delete_after_commit():
    waiting = []
    answers = []

    def after_commit(session):
        if len(waiting) == 0:
            return
        case_id = waiting.pop()
        answers.append(client.delete(f"/cases/{case_id}").status_code)

    event.listen(Session, "after_commit", after_commit)
    yield {"waiting": waiting, "answers": answers}
    event.remove(Session, "after_commit", after_commit)


def test_an_upload_or_entered_figure_saved_just_before_still_gets_its_answer(delete_after_commit):
    case_id = new_case()
    delete_after_commit["waiting"].append(case_id)
    response = upload(case_id, SAMPLE)
    assert response.status_code == 202
    assert response.json()["status"] == "queued"

    case_id = new_case()
    delete_after_commit["waiting"].append(case_id)
    assert save(case_id)["amount"] == "150.00"

    assert delete_after_commit["answers"] == [204, 204]
    counts = row_counts()
    assert counts["case_documents"] == 0
    assert counts["figure_corrections"] == 0


@pytest.mark.parametrize("action", ["edit", "approve", "reject"])
def test_a_memo_changed_just_before_never_gives_a_500(memo_case, delete_after_commit, action):  # noqa: F811
    case_id = memo_case["case_id"]
    url = memo_url(case_id, memo_case["memo_id"])
    approve_body = approval(case_id, memo_case["memo_id"])
    delete_after_commit["waiting"].append(case_id)
    if action == "edit":
        response = client.put(url, json=edit_body(memo_case["document_id"]))
    elif action == "approve":
        response = client.post(f"{url}/approve", json=approve_body)
    else:
        response = client.post(f"{url}/reject", json=decision(comment="No"))
    assert delete_after_commit["answers"] == [204]
    assert response.status_code == 404
    assert response.json() == {"detail": "This was deleted in the meantime."}


def test_the_approval_of_a_deleted_case_stays_in_the_history(memo_case):  # noqa: F811
    case_id = memo_case["case_id"]
    url = memo_url(case_id, memo_case["memo_id"])
    assert client.post(f"{url}/approve", json=approval(case_id, memo_case["memo_id"])).status_code == 200
    assert client.delete(f"/cases/{case_id}").status_code == 204
    assert actions_of(case_id)[-2:] == ["memo_approved", "case_deleted"]
    assert events_of(case_id)[-2].detail == "Layla"
