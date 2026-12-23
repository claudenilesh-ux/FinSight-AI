"""The circuit breaker (spec 11a, R4 to R6). No database, no network."""

import logging
import threading

from ai.breaker import (
    CLOSED,
    HALF_OPEN,
    OPEN,
    CircuitBreaker,
    breaker_for,
    reset_breakers,
    set_breaker_clock,
)


class FakeClock:
    def __init__(self):
        self.time = 100.0

    def now(self) -> float:
        return self.time


def make_breaker(clock: FakeClock) -> CircuitBreaker:
    return CircuitBreaker("fake/model", 30.0, clock.now)


def test_a_new_breaker_is_closed_and_allows_calls():
    breaker = make_breaker(FakeClock())
    assert breaker.state == CLOSED
    assert breaker.allow()
    assert breaker.allow()


def test_three_failures_in_a_row_open_it():
    breaker = make_breaker(FakeClock())
    breaker.record_failure(timeout=False)
    breaker.record_failure(timeout=False)
    assert breaker.state == CLOSED
    breaker.record_failure(timeout=False)
    assert breaker.state == OPEN
    assert not breaker.allow()


def test_a_success_resets_the_count():
    breaker = make_breaker(FakeClock())
    breaker.record_failure(timeout=False)
    breaker.record_failure(timeout=False)
    breaker.record_success()
    breaker.record_failure(timeout=False)
    breaker.record_failure(timeout=False)
    assert breaker.state == CLOSED


def test_one_full_timeout_opens_it_at_once():
    breaker = make_breaker(FakeClock())
    breaker.record_failure(timeout=True)
    assert breaker.state == OPEN


def test_it_stays_open_until_the_cool_down_has_passed():
    clock = FakeClock()
    breaker = make_breaker(clock)
    breaker.record_failure(timeout=True)
    clock.time = clock.time + 29.9
    assert not breaker.allow()
    assert breaker.state == OPEN
    clock.time = clock.time + 0.1
    assert breaker.allow()
    assert breaker.state == HALF_OPEN


def test_half_open_allows_exactly_one_trial():
    clock = FakeClock()
    breaker = make_breaker(clock)
    breaker.record_failure(timeout=True)
    clock.time = clock.time + 30
    assert breaker.allow()
    assert not breaker.allow()
    assert not breaker.allow()


def test_a_successful_trial_closes_it():
    clock = FakeClock()
    breaker = make_breaker(clock)
    breaker.record_failure(timeout=True)
    clock.time = clock.time + 30
    assert breaker.allow()
    breaker.record_success()
    assert breaker.state == CLOSED
    assert breaker.allow()
    # The count starts again from 0: two failures do not open it.
    breaker.record_failure(timeout=False)
    breaker.record_failure(timeout=False)
    assert breaker.state == CLOSED


def test_a_failed_trial_opens_it_again_for_a_new_cool_down():
    clock = FakeClock()
    breaker = make_breaker(clock)
    breaker.record_failure(timeout=True)
    clock.time = clock.time + 30
    assert breaker.allow()
    breaker.record_failure(timeout=False)
    assert breaker.state == OPEN
    clock.time = clock.time + 29
    assert not breaker.allow()
    clock.time = clock.time + 1
    assert breaker.allow()


def test_each_change_writes_one_warning_line(caplog):
    caplog.set_level(logging.WARNING, logger="ai.providers")
    clock = FakeClock()
    breaker = make_breaker(clock)
    breaker.record_failure(timeout=True)
    clock.time = clock.time + 30
    breaker.allow()
    breaker.record_success()
    lines = [record.getMessage() for record in caplog.records]
    assert lines == [
        "circuit breaker: model=fake/model from=closed to=open failures=1",
        "circuit breaker: model=fake/model from=open to=half_open failures=1",
        "circuit breaker: model=fake/model from=half_open to=closed failures=0",
    ]


def test_twenty_threads_on_a_half_open_breaker_get_one_trial():
    clock = FakeClock()
    breaker = make_breaker(clock)
    breaker.record_failure(timeout=True)
    clock.time = clock.time + 30
    barrier = threading.Barrier(20)
    answers = []
    answers_lock = threading.Lock()

    def ask():
        barrier.wait()
        allowed = breaker.allow()
        with answers_lock:
            answers.append(allowed)

    threads = [threading.Thread(target=ask) for number in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(answers) == 20
    assert answers.count(True) == 1


def test_the_registry_gives_one_breaker_per_model():
    first = breaker_for("ollama/a@http://x", 30)
    again = breaker_for("ollama/a@http://x", 30)
    other = breaker_for("ollama/b@http://x", 30)
    assert first is again
    assert first is not other


def test_reset_breakers_forgets_them():
    first = breaker_for("ollama/a@http://x", 30)
    reset_breakers()
    assert breaker_for("ollama/a@http://x", 30) is not first


def test_set_breaker_clock_empties_the_registry_and_sets_the_clock():
    first = breaker_for("ollama/a@http://x", 30)
    clock = FakeClock()
    set_breaker_clock(clock.now)
    try:
        breaker = breaker_for("ollama/a@http://x", 30)
        assert breaker is not first
        breaker.record_failure(timeout=True)
        clock.time = clock.time + 30
        assert breaker.allow()
    finally:
        import time

        set_breaker_clock(time.monotonic)
