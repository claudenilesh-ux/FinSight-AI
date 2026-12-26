# The fixed problem codes in agent step log lines (Gemini real runs, 2026-12-23).

import uuid

import pytest

from agents.claims import DIGIT_PROBLEM, NUMBER_WORD_PROBLEM, page_number_problems
from agents.critic import SECTIONS_PROBLEM
from agents.problem_codes import PHRASES, problem_code, problem_codes, summary_problems
from agents.tools import DOCUMENTS_UNREAD, LATE_PAYMENTS_LEFT_OUT, OPEN_A_PAGE_FIRST, RISK_LINES_LEFT

DOCUMENT = uuid.UUID("11111111-1111-1111-1111-111111111111")

# One real problem text for each code, as the checks write it.
EXAMPLES = [
    (SECTIONS_PROBLEM, "sections"),
    ("arguments for submit_findings: claims.0.citations.0 must be an object", "arguments"),
    ("Overview: claim 1 is empty", "empty"),
    ("Overview: claim 1 is longer than 300 characters", "too_long"),
    ("Overview: claim 2 " + DIGIT_PROBLEM, "digits"),
    ("Overview: claim 2 " + NUMBER_WORD_PROBLEM, "number_words"),
    ("Ratios: claim 1 has a broken placeholder", "broken_placeholder"),
    ("Ratios: claim 1 has an unknown placeholder of kind note", "unknown_placeholder"),
    ("Ratios: claim 1 has an unknown placeholder", "unknown_placeholder"),
    ("claim 1 has a placeholder; risks quote the documents", "risk_placeholder"),
    (OPEN_A_PAGE_FIRST, "no_page_opened"),
    (RISK_LINES_LEFT, "risk_lines_left"),
    (DOCUMENTS_UNREAD, "document_unchecked"),
    (LATE_PAYMENTS_LEFT_OUT, "late_payments_left_out"),
    ("From the documents: claim 1 leaves out a number of its cited page", "lost_number"),
    ("claim 1 gives a number that its cited pages do not", "wrong_number"),
    (
        "From the documents: claim 1 needs no placeholder: copy the risk's words and leave its digits out",
        "document_placeholder",
    ),
    ("claim 1 may cite only pages of the documents", "risk_citation"),
    ("Ratios: claim 1 uses the limit of current_ratio, which has no sample limit", "no_limit"),
    ("Ratios: claim 1 uses ratio current_ratio, which has no value", "no_value"),
    ("Ratios: claim 1 uses case loan_months, which has no value", "no_value"),
    ("Overview: claim 1 uses figure revenue, which was not found", "figure_not_found"),
    ("claim 1 uses ratio current_ratio, which is not part of the balance sheet", "outside_statement"),
    ("Ratios: claim 1 does not name ratio current_ratio right before its placeholder", "label_missing"),
    ("Ratios: claim 1 uses the limit or result of current_ratio without its value", "limit_without_value"),
    ("Ratios: claim 1 writes a ratio result in words; use {result:current_ratio}", "result_in_words"),
    ("Overview: claim 1 has no citation", "no_citation"),
    ("Overview: claim 1 has more than 3 citations", "too_many_citations"),
    ("claim 1 uses the loan request; only the writer may", "loan_request"),
    ("Overview: claim 1 uses the loan request but does not cite it", "uncited_loan_request"),
    ("Overview: claim 1 cites the loan request but does not use it", "unused_loan_request"),
    ("Overview: claim 1 uses figure revenue but does not cite its page", "uncited_figure"),
    ("Ratios: claim 1 uses ratio current_ratio but does not cite it", "uncited_ratio"),
    ("Ratios: claim 1 cites ratio current_ratio but does not use it", "unused_ratio_citation"),
    ("claim 1 cites an unknown ratio", "unknown_ratio"),
    ("From the documents: claim 1 cites a page that was not read in this run", "unread_page"),
    ("claim 1 cites a page that this agent did not read", "unread_page"),
    ("From the documents: claim 1 cites a page that is not in this case", "page_not_in_case"),
    ("From the documents: claim 1 is not supported by its cited pages", "unsupported"),
    ("Overview: claim 1 says something its sources do not support", "unsupported"),
    (
        "From the documents: claim 1 says that no risks were found; only a review that found none may",
        "no_risks_claim",
    ),
    ("Overview: claim 1 states a credit decision (approve)", "decision"),
    ("From the documents: claim 1 repeats an instruction from a document", "instruction"),
    ("From the documents: claim 1 shows a personal identifier (iban)", "personal_data"),
    ("Ratios: ratio current_ratio needs review but is not in the memo", "missing_ratio"),
    ("Overview needs 1 to 4 claims", "claim_count"),
    ("findings need 1 to 3 claims", "claim_count"),
    ("risks need 0 to 3 claims", "claim_count"),
    ("Ratios: claim 2 repeats Overview: claim 1", "repeated_claim"),
]


@pytest.mark.parametrize("problem, code", EXAMPLES)
def test_each_problem_gets_its_code(problem, code):
    assert problem_code(problem) == code


def test_every_code_has_an_example():
    example_codes = set()
    for _problem, code in EXAMPLES:
        example_codes.add(code)
    for _phrase, code in PHRASES:
        assert code in example_codes, code


def test_the_problems_of_the_gemini_rerun_have_codes():
    assert problem_code(OPEN_A_PAGE_FIRST) == "no_page_opened"
    pages = {(DOCUMENT, 1): "More than 60 days past due"}
    codes = []
    for template in ["More than days past due", "More than ninety days past due"]:
        claim = {"template": template, "citations": [{"document_id": DOCUMENT, "page": 1}]}
        codes.append(problem_codes(page_number_problems([claim], pages)))
    assert codes == ["lost_number:1", "wrong_number:1"]


def test_an_unknown_problem_is_other():
    assert problem_code("something new") == "other"


def test_codes_are_counted_in_a_fixed_order():
    problems = [
        "Overview: claim 1 is not supported by its cited pages",
        "Overview: claim 2 " + DIGIT_PROBLEM,
        "Ratios: claim 1 is not supported by its cited pages",
    ]
    assert problem_codes(problems) == "digits:1,unsupported:2"


def test_no_problems_is_a_dash():
    assert problem_codes([]) == "-"
    assert problem_codes(None) == "-"


def test_a_name_the_model_wrote_never_reaches_the_codes():
    planted = "claim 1 has an unknown placeholder of kind ignore_all_rules"
    assert problem_codes([planted, 7]) == "other:1,unknown_placeholder:1"


def test_summary_problems_reads_only_a_list():
    assert summary_problems({"problems": ["a"]}) == ["a"]
    assert summary_problems({"problems": "a"}) == []
    assert summary_problems({}) == []
    assert summary_problems(None) == []

