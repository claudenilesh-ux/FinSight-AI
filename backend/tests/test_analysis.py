# Tests for reading figures and calculating ratios.
# The expected ratios were worked out by hand, so the code is checked against them.

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from calculations.loan import loan_payments
from calculations.ratios import analyse
from pdf.figures import PageText
from pdf.reader import extract_pages
from test_documents import (
    SAMPLE,
    SAMPLES,
    client,
    make_pdf,
    new_case,
    set_status,
    upload,
    upload_ready,
)

# The same three pages as the main sample, but as three files.
SEPARATE_FILES = [
    SAMPLES / f"dubai-star-{name}-2025.pdf"
    for name in ("balance-sheet", "profit-and-loss", "cash-flow")
]


# The layout of a fuller statement: two years side by side, then a payment schedule.
TWO_YEAR_PACK = (
    """Year ended 31 December 2025 / Comparative figures for 2024 / AED, whole units
    Operating results (AED)        FY 2025        FY 2024
    Revenue                      4,800,000      4,000,000
    Net profit                     280,000        240,000""",
    """As at 31 December / AED, whole units
    Financial position (AED)          2025           2024
    Trade receivables              800,000        500,000
    Total current assets         1,750,000      1,300,000
    Total assets                 2,360,000      1,900,000
    Current portion of borrowings  200,000        180,000
    Total current liabilities      810,000        610,000
    Non-current borrowings         400,000        400,000
    Total liabilities            1,210,000      1,010,000
    Total equity                 1,150,000        890,000
    Total liabilities and equity 2,360,000      1,900,000""",
    """Cash movements (AED)           FY 2025        FY 2024
    Net profit                     280,000        240,000
    Net cash from operating activities  140,000   250,000
    Maintenance capital expenditure    (40,000)   (30,000)""",
    """Year ended 31 December 2025 / AED, whole units
    Period (AED)       Principal due   Interest due   Principal paid   Interest paid
    Oct to Dec 2025           45,000         14,000           45,000          14,000
    FY 2025                  180,000         60,000          180,000          60,000
    FY 2024 comparative      150,000         50,000          150,000          50,000""",
    """As at 31 December 2025 / AED, whole units
    Age of invoice                 Balance (AED)   Share of total
    More than 60 days past due           100,000           12.50%""",
)


# Most tests below need a clear period, or no ratio is calculated. This heading gives one.
YEAR_2025 = "Year ended 31 December 2025\n"

# The heading of a small test PDF: the case's company, the kind of statement and the year.
STATEMENT = "Dubai Star Trading LLC\nStatement of profit or loss\nYear ended 31 December 2025\n"


# AED 250,000 over 36 months at 8% a year: 7,834.09 a month, so 94,009.08 in the first year.
NEW_LOAN = loan_payments(Decimal("250000"), "AED", 36, Decimal("8"))


def run(*texts: str, new_loan=NEW_LOAN):
    """Analyse the pages of one file and return the figures and ratios by name."""
    document_id = uuid4()
    pages = [PageText(document_id, "a.pdf", n, text) for n, text in enumerate(texts, start=1)]
    result = analyse(pages, new_loan)
    return SimpleNamespace(
        figures={figure.name: figure for figure in result.figures},
        ratios={ratio.name: ratio for ratio in result.ratios},
        warnings=result.warnings,
    )


def test_sample_statement_matches_hand_calculation():
    result = run(*extract_pages(SAMPLE))
    assert {figure.status for figure in result.figures.values()} == {"found"}
    assert result.figures["revenue"].amount == Decimal("4200000")
    assert result.figures["revenue"].page_number == 2
    assert result.figures["principal_due"].page_number == 3
    assert result.warnings == []
    assert {name: str(ratio.value) for name, ratio in result.ratios.items()} == {
        "debt_service_coverage": "1.89",  # (480,000 + 90,000 - 60,000) / 270,000
        "debt_service_coverage_with_new_loan": "1.40",  # 510,000 / (270,000 + 94,009.08)
        "current_ratio": "2.33",  # 1,400,000 / 600,000
        "overdue_share": "7.50",  # 48,000 / 640,000
        "debt_to_equity": "0.88",  # (180,000 + 700,000) / 1,000,000
        "net_profit_margin": "13.33",  # 560,000 / 4,200,000
    }


def test_two_year_pack_uses_the_latest_year_and_the_debt_schedule():
    result = run(*TWO_YEAR_PACK)
    found = {(f.status, f.year) for f in result.figures.values() if f is not NEW_LOAN}
    assert found == {("found", 2025)}
    assert result.figures["principal_due"].page_number == 4
    assert result.warnings == []
    assert {name: str(ratio.value) for name, ratio in result.ratios.items()} == {
        "debt_service_coverage": "0.67",  # (140,000 + 60,000 - 40,000) / 240,000
        "debt_service_coverage_with_new_loan": "0.48",  # 160,000 / (240,000 + 94,009.08)
        "current_ratio": "2.16",  # 1,750,000 / 810,000
        "overdue_share": "12.50",  # 100,000 / 800,000
        "debt_to_equity": "0.52",  # (200,000 + 400,000) / 1,150,000
        "net_profit_margin": "5.83",  # 280,000 / 4,800,000
    }


# 2025 is in the second column here, and must still be chosen.
def test_latest_year_is_used_wherever_its_column_is():
    assert run("AED\nItem 2024 2025\nRevenue 100 200").figures["revenue"].amount == 200


# Two years in the heading but one or three amounts in the row: do not guess.
def test_row_that_does_not_match_the_year_columns_is_unclear():
    figures = run("AED\nItem 2025 2024\nRevenue 100\nNet profit 7 50 40").figures
    assert figures["revenue"].status == figures["net_profit"].status == "unclear"


def test_figures_from_different_years_are_not_combined():
    ratio = run("AED 2025\nNet profit 10", "AED 2024\nRevenue 100").ratios["net_profit_margin"]
    assert ratio.problem == "The figures are from different years."


# A missing number is a problem to report. It is not the same as zero.
def test_missing_figure_is_reported_and_not_treated_as_zero():
    result = run("Amounts in AED\nTotal current assets 500")
    assert result.figures["total_current_liabilities"].status == "missing"
    ratio = result.ratios["current_ratio"]
    assert ratio.value is None
    assert ratio.problem == "Needs a clear figure for: total current liabilities."


# Two pages disagree about revenue, so no amount is chosen.
def test_different_amounts_for_one_figure_are_a_conflict():
    revenue = run("AED\nRevenue 100", "AED\nRevenue 200").figures["revenue"]
    assert (revenue.status, revenue.amount) == ("unclear", None)
    assert revenue.problem == "Different amounts in a.pdf page 1, a.pdf page 2."
    assert run("AED\nRevenue 100", "AED\nRevenue 100").figures["revenue"].status == "found"


@pytest.mark.parametrize(
    "line",
    ["Revenue 4,200 3,900", "Revenue 5 4,200", "Revenue -", "Revenue 4,20", "Revenue 1.200.000"],
    ids=["two years", "note number", "dash", "broken comma", "dots as commas"],
)
def test_unclear_amount_is_never_guessed(line):
    revenue = run(f"AED\n{line}").figures["revenue"]
    assert (revenue.status, revenue.amount) == ("unclear", None)


@pytest.mark.parametrize(
    ("header", "amount"),
    [
        ("Amounts in AED", "250"),
        ("Amounts in AED '000", "250000"),
        ("AED ‘000", "250000"),  # The other curly quote.
        ("AED 000", "250000"),
        ("AED (000)", "250000"),
        ("AED ('000)", "250000"),
        ("AED '000s", "250000"),
        ("AED 000's", "250000"),
        ("Amounts in '000s of AED", "250000"),  # Read since spec 16.
        ("AED thousands", "250000"),
        ("AED k", None),
        ("AED (k)", None),
        ("AEDm", None),
        ("USD mn", None),
        ("AED billion", None),
        ("AED, minimum order 1,000", "250"),  # 1,000 is a number, not a scale.
        ("USD millions", "250000000"),
        ("In thousands of AED", "250000"),  # Read since spec 16.
        ("AED and USD", None),
        ("No currency here", None),
    ],
)
# Runs once for each heading above. None means the unit is not clear.
def test_currency_unit(header, amount):
    revenue = run(f"{header}\nRevenue 250").figures["revenue"]
    assert revenue.amount == (Decimal(amount) if amount else None)


# "Total liabilities and equity" is not "Total liabilities".
def test_similar_labels_are_not_mixed_up():
    figures = run("AED\nTotal liabilities and equity 900\nRevenue growth 12").figures
    assert figures["total_liabilities"].status == "missing"
    assert figures["revenue"].status == "missing"


# Brackets mean a loss, so the margin is below zero.
def test_loss_gives_a_negative_margin():
    result = run(YEAR_2025 + "AED\nRevenue 300\nProfit for the year (100)")
    assert result.ratios["net_profit_margin"].value == Decimal("-33.33")


@pytest.mark.parametrize("equity", ["0", "(50)"])
def test_dividing_by_zero_or_less_gives_no_ratio(equity):
    text = f"{YEAR_2025}AED\nShort-term loan 10\nLong-term loan 20\nTotal equity {equity}"
    ratio = run(text).ratios["debt_to_equity"]
    assert ratio.value is None
    assert "not above zero" in ratio.problem


def test_currencies_are_not_mixed():
    ratio = run("AED\nNet profit 10", "USD\nRevenue 100").ratios["net_profit_margin"]
    assert ratio.problem == "The figures are in different currencies."


def test_balance_sheet_that_does_not_balance_gives_a_warning():
    result = run(YEAR_2025 + "AED\nTotal assets 100\nTotal liabilities 60\nTotal equity 30")
    assert "do not equal" in result.warnings[0]


def test_results_are_compared_with_the_sample_limits():
    sample = run(*extract_pages(SAMPLE)).ratios
    assert {name: ratio.needs_review for name, ratio in sample.items()} == {
        "debt_service_coverage": False,
        "debt_service_coverage_with_new_loan": False,
        "current_ratio": False,
        "overdue_share": False,
        "debt_to_equity": False,  # 0.88 is not above 2.00
        "net_profit_margin": False,  # 13.33% is not below 5%
    }
    weaker = run(*TWO_YEAR_PACK).ratios
    assert weaker["debt_service_coverage"].needs_review is True  # 0.67 is below 1.25
    assert weaker["overdue_share"].needs_review is True  # 12.50% is above 10%
    assert weaker["current_ratio"].needs_review is False


@pytest.mark.parametrize(
    ("assets", "shown", "needs_review"),
    [("1,200", "1.20", False), ("1,199", "1.20", True), ("1,201", "1.20", False)],
)
# 1,199 / 1,000 = 1.199. It is shown as 1.20, but it is still below the limit.
def test_limit_uses_the_exact_value_and_not_the_rounded_one(assets, shown, needs_review):
    text = f"{YEAR_2025}AED\nTotal current assets {assets}\nTotal current liabilities 1,000"
    ratio = run(text).ratios["current_ratio"]
    assert (str(ratio.value), ratio.needs_review) == (shown, needs_review)


@pytest.mark.parametrize(("late", "needs_review"), [("100", False), ("101", True)])
def test_overdue_share_exactly_at_the_limit_is_allowed(late, needs_review):
    text = f"{YEAR_2025}AED\nMore than 60 days past due {late}\nTrade receivables 1,000"
    assert run(text).ratios["overdue_share"].needs_review is needs_review


def test_ratio_without_a_value_is_not_reported_as_within_the_limit():
    ratio = run("AED\nTotal current assets 500").ratios["current_ratio"]
    assert (ratio.minimum, ratio.maximum) == (Decimal("1.20"), None)
    assert ratio.needs_review is None


# The expected amounts were worked out separately with the standard loan formula.
@pytest.mark.parametrize(
    ("amount", "months", "rate", "first_year"),
    [
        ("250000", 36, "8", "94009.08"),
        ("100000", 36, "0", "33333.36"),  # No interest: 2,777.78 a month.
        ("60000", 12, "6", "61967.88"),  # 5,163.99 a month
        ("60000", 6, "6", "61054.38"),  # Only 6 payments of 10,175.73, as the loan ends sooner.
    ],
)
def test_new_loan_payments_in_the_first_year(amount, months, rate, first_year):
    loan = loan_payments(Decimal(amount), "AED", months, Decimal(rate))
    assert (loan.status, loan.amount, loan.currency) == ("found", Decimal(first_year), "AED")


# A large loan can fail the limit even when the company can pay its existing loans.
def test_large_new_loan_needs_review():
    large = loan_payments(Decimal("500000"), "AED", 36, Decimal("8"))
    ratios = run(*extract_pages(SAMPLE), new_loan=large).ratios
    assert ratios["debt_service_coverage"].needs_review is False
    new = ratios["debt_service_coverage_with_new_loan"]
    assert (str(new.value), new.needs_review) == ("1.11", True)  # 510,000 / 458,018.16


def test_new_loan_is_never_guessed_or_mixed_with_another_currency():
    name = "debt_service_coverage_with_new_loan"
    pages = extract_pages(SAMPLE)
    no_terms = run(*pages, new_loan=loan_payments(Decimal("250000"), "AED", None, None))
    assert no_terms.ratios[name].value is None
    assert no_terms.ratios[name].problem == "Needs a clear figure for: new loan payments."
    assert str(no_terms.ratios["debt_service_coverage"].value) == "1.89"
    dollars = run(*pages, new_loan=loan_payments(Decimal("250000"), "USD", 36, Decimal("8")))
    assert dollars.ratios[name].problem == "The figures are in different currencies."


# Ask the API for the results of a case.
def analysis_of(case_id: str) -> dict:
    response = client.get(f"/cases/{case_id}/analysis")
    assert response.status_code == 200
    return response.json()


# One PDF or three PDFs: the ratios must be the same.
def test_separate_files_give_the_same_ratios_as_one_file(process_now):
    one_file, separate = new_case(), new_case()
    upload_ready(process_now, one_file, SAMPLE)
    documents = {
        path.name: upload_ready(process_now, separate, path.read_bytes(), path.name)["id"]
        for path in SEPARATE_FILES
    }
    assert len(documents) == 3

    result = analysis_of(separate)
    assert result["ratios"] == analysis_of(one_file)["ratios"]
    assert [ratio["value"] for ratio in result["ratios"]] == [
        "1.89", "1.40", "2.33", "7.50", "0.88", "13.33"
    ]  # fmt: skip
    assert result["warnings"] == []
    assert result["documents_processing"] == 0
    # Each figure names its own file. These two are used in the same ratio.
    figures = {figure["name"]: figure for figure in result["figures"]}
    for name, file in {
        "trade_receivables": "dubai-star-balance-sheet-2025.pdf",
        "receivables_over_60_days_late": "dubai-star-cash-flow-2025.pdf",
    }.items():
        source = (figures[name]["filename"], figures[name]["document_id"], figures[name]["page_number"])
        assert source == (file, documents[file], 1)


# (short-term debt, net profit) next to equity and revenue of 1,000.
@pytest.mark.parametrize(
    ("debt", "profit", "review"),
    [
        ("2,000", "50", (False, False)),  # Exactly 2.00 times and 5%: allowed.
        ("2,001", "49.99", (True, True)),  # Shown as 2.00 and 5.00, still outside.
        ("100", "(100)", (False, True)),  # A loss is below the minimum.
    ],
)
def test_the_limits_of_debt_to_equity_and_net_profit_margin(debt, profit, review):
    text = (
        f"AED\nShort-term loan {debt}\nLong-term loan 0\nTotal equity 1,000\n"
        f"Revenue 1,000\nNet profit {profit}"
    )
    ratios = run(YEAR_2025 + text).ratios
    debt_to_equity = ratios["debt_to_equity"]
    margin = ratios["net_profit_margin"]
    assert (debt_to_equity.needs_review, margin.needs_review) == review


# Equity below zero gives no value, so it is never shown as within the limit.
def test_debt_to_equity_without_equity_has_no_result():
    text = "AED\nShort-term loan 100\nLong-term loan 0\nTotal equity (500)"
    ratio = run(YEAR_2025 + text).ratios["debt_to_equity"]
    assert (ratio.value, ratio.needs_review) == (None, None)


def test_weaker_sample_step_by_step(process_now):
    """The values a person should see after each upload of the Al Noor Foods files."""
    case_id = new_case("Al Noor Foods LLC")
    expected = [
        [None, None, "1.10", None, "1.55", None],
        [None, None, "1.10", None, "1.55", "4.00"],
        ["0.80", "0.65", "1.10", "15.00", "1.55", "4.00"],
        ["0.80", "0.65", "1.10", "15.00", "1.55", None],  # The draft shows another revenue.
    ]
    files = sorted(SAMPLES.glob("[1-4]-*.pdf"))
    for path, values in zip(files, expected, strict=True):
        upload_ready(process_now, case_id, path.read_bytes(), path.name)
        result = analysis_of(case_id)
        assert [ratio["value"] for ratio in result["ratios"]] == values
    review = [ratio["needs_review"] for ratio in result["ratios"]]
    assert review == [True, True, True, True, False, None]
    assert result["figures"][0]["problem"] == (
        "Different amounts in 2-profit-and-loss.pdf page 1, 4-draft-summary.pdf page 1."
    )


def test_files_that_disagree_are_named_and_no_amount_is_chosen(process_now):
    case_id = new_case()
    audited = make_pdf(STATEMENT + "AED\nRevenue 100\nNet profit 10")
    upload_ready(process_now, case_id, audited, "audited.pdf")
    upload_ready(process_now, case_id, make_pdf(STATEMENT + "AED\nRevenue 200"), "draft.pdf")
    result = analysis_of(case_id)
    revenue = result["figures"][0]
    assert (revenue["status"], revenue["amount"]) == ("unclear", None)
    assert revenue["problem"] == "Different amounts in audited.pdf page 1, draft.pdf page 1."
    assert result["ratios"][-1]["value"] is None


def test_newer_file_replaces_older_figures_and_mixed_years_give_a_warning(process_now):
    case_id = new_case()
    heading = "Dubai Star Trading LLC\nStatement of profit or loss\n"
    older = heading + "Year ended 31 December 2024\nAED\nRevenue 100\nTotal equity 50"
    upload_ready(process_now, case_id, make_pdf(older), "2024.pdf")
    assert analysis_of(case_id)["warnings"] == []
    newer = heading + "Year ended 31 December 2025\nAED\nRevenue 200"
    upload_ready(process_now, case_id, make_pdf(newer), "2025.pdf")
    result = analysis_of(case_id)
    assert (result["figures"][0]["amount"], result["figures"][0]["year"]) == ("200", 2025)
    assert result["warnings"] == [
        "The figures come from different years: 2024, 2025. "
        "Check that all the latest statements are uploaded."
    ]


def test_balance_check_is_skipped_for_different_years():
    result = run("AED 2025\nTotal assets 100", "AED 2024\nTotal liabilities 60\nTotal equity 30")
    assert not any("do not equal" in warning for warning in result.warnings)


# A PDF in one case must not change the results of another case.
def test_analysis_only_uses_the_documents_of_its_own_case(process_now):
    upload_ready(process_now, new_case(), SAMPLE)
    figures = analysis_of(new_case())["figures"]
    # The last figure is the new loan. It comes from the case and not from a document.
    assert {figure["status"] for figure in figures[:-1]} == {"missing"}
    assert client.get(f"/cases/{uuid4()}/analysis").status_code == 404


# ---- Only ready documents count (spec 04, R10) ----


# The ratio values of an analysis, in order.
def ratio_values(result: dict) -> list:
    values = []
    for ratio in result["ratios"]:
        values.append(ratio["value"])
    return values


# The document ids that the analysis checked.
def checked_ids(result: dict) -> list[str]:
    ids = []
    for check in result["documents"]:
        ids.append(check["document_id"])
    return ids


# A queued document is counted as processing, and none of its figures are used.
def test_a_queued_document_is_counted_and_not_used(fake_queue):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert fake_queue.enqueued == [UUID(document_id)]
    result = analysis_of(case_id)
    assert result["documents_processing"] == 1
    assert result["documents"] == []
    assert set(ratio_values(result)) == {None}


# Once the job has run, the figures appear and nothing is processing any more.
def test_a_document_counts_once_it_is_ready(process_now):
    case_id = new_case()
    document_id = upload(case_id, SAMPLE).json()["id"]
    assert analysis_of(case_id)["documents_processing"] == 1
    assert process_now(document_id) == "ready"
    result = analysis_of(case_id)
    assert result["documents_processing"] == 0
    assert ratio_values(result) == ["1.89", "1.40", "2.33", "7.50", "0.88", "13.33"]


# Queued and processing documents are counted; ready and failed ones are not.
# Only the ready document's figures are used, even if the others have old pages saved.
def test_only_ready_documents_are_used_and_unfinished_ones_are_counted(process_now):
    case_id = new_case()
    balance_sheet, profit_and_loss, cash_flow = SEPARATE_FILES
    ready = upload_ready(process_now, case_id, balance_sheet.read_bytes(), "ready.pdf")
    # Three more files, all read, then put back into another status.
    others = [
        ("queued", profit_and_loss.read_bytes()),
        ("processing", cash_flow.read_bytes()),
        ("failed", SAMPLE),
    ]
    for status, content in others:
        document = upload_ready(process_now, case_id, content, f"{status}.pdf")
        set_status(document["id"], status)

    result = analysis_of(case_id)
    assert result["documents_processing"] == 2
    assert result["documents_failed"] == 1
    assert checked_ids(result) == [ready["id"]]
    for figure in result["figures"]:
        assert figure["document_id"] in (None, ready["id"])
    # The balance sheet alone gives the current ratio and debt to equity, nothing more.
    assert ratio_values(result) == [None, None, "2.33", None, "0.88", None]


# Case isolation: one case's unfinished and ready documents never reach another case.
def test_two_cases_each_count_and_use_only_their_own_documents(process_now):
    first, second = new_case(), new_case()
    upload_ready(process_now, first, SAMPLE)
    upload(first, SEPARATE_FILES[0].read_bytes(), "waiting-1.pdf")
    upload(first, SEPARATE_FILES[1].read_bytes(), "waiting-2.pdf")
    second_ready = upload_ready(process_now, second, SEPARATE_FILES[0].read_bytes(), "bs.pdf")
    upload(second, SEPARATE_FILES[2].read_bytes(), "waiting-3.pdf")

    first_result = analysis_of(first)
    second_result = analysis_of(second)
    assert first_result["documents_processing"] == 2
    assert second_result["documents_processing"] == 1
    # The second case sees only its own balance sheet, not the first case's statement.
    assert checked_ids(second_result) == [second_ready["id"]]
    assert ratio_values(second_result) == [None, None, "2.33", None, "0.88", None]
    assert ratio_values(first_result) == ["1.89", "1.40", "2.33", "7.50", "0.88", "13.33"]


# A failed document is counted, so the analyst knows a file was left out.
# The ratios come from the ready document only.
def test_a_failed_document_is_counted_and_not_used(process_now):
    case_id = new_case()
    balance_sheet = SEPARATE_FILES[0]
    ready = upload_ready(process_now, case_id, balance_sheet.read_bytes(), "ready.pdf")
    failed = upload_ready(process_now, case_id, SAMPLE, "failed.pdf")
    set_status(failed["id"], "failed")

    result = analysis_of(case_id)
    assert result["documents_failed"] == 1
    assert result["documents_processing"] == 0
    assert checked_ids(result) == [ready["id"]]
    # The balance sheet alone gives the current ratio and debt to equity, nothing more.
    assert ratio_values(result) == [None, None, "2.33", None, "0.88", None]


# With no failed document the count is 0, not missing.
def test_no_failed_document_gives_zero(process_now):
    case_id = new_case()
    upload_ready(process_now, case_id, SAMPLE)
    assert analysis_of(case_id)["documents_failed"] == 0


# Case isolation: one case's failed documents are never counted in another case.
def test_two_cases_each_count_only_their_own_failed_documents(process_now):
    first, second = new_case(), new_case()
    # The same file cannot be uploaded twice to one case, so each upload is a different file.
    for path in (SEPARATE_FILES[0], SEPARATE_FILES[1]):
        document = upload_ready(process_now, first, path.read_bytes(), path.name)
        set_status(document["id"], "failed")
    upload_ready(process_now, second, SAMPLE)
    document = upload_ready(process_now, second, SEPARATE_FILES[2].read_bytes(), "bad.pdf")
    set_status(document["id"], "failed")

    assert analysis_of(first)["documents_failed"] == 2
    assert analysis_of(second)["documents_failed"] == 1


# ---- One reading of the document statuses (GitHub review R-7) ----


# A document can turn "ready" while the analysis runs. The analysis must still account
# for it: either its figures are used, or it is counted as processing. Never neither.
# To make this happen every time, the test changes the status in another session
# just as the first document is checked, after the analysis has read the documents.
def test_a_document_that_turns_ready_during_the_analysis_is_not_lost(
    process_now, monkeypatch
):
    import routes.cases

    case_id = new_case()
    balance_sheet, profit_and_loss, _ = SEPARATE_FILES
    ready = upload_ready(process_now, case_id, balance_sheet.read_bytes(), "ready.pdf")
    late = upload_ready(process_now, case_id, profit_and_loss.read_bytes(), "late.pdf")
    set_status(late["id"], "processing")

    real_check_document = routes.cases.check_document
    calls = []

    def check_and_finish_the_other_document(*args, **kwargs):
        # The first time a document is checked, the other one becomes ready.
        if len(calls) == 0:
            set_status(late["id"], "ready")
        calls.append(args[0])
        return real_check_document(*args, **kwargs)

    monkeypatch.setattr(routes.cases, "check_document", check_and_finish_the_other_document)
    result = analysis_of(case_id)

    # The status change really happened during the analysis.
    assert len(calls) >= 1
    # The analysis saw the late document as still processing, and said so.
    assert checked_ids(result) == [ready["id"]]
    assert result["documents_processing"] == 1
    assert result["documents_failed"] == 0
    # Every document is either checked or counted.
    counted = len(checked_ids(result)) + result["documents_processing"] + result["documents_failed"]
    assert counted == 2
