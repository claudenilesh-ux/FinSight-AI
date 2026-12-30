"""Ratio answers built by Python (spec 06, R5), on hand-built analyses. No model, no database."""

from decimal import Decimal
from uuid import UUID

from rag.ratio_answers import (
    REPAYMENT_NOTE,
    missing_sentence,
    failed_sentence,
    processing_sentence,
    ratio_answer,
    warnings_sentence,
)
from validations.results import Analysis, Figure, Ratio

TRADING = UUID("11111111-1111-1111-1111-111111111111")
TRADING_FILE = "dubai-star-trading-2025.pdf"

# The page of each figure in the Dubai Star statement: 1 balance sheet, 2 profit, 3 cash flow.
FIGURE_PAGES = {
    "revenue": 2,
    "net_profit": 2,
    "total_current_assets": 1,
    "total_assets": 1,
    "total_current_liabilities": 1,
    "short_term_debt": 1,
    "long_term_debt": 1,
    "total_liabilities": 1,
    "total_equity": 1,
    "trade_receivables": 1,
    "receivables_over_60_days_late": 1,
    "operating_cash_flow": 3,
    "interest_paid": 3,
    "maintenance_spending": 3,
    "principal_due": 3,
    "interest_due": 3,
}


def figures() -> list[Figure]:
    found = []
    for name, page in FIGURE_PAGES.items():
        found.append(
            Figure(
                name=name,
                status="found",
                amount=Decimal("1"),
                document_id=TRADING,
                filename=TRADING_FILE,
                page_number=page,
            )
        )
    # The new loan's payments are worked out, not read from a page.
    found.append(Figure(name="new_loan_payments", status="found", amount=Decimal("94009.08")))
    return found


def decimal_or_none(text: str | None) -> Decimal | None:
    if text is None:
        return None
    return Decimal(text)


def ratio(name: str, unit: str, value: str | None, minimum=None, maximum=None, review=None):
    return Ratio(
        name=name,
        question="?",
        formula="a ÷ b",
        unit=unit,
        value=decimal_or_none(value),
        minimum=decimal_or_none(minimum),
        maximum=decimal_or_none(maximum),
        needs_review=review,
    )


def dubai_star(warnings: list[str] | None = None, processing: int = 0, failed: int = 0) -> Analysis:
    if warnings is None:
        warnings = []
    ratios = [
        ratio("debt_service_coverage", "times", "1.89", minimum="1.25", review=False),
        ratio("debt_service_coverage_with_new_loan", "times", "1.40", minimum="1.25", review=False),
        ratio("current_ratio", "times", "2.33", minimum="1.20", review=False),
        ratio("overdue_share", "percent", "7.50", maximum="10", review=False),
        ratio("debt_to_equity", "times", "0.88", maximum="2.00", review=False),
        ratio("net_profit_margin", "percent", "13.33"),
    ]
    return Analysis(
        figures=figures(),
        ratios=ratios,
        warnings=warnings,
        documents_processing=processing,
        documents_failed=failed,
    )


# The sentences as (text, citations) and the citations as short tuples.
def readable(answer) -> tuple[list, list]:
    sentences, citations = answer
    sentence_list = []
    for sentence in sentences:
        sentence_list.append((sentence.text, sentence.citations))
    citation_list = []
    for citation in citations:
        if citation.kind == "ratio":
            citation_list.append((citation.number, "ratio", citation.ratio))
            assert citation.document_id is None and citation.text is None
        else:
            citation_list.append((citation.number, citation.filename, citation.page_number))
            assert citation.document_id == TRADING
            assert citation.text is None and citation.section is None and citation.chunk_id is None
    return sentence_list, citation_list


def test_dscr_as_worked_out():
    sentences, citations = readable(ratio_answer(dubai_star(), ["debt_service_coverage"]))
    assert sentences == [
        ("Debt service coverage is 1.89 times.", [1, 2]),
        ("The sample limit is at least 1.25 times, and the result is: within the limit.", [1]),
    ]
    assert citations == [(1, "ratio", "debt_service_coverage"), (2, TRADING_FILE, 3)]


def test_dscr_with_the_new_loan_has_no_page_for_the_loan():
    answer = ratio_answer(dubai_star(), ["debt_service_coverage_with_new_loan"])
    sentences, citations = readable(answer)
    assert sentences[0] == ("Debt service coverage with new loan is 1.40 times.", [1, 2])
    assert citations == [(1, "ratio", "debt_service_coverage_with_new_loan"), (2, TRADING_FILE, 3)]


def test_a_percent_ratio_without_a_limit():
    sentences, citations = readable(ratio_answer(dubai_star(), ["net_profit_margin"]))
    assert sentences == [
        ("Net profit margin is 13.33%.", [1, 2]),
        ("There is no sample limit for this ratio.", [1]),
    ]
    assert citations == [(1, "ratio", "net_profit_margin"), (2, TRADING_FILE, 2)]


def test_a_percent_ratio_with_a_maximum():
    sentences, citations = readable(ratio_answer(dubai_star(), ["overdue_share"]))
    assert sentences == [
        ("Overdue share is 7.50%.", [1, 2]),
        ("The sample limit is at most 10%, and the result is: within the limit.", [1]),
    ]


def test_needs_review_is_said_in_words():
    analysis = dubai_star()
    analysis.ratios[2] = ratio("current_ratio", "times", "1.10", minimum="1.20", review=True)
    sentences, citations = readable(ratio_answer(analysis, ["current_ratio"]))
    assert sentences[1] == (
        "The sample limit is at least 1.20 times, and the result is: needs review.",
        [1],
    )


def test_two_ratios_as_worked_out():
    answer = ratio_answer(dubai_star(), ["current_ratio", "net_profit_margin"])
    sentences, citations = readable(answer)
    assert sentences == [
        ("Current ratio is 2.33 times.", [1, 2]),
        ("The sample limit is at least 1.20 times, and the result is: within the limit.", [1]),
        ("Net profit margin is 13.33%.", [3, 4]),
        ("There is no sample limit for this ratio.", [3]),
    ]
    assert citations == [
        (1, "ratio", "current_ratio"),
        (2, TRADING_FILE, 1),
        (3, "ratio", "net_profit_margin"),
        (4, TRADING_FILE, 2),
    ]


def test_a_page_shared_by_two_ratios_keeps_its_first_number():
    answer = ratio_answer(dubai_star(), ["current_ratio", "debt_to_equity"])
    sentences, citations = readable(answer)
    assert sentences[2] == ("Debt to equity is 0.88 times.", [3, 2])
    assert citations == [
        (1, "ratio", "current_ratio"),
        (2, TRADING_FILE, 1),
        (3, "ratio", "debt_to_equity"),
    ]


def test_no_value_gives_empty_lists():
    analysis = dubai_star(["a warning"])
    analysis.ratios[0] = ratio("debt_service_coverage", "times", None, minimum="1.25")
    assert ratio_answer(analysis, ["debt_service_coverage"]) == ([], [])


# Third PR 8 review (2026-12-22): a routed ratio without a value is named, never dropped.
def test_a_ratio_without_value_is_named():
    analysis = dubai_star()
    analysis.ratios[0] = ratio("debt_service_coverage", "times", None, minimum="1.25")
    sentences, citations = readable(
        ratio_answer(analysis, ["debt_service_coverage", "current_ratio"])
    )
    assert sentences == [
        ("Debt service coverage could not be calculated from this case's documents.", [1]),
        ("Current ratio is 2.33 times.", [2, 3]),
        ("The sample limit is at least 1.20 times, and the result is: within the limit.", [2]),
    ]
    assert citations == [
        (1, "ratio", "debt_service_coverage"),
        (2, "ratio", "current_ratio"),
        (3, TRADING_FILE, 1),
    ]


def test_a_ratio_without_value_after_one_with_a_value():
    analysis = dubai_star()
    analysis.ratios[5] = ratio("net_profit_margin", "percent", None)
    sentences, citations = readable(
        ratio_answer(analysis, ["current_ratio", "net_profit_margin"])
    )
    assert sentences[2] == (
        "Net profit margin could not be calculated from this case's documents.",
        [3],
    )
    assert len(sentences) == 3
    assert citations[2] == (3, "ratio", "net_profit_margin")


def test_a_ratio_missing_from_the_analysis_is_named_too():
    analysis = dubai_star()
    analysis.ratios.pop(0)
    sentences, citations = readable(
        ratio_answer(analysis, ["debt_service_coverage", "current_ratio"])
    )
    assert sentences[0] == (
        "Debt service coverage could not be calculated from this case's documents.",
        [1],
    )


def test_a_missing_ratio_comes_before_the_warnings_sentence():
    analysis = dubai_star(["a warning"])
    analysis.ratios[0] = ratio("debt_service_coverage", "times", None, minimum="1.25")
    sentences, citations = readable(
        ratio_answer(analysis, ["debt_service_coverage", "current_ratio"])
    )
    assert sentences[-1] == ("The results show 1 warning; see the results table.", [1])
    assert len(sentences) == 4


def test_zero_warnings_add_no_sentence():
    sentences, citations = readable(ratio_answer(dubai_star([]), ["current_ratio"]))
    assert len(sentences) == 2


def test_one_warning():
    sentences, citations = readable(ratio_answer(dubai_star(["w"]), ["current_ratio"]))
    assert sentences[-1] == ("The results show 1 warning; see the results table.", [1])
    assert len(sentences) == 3


def test_two_warnings():
    sentences, citations = readable(ratio_answer(dubai_star(["w", "v"]), ["current_ratio"]))
    assert sentences[-1] == ("The results show 2 warnings; see the results table.", [1])


def test_two_ratios_with_warnings_say_it_once_at_the_end():
    answer = ratio_answer(dubai_star(["w"]), ["current_ratio", "net_profit_margin"])
    sentences, citations = readable(answer)
    texts = []
    for text, numbers in sentences:
        texts.append(text)
    assert texts.count("The results show 1 warning; see the results table.") == 1
    assert sentences[-1] == ("The results show 1 warning; see the results table.", [1])
    assert len(sentences) == 5


def test_warnings_sentence():
    assert warnings_sentence(1) == "The results show 1 warning; see the results table."
    assert warnings_sentence(3) == "The results show 3 warnings; see the results table."


# ---------- Documents still being read or failed (changed after the PR 8 review, 2026-12-22) ----------

PROCESSING_ONE = "1 document is still being read; its figures are not included yet."
PROCESSING_TWO = "2 documents are still being read; their figures are not included yet."
FAILED_ONE = "1 document could not be read; its figures are not included."
FAILED_TWO = "2 documents could not be read; their figures are not included."


def test_processing_sentence():
    assert processing_sentence(1) == PROCESSING_ONE
    assert processing_sentence(2) == PROCESSING_TWO


def test_failed_sentence():
    assert failed_sentence(1) == FAILED_ONE
    assert failed_sentence(2) == FAILED_TWO


def test_no_document_processing_or_failed_adds_no_sentence():
    answer = ratio_answer(dubai_star(processing=0, failed=0), ["current_ratio"])
    sentences, citations = readable(answer)
    assert len(sentences) == 2


def test_one_document_processing():
    answer = ratio_answer(dubai_star(processing=1), ["current_ratio"])
    sentences, citations = readable(answer)
    assert sentences[-1] == (PROCESSING_ONE, [1])
    assert len(sentences) == 3


def test_two_documents_processing():
    answer = ratio_answer(dubai_star(processing=2), ["current_ratio"])
    sentences, citations = readable(answer)
    assert sentences[-1] == (PROCESSING_TWO, [1])
    assert len(sentences) == 3


def test_one_document_failed():
    answer = ratio_answer(dubai_star(failed=1), ["current_ratio"])
    sentences, citations = readable(answer)
    assert sentences[-1] == (FAILED_ONE, [1])
    assert len(sentences) == 3


def test_two_documents_failed():
    answer = ratio_answer(dubai_star(failed=2), ["current_ratio"])
    sentences, citations = readable(answer)
    assert sentences[-1] == (FAILED_TWO, [1])
    assert len(sentences) == 3


def test_processing_failed_and_warnings_come_in_that_order_once_at_the_end():
    analysis = dubai_star(["w"], processing=1, failed=2)
    sentences, citations = readable(ratio_answer(analysis, ["current_ratio", "net_profit_margin"]))
    assert sentences[-3:] == [
        (PROCESSING_ONE, [1]),
        (FAILED_TWO, [1]),
        ("The results show 1 warning; see the results table.", [1]),
    ]
    assert len(sentences) == 7


def test_no_value_with_documents_processing_still_gives_empty_lists():
    analysis = dubai_star(processing=1, failed=1)
    for one_ratio in analysis.ratios:
        one_ratio.value = None
    assert ratio_answer(analysis, ["current_ratio"]) == ([], [])


def test_missing_sentence():
    assert missing_sentence("debt_to_equity") == (
        "Debt to equity could not be calculated from this case's documents."
    )


# ---------- "Can it pay back the loan?" ----------


def test_a_repayment_answer_says_what_the_ratios_do_not_show():
    names = ["debt_service_coverage", "debt_service_coverage_with_new_loan"]
    sentences, citations = readable(ratio_answer(dubai_star(["w"]), names, repayment=True))
    assert sentences[0] == ("Debt service coverage is 1.89 times.", [1, 2])
    assert sentences[2] == ("Debt service coverage with new loan is 1.40 times.", [3, 2])
    assert sentences[4] == (REPAYMENT_NOTE, [1])
    # The note comes before the warnings.
    assert sentences[5] == ("The results show 1 warning; see the results table.", [1])


def test_other_ratio_answers_have_no_repayment_note():
    sentences, citations = readable(ratio_answer(dubai_star(), ["debt_service_coverage"]))
    assert (REPAYMENT_NOTE, [1]) not in sentences


def test_a_repayment_answer_without_any_value_stays_empty():
    analysis = dubai_star()
    analysis.ratios[0] = ratio("debt_service_coverage", "times", None, minimum="1.25")
    assert ratio_answer(analysis, ["debt_service_coverage"], repayment=True) == ([], [])
