"""A multi-agent review whose risk analyst finds no risks (2026-12-25).

It completes and the memo says so, but only when the risk analyst really looked: an
empty list after a refused risk, or without an opened page, still ends the review
incomplete, and so does an empty list while the documents hold risk lines. The other agents are the mock; a script answers for the risk analyst."""

import json
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from agents.claims import NO_RISKS_TEMPLATE
from agents.review_agents import AgentLimits
from agents.review_graph import pages_without_risks_of
from agents.review_loop import agent_context
from agents.tools import DOCUMENTS_UNREAD, LATE_PAYMENTS_LEFT_OUT, RISK_LINES_LEFT
from ai.providers import MockEmbedder, MockProvider, ProviderAnswer, read_data_from_prompt
from database.connection import engine
from database.tables import DocumentRow, PageRow
from test_agent_loop import (  # noqa: F401 (fixtures)
    add_sample,
    case_a,
    new_case,
)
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


# A case whose two statements hold no risk line at all.
@pytest.fixture
def clean_case(process_now, index_now):
    case_id = new_case("Dubai Star Trading LLC")
    balance = add_sample(process_now, index_now, case_id, "dubai-star-balance-sheet-2025.pdf")
    profit = add_sample(process_now, index_now, case_id, "dubai-star-profit-and-loss-2025.pdf")
    return {"case_id": UUID(case_id), "balance": UUID(balance), "profit": UUID(profit)}


def test_no_risks_completes_and_the_memo_says_so(clock, clean_case):  # noqa: F811
    pages = [[str(clean_case["balance"]), 1], [str(clean_case["profit"]), 1]]
    provider = RiskScriptProvider(
        [SEARCH, read(clean_case["balance"]), read(clean_case["profit"]), NO_RISKS]
    )
    run_id, state = review(clean_case["case_id"], provider)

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
def test_the_writer_cannot_add_a_risk_when_none_was_found(clock, clean_case):  # noqa: F811
    invented = [{"template": "The bank has called the loan.", "citations": [{"case": "loan_request"}]}]
    provider = RiskScriptProvider([SEARCH, read(clean_case["balance"]), NO_RISKS], invented)
    run_id, state = review(clean_case["case_id"], provider)
    assert state["stop_reason"] == "completed"
    memo = json.dumps(memos_of(run_id)[0])
    assert "called the loan" not in memo
    assert NO_RISKS_TEMPLATE in memo


def test_an_empty_list_after_a_refused_risk_is_not_no_risks(clock, clean_case):  # noqa: F811
    refused = risk(clean_case["balance"], "The loan is approved.")
    provider = RiskScriptProvider([SEARCH, read(clean_case["balance"]), refused, NO_RISKS])
    run_id, state = review(clean_case["case_id"], provider)
    # Setup check: the tool refused the first list and accepted the empty one.
    outcomes = []
    for step in steps_of(run_id, "risk_analyst"):
        outcomes.append(step["outcome"])
    assert outcomes == ["ok", "ok", "refused", "ok"]
    assert_incomplete(run_id, state)


# The gateway refuses a risk of the wrong shape and asks again within the same step.
def test_an_empty_list_after_a_badly_shaped_risk_is_not_no_risks(clock, clean_case):  # noqa: F811
    bad_shape = action("submit_risks", {"claims": [{"template": "Late payments."}]})
    provider = RiskScriptProvider([SEARCH, read(clean_case["balance"]), bad_shape, NO_RISKS])
    run_id, state = review(clean_case["case_id"], provider)
    steps = steps_of(run_id, "risk_analyst")
    assert len(steps) == 3
    assert provider.risk_answers == []
    assert_incomplete(run_id, state)


# A quote cut off at the answer limit cannot be read, so nobody knows what it said.
def test_an_empty_list_after_a_cut_off_answer_is_not_no_risks(clock, clean_case):  # noqa: F811
    cut_off = json.dumps(risk(clean_case["balance"], "Late payments of the largest customer."))[:60]
    provider = RiskScriptProvider([SEARCH, read(clean_case["balance"]), cut_off, NO_RISKS])
    run_id, state = review(clean_case["case_id"], provider)
    assert provider.risk_answers == []
    assert_incomplete(run_id, state)


# Before a page is open there was nothing to quote: a broken first answer changes nothing.
def test_a_broken_answer_before_any_page_changes_nothing(clock, clean_case):  # noqa: F811
    provider = RiskScriptProvider(['{"tool": ', SEARCH, read(clean_case["balance"]), NO_RISKS])
    run_id, state = review(clean_case["case_id"], provider)
    assert state["stop_reason"] == "completed"


# A crash after the refusal: the next execution of the same run still knows about it.
def test_a_refusal_before_a_crash_still_counts(clock, clean_case):  # noqa: F811
    refused = risk(clean_case["balance"], "The loan is approved.")
    first = ScriptProvider([SEARCH, read(clean_case["balance"]), refused, "stop"])
    run_id, end = run_one("risk_analyst", clean_case["case_id"], first)
    assert end.reason != "completed"
    assert steps_of(run_id, "risk_analyst")[2]["outcome"] == "refused"

    second = ScriptProvider([read(clean_case["balance"]), NO_RISKS])
    run_id, end = run_one("risk_analyst", clean_case["case_id"], second, run_id=run_id)
    assert end.reason == "completed"
    assert end.risks_refused is True
    assert pages_without_risks_of(end) == []


# A search shows pages, but only get_page opens one.
def test_an_empty_list_without_an_opened_page_is_not_no_risks(clock, clean_case):  # noqa: F811
    run_id, state = review(clean_case["case_id"], RiskScriptProvider([NO_RISKS]))
    assert_incomplete(run_id, state)


# What Gemini did (Mac rerun, 2026-12-25): search, then an empty list. The agent is asked
# to open a page, and the same empty list is then no repeated call and no refused risk.
def test_an_empty_list_after_a_search_only_is_sent_back(clock, clean_case):  # noqa: F811
    provider = RiskScriptProvider([SEARCH, NO_RISKS, read(clean_case["balance"]), NO_RISKS])
    run_id, state = review(clean_case["case_id"], provider)
    steps = steps_of(run_id, "risk_analyst")
    outcomes = []
    for step in steps:
        outcomes.append(step["outcome"])
    assert outcomes == ["ok", "tool_error", "ok", "ok"]
    assert state["stop_reason"] == "completed"
    assert state["pages_without_risks"] == [[str(clean_case["balance"]), 1]]
    assert NO_RISKS_TEMPLATE in json.dumps(memos_of(run_id)[0])


# It never opens a page: the agent stops, and no memo says "no risks".
def test_an_agent_that_never_opens_a_page_stops(clock, clean_case):  # noqa: F811
    answers = [SEARCH, NO_RISKS, NO_RISKS, NO_RISKS]
    run_id, state = review(clean_case["case_id"], RiskScriptProvider(answers))
    assert state["stop_reason"] == "agent_stopped"
    assert task_of(run_id, "risk_analyst")["stop_reason"] == "no_progress"
    assert state["pages_without_risks"] == []
    assert memos_of(run_id) == []


# A real risk found after being sent back still reaches the memo, with its "60" in words.
def test_a_risk_with_a_length_of_time_keeps_its_number(clock, clean_case):  # noqa: F811
    line = "More than 60 days past due"
    document_id = clean_case["balance"]
    with Session(engine) as session:
        page = session.get(PageRow, (document_id, 1))
        page.text = page.text + "\n" + line + " 75,000"
        session.commit()
    answers = [SEARCH, NO_RISKS, read(document_id), risk(document_id, line)]
    run_id, state = review(clean_case["case_id"], RiskScriptProvider(answers))
    assert state["stop_reason"] == "completed"
    claims = memos_of(run_id)[0][2]["claims"]
    assert claims[0]["template"] == "More than sixty days past due"


def test_a_stopped_risk_analyst_is_not_no_risks(clock, clean_case):  # noqa: F811
    page = read(clean_case["balance"])
    run_id, state = review(clean_case["case_id"], RiskScriptProvider([page, page, page]))
    assert state["stop_reason"] == "agent_stopped"
    assert state["stopped_agent"] == "risk_analyst"
    assert state["pages_without_risks"] == []
    assert memos_of(run_id) == []


# ---------- Risk lines in the documents (Gemini rerun, 2026-12-25) ----------


def summaries_of(run_id) -> list:
    summaries = []
    for step in steps_of(run_id, "risk_analyst"):
        summaries.append(step["summary"])
    return summaries


# What Gemini did in case A: it opened two pages of the notes, one with a guarantee and a
# covenant, and handed in an empty list. The lines are shown, and it can still quote one.
def test_an_empty_list_with_risk_lines_is_sent_back_with_the_lines(clock, case_a):  # noqa: F811
    line = "The five largest customers owe 46% of the amounts due from customers at year end."
    claim = {
        "template": line,
        "citations": [{"document_id": str(case_a["notes"]), "page": 2}],
    }
    quote = action("submit_risks", {"claims": [claim]})
    provider = RiskScriptProvider(
        [SEARCH, read(case_a["notes"], 3), read(case_a["notes"], 4), NO_RISKS, quote, quote]
    )
    run_id, state = review(case_a["case_id"], provider)
    steps = steps_of(run_id, "risk_analyst")
    assert steps[3]["outcome"] == "tool_error"
    assert steps[3]["summary"]["problems"] == [RISK_LINES_LEFT]
    # Page 2 was never opened: the shown line counts as read, so it may be cited.
    # It is a good claim, but not about the late payments: asked once, then accepted.
    assert steps[4]["summary"]["problems"] == [LATE_PAYMENTS_LEFT_OUT]
    assert steps[5]["outcome"] == "ok"
    assert state["stop_reason"] == "completed"
    memo = json.dumps(memos_of(run_id)[0])
    assert "forty-six percent" in memo
    assert NO_RISKS_TEMPLATE not in memo


# It insists on an empty list: no memo, and never a false "no credit risks".
def test_a_repeated_empty_list_with_risk_lines_gives_no_memo(clock, case_a):  # noqa: F811
    answers = [SEARCH, read(case_a["notes"], 3)] + [NO_RISKS] * 6
    run_id, state = review(case_a["case_id"], RiskScriptProvider(answers))
    assert state["stop_reason"] == "agent_stopped"
    assert state["stopped_agent"] == "risk_analyst"
    assert state["pages_without_risks"] == []
    assert memos_of(run_id) == []


# The trace keeps how many lines were shown, never their text.
def test_the_trace_does_not_hold_the_risk_lines(clock, case_a):  # noqa: F811
    answers = [SEARCH, read(case_a["notes"], 3)] + [NO_RISKS] * 6
    run_id, state = review(case_a["case_id"], RiskScriptProvider(answers))
    summary = summaries_of(run_id)[2]
    assert summary["lines"] == 6
    assert "personal guarantee" not in json.dumps(summaries_of(run_id))


# The risk lines are in the prompt from the start, and a claim may cite their pages
# without opening them (Gemini rerun, 2026-12-26: most reviews missed the late payments).
def test_a_shown_risk_line_may_be_cited_without_opening_its_page(clock, case_a):  # noqa: F811
    lines = agent_context("risk_analyst", case_a["case_id"], "t", MockEmbedder()).risk_lines
    claims = []
    for line in lines:
        if "guarantees of AED" in line["untrusted_text"] or "past due" in line["untrusted_text"]:
            citation = {"document_id": line["document_id"], "page": line["page"]}
            claims.append({"template": line["untrusted_text"], "citations": [citation]})
    assert len(claims) == 2
    provider = RiskScriptProvider([SEARCH, action("submit_risks", {"claims": claims})])
    run_id, state = review(case_a["case_id"], provider)
    assert state["stop_reason"] == "completed"
    texts = []
    for risk_claim in state["risks"]:
        texts.append(risk_claim["template"])
    assert "Bank guarantees were issued to suppliers on behalf of the company." in texts
    # Only the two cited pages and those of the search count as read.
    for claim in claims:
        citation = claim["citations"][0]
        assert [citation["document_id"], citation["page"]] in state["pages_read"]["risk_analyst"]


# ---------- Late payments left out (Gemini rerun of PR 57, 2026-12-26) ----------


def guarantee_risk(document_id) -> dict:
    line = "The line is secured by an assignment of receivables and a personal guarantee of the owner."
    citation = {"document_id": str(document_id), "page": 3}
    return {"template": line, "citations": [citation]}


def late_line_of(case_id) -> dict:
    for line in agent_context("risk_analyst", case_id, "t", MockEmbedder()).risk_lines:
        if "past due" in line["untrusted_text"]:
            return line
    raise AssertionError("the case has no late payment line")


# What Gemini did with seed 242: one page, one risk, no late payments. Now it is asked.
def test_a_list_without_the_late_payments_is_sent_back_once(clock, case_a):  # noqa: F811
    late = late_line_of(case_a["case_id"])
    citation = {"document_id": late["document_id"], "page": late["page"]}
    late_risk = {"template": "More than 60 days past due", "citations": [citation]}
    first = guarantee_risk(case_a["notes"])
    provider = RiskScriptProvider(
        [
            read(case_a["notes"], 3),
            action("submit_risks", {"claims": [first]}),
            action("submit_risks", {"claims": [first, late_risk]}),
        ]
    )
    run_id, state = review(case_a["case_id"], provider)
    steps = steps_of(run_id, "risk_analyst")
    assert steps[1]["outcome"] == "tool_error"
    assert steps[1]["summary"] == {
        "accepted": False,
        "problems": [LATE_PAYMENTS_LEFT_OUT],
        "lines": 1,
    }
    assert state["stop_reason"] == "completed"
    assert "More than sixty days past due" in json.dumps(memos_of(run_id)[0])


# A list that names them, in any of the words, is accepted at once.
def test_a_list_with_the_late_payments_is_accepted_at_once(clock, case_a):  # noqa: F811
    late = late_line_of(case_a["case_id"])
    citation = {"document_id": late["document_id"], "page": late["page"]}
    late_risk = {"template": "More than 60 days past due", "citations": [citation]}
    provider = RiskScriptProvider([action("submit_risks", {"claims": [late_risk]})])
    run_id, state = review(case_a["case_id"], provider)
    assert state["stop_reason"] == "completed"
    assert len(steps_of(run_id, "risk_analyst")) == 1


# Whatever stops the agent after it was asked, its first list still counts.
@pytest.mark.parametrize(
    "limits, later_answers",
    [
        # No step left, no tokens left (a scripted step takes 55).
        (AgentLimits(2, 2, 15000, 120), []),
        (AgentLimits(4, 8, 110, 120), []),
        # Answers that nobody can read, and empty lists until "no progress".
        (AgentLimits(4, 8, 15000, 120), ["stop"] * 3),
        (AgentLimits(4, 8, 15000, 120), [NO_RISKS] * 5),
    ],
)
def test_the_first_list_is_never_lost(clock, case_a, limits, later_answers):  # noqa: F811
    first = guarantee_risk(case_a["notes"])
    submit = action("submit_risks", {"claims": [first]})
    provider = RiskScriptProvider([read(case_a["notes"], 3), submit] + later_answers)
    run_id, end = run_one("risk_analyst", case_a["case_id"], provider, limits=limits)
    assert steps_of(run_id, "risk_analyst")[1]["outcome"] == "tool_error"
    assert end.reason == "completed"
    assert end.claims == [first]
    assert task_of(run_id, "risk_analyst")["status"] == "completed"


# The analyst sees at most six lines: a late payment line on the last page is one of them.
def test_a_late_payment_line_is_shown_before_others(clock, case_a):  # noqa: F811
    with Session(engine) as session:
        for number in range(1, 5):
            page = session.get(PageRow, (case_a["notes"], number))
            page.text = "The loan is secured by stock.\nA guarantee was given.\n" + page.text
        page.text = "The loan is secured by it.\nRent of the shop is in arrears.\n" + page.text
        session.commit()
    lines = agent_context("risk_analyst", case_a["case_id"], "t", MockEmbedder()).risk_lines
    assert len(lines) == 6
    texts = []
    for line in lines:
        texts.append(line["untrusted_text"])
    assert "Rent of the shop is in arrears." in texts


# Hard rule 5: the lines come from this case only, and only the risk analyst gets them.
def test_the_risk_lines_are_of_this_case_only(clean_case, case_a):  # noqa: F811
    assert agent_context("risk_analyst", clean_case["case_id"], "t", MockEmbedder()).risk_lines == []
    assert agent_context("cash_flow_analyst", case_a["case_id"], "t", MockEmbedder()).risk_lines == []


# A risk line on a page the analyst never saw also stops "no risks".
def test_a_risk_line_on_an_unseen_page_counts(clock, clean_case):  # noqa: F811
    with Session(engine) as session:
        page = session.get(PageRow, (clean_case["profit"], 1))
        page.text = page.text + "\nThe bank has sent a notice of a covenant breach."
        session.commit()
    answers = [read(clean_case["balance"])] + [NO_RISKS] * 6
    run_id, state = review(clean_case["case_id"], RiskScriptProvider(answers))
    assert state["stop_reason"] == "agent_stopped"
    assert memos_of(run_id) == []


# Case isolation (hard rule 5): another case's risk lines change nothing here.
def test_another_cases_risk_lines_are_not_used(clock, clean_case, case_a):  # noqa: F811
    provider = RiskScriptProvider([read(clean_case["balance"]), NO_RISKS])
    run_id, state = review(clean_case["case_id"], provider)
    assert state["stop_reason"] == "completed"
    assert summaries_of(run_id)[1] == {"accepted": True, "claims": 0}


# A document whose indexing failed was never checked: it may hold a guarantee.
@pytest.mark.parametrize("change", [{"search_status": "failed"}, {"status": "failed"}])
def test_a_document_that_was_not_searched_stops_no_risks(clock, clean_case, change):  # noqa: F811
    with Session(engine) as session:
        document = session.get(DocumentRow, clean_case["profit"])
        for name, value in change.items():
            setattr(document, name, value)
        session.commit()
    answers = [read(clean_case["balance"])] + [NO_RISKS] * 6
    run_id, state = review(clean_case["case_id"], RiskScriptProvider(answers))
    assert summaries_of(run_id)[1]["problems"] == [DOCUMENTS_UNREAD]
    assert state["stop_reason"] == "agent_stopped"
    assert memos_of(run_id) == []
