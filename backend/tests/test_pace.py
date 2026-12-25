"""The Gemini pace shared by all processes (spec 15a, R2), with the tests' real Redis."""

import logging

import pytest

import ai.pace
import ai.providers
from ai.cache import cache_client
from ai.pace import PACE_KEY, SharedPaceUnavailable, take_shared_turn


@pytest.fixture(autouse=True)
def empty_pace():
    cache_client().delete(PACE_KEY)
    yield
    cache_client().delete(PACE_KEY)


# Redis uses its own clock, so a wait is a little shorter than the whole gap.
def about(expected: float):
    return pytest.approx(expected, abs=0.5)


def test_turns_are_one_gap_apart():
    assert take_shared_turn(10, 60) == 0
    assert take_shared_turn(10, 60) == about(10)
    assert take_shared_turn(10, 60) == about(20)


def test_a_turn_that_does_not_fit_is_not_taken():
    take_shared_turn(10, 60)
    for _ in range(3):
        assert take_shared_turn(10, 5) is None
    # The refused callers did not push the queue further out.
    assert take_shared_turn(10, 60) == about(10)


def test_no_time_left_is_refused():
    assert take_shared_turn(10, 0) is None


def test_the_key_outlives_the_next_free_turn():
    take_shared_turn(10, 60)
    take_shared_turn(10, 60)
    # The next free turn is 20 s away; the key lives one second longer.
    milliseconds = cache_client().pttl(PACE_KEY)
    assert 20_000 < milliseconds <= 21_000


def test_a_refused_turn_is_the_busy_answer():
    take_shared_turn(10, 60)
    with pytest.raises(ai.providers.NoPaceTurn):
        ai.providers.take_turn(10, 5)


def test_without_redis_the_process_keeps_its_own_pace(monkeypatch, caplog):
    monkeypatch.setenv("REDIS_URL", "redis://:secret@127.0.0.1:1/0")
    monkeypatch.setitem(ai.providers.PACE, "next_request_at", 0.0)
    with caplog.at_level(logging.WARNING, logger="ai.pace"):
        with pytest.raises(SharedPaceUnavailable):
            take_shared_turn(10, 60)
    assert "gemini pace: redis unavailable (ConnectionError)" in caplog.text
    assert "secret" not in caplog.text
    assert ai.providers.take_turn(10, 60) == 0
    assert ai.providers.take_turn(10, 60) == about(10)
