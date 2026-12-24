# Spec 06b, R2: every rerank call goes through gateway.rerank_scores(), with a time limit,
# a check of the scores and one log line that never holds a text. No database needed.

import concurrent.futures
import logging
import math
import re
import time
from pathlib import Path

import pytest

import ai.gateway
from ai.gateway import (
    MOST_RERANK_PASSAGE_CHARACTERS,
    ModelOutputError,
    ModelUnavailableError,
    RerankResult,
    rerank_scores,
)
from ai.providers import LexicalReranker, Reranker

QUESTION = "Which bank provides the secret facility?"
PASSAGES = ["The facility from Gulf Crescent Bank.", "Inventory counted at year end."]
SECRET = "secret-text-in-an-error"


# A fake reranker that gives the scores it was built with, or raises, or sleeps.
class FakeReranker(Reranker):
    name = "fake"
    model = "fake-model-v1"

    def __init__(self, scores=None, error: Exception | None = None, sleep: float = 0):
        self.given_scores = scores
        self.error = error
        self.sleep = sleep
        self.calls = []

    def scores(self, question: str, passages: list[str]) -> list:
        self.calls.append((question, list(passages)))
        if self.sleep > 0:
            time.sleep(self.sleep)
        if self.error is not None:
            raise self.error
        return self.given_scores


# A test that leaves a call running past its limit waits for it here, so the next
# test does not find an earlier call still running.
@pytest.fixture(autouse=True)
def no_overdue_calls_left():
    yield
    running = list(ai.gateway.OVERDUE_RERANK_CALLS)
    concurrent.futures.wait(running, timeout=10)
    assert not ai.gateway.overdue_call_running()


def rerank_lines(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("rerank call:"):
            lines.append(message)
    return lines


def call(provider: Reranker, passages=None) -> RerankResult:
    if passages is None:
        passages = PASSAGES
    return rerank_scores(QUESTION, passages, case_id="case-1", trace_id="trace-1", provider=provider)


def test_good_scores_are_returned_and_logged(caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    provider = FakeReranker(scores=[0.25, -3])
    result = call(provider)
    assert result.scores == [0.25, -3]
    assert result.model == "fake-model-v1"
    assert result.latency_ms >= 0
    lines = rerank_lines(caplog)
    assert len(lines) == 1
    pattern = (
        r"rerank call: provider=fake model=fake-model-v1 inputs=2 tokens_in=0 "
        r"latency_ms=\d+ cost=0 case_id=case-1 trace_id=trace-1 result=ok detail="
    )
    assert re.fullmatch(pattern, lines[0]), lines[0]
    assert "bank" not in lines[0].lower()


def test_lexical_reranker_through_the_gateway():
    result = call(LexicalReranker())
    # bank, provides, secret, facility: bank and facility are in the first passage.
    assert result.scores == [0.5, 0.0]
    assert result.model == "lexical-words-v1"


def test_no_passages_make_no_call(caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    provider = FakeReranker(scores=[])
    result = call(provider, passages=[])
    assert result.scores == []
    assert provider.calls == []
    assert rerank_lines(caplog) == []


def test_each_passage_is_cut_to_2000_characters():
    assert MOST_RERANK_PASSAGE_CHARACTERS == 2000
    provider = FakeReranker(scores=[1.0, 2.0])
    call(provider, passages=["a" * 2500, "short"])
    sent = provider.calls[0][1]
    assert sent == ["a" * 2000, "short"]


def test_more_passages_than_rerank_candidates_are_refused(monkeypatch):
    monkeypatch.setenv("RERANK_CANDIDATES", "3")
    provider = FakeReranker(scores=[1, 2, 3, 4])
    with pytest.raises(ValueError):
        call(provider, passages=["a", "b", "c", "d"])
    assert provider.calls == []
    # Three are allowed.
    provider = FakeReranker(scores=[1, 2, 3])
    assert call(provider, passages=["a", "b", "c"]).scores == [1, 2, 3]


@pytest.mark.parametrize(
    "scores, detail",
    [
        ([1.0], "1 scores for 2 passages"),
        ([1.0, 2.0, 3.0], "3 scores for 2 passages"),
        ([1.0, math.nan], "a score is not a finite number"),
        ([math.inf, 1.0], "a score is not a finite number"),
        ([-math.inf, 1.0], "a score is not a finite number"),
        ([True, 1.0], "a score is not a finite number"),
        ([1.0, "2.0"], "a score is not a finite number"),
        ([1.0, None], "a score is not a finite number"),
        ([10**400, 1.0], "a score is not a finite number"),
        ((1.0, 2.0), "the scores are not a list"),
        (None, "the scores are not a list"),
    ],
)
def test_unusable_scores_are_refused_and_logged(caplog, scores, detail):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelOutputError) as caught:
        call(FakeReranker(scores=scores))
    assert caught.value.problem == "invalid_output"
    lines = rerank_lines(caplog)
    assert len(lines) == 1
    assert "result=invalid_output" in lines[0]
    assert lines[0].endswith(f"detail={detail}")


def test_a_plain_error_with_text_is_unavailable_and_its_text_is_never_logged(caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    provider = FakeReranker(error=RuntimeError(f"{SECRET}: {QUESTION} {PASSAGES[0]}"))
    with pytest.raises(ModelUnavailableError) as caught:
        call(provider)
    assert SECRET not in str(caught.value)
    lines = rerank_lines(caplog)
    assert len(lines) == 1
    assert "result=failed detail=RuntimeError" in lines[0]
    for record in caplog.records:
        message = record.getMessage()
        assert SECRET not in message
        assert "Gulf Crescent" not in message
        assert "secret facility" not in message


def test_one_attempt_only():
    provider = FakeReranker(error=KeyError("x"))
    with pytest.raises(ModelUnavailableError):
        call(provider)
    assert len(provider.calls) == 1


def test_a_slow_reranker_times_out_within_the_limit(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    monkeypatch.setenv("RERANK_TIMEOUT_SECONDS", "0.5")
    provider = FakeReranker(scores=[1.0, 2.0], sleep=2.0)
    started = time.monotonic()
    with pytest.raises(ModelUnavailableError):
        call(provider)
    took = time.monotonic() - started
    # The limit plus one second (spec 06b, R2).
    assert took < 0.5 + 1, f"the call took {took:.2f} s"
    lines = rerank_lines(caplog)
    assert len(lines) == 1
    assert "result=timeout detail=no_answer_within_0.5s" in lines[0]


# A call that runs past its limit keeps its thread; until it ends, new calls fail at
# once (and are logged) instead of waiting the whole limit behind it.
def test_a_call_still_running_after_its_limit_makes_new_calls_fail_at_once(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    monkeypatch.setenv("RERANK_TIMEOUT_SECONDS", "0.3")
    with pytest.raises(ModelUnavailableError):
        call(FakeReranker(scores=[1.0, 2.0], sleep=1.5))
    assert ai.gateway.overdue_call_running()
    quick = FakeReranker(scores=[1.0, 2.0])
    started = time.monotonic()
    with pytest.raises(ModelUnavailableError):
        call(quick)
    assert time.monotonic() - started < 0.2
    assert quick.calls == []
    lines = rerank_lines(caplog)
    assert "result=failed detail=earlier_call_still_running" in lines[-1]
    # Once the slow thread ends, calls work again.
    concurrent.futures.wait(list(ai.gateway.OVERDUE_RERANK_CALLS), timeout=5)
    assert not ai.gateway.overdue_call_running()
    assert call(quick).scores == [1.0, 2.0]


def test_the_pool_has_two_threads_and_is_shared():
    assert ai.gateway.RERANK_POOL._max_workers == 2
    source = (Path(ai.gateway.__file__)).read_text()
    # Never a `with` block: it would wait for a slow thread and undo the time limit.
    assert "with RERANK_POOL" not in source
    assert "with concurrent.futures" not in source


def test_no_reranker_chosen_is_a_programming_error():
    # conftest.py sets RERANKER=none.
    with pytest.raises(ValueError):
        rerank_scores(QUESTION, PASSAGES, case_id="c", trace_id="t")


def test_the_settings_choose_the_reranker(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    monkeypatch.setenv("RERANKER", "lexical")
    result = rerank_scores(QUESTION, PASSAGES, case_id="c", trace_id="t")
    assert result.model == "lexical-words-v1"
    assert "provider=lexical model=lexical-words-v1" in rerank_lines(caplog)[0]


# Only ai/providers.py imports fastembed (CLAUDE.md: one gateway for every model).
def test_only_providers_imports_fastembed():
    backend = Path(__file__).parents[1]
    importers = []
    for path in backend.rglob("*.py"):
        if ".venv" in path.parts or "tests" in path.parts:
            continue
        for line in path.read_text().splitlines():
            words = line.strip().split()
            if len(words) < 2:
                continue
            if words[0] in ("import", "from") and words[1].startswith("fastembed"):
                importers.append(str(path.relative_to(backend)))
    assert sorted(set(importers)) == ["ai/providers.py"]
