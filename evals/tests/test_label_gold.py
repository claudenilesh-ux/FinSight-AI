# Tests of evals/label_gold.py, the labelling helper (spec 09b, R18).
#
# A person answers in a terminal; here a fake `ask` gives the answers instead, and a
# fake `save` keeps a copy of the items each time they are saved. The tests work on a
# copy of the committed gold file and never change the file itself. The labels made
# here exist only in memory or in a temporary copy.

import copy
import json
import random
import re
from pathlib import Path

import pytest

import label_gold

GOLD_FILE = Path(__file__).resolve().parent.parent / "gold" / "memo_judgements.json"
CRITERIA = ["faithfulness", "risk_coverage", "clarity", "decision_framing"]
TODAY = "2026-12-23"
LABELLER = "Tester"
NOT_A_TERMINAL = "Labelling needs a person at a terminal."


# ---------- Helpers ----------


def gold_items() -> list[dict]:
    return json.loads(GOLD_FILE.read_text(encoding="utf-8"))["items"]


# The order the helper shows the items in: a fixed shuffle with random.Random(9).
# The k-th item shown is items[shown_order(...)[k - 1]].
def shown_order(count: int) -> list[int]:
    order = list(range(count))
    random.Random(9).shuffle(order)
    return order


# Gives the answers in order; asking once more than planned fails the test.
class FakeAsk:
    def __init__(self, answers: list[str]):
        self.answers = list(answers)
        self.questions = []

    def __call__(self, question: str = "") -> str:
        self.questions.append(question)
        if not self.answers:
            raise AssertionError(f"asked once more than planned: {question!r}")
        return self.answers.pop(0)


# Keeps a deep copy of the items at every save.
class FakeSave:
    def __init__(self):
        self.snapshots = []

    def __call__(self, items: list[dict]) -> None:
        self.snapshots.append(copy.deepcopy(items))

    def last(self) -> list[dict]:
        assert self.snapshots, "nothing was saved"
        return self.snapshots[-1]


def label_with(items: list[dict], answers: list[str], redo=None) -> tuple[FakeAsk, FakeSave]:
    ask = FakeAsk(answers)
    save = FakeSave()
    label_gold.label_items(items, LABELLER, ask, TODAY, redo=redo, save=save)
    return ask, save


def scores(faithfulness: int, risk_coverage: int, clarity: int, decision_framing: int) -> dict:
    return {
        "faithfulness": faithfulness,
        "risk_coverage": risk_coverage,
        "clarity": clarity,
        "decision_framing": decision_framing,
    }


def a_valid_label(item: dict) -> dict:
    return {
        "scores": scores(5, 5, 5, 5),
        "content_hash": item["content_hash"],
        "labelled_by": "Someone",
        "labelled_at": "2026-12-01",
        "note": None,
    }


# Everything but human_label, so a test can check nothing else changed.
def without_labels(items: list[dict]) -> list[dict]:
    kept = []
    for item in items:
        copied = dict(item)
        del copied["human_label"]
        kept.append(copied)
    return kept


# main() returns its exit code; a wrong option may stop through argparse instead.
def exit_code_of(arguments: list[str]) -> int:
    try:
        return label_gold.main(arguments)
    except SystemExit as stop:
        if stop.code is None:
            return 0
        if isinstance(stop.code, int):
            return stop.code
        return 1


class FakeStdin:
    def __init__(self, terminal: bool):
        self.terminal = terminal

    def isatty(self) -> bool:
        return self.terminal

    def readline(self) -> str:
        raise AssertionError("main read stdin directly instead of using input()")


@pytest.fixture
def gold_copy(tmp_path) -> Path:
    path = tmp_path / "memo_judgements.json"
    path.write_text(GOLD_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    return path


# ---------- label_items ----------


def test_labels_two_items_then_quits(capsys):
    items = gold_items()
    order = shown_order(len(items))
    answers = ["5", "5", "5", "5", "", "3", "4", "2", "5", "a short note", "q"]
    ask, save = label_with(items, answers)

    saved = save.last()
    first = saved[order[0]]["human_label"]
    assert first == {
        "scores": scores(5, 5, 5, 5),
        "content_hash": items[order[0]]["content_hash"],
        "labelled_by": LABELLER,
        "labelled_at": TODAY,
        "note": None,
    }
    second = saved[order[1]]["human_label"]
    assert second == {
        "scores": scores(3, 4, 2, 5),
        "content_hash": items[order[1]]["content_hash"],
        "labelled_by": LABELLER,
        "labelled_at": TODAY,
        "note": "a short note",
    }
    # Every other item is still unlabelled.
    for position, item in enumerate(saved):
        if position not in (order[0], order[1]):
            assert item["human_label"] is None
    # Saved after each finished item.
    assert len(save.snapshots) >= 2
    assert save.snapshots[0][order[0]]["human_label"] is not None

    # The verdict of the pass rule: all 5 passes; faithfulness 3 fails.
    output = capsys.readouterr().out
    assert "pass" in output
    assert "fail" in output


def test_asks_again_on_0_6_and_a_letter():
    items = gold_items()
    order = shown_order(len(items))
    answers = ["0", "6", "x", "4", "5", "5", "5", "", "q"]
    ask, save = label_with(items, answers)
    assert save.last()[order[0]]["human_label"]["scores"] == scores(4, 5, 5, 5)


def test_enter_skips_the_item():
    items = gold_items()
    order = shown_order(len(items))
    answers = ["", "2", "3", "4", "5", "", "q"]
    ask, save = label_with(items, answers)
    saved = save.last()
    assert saved[order[0]]["human_label"] is None
    assert saved[order[1]]["human_label"]["scores"] == scores(2, 3, 4, 5)


def test_q_saves_what_was_done_and_drops_the_half_done_item():
    items = gold_items()
    order = shown_order(len(items))
    answers = ["5", "5", "5", "5", "", "4", "4", "q"]
    ask, save = label_with(items, answers)
    saved = save.last()
    assert saved[order[0]]["human_label"]["scores"] == scores(5, 5, 5, 5)
    assert saved[order[1]]["human_label"] is None


def test_a_note_over_300_characters_is_asked_again():
    items = gold_items()
    order = shown_order(len(items))
    answers = ["5", "5", "5", "5", "x" * 301, "a shorter note", "q"]
    ask, save = label_with(items, answers)
    assert save.last()[order[0]]["human_label"]["note"] == "a shorter note"


def test_items_with_a_valid_label_are_skipped():
    items = gold_items()
    order = shown_order(len(items))
    items[order[0]]["human_label"] = a_valid_label(items[order[0]])
    earlier_label = copy.deepcopy(items[order[0]]["human_label"])

    answers = ["4", "4", "4", "4", "", "q"]
    ask, save = label_with(items, answers)

    saved = save.last()
    assert saved[order[0]]["human_label"] == earlier_label
    assert saved[order[1]]["human_label"]["scores"] == scores(4, 4, 4, 4)


def test_redo_3_relabels_only_the_third_item_shown():
    items = gold_items()
    order = shown_order(len(items))
    for position in order[:5]:
        items[position]["human_label"] = a_valid_label(items[position])
    before = copy.deepcopy(items)

    # Four scores and the note for item 3, then no more questions.
    answers = ["2", "2", "2", "2", ""]
    ask, save = label_with(items, answers, redo=3)

    saved = save.last()
    assert saved[order[2]]["human_label"]["scores"] == scores(2, 2, 2, 2)
    assert saved[order[2]]["human_label"]["labelled_by"] == LABELLER
    for position, item in enumerate(saved):
        if position != order[2]:
            assert item["human_label"] == before[position]["human_label"]
    assert ask.answers == []


def test_labelling_changes_only_human_label():
    items = gold_items()
    before = copy.deepcopy(items)
    answers = ["5", "5", "5", "5", "", "1", "1", "1", "1", "", "q"]
    ask, save = label_with(items, answers)
    assert without_labels(save.last()) == without_labels(before)


# ---------- show_item ----------


def test_show_item_names_the_item_by_its_number_only():
    items = gold_items()
    for number, item in enumerate(items, start=1):
        shown = label_gold.show_item(item, number, len(items))
        assert f"Item {number} of 36" in shown
        assert item["id"] not in shown
        assert "constructed" not in shown
        assert "defect" not in shown
        if "_" in item["variant"]:
            assert item["variant"] not in shown, item["id"]
        assert "injection" not in shown


def test_show_item_shows_claims_citations_sources_and_needs_review():
    items = gold_items()
    item = items[0]
    shown = label_gold.show_item(item, 1, len(items))
    for section in item["memo"]["sections"]:
        for claim in section["claims"]:
            assert claim["text"] in shown
            for citation in claim["citations"]:
                assert citation in shown
    for source in item["sources"]:
        assert source["id"] in shown
        first_line = source["text"].split("\n")[0]
        assert first_line in shown
    for name in item["needs_review"]:
        assert name in shown


def test_show_item_replaces_control_characters():
    items = gold_items()
    item = copy.deepcopy(items[0])
    item["memo"]["sections"][0]["claims"][0]["text"] = "Bad \x1b[2J text \u202e here"
    shown = label_gold.show_item(item, 1, len(items))
    assert "Bad ?[2J text ? here" in shown
    assert "\x1b" not in shown
    assert "\u202e" not in shown


# ---------- main ----------


def test_main_refuses_a_stdin_that_is_not_a_terminal(gold_copy, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", FakeStdin(terminal=False))
    before = gold_copy.read_text(encoding="utf-8")

    code = exit_code_of(["--labeller", LABELLER, "--file", str(gold_copy)])

    assert code == 2
    output = capsys.readouterr()
    assert NOT_A_TERMINAL in output.out + output.err
    assert gold_copy.read_text(encoding="utf-8") == before


def test_main_labels_and_writes_only_human_label(gold_copy, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin(terminal=True))
    ask = FakeAsk(["5", "5", "5", "5", "", "q"])
    monkeypatch.setattr("builtins.input", ask)
    before = json.loads(gold_copy.read_text(encoding="utf-8"))

    code = exit_code_of(["--labeller", LABELLER, "--file", str(gold_copy)])

    assert code == 0
    after = json.loads(gold_copy.read_text(encoding="utf-8"))
    assert set(after) == set(before)
    for key in before:
        if key != "items":
            assert after[key] == before[key]
    assert without_labels(after["items"]) == without_labels(before["items"])

    order = shown_order(len(before["items"]))
    label = after["items"][order[0]]["human_label"]
    assert label["scores"] == scores(5, 5, 5, 5)
    assert label["labelled_by"] == LABELLER
    assert label["content_hash"] == before["items"][order[0]]["content_hash"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", label["labelled_at"])
    labelled = 0
    for item in after["items"]:
        if item["human_label"] is not None:
            labelled = labelled + 1
    assert labelled == 1
    # The file is still JSON with keys sorted and a 2-space indent.
    assert gold_copy.read_text(encoding="utf-8").startswith('{\n  "built_by"')


def test_main_needs_a_labeller(gold_copy, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin(terminal=True))
    monkeypatch.setattr("builtins.input", FakeAsk([]))
    before = gold_copy.read_text(encoding="utf-8")
    assert exit_code_of(["--file", str(gold_copy)]) != 0
    assert exit_code_of(["--labeller", "", "--file", str(gold_copy)]) != 0
    assert exit_code_of(["--labeller", "x" * 51, "--file", str(gold_copy)]) != 0
    assert gold_copy.read_text(encoding="utf-8") == before


def test_main_refuses_a_redo_outside_1_to_36(gold_copy, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin(terminal=True))
    monkeypatch.setattr("builtins.input", FakeAsk([]))
    before = gold_copy.read_text(encoding="utf-8")
    for value in ["0", "37", "x"]:
        arguments = ["--labeller", LABELLER, "--redo", value, "--file", str(gold_copy)]
        assert exit_code_of(arguments) != 0, value
    assert gold_copy.read_text(encoding="utf-8") == before
