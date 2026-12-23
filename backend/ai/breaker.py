# A circuit breaker for one model (spec 11a).
#
# Like the fuse in a house: after a few failures in a row it "opens" and stops sending
# calls to a model that is down, so nobody waits 30 seconds per call for it. After a
# cool-down it lets exactly one call through (the "trial"). If the trial works, it
# "closes" again and every call goes to the model; if not, it opens for another cool-down.
#
#   closed     every call may go to the model
#   open       no call may go to the model until the cool-down has passed
#   half_open  exactly one call (the trial) may go; the others wait for its result
#
# One breaker per model, kept for the whole process in a small registry, so a new
# FailoverProvider for each request still knows what earlier requests learned.
# Each process (the API, each worker) has its own registry.

import logging
import threading
import time
from dataclasses import dataclass

from observability import metrics

logger = logging.getLogger("ai.providers")

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"

# Failures in a row that open the breaker. One full timeout opens it at once.
FAILURES_TO_OPEN = 3


# What allow() gives a caller that may call the model. The caller hands it back with
# the result, so the breaker knows which period the call started in and whether it was
# the trial (PR 22 review). A call that started before the last state change reports
# a result that is out of date, and it is ignored.
@dataclass(frozen=True)
class Ticket:
    generation: int
    trial: bool


class CircuitBreaker:
    # label names the model in log lines, such as "ollama/llama3.2:3b@http://127.0.0.1:11434".
    # clock gives the time in seconds; tests and the eval give a fake one.
    def __init__(self, label: str, cooldown_seconds: float, clock=time.monotonic):
        self.label = label
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self.lock = threading.Lock()
        self._state = CLOSED
        self.failures = 0
        self.opened_at = 0.0
        # True while the one trial call of the half-open state is running.
        self.trial_running = False
        # Goes up by one at every state change, so an old call's result can be told apart.
        self.generation = 0

    @property
    def state(self) -> str:
        with self.lock:
            return self._state

    # Says whether a call may go to the model now: a Ticket when it may, None when not.
    # In the half-open state, the first caller gets the trial's ticket; every other
    # caller gets None until the trial has reported.
    def allow(self) -> Ticket | None:
        with self.lock:
            if self._state == CLOSED:
                return Ticket(self.generation, trial=False)
            if self._state == OPEN:
                waited = self.clock() - self.opened_at
                if waited < self.cooldown_seconds:
                    return None
                self.change_state(HALF_OPEN)
            # Half-open: only one trial at a time.
            if self.trial_running:
                return None
            self.trial_running = True
            return Ticket(self.generation, trial=True)

    # True when the result of this ticket's call still counts: the call started in the
    # current state period (a result from before the last change is out of date).
    def counts(self, ticket: Ticket) -> bool:
        return ticket.generation == self.generation

    def record_success(self, ticket: Ticket) -> None:
        with self.lock:
            if not self.counts(ticket):
                return
            if self._state == CLOSED:
                self.failures = 0
                return
            if self._state == HALF_OPEN and ticket.trial:
                self.trial_running = False
                self.change_state(CLOSED)

    # timeout is True only for a timeout that had the full LLM_TIMEOUT_SECONDS;
    # such a timeout opens the breaker at once (spec 11a, R4).
    def record_failure(self, ticket: Ticket, timeout: bool) -> None:
        with self.lock:
            if not self.counts(ticket):
                return
            if self._state == HALF_OPEN and ticket.trial:
                # The trial failed: open again for another cool-down.
                self.failures = self.failures + 1
                self.trial_running = False
                self.open_now()
                return
            if self._state != CLOSED:
                return
            self.failures = self.failures + 1
            if timeout or self.failures >= FAILURES_TO_OPEN:
                self.open_now()

    # Only called while self.lock is held.
    def open_now(self) -> None:
        self.opened_at = self.clock()
        self.change_state(OPEN)

    # Only called while self.lock is held. One WARNING line per change (R10).
    def change_state(self, new_state: str) -> None:
        logger.warning(
            "circuit breaker: model=%s from=%s to=%s failures=%d",
            self.label,
            self._state,
            new_state,
            self.failures,
        )
        metrics.count_breaker_change(self.label, new_state)
        self._state = new_state
        self.generation = self.generation + 1
        if new_state == CLOSED:
            self.failures = 0


# ---------- The registry: one breaker per model, for the whole process ----------

registry_lock = threading.Lock()
breakers: dict[str, CircuitBreaker] = {}
breaker_clock = time.monotonic


# The breaker of this model. The cool-down is set when the breaker is first made.
def breaker_for(label: str, cooldown_seconds: float) -> CircuitBreaker:
    with registry_lock:
        breaker = breakers.get(label)
        if breaker is None:
            breaker = CircuitBreaker(label, cooldown_seconds, breaker_clock)
            breakers[label] = breaker
        return breaker


# For tests: forget every breaker.
def reset_breakers() -> None:
    with registry_lock:
        breakers.clear()


# For tests and the eval: forget every breaker, and give the new ones this clock.
def set_breaker_clock(clock) -> None:
    global breaker_clock
    with registry_lock:
        breakers.clear()
        breaker_clock = clock
