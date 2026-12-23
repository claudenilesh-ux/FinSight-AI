# What the worker does when Redis goes away: wait, and carry on when it is back.
#
# Without this, arq stops the whole worker at the first failed Redis command.
# redis-py asks a "Retry" object what to do after a failed command. Ours tries the same
# command again every second, for as long as it takes. The job that is running goes on
# meanwhile, because its results go to PostgreSQL.
#
# Only the worker uses this. The API gives up on Redis quickly (jobs/queue.py),
# so an upload still answers at once.

import asyncio
import logging

import redis
from arq.connections import RedisSettings
from redis.asyncio.retry import Retry
from redis.backoff import ConstantBackoff

logger = logging.getLogger("jobs")

SECONDS_BETWEEN_TRIES = 1
# Every error that can mean "Redis is not reachable now". OSError covers a refused
# connection, and also Python's own TimeoutError.
REDIS_AWAY_ERRORS = (redis.ConnectionError, redis.TimeoutError, OSError)


class WaitForRedis(Retry):
    """Tries a failed Redis command again every second until Redis answers or the worker stops."""

    def __init__(self) -> None:
        # -1 means "no limit" to redis-py.
        super().__init__(ConstantBackoff(SECONDS_BETWEEN_TRIES), -1, REDIS_AWAY_ERRORS)
        # True once the worker is stopping: then a failed command must not wait.
        self.stopping = False
        # True while Redis is away, so the log gets one line and not one per second.
        self.away = False

    # redis-py copies the Retry object for every connection. All connections must
    # see the same "stopping" and "away", so the copy is the object itself.
    def __deepcopy__(self, memo: dict) -> "WaitForRedis":
        return self

    #   do    runs the command
    #   fail  redis-py's own clean-up after a failed try
    async def call_with_retry(self, do, fail):
        while True:
            try:
                result = await do()
            except redis.AuthenticationError:
                # A wrong password. Waiting would not help.
                raise
            except REDIS_AWAY_ERRORS as error:
                await fail(error)
                if self.stopping:
                    raise
                self.note_away(error)
                await asyncio.sleep(SECONDS_BETWEEN_TRIES)
            else:
                self.note_back()
                return result

    def note_away(self, error: Exception) -> None:
        if not self.away:
            self.away = True
            # Only the kind of error: the message can hold the address.
            logger.warning("Redis is not reachable (%s). The worker waits for it.", type(error).__name__)

    def note_back(self) -> None:
        if self.away:
            self.away = False
            logger.warning("Redis is back. The worker carries on.")

    # Watch arq's main task: it ends when the worker is asked to stop (Ctrl+C or SIGTERM).
    # Without this, a worker could not be stopped while Redis is away, because arq's own
    # clean-up would wait for Redis too.
    def stop_waiting_after(self, main_task: asyncio.Task) -> None:
        self.stopping = False
        main_task.add_done_callback(self.worker_is_stopping)

    def worker_is_stopping(self, main_task: asyncio.Task) -> None:
        self.stopping = True


# The worker's Redis settings: the address from REDIS_URL, and wait when it is away.
def worker_redis_settings(redis_url: str, wait_for_redis: WaitForRedis) -> RedisSettings:
    settings = RedisSettings.from_dsn(redis_url)
    settings.retry = wait_for_redis
    settings.retry_on_error = list(REDIS_AWAY_ERRORS)
    return settings
