# The background job settings, read from the environment (.env).
#
# The worker checks them when it starts (worker.py), so a typo stops it at once
# with a clear message instead of failing later in the middle of a job.

import os
from dataclasses import dataclass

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


# The Redis address. The API needs only this setting.
def read_redis_url() -> str:
    return os.environ.get("REDIS_URL", DEFAULT_REDIS_URL)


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


# Read every job setting and check it. Raises SettingsError with a clear message.
def read_job_settings() -> JobSettings:
    return JobSettings(
        redis_url=read_redis_url(),
        job_timeout_seconds=read_seconds("JOB_TIMEOUT_SECONDS", "120", 5, 600),
        processing_delay_seconds=read_seconds("PROCESSING_DELAY_SECONDS", "0", 0, 30),
    )
