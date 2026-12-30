# The list of ratios: what each one is called, what it needs, its formula and its limit.
# The calculation itself is in ratios.py.
#
# These formulas and limits are examples, not a real bank's policy.

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

# Every ratio is one amount divided by another: top ÷ bottom.
# Each function below returns the top and the bottom of one ratio.
#
# abs() removes a minus sign. Some companies write payments as -500 and others as 500,
# and both mean the same.


def debt_service_coverage(amounts: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    cash_available = (
        amounts["operating_cash_flow"]
        + abs(amounts["interest_paid"])
        - abs(amounts["maintenance_spending"])
    )
    payments_due = abs(amounts["principal_due"]) + abs(amounts["interest_due"])
    return cash_available, payments_due


# The same as above, with the new loan's payments added.
def debt_service_coverage_with_new_loan(
    amounts: dict[str, Decimal],
) -> tuple[Decimal, Decimal]:
    cash_available, payments_due = debt_service_coverage(amounts)
    return cash_available, payments_due + amounts["new_loan_payments"]


def current_ratio(amounts: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    return amounts["total_current_assets"], amounts["total_current_liabilities"]


def overdue_share(amounts: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    return amounts["receivables_over_60_days_late"], amounts["trade_receivables"]


def debt_to_equity(amounts: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    total_debt = amounts["short_term_debt"] + amounts["long_term_debt"]
    return total_debt, amounts["total_equity"]


def net_profit_margin(amounts: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    return amounts["net_profit"], amounts["revenue"]


# Everything we need to know about one ratio.
@dataclass
class RatioRule:
    name: str
    question: str
    formula: str  # Only shown on the screen.
    unit: str  # "times" or "percent".
    needs: list[str]  # The figures this ratio uses.
    top_and_bottom: Callable  # One of the functions above.
    # A result below the minimum or above the maximum needs review.
    minimum: Decimal | None = None
    maximum: Decimal | None = None


# To add a new ratio, write its function above and add its rule here.
RATIOS = [
    RatioRule(
        name="debt_service_coverage",
        question="Can it pay its loan payments?",
        formula="(Operating cash flow + interest paid − maintenance spending) ÷ "
        "(principal due + interest due)",
        unit="times",
        needs=[
            "operating_cash_flow",
            "interest_paid",
            "maintenance_spending",
            "principal_due",
            "interest_due",
        ],
        top_and_bottom=debt_service_coverage,
        minimum=Decimal("1.25"),
    ),
    RatioRule(
        name="debt_service_coverage_with_new_loan",
        question="Can it also pay the new loan?",
        formula="(Operating cash flow + interest paid − maintenance spending) ÷ "
        "(principal due + interest due + new loan payments in the first year)",
        unit="times",
        needs=[
            "operating_cash_flow",
            "interest_paid",
            "maintenance_spending",
            "principal_due",
            "interest_due",
            "new_loan_payments",
        ],
        top_and_bottom=debt_service_coverage_with_new_loan,
        minimum=Decimal("1.25"),
    ),
    RatioRule(
        name="current_ratio",
        question="Can it pay its bills over the next year?",
        formula="Total current assets ÷ total current liabilities",
        unit="times",
        needs=["total_current_assets", "total_current_liabilities"],
        top_and_bottom=current_ratio,
        minimum=Decimal("1.20"),
    ),
    RatioRule(
        name="overdue_share",
        question="Are its customers paying late?",
        formula="Receivables more than 60 days late ÷ trade receivables",
        unit="percent",
        needs=["receivables_over_60_days_late", "trade_receivables"],
        top_and_bottom=overdue_share,
        maximum=Decimal("10"),
    ),
    RatioRule(
        name="debt_to_equity",
        question="Does it depend heavily on loans?",
        formula="(Short-term debt + long-term debt) ÷ total equity",
        unit="times",
        needs=["short_term_debt", "long_term_debt", "total_equity"],
        top_and_bottom=debt_to_equity,
        maximum=Decimal("2.00"),
    ),
    RatioRule(
        name="net_profit_margin",
        question="Does it make a profit on its sales?",
        formula="Net profit ÷ revenue",
        unit="percent",
        needs=["net_profit", "revenue"],
        top_and_bottom=net_profit_margin,
        minimum=Decimal("5"),
    ),
]
