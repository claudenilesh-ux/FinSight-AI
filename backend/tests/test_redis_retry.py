# The worker waits for Redis instead of stopping (jobs/redis_retry.py). No real Redis here;
# the jobs evals (evals/job_stories.py) test it with a real worker.

import asyncio
import copy
import logging

import pytest
import redis

import worker
from jobs import redis_retry
from jobs.redis_retry import WaitForRedis, worker_redis_settings


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(redis_retry, "SECONDS_BETWEEN_TRIES", 0)


# A command that fails with the given errors, one per call, and then answers "PONG".
class FakeCommand:
    def __init__(self, errors: list[Exception]) -> None:
        self.errors = errors
        self.calls = 0
        self.clean_ups = 0

    async def do(self) -> str:
        self.calls = self.calls + 1
        if self.errors:
            raise self.errors.pop(0)
        return "PONG"

    async def fail(self, error: Exception) -> None:
        self.clean_ups = self.clean_ups + 1


@pytest.mark.parametrize(
    "error",
    [redis.ConnectionError("down"), redis.TimeoutError("slow"), ConnectionRefusedError("down"), TimeoutError("slow")],
)
def test_a_failed_command_is_tried_until_redis_is_back(error):
    command = FakeCommand([error] * 20)
    assert asyncio.run(WaitForRedis().call_with_retry(command.do, command.fail)) == "PONG"
    assert command.calls == 21
    assert command.clean_ups == 20


@pytest.mark.parametrize("error", [redis.AuthenticationError("wrong password"), redis.ResponseError("bad command")])
def test_an_error_that_waiting_cannot_fix_is_raised_at_once(error):
    command = FakeCommand([error])
    with pytest.raises(type(error)):
        asyncio.run(WaitForRedis().call_with_retry(command.do, command.fail))
    assert command.calls == 1


def test_a_long_outage_writes_two_log_lines_without_the_address(monkeypatch, caplog):
    # A logger of its own: other tests change the handlers of the shared "jobs" logger.
    monkeypatch.setattr(redis_retry, "logger", logging.getLogger("test_redis_retry"))
    caplog.set_level(logging.INFO)
    command = FakeCommand([redis.ConnectionError("Error connecting to secret-host:6379")] * 5)
    asyncio.run(WaitForRedis().call_with_retry(command.do, command.fail))
    assert caplog.messages == [
        "Redis is not reachable (ConnectionError). The worker waits for it.",
        "Redis is back. The worker carries on.",
    ]


# Every connection gets a "copy", so a copy must see that the worker is stopping.
def test_no_waiting_once_the_main_task_has_ended():
    waiting = WaitForRedis()
    copied = copy.deepcopy(waiting)
    command = FakeCommand([redis.ConnectionError("down")])

    async def run() -> None:
        main_task = asyncio.create_task(asyncio.sleep(60))
        waiting.stop_waiting_after(main_task)
        assert copied.stopping is False
        main_task.cancel()
        await asyncio.gather(main_task, return_exceptions=True)
        await copied.call_with_retry(command.do, command.fail)

    with pytest.raises(redis.ConnectionError):
        asyncio.run(run())
    assert command.calls == 1


def test_the_worker_uses_it_and_keeps_the_address():
    assert worker.WorkerSettings.redis_settings.retry is worker.WAIT_FOR_REDIS
    settings = worker_redis_settings("rediss://:pw@example.com:6380/3", WaitForRedis())
    assert (settings.host, settings.port, settings.database) == ("example.com", 6380, 3)
    assert (settings.password, settings.ssl) == ("pw", True)
