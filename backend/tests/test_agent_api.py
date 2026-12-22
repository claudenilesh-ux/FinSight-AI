"""Starting and reading agent runs through the API (spec 07, R1, R2, R4 queue_unavailable)."""

import re
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.loop import STOP_MESSAGES, run_agent
from ai.providers import MockEmbedder, MockProvider
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow
from main import app
from test_agent_job import set_run
from test_agent_loop import NORMAL_TOOLS, case_a, clock, new_run  # noqa: F401 (fixtures)
from test_documents import new_case

client = TestClient(app)

NO_BODY = {"detail": "This endpoint takes no body."}
CASE_NOT_FOUND = {"detail": "Case not found"}
RUN_IN_PROGRESS = {"detail": "An agent run is already in progress for this case."}
RUN_NOT_FOUND = {"detail": "Agent run not found"}
QUEUE_DOWN = {"detail": "The job queue is not reachable. Try again later."}


def runs_url(case_id) -> str:
    return f"/cases/{case_id}/agent-runs"


def all_runs(case_id) -> list[AgentRunRow]:
    with Session(engine) as session:
        query = select(AgentRunRow).where(AgentRunRow.case_id == case_id)
        return list(session.scalars(query))


# ---------- POST (R1) ----------


def test_starting_a_run_queues_it(fake_queue):
    case_id = new_case()
    response = client.post(runs_url(case_id))
    assert response.status_code == 202, response.text
    run = response.json()
    assert run["case_id"] == case_id
    assert run["status"] == "queued"
    assert run["stop_reason"] is None
    assert run["stop_message"] is None
    assert re.fullmatch(r"[0-9a-f]{32}", run["trace_id"])
    assert run["step_budget"] == 6
    assert run["most_steps"] == 16
    assert run["steps_used"] == 0
    assert run["tokens_in"] == 0
    assert run["tokens_out"] == 0
    assert run["token_budget"] == 60000
    assert run["started_at"] is None
    assert run["finished_at"] is None
    assert run["memo_id"] is None
    assert "steps" not in run

    rows = all_runs(case_id)
    assert len(rows) == 1
    assert str(rows[0].id) == run["id"]
    assert rows[0].status == "queued"
    assert [str(run_id) for run_id in fake_queue.enqueued_runs] == [run["id"]]


def test_an_unknown_case_is_404(fake_queue):
    response = client.post(runs_url(uuid4()))
    assert (response.status_code, response.json()) == (404, CASE_NOT_FOUND)
    assert fake_queue.enqueued_runs == []


def test_a_body_is_refused():
    case_id = new_case()
    for body in ({}, {"x": 1}):
        response = client.post(runs_url(case_id), json=body)
        assert (response.status_code, response.json()) == (422, NO_BODY)
    assert all_runs(case_id) == []


def test_no_body_and_an_empty_body_are_accepted():
    first = new_case()
    assert client.post(runs_url(first)).status_code == 202
    second = new_case()
    assert client.post(runs_url(second), content=b"").status_code == 202


def test_a_second_run_while_one_is_queued_or_running_is_409(fake_queue):
    case_id = new_case()
    run_id = client.post(runs_url(case_id)).json()["id"]
    response = client.post(runs_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)

    set_run(run_id, status="running")
    response = client.post(runs_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)
    assert len(all_runs(case_id)) == 1
    assert len(fake_queue.enqueued_runs) == 1


def test_a_new_run_is_allowed_after_the_old_one_ended():
    case_id = new_case()
    run_id = client.post(runs_url(case_id)).json()["id"]
    set_run(run_id, status="stopped", stop_reason="timeout")
    assert client.post(runs_url(case_id)).status_code == 202
    assert len(all_runs(case_id)) == 2


def test_two_posts_at_the_same_moment_give_one_202_and_one_409():
    case_id = new_case()
    barrier = threading.Barrier(2)
    answers = []

    def post():
        own_client = TestClient(app)
        barrier.wait()
        response = own_client.post(runs_url(case_id))
        answers.append((response.status_code, response.json()))

    threads = [threading.Thread(target=post), threading.Thread(target=post)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    codes = sorted([answers[0][0], answers[1][0]])
    assert codes == [202, 409], answers
    for code, body in answers:
        if code == 409:
            assert body == RUN_IN_PROGRESS
    assert len(all_runs(case_id)) == 1


def test_a_queue_that_is_down_gives_503_and_a_stopped_run(fake_queue):
    case_id = new_case()
    fake_queue.reachable = False
    response = client.post(runs_url(case_id))
    assert (response.status_code, response.json()) == (503, QUEUE_DOWN)

    rows = all_runs(case_id)
    assert len(rows) == 1
    assert rows[0].status == "stopped"
    assert rows[0].stop_reason == "queue_unavailable"
    assert rows[0].finished_at is not None

    listed = client.get(runs_url(case_id)).json()
    assert listed[0]["stop_reason"] == "queue_unavailable"
    assert listed[0]["stop_message"] == "The job queue could not be reached."
    assert STOP_MESSAGES["queue_unavailable"] == "The job queue could not be reached."

    # The ended run does not block a new one.
    fake_queue.reachable = True
    assert client.post(runs_url(case_id)).status_code == 202


# ---------- GET (R2) ----------


def test_the_list_shows_the_20_newest_runs_newest_first():
    case_id = new_case()
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    run_ids = []
    for number in range(21):
        run_id = new_run(case_id)
        # Ended runs, so the one-active-run rule does not stop the next insert.
        set_run(
            run_id,
            status="stopped",
            stop_reason="step_budget",
            created_at=start + timedelta(minutes=number),
        )
        run_ids.append(str(run_id))

    response = client.get(runs_url(case_id))
    assert response.status_code == 200
    listed = []
    for run in response.json():
        listed.append(run["id"])
        assert "steps" not in run
        assert run["stop_message"] == "The agent used all the steps it was allowed."
    newest_first = list(reversed(run_ids))
    assert listed == newest_first[:20]


def test_the_list_of_an_unknown_case_is_404():
    response = client.get(runs_url(uuid4()))
    assert (response.status_code, response.json()) == (404, CASE_NOT_FOUND)


def test_the_detail_has_every_step_in_order():
    case_id = new_case()
    run_id = new_run(case_id)
    with Session(engine) as session:
        # Saved out of order on purpose.
        for number in (2, 1, 3):
            session.add(
                AgentStepRow(
                    run_id=run_id,
                    step_number=number,
                    tool="get_ratios",
                    arguments={},
                    outcome="ok",
                    progress=number == 1,
                    summary={"ratios_with_value": number},
                    tokens_in=10,
                    tokens_out=5,
                    attempts=1,
                    latency_ms=7,
                )
            )
        session.commit()

    response = client.get(f"{runs_url(case_id)}/{run_id}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["id"] == str(run_id)
    numbers = []
    for step in detail["steps"]:
        numbers.append(step["step_number"])
    assert numbers == [1, 2, 3]
    first = detail["steps"][0]
    assert first["tool"] == "get_ratios"
    assert first["arguments"] == {}
    assert first["outcome"] == "ok"
    assert first["progress"] is True
    assert first["summary"] == {"ratios_with_value": 1}
    assert first["tokens_in"] == 10
    assert first["tokens_out"] == 5
    assert first["attempts"] == 1
    assert first["latency_ms"] == 7


def test_a_run_of_another_case_is_404_like_an_unknown_id():
    case_a_id = new_case("Dubai Star Trading LLC")
    case_b_id = new_case("Al Noor Foods LLC")
    run_b = new_run(case_b_id)

    other = client.get(f"{runs_url(case_a_id)}/{run_b}")
    unknown = client.get(f"{runs_url(case_a_id)}/{uuid4()}")
    assert (other.status_code, other.json()) == (404, RUN_NOT_FOUND)
    assert (unknown.status_code, unknown.json()) == (404, RUN_NOT_FOUND)
    # It is not listed in A either.
    assert client.get(runs_url(case_a_id)).json() == []


def test_a_completed_run_shows_its_steps_and_memo(case_a, clock):  # noqa: F811
    case_id = case_a["case_id"]
    run_id = new_run(case_id)
    assert run_agent(run_id, MockProvider("normal"), MockEmbedder(), 300) == "completed"

    detail = client.get(f"{runs_url(case_id)}/{run_id}").json()
    assert detail["status"] == "completed"
    assert detail["stop_reason"] == "completed"
    assert detail["stop_message"] == "The memo is drafted."
    assert detail["steps_used"] == 8
    assert detail["memo_id"] is not None
    assert detail["model"] is not None
    assert detail["prompt_version"] == "agent_step v2"
    tools = []
    for step in detail["steps"]:
        tools.append(step["tool"])
    assert tools == NORMAL_TOOLS

    memo = client.get(f"/cases/{case_id}/memos/{detail['memo_id']}")
    assert memo.status_code == 200
    assert memo.json()["run_id"] == str(run_id)
