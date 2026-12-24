# Tests of the knowledge-graph gold file (spec 13b, Evals).
#
# evals/gold/graph_questions.json holds the golden questions of rows G1 and G2 of the
# retrieval suite. These tests check only its shape: each question has its kind, case,
# target and expected answer, and there are 6 ratio_sources and 4 document_ratios.
# The answers themselves were worked out by running the engine on the samples.

import json
from pathlib import Path

import pytest

import retrieval
from calculations.ratio_rules import RATIOS

PROJECT = Path(__file__).resolve().parent.parent.parent
GOLD_FILE = PROJECT / "evals" / "gold" / "graph_questions.json"
SAMPLES = PROJECT / "samples"

KINDS = ["ratio_sources", "document_ratios"]
EXPECTED_COUNTS = {"ratio_sources": 6, "document_ratios": 4}
QUESTION_KEYS = {
    "ratio_sources": {"id", "kind", "case", "target", "question", "expected"},
    "document_ratios": {"id", "kind", "case", "target", "expected"},
}
EXPECTED_KEYS = {
    "ratio_sources": {"pages", "figures_without_page", "missing"},
    "document_ratios": {"has_figures", "ratios"},
}


def load_gold() -> dict:
    return json.loads(GOLD_FILE.read_text())


def ratio_names() -> list[str]:
    names = []
    for rule in RATIOS:
        names.append(rule.name)
    return names


def figure_names() -> set[str]:
    names = set()
    for rule in RATIOS:
        for name in rule.needs:
            names.add(name)
    return names


def questions_of_kind(kind: str) -> list[dict]:
    found = []
    for question in load_gold()["questions"]:
        if question["kind"] == kind:
            found.append(question)
    return found


def test_the_file_is_the_one_the_suite_reads():
    assert retrieval.GRAPH_GOLD_FILE == GOLD_FILE


def test_counts_of_each_kind():
    counts = {}
    for kind in KINDS:
        counts[kind] = 0
    for question in load_gold()["questions"]:
        assert question["kind"] in KINDS, question
        counts[question["kind"]] = counts[question["kind"]] + 1
    assert counts == EXPECTED_COUNTS


def test_ids_are_unique():
    ids = []
    for question in load_gold()["questions"]:
        ids.append(question["id"])
    assert len(ids) == len(set(ids)), ids


# The cases are the ones the retrieval suite uploads, in the same order.
def test_cases_match_the_suite():
    cases = load_gold()["cases"]
    assert cases["A"] == [retrieval.STATEMENT_FILE, retrieval.NOTES_FILE]
    assert cases["B"] == retrieval.AL_NOOR_FILES + [retrieval.NOTES_FILE]
    for filenames in cases.values():
        for filename in filenames:
            assert (SAMPLES / filename).is_file(), filename


@pytest.mark.parametrize("kind", KINDS)
def test_each_question_has_its_keys(kind):
    for question in questions_of_kind(kind):
        assert set(question) == QUESTION_KEYS[kind], question["id"]
        assert set(question["expected"]) == EXPECTED_KEYS[kind], question["id"]
        assert question["case"] in load_gold()["cases"], question["id"]


def test_ratio_sources_targets_and_answers():
    targets = []
    for question in questions_of_kind("ratio_sources"):
        targets.append(question["target"])
        # G2 asks the question in words, so it must not be empty.
        assert question["question"].strip() != "", question["id"]
        # The six ratio questions are asked in case A (G2 searches case A).
        assert question["case"] == "A", question["id"]
        case_files = load_gold()["cases"][question["case"]]
        expected = question["expected"]
        assert expected["pages"], f"{question['id']} expects no page"
        for page in expected["pages"]:
            assert set(page) == {"filename", "page"}, question["id"]
            assert page["filename"] in case_files, question["id"]
            assert isinstance(page["page"], int), question["id"]
            assert page["page"] >= 1, question["id"]
        for name in expected["figures_without_page"] + expected["missing"]:
            assert name in figure_names(), f"{question['id']}: unknown figure {name}"
    # Each ratio is asked once.
    assert sorted(targets) == sorted(ratio_names())


def test_only_the_loan_ratio_has_a_figure_without_page():
    for question in questions_of_kind("ratio_sources"):
        without_page = question["expected"]["figures_without_page"]
        if question["target"] == "debt_service_coverage_with_new_loan":
            assert without_page == ["new_loan_payments"]
        else:
            assert without_page == [], question["id"]


def test_document_ratios_targets_and_answers():
    for question in questions_of_kind("document_ratios"):
        case_files = load_gold()["cases"][question["case"]]
        assert question["target"] in case_files, question["id"]
        expected = question["expected"]
        assert isinstance(expected["has_figures"], bool), question["id"]
        # The ratios are listed in RATIOS order, each once.
        in_order = []
        for name in ratio_names():
            if name in expected["ratios"]:
                in_order.append(name)
        assert expected["ratios"] == in_order, question["id"]
        # A document with no figures is used by no ratio.
        if not expected["has_figures"]:
            assert expected["ratios"] == [], question["id"]
