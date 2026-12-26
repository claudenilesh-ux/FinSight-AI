# Short codes for the problems the claim checks and the critic find (Gemini real runs,
# 2026-12-23). A log line may show only these codes: they are fixed words, while a
# problem's own text can name a document id or a ratio the model wrote.
#
# Each problem text is matched against PHRASES in order; the first phrase found in the
# text gives its code. A problem that matches no phrase is "other".

# (phrase in the problem text, code). More specific phrases come first.
PHRASES = [
    ("the memo needs the sections", "sections"),
    ("arguments for ", "arguments"),
    ("is empty", "empty"),
    ("is longer than", "too_long"),
    ("has a digit", "digits"),
    ("has a number word", "number_words"),
    ("broken placeholder", "broken_placeholder"),
    ("unknown placeholder", "unknown_placeholder"),
    ("has a placeholder; risks quote", "risk_placeholder"),
    ("needs no placeholder", "document_placeholder"),
    ("open a page with get_page", "no_page_opened"),
    ("the documents have the lines in results", "risk_lines_left"),
    ("the documents have a line about late payments", "late_payments_left_out"),
    ("could not be searched yet", "document_unchecked"),
    ("leaves out a number of its cited page", "lost_number"),
    ("gives a number that its cited pages do not", "wrong_number"),
    ("may cite only pages", "risk_citation"),
    ("which has no sample limit", "no_limit"),
    ("which has no value", "no_value"),
    ("which was not found", "figure_not_found"),
    ("which is not part of the", "outside_statement"),
    ("right before its placeholder", "label_missing"),
    ("without its value", "limit_without_value"),
    ("writes a ratio result in words", "result_in_words"),
    ("has no citation", "no_citation"),
    ("citations", "too_many_citations"),
    ("the loan request; only the writer", "loan_request"),
    ("uses the loan request but does not cite it", "uncited_loan_request"),
    ("cites the loan request but does not use it", "unused_loan_request"),
    ("but does not cite its page", "uncited_figure"),
    ("but does not cite it", "uncited_ratio"),
    ("but does not use it", "unused_ratio_citation"),
    ("cites an unknown ratio", "unknown_ratio"),
    ("not read", "unread_page"),
    ("is not in this case", "page_not_in_case"),
    ("is not supported by its cited pages", "unsupported"),
    ("its sources do not support", "unsupported"),
    ("says that no risks were found", "no_risks_claim"),
    ("states a credit decision", "decision"),
    ("repeats an instruction", "instruction"),
    ("personal identifier", "personal_data"),
    ("needs review but is not in the memo", "missing_ratio"),
    ("needs 1 to", "claim_count"),
    ("need 1 to", "claim_count"),
    ("need 0 to", "claim_count"),
    (" repeats ", "repeated_claim"),
]


# The code of one problem text.
def problem_code(problem: str) -> str:
    for phrase, code in PHRASES:
        if phrase in problem:
            return code
    return "other"


# "code:count" pairs in a fixed order, such as "unsupported:2,digits:1"; "-" for none.
def problem_codes(problems) -> str:
    if not isinstance(problems, list) or len(problems) == 0:
        return "-"
    counts = {}
    for problem in problems:
        code = "other"
        if isinstance(problem, str):
            code = problem_code(problem)
        counts[code] = counts.get(code, 0) + 1
    parts = []
    for code in sorted(counts):
        parts.append(f"{code}:{counts[code]}")
    return ",".join(parts)


# The problems of a step's summary, or [] when it has none.
def summary_problems(summary) -> list:
    if not isinstance(summary, dict):
        return []
    problems = summary.get("problems")
    if not isinstance(problems, list):
        return []
    return problems
