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
from datetime import datetime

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
        # True only while the worker runs (see start). Before that and after it, a failed
        # command is an error at once, so "arq --check" and Ctrl+C never wait for Redis.
        self.waiting = False
        # True while Redis is away, so the log gets one line and not one per second.
        self.away = False
        # The worker's sweeps (arq's cron jobs).
        self.cron_jobs = []

    # redis-py copies the Retry object for every connection. All connections must
    # see the same "waiting" and "away", so the copy is the object itself.
    def __deepcopy__(self, memo: dict) -> "WaitForRedis":
        return self

    # Start waiting for Redis. The worker calls this once, when it starts.
    #   main_task  arq's main task: it ends when the worker must stop (Ctrl+C or SIGTERM).
    #              From then on nothing waits, because arq's own clean-up needs Redis too.
    def start(self, connection_pool, main_task: asyncio.Task, cron_jobs: list) -> None:
        self.waiting = True
        self.cron_jobs = cron_jobs
        main_task.add_done_callback(self.stop)
        self.wait_for_connections_of(connection_pool)

    def stop(self, main_task: asyncio.Task) -> None:
        self.waiting = False

    # redis-py asks its Retry object only about the network connection and the commands,
    # not about the greeting in between (password, database number). A Redis that is just
    # starting can accept a connection and drop it during the greeting. So getting a
    # connection from the pool, greeting included, waits as a whole too.
    def wait_for_connections_of(self, connection_pool) -> None:
        get_connection = connection_pool.get_connection

        async def get_connection_and_wait(*args, **options):
            async def do():
                return await get_connection(*args, **options)

            connection = await self.call_with_retry(do, no_clean_up)
            # Only now is it sure that Redis answers.
            self.note_back()
            return connection

        connection_pool.get_connection = get_connection_and_wait

    #   do    runs the command
    #   fail  redis-py's own clean-up after a failed try
    async def call_with_retry(self, do, fail):
        while True:
            try:
                return await do()
            except redis.AuthenticationError:
                # A wrong password. Waiting would not help.
                raise
            except REDIS_AWAY_ERRORS as error:
                await self.clean_up(fail, error)
                if not self.waiting:
                    raise
                self.note_away(error)
                await asyncio.sleep(SECONDS_BETWEEN_TRIES)

    # Closing a broken connection can fail too, for example when it takes too long.
    # That must not end the waiting.
    async def clean_up(self, fail, error: Exception) -> None:
        try:
            await fail(error)
        except REDIS_AWAY_ERRORS:
            if not self.waiting:
                raise

    def note_away(self, error: Exception) -> None:
        if not self.away:
            self.away = True
            # Only the kind of error: the message can hold the address.
            logger.warning("Redis is not reachable (%s). The worker waits for it.", type(error).__name__)

    def note_back(self) -> None:
        if self.away:
            self.away = False
            logger.warning("Redis is back. The worker carries on.")
            self.run_missed_sweeps_once()

    # arq would run every sweep again for each minute that Redis was away: thousands
    # after a night. One run now is enough, because a sweep looks at everything.
    def run_missed_sweeps_once(self) -> None:
        for cron_job in self.cron_jobs:
            if cron_job.next_run is None:
                continue
            now = datetime.now(tz=cron_job.next_run.tzinfo)
            if cron_job.next_run < now:
                cron_job.next_run = now


# Getting a connection cleans up after itself, so there is nothing to do here.
async def no_clean_up(error: Exception) -> None:
    pass


# The worker's Redis settings: the address from REDIS_URL, and wait when it is away.
def worker_redis_settings(redis_url: str, wait_for_redis: WaitForRedis) -> RedisSettings:
    settings = RedisSettings.from_dsn(redis_url)
    settings.retry = wait_for_redis
    settings.retry_on_error = list(REDIS_AWAY_ERRORS)
    return settings
