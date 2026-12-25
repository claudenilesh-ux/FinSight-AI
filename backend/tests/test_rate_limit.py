# The API's rate limits (spec 14a). These tests use the real Redis of the tests; every
# test sets the clock to a minute of its own, so no count is left over from another one.

import itertools
import logging
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai.cache import cache_client
from database.connection import engine
from database.tables import AuditEventRow, DocumentRow
from main import app
from observability import metrics
from rate_limits import counter, visitor
from rate_limits.settings import (
    AI,
    GENERAL,
    UPLOADS,
    RateLimitSettingsError,
    check_rate_limit_settings,
    read_limit,
    read_trusted_proxies,
)
from rate_limits.visitor import find_visitor
from routes.rate_limit import TOO_MANY_REQUESTS, group_of
from test_documents import SAMPLE, new_case

CASE = "/cases/" + str(uuid4())
# Each test takes the next minute, starting now, so its keys are new.
minutes = itertools.count(int(time.time()) // 60 + 1000)


class Clock:
    def __init__(self):
        self.now = next(minutes) * 60


@pytest.fixture
def clock(monkeypatch):
    the_clock = Clock()
    monkeypatch.setattr(counter, "current_time", lambda: the_clock.now)
    monkeypatch.setattr(counter, "paused_until", 0.0)
    yield the_clock
    for key in cache_client().scan_iter(match="rate-limit:*"):
        cache_client().delete(key)


@pytest.fixture(autouse=True)
def no_known_proxies(monkeypatch):
    monkeypatch.setattr(visitor, "known_addresses", {})
    monkeypatch.setattr(visitor, "looked_up_at", {})


def client_from(address: str) -> TestClient:
    return TestClient(app, client=(address, 50000))


def codes(client: TestClient, times: int, headers=None) -> list[int]:
    found = []
    for number in range(times):
        found.append(client.post(CASE + "/agent-runs", headers=headers).status_code)
    return found


# ---------- Groups (R1) ----------


@pytest.mark.parametrize(
    ("method", "path", "group"),
    [
        ("POST", CASE + "/documents", UPLOADS),
        ("POST", CASE + "/ask", AI),
        ("POST", CASE + "/ratios/current_ratio/explanation", AI),
        ("POST", CASE + "/agent-runs", AI),
        ("POST", CASE + "/review-runs", AI),
        ("GET", CASE + "/documents", GENERAL),
        ("GET", CASE + "/agent-runs", GENERAL),
        ("GET", CASE + "/search", GENERAL),
        ("POST", "/cases", GENERAL),
        ("GET", "/health", GENERAL),
        ("GET", "/metrics", GENERAL),
        ("POST", "/unknown", GENERAL),
        ("POST", CASE + "/ask/", GENERAL),
    ],
)
def test_the_group_of_each_address(method, path, group):
    assert group_of(method, path) == group


# A new POST route fails this test until somebody decides its group.
def test_every_post_route_has_an_expected_group():
    found = {}
    for path, methods in app.openapi()["paths"].items():
        if "post" in methods:
            found[path] = group_of("POST", path)
    assert found == {
        "/cases": GENERAL,
        "/cases/{case_id}/documents": UPLOADS,
        "/cases/{case_id}/ratios/{ratio_name}/explanation": AI,
        "/cases/{case_id}/ask": AI,
        "/cases/{case_id}/agent-runs": AI,
        "/cases/{case_id}/review-runs": AI,
        "/cases/{case_id}/memos/{memo_id}/approve": GENERAL,
        "/cases/{case_id}/memos/{memo_id}/reject": GENERAL,
    }


# An address written another way still counts as an AI request.
@pytest.mark.parametrize("path", [CASE + "/%61gent-runs", CASE + "/agent-runs?x=1"])
def test_another_spelling_of_the_address_is_counted_too(clock, monkeypatch, path):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    client = client_from("198.51.100.1")
    assert client.post(path).status_code == 404
    assert client.post(path).status_code == 429


# The Host header must not change the group.
def test_a_strange_host_header_does_not_change_the_group(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    client = client_from("198.51.100.2")
    assert codes(client, 2, {"Host": "x/other?a="}) == [404, 429]


# ---------- Counting (R2, R3, R9) ----------


def test_requests_up_to_the_limit_pass_and_the_next_gets_429(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "3")
    clock.now = clock.now + 18
    client = client_from("198.51.100.3")
    assert codes(client, 3) == [404, 404, 404]
    refused = client.post(CASE + "/agent-runs")
    assert refused.status_code == 429
    assert refused.json() == {"detail": TOO_MANY_REQUESTS}
    assert refused.headers["retry-after"] == "42"
    # The next minute starts at 0.
    clock.now = clock.now + 42
    assert codes(client, 1) == [404]


@pytest.mark.parametrize(("second", "wait"), [(0, "60"), (59, "1")])
def test_retry_after_at_both_ends_of_the_minute(clock, monkeypatch, second, wait):
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "1")
    clock.now = clock.now + second
    client = client_from("198.51.100.4")
    client.get("/version")
    assert client.get("/version").headers["retry-after"] == wait


def test_another_visitor_and_another_group_have_their_own_count(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "1")
    first = client_from("198.51.100.5")
    assert codes(first, 2) == [404, 429]
    assert codes(client_from("198.51.100.6"), 1) == [404]
    assert first.get("/version").status_code == 200
    assert first.get("/version").status_code == 429


# Nothing of a refused upload or AI request happens: no file, no event.
def test_a_refused_request_does_nothing(clock, monkeypatch):
    case_id = new_case("Dubai Star Trading LLC")
    monkeypatch.setenv("RATE_LIMIT_UPLOADS_PER_MINUTE", "1")
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    client = client_from("198.51.100.7")
    client.post(f"/cases/{uuid4()}/documents")
    codes(client, 1)
    with Session(engine) as session:
        before = session.scalar(select(func.count()).select_from(AuditEventRow))
    upload = client.post(
        f"/cases/{case_id}/documents", files={"file": ("a.pdf", SAMPLE, "application/pdf")}
    )
    question = client.post(f"/cases/{case_id}/ask", json={"question": "Which bank?"})
    assert (upload.status_code, question.status_code) == (429, 429)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(DocumentRow)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEventRow)) == before


def test_every_count_expires(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "5")
    codes(client_from("198.51.100.8"), 1)
    key = f"rate-limit:ai:198.51.100.8:{clock.now // 60}"
    assert cache_client().get(key) == b"1"
    assert 0 < cache_client().ttl(key) <= 120


def test_an_empty_limit_means_no_limit_and_no_count(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "")
    assert codes(client_from("198.51.100.9"), 30) == [404] * 30
    assert list(cache_client().scan_iter(match="rate-limit:*")) == []


# ---------- Settings (R4, R5) ----------


def test_the_default_limits(monkeypatch):
    for key in ("RATE_LIMIT_PER_MINUTE", "RATE_LIMIT_UPLOADS_PER_MINUTE", "RATE_LIMIT_AI_PER_MINUTE"):
        monkeypatch.delenv(key)
    assert (read_limit(GENERAL), read_limit(UPLOADS), read_limit(AI)) == (300, 60, 20)


@pytest.mark.parametrize("text", ["1", "1000000"])
def test_the_lowest_and_highest_limit(monkeypatch, text):
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", text)
    assert read_limit(GENERAL) == int(text)


@pytest.mark.parametrize("text", ["0", "-1", "1.5", "abc", " 5", "1000001", "３", "9" * 5000])
def test_a_wrong_limit_is_refused(monkeypatch, text):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", text)
    with pytest.raises(RateLimitSettingsError, match="RATE_LIMIT_AI_PER_MINUTE"):
        check_rate_limit_settings()


@pytest.mark.parametrize("text", ["*", "10.0.0.300", "10.0.0.1/8", "web,", "http://web", "a b"])
def test_a_wrong_proxy_is_refused(monkeypatch, text):
    monkeypatch.setenv("TRUSTED_PROXIES", text)
    with pytest.raises(RateLimitSettingsError, match="TRUSTED_PROXIES"):
        check_rate_limit_settings()


def test_addresses_networks_and_names_are_read(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.1.2.3, 172.16.0.0/12,web, fd00::/8")
    proxies = read_trusted_proxies()
    shown = [str(network) for network in proxies.networks]
    assert shown == ["10.1.2.3/32", "172.16.0.0/12", "fd00::/8"]
    assert proxies.names == ("web",)


# ---------- Who sent it (R5, R6, R7) ----------


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # Not from a proxy: the header is never read.
        ("203.0.113.9", ["1.1.1.1"], "203.0.113.9"),
        # From the proxy: the last address, whatever the visitor wrote before it.
        ("10.0.0.2", ["203.0.113.7"], "203.0.113.7"),
        ("10.0.0.2", ["1.1.1.1, 2.2.2.2, 203.0.113.7"], "203.0.113.7"),
        ("10.0.0.2", ["nonsense, 203.0.113.7"], "203.0.113.7"),
        # Two proxies in a row, and a visitor who writes a proxy's address.
        ("10.0.0.2", ["1.1.1.1, 203.0.113.7, 10.0.0.3"], "203.0.113.7"),
        ("10.0.0.2", ["10.0.0.3, 203.0.113.7"], "203.0.113.7"),
        # Several header lines are one list.
        ("10.0.0.2", ["1.1.1.1", "203.0.113.7"], "203.0.113.7"),
        # Nothing usable: the proxy itself.
        ("10.0.0.2", [], "10.0.0.2"),
        ("10.0.0.2", [""], "10.0.0.2"),
        ("10.0.0.2", ["1.1.1.1, nonsense"], "10.0.0.2"),
        ("10.0.0.2", ["10.0.0.3"], "10.0.0.2"),
        # IPv6: one /64 network is one visitor.
        ("2001:db8:1:2:aaaa::1", [], "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", [], "2001:db8:1:2::/64"),
        ("fe80::1%eth0", [], "fe80::/64"),
        ("::ffff:203.0.113.7", [], "203.0.113.7"),
        ("::ffff:10.0.0.2", ["203.0.113.7"], "203.0.113.7"),
        (None, ["203.0.113.7"], "unknown"),
        ("testclient", [], "unknown"),
    ],
)
def test_the_visitor(monkeypatch, peer, forwarded, expected):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
    assert find_visitor(peer, forwarded) == expected


def test_without_trusted_proxies_the_header_is_never_read(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "")
    assert find_visitor("10.0.0.2", ["203.0.113.7"]) == "10.0.0.2"


# Host names: looked up again after 10 seconds, or after 1 second when not found (nginx
# starts after the API), and never trusted when not found.
def test_a_proxy_name_is_looked_up_again_after_ten_seconds(monkeypatch, caplog):
    monkeypatch.setenv("TRUSTED_PROXIES", "web")
    times = {"now": 1000.0}
    answers = {"address": None}
    lookups = []

    def fake_lookup(name, port, type):
        lookups.append(name)
        if answers["address"] is None:
            raise socket.gaierror("not found")
        return [(None, None, None, "", (answers["address"], 0))]

    monkeypatch.setattr(visitor.socket, "getaddrinfo", fake_lookup)
    monkeypatch.setattr(visitor.time, "monotonic", lambda: times["now"])
    assert find_visitor("172.18.0.5", ["203.0.113.7"]) == "172.18.0.5"
    assert "trusted proxy web not found" in caplog.text
    # Not asked again within the second, then asked again; still only one line.
    times["now"] = 1000.9
    find_visitor("172.18.0.5", ["203.0.113.7"])
    assert lookups == ["web"]
    times["now"] = 1001.0
    find_visitor("172.18.0.5", ["203.0.113.7"])
    assert lookups == ["web", "web"]
    assert caplog.text.count("not found") == 1
    answers["address"] = "172.18.0.5"
    times["now"] = 1002.0
    assert find_visitor("172.18.0.5", ["203.0.113.7"]) == "203.0.113.7"
    assert len(lookups) == 3
    # The restarted container has a new address, seen 10 seconds later.
    answers["address"] = "172.18.0.9"
    times["now"] = 1011.9
    assert find_visitor("172.18.0.9", ["203.0.113.7"]) == "172.18.0.9"
    assert len(lookups) == 3
    times["now"] = 1012.0
    assert find_visitor("172.18.0.9", ["203.0.113.7"]) == "203.0.113.7"
    assert len(lookups) == 4
    assert find_visitor("172.18.0.6", ["203.0.113.7"]) == "172.18.0.6"


# The health check in Docker runs before nginx exists; it must not wait for the lookup.
def test_a_request_without_the_header_looks_up_no_name(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "web")

    def no_lookup(name):
        raise AssertionError("looked up " + name)

    monkeypatch.setattr(visitor, "look_up", no_lookup)
    assert find_visitor("127.0.0.1", []) == "127.0.0.1"


def test_a_made_up_header_does_not_help_through_the_api(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "2")
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.2")
    found = []
    for number in range(3):
        header = {"X-Forwarded-For": f"1.1.1.{number}, 203.0.113.7"}
        found = found + codes(client_from("10.0.0.2"), 1, header)
    assert found == [404, 404, 429]
    # Another visitor behind the same proxy is not affected.
    assert codes(client_from("10.0.0.2"), 1, {"X-Forwarded-For": "203.0.113.8"}) == [404]


# A proxy may add its own header line instead of extending the visitor's.
def test_every_header_line_is_read_through_the_api(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.2")
    found = []
    for number in range(2):
        lines = [("X-Forwarded-For", f"1.1.1.{number}"), ("X-Forwarded-For", "203.0.113.7")]
        found = found + codes(client_from("10.0.0.2"), 1, lines)
    assert found == [404, 429]


@pytest.mark.parametrize("key", ["RATE_LIMIT_PER_MINUTE", "TRUSTED_PROXIES"])
def test_a_wrong_setting_stops_the_api_at_start(key):
    env = {**os.environ, key: "*"}
    folder = Path(__file__).parents[1]
    command = [sys.executable, "-c", "import main"]
    result = subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert f"RateLimitSettingsError: {key} must be" in result.stderr


def free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


# uvicorn has its own rule for X-Forwarded-For (it believes 127.0.0.1), and TestClient
# never runs it. So this starts a real server, with the options of backend/Dockerfile.
def test_a_made_up_header_does_not_help_on_a_real_server(clock):
    port = free_port()
    dockerfile = (Path(__file__).parents[1] / "Dockerfile").read_text()
    assert '"--no-proxy-headers"]' in dockerfile
    command = [sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--no-proxy-headers"]
    env = {**os.environ, "RATE_LIMIT_AI_PER_MINUTE": "2"}
    server = subprocess.Popen(command, cwd=Path(__file__).parents[1], env=env)
    try:
        address = f"http://127.0.0.1:{port}"
        for number in range(120):
            try:
                httpx2.get(address + "/version", trust_env=False)
                break
            except httpx2.HTTPError:
                time.sleep(0.25)
        found = []
        # The real clock runs here, so the minute can change once: 5 is 2 x 2 + 1.
        for number in range(5):
            header = {"X-Forwarded-For": f"9.9.9.{number}"}
            answer = httpx2.post(address + CASE + "/agent-runs", headers=header, trust_env=False)
            found.append(answer.status_code)
        assert 429 in found, found
    finally:
        server.terminate()
        server.wait()


# ---------- Redis failing (R8) ----------


class FailingRedis:
    def __init__(self, error: Exception):
        self.error = error
        self.asked = 0

    def pipeline(self, transaction: bool):
        self.asked = self.asked + 1
        raise self.error


@pytest.mark.parametrize(
    "error", [redis.ConnectionError("secret"), redis.TimeoutError("secret"), redis.ResponseError("secret")]
)
def test_without_redis_every_request_passes_and_redis_gets_a_pause(clock, monkeypatch, caplog, error):
    caplog.set_level(logging.WARNING)
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    failing = FailingRedis(error)
    monkeypatch.setattr(counter, "cache_client", lambda: failing)
    client = client_from("198.51.100.10")
    assert codes(client, 5) == [404] * 5
    assert failing.asked == 1
    assert caplog.text.count("rate limit: redis unavailable") == 1
    assert type(error).__name__ in caplog.text
    assert "secret" not in caplog.text and "198.51.100.10" not in caplog.text
    # After the pause Redis is asked again, and the limit works again.
    monkeypatch.setattr(counter, "cache_client", cache_client)
    monkeypatch.setattr(counter, "paused_until", time.monotonic() - 1)
    assert codes(client, 2) == [404, 429]


# Many requests that wait for the same broken Redis write one line, not one each.
def test_failures_at_the_same_time_write_one_warning(clock, caplog):
    caplog.set_level(logging.WARNING)
    before = time.monotonic()
    with ThreadPoolExecutor(20) as threads:
        list(threads.map(counter.pause_after, [redis.TimeoutError()] * 20))
    assert caplog.text.count("rate limit: redis unavailable") == 1
    assert before + 10 <= counter.paused_until <= time.monotonic() + 10


# ---------- Metrics (R12) ----------


def test_a_refused_request_is_counted_with_a_fixed_word(clock, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "1")
    codes(client_from("198.51.100.11"), 2)
    page = metrics.metrics_page()[0].decode()
    line = 'finsight_http_requests_total{method="POST",route="rate_limited_ai",status="4xx"}'
    assert line in page
