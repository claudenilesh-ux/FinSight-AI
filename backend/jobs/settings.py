# The background job settings, read from the environment (.env).
#
# The worker checks them when it starts (worker.py), so a typo stops it at once
# with a clear message instead of failing later in the middle of a job.

import os
from dataclasses import dataclass

import redis
from arq.connections import RedisSettings
from dotenv import load_dotenv

load_dotenv()

DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"


class SettingsError(ValueError):
    """A job setting in .env has a value we cannot use."""


@dataclass(frozen=True)
class JobSettings:
    redis_url: str  # where the queue lives, for example redis://127.0.0.1:6379/0
    job_timeout_seconds: float  # the most reading one file may take (5 to 600)
    processing_delay_seconds: float  # evals only: an extra wait inside each job (0 to 30)
    # The most embedding one document for search may take (60 to 1800, spec 05).
    # It has a default so the tests can build a JobSettings without it.
    index_timeout_seconds: float = 600
    # The most one memo agent run may take (30 to 600, spec 07). A default for the
    # same reason as above.
    agent_timeout_seconds: float = 300
    # Read scanned pages by OCR (spec 03a, R7). A default for the same reason as above.
    ocr_on: bool = True


# What a wrong REDIS_URL says. The value itself is not repeated: it can hold a password.
REDIS_URL_HELP = "REDIS_URL must be a Redis address like redis://127.0.0.1:6379/0 (redis:// or rediss://)."


# The Redis address. The API needs only this setting.
# Raises SettingsError for an address that is not a usable redis:// or rediss:// one,
# for example "localhost:6379" without the scheme, or a port that is not a number.
def read_redis_url() -> str:
    url = os.environ.get("REDIS_URL", DEFAULT_REDIS_URL)
    if not url.startswith("redis://") and not url.startswith("rediss://"):
        raise SettingsError(REDIS_URL_HELP)
    # arq reads the address the same way when it connects, so this finds a bad port too.
    try:
        RedisSettings.from_dsn(url)
    except (RuntimeError, ValueError):
        raise SettingsError(REDIS_URL_HELP) from None
    # arq ignores options after "?", but the health check's Redis client uses them.
    if not redis_client_accepts(url):
        raise SettingsError(REDIS_URL_HELP)
    return url


# True when the Redis client (the one the health check uses) accepts the address,
# including its options after "?", for example ?socket_timeout=5.
# An unknown option like ?foo=bar raises TypeError, a wrong value raises ValueError.
# Nothing connects here: make_connection only builds the connection object.
def redis_client_accepts(url: str) -> bool:
    try:
        client = redis.Redis.from_url(url)
    except (TypeError, ValueError):
        return False
    try:
        client.connection_pool.make_connection()
    except (TypeError, ValueError):
        return False
    finally:
        client.close()
    return True


# Read a number of seconds and check that it is between lowest and highest.
def read_seconds(name: str, default: str, lowest: float, highest: float) -> float:
    text = os.environ.get(name, default)
    try:
        seconds = float(text)
    except ValueError:
        raise SettingsError(f"{name} must be a number of seconds, not '{text}'.") from None
    # Written this way round so "nan" (not a number) is refused too.
    if seconds >= lowest and seconds <= highest:
        return seconds
    raise SettingsError(f"{name} must be between {lowest:g} and {highest:g} seconds, not '{text}'.")


# The port of the worker's metrics page for Prometheus (spec 11c, R6): a whole number
# from 1024 to 65535, or empty for no metrics page. Unicode digits ("９１０１") are refused.
DEFAULT_WORKER_METRICS_PORT = "9101"
LOWEST_PORT = 1024
HIGHEST_PORT = 65535


def read_worker_metrics_port() -> int | None:
    text = os.environ.get("WORKER_METRICS_PORT", DEFAULT_WORKER_METRICS_PORT)
    if text == "":
        return None
    message = (
        f"WORKER_METRICS_PORT must be a whole number from {LOWEST_PORT} to {HIGHEST_PORT}, "
        f"or empty for no metrics page, not '{text}'."
    )
    if not text.isascii() or not text.isdigit():
        raise SettingsError(message)
    port = int(text)
    if port < LOWEST_PORT or port > HIGHEST_PORT:
        raise SettingsError(message)
    return port


# OCR for scanned pages (spec 03a, R7): exactly "on" or "off". Missing or empty means on.
# Anything else, also "ON" or " on", is refused, so a typo never switches OCR off quietly.
def read_ocr_on() -> bool:
    text = os.environ.get("OCR", "")
    if text == "" or text == "on":
        return True
    if text == "off":
        return False
    raise SettingsError(f"OCR must be on or off, not '{text}'.")


# Read every job setting and check it. Raises SettingsError with a clear message.
def read_job_settings() -> JobSettings:
    return JobSettings(
        redis_url=read_redis_url(),
        job_timeout_seconds=read_seconds("JOB_TIMEOUT_SECONDS", "120", 5, 600),
        processing_delay_seconds=read_seconds("PROCESSING_DELAY_SECONDS", "0", 0, 30),
        index_timeout_seconds=read_seconds("INDEX_TIMEOUT_SECONDS", "600", 60, 1800),
        agent_timeout_seconds=read_seconds("AGENT_TIMEOUT_SECONDS", "300", 30, 600),
        ocr_on=read_ocr_on(),
    )
