# Recognises the question "can the company pay back the loan?", in many wordings.
#
# The Python engine answers it with debt service coverage (rag/ratio_answers.py), never a
# model. A value next to its sample limit is not a yes or a no: a person decides.
#
# A question counts only when EVERY word of it is known here. So a word that changes the
# question ("which bank must it repay?", "can its customers repay?", "can it repay
# early?") sends it to the documents, as before. The parts it must have:
#   1. a word that asks for an ability   "can", "will", "able", ...
#   2. a word for paying                 "pay", "repay", "afford", ...
#   3. what is paid                      "loan", "debt", ... ("repay" and "pay back" say it)

import re

from ai.words import NUMBER_WORDS

ABILITY_WORDS = [
    "can", "could", "will", "would", "able", "ability", "capable", "capacity", "enough",
    "afford", "affordable",
]  # fmt: skip

# What is paid comes after these ("pay the loan"), so "Will the facility cover the next
# year?" is not about paying a loan.
PAY_WORDS = ["pay", "paying", "service", "servicing", "afford", "cover", "meet", "settle"]

# What is paid can also come before these ("the loan can be paid").
PASSIVE_PAY_WORDS = ["paid", "affordable"]

# These say by themselves that borrowed money is paid back: "Can it repay in time?"
REPAY_WORDS = ["repay", "repaying", "repaid"]

LOAN_WORDS = [
    "loan", "loans", "debt", "debts", "borrowing", "borrowings", "facility", "facilities",
    "instalment", "instalments", "installment", "installments", "repayment", "repayments",
]  # fmt: skip

# Who pays. Anybody else ("its customers", "the owner") is not the company of the case.
COMPANY_WORDS = [
    "it", "they", "company", "business", "borrower", "firm", "client", "applicant",
]  # fmt: skip

# Words that do not change what is asked. "if", "early", "with", "how" and "which" are
# left out on purpose: they ask for something the ratio does not answer.
FILLER_WORDS = [
    "a", "aed", "all", "also", "amount", "an", "and", "any", "as", "back", "be", "both",
    "by", "cash", "comfortably", "current", "do", "does", "each", "easily", "every", "existing",
    "flow", "for", "from", "full", "fully", "generate", "have", "in", "interest", "is", "its",
    "monthly", "new", "next", "not", "of", "off", "on", "one", "or", "over", "payment",
    "payments", "please", "principal", "requested", "s", "still", "t", "term", "that", "the",
    "their", "there", "this", "time", "to", "too", "usd", "well", "within",
]  # fmt: skip

# "36 months", "three years". The word just before such a time may be any word, because
# it is often mistyped ("withing 36 months").
TIME_WORDS = ["month", "months", "year", "years"]

# "What is its ability to repay?" asks the same, but "What will it repay?" does not.
ABILITY_NOUNS = ["ability", "capacity"]

KNOWN_WORDS = set(
    ABILITY_WORDS
    + PAY_WORDS
    + PASSIVE_PAY_WORDS
    + REPAY_WORDS
    + LOAN_WORDS
    + COMPANY_WORDS
    + FILLER_WORDS
    + TIME_WORDS
    + NUMBER_WORDS
)

NEW_LOAN_ONLY_WORDS = ["new", "requested"]
OLD_LOAN_ONLY_WORDS = ["existing", "current"]

DSCR = "debt_service_coverage"
DSCR_WITH_NEW_LOAN = "debt_service_coverage_with_new_loan"


# The words of a text, lower case. \w also keeps letters of other alphabets, so a word
# in Arabic is an unknown word and is not skipped in silence.
def words_of(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def has_one_of(words: list[str], wanted: list[str]) -> bool:
    for word in words:
        if word in wanted:
            return True
    return False


def is_number(word: str) -> bool:
    return word.isdecimal() or word in NUMBER_WORDS or word == "one"


# True when a number and "months" or "years" come right after the word at `position`.
def is_before_a_time(words: list[str], position: int) -> bool:
    if position + 2 >= len(words):
        return False
    return is_number(words[position + 1]) and words[position + 2] in TIME_WORDS


# "bank" counts only as the lender: "the bank loan" or "repay the bank". In "Can the bank
# pay the loan?" the bank pays, not the company.
def is_lender(words: list[str], position: int) -> bool:
    if words[position] != "bank":
        return False
    if position + 1 < len(words) and words[position + 1] in LOAN_WORDS:
        return True
    return has_one_of(words[:position], PAY_WORDS + REPAY_WORDS)


# True when every word is known, is a number, or is part of the company's own name.
def only_known_words(words: list[str], name_words: list[str]) -> bool:
    for position, word in enumerate(words):
        if word in KNOWN_WORDS or word in name_words or is_number(word):
            continue
        if word == "what" and has_one_of(words, ABILITY_NOUNS):
            continue
        if is_lender(words, position):
            continue
        if is_before_a_time(words, position):
            continue
        return False
    return True


def asks_about_paying_a_loan(words: list[str]) -> bool:
    if has_one_of(words, REPAY_WORDS):
        return True
    # "What is its repayment capacity?"
    if "repayment" in words and has_one_of(words, ABILITY_NOUNS):
        return True
    if has_one_of(words, PASSIVE_PAY_WORDS) and has_one_of(words, LOAN_WORDS):
        return True
    for position, word in enumerate(words):
        if word in PAY_WORDS:
            return has_one_of(words[position + 1 :], LOAN_WORDS + ["back"])
    return False


# True when the question asks whether the case's company can pay its loans.
def is_repayment_question(question: str, company_name: str = "") -> bool:
    words = words_of(question)
    if not has_one_of(words, ABILITY_WORDS):
        return False
    if not asks_about_paying_a_loan(words):
        return False
    return only_known_words(words, words_of(company_name))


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
