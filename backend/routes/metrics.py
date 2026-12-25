# The metrics page that Prometheus reads (spec 11c), and the counting of every request.
#
# GET /metrics answers with all counters of this API process in Prometheus's text
# format. It is not in the API documentation (/docs): it is for Prometheus, not people.

import logging
import time

import redis
from fastapi import APIRouter, Depends, Request, Response
from redis.connection import parse_url
from starlette.routing import Match

from jobs.settings import SettingsError, read_redis_url
from observability import metrics, tracing
from routes.common import reject_body
from routes.rate_limit import REFUSED_GROUP_KEY

logger = logging.getLogger(__name__)

router = APIRouter()

METRICS_PATH = "/metrics"
# How long the queue depth may take to read, in seconds, on each scrape.
QUEUE_READ_SECONDS = 0.5
# arq keeps waiting jobs, and deferred retries, in this sorted set.
QUEUE_KEY = "arq:queue"
# The route word of a request that matched no route (for example a wrong address).
UNMATCHED = "unmatched"


@router.get(METRICS_PATH, include_in_schema=False, dependencies=[Depends(reject_body)])
def get_metrics() -> Response:
    body, content_type = metrics.metrics_page()
    return Response(content=body, headers={"content-type": content_type})


# ---------- Counting every request ----------


# The route template of the request, such as "/cases/{case_id}/ask", never the path:
# the path holds ids, and each id would make a new time series.
def route_template(request: Request) -> str:
    # Refused by the rate limit before a route was chosen (spec 14a, R12).
    refused_group = request.scope.get(REFUSED_GROUP_KEY)
    if refused_group is not None:
        return "rate_limited_" + refused_group
    route = request.scope.get("route")
    if route is None:
        # FastAPI's own pages (/docs, /openapi.json) do not set scope["route"]: look
        # them up among the app's routes (verifier finding).
        route = find_route(request)
    if route is None:
        return UNMATCHED
    path = getattr(route, "path", None)
    if path is None:
        return UNMATCHED
    return path


def find_route(request: Request):
    for route in request.app.router.routes:
        match, child_scope = route.matches(request.scope)
        if match == Match.FULL:
            return route
    return None


async def count_requests(request: Request, call_next):
    """The API's middleware: counts every request except those to /metrics itself, and
    gives each one an HTTP span (spec 11d) named with its route template, never its path
    or query (a search question is in the query)."""
    if request.url.path == METRICS_PATH:
        return await call_next(request)
    method = metrics.method_label(request.method)
    span_attributes = {"http.request.method": method}
    with tracing.span("HTTP " + method, span_attributes) as http_span:
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # An error nobody handled: the client gets a 500.
            seconds = time.perf_counter() - started
            route = route_template(request)
            metrics.count_request(request.method, route, 500, seconds)
            end_http_span(http_span, method, route, 500)
            raise
        except BaseException:
            # The client went away (CancelledError): no status code, only ERROR.
            end_http_span(http_span, method, route_template(request), None)
            raise
        seconds = time.perf_counter() - started
        route = route_template(request)
        metrics.count_request(request.method, route, response.status_code, seconds)
        end_http_span(http_span, method, route, response.status_code)
        return response


def end_http_span(http_span, method: str, route: str, status_code: int | None) -> None:
    http_span.rename("HTTP " + method + " " + route)
    attributes = {"http.route": route}
    if status_code is not None:
        attributes["http.response.status_code"] = status_code
    http_span.set_attributes(attributes)


# ---------- The queue depth, read on each scrape ----------

# True while Redis has failed and the warning was already written; set back to False
# once Redis answers again, so an outage gives one line, not one every 5 seconds.
redis_failing = False


# Its own function, so a test can see the options it gets. The options go to a pool,
# not to redis.Redis: a rediss:// address adds "connection_class" (TLS), which only the
# pool takes (PR 25 review; as jobs/queue.py health_check_client).
def new_redis_client(options: dict) -> redis.Redis:
    connection_pool = redis.ConnectionPool(**options)
    return redis.Redis(connection_pool=connection_pool)


def read_queue_depth() -> int | None:
    """The number of jobs waiting in the queue, or None when Redis does not answer."""
    global redis_failing
    try:
        # A new, unpooled client for each scrape. The timeouts are set after parsing the
        # address, so options in the address cannot make them longer.
        options = parse_url(read_redis_url())
        options["socket_timeout"] = QUEUE_READ_SECONDS
        options["socket_connect_timeout"] = QUEUE_READ_SECONDS
        client = new_redis_client(options)
        try:
            depth = client.zcard(QUEUE_KEY)
        finally:
            # The pool is this scrape's own: close its connection too.
            client.close()
            client.connection_pool.disconnect()
    except (OSError, redis.RedisError, SettingsError, TypeError, ValueError) as error:
        if not redis_failing:
            logger.warning("queue depth: redis unavailable (%s)", type(error).__name__)
        redis_failing = True
        return None
    redis_failing = False
    return int(depth)
