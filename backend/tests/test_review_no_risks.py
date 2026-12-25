"""A multi-agent review whose risk analyst finds no risks (2026-12-25).

It completes and the memo says so, but only when the risk analyst really looked: an
empty list after a refused risk, or without an opened page, still ends the review
incomplete. The other agents are the mock; a script answers for the risk analyst."""

import json

from sqlalchemy.orm import Session

from agents.claims import NO_RISKS_TEMPLATE
from agents.review_graph import pages_without_risks_of
from ai.providers import MockProvider, ProviderAnswer, read_data_from_prompt
from database.connection import engine
from database.tables import PageRow
from test_agent_loop import case_a  # noqa: F401 (fixtures)
from test_review_graph import memos_of, review
from test_review_loop import (  # noqa: F401 (fixtures)
    ScriptProvider,
    action,
    clock,
    run_one,
    run_row,
    steps_of,
    task_of,
)

SEARCH = action("search_documents", {"query": "bank facilities"})
NO_RISKS = action("submit_risks", {"claims": []})


class RiskScriptProvider(MockProvider):
    """The mock, but the risk analyst gives these answers in order. The writer's prompts
    are kept, and writer_extra is added to each of its drafts."""

    def __init__(self, risk_answers: list, writer_extra: list | None = None):
        super().__init__("normal")
        self.risk_answers = list(risk_answers)
        self.writer_extra = writer_extra
        self.writer_data = []

    def complete(
        self, prompt, schema, timeout, attempt=1, answer_tokens=300, context_tokens=None
    ):
        if prompt.startswith("# risk_analyst v"):
            answer = self.risk_answers.pop(0)
            text = answer
            if not isinstance(answer, str):
                text = json.dumps(answer)
            return ProviderAnswer(text=text, tokens_in=50, tokens_out=5, model="mock")
        real = super().complete(prompt, schema, timeout, attempt, answer_tokens, context_tokens)
        if prompt.startswith("# memo_writer v"):
            self.writer_data.append(read_data_from_prompt(prompt))
            if self.writer_extra is not None:
                draft = json.loads(real.text)
                draft["sections"][2]["claims"] = self.writer_extra
                real.text = json.dumps(draft)
        return real


def read(document_id, page: int = 1) -> dict:
    return action("get_page", {"document_id": str(document_id), "page": page})


def risk(document_id, template: str) -> dict:
    claim = {"template": template, "citations": [{"document_id": str(document_id), "page": 1}]}
    return action("submit_risks", {"claims": [claim]})


def assert_incomplete(run_id, state):
    assert state["stop_reason"] == "finished_incomplete"
    assert state["pages_without_risks"] == []
    assert run_row(run_id)["status"] == "stopped"
    assert memos_of(run_id) == []
    assert steps_of(run_id, "writer") == []


def test_no_risks_completes_and_the_memo_says_so(clock, case_a):  # noqa: F811
    pages = [[str(case_a["trading"]), 1], [str(case_a["notes"]), 1]]
    provider = RiskScriptProvider(
        [SEARCH, read(case_a["trading"]), read(case_a["notes"]), NO_RISKS]
    )
    run_id, state = review(case_a["case_id"], provider)

    assert state["stop_reason"] == "completed"
    assert task_of(run_id, "risk_analyst")["status"] == "completed"
    # The claim cites exactly the opened pages, not every page of the search results.
    assert state["pages_without_risks"] == pages
    citations = []
    for document_id, page in pages:
        citations.append({"document_id": document_id, "page": page})
    sections = memos_of(run_id)[0]
    assert sections[2] == {
        "section": "document_findings",
        "claims": [{"template": NO_RISKS_TEMPLATE, "citations": citations}],
    }
    # The writer is asked only for the other two sections.
    assert provider.writer_data[0]["sections_needed"] == ["overview", "ratios"]


# What the writer itself puts in "From the documents" is dropped.
def test_the_writer_cannot_add_a_risk_when_none_was_found(clock, case_a):  # noqa: F811
    invented = [{"template": "The bank has called the loan.", "citations": [{"case": "loan_request"}]}]
    provider = RiskScriptProvider([SEARCH, read(case_a["trading"]), NO_RISKS], invented)
    run_id, state = review(case_a["case_id"], provider)
    assert state["stop_reason"] == "completed"
    memo = json.dumps(memos_of(run_id)[0])
    assert "called the loan" not in memo
    assert NO_RISKS_TEMPLATE in memo


def test_an_empty_list_after_a_refused_risk_is_not_no_risks(clock, case_a):  # noqa: F811
    refused = risk(case_a["trading"], "The loan is approved.")
    provider = RiskScriptProvider([SEARCH, read(case_a["trading"]), refused, NO_RISKS])
    run_id, state = review(case_a["case_id"], provider)
    # Setup check: the tool refused the first list and accepted the empty one.
    outcomes = []
    for step in steps_of(run_id, "risk_analyst"):
        outcomes.append(step["outcome"])
    assert outcomes == ["ok", "ok", "refused", "ok"]
    assert_incomplete(run_id, state)


# The gateway refuses a risk of the wrong shape and asks again within the same step.
def test_an_empty_list_after_a_badly_shaped_risk_is_not_no_risks(clock, case_a):  # noqa: F811
    bad_shape = action("submit_risks", {"claims": [{"template": "Late payments."}]})
    provider = RiskScriptProvider([SEARCH, read(case_a["trading"]), bad_shape, NO_RISKS])
    run_id, state = review(case_a["case_id"], provider)
    steps = steps_of(run_id, "risk_analyst")
    assert len(steps) == 3
    assert provider.risk_answers == []
    assert_incomplete(run_id, state)


# A quote cut off at the answer limit cannot be read, so nobody knows what it said.
def test_an_empty_list_after_a_cut_off_answer_is_not_no_risks(clock, case_a):  # noqa: F811
    cut_off = json.dumps(risk(case_a["trading"], "Late payments of the largest customer."))[:60]
    provider = RiskScriptProvider([SEARCH, read(case_a["trading"]), cut_off, NO_RISKS])
    run_id, state = review(case_a["case_id"], provider)
    assert provider.risk_answers == []
    assert_incomplete(run_id, state)


# Before a page is open there was nothing to quote: a broken first answer changes nothing.
def test_a_broken_answer_before_any_page_changes_nothing(clock, case_a):  # noqa: F811
    provider = RiskScriptProvider(['{"tool": ', SEARCH, read(case_a["trading"]), NO_RISKS])
    run_id, state = review(case_a["case_id"], provider)
    assert state["stop_reason"] == "completed"


# A crash after the refusal: the next execution of the same run still knows about it.
def test_a_refusal_before_a_crash_still_counts(clock, case_a):  # noqa: F811
    refused = risk(case_a["trading"], "The loan is approved.")
    first = ScriptProvider([SEARCH, read(case_a["trading"]), refused, "stop"])
    run_id, end = run_one("risk_analyst", case_a["case_id"], first)
    assert end.reason != "completed"
    assert steps_of(run_id, "risk_analyst")[2]["outcome"] == "refused"

    second = ScriptProvider([read(case_a["trading"]), NO_RISKS])
    run_id, end = run_one("risk_analyst", case_a["case_id"], second, run_id=run_id)
    assert end.reason == "completed"
    assert end.risks_refused is True
    assert pages_without_risks_of(end) == []


# A search shows pages, but only get_page opens one.
def test_an_empty_list_without_an_opened_page_is_not_no_risks(clock, case_a):  # noqa: F811
    run_id, state = review(case_a["case_id"], RiskScriptProvider([NO_RISKS]))
    assert_incomplete(run_id, state)


# What Gemini did (Mac rerun, 2026-12-25): search, then an empty list. The agent is asked
# to open a page, and the same empty list is then no repeated call and no refused risk.
def test_an_empty_list_after_a_search_only_is_sent_back(clock, case_a):  # noqa: F811
    provider = RiskScriptProvider([SEARCH, NO_RISKS, read(case_a["trading"]), NO_RISKS])
    run_id, state = review(case_a["case_id"], provider)
    steps = steps_of(run_id, "risk_analyst")
    outcomes = []
    for step in steps:
        outcomes.append(step["outcome"])
    assert outcomes == ["ok", "tool_error", "ok", "ok"]
    assert state["stop_reason"] == "completed"
    assert state["pages_without_risks"] == [[str(case_a["trading"]), 1]]
    assert NO_RISKS_TEMPLATE in json.dumps(memos_of(run_id)[0])


# It never opens a page: the agent stops, and no memo says "no risks".
def test_an_agent_that_never_opens_a_page_stops(clock, case_a):  # noqa: F811
    answers = [SEARCH, NO_RISKS, NO_RISKS, NO_RISKS]
    run_id, state = review(case_a["case_id"], RiskScriptProvider(answers))
    assert state["stop_reason"] == "agent_stopped"
    assert task_of(run_id, "risk_analyst")["stop_reason"] == "no_progress"
    assert state["pages_without_risks"] == []
    assert memos_of(run_id) == []


# A real risk found after being sent back still reaches the memo, with its "60" in words.
def test_a_risk_with_a_length_of_time_keeps_its_number(clock, case_a):  # noqa: F811
    line = "More than 60 days past due"
    document_id = case_a["trading"]
    with Session(engine) as session:
        page = session.get(PageRow, (document_id, 1))
        page.text = page.text + "\n" + line + " 75,000"
        session.commit()
    answers = [SEARCH, NO_RISKS, read(document_id), risk(document_id, line)]
    run_id, state = review(case_a["case_id"], RiskScriptProvider(answers))
    assert state["stop_reason"] == "completed"
    claims = memos_of(run_id)[0][2]["claims"]
    assert claims[0]["template"] == "More than sixty days past due"


def test_a_stopped_risk_analyst_is_not_no_risks(clock, case_a):  # noqa: F811
    page = read(case_a["trading"])
    run_id, state = review(case_a["case_id"], RiskScriptProvider([page, page, page]))
    assert state["stop_reason"] == "agent_stopped"
    assert state["stopped_agent"] == "risk_analyst"
    assert state["pages_without_risks"] == []
    assert memos_of(run_id) == []
