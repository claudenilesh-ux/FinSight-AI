"""Plain questions for four ratios, questions about the loan request, and spelling (spec 18)."""

import time

import pytest

from calculations.ratio_rules import RATIOS
from rag.case_questions import CASE_FACTS
from rag.routing import ratio_name_words, route_question
from rag.spelling import REAL_WORDS, intended_word, is_one_step_away, spelling_targets

NAME = "Dubai Star Trading LLC"


def route_of(question: str):
    return route_question(question, NAME)


# ---------- Plain questions for a ratio ----------


@pytest.mark.parametrize("rule", RATIOS, ids=lambda rule: rule.name)
def test_the_question_shown_next_to_each_ratio_gets_that_ratio(rule):
    route = route_of(rule.question)
    assert route.kind == "ratio"
    assert rule.name in route.ratios


@pytest.mark.parametrize(
    ("question", "ratio"),
    [
        ("Do customers pay on time?", "overdue_share"),
        ("Are the receivables overdue?", "overdue_share"),
        ("Can the company meet its obligations?", "current_ratio"),
        ("Does it have too much debt?", "debt_to_equity"),
        ("Is it heavily in debt?", "debt_to_equity"),
        ("Is the company profitable?", "net_profit_margin"),
        ("Is it making a loss?", "net_profit_margin"),
        ("Is Dubai Star making money?", "net_profit_margin"),
    ],
)
def test_other_wordings(question, ratio):
    route = route_of(question)
    assert route.ratios == [ratio]
    assert route.amounts is True


@pytest.mark.parametrize(
    "question",
    [
        "Which customers pay late?",
        "How many customers pay late?",
        "What risks come from customers not paying?",
        "How much debt does it have?",
        "How much profit did it make?",
        "Do its customers make a profit?",
        "Does it make less profit?",
        "Can its customers pay their bills?",
        "Is debt high?",
        "What are the bills of the bank?",
        "Is the company paying late?",
        # Somebody else, or the other way round (build verifier, 2026-12-30).
        "Does the company pay its customers late?",
        "Is the company late paying its customers?",
        "Are customers being paid on time?",
        "Can the bank pay its bills?",
        "Is the bank profitable?",
        "Is it profitable for the bank?",
        "Are the bank's customers paying late?",
        "Does the bank rely heavily on debt?",
        # The loan asked for is not in debt to equity.
        "Is this loan too much for the business?",
        "Does the business depend on this loan?",
        # Another time.
        "Are its customers paying late next year?",
        "Did it make a loss?",
    ],
)
def test_look_alikes_search_the_documents(question):
    assert route_of(question).kind == "documents"


def test_a_client_can_be_the_company_but_clients_are_customers():
    assert route_of("Can the client pay its bills?").ratios == ["current_ratio"]
    assert route_of("Do its clients pay late?").ratios == ["overdue_share"]


# ---------- Questions about the loan request ----------


@pytest.mark.parametrize(
    ("question", "facts"),
    [
        ("When did this loan request come?", ["date"]),
        ("When was the loan requested?", ["date"]),
        ("What is the loan request date?", ["date"]),
        ("When was the case created?", ["date"]),
        ("When did Dubai Star apply for the loan?", ["date"]),
        ("How much did the company ask for?", ["amount"]),
        ("How large is the new loan?", ["amount"]),
        ("How long is the requested loan?", ["term"]),
        ("How many months is this loan?", ["term"]),
        ("What is the interest rate of the new loan?", ["rate"]),
        ("What are the terms of the new loan?", ["amount", "term", "rate"]),
        ("Who asked for this loan?", ["company"]),
        ("Which company requested the loan?", ["company"]),
        ("What is the loan request?", CASE_FACTS),
        ("Tell me about this loan", CASE_FACTS),
    ],
)
def test_loan_request_questions(question, facts):
    route = route_of(question)
    assert route.kind == "case"
    assert route.facts == facts
    assert route.read_as is None


@pytest.mark.parametrize(
    "question",
    [
        "When was the bank loan received?",
        "When did it receive the loan?",
        "When is the loan due?",
        "When will the new loan be disbursed?",
        "Why was the loan requested?",
        "What is this loan for?",
        "Which bank asked for the loan?",
        "What did the bank request?",
        "How much did customers ask for?",
        "How much interest is on the new loan?",
        "What is the monthly payment of the new loan?",
        "What is the interest rate of the loan?",
        "What is the date of the audit request?",
        "When did Al Noor apply for the loan?",
        # About the company or the paying out, not the request (build verifier, 2026-12-30).
        "How big is the company that requested the loan?",
        "What does the company that applied make?",
        "How much of the new loan has it received?",
        "When was the new loan received?",
        "Who received the loan request?",
        "Who is this loan from?",
        "When was the company that requested the loan created?",
        "What is the loan request code?",
        "How many teams requested the loan?",
        "How many years has the company requested loans?",
        "How much is the new loan a year?",
    ],
)
def test_other_loan_questions_search_the_documents(question):
    assert route_of(question).kind == "documents"


def test_a_decision_about_the_request_is_refused():
    assert route_of("When was this loan request approved?").kind == "decision"


# ---------- Spelling ----------


@pytest.mark.parametrize(
    ("question", "kind", "read_as"),
    [
        ("when this load request came?", "case", "when this loan request came?"),
        ("What is the intrest rate of the new loan?", "case", "What is the interest rate of the new loan?"),
        ("Can it repya the laon?", "ratio", "Can it repay the loan?"),
        ("What is the curent ratio?", "ratio", "What is the current ratio?"),
        ("Are its costumers paying late?", "ratio", "Are its customers paying late?"),
        ("Is this load approved?", "decision", "Is this loan approved?"),
        ("Is this loan aproved?", "decision", "Is this loan approved?"),
    ],
)
def test_a_small_mistake_is_repaired_and_named(question, kind, read_as):
    route = route_of(question)
    assert route.kind == kind
    assert route.read_as == read_as


@pytest.mark.parametrize(
    "question",
    [
        # Still a question for the documents: searched as it was written.
        "What covenent must the company meet?",
        "Who is the audtor?",
        # Real words, plurals and other people are not mistakes.
        "Can the team repay the loan?",
        "Can its borrowers repay the loan?",
        "What were the profit margins?",
        "How much did the Grand hotel loan cost?",
        "Can it repay the loan later?",
    ],
)
def test_other_words_are_never_changed(question):
    route = route_of(question)
    assert route.kind == "documents"
    assert route.read_as is None


def test_the_company_name_and_numbers_stay():
    route = route_question("Can Lown Trading repya the loan in 36 months?", "Lown Trading")
    assert route.read_as == "Can Lown Trading repay the loan in 36 months?"


def test_a_word_of_the_name_that_means_somebody_else_does_not_count():
    question = "Is the bank profitable?"
    assert route_question(question, "Gulf Bank Supplies").kind == "documents"
    assert route_question("Is Gulf Bank Supplies profitable?", "Gulf Bank Supplies").amounts


def test_a_long_question_and_a_long_name_are_routed_quickly():
    started = time.monotonic()
    route_question("can it pay the loan of " + "1 " * 230, "a b c d e f g h " * 12)
    route_question("please " * 70, "a b c d e f g h " * 12)
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("word", REAL_WORDS)
def test_each_real_word_stays(word):
    targets = spelling_targets(ratio_name_words())
    assert intended_word(word, targets) is None


@pytest.mark.parametrize(
    ("first", "second", "answer"),
    [
        ("load", "loan", True),
        ("laon", "loan", True),
        ("lon", "loan", True),
        ("loaan", "loan", True),
        ("costumers", "customers", True),
        ("naol", "loan", False),
        ("loan", "loan", False),
        ("lead", "loan", False),
        ("lo", "loan", False),
    ],
)
def test_one_step_away(first, second, answer):
    assert is_one_step_away(first, second) is answer
