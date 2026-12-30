# Answers about the loan request, built by Python from the saved case (spec 18).
# Every sentence cites citation 1, the case itself. No model is asked.

from datetime import UTC

from ai.explanations import format_amount
from database.tables import CaseRow
from validations.ask import AnswerSentenceOut, Citation


def date_sentences(case: CaseRow) -> list[str]:
    created = case.created_at.astimezone(UTC)
    # "26 December 2026", without a zero before a single digit.
    day = f"{created.day} {created.strftime('%B %Y')}"
    return [
        f"This case was created in FinSight on {day} (UTC).",
        "FinSight does not store the day when the company sent its request.",
    ]


def amount_sentence(case: CaseRow) -> str:
    return f"The requested loan is {case.currency} {format_amount(case.requested_amount)}."


# Old cases have no term and no rate: say so, never "0 months".
def term_sentence(case: CaseRow) -> str:
    if case.loan_months is None:
        return "The requested term is not stored for this case."
    if case.loan_months == 1:
        return "The requested term is 1 month."
    return f"The requested term is {case.loan_months} months."


def rate_sentence(case: CaseRow) -> str:
    if case.interest_rate is None:
        return "The interest rate of the requested loan is not stored for this case."
    return f"The interest rate of the requested loan is {case.interest_rate}% a year."


# The sentences for the facts asked (rag/case_questions.py, CASE_FACTS) and the citation.
def case_answer(
    case: CaseRow, facts: list[str]
) -> tuple[list[AnswerSentenceOut], list[Citation]]:
    texts = []
    for fact in facts:
        if fact == "company":
            texts.append(f"The loan request is from {case.company_name}.")
        elif fact == "date":
            texts.extend(date_sentences(case))
        elif fact == "amount":
            texts.append(amount_sentence(case))
        elif fact == "term":
            texts.append(term_sentence(case))
        elif fact == "rate":
            texts.append(rate_sentence(case))

    sentences = []
    for text in texts:
        sentences.append(AnswerSentenceOut(text=text, citations=[1]))
    return sentences, [Citation(number=1, kind="case")]
