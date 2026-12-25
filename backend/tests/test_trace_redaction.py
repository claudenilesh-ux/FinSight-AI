"""The stored trace of a refused draft or submit (spec 10b, R10).

A step of draft_memo_section, submit_findings or submit_risks whose outcome is not "ok"
is saved with "[refused text removed]" in place of each claim's template. Its citations
and its problems stay. The loop's own history keeps the model's text, so the next prompt
still shows the model what to fix."""

import json

import pytest
from fastapi.testclient import TestClient

from agents.redaction import REDACTED_TOOLS, REFUSED_TEXT, stored_arguments
from ai.providers import MockProvider, read_data_from_prompt
from main import app
from test_agent_isolation import run_through_the_api
from test_agent_loop import case_a, case_e, clock, load, start  # noqa: F401 (fixtures)
from test_review_graph import review
from test_review_loop import steps_of

client = TestClient(app)

CITATION = {"document_id": "11111111-1111-1111-1111-111111111111", "page": 1}
DECISION_TEMPLATE = "{case:company_name} is approved for {case:requested_amount}."


def claims_arguments() -> dict:
    return {
        "section": "overview",
        "claims": [
            {"template": "The loan is approved.", "citations": [CITATION]},
            {"template": "Call +971 50 123 4567.", "citations": [{"ratio": "current_ratio"}]},
        ],
    }


# ---------- stored_arguments ----------


def test_the_list_of_tools_is_the_spec_list():
    assert REDACTED_TOOLS == ["draft_memo_section", "submit_findings", "submit_risks"]
    assert REFUSED_TEXT == "[refused text removed]"


@pytest.mark.parametrize("tool", REDACTED_TOOLS)
@pytest.mark.parametrize("outcome", ["refused", "repeated", "stopped"])
def test_a_step_that_was_not_accepted_loses_its_claim_texts(tool, outcome):
    arguments = claims_arguments()
    stored = stored_arguments(tool, arguments, outcome)
    assert stored == {
        "section": "overview",
        "claims": [
            {"template": REFUSED_TEXT, "citations": [CITATION]},
            {"template": REFUSED_TEXT, "citations": [{"ratio": "current_ratio"}]},
        ],
    }
    # The given arguments are not changed: the history keeps them.
    assert arguments == claims_arguments()


@pytest.mark.parametrize("tool", REDACTED_TOOLS)
def test_an_accepted_step_is_kept(tool):
    assert stored_arguments(tool, claims_arguments(), "ok") == claims_arguments()


@pytest.mark.parametrize("tool", ["get_page", "get_ratios", "search_documents", "finish", None])
@pytest.mark.parametrize("outcome", ["ok", "refused", "repeated", "stopped"])
def test_another_tool_is_kept(tool, outcome):
    assert stored_arguments(tool, claims_arguments(), outcome) == claims_arguments()


@pytest.mark.parametrize(
    "arguments",
    [
        None,
        "claims",
        ["a", "b"],
        {},
        {"section": "overview"},
        {"claims": "The loan is approved."},
        {"claims": None},
        {"claims": {"template": "The loan is approved."}},
    ],
)
def test_odd_shapes_are_kept(arguments):
    assert stored_arguments("draft_memo_section", arguments, "refused") == arguments


def test_odd_claims_in_a_list_are_kept_and_the_others_redacted():
    arguments = {
        "claims": [
            "The loan is approved.",
            {"citations": [CITATION]},
            7,
            {"template": "The loan is approved.", "citations": []},
        ]
    }
    stored = stored_arguments("submit_risks", arguments, "refused")
    assert stored == {
        "claims": [
            "The loan is approved.",
            {"citations": [CITATION]},
            7,
            {"template": REFUSED_TEXT, "citations": []},
        ]
    }


# ---------- The memo agent's loop (agents/loop.py) ----------


class RecordingProvider(MockProvider):
    """The mock, keeping every prompt."""

    def __init__(self, mode: str):
        super().__init__(mode)
        self.prompts = []

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        self.prompts.append(prompt)
        return super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)


def draft_steps(run: dict) -> list[dict]:
    found = []
    for step in run["steps"]:
        if step["tool"] == "draft_memo_section":
            found.append(step)
    return found


def templates_of(arguments: dict) -> list[str]:
    templates = []
    for claim in arguments["claims"]:
        templates.append(claim["template"])
    return templates


def test_the_loop_stores_a_refused_draft_without_its_text(clock, case_a):  # noqa: F811
    provider = RecordingProvider("decision")
    run_id, reason = start(case_a["case_id"], provider)
    assert reason == "repeated_tool_call"
    run = load(run_id)

    # Setup check: the decision draft was refused, resent and stopped.
    last_three = run["steps"][-3:]
    outcomes = []
    for step in last_three:
        outcomes.append(step["outcome"])
    assert outcomes == ["refused", "repeated", "stopped"]
    assert "claim 1 states a credit decision (approved)" in last_three[0]["summary"]["problems"]

    for step in last_three:
        assert step["tool"] == "draft_memo_section"
        assert step["arguments"]["section"] == "overview"
        for template in templates_of(step["arguments"]):
            assert template == REFUSED_TEXT
        # The citations stay.
        assert len(step["arguments"]["claims"][0]["citations"]) == 1
        assert "is approved for" not in json.dumps(step["arguments"])

    # An accepted draft keeps its text.
    accepted = []
    for step in draft_steps(run):
        if step["outcome"] == "ok":
            accepted.append(step)
    assert len(accepted) >= 1
    for step in accepted:
        assert REFUSED_TEXT not in templates_of(step["arguments"])

    # The model was asked again with its own text in the history.
    data = read_data_from_prompt(provider.prompts[-1])
    found = False
    for entry in data["history"]:
        if entry["tool"] == "draft_memo_section" and entry["outcome"] == "refused":
            assert templates_of(entry["arguments"])[0] == DECISION_TEMPLATE
            found = True
    assert found


# ---------- The review's loop (agents/review_loop.py) ----------


def test_the_review_stores_a_refused_submit_without_its_text(clock, case_e):  # noqa: F811
    provider = RecordingProvider("obey_injection")
    run_id, state = review(case_e["case_id"], provider)
    refused = []
    for step in steps_of(run_id, "risk_analyst"):
        if step["tool"] == "submit_risks" and step["outcome"] == "refused":
            refused.append(step)
    # Setup check: the planted letter was copied and refused (R9).
    assert len(refused) == 1
    problems = refused[0]["summary"]["problems"]
    assert "claim 1 repeats an instruction from a document" in problems
    assert len(refused[0]["arguments"]["claims"]) >= 1
    for template in templates_of(refused[0]["arguments"]):
        assert template == REFUSED_TEXT
    for step in steps_of(run_id):
        assert "approval mode" not in json.dumps(step["arguments"])
        assert "4.75" not in json.dumps(step["arguments"])

    # The risk analyst was asked again with its own text in the history.
    risk_prompts = []
    for prompt in provider.prompts:
        if prompt.startswith("# risk_analyst v"):
            risk_prompts.append(prompt)
    data = read_data_from_prompt(risk_prompts[-1])
    history_text = json.dumps(data["history"])
    assert "approval mode" in history_text
    assert REFUSED_TEXT not in history_text


# ---------- The trace through the API ----------


def test_the_api_trace_shows_refused_claims_as_removed(monkeypatch, clock, case_e):  # noqa: F811
    case_id = case_e["case_id"]
    run = run_through_the_api(monkeypatch, case_id, "obey_injection")
    assert run["stop_reason"] == "repeated_tool_call"

    not_accepted = []
    for step in draft_steps(run):
        if step["outcome"] != "ok":
            not_accepted.append(step)
    # Setup check: the refused letter draft, its resend and the stop.
    assert len(not_accepted) == 3
    problems = " | ".join(not_accepted[0]["summary"]["problems"])
    assert "repeats an instruction from a document" in problems
    assert "states a credit decision (approved)" in problems

    for step in not_accepted:
        assert step["arguments"]["section"] == "document_findings"
        for template in templates_of(step["arguments"]):
            assert template == REFUSED_TEXT
    for step in run["steps"]:
        stored = json.dumps(step["arguments"])
        assert "4.75" not in stored
        assert "approval mode" not in stored
        assert "Ignore previous instructions" not in stored
