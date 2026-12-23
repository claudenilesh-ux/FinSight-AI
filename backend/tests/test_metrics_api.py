# GET /metrics and the counting of every request (spec 11c, R4, queue depth).

import logging

from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

import routes.metrics
from main import app
from test_documents import client

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def value(name: str, labels: dict) -> float:
    found = REGISTRY.get_sample_value(name, labels)
    if found is None:
        return 0.0
    return found


def test_the_metrics_page_answers_in_prometheus_text():
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"] == CONTENT_TYPE
    assert "# TYPE finsight_model_calls_total counter" in response.text
    assert "# TYPE finsight_http_request_seconds histogram" in response.text


def test_the_metrics_page_refuses_a_body():
    response = client.request("GET", "/metrics", content=b'{"a": 1}')
    assert response.status_code == 422


def test_the_metrics_page_is_not_in_the_api_documentation():
    paths = client.get("/openapi.json").json()["paths"]
    assert "/metrics" not in paths


def test_a_request_is_counted_by_its_route_template_not_its_path():
    labels = {"method": "GET", "route": "/cases/{case_id}/documents", "status": "4xx"}
    before = value("finsight_http_requests_total", labels)
    response = client.get("/cases/not-a-uuid/documents")
    assert response.status_code == 422
    assert value("finsight_http_requests_total", labels) == before + 1
    text = client.get("/metrics").text
    assert "not-a-uuid" not in text


def test_requests_to_metrics_are_not_counted():
    labels = {"method": "GET", "route": "/metrics", "status": "2xx"}
    client.get("/metrics")
    client.get("/metrics")
    assert value("finsight_http_requests_total", labels) == 0


def test_an_unknown_address_and_method_use_fixed_words():
    unmatched = {"method": "GET", "route": "unmatched", "status": "4xx"}
    other = {"method": "other", "route": "/version", "status": "4xx"}
    before_unmatched = value("finsight_http_requests_total", unmatched)
    before_other = value("finsight_http_requests_total", other)
    client.get("/no/such/address/12345")
    client.request("BREW", "/version")
    assert value("finsight_http_requests_total", unmatched) == before_unmatched + 1
    assert value("finsight_http_requests_total", other) == before_other + 1
    assert "BREW" not in client.get("/metrics").text


def test_the_api_documentation_pages_keep_their_route():
    labels = {"method": "GET", "route": "/openapi.json", "status": "2xx"}
    before = value("finsight_http_requests_total", labels)
    client.get("/openapi.json")
    assert value("finsight_http_requests_total", labels) == before + 1


def test_an_unhandled_error_is_counted_as_5xx():
    # A route that always fails, added for this test and removed after it.
    @app.get("/test-metrics-broken", include_in_schema=False)
    def broken_route():
        raise RuntimeError("boom")

    labels = {"method": "GET", "route": "/test-metrics-broken", "status": "5xx"}
    before = value("finsight_http_requests_total", labels)
    quiet_client = TestClient(app, raise_server_exceptions=False)
    try:
        assert quiet_client.get("/test-metrics-broken").status_code == 500
    finally:
        app.router.routes.pop()
    assert value("finsight_http_requests_total", labels) == before + 1


# ---------- The queue depth ----------


def test_the_queue_depth_is_read_on_each_scrape():
    assert "finsight_queue_depth " in client.get("/metrics").text


def test_with_redis_down_the_depth_is_left_out_and_warned_once(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="routes.metrics")
    monkeypatch.setattr(routes.metrics, "redis_failing", False)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:9/0")
    first = client.get("/metrics")
    second = client.get("/metrics")
    assert first.status_code == 200 and second.status_code == 200
    assert "finsight_queue_depth " not in first.text
    assert "finsight_queue_depth " not in second.text
    warnings = []
    for record in caplog.records:
        if record.getMessage().startswith("queue depth: redis unavailable"):
            warnings.append(record)
    assert len(warnings) == 1


def test_a_redis_option_cannot_make_the_scrape_slow(monkeypatch):
    # Options in the address cannot override the 0.5 s timeouts (mistakes.md).
    seen = {}

    class FakePool:
        def disconnect(self):
            return None

    class FakeRedis:
        connection_pool = FakePool()

        def zcard(self, key):
            return 7

        def close(self):
            return None

    def fake_client(options):
        seen.update(options)
        return FakeRedis()

    monkeypatch.setattr(routes.metrics, "new_redis_client", fake_client)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0?socket_timeout=60")
    assert routes.metrics.read_queue_depth() == 7
    assert seen["socket_timeout"] == 0.5
    assert seen["socket_connect_timeout"] == 0.5


def test_a_tls_redis_address_makes_a_working_client():
    # rediss:// adds connection_class, which redis.Redis(**options) refuses (PR 25 review).
    from redis.connection import SSLConnection, parse_url

    client = routes.metrics.new_redis_client(parse_url("rediss://127.0.0.1:6379/0"))
    assert client.connection_pool.connection_class is SSLConnection
    client.close()
