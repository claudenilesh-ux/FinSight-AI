# Recognises questions about the loan request of the case itself: when it came, how much,
# how long, at what rate and from whom (spec 18). These facts are on the case, not in the
# documents, so Python answers them (rag/case_answers.py) and no model is asked.
#
# The patterns describe whole questions (see sentence_patterns.py), so "When was the new
# loan received?" and "Why was the loan requested?" search the documents. A question about
# "the loan" that does not name the request may mean a loan the company already has, so it
# searches the documents too.

from rag.sentence_patterns import fits

# What can be asked, in the order of the answer's sentences.
CASE_FACTS = ["company", "date", "amount", "term", "rate"]

# Each pattern list with the facts it asks for.
CASE_PATTERNS = [
    (
        ["date"],
        [
            # "when this loan request came?"
            "when [did|was|has] {request} (come|came|arrive|arrived|received|made|sent|submitted|"
            "created) [in]",
            "when was [the|this] [new] loan requested",
            "when did {company} {asked} [the|this|a] [new] loan",
            "when did {company} apply",
            "when was (the|this) case (created|opened)",
            "[what (is|was)] [the] (date|day) of {request}",
            "[what (is|was)] {request} date",
            "[on] (what|which) (date|day) did {request} (come|arrive) [in]",
        ],
    ),
    (
        ["amount"],
        [
            "how much [loan|money] (did|does|has|is) {company} {asked}",
            "how much [loan|money] (is|was) requested",
            "how (much|large|big) is ({new_loan}|{request})",
            "[what is] the (amount|size) of ({new_loan}|{request})",
            "[what is] the requested [loan] amount",
            "[what is] the [new] loan amount requested",
        ],
    ),
    (
        ["term"],
        [
            "how long is {new_loan} [for]",
            "[for] how many (months|years) is {new_loan} [for]",
            "[what is] the (term|duration|length) of {new_loan}",
        ],
    ),
    (
        ["rate"],
        [
            "[what is] the [interest] rate (of|on|for) {new_loan}",
        ],
    ),
    (
        ["amount", "term", "rate"],
        [
            "[what are] the terms of ({new_loan}|{request})",
        ],
    ),
    (
        ["company"],
        [
            "(who|which company) [has|is] {asked} [the|this|a] [new] loan",
            "who (made|submitted) {request}",
            "who is the (borrower|applicant)",
        ],
    ),
    (
        CASE_FACTS,
        [
            "what is ({new_loan}|{request})",
            "[about] ({new_loan}|{request})",
            "[what (are|is)] the (details|summary) of ({new_loan}|{request})",
            "what did {company} {asked}",
        ],
    ),
]


# Every pattern, for the spelling repair.
def all_case_patterns() -> list[str]:
    found = []
    for _facts, patterns in CASE_PATTERNS:
        found.extend(patterns)
    return found


# The facts of the case that the question asks for, or an empty list when it is not a
# question about the loan request.
def case_facts_asked(question: str, company_name: str = "") -> list[str]:
    for facts, patterns in CASE_PATTERNS:
        if fits(question, patterns, company_name):
            return list(facts)
    return []
