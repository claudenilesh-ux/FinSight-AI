# Tests for the health check and the function that asks the database "are you there?".
# The "not reachable" tests never stop the real database. They point a separate engine
# at an address where no database runs.

import inspect
import logging
import time

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

import main
from database.connection import database_is_reachable, engine, health_engine
from jobs.queue import get_queue
from main import app

client = TestClient(app)

# The tests get a fake queue that answers (conftest.py), so "queue" is "ok" here.
HEALTHY = {"status": "ok", "service": "finsight-ai", "database": "ok", "queue": "ok"}
UNHEALTHY = {
    "status": "error",
    "service": "finsight-ai",
    "database": "unreachable",
    "queue": "ok",
}

# A password that must never appear in the answer or the log.
SECRET = "not-the-real-password"


# An engine like the real one, but pointing at another host and port.
def engine_at(host: str, port: int):
    url = engine.url.set(host=host, port=port, password=SECRET)
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})


# Stands in for database_is_reachable when a test needs the database to be "down".
def always_unreachable() -> bool:
    return False


# Stands in for database_is_reachable and asks a port where nothing listens.
def ask_closed_port() -> bool:
    return database_is_reachable(engine_at("127.0.0.1", 1))


# R1: the database answers, so the health check says ok.
def test_health_is_ok_when_the_database_answers():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == HEALTHY


# R2: the database does not answer, so the health check says error with 503.
def test_health_is_503_when_the_database_is_unreachable(monkeypatch):
    monkeypatch.setattr(main, "database_is_reachable", always_unreachable)
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == UNHEALTHY


# R2: with a real failed connection, the answer shows nothing about the server.
def test_health_answer_hides_the_error_text(monkeypatch):
    monkeypatch.setattr(main, "database_is_reachable", ask_closed_port)
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == UNHEALTHY
    assert "127.0.0.1" not in response.text
    assert SECRET not in response.text


# R3: the real function says True when SELECT 1 works.
def test_database_is_reachable_with_the_test_database():
    assert database_is_reachable() is True


# R3: a port where nothing listens gives False, not an error.
def test_database_is_not_reachable_on_a_closed_port():
    assert database_is_reachable(engine_at("127.0.0.1", 1)) is False


# R3: an address that never answers gives False within about 3 seconds.
# 192.0.2.1 is reserved for examples, so nothing will ever answer there.
def test_database_is_not_reachable_on_a_silent_address():
    started = time.monotonic()
    assert database_is_reachable(engine_at("192.0.2.1", 5432)) is False
    assert time.monotonic() - started < 5


# R3: the real engine gives up after 3 seconds. psycopg shows its settings in dsn.
def test_real_engine_uses_a_three_second_connect_timeout():
    connection = engine.raw_connection()
    try:
        settings = connection.driver_connection.info.dsn.split()
    finally:
        connection.close()
    assert "connect_timeout=3" in settings


# R2: the reason is logged at warning level, without the password.
def test_unreachable_database_is_logged_without_password(caplog):
    with caplog.at_level(logging.WARNING, logger="database.connection"):
        assert database_is_reachable(engine_at("127.0.0.1", 1)) is False
    warnings = []
    for record in caplog.records:
        if record.levelno == logging.WARNING:
            warnings.append(record.getMessage())
    assert len(warnings) == 1
    assert "not reachable" in warnings[0]
    assert SECRET not in warnings[0]


# Review fix: the health check has its own engine that keeps no connections,
# so every check opens a fresh one and connect_timeout=3 always applies.
def test_health_engine_keeps_no_pooled_connections():
    assert isinstance(health_engine.pool, NullPool)
    # The health check uses this engine when nothing else is passed in.
    parameters = inspect.signature(database_is_reachable).parameters
    assert parameters["engine_to_check"].default is health_engine


# Review fix: a query that hangs is stopped after 3 seconds (3000 ms).
def test_health_engine_stops_a_stuck_query_after_three_seconds():
    connection = health_engine.raw_connection()
    try:
        settings = connection.driver_connection.info.dsn.split()
    finally:
        connection.close()
    assert "connect_timeout=3" in settings
    with health_engine.connect() as connection:
        timeout = connection.execute(text("SHOW statement_timeout")).scalar_one()
    assert timeout == "3s"


# Review fix: the check still works while the main engine's pool holds a connection.
def test_health_check_works_while_the_main_pool_holds_a_connection():
    with engine.connect() as held:
        held.execute(text("SELECT 1"))
        assert engine.pool.checkedout() >= 1
        assert database_is_reachable() is True


# ---- The queue (spec 04, R12) ----


# The queue is down, the database is up: still 200, and the answer says so.
def test_health_is_200_when_only_the_queue_is_down(fake_queue):
    fake_queue.reachable = False
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "finsight-ai",
        "database": "ok",
        "queue": "unreachable",
    }


# Both are down: 503, because of the database, and the queue is still reported.
def test_health_is_503_with_the_queue_reported_when_both_are_down(fake_queue, monkeypatch):
    fake_queue.reachable = False
    monkeypatch.setattr(main, "database_is_reachable", always_unreachable)
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "service": "finsight-ai",
        "database": "unreachable",
        "queue": "unreachable",
    }


# The real queue check, with Redis on a port where nothing listens: 200, unreachable.
def test_health_with_redis_on_a_closed_port(monkeypatch):
    app.dependency_overrides.pop(get_queue)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/3")
    started = time.monotonic()
    response = client.get("/health")
    assert time.monotonic() - started < 3.5
    assert response.status_code == 200
    assert response.json()["queue"] == "unreachable"
    # The address of the queue is not shown.
    assert "127.0.0.1" not in response.text
