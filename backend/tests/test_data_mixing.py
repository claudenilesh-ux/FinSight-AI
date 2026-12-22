# Tests that figures from different companies, periods or kinds of document are never
# mixed in one ratio, and that impossible figures are flagged. Each test repeats a
# problem found in a review (2026-12-21).

from uuid import uuid4

import pytest

from calculations.ratios import analyse
from checks.document_type import classify_document
from checks.ownership import check_ownership
from pdf.figures import PageText
from test_analysis import NEW_LOAN, YEAR_2025, analysis_of, run
from test_documents import SAMPLES, make_pdf, new_case, upload_ready

PROFIT_AND_LOSS = "Dubai Star Trading LLC\nStatement of profit or loss\n"


def ratios_of(result: dict) -> dict:
    return {ratio["name"]: ratio for ratio in result["ratios"]}


def checks_of(result: dict) -> dict:
    return {check["filename"]: check for check in result["documents"]}


# ---------------------------------------------------------------------------------------
# 1. Documents from another company are not used.
# ---------------------------------------------------------------------------------------


# The review combined Al Noor's balance sheet with Dubai Star's cash flow.
def test_document_of_another_company_is_left_out(process_now):
    case_id = new_case("Al Noor Foods LLC")
    al_noor = (SAMPLES / "1-balance-sheet.pdf").read_bytes()
    upload_ready(process_now, case_id, al_noor, "al-noor.pdf")
    cash_flow = (SAMPLES / "dubai-star-cash-flow-2025.pdf").read_bytes()
    upload_ready(process_now, case_id, cash_flow, "dubai-star.pdf")
    result = analysis_of(case_id)

    checks = checks_of(result)
    assert checks["al-noor.pdf"]["ownership"] == "verified"
    assert checks["al-noor.pdf"]["use_for_calculations"] is True
    other = checks["dubai-star.pdf"]
    assert other["ownership"] == "mismatch"
    assert other["company_found"] == "Dubai Star Trading LLC"
    assert other["use_for_calculations"] is False
    assert other["use_for_questions"] == "no"
    assert "dubai-star.pdf is not used for the ratios" in result["warnings"][0]

    ratios = ratios_of(result)
    # Al Noor's own balance sheet still gives its own ratios.
    assert ratios["current_ratio"]["value"] == "1.10"
    # The cash flow and the overdue amount came from Dubai Star, so these are not calculated.
    assert ratios["debt_service_coverage"]["value"] is None
    assert ratios["overdue_share"]["value"] is None
    assert ratios["overdue_share"]["needs_review"] is None


def test_case_of_a_third_company_uses_neither_document(process_now):
    case_id = new_case("Gulf Steel Industries LLC")
    al_noor = (SAMPLES / "1-balance-sheet.pdf").read_bytes()
    dubai_star = (SAMPLES / "dubai-star-cash-flow-2025.pdf").read_bytes()
    upload_ready(process_now, case_id, al_noor, "a.pdf")
    upload_ready(process_now, case_id, dubai_star, "b.pdf")
    result = analysis_of(case_id)
    assert [check["ownership"] for check in result["documents"]] == ["mismatch", "mismatch"]
    assert {ratio["value"] for ratio in result["ratios"]} == {None}


# A document that names no company at all needs checking before it is used.
def test_document_without_a_company_name_is_left_out(process_now):
    case_id = new_case()
    statement = make_pdf("Statement of profit or loss\n" + YEAR_2025 + "AED\nRevenue 100")
    upload_ready(process_now, case_id, statement)
    result = analysis_of(case_id)
    check = result["documents"][0]
    assert (check["ownership"], check["use_for_calculations"]) == ("unverified", False)
    assert check["use_for_questions"] == "pending"
    assert result["figures"][0]["status"] == "missing"


@pytest.mark.parametrize(
    ("document_text", "expected"),
    [
        ("Dubai Star Trading LLC\nBalance sheet", ("verified", "Dubai Star Trading LLC")),
        ("DUBAI STAR TRADING L.L.C.\nBalance sheet", ("verified", "Dubai Star Trading LLC")),
        ("Dubai Star Trading\nBalance sheet", ("verified", "Dubai Star Trading LLC")),
        ("Al Noor Foods LLC\nBalance sheet", ("mismatch", "Al Noor Foods LLC")),
        ("Dubai Starlight Trading LLC\nBalance sheet", ("mismatch", "Dubai Starlight Trading LLC")),
        ("Balance sheet\nAED", ("unverified", None)),
    ],
)
def test_company_names_are_compared_without_legal_endings(document_text, expected):
    assert check_ownership("Dubai Star Trading LLC", document_text) == expected


# ---------------------------------------------------------------------------------------
# 2. Policies, notes and unknown documents never feed the calculations.
# ---------------------------------------------------------------------------------------


# The review added a policy with an example net profit, and got a 16.36% margin.
def test_policy_figures_are_not_mixed_with_the_statements(process_now):
    case_id = new_case()
    statement = make_pdf(PROFIT_AND_LOSS + YEAR_2025 + "AED\nRevenue 1,100")
    upload_ready(process_now, case_id, statement, "pl.pdf")
    policy = "Dubai Star Trading LLC\nCredit policy\n" + YEAR_2025 + "AED\nNet profit 180"
    upload_ready(process_now, case_id, make_pdf(policy), "policy.pdf")
    result = analysis_of(case_id)

    check = checks_of(result)["policy.pdf"]
    assert check["document_type"] == "credit_policy"
    assert check["use_for_calculations"] is False
    assert check["use_for_questions"] == "yes"
    assert check["problem"] == "It looks like a credit policy, not a financial statement."
    margin = ratios_of(result)["net_profit_margin"]
    assert margin["value"] is None
    assert margin["problem"] == "Needs a clear figure for: net profit."


def test_unknown_document_is_pending_verification(process_now):
    case_id = new_case()
    notes = make_pdf("Dubai Star Trading LLC\nSome notes\n" + YEAR_2025 + "AED\nRevenue 5")
    upload_ready(process_now, case_id, notes)
    check = analysis_of(case_id)["documents"][0]
    assert (check["document_type"], check["use_for_calculations"]) == ("unknown", False)
    assert check["use_for_questions"] == "pending"


@pytest.mark.parametrize(
    ("pages", "expected"),
    [
        (["Co LLC\nStatement of financial position"], "balance_sheet"),
        (["Co LLC\nStatement of profit or loss"], "financial_statement"),
        (["Co LLC\nDebt schedule"], "debt_schedule"),
        (["Co LLC\nReceivables ageing report"], "receivables_ageing"),
        (["Co LLC\nCredit policy"], "credit_policy"),
        (["Co LLC\nAnalyst notes"], "analyst_notes"),
        (["Co LLC\nBalance sheet", "Co LLC\nStatement of cash flows"], "financial_statement"),
        # One page of analyst notes makes the whole file unsafe.
        (["Co LLC\nBalance sheet", "Co LLC\nAnalyst notes"], "analyst_notes"),
        (["Co LLC\nHello"], "unknown"),
        # Only the headings count, not a word deep inside the text.
        (
            ["Co LLC\nStatement of profit or loss\n1\n2\n3\n4\n5\nOur credit policy is 60 days."],
            "financial_statement",
        ),
    ],
)
def test_document_types(pages, expected):
    assert classify_document(pages) == expected


# ---------------------------------------------------------------------------------------
# 3. Figures from different periods are not combined.
# ---------------------------------------------------------------------------------------


def run_pages(*texts: str):
    """Like run(), but each text is its own document, as when files are uploaded separately."""
    pages = [PageText(uuid4(), f"{n}.pdf", 1, text) for n, text in enumerate(texts, start=1)]
    result = analyse(pages, NEW_LOAN)
    return {ratio.name: ratio for ratio in result.ratios}, result


# The review used a quarterly net profit of 25 and an annual revenue of 1,000.
def test_quarter_and_year_are_not_combined():
    ratios, result = run_pages(
        "Quarter ended 31 March 2025\nAED\nNet profit 25",
        "Year ended 31 December 2025\nAED\nRevenue 1,000",
    )
    margin = ratios["net_profit_margin"]
    assert margin.value is None
    assert margin.problem == (
        "The figures cover different periods: net profit (quarter ended 31 March 2025), "
        "revenue (year ended 31 December 2025)."
    )
    figures = {figure.name: figure for figure in result.figures}
    period = figures["net_profit"].period
    assert (period.frequency, str(period.start), str(period.end)) == (
        "quarterly", "2025-01-01", "2025-03-31"
    )  # fmt: skip


# Without exact dates, a quarter and a full year of the same year are still different.
def test_quarter_and_financial_year_without_dates_are_not_combined():
    ratios, _ = run_pages(
        "Q4 2025\nAED\nNet profit 25",
        "AED\nResults  FY 2025  FY 2024\nRevenue 1,000 900",
    )
    assert ratios["net_profit_margin"].problem == (
        "The figures cover different periods: net profit (quarter, 2025), revenue (year, 2025)."
    )


def test_dated_and_undated_figures_are_not_combined():
    ratios, result = run_pages(
        "Year ended 31 December 2025\nAED\nRevenue 1,000", "AED\nNet profit 25"
    )
    assert ratios["net_profit_margin"].value is None
    assert (
        ratios["net_profit_margin"].problem == "The reporting period is not clear for: net profit."
    )
    assert any("could not be found for: net profit" in w for w in result.warnings)


# A year alone, such as "2025", does not say whether it is a quarter or a full year.
def test_a_year_without_a_period_is_not_enough():
    ratios, _ = run_pages("AED 2025\nRevenue 1,000\nNet profit 25")
    assert ratios["net_profit_margin"].problem == (
        "The reporting period is not clear for: net profit, revenue."
    )


def test_matching_periods_are_combined():
    ratios, result = run_pages(
        "Year ended 31 December 2025\nAED\nNet profit 25",
        "Twelve months ended 31 December 2025\nAED\nRevenue 1,000",
    )
    assert str(ratios["net_profit_margin"].value) == "2.50"
    figures = {figure.name: figure for figure in result.figures}
    period = figures["revenue"].period
    assert (period.measurement, period.frequency, period.financial_year) == (
        "period",
        "annual",
        2025,
    )
    assert (str(period.start), str(period.end)) == ("2025-01-01", "2025-12-31")


def test_balance_sheets_of_different_dates_are_not_combined():
    ratios, _ = run_pages(
        "As at 31 March 2025\nAED\nTotal current assets 900",
        "As at 31 December 2025\nAED\nTotal current liabilities 600",
    )
    assert "as at 31 March 2025" in ratios["current_ratio"].problem
    assert "as at 31 December 2025" in ratios["current_ratio"].problem


# The comparative column of a balance sheet belongs to its own year.
def test_comparative_column_has_its_own_date():
    result = run("As at 31 December 2025\nAED\nPosition 2025 2024\nTotal assets 300 200")
    total_assets = result.figures["total_assets"]
    assert (total_assets.amount, str(total_assets.period.end)) == (300, "2025-12-31")


def test_half_year_and_month_are_recognised():
    _, result = run_pages(
        "Six months ended 30 June 2025\nAED\nRevenue 500",
        "Month ended 31 January 2025\nAED\nNet profit 5",
    )
    figures = {figure.name: figure for figure in result.figures}
    assert figures["revenue"].period.frequency == "half_year"
    assert str(figures["revenue"].period.start) == "2025-01-01"
    assert figures["net_profit"].period.frequency == "monthly"


# A page that speaks of a quarter and a year cannot tell us which one an amount is for.
def test_page_with_two_kinds_of_period_is_not_clear():
    text = (
        "Quarter ended 31 March 2025 and year ended 31 December 2025\nAED\nRevenue 10\nNet profit 1"
    )
    ratios, _ = run_pages(text)
    assert "not clear" in ratios["net_profit_margin"].problem


# The new loan's payments are for 12 months, so quarterly cash flows cannot be used with it.
def test_new_loan_is_not_combined_with_quarterly_cash_flow():
    text = (
        "Quarter ended 31 March 2025\nAED\nNet cash from operating activities 100\n"
        "Interest paid 10\nMaintenance capital expenditure 5\nPrincipal due 40\nInterest due 10"
    )
    ratios, _ = run_pages(text)
    assert ratios["debt_service_coverage"].value is not None
    assert ratios["debt_service_coverage_with_new_loan"].problem == (
        "The new loan payments cover a full year, but the other figures do not."
    )


def test_same_amount_for_a_quarter_and_a_year_is_unclear():
    _, result = run_pages(
        "Quarter ended 31 December 2025\nAED\nRevenue 100",
        "Year ended 31 December 2025\nAED\nRevenue 100",
    )
    revenue = result.figures[0]
    assert (revenue.status, revenue.problem) == (
        "unclear", "Found for different periods in 1.pdf page 1, 2.pdf page 1."
    )  # fmt: skip


# ---------------------------------------------------------------------------------------
# 4. Figures that cannot be true are flagged, and their ratios are not calculated.
# ---------------------------------------------------------------------------------------


# The review used overdue receivables of -100, and got -10% "within limit".
def test_negative_overdue_receivables_are_flagged():
    result = run(YEAR_2025 + "AED\nMore than 60 days past due (100)\nTrade receivables 1,000")
    overdue = result.ratios["overdue_share"]
    assert (overdue.value, overdue.needs_review) == (None, None)
    assert (
        overdue.problem == "The figures are inconsistent: Overdue receivables cannot be negative."
    )
    assert "Inconsistent figures: Overdue receivables cannot be negative." in result.warnings[0]


def test_negative_trade_receivables_are_flagged():
    result = run(YEAR_2025 + "AED\nMore than 60 days past due 10\nTrade receivables (1,000)")
    assert "Trade receivables cannot be negative" in result.ratios["overdue_share"].problem


def test_overdue_receivables_above_total_are_flagged():
    result = run(YEAR_2025 + "AED\nMore than 60 days past due 1,001\nTrade receivables 1,000")
    assert "cannot be more than total trade receivables" in result.ratios["overdue_share"].problem
    # Equal is possible: every invoice is late.
    equal = run(YEAR_2025 + "AED\nMore than 60 days past due 1,000\nTrade receivables 1,000")
    assert str(equal.ratios["overdue_share"].value) == "100.00"


def test_current_assets_above_total_assets_are_flagged():
    text = (
        "AED\nTotal current assets 900\nTotal assets 800\nTotal current liabilities 100\n"
        "Total liabilities 300\nTotal equity 500"
    )
    result = run(YEAR_2025 + text)
    assert (
        "Total current assets cannot be more than total assets."
        in result.ratios["current_ratio"].problem
    )
    assert any("Total current assets cannot be more" in warning for warning in result.warnings)


def test_current_liabilities_above_total_liabilities_are_flagged():
    text = (
        "AED\nTotal current assets 300\nTotal assets 800\nTotal current liabilities 400\n"
        "Total liabilities 300\nTotal equity 500"
    )
    result = run(YEAR_2025 + text)
    assert "Total current liabilities cannot be more than total liabilities." in (
        result.ratios["current_ratio"].problem
    )


def test_consistent_figures_give_no_inconsistency_warning():
    text = (
        "AED\nTotal current assets 300\nTotal assets 800\nTotal current liabilities 200\n"
        "Total liabilities 300\nTotal equity 500\nMore than 60 days past due 0\nTrade receivables 50"
    )
    result = run(YEAR_2025 + text)
    assert result.warnings == []
    assert str(result.ratios["current_ratio"].value) == "1.50"
