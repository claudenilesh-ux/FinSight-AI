# Recognises plain questions that a ratio answers without naming it (spec 18), such as
# "Are its customers paying late?" for the overdue share. They include the questions the
# results table shows next to each ratio (calculations/ratio_rules.py). "Can it pay back
# the loan?" has its own file, repayment.py.
#
# The patterns describe whole questions (see sentence_patterns.py), so "Which customers
# pay late?" and "Is the bank profitable?" search the documents.

from rag.sentence_patterns import fits

PLAIN_PATTERNS = {
    "overdue_share": [
        "are {customers} paying [their (bills|invoices)] {late}",
        "do {customers} pay [their (bills|invoices)] {late}",
        "are {customers} late [payers|in paying|with [their] payments]",
        "are [{own}] [trade] receivables (late|overdue)",
    ],
    "current_ratio": [
        "(can|could|will|would) {company} [be able to] {often} (pay|cover|meet|settle) [all] "
        "[{own}] (bills|obligations|current liabilities|"
        "short term (bills|debts|liabilities|obligations)) "
        "[(over|in|within|for) the next (year|twelve months|12 months)] [on time]",
    ],
    "debt_to_equity": [
        "(does {company}|do they) (depend|rely) [too|very] [heavily|much|a lot] on [its|their] "
        "(loans|debt|debts|borrowing|borrowings|borrowed money)",
        "is {company} [too|very|heavily] (dependent|reliant) on [its|their] "
        "(loans|debt|debts|borrowing|borrowings|borrowed money)",
        "(does {company}|do they) have too (much debt|many loans)",
        "is {company} [too] (heavily|deeply) in debt",
    ],
    "net_profit_margin": [
        "(does {company}|do they) make [a|any] (profit|money|loss) [on (its|their) sales]",
        "is {company} making [a|any] (profit|money|loss) [on (its|their) sales]",
        "is {company} profitable",
    ],
}


# Every pattern, for the spelling repair.
def all_plain_patterns() -> list[str]:
    found = []
    for patterns in PLAIN_PATTERNS.values():
        found.extend(patterns)
    return found


# The ratio that answers the question, or None.
def plain_ratio(question: str, company_name: str = "") -> str | None:
    for ratio_name, patterns in PLAIN_PATTERNS.items():
        if fits(question, patterns, company_name):
            return ratio_name
    return None
