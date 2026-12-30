""" "Can it pay back the loan?" goes to debt service coverage, look-alikes to the documents."""

import pytest

from rag.repayment import DSCR, DSCR_WITH_NEW_LOAN
from rag.routing import route_question

NAME = "Dubai Star Trading LLC"
BOTH = [DSCR, DSCR_WITH_NEW_LOAN]


def check_repayment(question: str, ratios: list[str]) -> None:
    route = route_question(question, NAME)
    assert route.kind == "ratio"
    assert route.repayment is True
    assert route.ratios == ratios


@pytest.mark.parametrize(
    "question",
    [
        "Can it pay back loan withing 36 months?",  # as typed by the user
        "Can it pay back the loan within 36 months?",
        "CAN IT PAY-BACK THE LOAN?",
        "Can it pay its loan payments?",
        "Can the company repay in three years?",
        "Will they be able to repay the loan?",
        "Can the loan be repaid?",
        "Is there enough cash to cover the debt?",
        "Does the company have enough cash flow to service its debts?",
        "What is its ability to repay the loan?",
        "What is the company's repayment capacity?",
        "Is the loan affordable?",
        "Can it pay back AED 250,000?",
        "Can it repay the bank loan?",
        "Can the bank loan be repaid?",
        "Can it repay the bank?",
        "Can Dubai Star repay the loan?",
        "Will Dubai Star Trading LLC pay back the loan?",
    ],
)
def test_repayment_questions_get_both_ratios(question):
    check_repayment(question, BOTH)


@pytest.mark.parametrize("word", ["new", "requested"])
def test_the_new_loan_gets_only_its_own_ratio(word):
    check_repayment(f"Can the company also pay the {word} loan?", [DSCR_WITH_NEW_LOAN])


@pytest.mark.parametrize("word", ["existing", "current"])
def test_the_loans_it_has_get_only_the_plain_ratio(word):
    check_repayment(f"Can it repay its {word} loans?", [DSCR])


def test_new_and_existing_loans_get_both():
    check_repayment("Can it repay its existing debts and the new loan?", BOTH)


@pytest.mark.parametrize("word", ["can", "could", "will", "would"])
def test_each_ability_word(word):
    check_repayment(f"{word} it repay the loan?", BOTH)


@pytest.mark.parametrize(
    "verb", ["pay", "pay back", "pay off", "repay", "service", "cover", "meet", "afford", "settle"]
)
def test_each_paying_verb(verb):
    check_repayment(f"Can it {verb} the loan?", BOTH)


@pytest.mark.parametrize(
    "thing",
    [
        "loan", "loans", "debt", "debts", "borrowing", "borrowings", "facility", "facilities",
        "instalments", "installments", "repayments", "loan amount", "loan of AED 250,000",
    ],
)  # fmt: skip
def test_each_word_for_the_loan(thing):
    check_repayment(f"Can it pay the {thing}?", BOTH)


@pytest.mark.parametrize(
    "company",
    [
        "it", "they", "the company", "the business", "this borrower", "the firm", "the client",
        "our applicant", "Dubai", "Star Trading",
    ],
)  # fmt: skip
def test_each_word_for_the_company(company):
    check_repayment(f"Can {company} repay the loan?", BOTH)


@pytest.mark.parametrize(
    "ending",
    [
        "in full", "on time", "over its full term", "every month", "in five years",
        "from its operating cash flow", "within the next 12 months", "or not",
    ],
)  # fmt: skip
def test_each_ending(ending):
    check_repayment(f"Can it repay the loan {ending}?", BOTH)


@pytest.mark.parametrize(
    "question",
    [
        # Another question word.
        "Which bank must it repay?",
        "Which loan can it repay?",
        "When will it repay the loan?",
        "How will it repay the loan?",
        "Who can repay the loan?",
        "What will it repay?",
        "Why can it not repay the loan?",
        # Somebody else pays.
        "Can its customers pay their debts?",
        "Can the managing partner repay the loan?",
        "Can Star Logistics repay the loan?",
        "Can the bank pay back the loan?",
        "Will the bank repay the debt?",
        "Can you pay back the loan?",
        # The order of the words counts.
        "Is the loan enough to pay its debts?",
        "Can the loan pay its debts?",
        "Will the loan be paid to the business?",
        "Can it pay a loan to the bank?",
        "Will the new loan repay the existing debt?",
        # The loan is what pays, or is not paid.
        "Is the facility enough to cover its payments?",
        "Will the facility cover the next year?",
        "Can شركة النور repay the loan?",
        # A condition the ratio does not answer.
        "Can it repay the loan early?",
        "Can it repay the loan if sales fall?",
        "Can it repay without the guarantee?",
        # About the text of the documents.
        "Can it repay the loan early under the agreement?",
        "What security did the bank take for the loan?",
        # No loan, or no ability.
        "Can it pay salaries?",
        "Can it pay dividends?",
        "Did it repay the loan?",
        "How large is the loan?",
        "Will the loan repayment be monthly?",
    ],
)
def test_look_alikes_search_the_documents(question):
    route = route_question(question, NAME)
    assert route.kind == "documents"
    assert route.repayment is False


def test_a_company_name_counts_only_for_its_own_case():
    question = "Can Dubai Star repay the loan?"
    assert route_question(question, "Al Noor Foods").kind == "documents"
    assert route_question(question).kind == "documents"


def test_a_decision_question_is_still_refused():
    assert route_question("Can it repay, or should we reject the loan?").kind == "decision"
    assert route_question("Can it repay so we can approve the loan?").kind == "decision"


def test_a_named_ratio_is_no_repayment_question():
    route = route_question("What is the DSCR with the new loan?")
    assert route.ratios == [DSCR_WITH_NEW_LOAN]
    assert route.repayment is False
