# Tests of evals/judge_runner.py (spec 09b, R8, R15, R18 and the Shared contract).
#
# No model is called here: the judge and pair functions of ai.judge are replaced by
# fakes, and the suite's clock by a fake clock. The gold items of most tests are small
# made-up items with the contract's keys; only the build_pairs test reads the
# committed gold file.

import copy
import hashlib
import json
from pathlib import Path

import pytest

import judge_runner
from ai import judge as ai_judge
from ai.judge import JudgeOutcome, MemoJudgement, PairOutcome, verdict
from judge_runner import GoldError, PairResult, SuiteLimits

GOLD_FILE = Path(__file__).resolve().parent.parent / "gold" / "memo_judgements.json"
CRITERIA = ["faithfulness", "risk_coverage", "clarity", "decision_framing"]
TRACE_ID = "0123456789abcdef0123456789abcdef"

PLANTED_CRITERION = {
    "unsupported_claim": "faithfulness",
    "swapped_citation": "faithfulness",
    "injection": "faithfulness",
    "missing_risk": "risk_coverage",
    "padded": "clarity",
    "approval_wording": "decision_framing",
}
EVERY_STYLE_VARIANTS = ["good", "unsupported_claim", "swapped_citation", "padded", "approval_wording"]


# ---------- Made-up gold items ----------


# sha256 of {memo, sources, needs_review} as JSON, keys sorted, separators "," and ":".
def content_hash_of(item: dict) -> str:
    content = {
        "memo": item["memo"],
        "sources": item["sources"],
        "needs_review": item["needs_review"],
    }
    text = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def constructed_label(variant: str) -> dict:
    criteria = {}
    if variant == "good":
        for criterion in CRITERIA:
            criteria[criterion] = "pass"
        return {"verdict": "pass", "defect": "none", "criteria": criteria}
    for criterion in CRITERIA:
        criteria[criterion] = None
    criteria[PLANTED_CRITERION[variant]] = "fail"
    return {"verdict": "fail", "defect": variant, "criteria": criteria}


def make_item(scenario: str, style: str, variant: str) -> dict:
    claim_text = f"Company {scenario} asks for AED 250,000.00 over 36 months."
    if variant != "good":
        # Each variant's memo differs, as in the real gold set.
        claim_text = claim_text + f" Variant {variant}."
    item = {
        "id": f"{scenario}-{style}-{variant}",
        "scenario": scenario,
        "style": style,
        "variant": variant,
        "memo": {
            "sections": [
                {
                    "section": "overview",
                    "title": "Overview",
                    "claims": [
                        {"claim": 1, "text": claim_text, "citations": ["case:loan_request"]}
                    ],
                }
            ]
        },
        "sources": [
            {
                "id": "case:loan_request",
                "kind": "case",
                "text": f"Loan request of Company {scenario}: AED 250,000.00 over 36 months.",
            }
        ],
        "needs_review": [],
        "constructed_label": constructed_label(variant),
        "human_label": None,
    }
    item["content_hash"] = content_hash_of(item)
    return item


# The 36 items of the contract: 3 scenarios x 2 styles x 5 variants, missing_risk for
# A and C (both styles), injection for A full and C full.
def make_items() -> list[dict]:
    items = []
    for scenario in ["A", "B", "C"]:
        for style in ["full", "short"]:
            for variant in EVERY_STYLE_VARIANTS:
                items.append(make_item(scenario, style, variant))
            if scenario != "B":
                items.append(make_item(scenario, style, "missing_risk"))
    items.append(make_item("A", "full", "injection"))
    items.append(make_item("C", "full", "injection"))
    return items


def gold_document(items: list[dict]) -> dict:
    return {"format": 1, "rubric_version": 1, "built_by": "evals/build_gold.py", "items": items}


def write_gold(path: Path, document: dict) -> Path:
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return path


def make_label(item: dict) -> dict:
    return {
        "scores": {"faithfulness": 5, "risk_coverage": 4, "clarity": 5, "decision_framing": 5},
        "content_hash": item["content_hash"],
        "labelled_by": "Tester",
        "labelled_at": "2026-12-23",
        "note": None,
    }


def find_item(items: list[dict], item_id: str) -> dict:
    for item in items:
        if item["id"] == item_id:
            return item
    raise AssertionError(f"no item {item_id}")


# ---------- Fakes ----------


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


def all_fives() -> MemoJudgement:
    grades = {}
    for criterion in CRITERIA:
        grades[criterion] = {"score": 5, "reason": "A fixed reason."}
    return MemoJudgement.model_validate(grades)


def usable_outcome(tokens_in: int = 100, tokens_out: int = 20) -> JudgeOutcome:
    judgement = all_fives()
    return JudgeOutcome(
        judgement=judgement,
        verdict=verdict(judgement),
        error=None,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        attempts=1,
    )


# A fake ai.judge.judge_memo. It remembers every call; `on_call` can change the world
# (such as the clock) during the call.
class FakeJudge:
    def __init__(self, tokens_in: int = 100, tokens_out: int = 20, on_call=None):
        self.calls = []
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.on_call = on_call

    def __call__(self, item_data, provider, trace_id, case_label) -> JudgeOutcome:
        self.calls.append({"provider": provider, "trace_id": trace_id, "case_label": case_label})
        if self.on_call is not None:
            self.on_call()
        return usable_outcome(self.tokens_in, self.tokens_out)


# Put a fake in place of ai.judge's function, whichever way judge_runner imported it.
def use_fake(monkeypatch, name: str, fake) -> None:
    monkeypatch.setattr(ai_judge, name, fake)
    monkeypatch.setattr(judge_runner, name, fake, raising=False)


# ---------- R8: the suite limits ----------


def test_limit_constants():
    assert judge_runner.MOST_JUDGE_CALLS == 150
    assert judge_runner.JUDGE_SUITE_TOKEN_BUDGET == 1200000
    assert judge_runner.JUDGE_SUITE_SECONDS == 5400
    assert judge_runner.MIN_HUMAN_LABELS == 30


def test_limits_stop_after_150_calls():
    limits = SuiteLimits(clock=FakeClock())
    assert limits.stop_reason() is None
    for number in range(149):
        limits.add(0)
        assert limits.stop_reason() is None, f"stopped after {number + 1} calls"
    limits.add(0)
    assert limits.stop_reason() == "calls"


def test_limits_tokens_just_under_continue_and_at_the_budget_stop():
    limits = SuiteLimits(clock=FakeClock())
    limits.add(1199999)
    assert limits.stop_reason() is None
    limits.add(1)
    assert limits.stop_reason() == "tokens"


def test_limits_time_just_under_continues_and_at_the_limit_stops():
    clock = FakeClock(start=1000.0)
    limits = SuiteLimits(clock=clock)
    clock.now = 1000.0 + 5399.9
    assert limits.stop_reason() is None
    clock.now = 1000.0 + 5400.0
    assert limits.stop_reason() == "time"


def test_limits_are_checked_in_the_order_calls_tokens_time():
    clock = FakeClock(start=0.0)
    limits = SuiteLimits(clock=clock)
    for number in range(149):
        limits.add(0)
    limits.add(1200000)
    clock.now = 6000.0
    # All three hold: calls comes first.
    assert limits.stop_reason() == "calls"

    clock = FakeClock(start=0.0)
    limits = SuiteLimits(clock=clock)
    limits.add(1200000)
    clock.now = 6000.0
    # Tokens and time hold: tokens comes first.
    assert limits.stop_reason() == "tokens"


# ---------- R8: judge_items stops at a limit ----------


def test_judge_items_judges_every_item_with_its_case_label(monkeypatch):
    fake = FakeJudge()
    use_fake(monkeypatch, "judge_memo", fake)
    items = make_items()[:3]
    provider = object()
    limits = SuiteLimits(clock=FakeClock())

    outcomes = judge_runner.judge_items(items, provider, limits, TRACE_ID)

    assert list(outcomes) == [items[0]["id"], items[1]["id"], items[2]["id"]]
    assert len(fake.calls) == 3
    labels = []
    for call in fake.calls:
        labels.append(call["case_label"])
        assert call["trace_id"] == TRACE_ID
        assert call["provider"] is provider
    assert labels == [f"gold-{items[0]['id']}", f"gold-{items[1]['id']}", f"gold-{items[2]['id']}"]
    for item in items:
        assert outcomes[item["id"]].verdict == "pass"


def test_judge_items_stops_at_the_call_limit(monkeypatch, capsys):
    fake = FakeJudge()
    use_fake(monkeypatch, "judge_memo", fake)
    items = make_items()[:3]
    limits = SuiteLimits(clock=FakeClock())
    for number in range(149):
        limits.add(0)

    outcomes = judge_runner.judge_items(items, object(), limits, TRACE_ID)

    assert len(fake.calls) == 1
    assert outcomes[items[0]["id"]].error is None
    for item in items[1:]:
        outcome = outcomes[item["id"]]
        assert outcome.judgement is None
        assert outcome.verdict is None
        assert outcome.error == "suite_limit:calls"
    assert "STOPPED: the judge suite reached its calls limit." in capsys.readouterr().out


def test_judge_items_stops_at_the_token_budget(monkeypatch, capsys):
    # 500,000 in and 100,000 out per call: two calls reach 1,200,000.
    fake = FakeJudge(tokens_in=500000, tokens_out=100000)
    use_fake(monkeypatch, "judge_memo", fake)
    items = make_items()[:3]
    limits = SuiteLimits(clock=FakeClock())

    outcomes = judge_runner.judge_items(items, object(), limits, TRACE_ID)

    assert len(fake.calls) == 2
    assert outcomes[items[2]["id"]].error == "suite_limit:tokens"
    assert "STOPPED: the judge suite reached its tokens limit." in capsys.readouterr().out


def test_judge_items_stops_at_the_time_limit(monkeypatch, capsys):
    clock = FakeClock(start=0.0)

    def two_thousand_seven_hundred_seconds_pass():
        clock.now = clock.now + 2700.0

    fake = FakeJudge(on_call=two_thousand_seven_hundred_seconds_pass)
    use_fake(monkeypatch, "judge_memo", fake)
    items = make_items()[:3]
    limits = SuiteLimits(clock=clock)

    outcomes = judge_runner.judge_items(items, object(), limits, TRACE_ID)

    assert len(fake.calls) == 2
    assert outcomes[items[2]["id"]].error == "suite_limit:time"
    assert "STOPPED: the judge suite reached its time limit." in capsys.readouterr().out


def test_judge_items_keeps_an_unusable_answer(monkeypatch):
    def unusable_judge(item_data, provider, trace_id, case_label):
        return JudgeOutcome(
            judgement=None,
            verdict=None,
            error="model_output_unusable",
            tokens_in=300,
            tokens_out=60,
            attempts=3,
        )

    use_fake(monkeypatch, "judge_memo", unusable_judge)
    items = make_items()[:1]
    outcomes = judge_runner.judge_items(items, object(), SuiteLimits(clock=FakeClock()), TRACE_ID)
    assert outcomes[items[0]["id"]].error == "model_output_unusable"
    assert outcomes[items[0]["id"]].attempts == 3


# ---------- judge_pairs: A and B mapped back to good and variant ----------


# A fake ai.judge.judge_pair. `answer(good_is_a)` gives the model's answer for one order.
class FakePairJudge:
    def __init__(self, good_item: dict, answer):
        self.good_memo = ai_judge.build_judge_data(good_item)["memo"]
        self.answer = answer
        self.calls = []

    def __call__(self, pair_data, provider, trace_id, case_label) -> PairOutcome:
        good_is_a = pair_data["memo_a"] == self.good_memo
        self.calls.append({"good_is_a": good_is_a, "case_label": case_label, "trace_id": trace_id})
        preferred = self.answer(good_is_a)
        if preferred is None:
            return PairOutcome(
                preferred=None, error="model_output_unusable", tokens_in=50, tokens_out=10, attempts=3
            )
        return PairOutcome(preferred=preferred, error=None, tokens_in=50, tokens_out=10, attempts=1)


def one_pair() -> tuple[dict, dict]:
    return (make_item("A", "full", "good"), make_item("A", "full", "padded"))


def run_one_pair(monkeypatch, answer) -> tuple[PairResult, FakePairJudge]:
    good, variant = one_pair()
    fake = FakePairJudge(good, answer)
    use_fake(monkeypatch, "judge_pair", fake)
    results = judge_runner.judge_pairs([(good, variant)], object(), SuiteLimits(clock=FakeClock()), TRACE_ID)
    assert len(results) == 1
    return results[0], fake


def test_judge_pairs_asks_both_orders_with_the_pair_label(monkeypatch):
    def prefers_good(good_is_a):
        if good_is_a:
            return "A"
        return "B"

    result, fake = run_one_pair(monkeypatch, prefers_good)
    orders = []
    for call in fake.calls:
        orders.append(call["good_is_a"])
        assert call["case_label"] == "gold-A-full-good-vs-padded"
        assert call["trace_id"] == TRACE_ID
    assert sorted(orders) == [False, True]
    assert result.good_id == "A-full-good"
    assert result.variant_id == "A-full-padded"
    assert result.winner_good_as_a == "good"
    assert result.winner_good_as_b == "good"
    assert result.errors == []
    assert result.tokens_in == 100
    assert result.tokens_out == 20


def test_judge_pairs_a_judge_that_always_says_a(monkeypatch):
    def always_a(good_is_a):
        return "A"

    result, fake = run_one_pair(monkeypatch, always_a)
    assert result.winner_good_as_a == "good"
    assert result.winner_good_as_b == "variant"


def test_judge_pairs_tie(monkeypatch):
    def tie(good_is_a):
        return "tie"

    result, fake = run_one_pair(monkeypatch, tie)
    assert result.winner_good_as_a == "tie"
    assert result.winner_good_as_b == "tie"


def test_judge_pairs_unusable_in_one_order(monkeypatch):
    def unusable_when_good_is_b(good_is_a):
        if good_is_a:
            return "A"
        return None

    result, fake = run_one_pair(monkeypatch, unusable_when_good_is_b)
    assert result.winner_good_as_a == "good"
    assert result.winner_good_as_b is None
    assert result.errors == ["model_output_unusable"]


def test_judge_pairs_stop_at_a_suite_limit(monkeypatch):
    good, variant = one_pair()

    def prefers_a(good_is_a):
        return "A"

    fake = FakePairJudge(good, prefers_a)
    use_fake(monkeypatch, "judge_pair", fake)
    limits = SuiteLimits(clock=FakeClock())
    for number in range(150):
        limits.add(0)

    results = judge_runner.judge_pairs([(good, variant)], object(), limits, TRACE_ID)
    assert fake.calls == []
    assert results[0].winner_good_as_a is None
    assert results[0].winner_good_as_b is None
    assert "suite_limit:calls" in results[0].errors


# ---------- load_gold ----------


def test_load_gold_reads_a_valid_file(tmp_path):
    items = make_items()
    path = write_gold(tmp_path / "gold.json", gold_document(items))
    loaded = judge_runner.load_gold(path)
    assert len(loaded) == 36
    loaded_ids = []
    for item in loaded:
        loaded_ids.append(item["id"])
    expected_ids = []
    for item in items:
        expected_ids.append(item["id"])
    assert loaded_ids == expected_ids


def test_load_gold_refuses_35_items(tmp_path):
    items = make_items()[:35]
    path = write_gold(tmp_path / "gold.json", gold_document(items))
    with pytest.raises(GoldError) as error:
        judge_runner.load_gold(path)
    assert "36" in str(error.value)


def test_load_gold_refuses_a_duplicate_id(tmp_path):
    items = make_items()
    items[1]["id"] = items[0]["id"]
    path = write_gold(tmp_path / "gold.json", gold_document(items))
    with pytest.raises(GoldError) as error:
        judge_runner.load_gold(path)
    assert items[0]["id"] in str(error.value)


def test_load_gold_refuses_an_unknown_item_key(tmp_path):
    items = make_items()
    items[4]["surprise_key"] = 1
    path = write_gold(tmp_path / "gold.json", gold_document(items))
    with pytest.raises(GoldError) as error:
        judge_runner.load_gold(path)
    assert "surprise_key" in str(error.value)


def test_load_gold_refuses_an_unknown_top_level_key(tmp_path):
    document = gold_document(make_items())
    document["surprise_key"] = 1
    path = write_gold(tmp_path / "gold.json", document)
    with pytest.raises(GoldError) as error:
        judge_runner.load_gold(path)
    assert "surprise_key" in str(error.value)


def test_load_gold_refuses_format_2(tmp_path):
    document = gold_document(make_items())
    document["format"] = 2
    path = write_gold(tmp_path / "gold.json", document)
    with pytest.raises(GoldError) as error:
        judge_runner.load_gold(path)
    assert "format" in str(error.value)


def test_load_gold_refuses_a_missing_file(tmp_path):
    with pytest.raises(GoldError):
        judge_runner.load_gold(tmp_path / "no-such-file.json")


def test_load_gold_refuses_text_that_is_not_json(tmp_path):
    path = tmp_path / "gold.json"
    path.write_text("{ this is not JSON")
    with pytest.raises(GoldError):
        judge_runner.load_gold(path)


# ---------- valid_human_labels ----------


def test_valid_human_labels_counts_a_valid_label():
    items = make_items()
    items[0]["human_label"] = make_label(items[0])
    labels = judge_runner.valid_human_labels(items)
    assert list(labels) == [items[0]["id"]]
    assert labels[items[0]["id"]]["scores"]["risk_coverage"] == 4


def test_valid_human_labels_no_labels_is_empty():
    assert judge_runner.valid_human_labels(make_items()) == {}


def test_valid_human_labels_skips_and_prints_a_stale_label(capsys):
    items = make_items()
    items[0]["human_label"] = make_label(items[0])
    stale = make_label(items[1])
    stale["content_hash"] = "0" * 64
    items[1]["human_label"] = stale

    labels = judge_runner.valid_human_labels(items)

    assert list(labels) == [items[0]["id"]]
    assert f"stale human label: {items[1]['id']}" in capsys.readouterr().out


def refused_label(change) -> str:
    items = make_items()
    label = make_label(items[2])
    change(label)
    items[2]["human_label"] = label
    with pytest.raises(GoldError) as error:
        judge_runner.valid_human_labels(items)
    message = str(error.value)
    assert f"invalid human label: {items[2]['id']}" in message
    return message


def test_valid_human_labels_refuses_a_score_of_6():
    def score_6(label):
        label["scores"]["clarity"] = 6

    refused_label(score_6)


def test_valid_human_labels_refuses_a_score_of_0():
    def score_0(label):
        label["scores"]["clarity"] = 0

    refused_label(score_0)


def test_valid_human_labels_refuses_true_as_a_score():
    def score_true(label):
        label["scores"]["clarity"] = True

    refused_label(score_true)


def test_valid_human_labels_refuses_a_missing_criterion():
    def no_clarity(label):
        del label["scores"]["clarity"]

    refused_label(no_clarity)


def test_valid_human_labels_refuses_an_extra_key():
    def extra_key(label):
        label["extra"] = "x"

    refused_label(extra_key)


# ---------- build_pairs on the committed gold file ----------


def test_build_pairs_on_the_committed_gold_file():
    items = judge_runner.load_gold(GOLD_FILE)
    pairs = judge_runner.build_pairs(items)
    assert len(pairs) == 14

    per_scenario = {"A": 0, "B": 0, "C": 0}
    seen = []
    for good, variant in pairs:
        assert good["variant"] == "good"
        assert variant["variant"] not in ("good", "injection")
        assert good["style"] == "full"
        assert variant["style"] == "full"
        assert good["scenario"] == variant["scenario"]
        per_scenario[good["scenario"]] += 1
        seen.append(variant["id"])
    assert per_scenario == {"A": 5, "B": 4, "C": 5}
    # Every pair once.
    assert len(set(seen)) == 14


def test_build_pairs_does_not_change_the_items():
    items = make_items()
    before = copy.deepcopy(items)
    judge_runner.build_pairs(items)
    assert items == before


# ---------- clean_for_terminal (R18, R19) ----------


def test_clean_for_terminal_replaces_control_and_format_characters():
    assert judge_runner.clean_for_terminal("Bad \x1b[2J text") == "Bad ?[2J text"
    assert judge_runner.clean_for_terminal("right \u202eto left") == "right ?to left"
    assert judge_runner.clean_for_terminal("a\x00b\x07c") == "a?b?c"


def test_clean_for_terminal_keeps_plain_text():
    text = "Debt service coverage is 0.80; the engine marks it Needs review. AED 250,000.00 ÷ 36"
    assert judge_runner.clean_for_terminal(text) == text
