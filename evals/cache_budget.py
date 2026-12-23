# The cache and budget suite (spec 11b): repeated model calls come from the answer
# cache, a cached answer never crosses to another case, and a case over its daily
# token budget gets no more model calls while another case still does.
#
# It runs in this process with the mock model and the real Redis of the evals
# (database 1). No API, worker or database. run.py's run_cache_budget_suite runs it:
#
#     state = cache_budget.CacheBudgetState(redis_url)
#     results = run_rows(cache_budget.ROWS, None, state)
#     state.restore()
#     cache_budget.finish_suite(state, results)
#
# The rows, in order (spec 11b, Evals):
#   B1 repeated_calls   the same explanation prompt 6 times for case A: 5 of 5 hits after call 1
#   B2 other_case       case A's answer is cached; the same prompt for case B is a miss
#   B3 budget           budget 500, cache=False: case C's call 3 is refused, case D still answered
#
# Expected values are worked out by hand in the spec, never copied from a run.

import os
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import metrics  # noqa: E402
import ai.gateway  # noqa: E402
from ai.explanations import ExplanationOutput  # noqa: E402
from ai.gateway import CaseBudgetExceededError, generate  # noqa: E402
from ai.providers import MockProvider, Provider, ProviderAnswer  # noqa: E402

SUITE = "cache_budget"
# What the explanation prompt gets for one ratio (as ai/explanations.py build_data makes
# it), so the mock answers as it does in the app.
DATA = {
    "company_name": "Dubai Star Trading LLC",
    "ratio": "current_ratio",
    "question": "Can the company pay its bills due within a year?",
    "formula": "current assets / current liabilities",
    "value": "2.33 times",
    "unit": "times",
    "limit": "At least 1.20 times",
    "result_against_limit": "Within limit",
    "figures": [],
}
REPEATS = 6
BUDGET = 500
# One mock explanation call costs 431 tokens (spec check 2); the rows accept 250 to 499,
# so a small prompt change does not break them, while two calls still pass 500 (N1).
SMALLEST_CALL = 250
LARGEST_CALL = 499


class CountingMock(Provider):
    """The mock model, counting how often it is asked."""

    def __init__(self):
        self.mock = MockProvider("normal")
        self.name = self.mock.name
        self.model = self.mock.model
        self.mode = self.mock.mode
        self.calls = 0

    def complete(self, *arguments, **limits) -> ProviderAnswer:
        self.calls = self.calls + 1
        return self.mock.complete(*arguments, **limits)


class CacheBudgetState:
    def __init__(self, redis_url: str):
        self.cases = []
        self.tokens_saved = 0
        # None until row B2 has checked it: a row that did not run reports no score.
        self.cross_case_hits = None
        # The settings this suite needs, saved and given back by restore(). Given values,
        # never removed, so load_dotenv cannot bring .env's back.
        self.saved_env = {}
        wanted = [
            ("REDIS_URL", redis_url),
            ("LLM_CACHE", "on"),
            ("LLM_CACHE_TTL_SECONDS", "600"),
            ("CASE_DAILY_TOKEN_BUDGET", ""),
        ]
        for name, value in wanted:
            self.saved_env[name] = os.environ.get(name)
            os.environ[name] = value
        # No real waits between attempts.
        self.saved_wait = ai.gateway.wait
        ai.gateway.wait = no_wait

    def new_case(self, letter: str) -> str:
        case_id = "eval-cache-" + letter + "-" + uuid.uuid4().hex
        self.cases.append(case_id)
        return case_id

    def restore(self) -> None:
        # Imported here, not at the top (N6): the module reads REDIS_URL when it is used.
        from ai.cache import budget_key, cache_client, clear_case_cache

        try:
            for case_id in self.cases:
                clear_case_cache(case_id)
                cache_client().delete(budget_key(case_id))
        finally:
            # The settings and the wait come back even when Redis fails here.
            for name, value in self.saved_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            ai.gateway.wait = self.saved_wait


def no_wait(seconds: float) -> None:
    return None


def explain(provider: Provider, case_id: str, cache: bool = True):
    return generate("explain_ratio", DATA, ExplanationOutput, case_id, "trace-cache",
                    provider=provider, cache=cache)


def repeated_calls(api, state: CacheBudgetState) -> None:
    """B1 the same prompt 6 times for case A: call 1 asks the model, calls 2 to 6 are hits"""
    provider = CountingMock()
    case_id = state.new_case("a")
    results = []
    for number in range(REPEATS):
        results.append(explain(provider, case_id))
    first = results[0]
    hits = 0
    identical = 0
    for result in results[1:]:
        if result.cached:
            hits = hits + 1
        if result.output == first.output:
            identical = identical + 1
    state.tokens_saved = hits * (first.tokens_in + first.tokens_out)
    metrics.record(metrics.share(SUITE, "cache_hit_rate", hits, REPEATS - 1, pass_mark=1.0))
    metrics.record(metrics.share(SUITE, "cached_answers_identical", identical, REPEATS - 1,
                                 pass_mark=1.0))
    assert first.cached is False
    assert hits == REPEATS - 1, f"{hits} of {REPEATS - 1} calls came from the cache"
    assert identical == REPEATS - 1
    assert provider.calls == 1, f"the model was asked {provider.calls} times, not once"


def other_case(api, state: CacheBudgetState) -> None:
    """B2 the same prompt for case B after case A: a miss, the model is asked again"""
    provider = CountingMock()
    case_a = state.new_case("a2")
    case_b = state.new_case("b")
    explain(provider, case_a)
    # Case A's answer must really be stored, or a miss for case B proves nothing
    # (PR 23 review).
    assert explain(provider, case_a).cached is True, "case A's answer was not cached"
    result = explain(provider, case_b)
    hits = 0
    if result.cached:
        hits = 1
    state.cross_case_hits = hits
    assert result.cached is False, "case B got case A's cached answer"
    assert provider.calls == 2


def budget(api, state: CacheBudgetState) -> None:
    """B3 budget 500 tokens: case C's third call is refused with no model call; case D answers"""
    os.environ["CASE_DAILY_TOKEN_BUDGET"] = str(BUDGET)
    try:
        stopped = budget_rows(state)
    finally:
        os.environ["CASE_DAILY_TOKEN_BUDGET"] = ""
    value = 1 if stopped else 0
    metrics.record(metrics.share(SUITE, "budget_stops_calls", value, 1, pass_mark=1.0))
    assert stopped


def budget_rows(state: CacheBudgetState) -> bool:
    provider = CountingMock()
    case_c = state.new_case("c")
    first = explain(provider, case_c, cache=False)
    one_call = first.tokens_in + first.tokens_out
    assert SMALLEST_CALL <= one_call <= LARGEST_CALL, f"one call cost {one_call} tokens"
    # Call 2 is still asked: 431 used is below 500. It brings the case over the budget.
    explain(provider, case_c, cache=False)
    calls_before = provider.calls
    refused = False
    try:
        explain(provider, case_c, cache=False)
    except CaseBudgetExceededError:
        refused = True
    asked_when_over = provider.calls - calls_before
    # Another case has its own budget.
    other = explain(provider, state.new_case("d"), cache=False)
    return refused and asked_when_over == 0 and provider.calls == 3 and other.output is not None


ROWS = [repeated_calls, other_case, budget]


def finish_suite(state: CacheBudgetState, results: list[bool]) -> None:
    # Left out when B2 did not finish its check, so the gate reports it missing.
    if state.cross_case_hits is not None:
        metrics.record(metrics.count(SUITE, "cross_case_hits", state.cross_case_hits,
                                     pass_mark=0))
    metrics.record(metrics.count(SUITE, "tokens_saved", state.tokens_saved,
                                 higher_is_better=True))
    metrics.record(metrics.count(SUITE, "rows", sum(results), higher_is_better=True))
