# The answer cache and the daily token budget of each case (spec 11b), both in Redis.
#
# The cache: the same prompt for the same case gets the same answer at once, without a
# model call. Only calls that ask for it (generate(..., cache=True)) use it: ratio
# explanations and answers to questions. The key is a hash of everything that can change
# the answer, and starts with a hash of the case id, so two cases never share an entry
# (hard rule 5) and one case's entries can be removed together.
#
# The budget: every model call adds its tokens to the case's counter for today (UTC).
# generate() reads the counter before each attempt and stops when it is used up.
#
# Redis failing never makes a model call fail: a read gives "nothing cached" or 0 tokens,
# a write does nothing, and one WARNING line says what happened.

import hashlib
import json
import logging
from datetime import datetime, timezone

import redis
from redis.connection import parse_url

from jobs.settings import read_redis_url

logger = logging.getLogger("ai.cache")

# The most seconds one Redis command may take (connect and answer).
REDIS_TIMEOUT_SECONDS = 0.5
# A day's counter is kept for two days, so the day after still sees it end cleanly.
BUDGET_KEY_SECONDS = 172_800
# Keys removed per SCAN step when clearing a case.
SCAN_BATCH = 200


# One client per Redis address for this process, so connections are reused.
clients: dict[str, redis.Redis] = {}


# The Redis client of the cache. Options written in REDIS_URL (such as ?socket_timeout=60)
# would win over keyword arguments, so the address is read first and the two timeouts
# are set after it (as health_check_client in jobs/queue.py). Nothing connects here.
def cache_client() -> redis.Redis:
    url = read_redis_url()
    client = clients.get(url)
    if client is not None:
        return client
    options = parse_url(url)
    options["socket_timeout"] = REDIS_TIMEOUT_SECONDS
    options["socket_connect_timeout"] = REDIS_TIMEOUT_SECONDS
    connection_pool = redis.ConnectionPool(**options)
    client = redis.Redis(connection_pool=connection_pool)
    clients[url] = client
    return client


def warn_redis_failed(error: Exception) -> None:
    # Only the type: a message could hold the Redis address and its password.
    logger.warning("model cache: redis unavailable (%s)", type(error).__name__)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# The start of every cache key of a case. The case id is hashed, so an id with "*", "?",
# "[" or ":" (eval ids are free text) can never match another case's keys in a SCAN.
def case_prefix(case_id) -> str:
    return "llm-cache:" + sha256_text(str(case_id)) + ":"


# The provider's name in the key: the main model's label for a FailoverProvider (spec
# 11a), and the mock's mode for the mock (every mode is labelled "mock/mock").
def provider_key(provider) -> str:
    # Imported here: providers.py imports nothing from this file, and this keeps it so.
    from ai.providers import provider_label

    main_label = getattr(provider, "main_label", None)
    if main_label is not None:
        label = main_label
    else:
        label = provider_label(provider)
    # A failover wrapper is keyed by its main model; a mock is keyed by its mode too.
    main = getattr(provider, "main", provider)
    mode = getattr(main, "mode", None)
    if mode is not None:
        label = label + "#mode=" + str(mode)
    return label


# The cache key of one call: everything that can change the answer, hashed.
def cache_key(
    case_id,
    prompt_label: str,
    prompt_text: str,
    output_model,
    provider,
    answer_tokens: int | None,
    context_tokens: int | None,
) -> str:
    parts = {
        "prompt": prompt_label,
        "text": prompt_text,
        "schema": output_model.model_json_schema(),
        "model": provider_key(provider),
        "answer_tokens": answer_tokens,
        "context_tokens": context_tokens,
    }
    # sort_keys: the same parts always give the same text, so the same hash.
    text = json.dumps(parts, sort_keys=True, ensure_ascii=True)
    return case_prefix(case_id) + sha256_text(text)


# The stored value of a key, or None when there is none (or Redis failed).
def read_cached(key: str) -> dict | None:
    try:
        stored = cache_client().get(key)
    except redis.RedisError as error:
        warn_redis_failed(error)
        return None
    if stored is None:
        return None
    try:
        value = json.loads(stored)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    return value


def store(key: str, value: dict, ttl_seconds: int) -> None:
    try:
        cache_client().set(key, json.dumps(value), ex=ttl_seconds)
    except redis.RedisError as error:
        warn_redis_failed(error)


def delete(key: str) -> None:
    try:
        cache_client().delete(key)
    except redis.RedisError as error:
        warn_redis_failed(error)


# Removes every cache entry of one case and says how many. SCAN, never KEYS: KEYS stops
# Redis while it looks through every key.
def clear_case_cache(case_id) -> int:
    removed = 0
    pattern = case_prefix(case_id) + "*"
    try:
        client = cache_client()
        batch = []
        for key in client.scan_iter(match=pattern, count=SCAN_BATCH):
            batch.append(key)
            if len(batch) >= SCAN_BATCH:
                removed = removed + client.delete(*batch)
                batch = []
        if batch:
            removed = removed + client.delete(*batch)
    except redis.RedisError as error:
        warn_redis_failed(error)
    return removed


# ---------- The daily budget ----------


def budget_key(case_id) -> str:
    today = datetime.now(timezone.utc).date().isoformat()
    return "llm-budget:" + sha256_text(str(case_id)) + ":" + today


# Adds the tokens of one attempt to the case's counter for today. INCRBY and EXPIRE go
# in one MULTI block, so a counter never stays without an expiry.
def add_tokens(case_id, tokens: int) -> None:
    if tokens <= 0:
        return
    key = budget_key(case_id)
    try:
        pipeline = cache_client().pipeline(transaction=True)
        pipeline.incrby(key, tokens)
        pipeline.expire(key, BUDGET_KEY_SECONDS)
        pipeline.execute()
    except redis.RedisError as error:
        warn_redis_failed(error)


# The tokens the case used today; 0 when Redis failed (the budget then does not block).
def tokens_used_today(case_id) -> int:
    try:
        stored = cache_client().get(budget_key(case_id))
    except redis.RedisError as error:
        warn_redis_failed(error)
        return 0
    if stored is None:
        return 0
    try:
        return int(stored)
    except ValueError:
        return 0
