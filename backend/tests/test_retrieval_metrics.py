"""Tests for the retrieval metrics (spec 05, Evals, Metrics).

The expected numbers were worked out by hand in the spec, not by the code under test.
"""

import pytest

from rag.metrics import mean, precision_at_k, recall_at_k, reciprocal_rank

# The three hand-worked examples of the spec: (results, relevant ids).
FIRST = (["B", "A", "C", "D", "E"], {"A", "X"})
SECOND = (["A", "X"], {"A", "X"})
EMPTY = ([], {"A", "X"})


def test_first_example():
    ranked, relevant = FIRST
    assert precision_at_k(ranked, relevant, 5) == pytest.approx(0.2)
    assert recall_at_k(ranked, relevant, 5) == pytest.approx(0.5)
    assert reciprocal_rank(ranked, relevant, 5) == pytest.approx(0.5)


def test_second_example_divides_precision_by_k_even_with_fewer_results():
    ranked, relevant = SECOND
    assert precision_at_k(ranked, relevant, 5) == pytest.approx(0.4)
    assert recall_at_k(ranked, relevant, 5) == pytest.approx(1.0)
    assert reciprocal_rank(ranked, relevant, 5) == pytest.approx(1.0)


def test_no_results_scores_zero():
    ranked, relevant = EMPTY
    assert precision_at_k(ranked, relevant, 5) == 0
    assert recall_at_k(ranked, relevant, 5) == 0
    assert reciprocal_rank(ranked, relevant, 5) == 0


def test_means_over_the_three_examples():
    examples = [FIRST, SECOND, EMPTY]
    precisions = []
    recalls = []
    reciprocal_ranks = []
    for ranked, relevant in examples:
        precisions.append(precision_at_k(ranked, relevant, 5))
        recalls.append(recall_at_k(ranked, relevant, 5))
        reciprocal_ranks.append(reciprocal_rank(ranked, relevant, 5))
    assert mean(precisions) == pytest.approx(0.2)
    assert mean(recalls) == pytest.approx(0.5)
    assert mean(reciprocal_ranks) == pytest.approx(0.5)


def test_only_the_first_k_results_count():
    # The only relevant result is at rank 6, outside the first 5.
    ranked = ["B", "C", "D", "E", "F", "A"]
    assert precision_at_k(ranked, {"A"}, 5) == 0
    assert recall_at_k(ranked, {"A"}, 5) == 0
    assert reciprocal_rank(ranked, {"A"}, 5) == 0
    # With k = 6 it counts.
    assert reciprocal_rank(ranked, {"A"}, 6) == pytest.approx(1 / 6)


def test_reciprocal_rank_uses_the_first_relevant_result():
    assert reciprocal_rank(["B", "C", "A", "X"], {"A", "X"}, 5) == pytest.approx(1 / 3)


def test_recall_counts_each_relevant_id_once():
    # A repeated id must not push recall above 1.
    assert recall_at_k(["A", "A", "A"], {"A", "X"}, 5) == pytest.approx(0.5)


def test_recall_with_no_relevant_ids_is_zero():
    assert recall_at_k(["A"], set(), 5) == 0


def test_mean_of_nothing_is_zero():
    assert mean([]) == 0
