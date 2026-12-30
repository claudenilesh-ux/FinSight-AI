"""Figures an analyst enters by hand (spec 17)."""

import json
import threading
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import routes.cases
from ai.cache import cache_client
from agents.claims import check_section
from analysis_cache import key_of
from calculations.corrections import entered_period
from database.connection import engine
from database.tables import FigureCorrectionRow
from main import app
from pdf.figures import FIGURES
from pdf.periods import POINT_IN_TIME_FIGURES, start_of_period
from test_audit import events_of
from test_claims import TRADING, claim, make_facts, page_cite
from test_documents import make_pdf, new_case, upload_ready
from test_memo_api import (  # noqa: F401 (fixture)
    FINDING_TEMPLATE,
    approval,
    edit_body,
    get_memo,
    memo_case,
    memo_url,
)
from validations.results import FigureCorrection

client = TestClient(app)

# Two loans in one section: FinSight never adds them up, so the short-term debt is unclear.
TWO_LOANS = (
    "Dubai Star Trading LLC\nStatement of financial position\nAs at 31 December 2025\nAED\n"
    "Short-term loan 100\nBank overdraft 50\nLong-term loan 200\nTotal equity 500"
)
CASH_FLOW = (
    "Dubai Star Trading LLC\nStatement of cash flows\nYear ended 31 December 2025\nAED\n"
    "Net cash from operating activities 900\nInterest paid 100"
)
REASON = "Loan 100 + overdraft 50, page 1"
WARNING = (
    "Entered by the analyst, not read from the documents: short term debt. "
    "Check the reasons under Figures used."
)


def body(amount: str = "150", **changes) -> dict:
    entered = {
        "amount": amount,
        "currency": "AED",
        "period_end": "2025-12-31",
        "reason": REASON,
    }
    entered.update(changes)
    return entered


def url(case_id, name: str = "short_term_debt") -> str:
    return f"/cases/{case_id}/corrections/{name}"


def save(case_id, name: str = "short_term_debt", amount: str = "150", **changes) -> dict:
    response = client.put(url(case_id, name), json=body(amount, **changes))
    assert response.status_code == 200, response.text
    return response.json()


def analysis_of(case_id) -> dict:
    response = client.get(f"/cases/{case_id}/analysis")
    assert response.status_code == 200, response.text
    return response.json()


def figure_of(analysis: dict, name: str = "short_term_debt") -> dict:
    for figure in analysis["figures"]:
        if figure["name"] == name:
            return figure
    raise AssertionError(name)


def ratio_of(analysis: dict, name: str = "debt_to_equity") -> dict:
    for ratio in analysis["ratios"]:
        if ratio["name"] == name:
            return ratio
    raise AssertionError(name)


def rows_of(case_id) -> list[FigureCorrectionRow]:
    with Session(engine) as session:
        query = (
            select(FigureCorrectionRow)
            .where(FigureCorrectionRow.case_id == UUID(case_id))
            .order_by(FigureCorrectionRow.created_at)
        )
        return list(session.scalars(query))


@pytest.fixture
def debt_case(process_now):
    case_id = new_case()
    upload_ready(process_now, case_id, make_pdf(TWO_LOANS))
    return case_id


# ---------- Saving (R1, R2) ----------


def test_a_save_gives_back_what_was_entered():
    case_id = new_case()
    saved = save(case_id, reason=f"  {REASON}  ")
    created_at = saved.pop("created_at")
    assert created_at is not None
    assert saved == {
        "figure_name": "short_term_debt",
        "amount": "150.00",
        "currency": "AED",
        "period_end": "2025-12-31",
        "reason": REASON,
    }


@pytest.mark.parametrize("name", FIGURES)
def test_every_figure_of_the_reader_can_be_entered(name):
    case_id = new_case()
    save(case_id, name)
    figure = figure_of(analysis_of(case_id), name)
    assert figure["status"] == "found"
    assert figure["amount"] == "150.00"


@pytest.mark.parametrize("name", ["new_loan_payments", "ebitda", "Revenue"])
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_another_name_is_not_found(name, method):
    entered = None
    if method == "PUT":
        entered = body()
    response = client.request(method, url(new_case(), name), json=entered)
    assert response.status_code == 404
    assert response.json() == {"detail": "Figure not found"}


def test_an_unknown_case_is_not_found():
    for response in (client.put(url(uuid4()), json=body()), client.delete(url(uuid4()))):
        assert response.status_code == 404
        assert response.json() == {"detail": "Case not found"}


@pytest.mark.parametrize(
    "changes",
    [
        {"amount": "-1"},
        {"amount": "1.234"},
        {"amount": "12345678901234567"},
        {"amount": "NaN"},
        {"amount": "Infinity"},
        {"amount": ""},
        {"amount": None},
        {"currency": "SAR"},
        {"period_end": "1999-12-31"},
        {"period_end": "2100-01-01"},
        {"period_end": "2025-02-30"},
        {"reason": "  ab  "},
        {"reason": "x" * 501},
        {"period_end": 1767139200},
        {"period_end": "1767139200"},
        {"period_end": "2025-12-31T00:00:00"},
        {"reason": "\u200b\u200b\u200b"},
        {"reason": "ab\u200b"},
        {"reason": "a \x00 b"},
        {"reason": "a \ud800 b"},
        {"figure_name": "revenue"},
    ],
)
def test_wrong_input_is_refused_and_nothing_is_saved(changes):
    case_id = new_case()
    # json.dumps writes the lone surrogate as an escape, as a browser would.
    response = client.put(
        url(case_id),
        content=json.dumps(body() | changes),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert rows_of(case_id) == []
    assert [event["action"] for event in events_of(case_id)] == ["case_created"]


@pytest.mark.parametrize("name", FIGURES)
def test_only_three_figures_may_be_below_zero(name):
    response = client.put(url(new_case(), name), json=body("-5"))
    if name in ("net_profit", "total_equity", "operating_cash_flow"):
        assert response.status_code == 200
    else:
        assert response.status_code == 422
        assert "minus sign" in response.json()["detail"]


# ---------- The results (R3, R4, R5) ----------


def test_the_correction_replaces_an_unclear_figure(debt_case):
    before = analysis_of(debt_case)
    assert figure_of(before)["status"] == "unclear"
    assert ratio_of(before)["value"] is None
    assert ratio_of(before)["entered_figures"] == []
    assert figure_of(before)["correction"] is None

    save(debt_case)
    after = analysis_of(debt_case)
    figure = figure_of(after)
    correction = figure.pop("correction")
    assert figure == {
        "name": "short_term_debt",
        "status": "found",
        "amount": "150.00",
        "currency": "AED",
        "year": 2025,
        "period": {
            "measurement": "point_in_time",
            "frequency": None,
            "financial_year": 2025,
            "start": None,
            "end": "2025-12-31",
        },
        "document_id": None,
        "filename": None,
        "page_number": None,
        "problem": None,
    }
    assert correction["reason"] == REASON
    assert correction["read"] == figure_of(before)
    # (150 + 200) / 500
    assert ratio_of(after)["value"] == "0.70"
    assert ratio_of(after)["entered_figures"] == ["short_term_debt"]
    assert ratio_of(after, "current_ratio")["entered_figures"] == []
    assert after["warnings"] == [WARNING]


def test_the_cash_cover_works_with_three_entered_figures(process_now):
    case_id = new_case()
    upload_ready(process_now, case_id, make_pdf(CASH_FLOW))
    save(case_id, "maintenance_spending", "200")
    save(case_id, "principal_due", "300")
    save(case_id, "interest_due", "100")
    analysis = analysis_of(case_id)
    # (900 + 100 - 200) / (300 + 100)
    assert ratio_of(analysis, "debt_service_coverage")["value"] == "2.00"
    assert ratio_of(analysis, "debt_service_coverage_with_new_loan")["value"] is not None
    period = figure_of(analysis, "principal_due")["period"]
    assert period["frequency"] == "annual"
    assert (period["start"], period["end"]) == ("2025-01-01", "2025-12-31")
    # The chart uses the same figures.
    charts = {chart["name"]: chart for chart in analysis["charts"]}
    assert charts["cash_and_loan_payments"]["problem"] is None


@pytest.mark.parametrize(
    "changes, words",
    [
        ({"period_end": "2024-12-31"}, "different years"),
        ({"period_end": "2025-06-30"}, "different periods"),
        ({"currency": "USD"}, "different currencies"),
    ],
)
def test_a_correction_that_does_not_fit_gives_no_ratio(debt_case, changes, words):
    save(debt_case, **changes)
    ratio = ratio_of(analysis_of(debt_case))
    assert ratio["value"] is None
    assert words in ratio["problem"]
    assert ratio["entered_figures"] == ["short_term_debt"]


def test_two_entered_figures_of_different_dates_are_not_combined():
    # No document at all: both figures were entered, and the period check still counts.
    case_id = new_case()
    save(case_id, "total_current_assets")
    save(case_id, "total_current_liabilities", period_end="2025-06-30")
    ratio = ratio_of(analysis_of(case_id), "current_ratio")
    assert ratio["value"] is None
    assert "different periods" in ratio["problem"]


def test_a_part_above_its_total_is_inconsistent():
    case_id = new_case()
    save(case_id, "trade_receivables", "100")
    save(case_id, "receivables_over_60_days_late", "150")
    ratio = ratio_of(analysis_of(case_id), "overdue_share")
    assert ratio["value"] is None
    assert "inconsistent" in ratio["problem"]


def test_a_found_figure_can_be_corrected(debt_case):
    save(debt_case, "total_equity", "1000")
    figure = figure_of(analysis_of(debt_case), "total_equity")
    assert figure["amount"] == "1000.00"
    assert figure["correction"]["read"]["amount"] == "500"
    assert figure["correction"]["read"]["page_number"] == 1


def test_a_later_document_does_not_replace_the_correction(debt_case, process_now):
    save(debt_case)
    clear = TWO_LOANS.replace("Bank overdraft 50\n", "").replace("loan 100", "loan 170")
    first = client.get(f"/cases/{debt_case}/documents").json()[0]["id"]
    client.delete(f"/cases/{debt_case}/documents/{first}")
    upload_ready(process_now, debt_case, make_pdf(clear), "clear.pdf")
    figure = figure_of(analysis_of(debt_case))
    assert figure["amount"] == "150.00"
    assert figure["correction"]["read"]["amount"] == "170"


# ---------- Dates (edge cases) ----------


def test_balance_sheet_figures_have_a_day_and_the_others_a_year():
    for name in FIGURES:
        period = entered_period(name, date(2025, 3, 31))
        if name in POINT_IN_TIME_FIGURES:
            assert (period.measurement, period.start) == ("point_in_time", None)
        else:
            assert (period.frequency, period.start) == ("annual", date(2024, 4, 1))


@pytest.mark.parametrize(
    "end, months, start",
    [
        (date(2024, 2, 28), 12, date(2023, 3, 1)),
        (date(2025, 8, 30), 6, date(2025, 3, 1)),
        (date(2025, 5, 30), 3, date(2025, 3, 1)),
        (date(2024, 2, 29), 12, date(2023, 3, 1)),
        (date(2025, 12, 31), 12, date(2025, 1, 1)),
    ],
)
def test_the_start_of_a_period_is_always_a_real_day(end, months, start):
    assert start_of_period(end, months) == start


# ---------- Taking it back, and what is kept (R7, R8, R9) ----------


def test_an_undo_reads_the_documents_again(debt_case):
    before = analysis_of(debt_case)
    save(debt_case)
    assert client.delete(url(debt_case)).status_code == 204
    assert analysis_of(debt_case) == before
    response = client.delete(url(debt_case))
    assert response.status_code == 404
    assert response.json() == {"detail": "Correction not found"}


def test_an_undo_takes_no_body(debt_case):
    save(debt_case)
    assert client.request("DELETE", url(debt_case), json={"a": 1}).status_code == 422
    assert rows_of(debt_case)[0].removed_at is None


def test_nothing_is_lost_and_the_history_has_every_step():
    case_id = new_case()
    save(case_id, amount="1000", reason="First try")
    save(case_id, amount="150")
    client.delete(url(case_id))
    rows = rows_of(case_id)
    assert [(row.amount, row.reason) for row in rows] == [
        (Decimal("1000.00"), "First try"),
        (Decimal("150.00"), REASON),
    ]
    assert all(row.removed_at is not None for row in rows)

    events = [(event["action"], event["detail"]) for event in events_of(case_id)]
    assert events == [
        ("correction_removed", "short_term_debt"),
        ("figure_corrected", "short_term_debt: AED 150.00"),
        ("figure_corrected", "short_term_debt: AED 1,000.00"),
        ("case_created", None),
    ]


def test_two_saves_at_once_leave_one_correction():
    case_id = new_case()
    statuses = []

    def one_save(amount: str) -> None:
        statuses.append(client.put(url(case_id), json=body(amount)).status_code)

    threads = [threading.Thread(target=one_save, args=(str(n),)) for n in range(1, 7)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == [200] * 6
    active = [row for row in rows_of(case_id) if row.removed_at is None]
    assert len(active) == 1


# ---------- The saved analysis and other cases (R10, R11) ----------


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setenv("ANALYSIS_CACHE", "on")


def test_the_saved_analysis_follows_a_save_and_an_undo(cache_on, debt_case):
    assert ratio_of(analysis_of(debt_case))["value"] is None
    save(debt_case)
    assert ratio_of(analysis_of(debt_case))["value"] == "0.70"
    # The entry read back from Redis is the same, the correction included.
    assert cache_client().get(key_of(debt_case)) is not None
    assert figure_of(analysis_of(debt_case))["correction"]["reason"] == REASON
    client.delete(url(debt_case))
    assert ratio_of(analysis_of(debt_case))["value"] is None


def test_a_save_during_the_calculation_never_comes_back_after_an_undo(
    cache_on, debt_case, monkeypatch
):
    real_loan_payments = routes.cases.loan_payments

    # Runs after the lists were read, and before the figures are.
    def save_first(*inputs):
        save(debt_case)
        return real_loan_payments(*inputs)

    monkeypatch.setattr(routes.cases, "loan_payments", save_first)
    assert figure_of(analysis_of(debt_case))["correction"] is None
    monkeypatch.undo()
    monkeypatch.setenv("ANALYSIS_CACHE", "on")
    client.delete(url(debt_case))
    assert figure_of(analysis_of(debt_case))["correction"] is None


def test_a_correction_stays_in_its_own_case(process_now):
    first = new_case()
    second = new_case()
    for case_id in (first, second):
        upload_ready(process_now, case_id, make_pdf(TWO_LOANS))
    before = analysis_of(second)
    save(first)
    assert analysis_of(second) == before
    assert client.delete(url(second)).status_code == 404
    assert figure_of(analysis_of(first))["amount"] == "150.00"


# ---------- Answers, graph and memo (R6, R13) ----------


def test_a_ratio_answer_says_what_was_entered(debt_case):
    from rag.ratio_answers import ratio_answer
    from routes.cases import analyse_case

    save(debt_case)
    with Session(engine) as session:
        analysis = analyse_case(UUID(debt_case), session)
    sentences, citations = ratio_answer(analysis, ["debt_to_equity"])
    texts = [sentence.text for sentence in sentences]
    assert texts[0] == "Debt to equity is 0.70 times."
    assert texts[2] == (
        "It uses figures entered by the analyst, not read from a document: short term debt."
    )
    assert sentences[2].citations == [1]
    assert REASON not in " ".join(texts)


def test_the_graph_gives_an_entered_figure_no_page(debt_case):
    save(debt_case)
    graph = client.get(f"/cases/{debt_case}/graph").json()
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert nodes["figure:short_term_debt"]["entered_by_analyst"] is True
    assert nodes["figure:total_equity"]["entered_by_analyst"] is False
    sources = [edge["source"] for edge in graph["edges"] if edge["kind"] == "found_on"]
    assert "figure:short_term_debt" not in sources

    answer = client.get(f"/cases/{debt_case}/graph/ratios/debt_to_equity/sources").json()
    entered = {figure["name"]: figure["entered_by_analyst"] for figure in answer["figures"]}
    assert entered == {"short_term_debt": True, "long_term_debt": False, "total_equity": False}
    assert answer["missing"] == []


def test_a_memo_opened_before_a_correction_cannot_be_approved(memo_case):  # noqa: F811
    case_id = memo_case["case_id"]
    memo_id = memo_case["memo_id"]
    opened = approval(case_id, memo_id)
    save(case_id, "interest_paid", "90000")
    response = client.post(f"{memo_url(case_id, memo_id)}/approve", json=opened)
    assert response.status_code == 409

    memo = get_memo(case_id, memo_id)
    assert memo["can_approve"] is True
    assert "Entered by the analyst, not read from the documents: interest paid." in memo["notes"]
    labels = [citation["label"] for citation in memo["citations"]]
    assert "Ratio: debt service coverage (uses figures entered by the analyst)" in labels


@pytest.mark.parametrize("cites_the_old_page", [True, False])
def test_a_memo_marks_an_entered_figure_and_cites_the_analyst(
    memo_case, cites_the_old_page  # noqa: F811
):
    case_id = memo_case["case_id"]
    document_id = memo_case["document_id"]
    memo_id = memo_case["memo_id"]
    save(case_id, "revenue", "4300000")

    citations = []
    if cites_the_old_page:
        citations.append({"document_id": document_id, "page": 1})
    edit = edit_body(document_id)
    edit["sections"][2]["claims"] = [
        {"template": FINDING_TEMPLATE, "citations": [{"document_id": document_id, "page": 1}]},
        {"template": "Revenue is {figure:revenue}.", "citations": citations},
    ]
    response = client.put(memo_url(case_id, memo_id), json=edit)
    assert response.status_code == 200, response.text
    memo = response.json()
    assert memo["problems"] == []
    claim = memo["sections"][2]["claims"][1]
    assert claim["text"] == "Revenue is AED 4,300,000.00 (entered by the analyst)."
    cited = [c for c in memo["citations"] if c["number"] in claim["citations"]]
    assert cited[-1]["kind"] == "figure"
    assert cited[-1]["label"] == "Entered by the analyst: revenue"
    assert len(cited) == len(citations) + 1

    # Approved: the text is frozen, and a later undo does not change it.
    done = client.post(f"{memo_url(case_id, memo_id)}/approve", json=approval(case_id, memo_id))
    assert done.status_code == 200, done.text
    client.delete(url(case_id, "revenue"))
    frozen = get_memo(case_id, memo_id)
    assert frozen["sections"][2]["claims"][1]["text"] == claim["text"]


def test_the_agents_see_which_figures_were_entered(debt_case):
    from agents.tools import NoArguments, get_figures, get_ratios
    from test_agent_tools import context_for

    save(debt_case)
    with Session(engine) as session:
        context = context_for(UUID(debt_case))
        ratios = get_ratios(session, context, NoArguments()).result["ratios"]
        figures = get_figures(session, context, NoArguments()).result["figures"]
    marked = {ratio["name"]: ratio.get("entered_by_analyst") for ratio in ratios}
    assert marked["debt_to_equity"] == ["short_term_debt"]
    assert marked["current_ratio"] is None
    names = [figure["name"] for figure in figures]
    assert "short_term_debt" not in names
    assert "total_equity" in names
    assert REASON not in str(ratios)


# An AI agent's claim with a figure entered by hand: the entry is the source of the amount
# only, so every other word still needs a source (build verifier, 2026-12-30).
@pytest.mark.parametrize("cites_a_page", [True, False])
def test_an_entered_figure_does_not_support_the_words_around_it(cites_a_page):
    facts = make_facts()
    for figure in facts.analysis.figures:
        if figure.name == "short_term_debt":
            read = figure.model_copy()
            figure.correction = FigureCorrection(
                reason=REASON, created_at=datetime(2025, 12, 31), read=read
            )
    citations = []
    if cites_a_page:
        citations.append(page_cite(TRADING, 1))

    fraud = "The auditors found fraud. Short term debt is {figure:short_term_debt}."
    problems = check_section("document_findings", [claim(fraud, *citations)], facts, "agent")
    assert problems == ["claim 1 says something its sources do not support"]

    plain = "Short term debt is {figure:short_term_debt}."
    assert check_section("document_findings", [claim(plain, *citations)], facts, "agent") == []
