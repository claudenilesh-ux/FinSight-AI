# Counts each visitor's requests in Redis (spec 14a, R2, R8 and R9).
#
# One key per group, visitor and minute, such as "rate-limit:ai:203.0.113.7:29751234".
# Every request adds 1 to its key; above the limit the request is refused. The next minute
# has a new key, so it starts at 0. Redis is shared, so all API processes count together.
#
# When Redis fails, nothing is counted and every request passes: the limit protects the
# app, so it must never be the reason the app stops.

import logging
import threading
import time

import redis

from ai.cache import cache_client
from jobs.settings import SettingsError
from rate_limits.settings import read_limit

logger = logging.getLogger("rate_limits")

WINDOW_SECONDS = 60
# Longer than the minute itself, so a key never disappears while it still counts.
KEY_SECONDS = 120
# After a failure Redis is not asked again for this long. Otherwise every request would
# wait for a Redis that hangs.
PAUSE_SECONDS = 10

# Until when (time.monotonic) this process does not ask Redis.
paused_until = 0.0
# Requests run in several threads. With the lock, only the first failure starts the pause.
pause_lock = threading.Lock()


# Its own function, so a test can set the clock.
def current_time() -> float:
    return time.time()


# Adds one request and says how many this visitor has sent in this minute.
def add_request(group: str, visitor: str, minute: int) -> int:
    key = f"rate-limit:{group}:{visitor}:{minute}"
    # Both commands in one transaction, so a key never stays without an expiry.
    pipeline = cache_client().pipeline(transaction=True)
    pipeline.incr(key)
    pipeline.expire(key, KEY_SECONDS)
    answers = pipeline.execute()
    return answers[0]


def pause_after(error: Exception) -> None:
    global paused_until
    with pause_lock:
        # Another request that waited for the same Redis has already noted it.
        if time.monotonic() < paused_until:
            return
        paused_until = time.monotonic() + PAUSE_SECONDS
    # Only the type: a message could hold the Redis address and its password.
    logger.warning(
        "rate limit: redis unavailable (%s), no limits for %s s", type(error).__name__, PAUSE_SECONDS
    )


# Counts one request. Gives None when it may go on, or the seconds to wait when the
# visitor has sent too many.
def seconds_to_wait(group: str, visitor: str) -> int | None:
    limit = read_limit(group)
    if limit is None:
        return None
    if time.monotonic() < paused_until:
        return None
    now = int(current_time())
    try:
        count = add_request(group, visitor, now // WINDOW_SECONDS)
    except (redis.RedisError, OSError, SettingsError) as error:
        pause_after(error)
        return None
    if count <= limit:
        return None
    return WINDOW_SECONDS - now % WINDOW_SECONDS
