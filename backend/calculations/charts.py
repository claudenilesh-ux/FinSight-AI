# Works out the amounts for the charts on the results screen. No AI is used.
#
# Read it from the bottom up:
#   1. build_charts    makes the four charts, always in the same order
#   2. one function per chart
#   3. the small helpers at the top

from decimal import Decimal

from calculations.figure_checks import describe_period, why_not_usable
from calculations.ratio_rules import debt_service_coverage
from calculations.sanity import Inconsistency
from validations.results import Chart, ChartBar, ChartPart, Figure

PAYMENT_FIGURES = [
    "operating_cash_flow",
    "interest_paid",
    "maintenance_spending",
    "principal_due",
    "interest_due",
]
BALANCE_FIGURES = [
    "total_current_assets",
    "total_assets",
    "total_current_liabilities",
    "total_liabilities",
    "total_equity",
]
LATE_FIGURES = ["receivables_over_60_days_late", "trade_receivables"]
PROFIT_FIGURES = ["revenue", "net_profit"]


# One bar, from the names and amounts of its parts.
def make_bar(name: str, amounts: dict[str, Decimal]) -> ChartBar:
    parts = []
    total = Decimal(0)
    for part_name, amount in amounts.items():
        parts.append(ChartPart(name=part_name, amount=amount))
        total += amount
    return ChartBar(name=name, total=total, parts=parts)


# Fill in the currency and the period of a chart. All its figures share them,
# because why_not_usable has already checked that.
def add_currency_and_period(chart: Chart, figure: Figure) -> None:
    chart.currency = figure.currency
    period = describe_period(figure.period)
    chart.period = period[0].upper() + period[1:]


def amounts_of(names: list[str], figures: dict[str, Figure]) -> dict[str, Decimal]:
    return {name: figures[name].amount for name in names}


# A total below zero would make the amounts worked out from it wrong. For example, current
# liabilities of -800 inside total liabilities of 1,100 would give 1,900 "due later".
def find_negative_total(names: list[str], amounts: dict[str, Decimal]) -> str | None:
    for name in names:
        if amounts[name] < 0:
            label = name.replace("_", " ").capitalize()
            return f"{label} cannot be negative."
    return None


# Cash next to the loan payments, without and with the new loan.
def cash_and_loan_payments(
    figures: dict[str, Figure], inconsistencies: list[Inconsistency]
) -> Chart:
    chart = Chart(
        name="cash_and_loan_payments",
        question="Does its cash cover its loan payments?",
        ratios=["debt_service_coverage", "debt_service_coverage_with_new_loan"],
    )
    chart.problem = why_not_usable(PAYMENT_FIGURES, figures, inconsistencies)
    if chart.problem is not None:
        return chart

    add_currency_and_period(chart, figures["operating_cash_flow"])
    amounts = amounts_of(PAYMENT_FIGURES, figures)
    # The same cash as in the ratio. The payments are not needed here, only their parts.
    cash_available, _ = debt_service_coverage(amounts)
    # Some companies write payments with a minus sign, so abs() removes it.
    payments = {
        "principal": abs(amounts["principal_due"]),
        "interest": abs(amounts["interest_due"]),
    }
    chart.bars = [
        make_bar("cash_available", {"cash_available": cash_available}),
        make_bar("payments_now", payments),
    ]

    # The new loan can be unknown, in another currency or for another length of time.
    # Then its bar is left out, and the note says so.
    new_loan_problem = why_not_usable(
        PAYMENT_FIGURES + ["new_loan_payments"], figures, inconsistencies
    )
    if new_loan_problem is not None:
        chart.note = f"The new loan is not shown. {new_loan_problem}"
        return chart

    payments["new_loan_first_year"] = figures["new_loan_payments"].amount
    chart.bars.append(make_bar("payments_with_new_loan", payments))
    return chart


# What the company owns, next to who paid for it: lenders, suppliers and the owners.
def assets_and_funding(figures: dict[str, Figure], inconsistencies: list[Inconsistency]) -> Chart:
    chart = Chart(
        name="assets_and_funding",
        question="What does it own, and who paid for it?",
        ratios=["current_ratio"],
    )
    chart.problem = why_not_usable(BALANCE_FIGURES, figures, inconsistencies)
    if chart.problem is not None:
        return chart

    amounts = amounts_of(BALANCE_FIGURES, figures)
    # Every balance sheet total except equity, which can really be negative.
    chart.problem = find_negative_total(BALANCE_FIGURES[:-1], amounts)
    if chart.problem is not None:
        return chart

    add_currency_and_period(chart, figures["total_assets"])
    owns = {
        "current_assets": amounts["total_current_assets"],
        "long_term_assets": amounts["total_assets"] - amounts["total_current_assets"],
    }
    funded_by = {
        "debts_due_within_a_year": amounts["total_current_liabilities"],
        "debts_due_later": amounts["total_liabilities"] - amounts["total_current_liabilities"],
        "equity": amounts["total_equity"],
    }
    chart.bars = [make_bar("what_it_owns", owns), make_bar("debts_and_equity", funded_by)]
    return chart


# How much of the money customers owe is more than 60 days late.
def late_customer_payments(
    figures: dict[str, Figure], inconsistencies: list[Inconsistency]
) -> Chart:
    chart = Chart(
        name="late_customer_payments",
        question="How much of what customers owe is late?",
        ratios=["overdue_share"],
    )
    chart.problem = why_not_usable(LATE_FIGURES, figures, inconsistencies)
    if chart.problem is not None:
        return chart

    add_currency_and_period(chart, figures["trade_receivables"])
    late = figures["receivables_over_60_days_late"].amount
    owed = figures["trade_receivables"].amount
    parts = {"more_than_60_days_late": late, "not_more_than_60_days_late": owed - late}
    chart.bars = [make_bar("owed_by_customers", parts)]
    return chart


# Revenue next to the profit that is left of it.
def sales_and_profit(figures: dict[str, Figure], inconsistencies: list[Inconsistency]) -> Chart:
    chart = Chart(
        name="sales_and_profit",
        question="How much of its sales is left as profit?",
        ratios=["net_profit_margin"],
    )
    chart.problem = why_not_usable(PROFIT_FIGURES, figures, inconsistencies)
    if chart.problem is not None:
        return chart

    add_currency_and_period(chart, figures["revenue"])
    chart.bars = [
        make_bar("revenue", {"revenue": figures["revenue"].amount}),
        make_bar("net_profit", {"net_profit": figures["net_profit"].amount}),
    ]
    return chart


# All the charts of one case, always these four and in this order.
def build_charts(
    figures: dict[str, Figure], inconsistencies: list[Inconsistency]
) -> list[Chart]:
    return [
        cash_and_loan_payments(figures, inconsistencies),
        assets_and_funding(figures, inconsistencies),
        late_customer_payments(figures, inconsistencies),
        sales_and_profit(figures, inconsistencies),
    ]
