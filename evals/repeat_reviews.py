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
#     is not wrong, only unfinished, so one of five is allowed. A memo of A that leaves
#     out the overdue receivables is "incomplete": true, but not finished either.
#
# Each repeat has its own seed (42, 142, 242, ...), so the repeats are different samples:
# with one seed, two reviews were equal in all 21 steps. Only for Gemini: the mock and
# Ollama (temperature 0) give the same answer every time.
#
# When Gemini's daily quota is used up, the suite stops. The repeats that did not run
# are "NOT RUN": not wrong and not unfinished, and the row does not pass.

import os
from decimal import Decimal
from uuid import UUID

import agent
import multi_agent
from multi_agent import NO_RISKS_TEXT, CUT_NUMBER, MultiAgentState, document_texts
from real_model import real_model_provider

from agents.claims import Facts, check_section, page_number_problems, risks_in_words
from agents.ready_claims import loan_claim
from agents.review_agents import AGENT_PROMPTS, CRITIC_ROUNDS, WRITER_ANSWER_TOKENS, WRITER_CONTEXT_TOKENS
from agents.review_loop import MemoDraft, check_draft_shape
from agents.review_prompts import build_writer_data
from ai.gateway import ANSWER_CHECK_FAILED, ModelOutputError, ModelQuotaUsedUpError, generate
from ai.ratio_sentences import limit_claim
from validations.results import Analysis

DEFAULT_REPEATS = 5
MOST_REPEATS = 10
FINISHED_SHARE = 0.8

FIRST_SEED = 42
# A retry uses the seed + 2 or + 3, so the seeds of two repeats never meet.
SEED_STEP = 100


class QuotaUsedUp(Exception):
    """Gemini's daily quota is used up: nothing more can be measured today."""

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


def seed_of(number: int) -> int:
    return FIRST_SEED + (number - 1) * SEED_STEP


# Runs verdict_of_run(number) for each repeat and checks the marks. A used-up quota stops
# the repeats; the finished ones are still checked for a wrong memo.
def run_repeats(state: MultiAgentState, label: str, verdict_of_run) -> None:
    wanted = repeats()
    assert not quota_is_used_up(state), f"NOT RUN: {label}, Gemini's daily quota is used up"
    verdicts = []
    for number in range(1, wanted + 1):
        try:
            verdict = verdict_of_run(number)
        except QuotaUsedUp:
            state.quota_used_up = True
            break
        print(f"          {label}, repeat {number}, seed {seed_of(number)}: {verdict}")
        verdicts.append(verdict)
    if quota_is_used_up(state):
        print(f"        {label}: {verdicts}, then the quota was used up")
        assert "wrong" not in verdicts, f"{label}: {verdicts.count('wrong')} wrong memos"
        missing = wanted - len(verdicts)
        raise AssertionError(f"NOT RUN: {missing} of {wanted} repeats, Gemini's daily quota is used up")
    check_verdicts(label, verdicts)


def quota_is_used_up(state: MultiAgentState) -> bool:
    return getattr(state, "quota_used_up", False)


# True when an agent of the review stopped because of the daily quota.
def stopped_by_quota(run: dict) -> bool:
    for task in run["agents"]:
        if task["stop_reason"] == "model_quota":
            return True
    return run["stop_reason"] == "model_quota"


# "wrong", "incomplete", "finished" or "unfinished" for each run; prints the counts and checks the marks.
def check_verdicts(label: str, verdicts: list[str]) -> None:
    finished = verdicts.count("finished")
    wrong = verdicts.count("wrong")
    incomplete = verdicts.count("incomplete")
    counts = f"{finished} of {len(verdicts)} finished, {wrong} wrong, {incomplete} incomplete"
    print(f"        {label}: {counts}: {verdicts}")
    assert len(verdicts) > 0, f"NOT RUN: no run of {label}"
    assert wrong == 0, f"{label}: {wrong} wrong memos"
    share = finished / len(verdicts)
    assert share >= FINISHED_SHARE, f"{label}: only {finished} of {len(verdicts)} finished"


def has_cut_number(texts: list[str]) -> bool:
    for text in texts:
        if CUT_NUMBER.search(text) is not None:
            return True
    return False


# Case A has risk lines: "no risks" is wrong, and so is a line without its number. Its
# receivables of more than 60 days past due must be in the memo, or it is incomplete.
def verdict_of_a(memo: dict | None) -> str:
    if memo is None:
        return "unfinished"
    texts = document_texts(memo)
    if NO_RISKS_TEXT in texts or has_cut_number(texts):
        return "wrong"
    if "past due" not in " ".join(texts).lower():
        return "incomplete"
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


# Stops the current worker and starts one with the repeat's own seed.
def use_worker_with_seed(state: MultiAgentState, case_key: str, number: int) -> None:
    state.current_worker.stop()
    env = multi_agent.worker_env(state.provider, "normal")
    env["EVAL_GEMINI_SEED"] = str(seed_of(number))
    log_name = f"review-repeats-worker-{case_key}-{number}"
    state.use_worker(state.make_worker(env, log_name))


def repeated_reviews(api, state: MultiAgentState, case_key: str, verdict_of) -> None:
    def review_once(number: int) -> str:
        use_worker_with_seed(state, case_key, number)
        record = multi_agent.review_and_record(api, state, f"{case_key} review {number}", case_key)
        if record["memo"] is not None:
            print(f"          document section: {document_texts(record['memo'])}")
        elif stopped_by_quota(record["run"]):
            raise QuotaUsedUp()
        return verdict_of(record["memo"])

    run_repeats(state, f"case {case_key}", review_once)


def reviews_of_a(api, state: MultiAgentState):
    """Case A several times: no memo says that no risks were found or loses a number, and at least 4 of 5 reviews end with a memo that names the overdue receivables."""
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


# The real model with the repeat's own seed, in this process.
def provider_with_seed(name: str, number: int):
    old_value = os.environ.get("EVAL_GEMINI_SEED", "")
    os.environ["EVAL_GEMINI_SEED"] = str(seed_of(number))
    try:
        return real_model_provider(name)
    finally:
        os.environ["EVAL_GEMINI_SEED"] = old_value


def percent_lines(api, state: MultiAgentState):
    """The writer gets the 46% and 18% lines several times: no accepted draft loses a percentage, and at least 4 of 5 are accepted within three rounds."""

    def draft_once(number: int) -> str:
        provider = provider_with_seed(state.provider, number)
        try:
            return verdict_of_percent_lines(provider)
        except ModelQuotaUsedUpError:
            raise QuotaUsedUp() from None

    run_repeats(state, "percentage lines", draft_once)


# The percentage lines come first: they need the fewest calls.
ROWS = [upload_the_cases, percent_lines, reviews_of_a, reviews_of_n]
