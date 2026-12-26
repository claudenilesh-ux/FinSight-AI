"""The fixed words that stop a false "no credit risks" (agents/risk_lines.py)."""

import pytest

from agents.risk_lines import MOST_LINES_PER_PAGE, is_about_late_payments, is_risk_line, risk_lines_of

RISK_LINES = [
    "The line is secured by an assignment of receivables.",
    "The loan is secured on the warehouse.",
    "A personal guarantee of the owner was given.",
    "The owner guaranteed the loan.",
    "The owner is a guarantor.",
    "Inventory is pledged to the bank.",
    "The building is mortgaged.",
    "Cash held as collateral",
    "The bank has a lien on the vehicles.",
    "The covenant is tested once a year.",
    "More than 60 days past due          48,000",
    "More than 60 days past-due          48,000",
    "Overdue receivables 5,000",
    "Interest in arrears",
    "Late payments rose during the year.",
    "Two customers paid late.",
    "The company defaulted on a loan.",
    "A supplier disputes an invoice.",
    "There is litigation with a contractor.",
    "A lawsuit was filed in May.",
    "A legal claim was received.",
    "The company breached its loan terms.",
    "A material uncertainty exists.",
    "This casts significant doubt on the future.",
    "The auditor reported a material weakness.",
    "The auditor gave a qualified opinion.",
    "A customer became insolvent.",
    "A customer went bankrupt.",
    "The five largest customers owe 46% of the amounts due.",
    "OVERDUE   RECEIVABLES 5,000",
    "More than 60 days past due   0   48,000",
    "More than 60 days past due   48,000   -",
    "Note 5. The bank loan is secured by a mortgage over the warehouse.",
    "5. The covenant is tested once a year.",
    "Guarantees 75,000",
]

PLAIN_LINES = [
    "",
    "Short-term loan 180,000",
    "Finance costs (90,000)",
    "Unsecured bank loan 200,000",
    "Amounts due from customers 420,000",
    "Note 5. Bank facilities and covenants",
    "More than 60 days past due   0",
    "More than 60 days past due   0.00   0",
    "More than 60 days past due   -",
    "Client list",
    "Overdue receivables 0",
    "Overdue receivables   AED 0   AED 0",
    "Overdue receivables -",
    "Past due more than 90 days 0",
    "Guarantees: none",
    "5. Bank facilities and covenants",
    "Contingent liabilities and guarantees",
]


@pytest.mark.parametrize("line", RISK_LINES)
def test_a_risk_line_is_found(line):
    assert is_risk_line(line)


@pytest.mark.parametrize("line", PLAIN_LINES)
def test_a_plain_line_is_not_a_risk_line(line):
    assert not is_risk_line(line)


def test_a_page_gives_only_a_few_lines():
    page = "Overdue   1,000\nPlain line\n" * 5
    assert risk_lines_of(page) == ["Overdue 1,000"] * MOST_LINES_PER_PAGE


@pytest.mark.parametrize(
    "page, line",
    [
        ("The loan is secured\nby the company's stock.", "The loan is secured by the company's stock."),
        ("Payments past\n\ndue 5,000", "Payments past due 5,000"),
    ],
)
def test_a_risk_phrase_over_two_lines_is_found(page, line):
    assert risk_lines_of(page) == [line]


# The third risk line of a page, but the only one about late payments.
def test_a_late_payment_line_is_kept_before_others():
    page = (
        "The loan is secured by stock.\n"
        "A guarantee was given by the owner.\n"
        "Receivables of 48,000 are past due."
    )
    assert risk_lines_of(page) == [
        "The loan is secured by stock.",
        "Receivables of 48,000 are past due.",
    ]


# The amount of the next row does not make a zero row a risk.
def test_two_plain_rows_are_not_joined():
    assert risk_lines_of("Overdue receivables 0\nShort-term loan 180,000") == []


# Each late payment word, and other risks that are not about late payments.
@pytest.mark.parametrize(
    "line, late",
    [
        ("More than 60 days past due 48,000", True),
        ("More than sixty days past-due", True),
        ("Overdue receivables", True),
        ("The loan is in arrears", True),
        ("A late payment was reported", True),
        ("Late payments of the largest customer", True),
        ("Rent was paid late", True),
        ("The customer pays late", True),
        ("They are paying late", True),
        ("The line is secured by stock", False),
        ("The five largest customers owe forty-six percent", False),
        ("The amounts due from customers", False),
    ],
)
def test_a_line_about_late_payments(line, late):
    assert is_about_late_payments(line) is late
