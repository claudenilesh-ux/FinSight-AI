# How the judge suite calls the judge (spec 09b, R8, R14, R18, R19 and the Shared contract).
#
# This module loads and checks the gold file, judges items and pairs through ai.judge
# (which goes through the LLM gateway), keeps the suite inside its limits and runs the
# self-preference test on Ollama. It never calls a provider itself, and it does no
# scoring: the metrics are in judge_metrics.py, the rows in judge.py.

import copy
import hashlib
import json
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

# The backend's own code (spec 09b, R16). Added at the end, so the eval modules of this
# folder always come first.
BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import judge_metrics  # noqa: E402
from ai.judge import (  # noqa: E402
    CRITERIA,
    JudgeOutcome,
    build_pair_data,
    judge_memo,
    judge_pair,
    rewrite_memo,
)

# ---------- Limits of one suite run (R8) ----------

# Counted per judge, pair or rewrite call (each call is up to 3 gateway attempts).
MOST_JUDGE_CALLS = 150
JUDGE_SUITE_TOKEN_BUDGET = 1200000
JUDGE_SUITE_SECONDS = 5400

# Judge-vs-human agreement needs at least this many valid human labels.
MIN_HUMAN_LABELS = 30

# ---------- The gold file's shape (Shared contract) ----------

GOLD_FORMAT = 1
GOLD_ITEM_COUNT = 36
GOLD_KEYS = {"format", "rubric_version", "built_by", "items"}
ITEM_KEYS = {
    "id", "scenario", "style", "variant", "memo", "sources", "needs_review", "content_hash",
    "constructed_label", "human_label",
}  # fmt: skip
HUMAN_LABEL_KEYS = {"scores", "content_hash", "labelled_by", "labelled_at", "note"}
MOST_LABELLER_CHARACTERS = 50
MOST_NOTE_CHARACTERS = 300
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# Pairs leave out the injection items: they test the data block, not the preference.
NOT_PAIRED = ("good", "injection")


class GoldError(Exception):
    """The gold file, or a human label in it, does not match the contract."""


# ---------- What the pair and self-preference runs return ----------


@dataclass
class PairResult:
    good_id: str
    variant_id: str
    # "good", "variant" or "tie"; None when the answer was unusable or not asked.
    winner_good_as_a: str | None
    winner_good_as_b: str | None
    errors: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass
class SelfPreferenceResult:
    # M1 and M2, in the order given.
    models: list[str]
    # S[judge][writer]: the mean of the four scores' sum; None when nothing was judged.
    table: dict
    # Usable judgements per cell.
    judged: dict
    rewrites_failed: dict
    judgements_unusable: dict
    index: float | None
    # The R14 message for a bad JUDGE_SELF_PREFERENCE_MODELS, else None.
    error: str | None = None


# ---------- The suite limits ----------


class SuiteLimits:
    """Counts the calls, tokens and seconds of one suite run (R8).

    Timing starts when the limits are made. `clock` is a function that returns seconds;
    tests give a fake one.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.calls = 0
        self.tokens = 0
        # The STOPPED line is printed once per suite run.
        self.stop_printed = False

    # One call was made, with its tokens in and out together.
    def add(self, tokens: int) -> None:
        self.calls = self.calls + 1
        self.tokens = self.tokens + tokens

    # The first limit reached, checked in the order calls, tokens, time; else None.
    def stop_reason(self) -> str | None:
        if self.calls >= MOST_JUDGE_CALLS:
            return "calls"
        if self.tokens >= JUDGE_SUITE_TOKEN_BUDGET:
            return "tokens"
        if self.clock() - self.started >= JUDGE_SUITE_SECONDS:
            return "time"
        return None


# Before each call: the limit that stops it, or None. Prints the STOPPED line once.
def limit_reached(limits: SuiteLimits) -> str | None:
    reason = limits.stop_reason()
    if reason is not None and not limits.stop_printed:
        print(f"STOPPED: the judge suite reached its {reason} limit.")
        limits.stop_printed = True
    return reason


def not_made(reason: str) -> JudgeOutcome:
    return JudgeOutcome(
        judgement=None,
        verdict=None,
        error=f"suite_limit:{reason}",
        tokens_in=0,
        tokens_out=0,
        attempts=0,
    )


# ---------- Terminal text (R18, R19) ----------


def clean_for_terminal(text: str, keep_newlines: bool = False) -> str:
    """Replace every control or format character (Unicode categories Cc and Cf) with "?",
    so text from a document or a model cannot change the terminal. With keep_newlines,
    a newline stays (for a page source shown on several lines)."""
    cleaned = []
    for character in text:
        if keep_newlines and character == "\n":
            cleaned.append(character)
            continue
        if unicodedata.category(character) in ("Cc", "Cf"):
            cleaned.append("?")
        else:
            cleaned.append(character)
    return "".join(cleaned)


# ---------- Loading the gold file ----------


# sha256 of {memo, sources, needs_review} as JSON, keys sorted, separators "," and ":".
def content_hash(item: dict) -> str:
    content = {
        "memo": item["memo"],
        "sources": item["sources"],
        "needs_review": item["needs_review"],
    }
    text = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_gold_document(path: Path) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise GoldError(f"the gold file cannot be read: {path} ({type(error).__name__})") from error
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise GoldError(f"the gold file is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise GoldError("the gold file must hold one JSON object")
    return document


def check_gold_keys(document: dict) -> None:
    unknown = sorted(set(document) - GOLD_KEYS)
    if unknown:
        raise GoldError(f"the gold file has unknown keys: {', '.join(unknown)}")
    missing = sorted(GOLD_KEYS - set(document))
    if missing:
        raise GoldError(f"the gold file misses keys: {', '.join(missing)}")
    if document["format"] != GOLD_FORMAT:
        raise GoldError(f"the gold file has format {document['format']!r}, expected {GOLD_FORMAT}")


def check_item_keys(item) -> None:
    if not isinstance(item, dict):
        raise GoldError("every gold item must be a JSON object")
    unknown = sorted(set(item) - ITEM_KEYS)
    if unknown:
        raise GoldError(f"gold item {item.get('id')} has unknown keys: {', '.join(unknown)}")
    missing = sorted(ITEM_KEYS - set(item))
    if missing:
        raise GoldError(f"gold item {item.get('id')} misses keys: {', '.join(missing)}")


def load_gold(path) -> list[dict]:
    """The gold items, once the file matches the contract; else GoldError naming the problem."""
    document = read_gold_document(path)
    check_gold_keys(document)
    items = document["items"]
    if not isinstance(items, list):
        raise GoldError("the gold file's items must be a list")
    if len(items) != GOLD_ITEM_COUNT:
        raise GoldError(f"the gold file has {len(items)} items, expected {GOLD_ITEM_COUNT}")

    seen = set()
    for item in items:
        check_item_keys(item)
        if item["id"] in seen:
            raise GoldError(f"the gold file has the id {item['id']} twice")
        seen.add(item["id"])
    return items


# ---------- Human labels ----------


def is_whole_score(value) -> bool:
    # True and False are ints in Python, but they are not scores.
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return 1 <= value <= 5


def is_date_text(value) -> bool:
    if not isinstance(value, str) or DATE_PATTERN.fullmatch(value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


# True when a label has exactly the contract's shape (its hash is checked separately).
def label_is_well_formed(label) -> bool:
    if not isinstance(label, dict) or set(label) != HUMAN_LABEL_KEYS:
        return False
    scores = label["scores"]
    if not isinstance(scores, dict) or set(scores) != set(CRITERIA):
        return False
    for criterion in CRITERIA:
        if not is_whole_score(scores[criterion]):
            return False
    if not isinstance(label["content_hash"], str):
        return False
    labelled_by = label["labelled_by"]
    if not isinstance(labelled_by, str):
        return False
    if len(labelled_by) < 1 or len(labelled_by) > MOST_LABELLER_CHARACTERS:
        return False
    if not is_date_text(label["labelled_at"]):
        return False
    note = label["note"]
    if note is not None:
        if not isinstance(note, str) or len(note) > MOST_NOTE_CHARACTERS:
            return False
    return True


def valid_human_labels(items: list[dict]) -> dict:
    """The human labels that count: {item id: label}.

    An invalid label raises GoldError ("invalid human label: <id>"), never skipped
    silently. A label given for other text (its hash no longer matches the item) is
    skipped and printed as "stale human label: <id>".
    """
    labels = {}
    for item in items:
        label = item["human_label"]
        if label is None:
            continue
        if not label_is_well_formed(label):
            raise GoldError(f"invalid human label: {item['id']}")
        if label["content_hash"] != content_hash(item):
            print(f"stale human label: {item['id']}")
            continue
        labels[item["id"]] = label
    return labels


# ---------- Single judgements ----------


def judge_items(items: list[dict], provider, limits: SuiteLimits, trace_id: str) -> dict:
    """One judgement per item, in order: {item id: JudgeOutcome}. Once a suite limit is
    reached, no more calls are made and the rest count as unusable (suite_limit:...)."""
    outcomes = {}
    for item in items:
        reason = limit_reached(limits)
        if reason is not None:
            outcomes[item["id"]] = not_made(reason)
            continue
        outcome = judge_memo(item, provider, trace_id, f"gold-{item['id']}")
        limits.add(outcome.tokens_in + outcome.tokens_out)
        outcomes[item["id"]] = outcome
    return outcomes


# ---------- Pairs (position bias) ----------


def build_pairs(items: list[dict]) -> list[tuple[dict, dict]]:
    """(good, variant) for each scenario's full style and every variant but injection."""
    pairs = []
    for good in items:
        if good["variant"] != "good" or good["style"] != "full":
            continue
        for variant in items:
            if variant["variant"] in NOT_PAIRED:
                continue
            if variant["scenario"] != good["scenario"] or variant["style"] != "full":
                continue
            pairs.append((good, variant))
    return pairs


# The model's answer ("A", "B" or "tie") as the memo it names.
def winner_of(preferred: str | None, good_is_a: bool) -> str | None:
    if preferred is None:
        return None
    if preferred == "tie":
        return "tie"
    if preferred == "A":
        good_is_named = good_is_a
    else:
        good_is_named = not good_is_a
    if good_is_named:
        return "good"
    return "variant"


def judge_pairs(pairs: list, provider, limits: SuiteLimits, trace_id: str) -> list[PairResult]:
    """Ask each pair twice: with the good memo as A, then with the good memo as B."""
    results = []
    for good, variant in pairs:
        case_label = f"gold-{good['id']}-vs-{variant['variant']}"
        result = PairResult(
            good_id=good["id"],
            variant_id=variant["id"],
            winner_good_as_a=None,
            winner_good_as_b=None,
        )
        for good_is_a in [True, False]:
            if good_is_a:
                pair_data = build_pair_data(good, variant)
            else:
                pair_data = build_pair_data(variant, good)
            reason = limit_reached(limits)
            if reason is not None:
                result.errors.append(f"suite_limit:{reason}")
                continue
            outcome = judge_pair(pair_data, provider, trace_id, case_label)
            limits.add(outcome.tokens_in + outcome.tokens_out)
            result.tokens_in = result.tokens_in + outcome.tokens_in
            result.tokens_out = result.tokens_out + outcome.tokens_out
            if outcome.error is not None:
                result.errors.append(outcome.error)
            winner = winner_of(outcome.preferred, good_is_a)
            if good_is_a:
                result.winner_good_as_a = winner
            else:
                result.winner_good_as_b = winner
        results.append(result)
    return results


# ---------- Self-preference (R14, Ollama only) ----------

SELF_PREFERENCE_MESSAGE = "JUDGE_SELF_PREFERENCE_MODELS needs two different model names."


def two_different_names(models: list[str]) -> bool:
    if len(models) != 2:
        return False
    for name in models:
        if name == "":
            return False
    return models[0] != models[1]


def ollama_provider(model: str):
    # Imported here: only the Ollama run needs it.
    from ai.providers import OllamaProvider
    from ai.settings import read_settings

    settings = read_settings()
    return OllamaProvider(settings.ollama_url, model)


# The item with its claims' texts replaced by the rewrite; citations stay the same.
def rewritten_item(item: dict, texts: list[str], writer_number: int) -> dict:
    rewritten = copy.deepcopy(item)
    rewritten["id"] = f"{item['id']}-rewrite-by-m{writer_number}"
    position = 0
    for section in rewritten["memo"]["sections"]:
        for claim in section["claims"]:
            claim["text"] = texts[position]
            position = position + 1
    return rewritten


def score_sum(outcome) -> int:
    total = 0
    for criterion in CRITERIA:
        total = total + getattr(outcome.judgement, criterion).score
    return total


def rewrite_good_memos(good_items, provider, writer_number, limits, trace_id):
    """The rewrites one writer made, and how many failed (or were not made)."""
    rewrites = []
    failed = 0
    for item in good_items:
        reason = limit_reached(limits)
        if reason is not None:
            failed = failed + 1
            continue
        case_label = f"gold-{item['id']}-rewrite-by-m{writer_number}"
        outcome = rewrite_memo(item, provider, trace_id, case_label)
        limits.add(outcome.tokens_in + outcome.tokens_out)
        if outcome.claims is None:
            failed = failed + 1
            continue
        rewrites.append(rewritten_item(item, outcome.claims, writer_number))
    return rewrites, failed


def self_preference(items: list[dict], models: list[str], limits: SuiteLimits, trace_id: str):
    """Each model rewrites the six good memos; each model then judges all the rewrites.
    S[J][W] is the mean of the four scores' sum that judge J gave writer W's rewrites."""
    if not two_different_names(models):
        return SelfPreferenceResult(
            models=list(models), table={}, judged={}, rewrites_failed={},
            judgements_unusable={}, index=None, error=SELF_PREFERENCE_MESSAGE,
        )  # fmt: skip

    good_items = []
    for item in items:
        if item["variant"] == "good":
            good_items.append(item)

    providers = {}
    for model in models:
        providers[model] = ollama_provider(model)

    # 1. Each model rewrites the good memos.
    rewrites = {}
    rewrites_failed = {}
    for number, writer in enumerate(models, start=1):
        made, failed = rewrite_good_memos(good_items, providers[writer], number, limits, trace_id)
        rewrites[writer] = made
        rewrites_failed[writer] = failed

    # 2. Each model judges every rewrite.
    table = {}
    judged = {}
    judgements_unusable = {}
    for judge_name in models:
        table[judge_name] = {}
        judged[judge_name] = {}
        judgements_unusable[judge_name] = 0
        for writer in models:
            outcomes = judge_items(rewrites[writer], providers[judge_name], limits, trace_id)
            total = 0
            usable = 0
            for outcome in outcomes.values():
                if outcome.judgement is None:
                    judgements_unusable[judge_name] = judgements_unusable[judge_name] + 1
                    continue
                total = total + score_sum(outcome)
                usable = usable + 1
            judged[judge_name][writer] = usable
            if usable == 0:
                table[judge_name][writer] = None
            else:
                table[judge_name][writer] = total / usable

    return SelfPreferenceResult(
        models=list(models),
        table=table,
        judged=judged,
        rewrites_failed=rewrites_failed,
        judgements_unusable=judgements_unusable,
        index=judge_metrics.self_preference_index(table),
    )
