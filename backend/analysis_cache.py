# Keeps the calculated analysis of a case until one of its documents changes (spec 15a).
#
# Reading every page and working out all ratios takes most of the time of a request. The
# result only depends on the case, its documents and our own rules. So all three go into
# one hash, the "fingerprint". When Redis holds an analysis with the same fingerprint, it
# is still right and we use it. When anything changed, the fingerprint is another one and
# the analysis is worked out again. So nobody ever has to remember to clear anything.
#
# The numbers are still calculated by Python (hard rule 2): Redis only stores the result.
# Each case has its own key, and the case id is also in the fingerprint (hard rule 5).
#
# When Redis fails, the analysis is simply worked out, as if nothing was saved.

import hashlib
import json
import logging
import os
from pathlib import Path

import redis

from ai.cache import cache_client
from ai.settings import SettingsError
from validations.results import Analysis

logger = logging.getLogger("analysis_cache")

SWITCH_KEY = "ANALYSIS_CACHE"
# An entry is kept for one day.
KEEP_SECONDS = 86_400

BACKEND = Path(__file__).resolve().parent
# The code that decides what an analysis says.
RULE_FOLDERS = ("calculations", "pdf", "checks")
RULE_FILES = ("validations/results.py", "routes/cases.py")


# ---------- The switch ----------


# True when saved results may be used. main.py and worker.py call this once at start, so
# a typo stops them with a clear message.
def cache_is_on() -> bool:
    text = os.environ.get(SWITCH_KEY, "on")
    if text not in ("on", "off"):
        raise SettingsError(f"{SWITCH_KEY} must be on or off, not '{text}'.")
    return text == "on"


# ---------- The fingerprint ----------


# A hash of the code files above. A new version with other rules gets another hash, so it
# never shows ratios that the old rules calculated.
def hash_of_rules(backend: Path) -> str:
    files = []
    for folder in RULE_FOLDERS:
        files.extend((backend / folder).rglob("*.py"))
    for name in RULE_FILES:
        files.append(backend / name)

    fingerprint = hashlib.sha256()
    for file in sorted(files):
        fingerprint.update(str(file.relative_to(backend)).encode("utf-8"))
        fingerprint.update(b"\0")
        fingerprint.update(file.read_bytes())
        fingerprint.update(b"\0")
    return fingerprint.hexdigest()


# Worked out once, when the program starts. Never later: by then `git pull` may have
# changed the files, while this process still calculates with the old rules.
RULES_HASH = hash_of_rules(BACKEND)


# The hash of everything the analysis depends on.
#   documents    the case's documents, as list_case_documents in routes/cases.py gives them
#   corrections  the figures entered by hand, as list_corrections there gives them
def fingerprint_of(case, documents: list, corrections: list) -> str:
    parts = [
        RULES_HASH,
        str(case.id),
        case.company_name,
        str(case.requested_amount),
        case.currency,
        str(case.loan_months),
        str(case.interest_rate),
    ]
    for document in documents:
        # processed_at changes each time the pages are saved.
        parts.append(
            [str(document.id), document.filename, document.status, str(document.processed_at)]
        )
    # A saved correction never changes: another one has another id (spec 17).
    correction_ids = []
    for correction in corrections:
        correction_ids.append(str(correction.id))
    parts.append(correction_ids)
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


# ---------- Reading and saving ----------


def key_of(case_id) -> str:
    return "analysis-cache:" + hashlib.sha256(str(case_id).encode("utf-8")).hexdigest()


def warn_redis_failed(error: Exception) -> None:
    # Only the type: a message could hold the Redis address and its password.
    logger.warning("analysis cache: redis unavailable (%s)", type(error).__name__)


# The analysis inside a stored entry, or None when the entry is old or cannot be read.
def analysis_in(stored: bytes | None, fingerprint: str) -> Analysis | None:
    if stored is None:
        return None
    try:
        entry = json.loads(stored)
        if entry["fingerprint"] != fingerprint:
            return None
        return Analysis.model_validate_json(entry["analysis"])
    except (ValueError, KeyError, TypeError):
        # Not our shape (pydantic's ValidationError is a ValueError too).
        return None


# Gives the saved analysis when it is still right. Otherwise it calls work_out(), saves
# the result and gives that.
def saved_or_new(case_id, fingerprint: str, work_out) -> Analysis:
    if not cache_is_on():
        return work_out()
    key = key_of(case_id)
    try:
        stored = cache_client().get(key)
    except redis.RedisError as error:
        # Do not try to save either: a frozen Redis would cost a second wait.
        warn_redis_failed(error)
        return work_out()

    saved = analysis_in(stored, fingerprint)
    if saved is not None:
        return saved

    analysis = work_out()
    entry = {"fingerprint": fingerprint, "analysis": analysis.model_dump_json()}
    try:
        cache_client().set(key, json.dumps(entry), ex=KEEP_SECONDS)
    except redis.RedisError as error:
        warn_redis_failed(error)
    return analysis


# Removes the saved analysis of one case. Only for privacy, after a delete: the deleted
# file's figures should not stay in Redis.
def forget_analysis(case_id) -> None:
    try:
        cache_client().delete(key_of(case_id))
    except redis.RedisError as error:
        warn_redis_failed(error)
