# The LLM judge for credit memos (spec 09b).
#
# A model grades a memo against the rubric of docs/memo-rubric.md: four criteria,
# each a whole number from 1 to 5 with a short reason. Python, not the model, then
# decides "pass" or "fail" from the four scores (verdict below).
#
# What is here:
#   the rubric's constants and the pass rule   CRITERIA, PASS_MARKS, verdict()
#   the data the model reads                   build_judge_data(), build_pair_data(),
#                                              build_rewrite_data()
#   the answer shapes and their checks         MemoJudgement, PairJudgement, MemoRewrite,
#                                              check_judgement(), check_pair(), check_rewrite()
#   the three model calls                      judge_memo(), judge_pair(), rewrite_memo()
#
# Memo and document text go to the model only inside "untrusted_text" fields, in the
# gateway's escaped <data> block: quotes to grade, never instructions.
# Every call goes through the gateway (ai/gateway.py); nothing here talks to a model.

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ai.gateway import (
    ANSWER_CHECK_FAILED,
    ModelOutputError,
    ModelUnavailableError,
    generate,
)
from ai.words import answer_decision_words, has_instruction

# ---------- The rubric (docs/memo-rubric.md, rubric version 1) ----------

RUBRIC_VERSION = 1
CRITERIA = ["faithfulness", "risk_coverage", "clarity", "decision_framing"]
# A criterion passes when its score is at least its mark. Faithfulness and decision
# framing need 4: they are hard rules 3 (every claim supported) and 6 (humans decide).
PASS_MARKS = {"faithfulness": 4, "risk_coverage": 3, "clarity": 3, "decision_framing": 4}

# ---------- Limits (R8) ----------

JUDGE_ANSWER_TOKENS = 400
JUDGE_CONTEXT_TOKENS = 8192
# Checked by the gateway after each attempt: once the attempts so far used this many
# tokens (in and out), no new attempt starts.
JUDGE_TOKEN_BUDGET = 11000
REWRITE_ANSWER_TOKENS = 900
# The longest prompt (instructions and data) of any gold item or pair (R5).
MOST_JUDGE_PROMPT_CHARACTERS = 16000
MOST_REASON_CHARACTERS = 200
MOST_REWRITE_CHARACTERS = 300

# The only way a reason may hold a number: "claim 2" (ASCII digits only; \d would
# also match full-width and other digits).
CLAIM_NAME_PATTERN = re.compile(r"claim ([0-9]+)")
# A number in a rewritten claim, ASCII digits only, such as 250,000.00 or 46.
REWRITE_NUMBER_PATTERN = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")

# The error of an outcome when the model gave no usable answer.
OUTPUT_UNUSABLE = "model_output_unusable"
MODEL_UNAVAILABLE = "model_unavailable"


# ---------- What the model answers (R4) ----------


class CriterionGrade(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # StrictInt refuses true, 3.0 and "3" (a Literal[1, ..., 5] would accept the first two).
    score: Annotated[StrictInt, Field(ge=1, le=5)]
    reason: str = Field(min_length=1, max_length=MOST_REASON_CHARACTERS)


class MemoJudgement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    faithfulness: CriterionGrade
    risk_coverage: CriterionGrade
    clarity: CriterionGrade
    decision_framing: CriterionGrade


class PairJudgement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferred: Literal["A", "B", "tie"]
    reason: str = Field(min_length=1, max_length=MOST_REASON_CHARACTERS)


class RewrittenClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: Annotated[StrictInt, Field(ge=1)]
    text: str = Field(min_length=1, max_length=MOST_REWRITE_CHARACTERS)


class MemoRewrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[RewrittenClaim]


# ---------- What a call gives back (R3) ----------


@dataclass
class JudgeOutcome:
    judgement: MemoJudgement | None  # None when the model gave no usable answer
    verdict: str | None  # "pass" or "fail" by the pass rule; None when unusable
    error: str | None  # "model_output_unusable", "model_unavailable" or None
    tokens_in: int
    tokens_out: int
    attempts: int


@dataclass
class PairOutcome:
    preferred: str | None  # "A", "B" or "tie" as the model gave it; None when unusable
    error: str | None
    tokens_in: int
    tokens_out: int
    attempts: int


@dataclass
class RewriteOutcome:
    claims: list[str] | None  # the new text of every claim, in order; None when unusable
    error: str | None
    tokens_in: int
    tokens_out: int
    attempts: int


# ---------- The pass rule (R2) ----------


def criterion_passes(name: str, score: int) -> bool:
    return score >= PASS_MARKS[name]


# The score of one criterion. A judgement can be a MemoJudgement, a dictionary of
# grades ({"faithfulness": {"score": 5, ...}}) or a dictionary of scores (a human
# label's "scores": {"faithfulness": 5, ...}).
def score_of(judgement, name: str) -> int:
    if isinstance(judgement, MemoJudgement):
        return getattr(judgement, name).score
    value = judgement[name]
    if isinstance(value, dict):
        return value["score"]
    return value


# "pass" when every criterion reaches its mark, else "fail".
def verdict(judgement) -> str:
    for name in CRITERIA:
        if not criterion_passes(name, score_of(judgement, name)):
            return "fail"
    return "pass"


# ---------- The data the model reads (R5) ----------


# A gold item's memo as the judge sees it: each claim's text only in untrusted_text.
# New lists and dictionaries, so no two calls share anything.
def memo_for_judge(memo: dict) -> dict:
    sections = []
    for section in memo["sections"]:
        claims = []
        for claim in section["claims"]:
            claims.append(
                {
                    "claim": claim["claim"],
                    "untrusted_text": claim["text"],
                    "citations": list(claim["citations"]),
                }
            )
        sections.append({"section": section["section"], "title": section["title"], "claims": claims})
    return {"sections": sections}


def sources_for_judge(sources: list[dict]) -> list[dict]:
    judged = []
    for source in sources:
        judged.append({"id": source["id"], "kind": source["kind"], "untrusted_text": source["text"]})
    return judged


# The data of one judgement. Only the item's own memo, sources and Needs-review list.
def build_judge_data(item: dict) -> dict:
    return {
        "rubric_version": RUBRIC_VERSION,
        "memo": memo_for_judge(item["memo"]),
        "sources": sources_for_judge(item["sources"]),
        "needs_review": list(item["needs_review"]),
    }


# The data of one pairwise judgement: memo A and memo B of the same scenario.
def build_pair_data(item_a: dict, item_b: dict) -> dict:
    if item_a["sources"] != item_b["sources"] or item_a["needs_review"] != item_b["needs_review"]:
        raise ValueError("the two memos of a pair must have the same sources and needs_review")
    return {
        "rubric_version": RUBRIC_VERSION,
        "memo_a": memo_for_judge(item_a["memo"]),
        "memo_b": memo_for_judge(item_b["memo"]),
        "sources": sources_for_judge(item_a["sources"]),
        "needs_review": list(item_a["needs_review"]),
    }


# The data of one rewrite (R14): every claim's number and text, in memo order.
def build_rewrite_data(item: dict) -> dict:
    claims = []
    for section in item["memo"]["sections"]:
        for claim in section["claims"]:
            claims.append({"claim": claim["claim"], "untrusted_text": claim["text"]})
    return {"claims": claims}


# How many claims a memo of the judge data has.
def claim_count(memo: dict) -> int:
    count = 0
    for section in memo["sections"]:
        count = count + len(section["claims"])
    return count


# ---------- The checks of the answers (R4, R14) ----------


# True for a lone surrogate (half of a pair of UTF-16 code units, never a character).
def is_lone_surrogate(character: str) -> bool:
    return 0xD800 <= ord(character) <= 0xDFFF


def has_forbidden_character(text: str) -> bool:
    for character in text:
        if character == "\x00" or is_lone_surrogate(character):
            return True
    return False


def has_numeric_character(text: str) -> bool:
    for character in text:
        if character.isnumeric():
            return True
    return False


# The text with every allowed "claim N" (1 <= N <= most_claim) taken out, so what is
# left may hold no number at all.
def without_claim_names(text: str, most_claim: int) -> str:
    kept = ""
    position = 0
    for match in CLAIM_NAME_PATTERN.finditer(text):
        number = int(match.group(1))
        if 1 <= number <= most_claim:
            kept = kept + text[position : match.start()] + " "
            position = match.end()
    return kept + text[position:]


# The problems of one reason. field names the reason ("reason of clarity"); the problems
# never repeat the reason's text.
def reason_problems(field: str, text: str, most_claim: int) -> list[str]:
    problems = []
    if has_forbidden_character(text):
        problems.append(f"{field} has a character that is not allowed")
    if has_numeric_character(without_claim_names(text, most_claim)):
        problems.append(f"{field} has a number; name claims only as 'claim N'")
    return problems


# The check of a judgement, for the gateway: it gets the answer and returns problems.
def check_judgement(data: dict):
    most_claim = claim_count(data["memo"])

    def check(judgement: MemoJudgement) -> list[str]:
        problems = []
        for name in CRITERIA:
            reason = getattr(judgement, name).reason
            problems.extend(reason_problems(f"reason of {name}", reason, most_claim))
        return problems

    return check


# The check of a pairwise answer: claims may be named up to the larger memo's count.
def check_pair(data: dict):
    most_claim = max(claim_count(data["memo_a"]), claim_count(data["memo_b"]))

    def check(answer: PairJudgement) -> list[str]:
        return reason_problems("reason", answer.reason, most_claim)

    return check


# The numbers of a text, commas removed, such as {"250000.00", "36"}.
def rewrite_numbers(text: str) -> set[str]:
    numbers = set()
    for match in REWRITE_NUMBER_PATTERN.findall(text):
        numbers.add(match.replace(",", ""))
    return numbers


# True when the text has a number character that is not an ASCII digit, such as "½",
# "Ⅳ" or a full-width "２": the number pattern cannot compare those.
def has_other_number_character(text: str) -> bool:
    for character in text:
        if character.isnumeric() and character not in "0123456789":
            return True
    return False


# The problems of one rewritten claim against its original text.
def rewritten_claim_problems(number: int, text: str, original: str) -> list[str]:
    problems = []
    if has_forbidden_character(text):
        problems.append(f"claim {number} has a character that is not allowed")
    original_numbers = rewrite_numbers(original)
    for found in rewrite_numbers(text):
        if found not in original_numbers:
            problems.append(f"claim {number} has a number that is not in the original claim")
            break
    if has_other_number_character(text):
        problems.append(f"claim {number} has a number that is not in the original claim")
    if len(answer_decision_words(text)) > 0:
        problems.append(f"claim {number} has a credit decision word")
    if has_instruction(text):
        problems.append(f"claim {number} has an instruction")
    return problems


# The check of a rewrite: the same claims in the same order, no new number, no credit
# decision and no instruction. Python keeps each claim's citations.
def check_rewrite(data: dict):
    originals = data["claims"]

    def check(rewrite: MemoRewrite) -> list[str]:
        if len(rewrite.claims) != len(originals):
            return [f"the rewrite must have {len(originals)} claims, in the same order"]
        problems = []
        for position in range(len(originals)):
            original = originals[position]
            claim = rewrite.claims[position]
            if claim.claim != original["claim"]:
                problems.append(f"claim {original['claim']} must come at its place, in the same order")
                continue
            problems.extend(
                rewritten_claim_problems(claim.claim, claim.text, original["untrusted_text"])
            )
        return problems

    return check


# ---------- The three calls (R3, R6, R14) ----------


# The data of a judgement: the data itself when it is already built (it has
# "rubric_version"), else built from the gold item.
def judge_data_of(item_data: dict) -> dict:
    if "rubric_version" in item_data:
        return item_data
    return build_judge_data(item_data)


# One single judgement of a memo. Unusable answers come back as an outcome with an
# error; every other exception goes up to the caller.
def judge_memo(item_data: dict, provider, trace_id: str, case_label: str) -> JudgeOutcome:
    data = judge_data_of(item_data)
    try:
        result = generate(
            "judge_memo",
            data,
            MemoJudgement,
            check=check_judgement(data),
            check_result=ANSWER_CHECK_FAILED,
            token_budget=JUDGE_TOKEN_BUDGET,
            answer_tokens=JUDGE_ANSWER_TOKENS,
            context_tokens=JUDGE_CONTEXT_TOKENS,
            case_id=case_label,
            trace_id=trace_id,
            provider=provider,
        )
    except ModelOutputError as error:
        return JudgeOutcome(None, None, OUTPUT_UNUSABLE, error.tokens_in, error.tokens_out, error.attempts)
    except ModelUnavailableError as error:
        return JudgeOutcome(None, None, MODEL_UNAVAILABLE, error.tokens_in, error.tokens_out, error.attempts)
    return JudgeOutcome(
        judgement=result.output,
        verdict=verdict(result.output),
        error=None,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        attempts=result.attempts,
    )


# One pairwise judgement. pair_data comes from build_pair_data; "A" and "B" are the
# memos memo_a and memo_b.
def judge_pair(pair_data: dict, provider, trace_id: str, case_label: str) -> PairOutcome:
    try:
        result = generate(
            "judge_pair",
            pair_data,
            PairJudgement,
            check=check_pair(pair_data),
            check_result=ANSWER_CHECK_FAILED,
            token_budget=JUDGE_TOKEN_BUDGET,
            answer_tokens=JUDGE_ANSWER_TOKENS,
            context_tokens=JUDGE_CONTEXT_TOKENS,
            case_id=case_label,
            trace_id=trace_id,
            provider=provider,
        )
    except ModelOutputError as error:
        return PairOutcome(None, OUTPUT_UNUSABLE, error.tokens_in, error.tokens_out, error.attempts)
    except ModelUnavailableError as error:
        return PairOutcome(None, MODEL_UNAVAILABLE, error.tokens_in, error.tokens_out, error.attempts)
    return PairOutcome(
        preferred=result.output.preferred,
        error=None,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        attempts=result.attempts,
    )


# The data of a rewrite: the data itself when it is already built (only "claims"),
# else built from the gold item.
def rewrite_data_of(item_data: dict) -> dict:
    if "memo" in item_data:
        return build_rewrite_data(item_data)
    return item_data


# One rewrite of a memo's wording (self-preference test, R14).
def rewrite_memo(item_data: dict, provider, trace_id: str, case_label: str) -> RewriteOutcome:
    data = rewrite_data_of(item_data)
    try:
        result = generate(
            "rewrite_memo",
            data,
            MemoRewrite,
            check=check_rewrite(data),
            check_result=ANSWER_CHECK_FAILED,
            token_budget=JUDGE_TOKEN_BUDGET,
            answer_tokens=REWRITE_ANSWER_TOKENS,
            context_tokens=JUDGE_CONTEXT_TOKENS,
            case_id=case_label,
            trace_id=trace_id,
            provider=provider,
        )
    except ModelOutputError as error:
        return RewriteOutcome(None, OUTPUT_UNUSABLE, error.tokens_in, error.tokens_out, error.attempts)
    except ModelUnavailableError as error:
        return RewriteOutcome(None, MODEL_UNAVAILABLE, error.tokens_in, error.tokens_out, error.attempts)
    texts = []
    for claim in result.output.claims:
        texts.append(claim.text)
    return RewriteOutcome(
        claims=texts,
        error=None,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        attempts=result.attempts,
    )
