# Recognises the question "can the company pay back the loan?", in many wordings.
#
# The Python engine answers it with debt service coverage (rag/ratio_answers.py), never a
# model. A value next to its sample limit is not a yes or a no: a person decides.
#
# The patterns describe whole questions (see sentence_patterns.py), so "which bank must it
# repay?", "can its customers repay?" and "can it repay early?" search the documents.

from rag.sentence_patterns import fits, words_of

REPAYMENT_PATTERNS = [
    # "Can it pay back the loan within 36 months?", "Will it be able to repay?"
    "(can|could|will|would) {company} [be able to|afford to] {pay_loan} {in_time}",
    "is {company} able to {pay_loan} {in_time}",
    "are they able to {pay_loan} {in_time}",
    # "Is there enough cash to cover the debt?"
    "(is there|does {company} have|do they have|does {company} generate) enough "
    "(cash [flow]|money) to {pay_loan} {in_time}",
    "does {company} have the (ability|capacity|cash|money) to {pay_loan} {in_time}",
    # "What is its ability to repay the loan?", "What is its repayment capacity?"
    "what is {own} (ability|capacity) to {pay_loan} {in_time}",
    "what is {own} [loan] repayment (ability|capacity)",
    # "Can the loan be repaid in three years?"
    "(can|could|will|would) {loan} be (repaid|paid [back|off]) {in_time}",
    "is {loan} affordable [for {company}]",
]

NEW_LOAN_ONLY_WORDS = ["new", "requested"]
OLD_LOAN_ONLY_WORDS = ["existing", "current"]

DSCR = "debt_service_coverage"
DSCR_WITH_NEW_LOAN = "debt_service_coverage_with_new_loan"


def has_one_of(words: list[str], wanted: list[str]) -> bool:
    for word in words:
        if word in wanted:
            return True
    return False


# True when the question asks whether the case's company can pay its loans.
def is_repayment_question(question: str, company_name: str = "") -> bool:
    return fits(question, REPAYMENT_PATTERNS, company_name)


# The ratios that answer: with the new loan, without it, or both when the question does
# not say which loan it means.
def repayment_ratios(question: str) -> list[str]:
    words = words_of(question)
    asks_new = has_one_of(words, NEW_LOAN_ONLY_WORDS)
    asks_old = has_one_of(words, OLD_LOAN_ONLY_WORDS)
    if asks_new and not asks_old:
        return [DSCR_WITH_NEW_LOAN]
    if asks_old and not asks_new:
        return [DSCR]
    return [DSCR, DSCR_WITH_NEW_LOAN]
