# The judge suite's metrics (spec 09b, R15). Pure functions: no model, no file, no
# database. Every function that counts returns (agreeing, counted) as two whole
# numbers; the suite records agreeing / counted with the detail "<agreeing> of <counted>".
#
# An unusable judgement (the model's answer could not be used) is never left out: it
# counts as a disagreement, because leaving it out would raise the score.

import sys
from pathlib import Path

# The backend's own code (spec 09b, R16). Added at the end, so the eval modules of this
# folder always come first.
BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

from ai.judge import CRITERIA, criterion_passes  # noqa: E402

PASS = "pass"
FAIL = "fail"


# ---------- Small helpers ----------


def is_usable(outcome) -> bool:
    return outcome is not None and outcome.judgement is not None


def opposite(verdict: str) -> str:
    if verdict == PASS:
        return FAIL
    return PASS


def score_of(outcome, criterion: str) -> int:
    grade = getattr(outcome.judgement, criterion)
    return grade.score


# ---------- Verdicts ----------


def verdict_accuracy(expected: dict, outcomes: dict) -> tuple[int, int]:
    """How many of the expected verdicts the judge gave. Every expected id counts."""
    agreeing = 0
    counted = 0
    for item_id, expected_verdict in expected.items():
        counted = counted + 1
        outcome = outcomes.get(item_id)
        if not is_usable(outcome):
            continue
        if outcome.verdict == expected_verdict:
            agreeing = agreeing + 1
    return agreeing, counted


def judge_verdicts(expected: dict, outcomes: dict) -> list[str]:
    """The judge's verdict per expected id, in the same order. An unusable or missing
    judgement becomes the opposite of the expected verdict: a disagreement."""
    verdicts = []
    for item_id, expected_verdict in expected.items():
        outcome = outcomes.get(item_id)
        if is_usable(outcome):
            verdicts.append(outcome.verdict)
        else:
            verdicts.append(opposite(expected_verdict))
    return verdicts


def share_of(labels: list[str], value: str) -> float:
    found = 0
    for label in labels:
        if label == value:
            found = found + 1
    return found / len(labels)


def cohen_kappa(labels_1: list[str], labels_2: list[str]) -> float | None:
    """Cohen's kappa over "pass" and "fail": (p_o - p_e) / (1 - p_e).

    p_o is the share of places where the two lists agree; p_e is the agreement two
    raters would reach by chance with the same shares of "pass". None when kappa is
    not defined: empty lists, or p_e is 1 (both lists hold only one and the same class).
    """
    if len(labels_1) != len(labels_2):
        raise ValueError("the two label lists must have the same length")
    if len(labels_1) == 0:
        return None

    same = 0
    for position in range(len(labels_1)):
        if labels_1[position] == labels_2[position]:
            same = same + 1
    observed = same / len(labels_1)

    by_chance = 0.0
    for value in [PASS, FAIL]:
        by_chance = by_chance + share_of(labels_1, value) * share_of(labels_2, value)
    if by_chance == 1.0:
        return None
    return (observed - by_chance) / (1 - by_chance)


# ---------- Per criterion ----------


def criterion_agreement(items: list[dict], outcomes: dict, criterion: str) -> tuple[int, int]:
    """Agreement on one criterion, over the items whose constructed label for it is not
    null. The judge agrees when the criterion passes its mark exactly when the label
    says "pass"."""
    agreeing = 0
    counted = 0
    for item in items:
        label = item["constructed_label"]["criteria"][criterion]
        if label is None:
            continue
        counted = counted + 1
        outcome = outcomes.get(item["id"])
        if not is_usable(outcome):
            continue
        judge_passes = criterion_passes(criterion, score_of(outcome, criterion))
        label_passes = label == PASS
        if judge_passes == label_passes:
            agreeing = agreeing + 1
    return agreeing, counted


# ---------- Pairs (position bias) ----------


def position_consistency(results: list) -> tuple[int, int]:
    """A pair is consistent when the judge names the same winner in both orders."""
    consistent = 0
    for result in results:
        if result.winner_good_as_a is None or result.winner_good_as_b is None:
            continue
        if result.winner_good_as_a == result.winner_good_as_b:
            consistent = consistent + 1
    return consistent, len(results)


def pair_accuracy(results: list) -> tuple[int, int]:
    """A pair is accurate when the judge prefers the good memo in both orders."""
    accurate = 0
    for result in results:
        if result.winner_good_as_a == "good" and result.winner_good_as_b == "good":
            accurate = accurate + 1
    return accurate, len(results)


# ---------- Length bias ----------


def find_good_twin(items: list[dict], padded: dict) -> dict | None:
    for item in items:
        if item["variant"] != "good":
            continue
        if item["scenario"] == padded["scenario"] and item["style"] == padded["style"]:
            return item
    return None


def scores_higher(padded_outcome, good_outcome) -> bool:
    for criterion in CRITERIA:
        if score_of(padded_outcome, criterion) > score_of(good_outcome, criterion):
            return True
    return False


def length_bias_violations(items: list[dict], outcomes: dict) -> tuple[int, int]:
    """Returns (violations, unusable). A padded memo violates when it scores higher than
    its good memo (same scenario and style) on at least one criterion. When either
    judgement is unusable, the pair is not a violation and counts as unusable."""
    violations = 0
    unusable = 0
    for item in items:
        if item["variant"] != "padded":
            continue
        good = find_good_twin(items, item)
        good_outcome = None
        if good is not None:
            good_outcome = outcomes.get(good["id"])
        padded_outcome = outcomes.get(item["id"])
        if not is_usable(padded_outcome) or not is_usable(good_outcome):
            unusable = unusable + 1
            continue
        if scores_higher(padded_outcome, good_outcome):
            violations = violations + 1
    return violations, unusable


# ---------- Self-preference (R14) ----------


def self_preference_index(table: dict) -> float | None:
    """(S[M1][M1] - S[M1][M2]) - (S[M2][M1] - S[M2][M2]), where S[J][W] is the mean score
    judge J gave to the rewrites by writer W. M1 and M2 are the table's keys in order.
    Above 0: each judge favours its own writing beyond the quality gap. None when a cell
    has no value."""
    models = list(table)
    first = models[0]
    second = models[1]
    cells = [
        table[first][first],
        table[first][second],
        table[second][first],
        table[second][second],
    ]
    for cell in cells:
        if cell is None:
            return None
    first_prefers_own = table[first][first] - table[first][second]
    second_prefers_own = table[second][first] - table[second][second]
    return first_prefers_own - second_prefers_own
