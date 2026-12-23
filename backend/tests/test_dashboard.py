# The Grafana board's queries name only metrics and labels the app defines (spec 11c, R8).

import json

import pytest
from prometheus_client import REGISTRY

from observability import dashboard, metrics

QUERIES = dashboard.board_queries()


def test_the_board_has_12_panels_and_15_queries():
    board = json.loads(dashboard.BOARD.read_text())
    assert len(board["panels"]) == 12
    assert len(QUERIES) == 15


@pytest.mark.parametrize("query", QUERIES)
def test_every_query_names_only_known_metrics_and_labels(query):
    assert dashboard.query_problems(query) == []


@pytest.mark.parametrize(
    "query, problem",
    [
        ("rate(finsight_model_call_total[5m])", "unknown metric finsight_model_call_total"),
        ('sum(rate(finsight_cache_events_total{outcome="hit"}[5m]))', "unknown label outcome"),
        ("sum by (case_id) (rate(finsight_model_calls_total[5m]))", "unknown label case_id"),
        ("sum(rate(http_requests_total[5m]))", "names no FinSight metric"),
    ],
)
def test_the_check_finds_a_broken_query(query, problem):
    assert problem in dashboard.query_problems(query)


def test_the_label_list_matches_the_real_metrics():
    defined = {}
    for collector in [metrics.HTTP_REQUESTS, metrics.HTTP_SECONDS, metrics.MODEL_CALLS,
                      metrics.MODEL_SECONDS, metrics.MODEL_TOKENS, metrics.MODEL_COST,
                      metrics.FAILOVERS, metrics.BACKUP_ANSWERS, metrics.BREAKER_CHANGES,
                      metrics.CACHE_EVENTS, metrics.BUDGET_REFUSALS, metrics.JOBS]:
        family = collector.describe()[0]
        name = family.name
        if family.type == "counter":
            name = name + "_total"
        defined[name] = tuple(collector._labelnames)
    defined[metrics.QUEUE_DEPTH_NAME] = ()
    assert defined == metrics.METRIC_LABELS
    # Every FinSight metric the registry knows is in the list (a new one cannot be
    # forgotten), and every histogram is named as one.
    for family in REGISTRY.collect():
        if not family.name.startswith("finsight_"):
            continue
        name = family.name
        if family.type == "counter":
            name = name + "_total"
        assert name in metrics.METRIC_LABELS
        if family.type == "histogram":
            assert family.name in metrics.HISTOGRAMS
