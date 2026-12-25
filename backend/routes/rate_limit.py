# The API's rate limit (spec 14a): every request is counted before anything else is done
# with it, and a visitor who sends too many gets 429 ("too many requests").
#
# It is a middleware, not a dependency of the routes: FastAPI reads the whole body, for
# example a 10 MB file, before it runs a route's dependencies.

import re

from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from rate_limits.counter import seconds_to_wait
from rate_limits.settings import AI, GENERAL, UPLOADS
from rate_limits.visitor import find_visitor

TOO_MANY_REQUESTS = "Too many requests. Please try again in a minute."

# Where the group of a refused request is noted, for the metrics (routes/metrics.py).
REFUSED_GROUP_KEY = "finsight_rate_limited_group"

# The addresses with their own limit, all of them POST. [^/]+ is one part of an address.
UPLOAD_PATH = re.compile(r"/cases/[^/]+/documents")
AI_PATHS = (
    re.compile(r"/cases/[^/]+/ask"),
    re.compile(r"/cases/[^/]+/ratios/[^/]+/explanation"),
    re.compile(r"/cases/[^/]+/agent-runs"),
    re.compile(r"/cases/[^/]+/review-runs"),
)


def group_of(method: str, path: str) -> str:
    if method != "POST":
        return GENERAL
    if UPLOAD_PATH.fullmatch(path) is not None:
        return UPLOADS
    for ai_path in AI_PATHS:
        if ai_path.fullmatch(path) is not None:
            return AI
    return GENERAL


# Finding the visitor can ask the name service, and counting asks Redis. Both wait for an
# answer, so this runs in a thread and other requests go on meanwhile.
def check_request(group: str, peer: str | None, forwarded_lines: list[str]) -> int | None:
    visitor = find_visitor(peer, forwarded_lines)
    return seconds_to_wait(group, visitor)


async def limit_requests(request: Request, call_next):
    """The API's middleware that refuses a visitor's requests above the limit."""
    # The path the routes see. request.url is built with the Host header, which a visitor
    # can fill with anything.
    group = group_of(request.method, request.scope["path"])
    peer = None
    if request.client is not None:
        peer = request.client.host
    forwarded_lines = request.headers.getlist("x-forwarded-for")
    wait = await run_in_threadpool(check_request, group, peer, forwarded_lines)
    if wait is None:
        return await call_next(request)
    request.scope[REFUSED_GROUP_KEY] = group
    return JSONResponse(
        {"detail": TOO_MANY_REQUESTS},
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        headers={"Retry-After": str(wait)},
    )
