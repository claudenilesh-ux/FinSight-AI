# Decides who answers a question (spec 06, R3): no model, only fixed word lists.
#
#   "decision"   the question asks for a credit decision: nobody answers it (a person decides)
#   "ratio"      the question names a ratio and no document word: the Python engine
#                answers, never a model. "Can it pay back the loan?" names no ratio but
#                is answered by debt service coverage (see repayment.py)
#   "case"       the question asks about the loan request itself (case_questions.py)
#   "documents"  everything else: search the case's documents and let the model answer
#
# A keyword table is sometimes wrong, but always in the same way, and every alias has
# its own test. A model could replace it later behind route_question().

import re
from dataclasses import dataclass, field

from ai.words import decision_words_in
from calculations.ratio_rules import RATIOS
from rag.case_questions import case_facts_asked
from rag.plain_questions import plain_ratio
from rag.repayment import DSCR, DSCR_WITH_NEW_LOAN, is_repayment_question, repayment_ratios
from rag.sentence_patterns import words_of
from rag.spelling import repair_spelling

# The words that name each ratio, written after normalise(): lower case, single spaces.
# Changed after the second PR 8 review (2026-12-22): the overdue share is named only by
# share or percentage wording, so "overdue receivables amount" searches the documents.
RATIO_ALIASES = {
    "debt_service_coverage": ["dscr", "debt service coverage", "debt service cover"],
    "current_ratio": ["current ratio"],
    "overdue_share": [
        "overdue share",
        "share of overdue",
        "overdue percentage",
        "percentage of overdue",
    ],
    "debt_to_equity": ["debt to equity", "gearing"],
    "net_profit_margin": ["net profit margin", "profit margin", "net margin"],
}

# An alias right after one of these words names another measure, not the engine's ratio:
# "gross profit margin" is not the net profit margin.
QUALIFIER_WORDS = ["gross", "operating", "ebitda", "ebit"]

# A question with one of these words asks about the documents, even when it names a
# ratio: "What minimum DSCR does the bank covenant require?" asks for the covenant text,
# not for the engine's value. Whole words only.
DOCUMENT_WORDS = [
    "covenant",
    "covenants",
    "require",
    "requires",
    "required",
    "requirement",
    "requirements",
    "bank",
    "facility",
    "facilities",
    "agreement",
    "agreements",
    "note",
    "notes",
    "says",
    "state",
    "states",
]

# A DSCR alias together with one of these means the DSCR with the new loan.
NEW_LOAN_WORDS = ["new loan", "requested loan"]


@dataclass
class Route:
    kind: str  # "decision", "ratio", "case" or "documents"
    ratios: list[str] = field(default_factory=list)
    # True for "Can it pay back the loan?": the answer then says what the ratios do not show.
    repayment: bool = False
    # True for a plain question such as "Are its customers paying late?": the answer then
    # also gives the amounts the ratio is calculated from.
    amounts: bool = False
    # For "case": the facts asked for, such as "date".
    facts: list[str] = field(default_factory=list)
    # The question with its spelling repaired, when only that made it understood.
    read_as: str | None = None


# Lower case; "-", "_" and "/" become spaces; every run of spaces becomes one space.
# So "Debt-to-Equity", "debt_to_equity" and "Debt  to equity" all read "debt to equity".
def normalise(question: str) -> str:
    text = question.lower()
    for character in ("-", "_", "/"):
        text = text.replace(character, " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


# True when the phrase is in the text as whole words.
def has_phrase(text: str, phrase: str) -> bool:
    pattern = r"\b" + re.escape(phrase) + r"\b"
    return re.search(pattern, text) is not None


# True when any of the phrases is in the text as whole words.
def has_any_phrase(text: str, phrases: list[str]) -> bool:
    for phrase in phrases:
        if has_phrase(text, phrase):
            return True
    return False


# The last word of the text before position `start`, or "" when there is none.
def word_before(text: str, start: int) -> str:
    words = text[:start].split()
    if not words:
        return ""
    return words[-1]


# True when the alias is in the text as whole words at least once without a qualifier
# word (QUALIFIER_WORDS) right before it.
def has_alias(text: str, alias: str) -> bool:
    pattern = r"\b" + re.escape(alias) + r"\b"
    for match in re.finditer(pattern, text):
        if word_before(text, match.start()) not in QUALIFIER_WORDS:
            return True
    return False


# The aliases found in a normalised text, in the order of RATIO_ALIASES.
# The answer checks use this too, to name the ratio a sentence states a value for.
def aliases_found(text: str) -> list[str]:
    found = []
    for aliases in RATIO_ALIASES.values():
        for alias in aliases:
            if has_alias(text, alias):
                found.append(alias)
    return found


# True when the normalised question has a word of DOCUMENT_WORDS.
def has_document_word(text: str) -> bool:
    return has_any_phrase(text, DOCUMENT_WORDS)


# The ratios a normalised question names, in the order of RATIOS.
def ratios_named(text: str) -> list[str]:
    found = set()
    for ratio_name, aliases in RATIO_ALIASES.items():
        for alias in aliases:
            if has_alias(text, alias):
                found.add(ratio_name)

    # "DSCR with the new loan" is its own ratio, and then not the plain DSCR.
    if DSCR in found and has_any_phrase(text, NEW_LOAN_WORDS):
        found.remove(DSCR)
        found.add(DSCR_WITH_NEW_LOAN)

    ordered = []
    for rule in RATIOS:
        if rule.name in found:
            ordered.append(rule.name)
    return ordered


# The words of the ratio names, for the spelling repair.
def ratio_name_words() -> list[str]:
    words = []
    for aliases in RATIO_ALIASES.values():
        for alias in aliases:
            words.extend(alias.split())
    return words


# The company name lets "Can Dubai Star repay the loan?" count as a question about the
# case's own company.
def route_as_written(question: str, company_name: str) -> Route:
    text = normalise(question)
    # Decision words come first: "Is the DSCR good enough to approve?" is a decision.
    if decision_words_in(text):
        return Route(kind="decision", ratios=[])
    # Before the document words, because "Can it repay the bank loan?" is not about a text.
    # The whole question must fit, so "Which bank must it repay?" is not one.
    if is_repayment_question(question, company_name):
        return Route(kind="ratio", ratios=repayment_ratios(question), repayment=True)
    ratio_name = plain_ratio(question, company_name)
    if ratio_name is not None:
        return Route(kind="ratio", ratios=[ratio_name], amounts=True)
    facts = case_facts_asked(question, company_name)
    if facts:
        return Route(kind="case", facts=facts)
    # A question about what the documents say goes to the documents, even with a ratio.
    if has_document_word(text):
        return Route(kind="documents", ratios=[])
    ratios = ratios_named(text)
    if ratios:
        return Route(kind="ratio", ratios=ratios)
    return Route(kind="documents", ratios=[])


# Routes the question as it is written. Only when that finds nothing better than the
# documents, it tries again with small spelling mistakes repaired. A question that still
# goes to the documents is searched exactly as the analyst wrote it.
def route_question(question: str, company_name: str = "") -> Route:
    route = route_as_written(question, company_name)
    if route.kind != "documents":
        return route
    kept_words = DOCUMENT_WORDS + QUALIFIER_WORDS + words_of(company_name)
    repaired = repair_spelling(question, ratio_name_words(), kept_words)
    if repaired == question:
        return route
    repaired_route = route_as_written(repaired, company_name)
    if repaired_route.kind == "documents":
        return route
    repaired_route.read_as = repaired
    return repaired_route
