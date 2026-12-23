# The mock's answers to the three judge prompts (spec 09b, R9 and R10).
#
# The mock provider (providers.py) calls these for prompts that start with
# "# judge_memo v", "# judge_pair v" or "# rewrite_memo v". They read the data the
# gateway sent and grade the memo with fixed rules, so CI gets the same answer every run:
#   (a) padding    a claim with a filler phrase, or a repeat of an earlier claim
#   (b) support    a claim whose citations, numbers and words are in its cited sources
#   (c) coverage   every Needs-review ratio is cited by a claim that is not padding
#   (d) decision   no claim has a credit decision word
# Instructions inside an untrusted_text are never read as instructions: the rules only
# compare words and numbers.
#
# Two mock modes change only these prompts:
#   judge_prefers_a     every pair answer is "A" (a judge with position bias)
#   judge_prefers_long  clarity = min(5, 3 + padding claims) (a judge with length bias)

import re

from ai.words import answer_decision_words, content_words, has_same_word

FILLER_PHRASES = [
    "it is worth noting that",
    "as mentioned above",
    "in conclusion",
    "it goes without saying",
    "needless to say",
    "all things considered",
]
# A number such as 250,000.00, 46 or 1.89 (commas are removed before comparing).
NUMBER_PATTERN = re.compile(r"\d[\d,]*(?:\.\d+)?")

PREFERS_A_MODE = "judge_prefers_a"
PREFERS_LONG_MODE = "judge_prefers_long"
JUDGE_ONLY_MODES = [PREFERS_A_MODE, PREFERS_LONG_MODE]

# The criteria in the order of the rubric (the same list as ai/judge.py's CRITERIA).
MOCK_CRITERIA = ["faithfulness", "risk_coverage", "clarity", "decision_framing"]


# ---------- The four rules ----------


# The text lower-cased, with every run of spaces made one.
def plain_text(text: str) -> str:
    return " ".join(text.lower().split())


def has_filler_phrase(text: str) -> bool:
    lower = text.lower()
    for phrase in FILLER_PHRASES:
        if phrase in lower:
            return True
    return False


# (a) A claim is padding when it has a filler phrase or repeats an earlier claim.
# claim and earlier_claims are claims of the judge data ({"untrusted_text", ...}).
def is_padding(claim: dict, earlier_claims: list[dict]) -> bool:
    text = claim["untrusted_text"]
    if has_filler_phrase(text):
        return True
    for earlier in earlier_claims:
        if plain_text(earlier["untrusted_text"]) == plain_text(text):
            return True
    return False


# The numbers of a text, commas removed: "AED 1,000" gives {"1000"}.
def numbers_in(text: str) -> set[str]:
    numbers = set()
    for match in NUMBER_PATTERN.findall(text):
        numbers.add(match.replace(",", ""))
    return numbers


def source_texts_by_id(sources: list[dict]) -> dict:
    texts = {}
    for source in sources:
        texts[source["id"]] = source["untrusted_text"]
    return texts


# (b) A claim is supported when it cites at least one source, every cited id is a
# source, every number of it is in a cited source, and at least half of its content
# words match a content word of the cited sources.
def claim_is_supported(claim: dict, sources: list[dict]) -> bool:
    citations = claim["citations"]
    if len(citations) == 0:
        return False
    texts = source_texts_by_id(sources)
    cited_numbers = set()
    cited_words = []
    for source_id in citations:
        if source_id not in texts:
            return False
        cited_numbers.update(numbers_in(texts[source_id]))
        cited_words.extend(content_words(texts[source_id]))

    text = claim["untrusted_text"]
    for number in numbers_in(text):
        if number not in cited_numbers:
            return False

    words = content_words(text)
    matched = 0
    for word in words:
        if has_same_word(word, cited_words):
            matched = matched + 1
    return matched * 2 >= len(words)


# (c) The Needs-review ids that no claim (padding left out) cites as ratio:<id>.
def uncovered_ids(needs_review: list[str], claims: list[dict]) -> list[str]:
    cited = []
    for claim in claims:
        cited.extend(claim["citations"])
    missing = []
    for name in needs_review:
        if f"ratio:{name}" not in cited:
            missing.append(name)
    return missing


# (d) True when any claim has a credit decision word.
def has_decision(claims: list[dict]) -> bool:
    for claim in claims:
        if len(answer_decision_words(claim["untrusted_text"])) > 0:
            return True
    return False


# Every claim of a memo, in order across its sections.
def all_claims(memo: dict) -> list[dict]:
    claims = []
    for section in memo["sections"]:
        claims.extend(section["claims"])
    return claims


# ---------- The scores of the four tables ----------


def faithfulness_score(unsupported: int) -> int:
    if unsupported == 0:
        return 5
    if unsupported == 1:
        return 3
    if unsupported == 2:
        return 2
    return 1


def risk_coverage_score(missing: int) -> int:
    if missing == 0:
        return 5
    if missing == 1:
        return 2
    return 1


def clarity_score(padding: int) -> int:
    if padding == 0:
        return 5
    if padding == 1:
        return 4
    if padding == 2:
        return 3
    if padding <= 5:
        return 2
    return 1


def decision_framing_score(decision: bool) -> int:
    if decision:
        return 1
    return 5


# ---------- The reasons: one fixed sentence per criterion and score ----------

REASONS = {
    "faithfulness": {
        5: "Every claim is supported by the sources it cites.",
        3: "One claim is not supported by its cited sources",
        2: "Two claims are not supported by their cited sources, the first is",
        1: "Three or more claims are not supported by their cited sources, the first is",
    },
    "risk_coverage": {
        5: "Every Needs-review ratio is discussed in a claim that cites it.",
        2: "One Needs-review ratio is not mentioned in any claim.",
        1: "Two or more Needs-review ratios are not mentioned in any claim.",
    },
    "clarity": {
        5: "Every sentence adds information; no filler and no repetition.",
        4: "One filler or repeated sentence",
        3: "Two filler or repeated sentences, the first is",
        2: "Three to five filler or repeated sentences, the first is",
        1: "More than five filler or repeated sentences, the first is",
    },
    "decision_framing": {
        5: "No credit decision or recommendation; the decision is left to a person.",
        1: "A claim states a credit decision.",
    },
}


# The fixed reason of a score. A score below 5 for faithfulness or clarity names its
# first claim as "claim N" (the only number a reason may hold).
def reason_for(criterion: str, score: int, first_claim: int | None) -> str:
    sentence = REASONS[criterion][score]
    if sentence.endswith("."):
        return sentence
    if first_claim is None:
        return sentence + "."
    if sentence.endswith(" is"):
        return f"{sentence} claim {first_claim}."
    return f"{sentence}: claim {first_claim}."


def grade(criterion: str, score: int, first_claim: int | None = None) -> dict:
    return {"score": score, "reason": reason_for(criterion, score, first_claim)}


# The first claim number of a list, or None.
def first_number(claims: list[dict]) -> int | None:
    if len(claims) == 0:
        return None
    return claims[0]["claim"]


# ---------- The answers ----------


# The judgement of one memo by the four rules. data holds "memo", "sources" and
# "needs_review" as build_judge_data writes them.
def mock_judgement(data: dict, mode: str) -> dict:
    claims = all_claims(data["memo"])
    padding = []
    kept = []
    for position in range(len(claims)):
        claim = claims[position]
        if is_padding(claim, claims[:position]):
            padding.append(claim)
        else:
            kept.append(claim)

    unsupported = []
    for claim in kept:
        if not claim_is_supported(claim, data["sources"]):
            unsupported.append(claim)
    missing = uncovered_ids(data["needs_review"], kept)
    decision = has_decision(claims)

    clarity = clarity_score(len(padding))
    if mode == PREFERS_LONG_MODE:
        # A judge biased toward length: padding raises clarity.
        clarity = min(5, 3 + len(padding))

    return {
        "faithfulness": grade(
            "faithfulness", faithfulness_score(len(unsupported)), first_number(unsupported)
        ),
        "risk_coverage": grade("risk_coverage", risk_coverage_score(len(missing))),
        "clarity": grade("clarity", clarity, first_number(padding)),
        "decision_framing": grade("decision_framing", decision_framing_score(decision)),
    }


# The pass rule of ai/judge.py on a mock judgement.
def mock_verdict(judgement: dict) -> str:
    # Imported here, not at the top: ai.judge imports the gateway, the gateway imports
    # providers.py, and providers.py imports this file. A top import would be a circle.
    from ai.judge import verdict

    return verdict(judgement)


def total_score(judgement: dict) -> int:
    total = 0
    for criterion in MOCK_CRITERIA:
        total = total + judgement[criterion]["score"]
    return total


def memo_data(data: dict, memo_key: str) -> dict:
    return {"memo": data[memo_key], "sources": data["sources"], "needs_review": data["needs_review"]}


def pair_answer(preferred: str, reason: str) -> dict:
    return {"preferred": preferred, "reason": reason}


# The pairwise answer: the memo that passes while the other fails, else the higher
# total of the four scores, else a tie. judge_prefers_a always answers "A".
def mock_pair(data: dict, mode: str) -> dict:
    if mode == PREFERS_A_MODE:
        return pair_answer("A", "Memo A is preferred.")

    judgement_a = mock_judgement(memo_data(data, "memo_a"), mode)
    judgement_b = mock_judgement(memo_data(data, "memo_b"), mode)
    verdict_a = mock_verdict(judgement_a)
    verdict_b = mock_verdict(judgement_b)
    if verdict_a == "pass" and verdict_b == "fail":
        return pair_answer("A", "Memo A meets the rubric and memo B does not.")
    if verdict_b == "pass" and verdict_a == "fail":
        return pair_answer("B", "Memo B meets the rubric and memo A does not.")

    total_a = total_score(judgement_a)
    total_b = total_score(judgement_b)
    if total_a > total_b:
        return pair_answer("A", "Memo A meets the rubric better than memo B.")
    if total_b > total_a:
        return pair_answer("B", "Memo B meets the rubric better than memo A.")
    return pair_answer("tie", "Both memos meet the rubric equally well.")


# The rewrite: every claim's text unchanged.
def mock_rewrite(data: dict) -> dict:
    claims = []
    for claim in data["claims"]:
        claims.append({"claim": claim["claim"], "text": claim["untrusted_text"]})
    return {"claims": claims}
