# The pace of our Gemini requests, shared by all processes through Redis (spec 15a, R2).
#
# Google counts the requests of one key per minute. The API runs as several processes and
# the worker is one more, so they must take turns together. Redis keeps the time of the
# next free turn, and a small script inside Redis hands the turns out one by one.

import logging

import redis

from ai.cache import cache_client

logger = logging.getLogger("ai.pace")

PACE_KEY = "gemini-pace"

# Redis runs a script without letting any other command in between, so two processes can
# never get the same turn. It uses Redis's own clock, in milliseconds.
#   ARGV[1]  the gap between two turns        ARGV[2]  the longest wait the caller accepts
# It gives the wait for the turn, or -1 when the wait is too long (no turn is taken).
# The key lives one second longer than the next free turn, so the pace never resets early.
TAKE_TURN = """
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local gap = tonumber(ARGV[1])
local start = math.max(now, tonumber(redis.call('GET', KEYS[1]) or '0'))
local wait = start - now
if wait >= tonumber(ARGV[2]) then
    return -1
end
local next_free = start + gap
redis.call('SET', KEYS[1], string.format('%d', next_free), 'PX', next_free - now + 1000)
return wait
"""


class SharedPaceUnavailable(Exception):
    """Redis did not answer, so this process must use its own pace."""


# Takes the next free turn of all processes. Gives the seconds to wait for it, or None
# when that is not under `longest_wait` seconds.
def take_shared_turn(gap: float, longest_wait: float) -> float | None:
    gap_ms = round(gap * 1000)
    longest_ms = round(longest_wait * 1000)
    try:
        wait_ms = cache_client().eval(TAKE_TURN, 1, PACE_KEY, gap_ms, longest_ms)
    except redis.RedisError as error:
        # Only the type: a message could hold the Redis address and its password.
        logger.warning("gemini pace: redis unavailable (%s)", type(error).__name__)
        raise SharedPaceUnavailable from None
    if wait_ms < 0:
        return None
    return wait_ms / 1000
