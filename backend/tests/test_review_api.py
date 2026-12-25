"""Starting and reading multi-agent reviews through the API (spec 08a, R1, R2, R20 e, R30)."""

from datetime import datetime, timezone
import re
import threading
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agents.review_agents import AGENT_LABELS, AGENT_TASK_MESSAGES
from ai.providers import MockEmbedder, MockProvider
from database.connection import engine
from database.tables import AgentRunRow, AgentStepRow, AgentTaskRow
from jobs.queue import review_job_id_for
from jobs.review import run_review
from main import app
from test_agent_job import set_run
from test_agent_loop import case_a, new_run  # noqa: F401 (fixtures)
from test_documents import new_case
from test_review_loop import clock, new_review_run  # noqa: F401 (fixtures)

client = TestClient(app)

NO_BODY = {"detail": "This endpoint takes no body."}
CASE_NOT_FOUND = {"detail": "Case not found"}
RUN_IN_PROGRESS = {"detail": "An agent run is already in progress for this case."}
RUN_NOT_FOUND = {"detail": "Agent run not found"}
QUEUE_DOWN = {"detail": "The job queue is not reachable. Try again later."}


def review_url(case_id) -> str:
    return f"/cases/{case_id}/review-runs"


def runs_url(case_id) -> str:
    return f"/cases/{case_id}/agent-runs"


def all_runs(case_id) -> list[AgentRunRow]:
    with Session(engine) as session:
        query = select(AgentRunRow).where(AgentRunRow.case_id == case_id)
        return list(session.scalars(query))


# ---------- POST (R1) ----------


def test_starting_a_review_queues_it(fake_queue):
    case_id = new_case()
    response = client.post(review_url(case_id))
    assert response.status_code == 202, response.text
    run = response.json()
    assert run["case_id"] == case_id
    assert run["kind"] == "review"
    assert run["status"] == "queued"
    assert run["stop_reason"] is None
    assert run["stop_message"] is None
    assert run["stopped_agent"] is None
    assert re.fullmatch(r"[0-9a-f]{32}", run["trace_id"])
    assert run["step_budget"] == 32
    assert run["most_steps"] == 32
    assert run["token_budget"] == 69000
    assert run["steps_used"] == 0
    assert run["started_at"] is None
    assert run["memo_id"] is None
    assert "steps" not in run

    rows = all_runs(case_id)
    assert len(rows) == 1
    assert rows[0].kind == "review"
    assert rows[0].status == "queued"
    assert rows[0].step_budget == 32
    # The review's own job, with the run id as its argument (job id review-run:<run id>,
    # checked on a real Redis in test_queue.py).
    assert [str(run_id) for run_id in fake_queue.enqueued_reviews] == [run["id"]]
    assert fake_queue.enqueued_runs == []
    assert review_job_id_for(run["id"]) == f"review-run:{run['id']}"


def test_an_unknown_case_is_404(fake_queue):
    response = client.post(review_url(uuid4()))
    assert (response.status_code, response.json()) == (404, CASE_NOT_FOUND)
    assert fake_queue.enqueued_reviews == []


def test_a_body_is_refused(fake_queue):
    case_id = new_case()
    for body in ({}, {"x": 1}):
        response = client.post(review_url(case_id), json=body)
        assert (response.status_code, response.json()) == (422, NO_BODY)
    assert all_runs(case_id) == []
    assert fake_queue.enqueued_reviews == []


def test_no_body_and_an_empty_body_are_accepted():
    first = new_case()
    assert client.post(review_url(first)).status_code == 202
    second = new_case()
    assert client.post(review_url(second), content=b"").status_code == 202


def test_a_second_review_while_one_is_queued_or_running_is_409(fake_queue):
    case_id = new_case()
    run_id = client.post(review_url(case_id)).json()["id"]
    response = client.post(review_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)

    set_run(run_id, status="running")
    response = client.post(review_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)
    assert len(all_runs(case_id)) == 1
    assert len(fake_queue.enqueued_reviews) == 1


def test_a_review_while_a_single_run_is_active_is_409(fake_queue):
    case_id = new_case()
    single_id = client.post(runs_url(case_id)).json()["id"]
    response = client.post(review_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)

    set_run(single_id, status="running")
    response = client.post(review_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)
    assert fake_queue.enqueued_reviews == []


def test_a_single_run_while_a_review_is_active_is_409(fake_queue):
    case_id = new_case()
    review_id = client.post(review_url(case_id)).json()["id"]
    response = client.post(runs_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)

    set_run(review_id, status="running")
    response = client.post(runs_url(case_id))
    assert (response.status_code, response.json()) == (409, RUN_IN_PROGRESS)
    assert fake_queue.enqueued_runs == []


def test_a_new_review_is_allowed_after_the_old_one_ended():
    case_id = new_case()
    run_id = client.post(review_url(case_id)).json()["id"]
    set_run(run_id, status="stopped", stop_reason="critic_rounds")
    assert client.post(review_url(case_id)).status_code == 202
    assert len(all_runs(case_id)) == 2


# Two POSTs at the same moment, each on its own client. Returns both answers.
def post_at_once(first_url: str, second_url: str) -> list:
    barrier = threading.Barrier(2)
    answers = []

    def post(url):
        own_client = TestClient(app)
        barrier.wait()
        response = own_client.post(url)
        answers.append((response.status_code, response.json()))

    threads = [
        threading.Thread(target=post, args=(first_url,)),
        threading.Thread(target=post, args=(second_url,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return answers


def assert_one_202_and_one_409(answers: list) -> None:
    codes = sorted([answers[0][0], answers[1][0]])
    assert codes == [202, 409], answers
    for code, body in answers:
        if code == 409:
            assert body == RUN_IN_PROGRESS


def test_two_reviews_at_the_same_moment_give_one_202_and_one_409():
    case_id = new_case()
    answers = post_at_once(review_url(case_id), review_url(case_id))
    assert_one_202_and_one_409(answers)
    assert len(all_runs(case_id)) == 1


def test_a_review_and_a_single_run_at_the_same_moment_give_one_202_and_one_409():
    case_id = new_case()
    answers = post_at_once(review_url(case_id), runs_url(case_id))
    assert_one_202_and_one_409(answers)
    assert len(all_runs(case_id)) == 1


def test_a_queue_that_is_down_gives_503_and_a_stopped_review(fake_queue, caplog):
    case_id = new_case()
    fake_queue.reachable = False
    caplog.set_level("INFO", logger="ai.agent")
    response = client.post(review_url(case_id))
    assert (response.status_code, response.json()) == (503, QUEUE_DOWN)

    rows = all_runs(case_id)
    assert len(rows) == 1
    assert rows[0].kind == "review"
    assert rows[0].status == "stopped"
    assert rows[0].stop_reason == "queue_unavailable"
    assert rows[0].finished_at is not None

    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("agent run:"):
            lines.append(record.getMessage())
    assert len(lines) == 1
    assert "stop_reason=queue_unavailable" in lines[0]
    assert lines[0].endswith("kind=review stopped_agent=None")

    listed = client.get(runs_url(case_id)).json()
    assert listed[0]["kind"] == "review"
    assert listed[0]["stop_message"] == "The job queue could not be reached."

    # The ended run does not block a new one.
    fake_queue.reachable = True
    assert client.post(review_url(case_id)).status_code == 202


# ---------- GET (R2) ----------


def add_task(run_id, agent: str, execution: int, status: str, stop_reason) -> None:
    finished_at = None
    if status != "running":
        finished_at = func.now()
    with Session(engine) as session:
        session.add(
            AgentTaskRow(
                run_id=run_id,
                agent=agent,
                execution=execution,
                status=status,
                stop_reason=stop_reason,
                steps_used=1,
                step_budget=1,
                tokens_in=10 * execution,
                tokens_out=5,
                finished_at=finished_at,
            )
        )
        session.commit()


def add_step(run_id, agent: str, execution: int, step_number: int, tool: str) -> None:
    with Session(engine) as session:
        session.add(
            AgentStepRow(
                run_id=run_id,
                agent=agent,
                execution=execution,
                step_number=step_number,
                tool=tool,
                arguments={},
                outcome="ok",
                progress=True,
                summary={},
                tokens_in=0,
                tokens_out=0,
                attempts=1,
                latency_ms=1,
            )
        )
        session.commit()


# A review with rows of several agents and two executions of the writer and the critic,
# saved out of order on purpose.
def seeded_review(case_id):
    run_id = new_review_run(case_id)
    add_task(run_id, "critic", 2, "completed", "completed")
    add_task(run_id, "writer", 2, "completed", "completed")
    add_task(run_id, "critic", 1, "stopped", "sent_back")
    add_task(run_id, "writer", 1, "completed", "completed")
    add_task(run_id, "risk_analyst", 1, "completed", "completed")
    add_task(run_id, "cash_flow_analyst", 1, "completed", "completed")
    add_task(run_id, "profit_and_loss_analyst", 1, "skipped", "skipped")
    add_task(run_id, "balance_sheet_analyst", 1, "running", None)

    add_step(run_id, "critic", 2, 1, "check_memo")
    add_step(run_id, "writer", 2, 1, "write_memo")
    add_step(run_id, "critic", 1, 1, "check_memo")
    add_step(run_id, "writer", 1, 1, "write_memo")
    add_step(run_id, "risk_analyst", 1, 2, "get_page")
    add_step(run_id, "risk_analyst", 1, 1, "search_documents")
    add_step(run_id, "cash_flow_analyst", 1, 2, "get_figures")
    add_step(run_id, "cash_flow_analyst", 1, 1, "get_ratios")
    add_step(run_id, "balance_sheet_analyst", 1, 1, "get_ratios")
    return run_id


def test_the_detail_of_a_review_lists_agents_and_steps_in_a_stable_order():
    case_id = new_case()
    run_id = seeded_review(case_id)

    response = client.get(f"{runs_url(case_id)}/{run_id}")
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["kind"] == "review"
    assert detail["most_steps"] == 32
    assert detail["token_budget"] == 69000

    agents = []
    for task in detail["agents"]:
        agents.append((task["agent"], task["execution"]))
        assert task["label"] == AGENT_LABELS[task["agent"]]
    assert agents == [
        ("balance_sheet_analyst", 1),
        ("profit_and_loss_analyst", 1),
        ("cash_flow_analyst", 1),
        ("risk_analyst", 1),
        ("writer", 1),
        ("writer", 2),
        ("critic", 1),
        ("critic", 2),
    ]

    steps = []
    for step in detail["steps"]:
        steps.append((step["agent"], step["execution"], step["step_number"]))
        assert step["agent_label"] == AGENT_LABELS[step["agent"]]
    assert steps == [
        ("balance_sheet_analyst", 1, 1),
        ("cash_flow_analyst", 1, 1),
        ("cash_flow_analyst", 1, 2),
        ("risk_analyst", 1, 1),
        ("risk_analyst", 1, 2),
        ("writer", 1, 1),
        ("writer", 2, 1),
        ("critic", 1, 1),
        ("critic", 2, 1),
    ]


def test_each_task_has_its_status_message_and_counts():
    case_id = new_case()
    run_id = seeded_review(case_id)
    detail = client.get(f"{runs_url(case_id)}/{run_id}").json()
    by_key = {}
    for task in detail["agents"]:
        by_key[(task["agent"], task["execution"])] = task

    running = by_key[("balance_sheet_analyst", 1)]
    assert running["status"] == "running"
    assert running["stop_reason"] is None
    assert running["stop_message"] is None
    assert running["finished_at"] is None

    skipped = by_key[("profit_and_loss_analyst", 1)]
    assert skipped["status"] == "skipped"
    assert skipped["stop_message"] == AGENT_TASK_MESSAGES["skipped"]

    sent_back = by_key[("critic", 1)]
    assert sent_back["status"] == "stopped"
    assert sent_back["stop_reason"] == "sent_back"
    assert sent_back["stop_message"] == (
        "The critic found problems and sent the draft back to the writer."
    )
    assert sent_back["finished_at"] is not None

    writer_2 = by_key[("writer", 2)]
    assert writer_2["tokens_in"] == 20
    assert writer_2["tokens_out"] == 5
    assert writer_2["steps_used"] == 1
    assert writer_2["model"] is None
    assert writer_2["prompt_version"] is None
    assert writer_2["started_at"] is not None


def test_a_single_run_has_no_agents_and_the_memo_agent_label():
    case_id = new_case()
    run_id = new_run(case_id)
    add_step(run_id, "memo_agent", 1, 1, "get_ratios")
    detail = client.get(f"{runs_url(case_id)}/{run_id}").json()
    assert detail["kind"] == "single"
    assert detail["agents"] == []
    assert detail["stopped_agent"] is None
    assert detail["most_steps"] == 16
    assert detail["token_budget"] == 60000
    assert detail["step_budget"] == 6
    assert len(detail["steps"]) == 1
    assert detail["steps"][0]["agent"] == "memo_agent"
    assert detail["steps"][0]["agent_label"] == "Memo agent"
    assert detail["steps"][0]["execution"] == 1


def test_the_list_shows_both_kinds():
    case_id = new_case()
    single_id = new_run(case_id)
    set_run(single_id, status="stopped", stop_reason="timeout")
    review_id = client.post(review_url(case_id)).json()["id"]

    listed = client.get(runs_url(case_id)).json()
    kinds = {}
    for run in listed:
        kinds[run["id"]] = (run["kind"], run["most_steps"], run["token_budget"])
        assert "agents" not in run
    assert kinds == {str(single_id): ("single", 16, 60000), review_id: ("review", 32, 69000)}


def test_a_review_stopped_by_an_agent_and_one_stopped_by_the_critic_are_read():
    case_id = new_case()
    stopped = new_review_run(case_id)
    set_run(
        stopped,
        status="stopped",
        stop_reason="agent_stopped",
        stopped_agent="writer",
    )
    detail = client.get(f"{runs_url(case_id)}/{stopped}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["stop_message"] == "An agent of the review stopped before it finished."
    assert detail.json()["stopped_agent"] == "writer"

    critic = new_review_run(case_id)
    set_run(critic, status="stopped", stop_reason="critic_rounds")
    detail = client.get(f"{runs_url(case_id)}/{critic}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["stop_message"] == "The critic refused the memo draft three times."
    assert detail.json()["stopped_agent"] is None


# ---------- Case isolation (R20 e) ----------


def test_bs_review_under_as_case_is_404_like_an_unknown_id():
    case_a_id = new_case("Dubai Star Trading LLC")
    case_b_id = new_case("Al Noor Foods LLC")
    review_b = seeded_review(case_b_id)
    # Setup check: B's review can be read under B.
    assert client.get(f"{runs_url(case_b_id)}/{review_b}").status_code == 200

    other = client.get(f"{runs_url(case_a_id)}/{review_b}")
    unknown = client.get(f"{runs_url(case_a_id)}/{uuid4()}")
    assert (other.status_code, other.json()) == (404, RUN_NOT_FOUND)
    assert (unknown.status_code, unknown.json()) == (404, RUN_NOT_FOUND)
    # It is not listed in A either.
    assert client.get(runs_url(case_a_id)).json() == []


# ---------- The whole way: POST, the job, GET ----------


def test_a_posted_review_runs_in_the_job_and_shows_its_agents_and_memo(case_a, clock):  # noqa: F811
    case_id = case_a["case_id"]
    run_id = client.post(review_url(case_id)).json()["id"]
    reason = run_review(UUID(run_id), MockProvider("normal"), MockEmbedder(), 300)
    assert reason == "completed"

    detail = client.get(f"{runs_url(case_id)}/{run_id}").json()
    assert detail["status"] == "completed"
    assert detail["stop_message"] == "The memo is drafted."
    assert detail["steps_used"] == 14
    assert detail["prompt_version"] == "memo_writer v6"
    assert detail["memo_id"] is not None
    agents = []
    for task in detail["agents"]:
        agents.append(task["agent"])
        assert task["status"] == "completed"
    assert agents == [
        "balance_sheet_analyst",
        "profit_and_loss_analyst",
        "cash_flow_analyst",
        "risk_analyst",
        "writer",
        "critic",
    ]
    assert len(detail["steps"]) == 14
    assert detail["steps"][-1]["tool"] == "check_memo"
    assert detail["steps"][-1]["agent_label"] == "Critic"

    memo = client.get(f"/cases/{case_id}/memos/{detail['memo_id']}")
    assert memo.status_code == 200
    assert memo.json()["run_id"] == run_id


# ---------- resumes (spec 08b, R18) ----------

# The internal columns of a review's lease and claim: never in an API answer.
HIDDEN_RUN_FIELDS = ["lease_token", "lease_until", "claims"]


def assert_no_hidden_field(response_text: str) -> None:
    for name in HIDDEN_RUN_FIELDS:
        assert name not in response_text


def test_a_resumed_review_is_listed_and_read_with_its_resumes(fake_queue):
    case_id = new_case()
    review_id = client.post(review_url(case_id)).json()["id"]
    set_run(
        review_id,
        status="running",
        lease_token=uuid4(),
        lease_until=datetime.now(timezone.utc),
        resumes=2,
        claims=3,
    )
    # The setup really saved the row.
    with Session(engine) as session:
        row = session.get(AgentRunRow, UUID(review_id))
        assert row.resumes == 2
        assert row.claims == 3
        assert row.lease_token is not None

    listed = client.get(runs_url(case_id))
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    assert listed.json()[0]["resumes"] == 2
    assert_no_hidden_field(listed.text)

    detail = client.get(f"{runs_url(case_id)}/{review_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["resumes"] == 2
    assert_no_hidden_field(detail.text)


def test_a_new_review_and_a_single_run_have_no_resumes(fake_queue):
    case_id = new_case()
    single_id = new_run(case_id)
    set_run(single_id, status="stopped", stop_reason="timeout")

    posted = client.post(review_url(case_id))
    assert posted.status_code == 202, posted.text
    assert posted.json()["resumes"] == 0
    assert_no_hidden_field(posted.text)

    single = client.get(f"{runs_url(case_id)}/{single_id}")
    assert single.status_code == 200, single.text
    assert single.json()["resumes"] == 0
    assert_no_hidden_field(single.text)

    listed = client.get(runs_url(case_id))
    resumes_by_kind = {}
    for run in listed.json():
        resumes_by_kind[run["kind"]] = run["resumes"]
    assert resumes_by_kind == {"single": 0, "review": 0}
    assert_no_hidden_field(listed.text)
