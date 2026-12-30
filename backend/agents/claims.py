# Memo claims: the checks a drafted claim must pass, and how Python renders it (spec 07,
# R10 and R11).
#
# A claim is one memo sentence written as a TEMPLATE with placeholders, plus citations:
#   "Current ratio is {ratio:current_ratio}."   citing {"ratio": "current_ratio"}
# The model (or a person) never writes a number. Python refuses any digit in a template
# and fills every placeholder from the engine's results (hard rule 2).
#
# Placeholders, as {kind:name}:
#   {ratio:x}    the ratio's value             "1.89 times", "7.50%"
#   {limit:x}    the ratio's sample limit       "at least 1.25 times", "at most 10%"
#   {result:x}   the engine's comparison        "needs review", "within the limit"
#   {figure:x}   a found figure                 "AED 4,200,000.00"
#   {case:company_name}, {case:requested_amount}, {case:loan_months}
#
# check_section() returns every problem of a section, in a fixed order, as short fixed
# sentences. A problem never quotes document text or a template's words: only claim
# numbers, section titles, and kinds and names of the fixed lists below (RATIO_NAMES,
# FIGURE_PLACEHOLDERS, CASE_FIELDS, PLACEHOLDER_KINDS).

import re
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from agents.page_numbers import in_words, number_problem, without_page_numbers
from ai.explanations import describe_limit, describe_result, format_amount, with_unit
from ai.pii import personal_identifiers
from ai.words import (
    LETTERS_PATTERN,
    answer_decision_names,
    content_words,
    has_instruction,
    has_same_word,
    number_words_in,
    numeric_number_words,
    text_for_checks,
)
from calculations.ratio_rules import RATIOS
from pdf.figures import FIGURES
from rag.answer_checks import MIN_SUPPORT_SHARE
from validations.memos import (
    CaseCitationIn,
    CitationOut,
    ClaimIn,
    ClaimOut,
    DocumentCitationIn,
    RatioCitationIn,
    SectionIn,
    SectionOut,
)
from validations.results import Analysis, Figure, Ratio

SECTIONS = ["overview", "ratios", "document_findings"]
SECTION_TITLES = {
    "overview": "Overview",
    "ratios": "Ratios against sample limits",
    "document_findings": "From the documents",
}

# The one claim of "From the documents" when the risk analyst looked and found nothing.
# Python writes it (never a model), citing every page the risk analyst opened. It speaks
# only of what was read (a long page is cut), and the ratios may still need review.
NO_RISKS_TEMPLATE = (
    "The risk analyst found no credit risks in the parts of the documents that it read."
)

# Written after the amount of a figure that the analyst entered by hand (spec 17).
ENTERED_MARK = " (entered by the analyst)"

MOST_CLAIMS_PER_SECTION = 4
MOST_TEMPLATE_CHARACTERS = 300
MOST_CITATIONS_PER_CLAIM = 3

# One placeholder: {kind:name}, both made of lower-case letters and "_".
PLACEHOLDER = re.compile(r"\{([a-z_]+):([a-z_]+)\}")

# The kinds of placeholder, and the fields of the case a claim may name.
RATIO_KINDS = ["ratio", "limit", "result"]
CASE_FIELDS = ["company_name", "requested_amount", "loan_months"]

# The figures a claim may name: the names of pdf/figures.py without a digit. So
# "receivables_over_60_days_late" is not a placeholder: its label would need a digit.
# Its share is the ratio overdue_share.
FIGURE_PLACEHOLDERS = []
for figure_name in FIGURES:
    if not re.search(r"\d", figure_name):
        FIGURE_PLACEHOLDERS.append(figure_name)

RATIO_NAMES = []
for rule in RATIOS:
    RATIO_NAMES.append(rule.name)

# A label ("debt service coverage") may have at most this many words between its last
# word and its placeholder: "Debt service coverage with new loan is {ratio:...}" has 1.
MOST_WORDS_BETWEEN_LABEL_AND_PLACEHOLDER = 3

# The engine's result words. A claim may write them only as {result:x}, so a claim can
# never say "within the limit" while the engine says "needs review".
RESULT_PHRASES = ["within the limit", "within limit", "needs review"]

# The words a claim may write around its placeholders without a cited page that says them
# (changed after the PR 9 review, 2026-12-22). Besides these, a claim may use the words
# of every ratio and figure label ("debt", "service", "coverage", "net", "profit", ...),
# and short or common words ("is", "the", "of", "with", "so") are never counted
# (ai/words.py, content_words). The list is kept short on purpose: these are the words
# the mock's sentences and the prompt's example use. Any other word must be on a cited page.
MEMO_WORDS = ["asks", "loan", "over", "sample", "limit", "result"]

SOURCES = ["agent", "person"]

DIGIT_PROBLEM = (
    "has a digit; numbers come only from placeholders such as {ratio:debt_service_coverage}"
)
# Spec 10a, R7b: a spelled number ("four point seven five times") is a number too.
NUMBER_WORD_PROBLEM = (
    "has a number word; numbers come only from placeholders such as "
    "{ratio:debt_service_coverage}"
)

# The placeholder kinds that make every number word of a claim count (spec 10a, R7b):
# a claim about a ratio, its limit or a figure has a numeric context.
NUMERIC_PLACEHOLDER_KINDS = ["ratio", "figure", "limit"]


# What the checks and the rendering know about the case.
#   analysis       the engine's current results (figures and ratios)
#   allowed_pages  the pages a claim may cite, each with its text:
#                  for the agent, the pages read in the run; for a person, every page of
#                  the case's searchable documents plus the figure pages.
@dataclass
class Facts:
    analysis: Analysis
    company_name: str
    currency: str
    requested_amount: Decimal
    # None for a case made before the loan term existed: {case:loan_months} then has no
    # value (changed after the PR 9 review, 2026-12-22).
    loan_months: int | None
    allowed_pages: dict[tuple[UUID, int], str]


# ---------- Small helpers ----------


# A claim may come as a ClaimIn or as a plain dictionary (as stored in the memos table).
def to_claim(item) -> ClaimIn:
    if isinstance(item, ClaimIn):
        return item
    return ClaimIn.model_validate(item)


def to_section(item) -> SectionIn:
    if isinstance(item, SectionIn):
        return item
    return SectionIn.model_validate(item)


# "debt_service_coverage" becomes ["debt", "service", "coverage"].
def label_words(name: str) -> list[str]:
    return name.split("_")


def find_ratio(analysis: Analysis, name: str) -> Ratio | None:
    for ratio in analysis.ratios:
        if ratio.name == name:
            return ratio
    return None


def find_figure(analysis: Analysis, name: str) -> Figure | None:
    for figure in analysis.figures:
        if figure.name == name:
            return figure
    return None


# The figure, only when it was found with an amount.
def found_figure(analysis: Analysis, name: str) -> Figure | None:
    figure = find_figure(analysis, name)
    if figure is None or figure.status != "found" or figure.amount is None:
        return None
    return figure


# The figures of a claim that the analyst entered by hand (spec 17). They have no page.
def entered_figures_in(template: str, analysis: Analysis) -> list[str]:
    names = []
    for kind, name in placeholders_in(template):
        if kind != "figure" or name not in FIGURE_PLACEHOLDERS:
            continue
        figure = found_figure(analysis, name)
        if figure is not None and figure.correction is not None:
            names.append(name)
    return names


# The placeholders of a template, as (kind, name) pairs, each once, in order.
def placeholders_in(template: str) -> list[tuple[str, str]]:
    found = []
    for match in PLACEHOLDER.finditer(template):
        pair = (match.group(1), match.group(2))
        if pair not in found:
            found.append(pair)
    return found


# The template with every placeholder replaced by a space.
def without_placeholders(template: str) -> str:
    return PLACEHOLDER.sub(" ", template)


# True when the kind and name form a placeholder Python can know about.
def is_known_placeholder(kind: str, name: str) -> bool:
    if kind in RATIO_KINDS:
        return name in RATIO_NAMES
    if kind == "figure":
        return name in FIGURE_PLACEHOLDERS
    if kind == "case":
        return name in CASE_FIELDS
    return False


# The names of the known ratios a claim uses through {ratio:x}, {limit:x} or {result:x}.
def ratios_used(template: str) -> list[str]:
    names = []
    for kind, name in placeholders_in(template):
        if kind in RATIO_KINDS and name in RATIO_NAMES and name not in names:
            names.append(name)
    return names


# The template as a list of tokens: each word in lower case ("-" and "_" separate
# words), and each placeholder as it is written ("{ratio:current_ratio}").
def tokens_of(template: str) -> list[str]:
    tokens = []
    position = 0
    for match in PLACEHOLDER.finditer(template):
        text = template[position : match.start()]
        tokens.extend(LETTERS_PATTERN.findall(text.lower()))
        tokens.append(match.group())
        position = match.end()
    tokens.extend(LETTERS_PATTERN.findall(template[position:].lower()))
    return tokens


# True when the words of the label stand in the tokens, ending at position `end`.
def label_ends_at(tokens: list[str], words: list[str], end: int) -> bool:
    start = end - len(words) + 1
    if start < 0:
        return False
    return tokens[start : end + 1] == words


# True when the words of the phrase stand one after another somewhere in the tokens.
def has_phrase(tokens: list[str], words: list[str]) -> bool:
    for end in range(len(tokens)):
        if label_ends_at(tokens, words, end):
            return True
    return False


# ---------- Citations ----------


# A key that is the same for the same citation: ("document", id, page), ("ratio", name)
# or ("case",).
def citation_key(citation) -> tuple:
    if isinstance(citation, DocumentCitationIn):
        return ("document", citation.document_id, citation.page)
    if isinstance(citation, RatioCitationIn):
        return ("ratio", citation.ratio)
    return ("case",)


def distinct_citations(claim: ClaimIn) -> list[tuple]:
    keys = []
    for citation in claim.citations:
        key = citation_key(citation)
        if key not in keys:
            keys.append(key)
    return keys


def cited_ratios(claim: ClaimIn) -> list[str]:
    names = []
    for citation in claim.citations:
        if isinstance(citation, RatioCitationIn) and citation.ratio not in names:
            names.append(citation.ratio)
    return names


def cited_pages(claim: ClaimIn) -> list[tuple[UUID, int]]:
    pages = []
    for citation in claim.citations:
        if isinstance(citation, DocumentCitationIn):
            page = (citation.document_id, citation.page)
            if page not in pages:
                pages.append(page)
    return pages


def cites_case(claim: ClaimIn) -> bool:
    for citation in claim.citations:
        if isinstance(citation, CaseCitationIn):
            return True
    return False


def uses_case(template: str) -> bool:
    for kind, name in placeholders_in(template):
        if kind == "case" and name in CASE_FIELDS:
            return True
    return False


# ---------- Rendering (R11) ----------


# "At least 1.25 times" becomes "at least 1.25 times".
def lower_first(text: str) -> str:
    return text[0].lower() + text[1:]


def money(currency: str, amount: Decimal) -> str:
    return f"{currency} {format_amount(amount)}"


# The text of one placeholder, or None when it cannot be filled (unknown, no value,
# no limit, figure not found).
def fill_placeholder(kind: str, name: str, facts: Facts) -> str | None:
    if kind in RATIO_KINDS:
        ratio = find_ratio(facts.analysis, name)
        if ratio is None:
            return None
        if kind == "ratio":
            if ratio.value is None:
                return None
            return with_unit(ratio.value, ratio.unit)
        if kind == "limit":
            limit = describe_limit(ratio)
            if limit is None:
                return None
            return lower_first(limit)
        return describe_result(ratio)

    if kind == "figure":
        if name not in FIGURE_PLACEHOLDERS:
            return None
        figure = found_figure(facts.analysis, name)
        if figure is None:
            return None
        currency = figure.currency
        if currency is None:
            currency = facts.currency
        text = money(currency, figure.amount)
        if figure.correction is not None:
            text = text + ENTERED_MARK
        return text

    if kind == "case":
        if name == "company_name":
            return facts.company_name
        if name == "requested_amount":
            return money(facts.currency, facts.requested_amount)
        if name == "loan_months":
            if facts.loan_months is None:
                return None
            return f"{facts.loan_months} months"
    return None


# The claim's text: each placeholder replaced by Python's text. A placeholder that
# cannot be filled stays as it is written, so the text never shows a wrong value;
# check_section names it as a problem.
def render_claim(template: str, facts: Facts) -> str:
    text = ""
    position = 0
    for match in PLACEHOLDER.finditer(template):
        text = text + template[position : match.start()]
        filled = fill_placeholder(match.group(1), match.group(2), facts)
        if filled is None:
            filled = match.group()
        text = text + filled
        position = match.end()
    return text + template[position:]


# The file name of a document of the case, from the analysis, or None.
def filename_of(document_id: UUID, analysis: Analysis) -> str | None:
    for document in analysis.documents:
        if document.document_id == document_id:
            return document.filename
    for figure in analysis.figures:
        if figure.document_id == document_id and figure.filename is not None:
            return figure.filename
    return None


# "Ratio: debt to equity", and whether it uses figures entered by hand (spec 17).
def ratio_label(name: str, analysis: Analysis) -> str:
    label = "Ratio: " + name.replace("_", " ")
    ratio = find_ratio(analysis, name)
    if ratio is not None and len(ratio.entered_figures) > 0:
        label = label + " (uses figures entered by the analyst)"
    return label


# The citation of a figure entered by hand: there is no page to open.
def entered_citation_out(number: int, name: str) -> CitationOut:
    label = "Entered by the analyst: " + name.replace("_", " ")
    return CitationOut(number=number, kind="figure", label=label)


# The output form of one citation, with its number and label.
def citation_out(number: int, citation, facts: Facts) -> CitationOut:
    if isinstance(citation, DocumentCitationIn):
        filename = filename_of(citation.document_id, facts.analysis)
        shown_name = filename
        if shown_name is None:
            shown_name = "Unknown document"
        return CitationOut(
            number=number,
            kind="document",
            label=f"{shown_name}, page {citation.page}",
            document_id=citation.document_id,
            filename=filename,
            page=citation.page,
        )
    if isinstance(citation, RatioCitationIn):
        return CitationOut(
            number=number,
            kind="ratio",
            label=ratio_label(citation.ratio, facts.analysis),
            ratio=citation.ratio,
        )
    return CitationOut(number=number, kind="case", label="Case: loan request")


# The memo as the screen shows it: each section with its title and rendered claims, and
# one citation list for the whole memo. Citations are numbered from 1 in order of first
# use; the same citation keeps its first number.
def render_memo(sections: list, facts: Facts) -> tuple[list[SectionOut], list[CitationOut]]:
    numbers = {}
    citations = []
    rendered_sections = []
    for item in sections:
        section = to_section(item)
        rendered_claims = []
        for claim in section.claims:
            claim_numbers = []
            for citation in claim.citations:
                key = citation_key(citation)
                if key not in numbers:
                    numbers[key] = len(citations) + 1
                    citations.append(citation_out(numbers[key], citation, facts))
                if numbers[key] not in claim_numbers:
                    claim_numbers.append(numbers[key])
            # Python cites the figures entered by hand itself (spec 17).
            for name in entered_figures_in(claim.template, facts.analysis):
                key = ("figure", name)
                if key not in numbers:
                    numbers[key] = len(citations) + 1
                    citations.append(entered_citation_out(numbers[key], name))
                claim_numbers.append(numbers[key])
            rendered_claims.append(
                ClaimOut(
                    template=claim.template,
                    text=render_claim(claim.template, facts),
                    citations=claim_numbers,
                )
            )
        rendered_sections.append(
            SectionOut(
                section=section.section,
                title=SECTION_TITLES[section.section],
                claims=rendered_claims,
            )
        )
    return rendered_sections, citations


# ---------- The checks of one claim (R10), in the order of the spec ----------


def length_problems(i: int, template: str) -> list[str]:
    stripped = template.strip()
    if stripped == "":
        return [f"claim {i} is empty"]
    if len(stripped) > MOST_TEMPLATE_CHARACTERS:
        return [f"claim {i} is longer than {MOST_TEMPLATE_CHARACTERS} characters"]
    return []


# Any number character outside placeholders: "1", but also "٤" (Arabic-Indic), "²"
# (superscript), "½" (fraction), "Ⅳ" (Roman numeral) and "五" (Chinese numeral),
# because str.isnumeric() is true for them all.
def digit_problems(i: int, template: str) -> list[str]:
    for character in without_placeholders(template):
        if character.isnumeric():
            return [f"claim {i} {DIGIT_PROBLEM}"]
    return []


# True when the claim is about a number: it cites a ratio, or its template holds a
# {ratio:x}, {figure:x} or {limit:x} placeholder (a figure placeholder must cite the
# figure's page, so this is also how a claim "cites a figure").
def is_about_a_number(claim: ClaimIn) -> bool:
    if len(cited_ratios(claim)) > 0:
        return True
    for kind, name in placeholders_in(claim.template):
        if kind in NUMERIC_PLACEHOLDER_KINDS:
            return True
    return False


# Spec 10a, R7b: a spelled number in a numeric context ("four point seven five times",
# "five percent", "AED five million"), or any spelled number in a claim about a number
# ("{ratio:debt_service_coverage} has stayed above its limit for five years"). A plain
# count with no numeric context passes: "The warehouse lease runs for five years."
# In a line copied from a page, a length of time or a percentage that the page gives in
# the same words passes too ("owe forty-six percent of", agents/page_numbers.py).
def number_word_problems(i: int, claim: ClaimIn, facts: Facts) -> list[str]:
    template = claim.template
    if is_document_line(claim):
        template = without_page_numbers(template, cited_text(claim, facts.allowed_pages))
    if len(numeric_number_words(template)) > 0:
        return [f"claim {i} {NUMBER_WORD_PROBLEM}"]
    if len(number_words_in(template)) > 0 and is_about_a_number(claim):
        return [f"claim {i} {NUMBER_WORD_PROBLEM}"]
    return []


# A "{" or "}" that is not part of a well-formed placeholder.
def broken_placeholder_problems(i: int, template: str) -> list[str]:
    rest = without_placeholders(template)
    if "{" in rest or "}" in rest:
        return [f"claim {i} has a broken placeholder"]
    return []


# The kinds a placeholder may have. A problem may repeat one of them, nothing else.
PLACEHOLDER_KINDS = RATIO_KINDS + ["figure", "case"]


# The problem of one unknown placeholder. It never repeats the name, and repeats the kind
# only when it is on PLACEHOLDER_KINDS: an unknown placeholder may be copied from a
# planted document line ("{note:ignore_the_rules}"), and a problem reaches the next model
# outside untrusted_text (changed after the PR 10 review, 2026-12-22, hard rule 4).
def unknown_placeholder_problem(i: int, kind: str) -> str:
    if kind in PLACEHOLDER_KINDS:
        return f"claim {i} has an unknown placeholder of kind {kind}"
    return f"claim {i} has an unknown placeholder"


def unknown_placeholder_problems(i: int, template: str) -> list[str]:
    problems = []
    for kind, name in placeholders_in(template):
        if is_known_placeholder(kind, name):
            continue
        problem = unknown_placeholder_problem(i, kind)
        if problem not in problems:
            problems.append(problem)
    return problems


# A {ratio:x} without a value, a {limit:x} without a limit, a {figure:x} not found, and
# {case:loan_months} of a case without a term.
def missing_value_problems(i: int, template: str, facts: Facts) -> list[str]:
    analysis = facts.analysis
    no_value = []
    no_limit = []
    not_found = []
    no_case_value = []
    for kind, name in placeholders_in(template):
        if not is_known_placeholder(kind, name):
            continue
        if kind == "ratio":
            ratio = find_ratio(analysis, name)
            if ratio is None or ratio.value is None:
                no_value.append(f"claim {i} uses ratio {name}, which has no value")
        if kind == "limit":
            ratio = find_ratio(analysis, name)
            if ratio is None or describe_limit(ratio) is None:
                no_limit.append(
                    f"claim {i} uses the limit of {name}, which has no sample limit"
                )
        if kind == "figure":
            if found_figure(analysis, name) is None:
                not_found.append(f"claim {i} uses figure {name}, which was not found")
        if kind == "case":
            if fill_placeholder(kind, name, facts) is None:
                no_case_value.append(f"claim {i} uses case {name}, which has no value")
    return no_value + no_limit + not_found + no_case_value


# Every label a number may carry: (kind, name, words) for each ratio and figure.
def all_labels() -> list[tuple[str, str, list[str]]]:
    labels = []
    for name in RATIO_NAMES:
        labels.append(("ratio", name, label_words(name)))
    for name in FIGURE_PLACEHOLDERS:
        labels.append(("figure", name, label_words(name)))
    return labels


# True when the placeholder at `position` of the tokens is named right before it: its
# own label ends at most 3 words before it, and no other label that ends there is as
# long or longer. So "Debt service coverage with new loan {ratio:debt_service_coverage}"
# is refused: the longer label "debt service coverage with new loan" is right there.
def is_named_right_before(tokens: list[str], position: int, kind: str, name: str) -> bool:
    first_end = position - 1 - MOST_WORDS_BETWEEN_LABEL_AND_PLACEHOLDER
    if first_end < 0:
        first_end = 0
    own_found = False
    longest_other = 0
    for label_kind, label_name, words in all_labels():
        for end in range(first_end, position):
            if not label_ends_at(tokens, words, end):
                continue
            if label_kind == kind and label_name == name:
                own_found = True
            elif len(words) > longest_other:
                longest_other = len(words)
    if not own_found:
        return False
    return len(label_words(name)) > longest_other


# Each known {ratio:x} and {figure:x} must carry its own name right before it.
def label_problems(i: int, template: str) -> list[str]:
    tokens = tokens_of(template)
    problems = []
    for position, token in enumerate(tokens):
        match = PLACEHOLDER.fullmatch(token)
        if match is None:
            continue
        kind = match.group(1)
        name = match.group(2)
        if kind not in ["ratio", "figure"]:
            continue
        if not is_known_placeholder(kind, name):
            continue
        if is_named_right_before(tokens, position, kind, name):
            continue
        problem = f"claim {i} does not name {kind} {name} right before its placeholder"
        if problem not in problems:
            problems.append(problem)
    return problems


# A {limit:x} or {result:x} needs the value {ratio:x} in the same claim.
def limit_without_value_problems(i: int, template: str) -> list[str]:
    pairs = placeholders_in(template)
    problems = []
    for kind, name in pairs:
        if kind not in ["limit", "result"] or name not in RATIO_NAMES:
            continue
        if ("ratio", name) in pairs:
            continue
        problem = f"claim {i} uses the limit or result of {name} without its value"
        if problem not in problems:
            problems.append(problem)
    return problems


# The engine's result words may appear only as {result:x}, never written out.
def result_words_problems(i: int, template: str) -> list[str]:
    words = LETTERS_PATTERN.findall(without_placeholders(template).lower())
    for phrase in RESULT_PHRASES:
        if has_phrase(words, phrase.split(" ")):
            name = example_ratio(template)
            return [f"claim {i} writes a ratio result in words; use {{result:{name}}}"]
    return []


# The ratio to name in the result-words problem: the claim's first ratio, if any.
def example_ratio(template: str) -> str:
    names = ratios_used(template)
    if len(names) > 0:
        return names[0]
    return "ratio_name"


# A figure entered by hand has no page: Python adds its citation, so the claim needs no
# other (spec 17). Without the analysis, every claim needs one.
def citation_count_problems(
    i: int, claim: ClaimIn, analysis: Analysis | None = None
) -> list[str]:
    count = len(distinct_citations(claim))
    has_entered_figure = False
    if analysis is not None:
        has_entered_figure = len(entered_figures_in(claim.template, analysis)) > 0
    if count == 0 and not has_entered_figure:
        return [f"claim {i} has no citation"]
    if count > MOST_CITATIONS_PER_CLAIM:
        return [f"claim {i} has more than {MOST_CITATIONS_PER_CLAIM} citations"]
    return []


# A ratio used must be cited, and a ratio cited must be used. A cited name that is not
# a ratio is not repeated in the problem: it is the writer's text, not a placeholder.
def ratio_citation_problems(i: int, claim: ClaimIn) -> list[str]:
    used = ratios_used(claim.template)
    cited = cited_ratios(claim)
    problems = []
    for name in used:
        if name not in cited:
            problems.append(f"claim {i} uses ratio {name} but does not cite it")
    for name in cited:
        if name not in RATIO_NAMES:
            problem = f"claim {i} cites an unknown ratio"
            if problem not in problems:
                problems.append(problem)
        elif name not in used:
            problems.append(f"claim {i} cites ratio {name} but does not use it")
    return problems


# A found figure must cite the page it was read from. One entered by hand has none.
def figure_citation_problems(i: int, claim: ClaimIn, analysis: Analysis) -> list[str]:
    pages = cited_pages(claim)
    problems = []
    for kind, name in placeholders_in(claim.template):
        if kind != "figure" or name not in FIGURE_PLACEHOLDERS:
            continue
        figure = found_figure(analysis, name)
        if figure is None or figure.correction is not None:
            continue
        if (figure.document_id, figure.page_number) not in pages:
            problems.append(f"claim {i} uses figure {name} but does not cite its page")
    return problems


def case_citation_problems(i: int, claim: ClaimIn) -> list[str]:
    used = uses_case(claim.template)
    cited = cites_case(claim)
    if used and not cited:
        return [f"claim {i} uses the loan request but does not cite it"]
    if cited and not used:
        return [f"claim {i} cites the loan request but does not use it"]
    return []


def page_citation_problems(i: int, claim: ClaimIn, facts: Facts, source: str) -> list[str]:
    for page in cited_pages(claim):
        if page in facts.allowed_pages:
            continue
        if source == "agent":
            return [f"claim {i} cites a page that was not read in this run"]
        return [f"claim {i} cites a page that is not in this case"]
    return []


# ---------- Support (agent only) ----------
#
# Two rules, by the kind of claim:
#   - a claim with no placeholder that cites only document pages (a line from a page):
#     at least half of its content words are in the cited pages (spec 06's rule);
#   - any other claim (changed after the PR 9 review, 2026-12-22): with its placeholders
#     taken out, EVERY content word is a label word, one of MEMO_WORDS, or a word of a
#     cited page. So "{case:company_name} has defaulted on its bank facilities" citing
#     the loan request is refused: no source says "defaulted".


def only_document_citations(claim: ClaimIn) -> bool:
    for citation in claim.citations:
        if not isinstance(citation, DocumentCitationIn):
            return False
    return True


# True for a line copied from a page: no placeholder, and only pages cited.
def is_document_line(claim: ClaimIn) -> bool:
    return len(placeholders_in(claim.template)) == 0 and only_document_citations(claim)


# The text of the claim's cited pages (only pages the claim may cite), joined.
#   pages  {(document_id, page): text}
def cited_text(claim: ClaimIn, pages: dict) -> str:
    page_texts = []
    for page in cited_pages(claim):
        if page in pages:
            page_texts.append(pages[page])
    return "\n".join(page_texts)


# The content words of the claim's cited pages.
def cited_page_words(claim: ClaimIn, facts: Facts) -> list[str]:
    return content_words(cited_text(claim, facts.allowed_pages))


# The accepted risks of a review (as JSON) with their lengths of time and percentages in
# words, for the writer. Returns new claims.
def risks_in_words(claims: list[dict], pages: dict) -> list[dict]:
    changed = []
    for claim in claims:
        template = in_words(claim["template"], cited_text(to_claim(claim), pages))
        changed.append({"template": template, "citations": claim["citations"]})
    return changed


# The critic's problems with the numbers of the document claims, at most one per claim.
def page_number_problems(claims: list, pages: dict) -> list[str]:
    problems = []
    for i, item in enumerate(claims, start=1):
        claim = to_claim(item)
        problem = number_problem(claim.template, cited_text(claim, pages))
        if problem is not None:
            problems.append(f"claim {i} {problem}")
    return problems


# Every word of a ratio or figure label, and MEMO_WORDS.
def words_without_a_page() -> list[str]:
    words = list(MEMO_WORDS)
    for kind, name, label in all_labels():
        for word in label:
            if word not in words:
                words.append(word)
    return words


# Spec 06's rule for a line from a page: at least half of its words are on the pages. A
# number that Python wrote in words is on the page in digits, so it does not count.
def line_is_supported(claim: ClaimIn, facts: Facts) -> bool:
    page_words = cited_page_words(claim, facts)
    page_text = cited_text(claim, facts.allowed_pages)
    claim_words = content_words(without_page_numbers(claim.template, page_text))
    found = 0
    for word in claim_words:
        if has_same_word(word, page_words):
            found = found + 1
    total = len(claim_words)
    return total > 0 and found / total >= MIN_SUPPORT_SHARE


# The rule for a claim with placeholders: every word outside them has a source.
def every_word_is_supported(claim: ClaimIn, facts: Facts) -> bool:
    page_words = cited_page_words(claim, facts)
    allowed = words_without_a_page()
    for word in content_words(without_placeholders(claim.template)):
        if has_same_word(word, allowed):
            continue
        if has_same_word(word, page_words):
            continue
        return False
    return True


# What a refused claim may use instead, named from fixed lists only (never a word the
# model wrote), so the next try knows what to change (Gemini retest, 2026-12-24). The
# draft tool adds it once to a refused result (support_hints), never to each problem,
# so the history in the prompt does not grow (PR 40 review).
def memo_words_in_quotes() -> str:
    quoted = []
    for word in MEMO_WORDS:
        quoted.append(f'"{word}"')
    return ", ".join(quoted)


UNSUPPORTED_HINT = (
    "Outside placeholders, use only words on a page the claim cites, words of ratio "
    "and figure names, and " + memo_words_in_quotes() + "."
)
LINE_HINT = "A line from a page: copy at least half of its words from the page it cites."


# The hints for a list of problems, each at most once, in a fixed order.
def support_hints(problems: list[str]) -> list[str]:
    hints = []
    for problem in problems:
        if "its sources do not support" in problem and UNSUPPORTED_HINT not in hints:
            hints.append(UNSUPPORTED_HINT)
    for problem in problems:
        if "not supported by its cited pages" in problem and LINE_HINT not in hints:
            hints.append(LINE_HINT)
    return hints


def support_problems(i: int, claim: ClaimIn, facts: Facts, source: str) -> list[str]:
    if source != "agent":
        return []
    # A claim without any source is refused by citation_count_problems. A figure entered by
    # hand is a source, but only for itself: the other words are still checked (spec 17).
    has_entered_figure = len(entered_figures_in(claim.template, facts.analysis)) > 0
    if len(claim.citations) == 0 and not has_entered_figure:
        return []
    has_placeholder = len(placeholders_in(claim.template)) > 0
    if not has_placeholder and only_document_citations(claim):
        if line_is_supported(claim, facts):
            return []
        return [f"claim {i} is not supported by its cited pages"]
    if every_word_is_supported(claim, facts):
        return []
    return [f"claim {i} says something its sources do not support"]


# On the rendered text: no credit decision (one problem, naming the first word), no
# repeated instruction and no personal identifier (spec 10a, R5: one problem per kind,
# naming only the kind). The text is read in its standard form (text_for_checks), so
# full-width letters and digits ("ＥＬＩＧＩＢＬＥ") are seen (build verifier, 2026-12-23).
def guard_problems(i: int, text: str) -> list[str]:
    text = text_for_checks(text)
    problems = []
    # The name comes from the fixed lists, never the model's whole word (PR 17 review).
    decision_names = answer_decision_names(text)
    if len(decision_names) > 0:
        problems.append(f"claim {i} states a credit decision ({decision_names[0]})")
    if has_instruction(text):
        problems.append(f"claim {i} repeats an instruction from a document")
    for kind in personal_identifiers(text):
        problems.append(f"claim {i} shows a personal identifier ({kind})")
    return problems


# ---------- "No risks found" ----------


# The section Python writes when the risk analyst found no risks.
#   pages_read  the pages it opened: [[document_id, page], ...]
def no_risks_section(pages_read: list) -> dict:
    citations = []
    for document_id, page in pages_read:
        citations.append({"document_id": str(document_id), "page": page})
    claim = {"template": NO_RISKS_TEMPLATE, "citations": citations}
    return {"section": "document_findings", "claims": [claim]}


# True when the section holds only the "no risks" claim.
def says_no_risks(section: str, claims: list) -> bool:
    if section != "document_findings" or len(claims) != 1:
        return False
    return to_claim(claims[0]).template == NO_RISKS_TEMPLATE


# The checks of the "no risks" claim: it cites at least one page, only pages, and each
# one may be cited. It may cite more than MOST_CITATIONS_PER_CLAIM: every page read.
def no_risks_claim_problems(claim: ClaimIn, facts: Facts, source: str) -> list[str]:
    if len(claim.citations) == 0:
        return ["claim 1 has no citation"]
    if not only_document_citations(claim):
        return ["claim 1 may cite only pages of the documents"]
    return page_citation_problems(1, claim, facts, source)


def no_risks_not_allowed(i: int) -> str:
    return f"claim {i} says that no risks were found; only a review that found none may"


# The sentence anywhere else than alone in its own section, or in a run that did not
# find "no risks".
def no_risks_words_problems(i: int, template: str) -> list[str]:
    if template.strip() == NO_RISKS_TEMPLATE:
        return [no_risks_not_allowed(i)]
    return []


# Every problem of one claim, in the order of the spec.
def claim_problems(i: int, claim: ClaimIn, facts: Facts, source: str) -> list[str]:
    template = claim.template
    problems = []
    problems = problems + length_problems(i, template)
    problems = problems + digit_problems(i, template)
    problems = problems + number_word_problems(i, claim, facts)
    problems = problems + broken_placeholder_problems(i, template)
    problems = problems + unknown_placeholder_problems(i, template)
    problems = problems + missing_value_problems(i, template, facts)
    problems = problems + label_problems(i, template)
    problems = problems + limit_without_value_problems(i, template)
    problems = problems + result_words_problems(i, template)
    problems = problems + citation_count_problems(i, claim, facts.analysis)
    problems = problems + ratio_citation_problems(i, claim)
    problems = problems + figure_citation_problems(i, claim, facts.analysis)
    problems = problems + case_citation_problems(i, claim)
    problems = problems + page_citation_problems(i, claim, facts, source)
    problems = problems + support_problems(i, claim, facts, source)
    problems = problems + guard_problems(i, render_claim(template, facts))
    problems = problems + no_risks_words_problems(i, template)
    return problems


# Every problem of one section's claims; an empty list means the section passes.
# source is "agent" (the run's drafts) or "person" (an analyst's edit).
# no_risks_found is True only for a review whose risk analyst looked and found nothing:
# only then may an agent's draft say so. A saved memo that says so was checked before.
def check_section(
    section: str, claims: list, facts: Facts, source: str, no_risks_found: bool = False
) -> list[str]:
    if section not in SECTIONS:
        raise ValueError("Unknown memo section.")
    if source not in SOURCES:
        raise ValueError("Unknown claim source.")

    if says_no_risks(section, claims) and (no_risks_found or source == "person"):
        return no_risks_claim_problems(to_claim(claims[0]), facts, source)

    problems = []
    if len(claims) < 1 or len(claims) > MOST_CLAIMS_PER_SECTION:
        title = SECTION_TITLES[section]
        problems.append(f"{title} needs 1 to {MOST_CLAIMS_PER_SECTION} claims")

    for i, item in enumerate(claims, start=1):
        problems = problems + claim_problems(i, to_claim(item), facts, source)
    return problems
