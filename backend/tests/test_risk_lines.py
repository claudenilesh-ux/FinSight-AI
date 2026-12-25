"""The fixed words that stop a false "no credit risks" (agents/risk_lines.py)."""

import pytest

from agents.risk_lines import MOST_LINES_PER_PAGE, is_risk_line, risk_lines_of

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
