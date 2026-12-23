# The worker waits for Redis instead of stopping (jobs/redis_retry.py). No real Redis here;
# the jobs evals (evals/job_stories.py) test it with a real worker.

import asyncio
import copy
import logging
from datetime import datetime, timedelta, timezone

import pytest
import redis
from arq import cron

import worker
from jobs import redis_retry
from jobs.documents import SharedPool, sweep_documents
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


# A connection pool whose get_connection is the command above.
class FakePool:
    def __init__(self, command: FakeCommand) -> None:
        self.get_connection = command.do


# Start waiting, the way worker.startup does, and get one connection from the pool.
async def get_connection(waiting: WaitForRedis, command: FakeCommand, cron_jobs: list) -> str:
    pool = FakePool(command)
    waiting.start(pool, asyncio.current_task(), cron_jobs)
    return await pool.get_connection()


@pytest.mark.parametrize(
    "error",
    [redis.ConnectionError("down"), redis.TimeoutError("slow"), ConnectionRefusedError("down"), TimeoutError("slow")],
)
def test_a_failed_command_is_tried_until_redis_is_back(error):
    command = FakeCommand([error] * 20)
    waiting = WaitForRedis()
    waiting.waiting = True
    assert asyncio.run(waiting.call_with_retry(command.do, command.fail)) == "PONG"
    assert command.calls == 21
    assert command.clean_ups == 20


def test_a_failed_clean_up_does_not_end_the_waiting():
    async def fail(error: Exception) -> None:
        raise redis.TimeoutError("Timed out closing connection")

    command = FakeCommand([redis.ConnectionError("down")] * 3)
    waiting = WaitForRedis()
    waiting.waiting = True
    assert asyncio.run(waiting.call_with_retry(command.do, fail)) == "PONG"
    assert command.calls == 4


# While Redis is away, only a worker that was asked to stop ends its reading processes.
# After an error, arq lets the running reads finish first.
@pytest.mark.parametrize("asked_to_stop", [True, False])
def test_the_reading_processes_are_stopped_only_when_asked(monkeypatch, asked_to_stop):
    stopped = []
    monkeypatch.setattr(worker, "stop_pool", stopped.append)
    monkeypatch.setattr(worker.WAIT_FOR_REDIS, "away", True)

    async def fail() -> None:
        raise redis.AuthenticationError("wrong password")

    async def run() -> asyncio.Task:
        main_task = asyncio.create_task(fail())
        if asked_to_stop:
            main_task.cancel()
        await asyncio.gather(main_task, return_exceptions=True)
        return main_task

    worker.stop_pool_without_redis({"shared_pool": SharedPool("the pool")}, asyncio.run(run()))
    if asked_to_stop:
        assert stopped == ["the pool"]
    else:
        assert stopped == []


@pytest.mark.parametrize("error", [redis.AuthenticationError("wrong password"), redis.ResponseError("bad command")])
def test_an_error_that_waiting_cannot_fix_is_raised_at_once(error):
    command = FakeCommand([error])
    with pytest.raises(type(error)):
        asyncio.run(get_connection(WaitForRedis(), command, []))
    assert command.calls == 1


# "arq --check" and the first connection use the same settings, but must not wait.
def test_nothing_waits_before_the_worker_has_started():
    command = FakeCommand([redis.ConnectionError("down")])
    with pytest.raises(redis.ConnectionError):
        asyncio.run(WaitForRedis().call_with_retry(command.do, command.fail))
    assert command.calls == 1


def test_a_long_outage_writes_two_log_lines_without_the_address(monkeypatch, caplog):
    # A logger of its own: other tests change the handlers of the shared "jobs" logger.
    monkeypatch.setattr(redis_retry, "logger", logging.getLogger("test_redis_retry"))
    caplog.set_level(logging.INFO)
    command = FakeCommand([redis.ConnectionError("Error connecting to secret-host:6379")] * 5)
    asyncio.run(get_connection(WaitForRedis(), command, []))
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
        waiting.start(FakePool(command), main_task, [])
        assert copied.waiting is True
        main_task.cancel()
        await asyncio.gather(main_task, return_exceptions=True)
        await copied.call_with_retry(command.do, command.fail)

    with pytest.raises(redis.ConnectionError):
        asyncio.run(run())
    assert command.calls == 1


# Redis was away for 8 hours: each sweep runs once now, not once for every missed minute.
def test_missed_sweeps_run_only_once():
    now = datetime.now(tz=timezone.utc)
    missed = cron(sweep_documents, second=0)
    missed.next_run = now - timedelta(hours=8)
    later = cron(sweep_documents, second=0)
    later.next_run = now + timedelta(seconds=30)
    never_planned = cron(sweep_documents, second=0)

    command = FakeCommand([redis.ConnectionError("down")])
    asyncio.run(get_connection(WaitForRedis(), command, [missed, later, never_planned]))
    assert missed.next_run >= now
    assert missed.next_run < now + timedelta(seconds=10)
    assert later.next_run == now + timedelta(seconds=30)
    assert never_planned.next_run is None


def test_the_worker_uses_it_and_keeps_the_address():
    assert worker.WorkerSettings.redis_settings.retry is worker.WAIT_FOR_REDIS
    settings = worker_redis_settings("rediss://:pw@example.com:6380/3", WaitForRedis())
    assert (settings.host, settings.port, settings.database) == ("example.com", 6380, 3)
    assert (settings.password, settings.ssl) == ("pw", True)
