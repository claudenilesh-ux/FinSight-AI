"""The limits of one agent run (spec 07, R5 and R6). Pure Python: no database, no model."""

import pytest

from agents.safeguards import (
    AGENT_TOKEN_BUDGET,
    MOST_STEPS,
    NO_PROGRESS_LIMIT,
    STEP_BUDGET_START,
    RunLimits,
    repeated_call_result,
)


def new_limits() -> RunLimits:
    return RunLimits(started_seconds=0.0, timeout_seconds=300)


def test_the_constants_are_the_spec_values():
    assert STEP_BUDGET_START == 6
    assert MOST_STEPS == 16
    assert NO_PROGRESS_LIMIT == 3
    assert AGENT_TOKEN_BUDGET == 60000


def test_the_api_shows_the_same_limits():
    from validations.agent import MOST_STEPS_SHOWN, TOKEN_BUDGET_SHOWN

    assert MOST_STEPS_SHOWN == MOST_STEPS
    assert TOKEN_BUDGET_SHOWN == AGENT_TOKEN_BUDGET


# ---------- Progress (R5 d) ----------


@pytest.mark.parametrize(
    "keys",
    [
        ["get_ratios"],
        ["get_figures"],
        ["chunk:a", "chunk:b"],
        ["page:doc:1"],
        ["section:overview"],
    ],
)
def test_each_kind_of_key_is_progress_the_first_time_only(keys):
    limits = new_limits()
    assert limits.is_progress(keys) is True
    assert limits.is_progress(keys) is False


def test_no_keys_is_no_progress():
    # A tool error, a refused draft, a repeated call or finish.
    assert new_limits().is_progress([]) is False


def test_a_search_with_one_new_chunk_is_progress():
    limits = new_limits()
    limits.is_progress(["chunk:a", "chunk:b"])
    assert limits.is_progress(["chunk:a", "chunk:c"]) is True
    assert limits.is_progress(["chunk:a", "chunk:b", "chunk:c"]) is False


def test_a_page_first_seen_in_search_results_is_progress_when_fetched():
    limits = new_limits()
    # The search found a chunk of page 3; get_page of page 3 is still new.
    limits.is_progress(["chunk:x"])
    assert limits.is_progress(["page:doc:3"]) is True
    assert limits.is_progress(["page:doc:3"]) is False


def test_the_budget_grows_by_one_with_each_step_with_progress():
    limits = new_limits()
    limits.record_step(True)
    assert limits.step_budget == 7
    limits.record_step(False)
    assert limits.step_budget == 7
    assert limits.steps_used == 2


def test_the_budget_goes_from_6_to_16_and_never_17():
    limits = new_limits()
    budgets = [limits.step_budget]
    for number in range(20):
        limits.record_step(True)
        budgets.append(limits.step_budget)
    assert budgets[0] == 6
    assert budgets[10] == 16
    assert max(budgets) == 16


# A fake run: steps until budget_stop says stop; progress(n) for step n.
def steps_until_stop(progress) -> tuple[int, str]:
    limits = new_limits()
    while True:
        stop = limits.budget_stop(0.0, 0)
        if stop is not None:
            return limits.steps_used, stop
        limits.record_step(progress(limits.steps_used + 1))


def every(number: int) -> bool:
    return True


def odd(number: int) -> bool:
    return number % 2 == 1


def even(number: int) -> bool:
    return number % 2 == 0


def test_every_step_with_progress_stops_at_16_steps():
    assert steps_until_stop(every) == (16, "step_budget")


def test_progress_on_steps_1_3_5_stops_at_12_steps():
    assert steps_until_stop(odd) == (12, "step_budget")


def test_progress_on_steps_2_4_6_stops_at_11_steps():
    assert steps_until_stop(even) == (11, "step_budget")


def test_three_steps_without_progress_stop():
    limits = new_limits()
    limits.record_step(True)
    limits.record_step(False)
    limits.record_step(False)
    assert limits.progress_stop() is None
    limits.record_step(False)
    assert limits.progress_stop() == "no_progress"


def test_progress_resets_the_count():
    limits = new_limits()
    limits.record_step(False)
    limits.record_step(False)
    limits.record_step(True)
    limits.record_step(False)
    limits.record_step(False)
    assert limits.progress_stop() is None


# ---------- Time and tokens (R5 a and c) ----------


def test_time_at_299_9_seconds_continues_and_at_300_stops():
    limits = RunLimits(started_seconds=1000.0, timeout_seconds=300)
    assert limits.budget_stop(1299.9, 0) is None
    assert limits.budget_stop(1300.0, 0) == "timeout"


def test_tokens_at_59999_continue_and_at_60000_stop():
    limits = new_limits()
    assert limits.budget_stop(0.0, 59999) is None
    assert limits.budget_stop(0.0, 60000) == "token_budget"


def test_the_tokens_left_for_a_step():
    # An instance method: it uses the run's own token budget (spec 08a, R7).
    assert new_limits().tokens_left(10000) == 50000


# ---------- The review's limits (spec 08a, R7) ----------


def analyst_limits() -> RunLimits:
    return RunLimits(
        started_seconds=0.0,
        timeout_seconds=120,
        step_budget_start=3,
        most_steps=6,
        token_budget=12000,
    )


def test_the_defaults_are_spec_07s_limits():
    limits = new_limits()
    assert limits.step_budget == 6
    assert limits.most_steps == 16
    assert limits.token_budget == 60000


def test_the_review_budget_goes_from_3_to_6_and_never_7():
    limits = analyst_limits()
    budgets = [limits.step_budget]
    for number in range(10):
        limits.record_step(True)
        budgets.append(limits.step_budget)
    assert budgets[0] == 3
    assert budgets[3] == 6
    assert max(budgets) == 6


def test_the_review_token_budget_stops_at_its_own_number():
    limits = analyst_limits()
    assert limits.budget_stop(0.0, 11999) is None
    assert limits.budget_stop(0.0, 12000) == "token_budget"
    assert limits.tokens_left(2000) == 10000


def test_every_review_step_with_progress_stops_at_6_steps():
    limits = analyst_limits()
    while limits.budget_stop(0.0, 0) is None:
        limits.record_step(True)
    assert limits.steps_used == 6
    assert limits.budget_stop(0.0, 0) == "step_budget"


def test_the_review_agents_limits_are_the_spec_values():
    from agents.review_agents import (
        AGENT_LIMITS,
        ANALYSTS,
        CRITIC_ROUNDS,
        REVIEW_MOST_STEPS,
        REVIEW_TOKEN_BUDGET,
    )

    for agent in ANALYSTS:
        limits = AGENT_LIMITS[agent]
        assert (limits.step_budget_start, limits.most_steps) == (3, 6)
        assert (limits.token_budget, limits.seconds) == (12000, 120)
    risk = AGENT_LIMITS["risk_analyst"]
    assert (risk.step_budget_start, risk.most_steps, risk.token_budget, risk.seconds) == (
        4,
        8,
        15000,
        120,
    )
    writer = AGENT_LIMITS["writer"]
    assert (writer.most_steps, writer.token_budget, writer.seconds) == (1, 18000, 120)
    assert AGENT_LIMITS["critic"].token_budget == 0

    tokens = 0
    steps = 0
    for agent in ANALYSTS + ["risk_analyst"]:
        tokens = tokens + AGENT_LIMITS[agent].token_budget
        steps = steps + AGENT_LIMITS[agent].most_steps
    tokens = tokens + AGENT_LIMITS["writer"].token_budget
    steps = steps + CRITIC_ROUNDS * AGENT_LIMITS["writer"].most_steps
    steps = steps + CRITIC_ROUNDS * AGENT_LIMITS["critic"].most_steps
    assert tokens == REVIEW_TOKEN_BUDGET == 69000
    assert steps == REVIEW_MOST_STEPS == 32


def used_up_steps() -> RunLimits:
    limits = new_limits()
    for number in range(STEP_BUDGET_START):
        limits.record_step(False)
    return limits


def test_time_is_checked_before_steps_and_tokens():
    assert used_up_steps().budget_stop(300.0, 60000) == "timeout"


def test_steps_are_checked_before_tokens():
    assert used_up_steps().budget_stop(0.0, 60000) == "step_budget"


# ---------- Repeated calls (R6) ----------


def test_key_order_is_ignored():
    first = RunLimits.call_key("get_page", {"document_id": "a", "page": 1})
    second = RunLimits.call_key("get_page", {"page": 1, "document_id": "a"})
    assert first == second


def test_another_page_or_query_is_another_call():
    assert RunLimits.call_key("get_page", {"page": 1}) != RunLimits.call_key(
        "get_page", {"page": 2}
    )
    assert RunLimits.call_key("search_documents", {"query": "a"}) != RunLimits.call_key(
        "search_documents", {"query": "b"}
    )
    assert RunLimits.call_key("get_ratios", {}) != RunLimits.call_key("get_figures", {})


def test_second_call_is_a_repeat_naming_the_first_step_and_third_stops():
    limits = new_limits()
    key = RunLimits.call_key("get_ratios", {})
    assert limits.seen_count(key) == 0
    limits.record_call(key, 1)
    assert limits.seen_count(key) == 1
    assert limits.first_step(key) == 1
    assert repeated_call_result(1) == {
        "error": "repeated_call",
        "message": "You already made this call in step 1. Use its result or do something else.",
    }
    limits.record_call(key, 2)
    assert limits.seen_count(key) == 2


def test_a_repeat_after_other_calls_still_counts():
    limits = new_limits()
    key = RunLimits.call_key("get_ratios", {})
    limits.record_call(key, 1)
    limits.record_call(RunLimits.call_key("get_figures", {}), 2)
    limits.record_call(RunLimits.call_key("search_documents", {"query": "x"}), 3)
    assert limits.seen_count(key) == 1
    assert limits.first_step(key) == 1
