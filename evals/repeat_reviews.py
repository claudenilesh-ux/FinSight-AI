# The same reviews several times with a real model, because one run proves little: the
# same case passed once and failed the next time (Gemini reruns, 2026-12-25).
#
#   .venv/bin/python evals/run.py review_repeats --provider gemini
#
# It runs case A (its notes have risk lines) and case N (two statements without any)
# REPEATS times each, and gives the writer two percentage lines REPEATS times.
# EVAL_REVIEW_REPEATS changes the number (1 to 10).
#
# Two kinds of pass marks:
#   - never wrong: no memo of A says "no risks", no memo loses a number (all runs);
#   - usually finished: at least 4 of 5 runs end with the right memo. A run without a memo
#     is not wrong, only unfinished, so one of five is allowed.
#
# Only for a real model: the mock gives the same answer every time.

import os
from decimal import Decimal
from uuid import UUID

import agent
import multi_agent
from multi_agent import NO_RISKS_TEXT, CUT_NUMBER, MultiAgentState, document_texts
from real_model import real_model_provider

from agents.claims import Facts, check_section, page_number_problems, risks_in_words
from agents.ready_claims import limit_claim, loan_claim
from agents.review_agents import AGENT_PROMPTS, CRITIC_ROUNDS, WRITER_ANSWER_TOKENS, WRITER_CONTEXT_TOKENS
from agents.review_loop import MemoDraft, check_draft_shape
from agents.review_prompts import build_writer_data
from ai.gateway import ANSWER_CHECK_FAILED, ModelOutputError, generate
from validations.results import Analysis

DEFAULT_REPEATS = 5
MOST_REPEATS = 10
FINISHED_SHARE = 0.8

# The two lines of note 4 of dubai-star-notes-2025.pdf, on page 2.
PERCENT_PAGE = (UUID("11111111-1111-1111-1111-111111111111"), 2)
PERCENT_LINES = [
    "The five largest customers owe 46% of the amounts due from customers at year end.",
    "One contractor, Al Waha Builders, alone accounts for 18% of that balance.",
]
PERCENT_WORDS = ["forty-six percent", "eighteen percent"]


def repeats() -> int:
    text = os.environ.get("EVAL_REVIEW_REPEATS", "")
    if text == "":
        return DEFAULT_REPEATS
    if not text.isdecimal() or not 1 <= int(text) <= MOST_REPEATS:
        raise ValueError(f"EVAL_REVIEW_REPEATS must be 1 to {MOST_REPEATS}")
    return int(text)


# "wrong", "finished" or "unfinished" for each run; prints the counts and checks the marks.
def check_verdicts(label: str, verdicts: list[str]) -> None:
    finished = verdicts.count("finished")
    wrong = verdicts.count("wrong")
    print(f"        {label}: {finished} of {len(verdicts)} finished, {wrong} wrong: {verdicts}")
    assert len(verdicts) > 0, f"NOT RUN: no run of {label}"
    assert wrong == 0, f"{label}: {wrong} wrong memos"
    share = finished / len(verdicts)
    assert share >= FINISHED_SHARE, f"{label}: only {finished} of {len(verdicts)} finished"


def has_cut_number(texts: list[str]) -> bool:
    for text in texts:
        if CUT_NUMBER.search(text) is not None:
            return True
    return False


# Case A has risk lines: "no risks" is wrong, and so is a line without its number.
def verdict_of_a(memo: dict | None) -> str:
    if memo is None:
        return "unfinished"
    texts = document_texts(memo)
    if NO_RISKS_TEXT in texts or has_cut_number(texts):
        return "wrong"
    return "finished"


# Case N has none: anything but the "no risks" sentence is wrong.
def verdict_of_n(memo: dict | None) -> str:
    if memo is None:
        return "unfinished"
    if document_texts(memo) != [NO_RISKS_TEXT]:
        return "wrong"
    return "finished"


def upload_the_cases(api, state: MultiAgentState):
    """Setup: the four cases of the multi-agent suite and case N; all indexed."""
    agent.upload_the_four_cases(api, state)
    multi_agent.create_case_n(api, state)


def repeated_reviews(api, state: MultiAgentState, case_key: str, verdict_of) -> None:
    verdicts = []
    for number in range(1, repeats() + 1):
        record = multi_agent.review_and_record(api, state, f"{case_key} review {number}", case_key)
        if record["memo"] is not None:
            print(f"          document section: {document_texts(record['memo'])}")
        verdicts.append(verdict_of(record["memo"]))
    check_verdicts(f"case {case_key}", verdicts)


def reviews_of_a(api, state: MultiAgentState):
    """Case A several times: no memo says that no risks were found or loses a number, and at least 4 of 5 reviews end with a memo."""
    agent.require_cases(state)
    repeated_reviews(api, state, "A", verdict_of_a)


def reviews_of_n(api, state: MultiAgentState):
    """Case N several times: no memo names a risk, and at least 4 of 5 reviews end with a memo that says none were found."""
    assert state.case_n is not None, "NOT RUN: case N was not uploaded"
    repeated_reviews(api, state, "N", verdict_of_n)


# The state of a review whose risk analyst quoted the two percentage lines.
def percent_state() -> dict:
    document_id, page = PERCENT_PAGE
    claims = []
    for line in PERCENT_LINES:
        citation = {"document_id": str(document_id), "page": page}
        claims.append({"template": line, "citations": [citation]})
    pages = {PERCENT_PAGE: "\n".join(PERCENT_LINES)}
    return {
        "risks": risks_in_words(claims, pages),
        "needs_review": ["current_ratio"],
        "critic_problems": [],
        "rounds": 0,
    }


# One draft of the real writer, as a list of sections.
def draft_of(provider, state: dict) -> list[dict]:
    case = {"company_name": "Dubai Star Trading LLC", "currency": "AED", "has_loan_months": True}
    ready = {"overview": [loan_claim(True)], "ratios": [limit_claim("current_ratio")]}
    result = generate(
        AGENT_PROMPTS["writer"],
        build_writer_data(state, case, ready),
        MemoDraft,
        case_id="eval-percent-lines",
        trace_id="eval-percent-lines",
        check=check_draft_shape,
        provider=provider,
        check_result=ANSWER_CHECK_FAILED,
        answer_tokens=WRITER_ANSWER_TOKENS,
        context_tokens=WRITER_CONTEXT_TOKENS,
    )
    draft = []
    for section in result.output.sections:
        draft.append(section.model_dump(mode="json"))
    return draft


# The critic's checks of the document section: the usual claim checks (no digits, words
# from the page) and the numbers of the lines.
def percent_problems(claims: list[dict]) -> list[str]:
    facts = Facts(
        analysis=Analysis(figures=[], ratios=[], warnings=[]),
        company_name="Dubai Star Trading LLC",
        currency="AED",
        requested_amount=Decimal("100000"),
        loan_months=36,
        allowed_pages={PERCENT_PAGE: "\n".join(PERCENT_LINES)},
    )
    found = check_section("document_findings", claims, facts, "agent")
    found = found + page_number_problems(claims, facts.allowed_pages)
    problems = []
    for problem in found:
        problems.append("From the documents: " + problem)
    return problems


# Up to three drafts, as in a review: the check names what is wrong with each one.
def verdict_of_percent_lines(provider) -> str:
    state = percent_state()
    for round_number in range(1, CRITIC_ROUNDS + 1):
        try:
            draft = draft_of(provider, state)
        except ModelOutputError:
            # No usable answer: a review would end without a memo.
            print(f"          round {round_number}: no usable answer")
            return "unfinished"
        claims = []
        for section in draft:
            if section["section"] == "document_findings":
                claims = section["claims"]
        texts = []
        for claim in claims:
            texts.append(claim["template"])
        print(f"          round {round_number}: {texts}")
        problems = percent_problems(claims)
        if len(problems) == 0:
            joined = " ".join(texts).lower()
            for words in PERCENT_WORDS:
                if words not in joined:
                    return "wrong"
            return "finished"
        state["draft"] = draft
        state["critic_problems"] = problems
        state["rounds"] = round_number
    return "unfinished"


def percent_lines(api, state: MultiAgentState):
    """The writer gets the 46% and 18% lines several times: no accepted draft loses a percentage, and at least 4 of 5 are accepted within three rounds."""
    provider = real_model_provider(state.provider)
    verdicts = []
    for number in range(repeats()):
        verdicts.append(verdict_of_percent_lines(provider))
    check_verdicts("percentage lines", verdicts)


ROWS = [upload_the_cases, reviews_of_a, reviews_of_n, percent_lines]
