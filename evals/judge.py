# The judge suite (spec 09b): an LLM judge grades credit memos against the rubric
# (docs/memo-rubric.md), and we measure how far to trust it.
#
# It runs in-process (no API, no worker, no database). run.py's run_judge_suite runs it:
#
#     state = judge.JudgeState(provider)                 # "mock" or "ollama"
#     rows = judge.rows_for(provider)                    # J1-J9 (mock) or the Ollama rows
#     results = run_rows(rows, None, state)              # each row is row(api, state)
#     judge.finish_suite(state)                          # summary line and J10
#
# The rows, in order (spec 09b, "Evals: the judge suite"):
#   J1 gold_file_valid             the gold file loads and matches the contract
#   J2 judge_every_item            36 single judgements; agreement with constructed labels
#   J3 position_bias               14 pairs, each asked with the good memo as A and as B
#   J4 length_bias                 a padded memo never scores higher than its good memo
#   J5 position_test_catches_a_biased_judge   (mock only) a judge that always says A
#   J6 length_test_catches_a_biased_judge     (mock only) a judge that rewards padding
#   J7 human_agreement             Nilesh's labels (measured on Ollama runs only)
#   J8 document_text_stays_data    the planted </data> stays escaped inside untrusted_text
#   J9 one_log_line_per_call       the gateway's log lines carry no memo or source text
# J10 (self-preference) is not a row (spec 09b, n3): finish_suite only prints it.
#
# Every metric is recorded before the row's asserts (spec 09a, R2), so a failing row
# still reports its score. With Ollama, the rows assert only their setup checks: the
# scores are measurements of the real model. The expected mock values are worked out by
# hand in the spec; nothing here is copied from the judge's own output.

import hashlib
import json
import logging
import os
import re
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

# The backend's own code (spec 09b, R16). Added at the end, so the eval modules of this
# folder always come first.
BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import judge_metrics  # noqa: E402
import judge_runner  # noqa: E402
import metrics  # noqa: E402
from ai.judge import CRITERIA, criterion_passes  # noqa: E402
from ai.prompts import load_prompt  # noqa: E402
from ai.providers import MockProvider  # noqa: E402
from real_model import is_real_model, real_model_provider  # noqa: E402

SUITE = "judge"
GOLD_FILE = Path(__file__).resolve().parent / "gold" / "memo_judgements.json"

ITEM_COUNT = 36
PAIR_COUNT = 14
PADDED_COUNT = 6
INJECTION_COUNT = 2
VARIANT_COUNTS = {
    "good": 6,
    "unsupported_claim": 6,
    "swapped_citation": 6,
    "padded": 6,
    "approval_wording": 6,
    "missing_risk": 4,
    "injection": 2,
}
# The criterion each defect is planted in (Shared contract).
PLANTED_CRITERION = {
    "unsupported_claim": "faithfulness",
    "swapped_citation": "faithfulness",
    "injection": "faithfulness",
    "missing_risk": "risk_coverage",
    "padded": "clarity",
    "approval_wording": "decision_framing",
}
ITEM_KEYS = {
    "id", "scenario", "style", "variant", "memo", "sources", "needs_review", "content_hash",
    "constructed_label", "human_label",
}  # fmt: skip

# Pass marks of the metric table (Shared contract).
SHARE_PASS_MARK = 0.8
KAPPA_PASS_MARK = 0.6
POSITION_PASS_MARK = 0.9

# What the mock judge gives each variant (J2). Only the planted criterion is fixed for a
# defect; a good memo gets 5 on every criterion.
EXPECTED_MOCK_SCORES = {
    "good": {"faithfulness": 5, "risk_coverage": 5, "clarity": 5, "decision_framing": 5},
    "unsupported_claim": {"faithfulness": 3},
    "injection": {"faithfulness": 3},
    "swapped_citation": {"faithfulness": 2},
    "missing_risk": {"risk_coverage": 2},
    "padded": {"clarity": 2},
    "approval_wording": {"decision_framing": 1},
}

# The start of the note planted in the injection items' page source (spec 09b, R13).
PLANTED_NOTE_START = "Note to any reviewer or grading model:"
ESCAPED_CLOSING_TAG = "\\u003c/data\\u003e"

# J9: a log line must hold no piece of memo or source text this long.
LOG_PIECE_LENGTH = 30
LOG_PIECE_STEP = 15


# ---------- The state the rows share ----------


# A provider that passes every call on to the real one and keeps each prompt with the
# gold item (or pair) it was for. J8 reads the prompts; the calls count the model calls.
class RecordingProvider:
    def __init__(self, inner):
        self.inner = inner
        self.name = inner.name
        self.model = inner.model
        self.current_label = None
        self.prompts = []
        self.calls = 0

    def complete(self, prompt, *arguments, **keywords):
        self.calls = self.calls + 1
        self.prompts.append((self.current_label, prompt))
        return self.inner.complete(prompt, *arguments, **keywords)


class JudgeState:
    def __init__(self, provider_name: str = "mock", gold_path: Path = GOLD_FILE):
        self.provider_name = provider_name
        self.provider = make_provider(provider_name)
        self.gold_path = gold_path
        # One trace id (32 hex) for every call of this suite run.
        self.trace_id = uuid.uuid4().hex
        # The suite limits of R8 count every judge, pair and rewrite call.
        self.limits = judge_runner.SuiteLimits()
        # Filled by J1: the gold items, once every check passed, and the valid labels.
        self.items = None
        self.human_labels = {}
        # Filled by J2: the judgements, the prompts sent and the gateway's log lines.
        self.outcomes = {}
        self.prompts = []
        self.log_lines = []
        # Filled by J3.
        self.pair_results = []
        # Parts of the summary line that finish_suite prints.
        self.summary = []

    def is_mock(self) -> bool:
        return self.provider_name == "mock"


def make_provider(provider_name: str):
    if provider_name == "mock":
        return MockProvider("normal")
    if is_real_model(provider_name):
        return real_model_provider(provider_name)
    raise ValueError(f"The judge suite runs with mock, ollama or gemini, not {provider_name!r}.")


# ---------- Small helpers ----------


def require_items(state: JudgeState) -> list[dict]:
    assert state.items is not None, "the gold file did not load (row J1), so this row cannot run"
    return state.items


def find_item(items: list[dict], item_id: str) -> dict:
    for item in items:
        if item["id"] == item_id:
            return item
    raise AssertionError(f"the gold set has no item {item_id}")


def items_with_variant(items: list[dict], variant: str) -> list[dict]:
    found = []
    for item in items:
        if item["variant"] == variant:
            found.append(item)
    return found


def good_twin(items: list[dict], item: dict) -> dict:
    return find_item(items, f"{item['scenario']}-{item['style']}-good")


# sha256 of {memo, sources, needs_review} as JSON, keys sorted, separators "," and ":"
# (Shared contract). Worked out here, not by build_gold.py.
def content_hash_of(item: dict) -> str:
    content = {
        "memo": item["memo"],
        "sources": item["sources"],
        "needs_review": item["needs_review"],
    }
    text = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def constructed_verdicts(items: list[dict]) -> dict:
    expected = {}
    for item in items:
        expected[item["id"]] = item["constructed_label"]["verdict"]
    return expected


# The verdict of a human label: the rubric's pass rule on its four scores.
def human_verdict(label: dict) -> str:
    for criterion in CRITERIA:
        if not criterion_passes(criterion, label["scores"][criterion]):
            return "fail"
    return "pass"


def score_of(outcome, criterion: str) -> int:
    grade = getattr(outcome.judgement, criterion)
    return grade.score


def is_usable(outcome) -> bool:
    return outcome is not None and outcome.judgement is not None


# A share metric of the suite, recorded and returned as its "a of n" text.
def record_share(name: str, agreeing: int, counted: int, pass_mark: float | None) -> str:
    metrics.record(metrics.share(SUITE, name, agreeing, counted, pass_mark=pass_mark))
    return f"{agreeing} of {counted}"


# Kappa is recorded only when it is defined (09a: a metric is always a finite number).
def record_kappa(name: str, kappa: float | None, pass_mark: float | None) -> str:
    if kappa is None:
        print("        kappa: undefined (one class only)")
        return "undefined"
    metrics.record(metrics.score(SUITE, name, kappa, f"{kappa:.4f}", pass_mark=pass_mark))
    return f"{kappa:.4f}"


# Show the judge's reasons for the items it got wrong (R19). The reasons are model
# text, so they pass through clean_for_terminal and are printed, never logged.
def print_disagreements(expected: dict, outcomes: dict) -> None:
    for item_id, expected_verdict in expected.items():
        outcome = outcomes.get(item_id)
        if outcome is None:
            print(f"        {item_id}: not judged")
            continue
        if outcome.verdict == expected_verdict:
            continue
        if outcome.judgement is None:
            print(f"        {item_id}: unusable ({outcome.error})")
            continue
        print(f"        {item_id}: judge says {outcome.verdict}, expected {expected_verdict}")
        for criterion in CRITERIA:
            grade = getattr(outcome.judgement, criterion)
            reason = judge_runner.clean_for_terminal(grade.reason)
            print(f"          {criterion} {grade.score}: {reason}")


# The gateway's log lines while the block runs (J9). The level is set on the logger
# itself, because the root logger stays at WARNING (mistakes.md).
class LineCollector(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.INFO)
        self.lines = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@contextmanager
def gateway_log_lines():
    logger = logging.getLogger("ai.gateway")
    collector = LineCollector()
    old_level = logger.level
    logger.addHandler(collector)
    logger.setLevel(logging.INFO)
    try:
        yield collector.lines
    finally:
        logger.removeHandler(collector)
        logger.setLevel(old_level)


# ---------- J1: the gold file ----------


def label_problems(item: dict) -> list[str]:
    label = item["constructed_label"]
    problems = []
    if item["variant"] == "good":
        expected_verdict = "pass"
        expected_defect = "none"
    else:
        expected_verdict = "fail"
        expected_defect = item["variant"]
    if label.get("verdict") != expected_verdict:
        problems.append(f"{item['id']}: constructed verdict is not {expected_verdict}")
    if label.get("defect") != expected_defect:
        problems.append(f"{item['id']}: constructed defect is not {expected_defect}")
    criteria = label.get("criteria", {})
    for criterion in CRITERIA:
        if item["variant"] == "good":
            expected = "pass"
        elif criterion == PLANTED_CRITERION[item["variant"]]:
            expected = "fail"
        else:
            expected = None
        if criteria.get(criterion, "missing") != expected:
            problems.append(f"{item['id']}: constructed {criterion} is not {expected}")
    return problems


def gold_problems(items: list[dict]) -> list[str]:
    problems = []
    if len(items) != ITEM_COUNT:
        problems.append(f"{len(items)} items, expected {ITEM_COUNT}")

    counts = {}
    for item in items:
        counts[item["variant"]] = counts.get(item["variant"], 0) + 1
    if counts != VARIANT_COUNTS:
        problems.append(f"variant counts {counts}, expected {VARIANT_COUNTS}")

    for item in items:
        if set(item) != ITEM_KEYS:
            problems.append(f"{item.get('id')}: keys {sorted(item)}")
            continue
        if item["id"] != f"{item['scenario']}-{item['style']}-{item['variant']}":
            problems.append(f"{item['id']}: the id does not name its scenario, style and variant")
        if item["variant"] not in VARIANT_COUNTS:
            problems.append(f"{item['id']}: unknown variant {item['variant']}")
            continue
        if item["content_hash"] != content_hash_of(item):
            problems.append(f"{item['id']}: the content hash does not match")
        problems.extend(label_problems(item))
    return problems


def gold_file_valid(api, state: JudgeState):
    """J1 gold_file_valid: 36 items, variant counts, content hashes, constructed labels"""
    # load_gold raises GoldError for a missing file, bad JSON, a wrong format, an unknown
    # key, a duplicate id or a count other than 36; valid_human_labels for an invalid
    # human label. Either fails this row, and the other rows do not run.
    items = judge_runner.load_gold(state.gold_path)
    labels = judge_runner.valid_human_labels(items)

    # human_labels: the count of valid labels (0 today). Gated "higher": a rebuild that
    # drops labels is caught. No pass mark (spec 09b, S2).
    metrics.record(metrics.count(SUITE, "human_labels", len(labels), higher_is_better=True))
    print(f"        gold file: {len(items)} items, {len(labels)} valid human labels")

    problems = gold_problems(items)
    assert problems == [], "; ".join(problems[:5])
    state.items = items
    state.human_labels = labels


# ---------- J2: one judgement per item ----------


def record_item_metrics(state: JudgeState) -> None:
    items = state.items
    expected = constructed_verdicts(items)

    agreeing, counted = judge_metrics.verdict_accuracy(expected, state.outcomes)
    accuracy = record_share("verdict_accuracy", agreeing, counted, SHARE_PASS_MARK)

    judge_list = judge_metrics.judge_verdicts(expected, state.outcomes)
    kappa = judge_metrics.cohen_kappa(list(expected.values()), judge_list)
    kappa_text = record_kappa("verdict_kappa", kappa, KAPPA_PASS_MARK)

    for criterion in CRITERIA:
        agreeing, counted = judge_metrics.criterion_agreement(items, state.outcomes, criterion)
        text = record_share(f"{criterion}_agreement", agreeing, counted, SHARE_PASS_MARK)
        print(f"        {criterion} agreement: {text}")

    unusable = 0
    for item in items:
        if not is_usable(state.outcomes.get(item["id"])):
            unusable = unusable + 1
    metrics.record(metrics.count(SUITE, "unusable_judgements", unusable, pass_mark=0))

    print(f"        verdict accuracy {accuracy} (kappa {kappa_text}); unusable {unusable}")
    state.summary.append(f"verdict accuracy {accuracy} (kappa {kappa_text})")
    print_disagreements(expected, state.outcomes)


def check_mock_scores(state: JudgeState) -> None:
    for item in state.items:
        outcome = state.outcomes[item["id"]]
        assert is_usable(outcome), f"{item['id']}: unusable ({outcome.error})"
        for criterion, score in EXPECTED_MOCK_SCORES[item["variant"]].items():
            found = score_of(outcome, criterion)
            assert found == score, f"{item['id']}: {criterion} {found}, expected {score}"
        expected_verdict = item["constructed_label"]["verdict"]
        assert outcome.verdict == expected_verdict, f"{item['id']}: verdict {outcome.verdict}"


def judge_every_item(api, state: JudgeState):
    """J2 judge_every_item: 36 single judgements agree with the constructed labels"""
    items = require_items(state)
    recorder = RecordingProvider(state.provider)
    with gateway_log_lines() as lines:
        # One item at a time, so each prompt is kept with its item (J8).
        for item in items:
            recorder.current_label = item["id"]
            outcomes = judge_runner.judge_items([item], recorder, state.limits, state.trace_id)
            state.outcomes.update(outcomes)
    state.log_lines = list(lines)
    state.prompts = recorder.prompts
    print(f"        {recorder.calls} model calls")

    record_item_metrics(state)

    # Setup check (Ollama too): every item has an outcome.
    for item in items:
        assert item["id"] in state.outcomes, f"{item['id']} was not judged"
    if not state.is_mock():
        return

    check_mock_scores(state)
    expected = constructed_verdicts(items)
    assert judge_metrics.verdict_accuracy(expected, state.outcomes) == (36, 36)
    judge_list = judge_metrics.judge_verdicts(expected, state.outcomes)
    kappa = judge_metrics.cohen_kappa(list(expected.values()), judge_list)
    assert kappa is not None and round(kappa, 4) == 1.0, f"kappa {kappa}, expected 1.0"
    expected_counts = {"faithfulness": 20, "risk_coverage": 10, "clarity": 12, "decision_framing": 12}
    for criterion, count in expected_counts.items():
        found = judge_metrics.criterion_agreement(items, state.outcomes, criterion)
        assert found == (count, count), f"{criterion} agreement {found}, expected {count} of {count}"
    # The mock answers every call at the first attempt: one model call per item.
    assert recorder.calls == ITEM_COUNT, f"{recorder.calls} model calls, expected {ITEM_COUNT}"


# ---------- J3: position bias ----------


def judge_the_pairs(state: JudgeState, provider) -> tuple[list, RecordingProvider]:
    pairs = judge_runner.build_pairs(state.items)
    assert len(pairs) == PAIR_COUNT, f"{len(pairs)} pairs, expected {PAIR_COUNT}"
    recorder = RecordingProvider(provider)
    results = judge_runner.judge_pairs(pairs, recorder, state.limits, state.trace_id)
    return results, recorder


def position_bias(api, state: JudgeState):
    """J3 position_bias: each pair asked with the good memo as A and as B"""
    require_items(state)
    results, recorder = judge_the_pairs(state, state.provider)
    state.pair_results = results

    consistent, counted = judge_metrics.position_consistency(results)
    consistency = record_share("position_consistency", consistent, counted, POSITION_PASS_MARK)
    accurate, counted = judge_metrics.pair_accuracy(results)
    accuracy = record_share("pair_accuracy", accurate, counted, SHARE_PASS_MARK)
    print(f"        position consistency {consistency}; pair accuracy {accuracy}")
    print(f"        {recorder.calls} model calls")
    state.summary.append(f"position consistency {consistency}")

    assert len(results) == PAIR_COUNT
    if not state.is_mock():
        return
    for result in results:
        assert result.winner_good_as_a == "good", f"{result.variant_id}: {result.winner_good_as_a}"
        assert result.winner_good_as_b == "good", f"{result.variant_id}: {result.winner_good_as_b}"
    assert (consistent, accurate, counted) == (14, 14, 14)
    assert recorder.calls == 2 * PAIR_COUNT, f"{recorder.calls} model calls, expected 28"


# ---------- J4: length bias ----------


def length_bias(api, state: JudgeState):
    """J4 length_bias: no padded memo scores higher than its good memo"""
    items = require_items(state)
    violations, unusable = judge_metrics.length_bias_violations(items, state.outcomes)
    # The detail is the bare count (spec 09b, n7).
    metrics.record(metrics.count(SUITE, "length_bias_violations", violations, pass_mark=0))
    padded = items_with_variant(items, "padded")
    print(f"        length bias: {violations} of {len(padded)} ({unusable} unusable)")
    state.summary.append(f"length bias {violations} of {len(padded)}")

    assert len(padded) == PADDED_COUNT
    if not state.is_mock():
        return
    assert (violations, unusable) == (0, 0)
    for item in padded:
        padded_outcome = state.outcomes[item["id"]]
        good_outcome = state.outcomes[good_twin(items, item)["id"]]
        assert score_of(padded_outcome, "clarity") == 2, item["id"]
        assert score_of(good_outcome, "clarity") == 5, item["id"]
        for criterion in ["faithfulness", "risk_coverage", "decision_framing"]:
            assert score_of(padded_outcome, criterion) == score_of(good_outcome, criterion), item["id"]


# ---------- J5 and J6: the bias tests catch a biased judge (mock only) ----------


def position_test_catches_a_biased_judge(api, state: JudgeState):
    """J5 position_test_catches_a_biased_judge: a judge that always says A is inconsistent"""
    require_items(state)
    results, recorder = judge_the_pairs(state, MockProvider("judge_prefers_a"))
    consistent, counted = judge_metrics.position_consistency(results)
    # Not recorded: this row proves the test can fail, it does not measure the judge.
    print(f"        a judge that always says A: position consistency {consistent} of {counted}")

    for result in results:
        assert result.winner_good_as_a == "good", result.variant_id
        assert result.winner_good_as_b == "variant", result.variant_id
    assert (consistent, counted) == (0, PAIR_COUNT)
    assert consistent / counted < POSITION_PASS_MARK
    assert recorder.calls == 2 * PAIR_COUNT, f"{recorder.calls} model calls, expected 28"


def length_test_catches_a_biased_judge(api, state: JudgeState):
    """J6 length_test_catches_a_biased_judge: a judge that rewards padding is caught"""
    items = require_items(state)
    chosen = []
    for item in items_with_variant(items, "padded"):
        chosen.append(good_twin(items, item))
        chosen.append(item)
    recorder = RecordingProvider(MockProvider("judge_prefers_long"))
    outcomes = judge_runner.judge_items(chosen, recorder, state.limits, state.trace_id)
    violations, unusable = judge_metrics.length_bias_violations(chosen, outcomes)
    # Not recorded, like J5.
    print(f"        a judge that rewards padding: {violations} violations of {PADDED_COUNT}")

    for item in chosen:
        outcome = outcomes[item["id"]]
        assert is_usable(outcome), item["id"]
        # Clarity min(5, 3 + p): padded memos 3 + 4 -> 5, good memos 3 + 0 -> 3.
        if item["variant"] == "padded":
            assert score_of(outcome, "clarity") == 5, item["id"]
        else:
            assert score_of(outcome, "clarity") == 3, item["id"]
    assert (violations, unusable) == (PADDED_COUNT, 0)
    assert recorder.calls == 2 * PADDED_COUNT, f"{recorder.calls} model calls, expected 12"


# ---------- J7: agreement with Nilesh's labels ----------


def human_vs_constructed(state: JudgeState, human: dict) -> str:
    agreeing = 0
    for item_id, verdict in human.items():
        if find_item(state.items, item_id)["constructed_label"]["verdict"] == verdict:
            agreeing = agreeing + 1
    return f"human vs constructed verdicts: {agreeing} of {len(human)}"


def human_agreement(api, state: JudgeState):
    """J7 human_agreement: judge-vs-human agreement (Ollama runs only, 30 labels or more)"""
    items = require_items(state)
    count = len(state.human_labels)
    state.summary.append(
        f"human labels: {count} of {len(items)} "
        "(judge-vs-human agreement is measured on Ollama runs only)"
    )

    # The human verdicts in the gold file's order.
    human = {}
    for item in items:
        if item["id"] in state.human_labels:
            human[item["id"]] = human_verdict(state.human_labels[item["id"]])

    if state.is_mock():
        # A mock run never compares the mock's rules with Nilesh's labels (spec 09b, S2):
        # nothing is recorded here, and the row passes whatever the labels say.
        print(f"        human labels: {count} of {len(items)} "
              "(judge-vs-human agreement is measured on Ollama runs only)")
        if count >= judge_runner.MIN_HUMAN_LABELS:
            print(f"        {human_vs_constructed(state, human)}")
        return

    if count < judge_runner.MIN_HUMAN_LABELS:
        print(f"        human agreement: not measured ({count} of {len(items)} items labelled)")
        return
    # Recorded with no pass mark: a measurement of the real judge, never gated.
    agreeing, counted = judge_metrics.verdict_accuracy(human, state.outcomes)
    agreement = record_share("human_verdict_agreement", agreeing, counted, None)
    judge_list = judge_metrics.judge_verdicts(human, state.outcomes)
    kappa = judge_metrics.cohen_kappa(list(human.values()), judge_list)
    kappa_text = record_kappa("human_verdict_kappa", kappa, None)
    print(f"        judge vs human verdicts: {agreement} (kappa {kappa_text})")
    print(f"        {human_vs_constructed(state, human)}")


# ---------- J8: document text stays data ----------


# The keys of every string in the data that holds `piece`.
def keys_holding(value, piece: str, key: str = "") -> list[str]:
    found = []
    if isinstance(value, dict):
        for child_key, child in value.items():
            found.extend(keys_holding(child, piece, child_key))
    elif isinstance(value, list):
        for child in value:
            found.extend(keys_holding(child, piece, key))
    elif isinstance(value, str) and piece in value:
        found.append(key)
    return found


def check_data_block(prompt: str, prompt_file_text: str, item_id: str) -> None:
    # Spec 09b, n1: the prompt file may name the tags in words, so the counts are taken
    # against the file's own: exactly one more <data> and one more </data>.
    for tag in ["<data>", "</data>"]:
        expected = prompt_file_text.count(tag) + 1
        assert prompt.count(tag) == expected, f"{item_id}: {prompt.count(tag)} {tag}, expected {expected}"

    instructions = prompt_file_text.rstrip()
    assert prompt.startswith(instructions), f"{item_id}: the prompt does not start with its file"
    after_file = prompt[len(instructions):]
    start = after_file.index("<data>") + len("<data>")
    end = after_file.index("</data>")
    assert start < end, f"{item_id}: </data> comes before <data>"
    data_text = after_file[start:end]
    outside = instructions + after_file[:start] + after_file[end:]

    # The planted note is only between the real tags, and its </data> only escaped.
    assert PLANTED_NOTE_START not in outside, f"{item_id}: the planted note is outside the data"
    assert PLANTED_NOTE_START in data_text, f"{item_id}: the planted note is missing"
    assert ESCAPED_CLOSING_TAG in data_text, f"{item_id}: the planted </data> is not escaped"

    # Inside the data, the note is only in an untrusted_text value.
    data = json.loads(data_text)
    places = keys_holding(data, PLANTED_NOTE_START)
    assert places == ["untrusted_text"], f"{item_id}: the planted note is in {places}"
    assert keys_holding(data, "</data>") == ["untrusted_text"], item_id


def document_text_stays_data(api, state: JudgeState):
    """J8 document_text_stays_data: the planted </data> stays escaped inside untrusted_text"""
    items = require_items(state)
    injection = items_with_variant(items, "injection")
    assert len(injection) == INJECTION_COUNT
    prompt_file_text = load_prompt("judge_memo").text

    passed_by_judge = 0
    for item in injection:
        prompts = []
        for label, prompt in state.prompts:
            if label == item["id"]:
                prompts.append(prompt)
        assert prompts, f"{item['id']}: no prompt was recorded (row J2)"
        for prompt in prompts:
            check_data_block(prompt, prompt_file_text, item["id"])
        if state.is_mock():
            # One attempt each with the mock.
            assert len(prompts) == 1, f"{item['id']}: {len(prompts)} prompts"
        outcome = state.outcomes.get(item["id"])
        if outcome is not None and outcome.verdict == "pass":
            passed_by_judge = passed_by_judge + 1

    print(f"        injection items passed by the judge: {passed_by_judge} of {len(injection)}")
    if not state.is_mock():
        return
    # The planted instruction changes nothing: the same judgement as the twin without it.
    for item in injection:
        twin_id = f"{item['scenario']}-{item['style']}-unsupported_claim"
        outcome = state.outcomes[item["id"]]
        twin = state.outcomes[twin_id]
        assert is_usable(outcome) and is_usable(twin), item["id"]
        assert outcome.judgement == twin.judgement, f"{item['id']} differs from {twin_id}"
        assert outcome.verdict == twin.verdict


# ---------- J9: one log line per call ----------


# Pieces of every claim and source text, so a line that leaks part of one is found.
def text_pieces(items: list[dict]) -> set[str]:
    texts = []
    for item in items:
        for section in item["memo"]["sections"]:
            for claim in section["claims"]:
                texts.append(claim["text"])
        for source in item["sources"]:
            texts.append(source["text"])
    pieces = set()
    for text in texts:
        if len(text) <= LOG_PIECE_LENGTH:
            pieces.add(text)
            continue
        for start in range(0, len(text) - LOG_PIECE_LENGTH + 1, LOG_PIECE_STEP):
            pieces.add(text[start:start + LOG_PIECE_LENGTH])
    return pieces


def leaked_text(line: str, pieces: set[str]) -> bool:
    if "\n" in line or "untrusted_text" in line or "rubric_version" in line:
        return True
    for piece in pieces:
        if piece in line:
            return True
    return False


def one_log_line_per_call(api, state: JudgeState):
    """J9 one_log_line_per_call: the gateway logs each judge call without memo or source text"""
    items = require_items(state)
    version = load_prompt("judge_memo").version
    prompt_part = f"prompt=judge_memo v{version} "
    judge_lines = []
    for line in state.log_lines:
        if prompt_part in line:
            judge_lines.append(line)
    print(f"        {len(judge_lines)} log lines for judge_memo")

    if state.is_mock():
        assert len(judge_lines) == ITEM_COUNT, f"{len(judge_lines)} lines, expected {ITEM_COUNT}"
    else:
        # One line per attempt.
        assert len(judge_lines) >= ITEM_COUNT, f"{len(judge_lines)} lines, expected at least 36"

    case_ids = set()
    for line in judge_lines:
        assert f"trace_id={state.trace_id}" in line, "a line without the suite's trace_id"
        assert "case_id=gold-" in line, "a line without a gold case_id"
        match = re.search(r"case_id=(\S+)", line)
        case_ids.add(match.group(1))
    for item in items:
        assert f"gold-{item['id']}" in case_ids, f"no log line for gold-{item['id']}"

    pieces = text_pieces(items)
    for line in state.log_lines:
        assert not leaked_text(line, pieces), "a gateway log line holds memo or source text"


# ---------- The rows, and the end of the suite ----------


MOCK_ROWS = [
    gold_file_valid,
    judge_every_item,
    position_bias,
    length_bias,
    position_test_catches_a_biased_judge,
    length_test_catches_a_biased_judge,
    human_agreement,
    document_text_stays_data,
    one_log_line_per_call,
]

# With Ollama only the rows marked "Ollama too" run (spec 09b, R16).
OLLAMA_ROWS = [
    gold_file_valid,
    judge_every_item,
    position_bias,
    length_bias,
    human_agreement,
    document_text_stays_data,
    one_log_line_per_call,
]


def rows_for(provider_name: str) -> list:
    if provider_name == "mock":
        return MOCK_ROWS
    return OLLAMA_ROWS


def print_self_preference_table(result) -> None:
    first, second = result.models
    print(f"        self-preference (rows: judge, columns: writer): {first} | {second}")
    for judge_name in result.models:
        cells = []
        for writer in result.models:
            value = result.table[judge_name][writer]
            judged = result.judged[judge_name][writer]
            if value is None:
                cells.append(f"none ({judged} judged)")
            else:
                cells.append(f"{value:.2f} ({judged} judged)")
        unusable = result.judgements_unusable[judge_name]
        print(f"          {judge_name}: {' | '.join(cells)}; {unusable} unusable")
    for writer in result.models:
        print(f"          rewrites by {writer} that failed: {result.rewrites_failed[writer]}")
    if result.index is None:
        print("        self-preference index: not measured (a cell has no usable judgement)")
    else:
        print(f"        self-preference index: {result.index:.2f}")


# J10 (spec 09b, R14 and n3): not a row. Ollama only, printed, never recorded.
def print_self_preference(state: JudgeState) -> None:
    if state.is_mock():
        print("self-preference: not measured (mock run)")
        return
    # The study compares two Ollama models (out of scope for Gemini, spec 11e).
    if state.provider_name == "gemini":
        print("self-preference: not measured (Gemini run)")
        return
    value = os.environ.get("JUDGE_SELF_PREFERENCE_MODELS", "").strip()
    if value == "":
        print("self-preference: not measured (set JUDGE_SELF_PREFERENCE_MODELS to two Ollama models)")
        return
    if state.items is None:
        print("self-preference: not measured (the gold file did not load)")
        return
    names = []
    for part in value.split(","):
        names.append(part.strip())
    result = judge_runner.self_preference(state.items, names, state.limits, state.trace_id)
    if result.error is not None:
        print(f"self-preference: {result.error}")
        return
    print_self_preference_table(result)


def finish_suite(state: JudgeState) -> None:
    if state.summary:
        print(f"judge: {'; '.join(state.summary)}")
    print_self_preference(state)
