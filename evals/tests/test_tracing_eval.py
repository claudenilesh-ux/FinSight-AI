# The tracing suite's off row (spec 11d, T7) must fail when switching off does not work:
# here a stop_tracing that keeps the provider.

import os
import sys
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parents[1]
if str(EVALS) not in sys.path:
    sys.path.append(str(EVALS))

import tracing_eval  # noqa: E402
from observability import tracing  # noqa: E402


@pytest.fixture
def state(monkeypatch):
    redis_url = os.environ.get("EVAL_REDIS_URL", "redis://127.0.0.1:6379/1")
    made = tracing_eval.TracingState(redis_url)
    yield made
    made.restore()


def test_the_off_row_passes_when_tracing_switches_off(state):
    tracing_eval.off(None, state)
    assert state.spans_when_off == 0


def test_the_off_row_fails_when_the_provider_is_kept(state, monkeypatch):
    def keeps_the_provider():
        return None

    real_stop = tracing.stop_tracing
    monkeypatch.setattr(tracing, "stop_tracing", keeps_the_provider)
    with pytest.raises(AssertionError):
        tracing_eval.off(None, state)
    assert state.spans_when_off > 0
    # Back to the real one before the fixture's restore() switches tracing off.
    monkeypatch.setattr(tracing, "stop_tracing", real_stop)
