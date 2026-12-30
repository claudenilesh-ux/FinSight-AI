# Answers to ratio questions, built by Python from the engine's results (spec 06, R5).
# No model is asked: the value, the limit and "needs review" all come from the engine,
# and the sentences are fixed patterns, so no number can be invented (hard rule 2).
#
# For each ratio with a value, two sentences:
#   A  "Current ratio is 2.33 times."                cites the ratio and its figures' pages
#   B  "The sample limit is at least 1.20 times, and the result is: within the limit."
#      or "There is no sample limit for this ratio."  cites the ratio
# For each routed ratio without a value, one sentence, when at least one ratio has a value
# (third PR 8 review, 2026-12-22; before, it was silently left out):
#   "Debt service coverage could not be calculated from this case's documents."
#                                                   cites that ratio
# A ratio with figures entered by hand gets one more sentence after A and B (spec 17).
# After a plain question ("Are its customers paying late?") one sentence gives the amounts:
#   "It is calculated from: receivables over 60 days late AED 48,000.00; ..."
#                                                   cites the ratio and the pages
# After "Can it pay back the loan?" one sentence says what the ratios do not show:
#   REPAYMENT_NOTE                                  cites citation 1
# Then, each only when its count is above 0 (all cite citation 1, the first ratio):
#   "1 document is still being read; its figures are not included yet."
#   "1 document could not be read; its figures are not included."
#   "The results show 1 warning; see the results table."
# (The two document sentences were added after the PR 8 review, 2026-12-22.)

from ai.explanations import describe_limit, describe_result, format_amount, with_unit
from calculations.corrections import names_in_words
from calculations.ratio_rules import RATIOS
from validations.ask import AnswerSentenceOut, Citation
from validations.results import Analysis, Figure, Ratio

NO_LIMIT_SENTENCE = "There is no sample limit for this ratio."

# Never "yes, it can repay" (hard rule 6): the ratios look at one period only.
REPAYMENT_NOTE = (
    "This compares the cash of one period with the loan payments due; it does not show that "
    "the loan will be paid back over its full term. A person decides."
)


# "debt_service_coverage_with_new_loan" becomes "Debt service coverage with new loan".
def ratio_label(ratio_name: str) -> str:
    words = ratio_name.replace("_", " ")
    return words[0].upper() + words[1:]


# "The results show 2 warnings; see the results table." ("1 warning" when there is one).
def warnings_sentence(count: int) -> str:
    word = "warnings"
    if count == 1:
        word = "warning"
    return f"The results show {count} {word}; see the results table."


# "1 document is still being read; ..." or "2 documents are still being read; ...".
def processing_sentence(count: int) -> str:
    if count == 1:
        return "1 document is still being read; its figures are not included yet."
    return f"{count} documents are still being read; their figures are not included yet."


# "1 document could not be read; ..." or "2 documents could not be read; ...".
def failed_sentence(count: int) -> str:
    if count == 1:
        return "1 document could not be read; its figures are not included."
    return f"{count} documents could not be read; their figures are not included."


# "Debt to equity could not be calculated from this case's documents."
def missing_sentence(ratio_name: str) -> str:
    return f"{ratio_label(ratio_name)} could not be calculated from this case's documents."


def find_ratio(analysis: Analysis, ratio_name: str) -> Ratio | None:
    for ratio in analysis.ratios:
        if ratio.name == ratio_name:
            return ratio
    return None


# The figures a ratio uses, in the order of its rule's "needs".
def figures_of(analysis: Analysis, ratio_name: str) -> list[Figure]:
    figures_by_name = {}
    for figure in analysis.figures:
        figures_by_name[figure.name] = figure
    used = []
    for rule in RATIOS:
        if rule.name != ratio_name:
            continue
        for figure_name in rule.needs:
            if figure_name in figures_by_name:
                used.append(figures_by_name[figure_name])
    return used


# True when at least one of the routed ratios has a value.
def any_ratio_has_value(analysis: Analysis, ratio_names: list[str]) -> bool:
    for ratio_name in ratio_names:
        ratio = find_ratio(analysis, ratio_name)
        if ratio is not None and ratio.value is not None:
            return True
    return False


def value_sentence(ratio: Ratio) -> str:
    return f"{ratio_label(ratio.name)} is {with_unit(ratio.value, ratio.unit)}."


def limit_sentence(ratio: Ratio) -> str:
    limit = describe_limit(ratio)
    if limit is None:
        return NO_LIMIT_SENTENCE
    # "At least 1.20 times" becomes "at least 1.20 times" in the middle of the sentence.
    limit_words = limit[0].lower() + limit[1:]
    return f"The sample limit is {limit_words}, and the result is: {describe_result(ratio)}."


# "It uses figures entered by the analyst, not read from a document: short term debt."
def entered_figures_sentence(ratio: Ratio) -> str:
    names = names_in_words(ratio.entered_figures)
    return f"It uses figures entered by the analyst, not read from a document: {names}."


# "It is calculated from: trade receivables AED 640,000.00; ..."
def amounts_sentence(figures: list[Figure]) -> str:
    parts = []
    for figure in figures:
        name = figure.name.replace("_", " ")
        parts.append(f"{name} {figure.currency} {format_amount(figure.amount)}")
    return f"It is calculated from: {'; '.join(parts)}."


# Builds the answer's sentences and citations. Citations are numbered from 1 in the order
# they are first used; a page that is already cited keeps its first number.
# Returns two empty lists when none of the ratios has a value.
def ratio_answer(
    analysis: Analysis, ratio_names: list[str], repayment: bool = False, amounts: bool = False
) -> tuple[list[AnswerSentenceOut], list[Citation]]:
    if not any_ratio_has_value(analysis, ratio_names):
        return [], []

    sentences = []
    citations = []
    # The number of each page already cited, by (document id, page number).
    page_numbers = {}

    for ratio_name in ratio_names:
        ratio_number = len(citations) + 1
        citations.append(Citation(number=ratio_number, kind="ratio", ratio=ratio_name))

        # A routed ratio without a value is named, so the analyst knows it is missing.
        ratio = find_ratio(analysis, ratio_name)
        if ratio is None or ratio.value is None:
            text = missing_sentence(ratio_name)
            sentences.append(AnswerSentenceOut(text=text, citations=[ratio_number]))
            continue

        value_citations = [ratio_number]
        for figure in figures_of(analysis, ratio_name):
            # The new loan's payments are worked out, and a figure entered by hand has no
            # page either.
            if figure.document_id is None or figure.page_number is None:
                continue
            page_key = (figure.document_id, figure.page_number)
            if page_key not in page_numbers:
                page_number = len(citations) + 1
                page_numbers[page_key] = page_number
                citations.append(
                    Citation(
                        number=page_number,
                        kind="document",
                        document_id=figure.document_id,
                        filename=figure.filename,
                        page_number=figure.page_number,
                    )
                )
            if page_numbers[page_key] not in value_citations:
                value_citations.append(page_numbers[page_key])

        sentences.append(AnswerSentenceOut(text=value_sentence(ratio), citations=value_citations))
        sentences.append(AnswerSentenceOut(text=limit_sentence(ratio), citations=[ratio_number]))
        if amounts:
            text = amounts_sentence(figures_of(analysis, ratio_name))
            sentences.append(AnswerSentenceOut(text=text, citations=value_citations))
        if len(ratio.entered_figures) > 0:
            text = entered_figures_sentence(ratio)
            sentences.append(AnswerSentenceOut(text=text, citations=[ratio_number]))

    if repayment:
        sentences.append(AnswerSentenceOut(text=REPAYMENT_NOTE, citations=[1]))

    # The analyst must know when the value may change: documents still being read, or
    # left out because they failed (counted by analyse_case).
    if analysis.documents_processing > 0:
        text = processing_sentence(analysis.documents_processing)
        sentences.append(AnswerSentenceOut(text=text, citations=[1]))
    if analysis.documents_failed > 0:
        text = failed_sentence(analysis.documents_failed)
        sentences.append(AnswerSentenceOut(text=text, citations=[1]))

    # Python counts the warnings, so the analyst knows the figures may be doubtful.
    warning_count = len(analysis.warnings)
    if warning_count > 0:
        sentences.append(AnswerSentenceOut(text=warnings_sentence(warning_count), citations=[1]))
    return sentences, citations
