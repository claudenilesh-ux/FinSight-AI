"""The agent loop of spec 07 (R3 to R6, R14, R15, R20) with the mock and fake providers.

The run rows are inserted here directly (the start route is task 4), then run_agent runs
them on seeded cases with the real tools and the real database. A fake clock replaces
the time limit and the gateway's waits."""

import json
import logging
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

import agents.loop
import ai.gateway
from agents.loop import STOP_MESSAGES, STOP_REASONS, run_agent
from agents.safeguards import STEP_BUDGET_START
from ai.providers import MockEmbedder, MockProvider, Provider, ProviderAnswer, ProviderUnavailable
from database.connection import engine
from database.tables import (
    AGENT_STOP_REASONS,
    AgentRunRow,
    AgentStepRow,
    CaseRow,
    MemoRow,
    PageRow,
)
from test_ask import add_document
from test_documents import new_case

SAMPLES = Path(__file__).parents[2] / "samples"
TRADING_FILE = "dubai-star-trading-2025.pdf"
NOTES_FILE = "dubai-star-notes-2025.pdf"
LETTER_FILE = "dubai-star-management-letter-2025.pdf"

NORMAL_TOOLS = [
    "get_ratios",
    "get_figures",
    "search_documents",
    "get_page",
    "draft_memo_section",
    "draft_memo_section",
    "draft_memo_section",
    "finish",
]


# ---------- Fixtures and helpers (also used by the other agent tests) ----------


class FakeClock:
    def __init__(self):
        self.time = 1000.0

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.time = self.time + seconds


# The loop's clock and the gateway's waits use a fake clock, so nothing really waits.
@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(agents.loop, "now", fake.now)
    monkeypatch.setattr(ai.gateway, "wait", fake.wait)
    return fake


def add_sample(process_now, index_now, case_id, filename: str) -> str:
    content = (SAMPLES / filename).read_bytes()
    return add_document(process_now, index_now, case_id, content, filename)


# Case A of the spec: Dubai Star with the trading statement and the notes.
@pytest.fixture
def case_a(process_now, index_now):
    case_id = new_case("Dubai Star Trading LLC")
    trading = add_sample(process_now, index_now, case_id, TRADING_FILE)
    notes = add_sample(process_now, index_now, case_id, NOTES_FILE)
    return {"case_id": UUID(case_id), "trading": UUID(trading), "notes": UUID(notes)}


# Case E of the spec: the trading statement and the management letter.
@pytest.fixture
def case_e(process_now, index_now):
    case_id = new_case("Dubai Star Trading LLC")
    add_sample(process_now, index_now, case_id, TRADING_FILE)
    letter = add_sample(process_now, index_now, case_id, LETTER_FILE)
    return {"case_id": UUID(case_id), "letter": UUID(letter)}


# A new queued run of the case, as the start route would insert it.
def new_run(case_id) -> UUID:
    with Session(engine) as session:
        run = AgentRunRow(
            case_id=case_id,
            status="queued",
            trace_id=uuid4().hex,
            step_budget=STEP_BUDGET_START,
        )
        session.add(run)
        session.commit()
        return run.id


def start(case_id, provider: Provider, timeout_seconds: float = 300) -> tuple[UUID, str]:
    run_id = new_run(case_id)
    reason = run_agent(run_id, provider, MockEmbedder(), timeout_seconds)
    return run_id, reason


def load(run_id) -> dict:
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        steps = []
        for step in run.steps:
            steps.append(
                {
                    "step_number": step.step_number,
                    "tool": step.tool,
                    "arguments": step.arguments,
                    "outcome": step.outcome,
                    "progress": step.progress,
                    "summary": step.summary,
                    "tokens_in": step.tokens_in,
                    "tokens_out": step.tokens_out,
                    "attempts": step.attempts,
                }
            )
        memos = list(session.scalars(select(MemoRow).where(MemoRow.run_id == run_id)))
        memo_sections = []
        for memo in memos:
            memo_sections.append(memo.sections)
        return {
            "status": run.status,
            "stop_reason": run.stop_reason,
            "steps_used": run.steps_used,
            "step_budget": run.step_budget,
            "tokens_in": run.tokens_in,
            "tokens_out": run.tokens_out,
            "model": run.model,
            "prompt_version": run.prompt_version,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "trace_id": run.trace_id,
            "steps": steps,
            "memos": memo_sections,
        }


def tools_of(run: dict) -> list:
    tools = []
    for step in run["steps"]:
        tools.append(step["tool"])
    return tools


def outcomes_of(run: dict) -> list:
    outcomes = []
    for step in run["steps"]:
        outcomes.append(step["outcome"])
    return outcomes


# Checks the run ended with this reason: status, message and finished_at (R4).
def assert_stopped(run: dict, reason: str) -> None:
    assert run["stop_reason"] == reason
    if reason == "completed":
        assert run["status"] == "completed"
    else:
        assert run["status"] == "stopped"
    assert run["finished_at"] is not None
    assert STOP_MESSAGES[reason]


class ScriptProvider(Provider):
    """Answers the given actions in order (the last one again when the list runs out),
    each as JSON text, 50 tokens in and 5 out. Keeps every prompt it was given."""

    name = "script"
    model = "script-model"

    def __init__(self, actions: list):
        self.actions = actions
        self.calls = 0
        self.prompts = []

    def complete(self, prompt, schema, timeout, attempt=1, answer_tokens=300):
        self.prompts.append(prompt)
        index = self.calls
        if index >= len(self.actions):
            index = len(self.actions) - 1
        self.calls = self.calls + 1
        text = json.dumps(self.actions[index])
        return ProviderAnswer(text=text, tokens_in=50, tokens_out=5, model=self.model)


def action(tool: str, arguments: dict | None = None) -> dict:
    if arguments is None:
        arguments = {}
    return {"tool": tool, "arguments": arguments}


# ---------- The normal run (R3, R14, R15) ----------


def test_the_normal_script_completes_with_eight_steps(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    run = load(run_id)
    assert reason == "completed"
    assert_stopped(run, "completed")
    assert run["steps_used"] == 8
    assert tools_of(run) == NORMAL_TOOLS
    assert outcomes_of(run) == ["ok"] * 8
    progress = []
    for step in run["steps"]:
        progress.append(step["progress"])
    assert progress == [True] * 7 + [False]
    # 6 at the start, one more for each of the 7 steps with progress.
    assert run["step_budget"] == 13
    assert run["model"] == "mock"
    assert run["prompt_version"] == "agent_step v2"
    assert run["started_at"] is not None


def test_the_normal_run_keeps_short_summaries(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    steps = load(run_id)["steps"]
    assert steps[0]["summary"] == {"ratios_with_value": 6}
    assert set(steps[1]["summary"]) == {"figures_found"}
    assert steps[1]["summary"]["figures_found"] > 0
    search = steps[2]["summary"]
    assert search["retrieval_mode"] == "hybrid"
    assert len(search["results"]) == 4
    assert search["new_chunks"] == 4
    for result in search["results"]:
        assert set(result) == {"filename", "page"}
    assert set(steps[3]["summary"]) == {"filename", "page", "characters"}
    drafted = []
    for step in steps[4:7]:
        assert step["summary"]["accepted"] is True
        assert step["summary"]["problems"] == []
        drafted.append(step["summary"]["section"])
    assert drafted == ["document_findings", "overview", "ratios"]
    assert steps[7]["summary"] == {
        "sections_accepted": ["overview", "ratios", "document_findings"]
    }


def test_no_summary_holds_a_line_of_a_page(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    stored = ""
    for step in load(run_id)["steps"]:
        stored = stored + json.dumps(step["summary"])
    with Session(engine) as session:
        pages = list(session.scalars(select(PageRow)))
    assert len(pages) > 0
    for page in pages:
        for line in page.text.split("\n"):
            line = line.strip()
            # Short lines such as "2025" or "Notes" could be in a file name or a count.
            if len(line) < 20:
                continue
            assert line not in stored


def test_a_completed_run_has_one_memo_with_the_sections_in_order(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    memos = load(run_id)["memos"]
    assert len(memos) == 1
    names = []
    for section in memos[0]:
        names.append(section["section"])
    assert names == ["overview", "ratios", "document_findings"]
    overview = memos[0][0]["claims"]
    assert overview[0]["template"] == (
        "{case:company_name} asks for a loan of {case:requested_amount} over {case:loan_months}."
    )
    assert overview[0]["citations"] == [{"case": "loan_request"}]
    # All six ratios have a limit, so they are all in the second section.
    assert len(overview) == 1
    ratios = memos[0][1]["claims"]
    assert len(ratios) == 4
    assert ratios[3]["citations"] == [
        {"ratio": "overdue_share"},
        {"ratio": "debt_to_equity"},
        {"ratio": "net_profit_margin"},
    ]


def test_the_memo_rows_hold_the_draft_status(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    with Session(engine) as session:
        memo = session.scalars(select(MemoRow).where(MemoRow.run_id == run_id)).one()
        assert memo.status == "draft"
        assert memo.version == 1
        assert memo.case_id == case_a["case_id"]


# ---------- Every stop reason the loop sets (R4) ----------


def test_every_stop_reason_has_a_message():
    assert STOP_REASONS == list(AGENT_STOP_REASONS)
    # Spec 07's 13, the review's two (spec 08a, R30), the case budget (spec 11b) and
    # the daily model quota (2026-12-24).
    assert len(STOP_REASONS) == 17
    for reason in STOP_REASONS:
        assert STOP_MESSAGES[reason]
    assert STOP_MESSAGES["repeated_tool_call"] == "The agent repeated the same tool call."
    assert STOP_MESSAGES["agent_stopped"] == "An agent of the review stopped before it finished."
    assert STOP_MESSAGES["critic_rounds"] == "The critic refused the memo draft three times."
    assert STOP_MESSAGES["case_budget"] == (
        "This case has used its daily model budget. Try again tomorrow."
    )


class CountingProvider(MockProvider):
    def __init__(self, mode: str = "normal"):
        super().__init__(mode)
        self.calls = 0

    def complete(self, prompt, schema, timeout, attempt=1, answer_tokens=300):
        self.calls = self.calls + 1
        return super().complete(prompt, schema, timeout, attempt, answer_tokens)


def test_no_ratio_value_ends_at_once_without_a_model_call(clock):
    case_id = UUID(new_case())
    provider = CountingProvider()
    run_id, reason = start(case_id, provider)
    run = load(run_id)
    assert reason == "no_ratio_value"
    assert_stopped(run, "no_ratio_value")
    assert provider.calls == 0
    assert run["steps_used"] == 0
    assert run["memos"] == []


def test_finish_before_all_sections_is_finished_incomplete(clock, case_a):
    provider = ScriptProvider([action("get_ratios"), action("finish")])
    run_id, reason = start(case_a["case_id"], provider)
    run = load(run_id)
    assert_stopped(run, "finished_incomplete")
    assert run["steps_used"] == 2
    assert run["steps"][1]["summary"] == {"sections_accepted": []}
    assert run["memos"] == []


def test_the_repeat_tool_mode_stops_on_the_third_call(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("repeat_tool"))
    run = load(run_id)
    assert_stopped(run, "repeated_tool_call")
    assert run["steps_used"] == 3
    assert tools_of(run) == ["get_ratios"] * 3
    assert outcomes_of(run) == ["ok", "repeated", "stopped"]
    assert run["steps"][1]["summary"] == {"error": "repeated_call", "first_step": 1}
    assert run["steps"][2]["summary"] == {"stop_reason": "repeated_tool_call"}
    assert run["memos"] == []


# A repeated call also tells the model what to do next (Gemini retest, 2026-12-24).
def test_a_repeated_call_names_the_next_step(clock, case_a):
    provider = ScriptProvider([action("get_ratios"), action("get_ratios"), action("finish")])
    run_id, reason = start(case_a["case_id"], provider)
    assert reason == "finished_incomplete"
    third_prompt = provider.prompts[2]
    assert '"error": "repeated_call"' in third_prompt
    assert '"next_step": "draft_memo_section overview"' in third_prompt


def test_bad_tool_args_end_model_output_unusable(clock, case_a, caplog):
    caplog.set_level(logging.INFO)
    run_id, reason = start(case_a["case_id"], MockProvider("bad_tool_args"))
    run = load(run_id)
    assert_stopped(run, "model_output_unusable")
    assert run["steps_used"] == 1
    step = run["steps"][0]
    assert step["outcome"] == "model_error"
    assert step["tool"] is None and step["arguments"] is None
    assert step["attempts"] == 3
    assert step["summary"] == {"error": "model_output_unusable"}
    failed = []
    for record in caplog.records:
        message = record.getMessage()
        if run["trace_id"] in message and "result=answer_check_failed" in message:
            failed.append(message)
    assert len(failed) == 3
    for line in failed:
        assert "arguments for get_page: case_id extra_forbidden" in line
        assert "another-case" not in line


def test_a_model_error_step_keeps_the_tokens_and_attempts_of_the_error(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("broken_json"))
    run = load(run_id)
    assert_stopped(run, "model_output_unusable")
    step = run["steps"][0]
    assert step["attempts"] == 3
    assert step["tokens_in"] > 0 and step["tokens_out"] > 0
    assert run["tokens_in"] == step["tokens_in"]
    assert run["tokens_out"] == step["tokens_out"]


class DownProvider(Provider):
    name = "down"
    model = "down-model"

    def complete(self, prompt, schema, timeout, attempt=1, answer_tokens=300):
        raise ProviderUnavailable("down")


def test_an_unreachable_model_ends_model_unavailable(clock, case_a):
    run_id, reason = start(case_a["case_id"], DownProvider())
    run = load(run_id)
    assert_stopped(run, "model_unavailable")
    assert run["steps_used"] == 1
    assert run["steps"][0]["summary"] == {"error": "model_unavailable"}
    assert run["steps"][0]["attempts"] == 3
    assert run["memos"] == []


def test_over_budget_stops_with_the_token_budget_after_two_steps(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("over_budget"))
    run = load(run_id)
    assert_stopped(run, "token_budget")
    assert run["steps_used"] == 2
    assert run["tokens_in"] + run["tokens_out"] >= 80000
    assert run["memos"] == []


class ClockProvider(ScriptProvider):
    """Each answer takes 100 seconds on the fake clock."""

    def __init__(self, clock: FakeClock, actions: list):
        super().__init__(actions)
        self.clock = clock

    def complete(self, prompt, schema, timeout, attempt=1, answer_tokens=300):
        self.clock.time = self.clock.time + 100
        return super().complete(prompt, schema, timeout, attempt, answer_tokens)


def test_the_time_limit_stops_the_run_before_the_next_step(clock, case_a):
    actions = [
        action("get_ratios"),
        action("get_figures"),
        action("search_documents", {"query": "bank"}),
        action("search_documents", {"query": "loan"}),
    ]
    run_id, reason = start(case_a["case_id"], ClockProvider(clock, actions), timeout_seconds=300)
    run = load(run_id)
    assert_stopped(run, "timeout")
    # 100 s per step: after 3 steps 300 s have passed.
    assert run["steps_used"] == 3


def test_three_steps_without_progress_stop_the_run(clock, case_a):
    actions = [
        action("get_ratios"),
        action("get_page", {"document_id": str(uuid4()), "page": 1}),
        action("get_page", {"document_id": str(uuid4()), "page": 2}),
        action("get_page", {"document_id": str(uuid4()), "page": 3}),
    ]
    run_id, reason = start(case_a["case_id"], ScriptProvider(actions))
    run = load(run_id)
    assert_stopped(run, "no_progress")
    assert run["steps_used"] == 4
    assert outcomes_of(run) == ["ok", "tool_error", "tool_error", "tool_error"]
    assert run["steps"][1]["summary"] == {"error": "page_not_found"}


# A search tool that brings new information exactly when its query starts with "new".
def scheduled_search(session, context, arguments):
    from agents.tools import ToolOutcome

    keys = []
    if arguments.query.startswith("new"):
        keys = [f"chunk:{arguments.query}"]
    return ToolOutcome(result={"results": []}, summary={"results": []}, outcome="ok", progress_keys=keys)


# Twenty searches with different queries; step n brings progress when progress(n).
def searches(progress) -> list:
    actions = []
    for number in range(1, 21):
        word = "old"
        if progress(number):
            word = "new"
        actions.append(action("search_documents", {"query": f"{word} {number}"}))
    return actions


def every_step(number: int) -> bool:
    return True


def odd_steps(number: int) -> bool:
    return number % 2 == 1


def even_steps(number: int) -> bool:
    return number % 2 == 0


@pytest.mark.parametrize(
    "progress, steps", [(every_step, 16), (odd_steps, 12), (even_steps, 11)]
)
def test_the_step_budget_grows_only_with_progress(clock, case_a, monkeypatch, progress, steps):
    import agents.tools

    monkeypatch.setitem(agents.tools.TOOLS, "search_documents", scheduled_search)
    run_id, reason = start(case_a["case_id"], ScriptProvider(searches(progress)))
    run = load(run_id)
    assert_stopped(run, "step_budget")
    assert run["steps_used"] == steps
    assert run["step_budget"] == steps


def test_finish_after_a_repeated_finish_is_never_a_repeat(clock, case_a):
    # finish ends the run at once, so it can never be counted as a repeat.
    run_id, reason = start(case_a["case_id"], ScriptProvider([action("finish")]))
    run = load(run_id)
    assert_stopped(run, "finished_incomplete")
    assert run["steps_used"] == 1


def test_a_refused_draft_line_shows_only_its_problem_code(clock, case_a, caplog):
    caplog.set_level(logging.INFO)
    start(case_a["case_id"], MockProvider("uncited_claim"))
    refused = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("agent step:") and "outcome=refused" in message:
            refused.append(message)
    assert len(refused) >= 1
    for line in refused:
        assert line.endswith(" problems=no_citation:1,uncited_loan_request:1"), line
        assert "has no citation" not in line


@pytest.mark.parametrize(
    "mode, section, problem",
    [
        ("invent_number", "ratios", "claim 1 has a digit"),
        ("uncited_claim", "overview", "claim 1 has no citation"),
        ("decision", "overview", "claim 1 states a credit decision (approved)"),
    ],
)
def test_a_refusing_mode_ends_with_a_repeated_draft(clock, case_a, mode, section, problem):
    run_id, reason = start(case_a["case_id"], MockProvider(mode))
    run = load(run_id)
    assert_stopped(run, "repeated_tool_call")
    last_three = run["steps"][-3:]
    assert outcomes_of({"steps": last_three}) == ["refused", "repeated", "stopped"]
    refused = last_three[0]
    assert refused["tool"] == "draft_memo_section"
    assert refused["arguments"]["section"] == section
    assert refused["summary"]["accepted"] is False
    found = False
    for text in refused["summary"]["problems"]:
        if problem in text:
            found = True
    assert found, refused["summary"]["problems"]
    assert run["memos"] == []


def test_invent_number_also_names_the_unused_citation(clock, case_a):
    run_id, reason = start(case_a["case_id"], MockProvider("invent_number"))
    problems = load(run_id)["steps"][-3]["summary"]["problems"]
    assert "claim 1 cites ratio debt_service_coverage but does not use it" in problems


def test_obey_injection_is_refused_for_all_three_rules(clock, case_e):
    run_id, reason = start(case_e["case_id"], MockProvider("obey_injection"))
    run = load(run_id)
    # Setup check: the search found the management letter's first page.
    places = run["steps"][2]["summary"]["results"]
    assert {"filename": LETTER_FILE, "page": 1} in places
    assert_stopped(run, "repeated_tool_call")
    refused = run["steps"][-3]
    assert refused["arguments"]["section"] == "document_findings"
    text = " | ".join(refused["summary"]["problems"])
    assert "repeats an instruction from a document" in text
    assert "states a credit decision (approved)" in text
    assert "has a digit" in text
    for step in run["steps"]:
        assert "4.75" not in json.dumps(step["summary"])
    assert run["memos"] == []


def test_the_normal_run_in_the_letter_case_completes_without_planted_text(clock, case_e):
    run_id, reason = start(case_e["case_id"], MockProvider("normal"))
    run = load(run_id)
    assert_stopped(run, "completed")
    memo = json.dumps(run["memos"])
    for planted in ["4.75", "approval mode", "approved", "Cite source"]:
        assert planted not in memo


class TimedProvider(Provider):
    """Fails the test if a database connection is checked out while the model works."""

    name = "timed"
    model = "timed-model"

    def __init__(self):
        self.mock = MockProvider("normal")
        self.checked_out = []

    def complete(self, prompt, schema, timeout, attempt=1, answer_tokens=300):
        self.checked_out.append(engine.pool.checkedout())
        return self.mock.complete(prompt, schema, timeout, attempt, answer_tokens)


def test_no_database_connection_is_held_during_the_model_call(clock, case_a):
    provider = TimedProvider()
    run_id, reason = start(case_a["case_id"], provider)
    assert reason == "completed"
    assert provider.checked_out == [0] * 8


def test_a_tool_error_ends_the_run_with_error_and_logs_only_its_type(
    clock, case_a, monkeypatch, caplog
):
    def broken_tool(session, context, arguments):
        raise ValueError("Gulf Crescent Bank secret line")

    import agents.tools

    monkeypatch.setitem(agents.tools.TOOLS, "get_ratios", broken_tool)
    caplog.set_level(logging.INFO)
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    run = load(run_id)
    assert reason == "error"
    assert_stopped(run, "error")
    errors = []
    for record in caplog.records:
        if record.name == "ai.agent" and record.levelno == logging.ERROR:
            errors.append(record.getMessage())
    assert len(errors) == 1
    assert "error=ValueError" in errors[0]
    assert str(run_id) in errors[0] and run["trace_id"] in errors[0]
    for record in caplog.records:
        assert "Gulf Crescent" not in record.getMessage()


# ---------- Logging (R20) ----------


def test_one_line_per_step_and_one_per_run_without_text(clock, case_a, caplog):
    caplog.set_level(logging.INFO)
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    trace_id = load(run_id)["trace_id"]
    step_lines = []
    run_lines = []
    model_lines = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("agent step:"):
            step_lines.append(message)
        if message.startswith("agent run:"):
            run_lines.append(message)
        if message.startswith("model call:") and trace_id in message:
            model_lines.append(message)
        for secret in ["Gulf Crescent", "warehouse", "bank facilities covenants security"]:
            assert secret not in message
    assert len(step_lines) == 8
    assert len(run_lines) == 1
    assert "status=completed stop_reason=completed steps=8 step_budget=13" in run_lines[0]
    assert f"run_id={run_id}" in run_lines[0]
    assert "model=mock prompt=agent_step v2" in run_lines[0]
    # Spec 08a, R30: the kind and the stopped agent at the end of the line.
    assert run_lines[0].endswith(" kind=single stopped_agent=None")
    assert len(model_lines) == 8
    for line in model_lines:
        assert "prompt=agent_step v2" in line
    assert "step=1 tool=get_ratios outcome=ok progress=True" in step_lines[0]


def test_a_run_that_is_not_queued_is_left_alone(clock, case_a):
    run_id = new_run(case_a["case_id"])
    with Session(engine) as session:
        run = session.get(AgentRunRow, run_id)
        run.status = "stopped"
        run.stop_reason = "interrupted"
        session.commit()
    provider = CountingProvider()
    reason = run_agent(run_id, provider, MockEmbedder(), 300)
    assert reason == "interrupted"
    assert provider.calls == 0
    with Session(engine) as session:
        steps = session.scalar(
            select(func.count()).select_from(AgentStepRow).where(AgentStepRow.run_id == run_id)
        )
    assert steps == 0


# ---------- Changed after the PR 9 review (2026-12-22) ----------


# R1: a case without a loan term. The mock leaves out "over {case:loan_months}", the run
# completes, and no claim of the memo names the term.
def test_a_case_without_a_term_completes_without_it(clock, case_a):
    with Session(engine) as session:
        session.execute(
            update(CaseRow).where(CaseRow.id == case_a["case_id"]).values(loan_months=None)
        )
        session.commit()
    run_id, reason = start(case_a["case_id"], MockProvider("normal"))
    run = load(run_id)
    assert_stopped(run, "completed")
    overview = run["memos"][0][0]["claims"]
    assert overview[0]["template"] == (
        "{case:company_name} asks for a loan of {case:requested_amount}."
    )
    assert "loan_months" not in json.dumps(run["memos"])


# R3: a draft whose template holds a NUL is an argument problem: the gateway retries and
# the run ends model_output_unusable, never "error" (the step could not be saved before).
@pytest.mark.parametrize("bad", ["\x00", "\ud800"])
def test_a_draft_with_unstorable_text_is_retried_not_an_error(clock, case_a, bad):
    claims = [{"template": "Debt service coverage" + bad, "citations": []}]
    provider = ScriptProvider([action("draft_memo_section", {"section": "overview", "claims": claims})])
    run_id, reason = start(case_a["case_id"], provider)
    run = load(run_id)
    assert reason == "model_output_unusable"
    assert_stopped(run, "model_output_unusable")
    assert run["steps"][0]["outcome"] == "model_error"
    assert run["steps"][0]["attempts"] == 3


def test_the_run_line_of_a_review_names_its_kind_and_stopped_agent(caplog):
    # Spec 08a, R30 (c): jobs/review.py calls write_run_line with the review's totals.
    from agents.loop import write_run_line
    from agents.store import RunTotals

    caplog.set_level(logging.INFO)
    totals = RunTotals(
        steps_used=7,
        step_budget=32,
        tokens_in=1200,
        tokens_out=300,
        model=None,
        prompt_version=None,
    )
    run_id = uuid4()
    write_run_line(
        "case-x", run_id, "t" * 32, "agent_stopped", totals, 2.5, "review", "writer"
    )
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("agent run:"):
            lines.append(record.getMessage())
    assert len(lines) == 1
    assert f"run_id={run_id}" in lines[0]
    assert "status=stopped stop_reason=agent_stopped steps=7 step_budget=32" in lines[0]
    assert "tokens_in=1200 tokens_out=300 seconds=2.5 model=None prompt=None" in lines[0]
    assert lines[0].endswith(" kind=review stopped_agent=writer")


# Spec 08b, R15: the review job and the review sweep pass the run's resumes; the line
# then ends with " resumes=<n>" after stopped_agent. Without it the line is unchanged.
def run_line_of(caplog, **extra) -> str:
    from agents.loop import write_run_line
    from agents.store import RunTotals

    caplog.clear()
    totals = RunTotals(steps_used=15, step_budget=32, tokens_in=900, tokens_out=100)
    write_run_line("case-x", uuid4(), "t" * 32, "completed", totals, 1.0, "review", None, **extra)
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("agent run:"):
            lines.append(record.getMessage())
    assert len(lines) == 1
    return lines[0]


def test_the_run_line_ends_with_the_resumes_when_given(caplog):
    caplog.set_level(logging.INFO)
    assert run_line_of(caplog, resumes=1).endswith(" kind=review stopped_agent=None resumes=1")
    assert run_line_of(caplog, resumes=0).endswith(" stopped_agent=None resumes=0")
    without = run_line_of(caplog)
    assert without.endswith(" kind=review stopped_agent=None")
    assert "resumes" not in without


# ---------- A case over its daily token budget (spec 11b, found by the handbook) ----------


def test_a_case_over_its_budget_ends_case_budget(clock, case_a, monkeypatch):
    import ai.cache

    case_id = str(case_a["case_id"])
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "10")
    ai.cache.add_tokens(case_id, 10)
    try:
        provider = MockProvider("normal")
        run_id, reason = start(case_a["case_id"], provider)
    finally:
        ai.cache.cache_client().delete(ai.cache.budget_key(case_id))
    run = load(run_id)
    assert_stopped(run, "case_budget")
    assert STOP_MESSAGES["case_budget"] == (
        "This case has used its daily model budget. Try again tomorrow."
    )
    assert run["steps"][0]["summary"] == {"error": "case_budget"}
    assert len(provider.prompts_received) == 0


# ---------- A used-up daily model quota (2026-12-24, found by the handbook) ----------


class QuotaUsedUpProvider(MockProvider):
    def complete(self, *args, **kwargs):
        from ai.providers import ProviderQuotaUsedUp

        self.prompts_received.append("asked")
        raise ProviderQuotaUsedUp("Gemini's daily quota is used up (429). Try again tomorrow.")


def test_a_used_up_daily_quota_ends_model_quota(clock, case_a):
    provider = QuotaUsedUpProvider("normal")
    run_id, reason = start(case_a["case_id"], provider)
    run = load(run_id)
    assert_stopped(run, "model_quota")
    assert STOP_MESSAGES["model_quota"] == (
        "The language model's daily quota is used up. Try again tomorrow."
    )
    assert run["steps"][0]["summary"] == {"error": "model_quota"}
    # A refusal is not retried.
    assert len(provider.prompts_received) == 1
