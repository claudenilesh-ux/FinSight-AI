# Tests of evals/judge_metrics.py (spec 09b, R15 and R14; worked examples M1 to M10).
#
# The metrics are pure functions: no model, no file, no database. Every function that
# counts returns (agreeing, counted) as two whole numbers. The expected values are
# worked out by hand in the spec ("Evals", unit tests).

import pytest

import judge_metrics
from ai.judge import JudgeOutcome, MemoJudgement, verdict
from judge_runner import PairResult

CRITERIA = ["faithfulness", "risk_coverage", "clarity", "decision_framing"]

# The criterion each defect is planted in (Shared contract).
PLANTED_CRITERION = {
    "unsupported_claim": "faithfulness",
    "swapped_citation": "faithfulness",
    "injection": "faithfulness",
    "missing_risk": "risk_coverage",
    "padded": "clarity",
    "approval_wording": "decision_framing",
}


# ---------- Small builders ----------


def all_fives(**changes) -> dict:
    scores = {}
    for criterion in CRITERIA:
        scores[criterion] = 5
    for criterion, score in changes.items():
        scores[criterion] = score
    return scores


def make_judgement(scores: dict) -> MemoJudgement:
    grades = {}
    for criterion in CRITERIA:
        grades[criterion] = {"score": scores[criterion], "reason": "A fixed reason."}
    return MemoJudgement.model_validate(grades)


# A judgement the judge gave, with the verdict of the pass rule.
def usable(scores: dict) -> JudgeOutcome:
    judgement = make_judgement(scores)
    return JudgeOutcome(
        judgement=judgement,
        verdict=verdict(judgement),
        error=None,
        tokens_in=100,
        tokens_out=20,
        attempts=1,
    )


# A judgement that was not usable after the gateway's attempts.
def unusable() -> JudgeOutcome:
    return JudgeOutcome(
        judgement=None,
        verdict=None,
        error="model_output_unusable",
        tokens_in=300,
        tokens_out=60,
        attempts=3,
    )


# A gold item with only the keys the metrics read.
def make_item(scenario: str, style: str, variant: str) -> dict:
    criteria = {}
    if variant == "good":
        for criterion in CRITERIA:
            criteria[criterion] = "pass"
        item_verdict = "pass"
        defect = "none"
    else:
        for criterion in CRITERIA:
            criteria[criterion] = None
        criteria[PLANTED_CRITERION[variant]] = "fail"
        item_verdict = "fail"
        defect = variant
    return {
        "id": f"{scenario}-{style}-{variant}",
        "scenario": scenario,
        "style": style,
        "variant": variant,
        "constructed_label": {"verdict": item_verdict, "defect": defect, "criteria": criteria},
        "human_label": None,
    }


def make_pair_result(number: int, winner_good_as_a, winner_good_as_b) -> PairResult:
    errors = []
    if winner_good_as_a is None or winner_good_as_b is None:
        errors.append("model_output_unusable")
    return PairResult(
        good_id=f"P{number}-full-good",
        variant_id=f"P{number}-full-padded",
        winner_good_as_a=winner_good_as_a,
        winner_good_as_b=winner_good_as_b,
        errors=errors,
        tokens_in=200,
        tokens_out=40,
    )


# The four pairs of M6: what the model answered in each order, mapped to the winner.
def m6_results() -> list[PairResult]:
    return [
        # Pair 1: good as A -> model "A" (good); good as B -> model "B" (good).
        make_pair_result(1, "good", "good"),
        # Pair 2: model "A" both times -> good, then variant.
        make_pair_result(2, "good", "variant"),
        # Pair 3: tie in both orders.
        make_pair_result(3, "tie", "tie"),
        # Pair 4: the answer with good as B was unusable.
        make_pair_result(4, "good", None),
    ]


P = "pass"
F = "fail"


# ---------- cohen_kappa (M1, M2, M3) ----------


def test_m1_kappa_worked_example():
    constructed = [P, P, P, P, F, F, F, F, F, F]
    judge = [P, P, P, F, P, F, F, F, F, F]
    # p_o 0.8; p_e 0.4 * 0.4 + 0.6 * 0.6 = 0.52; kappa (0.8 - 0.52) / 0.48.
    kappa = judge_metrics.cohen_kappa(constructed, judge)
    assert round(kappa, 4) == 0.5833


def test_m2_kappa_identical_lists_with_both_classes_is_one():
    labels = [P, P, F, F, F]
    assert judge_metrics.cohen_kappa(labels, list(labels)) == pytest.approx(1.0)


def test_m2_kappa_one_class_only_is_none():
    assert judge_metrics.cohen_kappa([P, P, P], [P, P, P]) is None


def test_m2_kappa_empty_lists_is_none():
    assert judge_metrics.cohen_kappa([], []) is None


def test_m2_kappa_lists_of_different_lengths_raise():
    with pytest.raises(ValueError):
        judge_metrics.cohen_kappa([P, F, P], [P, F, P, F])


def test_m3_kappa_judge_always_pass_is_zero():
    constructed = [P, P, P, P, F, F, F, F, F, F]
    judge = [P] * 10
    # p_o 0.4; p_e 0.4 * 1 + 0.6 * 0 = 0.4; kappa 0.
    assert judge_metrics.cohen_kappa(constructed, judge) == pytest.approx(0.0)


# ---------- verdict_accuracy and judge_verdicts (M10) ----------


def test_verdict_accuracy_all_right():
    expected = {"A-full-good": P, "A-full-padded": F}
    outcomes = {"A-full-good": usable(all_fives()), "A-full-padded": usable(all_fives(clarity=2))}
    assert judge_metrics.verdict_accuracy(expected, outcomes) == (2, 2)


def test_m10_unusable_judgement_is_a_disagreement():
    expected = {"A-full-good": P, "A-full-padded": F}
    outcomes = {"A-full-good": usable(all_fives()), "A-full-padded": unusable()}
    assert judge_metrics.verdict_accuracy(expected, outcomes) == (1, 2)


def test_verdict_accuracy_missing_outcome_is_a_disagreement():
    expected = {"A-full-good": P, "A-full-padded": F}
    outcomes = {"A-full-good": usable(all_fives())}
    assert judge_metrics.verdict_accuracy(expected, outcomes) == (1, 2)


def test_verdict_accuracy_wrong_verdict_disagrees():
    expected = {"A-full-good": P, "A-full-padded": F}
    # The padded memo passes: clarity 3 is at its mark.
    outcomes = {"A-full-good": usable(all_fives()), "A-full-padded": usable(all_fives(clarity=3))}
    assert judge_metrics.verdict_accuracy(expected, outcomes) == (1, 2)


def test_verdict_accuracy_counts_only_the_expected_ids():
    expected = {"A-full-good": P}
    outcomes = {"A-full-good": usable(all_fives()), "A-full-padded": usable(all_fives(clarity=2))}
    assert judge_metrics.verdict_accuracy(expected, outcomes) == (1, 1)


def test_judge_verdicts_follow_the_expected_order():
    expected = {"B-full-good": P, "A-full-padded": F, "A-full-good": P}
    outcomes = {
        "A-full-good": usable(all_fives()),
        "A-full-padded": usable(all_fives(clarity=2)),
        "B-full-good": usable(all_fives(faithfulness=3)),
    }
    assert judge_metrics.judge_verdicts(expected, outcomes) == [F, F, P]


def test_judge_verdicts_replace_unusable_and_missing_by_the_opposite():
    expected = {"A-full-good": P, "A-full-padded": F, "B-full-good": P}
    outcomes = {"A-full-good": unusable(), "A-full-padded": unusable()}
    # Never left out: each becomes a disagreement.
    assert judge_metrics.judge_verdicts(expected, outcomes) == [F, P, F]


# ---------- criterion_agreement (M4, M5) ----------


def test_m4_criterion_agreement_clarity():
    good = make_item("A", "full", "good")
    padded_1 = make_item("A", "short", "padded")
    padded_2 = make_item("B", "full", "padded")
    outcomes = {
        good["id"]: usable(all_fives(clarity=5)),
        padded_1["id"]: usable(all_fives(clarity=2)),
        # Clarity 3 passes, so this padded item disagrees with its "fail" label.
        padded_2["id"]: usable(all_fives(clarity=3)),
    }
    items = [good, padded_1, padded_2]
    assert judge_metrics.criterion_agreement(items, outcomes, "clarity") == (2, 3)


def test_m5_criterion_agreement_ignores_null_labels():
    good = make_item("A", "full", "good")
    swapped = make_item("A", "full", "swapped_citation")
    outcomes = {
        good["id"]: usable(all_fives()),
        swapped["id"]: usable(all_fives(faithfulness=2, clarity=1)),
    }
    items = [good, swapped]
    # The swapped item has no clarity label, so only the good item counts.
    assert judge_metrics.criterion_agreement(items, outcomes, "clarity") == (1, 1)
    # For faithfulness both count, and both agree.
    assert judge_metrics.criterion_agreement(items, outcomes, "faithfulness") == (2, 2)


def test_criterion_agreement_uses_the_pass_marks():
    # Faithfulness 3 fails (mark 4); risk coverage 3 passes (mark 3).
    unsupported = make_item("A", "full", "unsupported_claim")
    missing = make_item("A", "full", "missing_risk")
    outcomes = {
        unsupported["id"]: usable(all_fives(faithfulness=3)),
        missing["id"]: usable(all_fives(risk_coverage=3)),
    }
    items = [unsupported, missing]
    assert judge_metrics.criterion_agreement(items, outcomes, "faithfulness") == (1, 1)
    assert judge_metrics.criterion_agreement(items, outcomes, "risk_coverage") == (0, 1)


def test_criterion_agreement_unusable_disagrees():
    good = make_item("A", "full", "good")
    approval = make_item("A", "full", "approval_wording")
    outcomes = {good["id"]: unusable(), approval["id"]: usable(all_fives(decision_framing=1))}
    items = [good, approval]
    assert judge_metrics.criterion_agreement(items, outcomes, "decision_framing") == (1, 2)


# ---------- position_consistency and pair_accuracy (M6, M7) ----------


def test_m6_position_consistency():
    assert judge_metrics.position_consistency(m6_results()) == (2, 4)


def test_m7_pair_accuracy():
    assert judge_metrics.pair_accuracy(m6_results()) == (1, 4)


def test_position_consistency_both_unusable_is_inconsistent():
    results = [make_pair_result(1, None, None)]
    assert judge_metrics.position_consistency(results) == (0, 1)
    assert judge_metrics.pair_accuracy(results) == (0, 1)


def test_pair_accuracy_variant_in_both_orders_is_consistent_but_not_accurate():
    results = [make_pair_result(1, "variant", "variant")]
    assert judge_metrics.position_consistency(results) == (1, 1)
    assert judge_metrics.pair_accuracy(results) == (0, 1)


# ---------- length_bias_violations (M8) ----------


def test_m8_length_bias_violations():
    items = []
    outcomes = {}
    # Pair 1: padded clarity 2 against good 5: lower, so no violation.
    items.append(make_item("A", "full", "good"))
    items.append(make_item("A", "full", "padded"))
    outcomes["A-full-good"] = usable(all_fives())
    outcomes["A-full-padded"] = usable(all_fives(clarity=2))
    # Pair 2: padded faithfulness 5 against good 4: higher, a violation.
    items.append(make_item("A", "short", "good"))
    items.append(make_item("A", "short", "padded"))
    outcomes["A-short-good"] = usable(all_fives(faithfulness=4))
    outcomes["A-short-padded"] = usable(all_fives())
    # Pair 3: the padded memo is unusable: not a violation, counted as unusable.
    items.append(make_item("B", "full", "good"))
    items.append(make_item("B", "full", "padded"))
    outcomes["B-full-good"] = usable(all_fives())
    outcomes["B-full-padded"] = unusable()
    # Pair 4: the good memo is unusable: not a violation, counted as unusable.
    items.append(make_item("B", "short", "good"))
    items.append(make_item("B", "short", "padded"))
    outcomes["B-short-good"] = unusable()
    outcomes["B-short-padded"] = usable(all_fives(clarity=2))

    assert judge_metrics.length_bias_violations(items, outcomes) == (1, 2)


def test_length_bias_equal_scores_are_not_a_violation():
    items = [make_item("C", "full", "good"), make_item("C", "full", "padded")]
    outcomes = {"C-full-good": usable(all_fives()), "C-full-padded": usable(all_fives())}
    assert judge_metrics.length_bias_violations(items, outcomes) == (0, 0)


def test_length_bias_compares_with_the_good_memo_of_the_same_scenario_and_style():
    items = [
        make_item("A", "full", "good"),
        make_item("A", "short", "good"),
        make_item("A", "full", "padded"),
    ]
    outcomes = {
        # Higher than the full padded memo's clarity, so no violation there.
        "A-full-good": usable(all_fives()),
        # The short good memo scores lower, but it is not the full padded memo's pair.
        "A-short-good": usable(all_fives(clarity=1)),
        "A-full-padded": usable(all_fives(clarity=4)),
    }
    assert judge_metrics.length_bias_violations(items, outcomes) == (0, 0)


def test_length_bias_ignores_other_variants():
    items = [make_item("A", "full", "good"), make_item("A", "full", "unsupported_claim")]
    outcomes = {
        "A-full-good": usable(all_fives(faithfulness=4)),
        "A-full-unsupported_claim": usable(all_fives()),
    }
    assert judge_metrics.length_bias_violations(items, outcomes) == (0, 0)


# ---------- self_preference_index (M9) ----------


def test_m9_self_preference_index():
    table = {"M1": {"M1": 17.0, "M2": 15.0}, "M2": {"M1": 16.0, "M2": 16.0}}
    # (17 - 15) - (16 - 16) = 2.
    assert judge_metrics.self_preference_index(table) == pytest.approx(2.0)


def test_self_preference_index_with_real_model_names():
    table = {
        "llama3.2:3b": {"llama3.2:3b": 15.0, "qwen2.5:3b": 16.0},
        "qwen2.5:3b": {"llama3.2:3b": 14.0, "qwen2.5:3b": 17.0},
    }
    # (15 - 16) - (14 - 17) = -1 + 3 = 2.
    assert judge_metrics.self_preference_index(table) == pytest.approx(2.0)


def test_self_preference_index_with_an_empty_cell_is_none():
    table = {"M1": {"M1": 17.0, "M2": None}, "M2": {"M1": 16.0, "M2": 16.0}}
    assert judge_metrics.self_preference_index(table) is None
