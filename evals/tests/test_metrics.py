# Tests of evals/metrics.py (spec 09a, R1 and R2).
#
# R1: one test per rule of share(), count(), score() and record().
# R2: a suite records its scores before its asserts, and a score whose row did not run
# ("NOT RUN", None) is not recorded at all, so the gate reports it missing.

import dataclasses
import math

import pytest

import agent
import metrics
import multi_agent


@pytest.fixture(autouse=True)
def empty_list():
    # Every test starts and ends with no recorded metric.
    metrics.clear()
    yield
    metrics.clear()


# ---------- share ----------


def test_share_value_and_detail():
    metric = metrics.share("ask", "citation_accuracy", 13, 17, pass_mark=0.7059)
    assert metric.suite == "ask"
    assert metric.metric == "citation_accuracy"
    assert metric.value == 0.7647
    assert metric.detail == "13 of 17"
    assert metric.pass_mark == 0.7059
    assert metric.higher_is_better is True


def test_share_is_rounded_to_4_decimals():
    metric = metrics.share("ask", "faithfulness", 2, 3)
    assert metric.value == 0.6667


def test_share_without_pass_mark():
    metric = metrics.share("ask", "key_fact_hits", 5, 17)
    assert metric.value == 0.2941
    assert metric.pass_mark is None


def test_share_of_nothing_is_zero():
    # An empty score proves nothing: 0.0, never 1.0.
    metric = metrics.share("ask", "faithfulness", 0, 0, pass_mark=1.0)
    assert metric.value == 0.0
    assert metric.detail == "0 of 0"


def test_share_part_greater_than_whole_is_refused():
    with pytest.raises(ValueError):
        metrics.share("ask", "faithfulness", 18, 17)


def test_share_negative_part_is_refused():
    with pytest.raises(ValueError):
        metrics.share("ask", "faithfulness", -1, 17)


def test_share_negative_whole_is_refused():
    with pytest.raises(ValueError):
        metrics.share("ask", "faithfulness", 0, -1)


# ---------- count ----------


def test_count_is_lower_is_better_by_default():
    metric = metrics.count("ask", "leaked_citations", 0, pass_mark=0)
    assert metric.value == 0.0
    assert metric.pass_mark == 0
    assert metric.higher_is_better is False


def test_count_can_be_higher_is_better():
    metric = metrics.count("multi_agent", "analysts_overlap", 1, pass_mark=1, higher_is_better=True)
    assert metric.value == 1.0
    assert metric.higher_is_better is True


def test_count_negative_is_refused():
    with pytest.raises(ValueError):
        metrics.count("ask", "leaked_citations", -1)


# ---------- score ----------


def test_score_keeps_its_detail_and_is_higher_is_better():
    metric = metrics.score("retrieval", "hybrid_mrr_at_5", 0.78123, "0.781", pass_mark=0.65)
    assert metric.value == 0.7812
    assert metric.detail == "0.781"
    assert metric.pass_mark == 0.65
    assert metric.higher_is_better is True


def test_score_nan_is_refused():
    with pytest.raises(ValueError):
        metrics.score("retrieval", "hybrid_mrr_at_5", math.nan, "nan")


def test_score_infinity_is_refused():
    with pytest.raises(ValueError):
        metrics.score("retrieval", "hybrid_mrr_at_5", math.inf, "inf")


def test_score_minus_infinity_is_refused():
    with pytest.raises(ValueError):
        metrics.score("retrieval", "hybrid_mrr_at_5", -math.inf, "-inf")


# ---------- ids ----------


@pytest.mark.parametrize("suite", ["", "Ask", "multi-agent", "ask suite", "ask/x", "ask\n"])
def test_bad_suite_id_is_refused(suite):
    with pytest.raises(ValueError):
        metrics.share(suite, "faithfulness", 1, 1)


@pytest.mark.parametrize("name", ["", "Faithfulness", "key-fact-hits", "key fact", "a.b", "x\n"])
def test_bad_metric_id_is_refused(name):
    with pytest.raises(ValueError):
        metrics.count("ask", name, 0)


def test_metric_cannot_be_changed():
    metric = metrics.count("ask", "leaked_citations", 0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        metric.value = 5.0


# ---------- record, recorded, clear ----------


def test_record_keeps_the_order():
    first = metrics.share("ask", "faithfulness", 17, 17, pass_mark=1.0)
    second = metrics.count("ask", "leaked_citations", 0, pass_mark=0)
    metrics.record(first)
    metrics.record(second)
    assert metrics.recorded() == [first, second]


def test_record_same_metric_twice_is_refused():
    metrics.record(metrics.share("ask", "faithfulness", 17, 17))
    with pytest.raises(ValueError):
        metrics.record(metrics.share("ask", "faithfulness", 16, 17))


def test_same_metric_name_in_two_suites_is_allowed():
    metrics.record(metrics.count("agent", "leaked_citations", 0))
    metrics.record(metrics.count("multi_agent", "leaked_citations", 0))
    assert len(metrics.recorded()) == 2


def test_clear_empties_the_list():
    metrics.record(metrics.count("ask", "leaked_citations", 0))
    metrics.clear()
    assert metrics.recorded() == []
    # After clear() the same metric can be recorded again (a new run).
    metrics.record(metrics.count("ask", "leaked_citations", 0))
    assert len(metrics.recorded()) == 1


# ---------- R2: suites record before their asserts; NOT RUN is not recorded ----------


def recorded_ids() -> list[str]:
    ids = []
    for metric in metrics.recorded():
        ids.append(f"{metric.suite}/{metric.metric}")
    return ids


def one_of_one(*arguments):
    return (1, 1)


def test_agent_scores_recorded_and_not_run_score_absent(monkeypatch):
    # The four shares are worked out; leaked citations never ran (None): its row failed.
    monkeypatch.setattr(agent, "numbers_score", one_of_one)
    monkeypatch.setattr(agent, "cited_score", one_of_one)
    monkeypatch.setattr(agent, "limits_score", one_of_one)
    monkeypatch.setattr(agent, "stop_reason_score", one_of_one)
    state = agent.AgentState("mock")
    state.leaked_citations = None

    # The row still fails on its NOT RUN assert...
    with pytest.raises(AssertionError):
        agent.scores(None, state)

    # ...but its scores were recorded first, and the NOT RUN one is absent.
    ids = recorded_ids()
    assert "agent/numbers_match_engine" in ids
    assert "agent/claims_cited" in ids
    assert "agent/runs_within_limits" in ids
    assert "agent/stop_reasons" in ids
    assert "agent/leaked_citations" not in ids
    for metric in metrics.recorded():
        assert metric.value == 1.0
        assert metric.detail == "1 of 1"
        assert metric.pass_mark == 1.0
        assert metric.higher_is_better is True


def test_agent_scores_recorded_when_everything_ran(monkeypatch):
    monkeypatch.setattr(agent, "numbers_score", one_of_one)
    monkeypatch.setattr(agent, "cited_score", one_of_one)
    monkeypatch.setattr(agent, "limits_score", one_of_one)
    monkeypatch.setattr(agent, "stop_reason_score", one_of_one)
    state = agent.AgentState("mock")
    state.leaked_citations = 0

    agent.scores(None, state)

    leaked = None
    for metric in metrics.recorded():
        if metric.suite == "agent" and metric.metric == "leaked_citations":
            leaked = metric
    assert leaked is not None
    assert leaked.value == 0.0
    assert leaked.pass_mark == 0
    assert leaked.higher_is_better is False


def test_multi_agent_not_run_score_absent(monkeypatch):
    monkeypatch.setattr(multi_agent, "numbers_score", one_of_one)
    monkeypatch.setattr(multi_agent, "cited_score", one_of_one)
    monkeypatch.setattr(multi_agent, "limits_score", one_of_one)
    monkeypatch.setattr(multi_agent, "stop_reason_score", one_of_one)
    state = multi_agent.MultiAgentState("mock")
    state.leaked_citations = 0
    state.analysts_overlap = True
    # The planted-number row failed first, so its score never ran.
    state.planted_number_caught = None

    with pytest.raises(AssertionError):
        multi_agent.scores(None, state)

    ids = recorded_ids()
    assert "multi_agent/numbers_match_engine" in ids
    assert "multi_agent/leaked_citations" in ids
    assert "multi_agent/analysts_overlap" in ids
    assert "multi_agent/planted_number_caught" not in ids
    for metric in metrics.recorded():
        if metric.metric == "analysts_overlap":
            # A count of True: 1, higher is better, pass mark 1.
            assert metric.value == 1.0
            assert metric.pass_mark == 1
            assert metric.higher_is_better is True
