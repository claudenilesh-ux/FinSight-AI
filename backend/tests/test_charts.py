# Tests for the amounts in the charts. The expected amounts were worked out by hand
# in specs/ui-01-charts.md.

from decimal import Decimal
from uuid import uuid4

from calculations.loan import loan_payments
from calculations.ratios import analyse
from pdf.figures import PageText
from test_analysis import NEW_LOAN, SEPARATE_FILES, YEAR_2025, analysis_of
from test_documents import SAMPLES, client, upload_ready

CHART_NAMES = [
    "cash_and_loan_payments",
    "assets_and_funding",
    "late_customer_payments",
    "sales_and_profit",
]

CASH_FLOW = (
    YEAR_2025 + "AED\nNet cash from operating activities 300\nInterest paid 60\n"
    "Maintenance capital expenditure 40\nPrincipal due 320\nInterest due 80"
)


# Analyse some pages and return the charts by name.
def charts_of(*texts: str, new_loan=NEW_LOAN) -> dict:
    pages = []
    for number, text in enumerate(texts, start=1):
        pages.append(PageText(uuid4(), f"{number}.pdf", 1, text))
    result = analyse(pages, new_loan)
    assert [chart.name for chart in result.charts] == CHART_NAMES
    return {chart.name: chart for chart in result.charts}


# The parts of every bar as plain numbers: {"bar": {"part": 100}}.
def parts_of(chart) -> dict:
    bars = {}
    for bar in chart.bars:
        bars[bar.name] = {part.name: part.amount for part in bar.parts}
    return bars


# The same for a chart that came back from the API as JSON.
def json_parts(chart: dict) -> dict:
    bars = {}
    for bar in chart["bars"]:
        bars[bar["name"]] = {part["name"]: Decimal(part["amount"]) for part in bar["parts"]}
    return bars


# Create a case, upload some sample files to it and return its results.
def results_with_files(process_now, company_name: str, amount: str, paths: list) -> dict:
    case = {
        "company_name": company_name,
        "requested_amount": amount,
        "currency": "AED",
        "loan_months": 36,
        "interest_rate": "8",
    }
    case_id = client.post("/cases", json=case).json()["id"]
    for path in paths:
        upload_ready(process_now, case_id, path.read_bytes(), path.name)
    return analysis_of(case_id)


def al_noor(process_now, paths: list) -> dict:
    return results_with_files(process_now, "Al Noor Foods LLC", "500000", paths)


def dubai_star(process_now, paths: list) -> dict:
    return results_with_files(process_now, "Dubai Star Trading LLC", "250000", paths)


def test_al_noor_amounts_match_the_hand_calculation(process_now):
    files = sorted(SAMPLES.glob("[1-3]-*.pdf"))
    assert len(files) == 3
    result = al_noor(process_now, files)
    cash, balance, late, profit = result["charts"]

    assert json_parts(cash) == {
        "cash_available": {"cash_available": 320000},
        "payments_now": {"principal": 320000, "interest": 80000},
        "payments_with_new_loan": {
            "principal": 320000,
            "interest": 80000,
            "new_loan_first_year": Decimal("188018.16"),
        },
    }
    totals = [Decimal(bar["total"]) for bar in cash["bars"]]
    assert totals == [320000, 400000, Decimal("588018.16")]
    assert (cash["currency"], cash["period"]) == ("AED", "Year ended 31 December 2025")
    assert (cash["problem"], cash["note"]) == (None, None)

    assert json_parts(balance) == {
        "what_it_owns": {"current_assets": 880000, "long_term_assets": 620000},
        "debts_and_equity": {
            "debts_due_within_a_year": 800000,
            "debts_due_later": 300000,
            "equity": 400000,
        },
    }
    assert balance["period"] == "As at 31 December 2025"
    assert json_parts(late) == {
        "owed_by_customers": {
            "more_than_60_days_late": 75000,
            "not_more_than_60_days_late": 425000,
        }
    }
    assert json_parts(profit) == {
        "revenue": {"revenue": 3000000},
        "net_profit": {"net_profit": 120000},
    }


def test_files_that_disagree_give_a_reason_and_no_bars(process_now):
    files = sorted(SAMPLES.glob("[1-4]-*.pdf"))
    assert len(files) == 4
    result = al_noor(process_now, files)
    profit = result["charts"][3]
    assert profit["bars"] == []
    assert profit["problem"] == "Needs a clear figure for: revenue."


def test_one_file_and_separate_files_give_the_same_charts(process_now):
    one = dubai_star(process_now, [SAMPLES / "dubai-star-trading-2025.pdf"])
    separate = dubai_star(process_now, SEPARATE_FILES)
    assert one["charts"] == separate["charts"]
    cash = json_parts(one["charts"][0])
    assert cash["cash_available"]["cash_available"] == 510000
    assert cash["payments_now"] == {"principal": 180000, "interest": 90000}
    assert json_parts(one["charts"][3])["net_profit"] == {"net_profit": 560000}


def test_only_a_balance_sheet_draws_one_chart(process_now):
    result = al_noor(process_now, [SAMPLES / "1-balance-sheet.pdf"])
    drawn = [chart["name"] for chart in result["charts"] if chart["bars"]]
    assert drawn == ["assets_and_funding"]
    for chart in result["charts"]:
        # A reason is there exactly when there are no bars.
        assert (chart["problem"] is None) == (len(chart["bars"]) > 0)


def test_new_loan_that_cannot_be_used_is_left_out_with_a_note():
    no_terms = loan_payments(Decimal("250000"), "AED", None, None)
    in_dollars = loan_payments(Decimal("250000"), "USD", 36, Decimal("8"))
    reasons = {
        "Needs a clear figure for: new loan payments.": no_terms,
        "The figures are in different currencies.": in_dollars,
    }
    for reason, new_loan in reasons.items():
        cash = charts_of(CASH_FLOW, new_loan=new_loan)["cash_and_loan_payments"]
        assert list(parts_of(cash)) == ["cash_available", "payments_now"]
        assert cash.note == f"The new loan is not shown. {reason}"
        assert cash.problem is None


def test_cash_can_be_negative_and_payments_with_a_minus_sign_are_positive():
    page = (
        YEAR_2025 + "AED\nNet cash from operating activities -100\nInterest paid 20\n"
        "Maintenance capital expenditure 10\nPrincipal due -50\nInterest due -30"
    )
    cash = parts_of(charts_of(page)["cash_and_loan_payments"])
    assert cash["cash_available"] == {"cash_available": -90}
    assert cash["payments_now"] == {"principal": 50, "interest": 30}


def balance_sheet(assets: int, liabilities: int, equity: int) -> str:
    return (
        YEAR_2025 + f"AED\nTotal current assets 600\nTotal assets {assets}\n"
        f"Total current liabilities 800\nTotal liabilities {liabilities}\nTotal equity {equity}"
    )


def test_negative_equity_stays_a_negative_part():
    chart = charts_of(balance_sheet(1500, 1700, -200))["assets_and_funding"]
    funded = chart.bars[1]
    assert [part.amount for part in funded.parts] == [800, 900, -200]
    assert funded.total == 1500


def test_a_balance_sheet_that_does_not_add_up_is_drawn_as_read():
    chart = charts_of(balance_sheet(1500, 1000, 400))["assets_and_funding"]
    assert [bar.total for bar in chart.bars] == [1500, 1400]


def test_amounts_that_do_not_belong_together_are_not_drawn():
    late = "More than 60 days past due 50"
    owed = "Trade receivables 500"
    pages = {
        "The figures are in different currencies.": (
            YEAR_2025 + f"AED\n{late}",
            YEAR_2025 + f"USD\n{owed}",
        ),
        "The figures are from different years.": (
            YEAR_2025 + f"AED\n{late}",
            f"Year ended 31 December 2024\nAED\n{owed}",
        ),
        "The figures are inconsistent: Overdue receivables cannot be more than "
        "total trade receivables.": (YEAR_2025 + f"AED\n{late}\nTrade receivables 40",),
        "The reporting period is not clear for: receivables over 60 days late, "
        "trade receivables.": (f"AED\n{late}\n{owed}",),
    }
    for reason, texts in pages.items():
        chart = charts_of(*texts)["late_customer_payments"]
        assert (chart.bars, chart.problem) == ([], reason)


def test_zero_amounts_are_drawn_although_the_ratio_has_no_value():
    chart = charts_of(YEAR_2025 + "AED\nRevenue 0\nNet profit 0")["sales_and_profit"]
    assert [bar.total for bar in chart.bars] == [0, 0]
    assert chart.problem is None


def test_current_assets_above_total_assets_are_not_drawn():
    chart = charts_of(balance_sheet(500, 1000, 400))["assets_and_funding"]
    assert chart.bars == []
    assert chart.problem == (
        "The figures are inconsistent: Total current assets cannot be more than total assets."
    )


def test_a_quarter_is_not_put_next_to_a_year_of_the_new_loan():
    quarter = CASH_FLOW.replace("Year ended", "Quarter ended")
    chart = charts_of(quarter)["cash_and_loan_payments"]
    assert [bar.name for bar in chart.bars] == ["cash_available", "payments_now"]
    assert chart.period == "Quarter ended 31 December 2025"
    assert chart.note.startswith("The new loan is not shown. ")


def test_a_negative_total_is_not_used_to_work_out_other_amounts():
    page = balance_sheet(1500, 1100, 400)
    changes = {
        "Total current liabilities": ("liabilities 800", "liabilities (800)"),
        "Total current assets": ("assets 600", "assets (600)"),
    }
    for label, (old, new) in changes.items():
        assert old in page
        chart = charts_of(page.replace(old, new))["assets_and_funding"]
        assert (chart.bars, chart.problem) == ([], f"{label} cannot be negative.")
