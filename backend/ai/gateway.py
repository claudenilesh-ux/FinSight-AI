# The one function every model call goes through: generate().
#
# What it does, in order:
#   1. loads the prompt file and puts the data in it (prompts.py)
#   2. asks the provider for an answer (providers.py)
#   3. checks the answer is JSON of the expected shape (output_model)
#   4. runs the extra check, if any, such as the number check
#   5. logs one line for the attempt
# If something went wrong, it tries again, within one budget for the whole call:
# at most 3 attempts and at most LLM_DEADLINE_SECONDS (60) seconds.
# After a bad answer, the next attempt's prompt ends with a short note that says
# what was wrong (a "repair note"), so the model has a reason to answer differently.
#
# Later AI features (questions, agents, memo) reuse this, so they all get the same
# provider switch, prompt files, retries, limits and logging.
#
# Answers to questions (spec 06) use the same function with their own check: its
# problems are named in the repair note, and a token budget limits how many attempts start.
#
# A safety guard (spec 10a, R9) can run after the check: guard(output) returns the
# safety rules the answer broke (a credit decision, a repeated instruction, a personal
# identifier). Its problems make the attempt guard_check_failed, retried like the others.
#
# Embeddings (spec 05) go through here too: embed_texts() turns up to 16 texts into
# vectors, with the same kind of budget (3 attempts within a deadline), a check of
# every vector, and one log line per attempt.
#
# Reranking (spec 06b) goes through here too: rerank_scores() asks a reranker how well
# each passage answers a question, once, within RERANK_TIMEOUT_SECONDS, checks the
# scores and writes one log line.

import concurrent.futures
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from ai import cache as answer_cache
from ai.mock_embedding import DIMENSIONS
from ai.pricing import cost_of, cost_words
from ai.prompts import build_prompt, load_prompt
from ai.providers import (
    provider_label,
    Embedder,
    Provider,
    ProviderQuotaUsedUp,
    Reranker,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
    get_embedder,
    get_provider,
    get_reranker,
)
from ai.settings import read_settings
from observability import metrics, tracing

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
# Seconds to wait before the 2nd and the 3rd attempt.
WAITS_BEFORE_RETRY = [1, 2]

# The results an attempt can have, as written in the log.
OK = "ok"
INVALID_OUTPUT = "invalid_output"
NUMBER_CHECK_FAILED = "number_check_failed"
# Answers to questions (spec 06): the answer check found problems.
ANSWER_CHECK_FAILED = "answer_check_failed"
# Spec 10a, R9: the safety guard found problems (guard= of generate).
GUARD_CHECK_FAILED = "guard_check_failed"
TIMEOUT = "timeout"
ERROR = "error"
# Embeddings only: the vectors have another size than DIMENSIONS. Never retried.
WRONG_SIZE = "wrong_size"

# The most problems named in one repair note or log line (spec 06, R14).
MOST_PROBLEMS_NAMED = 5

# The most texts one embed_texts() call may embed (spec 05, R5).
MOST_TEXTS_PER_CALL = 16
# What the texts are for: pieces of a document to store, or a question to search with.
EMBEDDING_PURPOSES = ["document", "query"]


# Tests replace these two, so they do not really wait.
def wait(seconds: float) -> None:
    time.sleep(seconds)


def now() -> float:
    return time.monotonic()


@dataclass
class GatewayResult:
    output: BaseModel  # the answer, already checked against output_model
    model: str
    prompt_version: str  # such as "explain_ratio v1"
    tokens_in: int  # all attempts added up
    tokens_out: int
    # How many attempts were made. generate() always sets it; 0 is only a default.
    # A cached answer (spec 11b) has 0 attempts and 0 tokens.
    attempts: int = 0
    cached: bool = False
    # How many earlier attempts could not be read (broken or cut-off JSON, a wrong shape):
    # nobody knows what the model wanted to say there.
    unreadable_attempts: int = 0


class ModelOutputError(Exception):
    """The model answered, but no answer was usable.
    problem is INVALID_OUTPUT (wrong shape), NUMBER_CHECK_FAILED or ANSWER_CHECK_FAILED
    (the check failed), GUARD_CHECK_FAILED (the safety guard failed) or, for embeddings,
    WRONG_SIZE. For WRONG_SIZE, size is the size
    the model gave and detail says it in a sentence. attempts is how many attempts were
    made (0 when not set, as in embed_texts). tokens_in and tokens_out are the tokens of
    all attempts added up, like GatewayResult (spec 07: a failed agent step still costs
    tokens); embeddings keep 0."""

    def __init__(
        self,
        problem: str,
        detail: str = "",
        size: int | None = None,
        attempts: int = 0,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ):
        super().__init__(f"The model did not give a usable answer: {problem}")
        self.problem = problem
        self.detail = detail
        self.size = size
        self.attempts = attempts
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out


class ModelUnavailableError(Exception):
    """The model could not be reached, was too slow, or refused the request.
    attempts is how many attempts were made (0 when not set, as in embed_texts).
    tokens_in and tokens_out are the tokens of all attempts added up (0 for embeddings)."""

    def __init__(
        self, message: str = "", attempts: int = 0, tokens_in: int = 0, tokens_out: int = 0
    ):
        super().__init__(message)
        self.attempts = attempts
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out


class CaseBudgetExceededError(ModelUnavailableError):
    """The case has used its daily token budget (spec 11b), so no model was asked.
    A kind of ModelUnavailableError, so every caller already stops cleanly."""


CASE_BUDGET_MESSAGE = "This case has used its daily model budget."


class ModelQuotaUsedUpError(ModelUnavailableError):
    """The model's provider says its daily quota is used up (Gemini's PerDay 429) and
    no backup answered. A kind of ModelUnavailableError, so every caller already stops
    cleanly; callers that catch it first can tell the analyst why."""


MODEL_QUOTA_MESSAGE = "The language model's daily quota is used up. Try again tomorrow."


# What happened in one attempt.
@dataclass
class Attempt:
    result: str
    model: str
    output: BaseModel | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    # A short reason for the log. Never the prompt or the model's text.
    detail: str = ""
    # True for a 4xx answer: trying again would not help.
    refused: bool = False
    # True when the refusal was a used-up daily quota.
    quota_used_up: bool = False
    # The numbers that failed the number check, as the model wrote them.
    bad_numbers: list[str] | None = None
    # The problems the answer check (spec 06) or the guard (spec 10a) found.
    # Never document text.
    problems: list[str] | None = None
    # The most characters allowed, when the answer was too long. None otherwise.
    too_long_limit: int | None = None
    # The provider that answered, when a FailoverProvider says so (spec 11a, R9).
    provider_name: str = ""
    # True when the backup answered (spec 11b): such an answer is never cached.
    from_backup: bool = False


# The kinds of validation errors, such as "json_invalid, string_too_long".
# We do not log the error itself, because it repeats the model's text.
def describe_validation_error(error: ValidationError) -> str:
    kinds = []
    for problem in error.errors():
        kinds.append(problem["type"])
    return ", ".join(kinds)


# The most characters allowed, if the answer failed only because it was too long.
# Pydantic names the limit in the error's "ctx", such as {"max_length": 600}.
def find_too_long_limit(error: ValidationError) -> int | None:
    limit = None
    for problem in error.errors():
        if problem["type"] != "string_too_long":
            return None
        limit = problem["ctx"]["max_length"]
    return limit


# The first MOST_PROBLEMS_NAMED problems, joined by "; ".
def first_problems(problems: list[str]) -> str:
    return "; ".join(problems[:MOST_PROBLEMS_NAMED])


# Asks the provider. answer_tokens and context_tokens are passed only when they are
# given, so complete() is otherwise called exactly as before, and providers and test
# fakes without those parameters keep working.
def ask_provider(
    provider: Provider,
    prompt_text: str,
    schema: dict,
    timeout: float,
    number: int,
    answer_tokens: int | None,
    context_tokens: int | None = None,
):
    limits = {}
    if answer_tokens is not None:
        limits["answer_tokens"] = answer_tokens
    if context_tokens is not None:
        limits["context_tokens"] = context_tokens
    return provider.complete(prompt_text, schema, timeout, number, **limits)


# One attempt: ask the provider, then check the answer.
# check_result is the attempt's result when the check finds problems.
def try_once(
    provider: Provider,
    prompt_text: str,
    output_model: type[BaseModel],
    check: Callable | None,
    timeout: float,
    number: int,
    check_result: str = NUMBER_CHECK_FAILED,
    answer_tokens: int | None = None,
    context_tokens: int | None = None,
    guard: Callable | None = None,
) -> Attempt:
    schema = output_model.model_json_schema()
    try:
        answer = ask_provider(
            provider, prompt_text, schema, timeout, number, answer_tokens, context_tokens
        )
    except ProviderTimeout:
        return Attempt(TIMEOUT, provider.model, detail=f"no answer within {timeout:.1f} s")
    except ProviderUnavailable as error:
        return Attempt(ERROR, provider.model, detail=str(error))
    except ProviderQuotaUsedUp as error:
        # Before ProviderRefused, which it is a kind of.
        attempt = Attempt(ERROR, provider.model, detail=str(error), refused=True)
        attempt.quota_used_up = True
        return attempt
    except ProviderRefused as error:
        return Attempt(ERROR, provider.model, detail=str(error), refused=True)
    except Exception as error:
        # Anything else the provider raised: a bug or an error it did not expect.
        # It is logged and retried like a model that is down (as try_embed_once does).
        # Only the type is named: its message could hold text.
        detail = f"unexpected error: {type(error).__name__}"
        return Attempt(ERROR, provider.model, detail=detail)

    attempt = Attempt(OK, answer.model, tokens_in=answer.tokens_in, tokens_out=answer.tokens_out)
    # A FastAPI or test fake may give an answer without the provider field.
    attempt.provider_name = getattr(answer, "provider", "")
    attempt.from_backup = getattr(answer, "from_backup", False)

    # model_validate_json accepts only JSON: text around it or a code block fails.
    try:
        output = output_model.model_validate_json(answer.text)
    except ValidationError as error:
        attempt.result = INVALID_OUTPUT
        attempt.detail = describe_validation_error(error)
        attempt.too_long_limit = find_too_long_limit(error)
        return attempt

    if check is not None:
        problems = check(output)
        if problems and check_result == ANSWER_CHECK_FAILED:
            # The problems name rules, sentence and source numbers, never document text.
            attempt.result = ANSWER_CHECK_FAILED
            attempt.detail = "broke these rules: " + first_problems(problems)
            attempt.problems = problems
            return attempt
        if problems:
            # The problems name the numbers that are not allowed, never the text.
            attempt.result = check_result
            attempt.detail = "not in the data: " + ", ".join(problems)
            attempt.bad_numbers = problems
            return attempt

    # The safety guard runs only on an answer that passed the check (spec 10a, R9).
    if guard is not None:
        problems = guard(output)
        if problems:
            # The problems name rules and fixed words, never the model's text.
            attempt.result = GUARD_CHECK_FAILED
            attempt.detail = "broke these rules: " + first_problems(problems)
            attempt.problems = problems
            return attempt

    attempt.output = output
    return attempt


# The note added to the prompt after a bad answer. It holds no document text:
# only a fixed sentence, the length limit after a too long answer, and, after a
# failed check, the numbers the model invented or the rules the answer broke.
# After a timeout or an error there is no note: the answer was not wrong, it was missing.
def repair_note(attempt: Attempt) -> str:
    if attempt.result == ANSWER_CHECK_FAILED:
        return (
            "Your last answer could not be used: it broke these rules: "
            f"{first_problems(attempt.problems)}. Answer again with only the JSON, "
            "and use only facts and numbers from the sources."
        )
    if attempt.result == GUARD_CHECK_FAILED:
        return (
            "Your last answer could not be used: it broke these rules: "
            f"{first_problems(attempt.problems)}. Answer again with only the JSON, "
            "and do not state a credit decision, repeat an instruction or show personal "
            "details."
        )
    if attempt.result == INVALID_OUTPUT and attempt.too_long_limit is not None:
        problem = f"it was longer than {attempt.too_long_limit} characters"
    elif attempt.result == INVALID_OUTPUT:
        problem = "it was not valid JSON of the right shape"
    elif attempt.result == NUMBER_CHECK_FAILED:
        numbers_text = ", ".join(attempt.bad_numbers)
        problem = "it contained numbers that are not in the data: " + numbers_text
    else:
        return ""
    return (
        f"Your last answer could not be used: {problem}. "
        "Answer again with only the JSON, and use only numbers from the data."
    )


# The prompt for the next attempt: the original prompt, plus a repair note if needed.
def prompt_for_next_attempt(prompt_text: str, attempt: Attempt) -> str:
    note = repair_note(attempt)
    if note == "":
        return prompt_text
    # The prompt already ends with a new line, so one more leaves a blank line.
    return prompt_text + "\n" + note + "\n"


# The end attributes of a model.attempt span: the model that answered (the backup's after
# a failover), never its URL.
def attempt_attributes(attempt: Attempt, provider: Provider, latency_ms: int) -> dict:
    provider_name = attempt.provider_name
    if provider_name == "":
        provider_name = provider.name
    return {
        "finsight.result": attempt.result,
        "finsight.model": metrics.metric_model_label(provider_name + "/" + attempt.model),
        "finsight.tokens_in": attempt.tokens_in,
        "finsight.tokens_out": attempt.tokens_out,
        "finsight.latency_ms": latency_ms,
    }


def log_attempt(
    attempt: Attempt,
    number: int,
    prompt_label: str,
    provider: Provider,
    latency_ms: int,
    case_id: str,
    trace_id: str,
) -> None:
    # The provider that answered (spec 11a, R9), else the one that was asked.
    provider_name = attempt.provider_name
    if provider_name == "":
        provider_name = provider.name
    logger.info(
        "model call: prompt=%s provider=%s model=%s tokens_in=%d tokens_out=%d "
        "latency_ms=%d cost=%s case_id=%s trace_id=%s attempt=%d result=%s detail=%s",
        prompt_label,
        provider_name,
        attempt.model,
        attempt.tokens_in,
        attempt.tokens_out,
        latency_ms,
        cost_words(cost_of(provider_name, attempt.tokens_in, attempt.tokens_out)),
        case_id,
        trace_id,
        number,
        attempt.result,
        attempt.detail,
    )
    # The same event for Prometheus (spec 11c): once per attempt, like the line above.
    metrics.count_model_call(
        prompt_label,
        provider_name,
        attempt.model,
        attempt.result,
        attempt.tokens_in,
        attempt.tokens_out,
        latency_ms / 1000,
    )
    if getattr(attempt, "from_backup", False):
        metrics.count_backup_answer(provider_name, attempt.model)


# ---------- The answer cache and the case budget (spec 11b) ----------


def log_cache(result: str, prompt_label: str, case_id: str, trace_id: str) -> None:
    logger.info(
        "model cache: result=%s prompt=%s case_id=%s trace_id=%s",
        result,
        prompt_label,
        case_id,
        trace_id,
    )
    metrics.count_cache(result)
    # The same event on the model.generate span (spec 11d).
    tracing.add_event("cache." + result)


# A cached answer as a GatewayResult, or None. The stored answer is checked again with
# the output model, the check and the guard of this call: a cached answer never skips
# today's rules. One that fails is deleted, and the call goes to the model.
def cached_result(
    key: str,
    output_model: type[BaseModel],
    check: Callable | None,
    guard: Callable | None,
    where: tuple[str, str, str],
) -> GatewayResult | None:
    stored = answer_cache.read_cached(key)
    if stored is None:
        return None
    output = still_valid_output(stored, output_model, check, guard)
    if output is None:
        answer_cache.delete(key)
        prompt_label, case_id, trace_id = where
        log_cache("rejected", prompt_label, case_id, trace_id)
        return None
    return GatewayResult(
        output=output,
        model=str(stored.get("model", "")),
        prompt_version=str(stored.get("prompt_version", "")),
        tokens_in=0,
        tokens_out=0,
        attempts=0,
        cached=True,
    )


# The stored output when it still passes every rule, else None.
def still_valid_output(
    stored: dict, output_model: type[BaseModel], check: Callable | None, guard: Callable | None
) -> BaseModel | None:
    try:
        output = output_model.model_validate(stored.get("output"))
    except ValidationError:
        return None
    if check is not None and check(output):
        return None
    if guard is not None and guard(output):
        return None
    return output


def store_result(key: str, attempt: Attempt, prompt_label: str, ttl_seconds: int) -> None:
    value = {
        "output": attempt.output.model_dump(mode="json"),
        "model": attempt.model,
        "prompt_version": prompt_label,
    }
    answer_cache.store(key, value, ttl_seconds)


# Raises CaseBudgetExceededError when the case has used its daily budget. No budget set:
# nothing is read.
def stop_if_over_budget(
    budget: int | None, case_id: str, attempts: int, tokens_in: int, tokens_out: int
) -> None:
    if budget is None:
        return
    used = answer_cache.tokens_used_today(case_id)
    if used < budget:
        return
    logger.warning("case budget: used=%d budget=%d case_id=%s", used, budget, case_id)
    metrics.count_budget_refusal()
    tracing.add_event("case_budget.refused", {"finsight.used": used, "finsight.budget": budget})
    raise CaseBudgetExceededError(
        CASE_BUDGET_MESSAGE, attempts=attempts, tokens_in=tokens_in, tokens_out=tokens_out
    )


# The one function every model call uses.
#   prompt_name    the prompt file to use, such as "explain_ratio"
#   data           what the model may use; it goes into the prompt as JSON
#   output_model   the Pydantic model the answer must match
#   check          a function that gets the answer and returns a list of problems
#   version        a prompt version; without it the highest version is used
#   provider       only given by the routes (from get_provider) and by tests
#   check_result   the result of an attempt whose check found problems:
#                  NUMBER_CHECK_FAILED (explanations) or ANSWER_CHECK_FAILED (answers)
#   token_budget   the most tokens (in and out, all attempts) before no new attempt
#                  starts. It is checked after an attempt, so one attempt can go over it.
#   answer_tokens  the most tokens the model may write (Ollama's num_predict). Without
#                  it, the provider's own limit (MAX_ANSWER_TOKENS) is used.
#   context_tokens the model's context window (Ollama's num_ctx), for a long prompt such
#                  as the review writer's (spec 08a: 8,192). Without it, the provider's
#                  own window (OLLAMA_CONTEXT_TOKENS, 4,096) is used.
#   guard          a function that gets the answer (after the check passed) and returns
#                  the safety rules it broke; problems make the attempt
#                  GUARD_CHECK_FAILED (spec 10a, R9)
#   cache          True to use the answer cache (spec 11b): explanations and answers only
# The 11c model label of a provider ("ollama/llama3.2:3b"), never its URL.
# For a FailoverProvider, the main model it asks first.
def model_label(provider: Provider) -> str:
    main_label = getattr(provider, "main_label", None)
    if isinstance(main_label, str):
        return metrics.metric_model_label(main_label)
    return metrics.metric_model_label(provider_label(provider))


# The result word at the end of a model.generate or model.embed span (spec 11d).
def error_result_word(error: BaseException) -> str:
    if isinstance(error, CaseBudgetExceededError):
        return "case_budget"
    if isinstance(error, ModelQuotaUsedUpError):
        return "model_quota"
    if isinstance(error, ModelOutputError):
        return error.problem
    if isinstance(error, ModelUnavailableError):
        return "unavailable"
    return ERROR


def generate(
    prompt_name: str,
    data: dict,
    output_model: type[BaseModel],
    case_id: str,
    trace_id: str,
    check: Callable | None = None,
    version: int | None = None,
    provider: Provider | None = None,
    check_result: str = NUMBER_CHECK_FAILED,
    token_budget: int | None = None,
    answer_tokens: int | None = None,
    context_tokens: int | None = None,
    guard: Callable | None = None,
    cache: bool = False,
) -> GatewayResult:
    if provider is None:
        provider = get_provider()
    prompt = load_prompt(prompt_name, version)
    start_attributes = {
        "finsight.prompt": prompt.label,
        "finsight.case_id": case_id,
        "finsight.trace_id": trace_id,
        "finsight.model": model_label(provider),
    }
    # One span for the whole call; each attempt is a child span (spec 11d).
    with tracing.span("model.generate", start_attributes) as generate_span:
        try:
            result = generate_in_span(
                prompt, data, output_model, case_id, trace_id, check, provider,
                check_result, token_budget, answer_tokens, context_tokens, guard, cache,
            )  # fmt: skip
        except BaseException as error:
            generate_span.set_attributes(failed_generate_attributes(error))
            raise
        generate_span.set_attributes(generate_attributes(result))
        return result


def generate_attributes(result: GatewayResult) -> dict:
    result_word = OK
    cached_word = "no"
    if result.cached:
        result_word = "cached"
        cached_word = "yes"
    return {
        "finsight.result": result_word,
        "finsight.cached": cached_word,
        "finsight.attempts": result.attempts,
        "finsight.tokens_in": result.tokens_in,
        "finsight.tokens_out": result.tokens_out,
    }


# The gateway's errors carry attempts and tokens; any other error counts 0.
def failed_generate_attributes(error: BaseException) -> dict:
    return {
        "finsight.result": error_result_word(error),
        "finsight.cached": "no",
        "finsight.attempts": getattr(error, "attempts", 0),
        "finsight.tokens_in": getattr(error, "tokens_in", 0),
        "finsight.tokens_out": getattr(error, "tokens_out", 0),
    }


def generate_in_span(
    prompt,
    data: dict,
    output_model: type[BaseModel],
    case_id: str,
    trace_id: str,
    check: Callable | None,
    provider: Provider,
    check_result: str,
    token_budget: int | None,
    answer_tokens: int | None,
    context_tokens: int | None,
    guard: Callable | None,
    cache: bool,
) -> GatewayResult:
    settings = read_settings()
    prompt_text = build_prompt(prompt, data)

    # Spec 11b: the cache is read first, so a cached answer comes even over budget.
    cache_key = None
    if cache and settings.cache_on:
        cache_key = answer_cache.cache_key(
            case_id, prompt.label, prompt_text, output_model, provider,
            answer_tokens, context_tokens,
        )  # fmt: skip
        where = (prompt.label, case_id, trace_id)
        cached = cached_result(cache_key, output_model, check, guard, where)
        if cached is not None:
            log_cache("hit", prompt.label, case_id, trace_id)
            return cached
        log_cache("miss", prompt.label, case_id, trace_id)
    # The prompt for the current attempt. The first attempt uses the plain prompt.
    attempt_prompt = prompt_text

    deadline = now() + settings.deadline_seconds
    tokens_in = 0
    tokens_out = 0
    last_result = None
    attempts_made = 0
    unreadable_attempts = 0

    for number in range(1, MAX_ATTEMPTS + 1):
        # Wait before trying again, but only if there is time left after the wait.
        if number > 1:
            wait_seconds = WAITS_BEFORE_RETRY[number - 2]
            if now() + wait_seconds >= deadline:
                break
            wait(wait_seconds)

        # Each attempt gets its own timeout, but never more than the time left.
        timeout = min(settings.timeout_seconds, deadline - now())
        if timeout <= 0:
            break

        # Spec 11b: no attempt starts once the case has used its daily budget.
        stop_if_over_budget(
            settings.case_daily_token_budget, case_id, attempts_made, tokens_in, tokens_out
        )

        with tracing.span("model.attempt", {"finsight.attempt": number}) as attempt_span:
            started = now()
            attempt = try_once(
                provider,
                attempt_prompt,
                output_model,
                check,
                timeout,
                number,
                check_result,
                answer_tokens,
                context_tokens,
                guard,
            )
            latency_ms = round((now() - started) * 1000)
            log_attempt(attempt, number, prompt.label, provider, latency_ms, case_id, trace_id)
            attempt_span.set_attributes(attempt_attributes(attempt, provider, latency_ms))

        attempts_made = number
        tokens_in = tokens_in + attempt.tokens_in
        tokens_out = tokens_out + attempt.tokens_out
        last_result = attempt.result
        if attempt.result == INVALID_OUTPUT:
            unreadable_attempts = unreadable_attempts + 1
        if settings.case_daily_token_budget is not None:
            answer_cache.add_tokens(case_id, attempt.tokens_in + attempt.tokens_out)

        if attempt.result == OK:
            # Spec 11b: only the main model's answer is kept (never the backup's).
            if cache_key is not None and not attempt.from_backup:
                store_result(cache_key, attempt, prompt.label, settings.cache_ttl_seconds)
                log_cache("stored", prompt.label, case_id, trace_id)
            return GatewayResult(
                output=attempt.output,
                model=attempt.model,
                prompt_version=prompt.label,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                attempts=attempts_made,
                unreadable_attempts=unreadable_attempts,
            )
        if attempt.quota_used_up:
            # The daily quota is used up: the same today, so stop now and say why.
            raise ModelQuotaUsedUpError(
                attempt.detail,
                attempts=attempts_made,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
            )
        if attempt.refused:
            # A 4xx answer would be the same next time, so stop now.
            raise ModelUnavailableError(
                attempt.detail,
                attempts=attempts_made,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
            )

        # The token budget is checked after the attempt: no new attempt starts once
        # the attempts so far used it up.
        if token_budget is not None and tokens_in + tokens_out >= token_budget:
            break

        # Always built from the original prompt, so notes never pile up.
        attempt_prompt = prompt_for_next_attempt(prompt_text, attempt)

    # Out of attempts, time or tokens. Say what the last problem was.
    if last_result in (
        INVALID_OUTPUT,
        NUMBER_CHECK_FAILED,
        ANSWER_CHECK_FAILED,
        GUARD_CHECK_FAILED,
    ):
        raise ModelOutputError(
            last_result, attempts=attempts_made, tokens_in=tokens_in, tokens_out=tokens_out
        )
    raise ModelUnavailableError(
        f"The last attempt ended with: {last_result}",
        attempts=attempts_made,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
    )


# ---------- Embeddings (spec 05) ----------


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]  # one vector of DIMENSIONS numbers per text, in order
    model: str
    tokens_in: int  # all attempts added up


# What happened in one embedding attempt.
@dataclass
class EmbeddingAttempt:
    result: str
    model: str
    vectors: list | None = None
    tokens_in: int = 0
    # A short reason for the log. Never the texts or the vectors.
    detail: str = ""
    # True for a 4xx answer: trying again would not help.
    refused: bool = False
    # The size the model gave, when it was the wrong size.
    wrong_size: int | None = None


def wrong_size_detail(size: int) -> str:
    return f"The embedding model gave {size} numbers; {DIMENSIONS} are needed."


# The largest value pgvector can store: it keeps each number as a 32-bit float.
FLOAT32_MAX = 3.4028234663852886e38


# True if the number is one pgvector can store: a real number (not text),
# not NaN or infinity, and no bigger than FLOAT32_MAX either way.
def storable_number(number) -> bool:
    if isinstance(number, bool):
        return False
    if not isinstance(number, (int, float)):
        return False
    try:
        if not math.isfinite(number):
            return False
        if abs(number) > FLOAT32_MAX:
            return False
    except (OverflowError, TypeError):
        # A whole number too big even for a Python float (like 10**400).
        return False
    return True


# True if every number of the vector can be stored (see storable_number).
def all_finite_numbers(vector: list) -> bool:
    for number in vector:
        if not storable_number(number):
            return False
    return True


def all_zero(vector: list) -> bool:
    for number in vector:
        if number != 0:
            return False
    return True


# Checks the vectors and fills in the attempt's result (spec 05, R6).
# Usable only with one vector per text, each of DIMENSIONS finite numbers no bigger
# than FLOAT32_MAX, not all zero.
def check_vectors(attempt: EmbeddingAttempt, vectors, text_count: int) -> None:
    if not isinstance(vectors, list):
        attempt.result = INVALID_OUTPUT
        attempt.detail = "the vectors are not a list"
        return
    if len(vectors) != text_count:
        attempt.result = INVALID_OUTPUT
        attempt.detail = f"{len(vectors)} vectors for {text_count} texts"
        return
    for vector in vectors:
        if not isinstance(vector, list):
            attempt.result = INVALID_OUTPUT
            attempt.detail = "a vector is not a list"
            return
        if len(vector) != DIMENSIONS:
            attempt.result = WRONG_SIZE
            attempt.detail = wrong_size_detail(len(vector))
            attempt.wrong_size = len(vector)
            return
        if not all_finite_numbers(vector):
            attempt.result = INVALID_OUTPUT
            attempt.detail = "a vector has a value that is not a finite number of float32 size"
            return
        if all_zero(vector):
            attempt.result = INVALID_OUTPUT
            attempt.detail = "a vector is all zeros"
            return
    attempt.vectors = vectors


# One embedding attempt: ask the provider, then check the vectors.
def try_embed_once(
    provider: Embedder, texts: list[str], purpose: str, timeout: float
) -> EmbeddingAttempt:
    try:
        answer = provider.embed(texts, purpose, timeout)
    except ProviderTimeout:
        return EmbeddingAttempt(TIMEOUT, provider.model, detail=f"no answer within {timeout:.1f} s")
    except ProviderUnavailable as error:
        return EmbeddingAttempt(ERROR, provider.model, detail=str(error))
    except ProviderRefused as error:
        return EmbeddingAttempt(ERROR, provider.model, detail=str(error), refused=True)
    except Exception as error:
        # Anything else the provider raised: a bug or an error it did not expect.
        # It is logged and retried like a model that is down, so a route answers
        # 503 (never 500). Only the type is named: its message could hold text.
        detail = f"unexpected error: {type(error).__name__}"
        return EmbeddingAttempt(ERROR, provider.model, detail=detail)

    attempt = EmbeddingAttempt(OK, answer.model, tokens_in=answer.tokens_in)
    check_vectors(attempt, answer.vectors, len(texts))
    return attempt


# The prefix's name for the log: "search_document: " becomes "search_document",
# and no prefix becomes "none". A change of prefix then shows like a prompt version.
def prefix_name(prefix: str) -> str:
    name = prefix.strip().removesuffix(":")
    if name == "":
        return "none"
    return name


def log_embedding_attempt(
    attempt: EmbeddingAttempt,
    number: int,
    purpose: str,
    provider: Embedder,
    text_count: int,
    latency_ms: int,
    case_id: str,
    trace_id: str,
) -> None:
    logger.info(
        "embedding call: purpose=%s provider=%s model=%s input_prefix=%s inputs=%d "
        "tokens_in=%d latency_ms=%d cost=0 case_id=%s trace_id=%s attempt=%d "
        "result=%s detail=%s",
        purpose,
        provider.name,
        attempt.model,
        prefix_name(provider.input_prefix(purpose)),
        text_count,
        attempt.tokens_in,
        latency_ms,
        case_id,
        trace_id,
        number,
        attempt.result,
        attempt.detail,
    )


# Turns up to MOST_TEXTS_PER_CALL texts into vectors.
#   purpose           "document" (pieces to store) or "query" (a question)
#   case_id           for the log line
#   trace_id          the request's trace id, or the index job's arq job id
#   deadline_seconds  the most the whole call may take, all attempts together
#   provider          only given by routes (from get_embedder), jobs and tests
# At most 3 attempts, with waits of 1 s and 2 s. A refused request (4xx) and a
# wrong vector size are not retried: the same request would give the same answer.
def embed_texts(
    texts: list[str],
    purpose: str,
    case_id: str,
    trace_id: str,
    deadline_seconds: float,
    provider: Embedder | None = None,
) -> EmbeddingResult:
    if purpose not in EMBEDDING_PURPOSES:
        raise ValueError(f"The purpose must be one of {', '.join(EMBEDDING_PURPOSES)}.")
    if len(texts) > MOST_TEXTS_PER_CALL:
        raise ValueError(f"At most {MOST_TEXTS_PER_CALL} texts per call, not {len(texts)}.")
    if provider is None:
        provider = get_embedder()
    start_attributes = {
        "finsight.purpose": purpose,
        "finsight.model": model_label(provider),
        "finsight.inputs": len(texts),
    }
    with tracing.span("model.embed", start_attributes) as embed_span:
        try:
            result = embed_in_span(texts, purpose, case_id, trace_id, deadline_seconds, provider)
        except BaseException as error:
            embed_span.set_attributes({"finsight.result": error_result_word(error)})
            raise
        embed_span.set_attributes({"finsight.result": OK})
        return result


def embed_in_span(
    texts: list[str],
    purpose: str,
    case_id: str,
    trace_id: str,
    deadline_seconds: float,
    provider: Embedder,
) -> EmbeddingResult:
    # Nothing to embed: no need to ask the model.
    if len(texts) == 0:
        return EmbeddingResult(vectors=[], model=provider.model, tokens_in=0)
    settings = read_settings()

    deadline = now() + deadline_seconds
    tokens_in = 0
    last_result = None

    for number in range(1, MAX_ATTEMPTS + 1):
        # Wait before trying again, but only if there is time left after the wait.
        if number > 1:
            wait_seconds = WAITS_BEFORE_RETRY[number - 2]
            if now() + wait_seconds >= deadline:
                break
            wait(wait_seconds)

        # Each attempt gets its own timeout, but never more than the time left.
        timeout = min(settings.embed_timeout_seconds, deadline - now())
        if timeout <= 0:
            break

        started = now()
        attempt = try_embed_once(provider, texts, purpose, timeout)
        latency_ms = round((now() - started) * 1000)
        log_embedding_attempt(
            attempt, number, purpose, provider, len(texts), latency_ms, case_id, trace_id
        )

        tokens_in = tokens_in + attempt.tokens_in
        last_result = attempt.result

        if attempt.result == OK:
            return EmbeddingResult(vectors=attempt.vectors, model=attempt.model, tokens_in=tokens_in)
        if attempt.result == WRONG_SIZE:
            # The same model always gives the same size, so stop now.
            raise ModelOutputError(WRONG_SIZE, detail=attempt.detail, size=attempt.wrong_size)
        if attempt.refused:
            # A 4xx answer would be the same next time, so stop now.
            raise ModelUnavailableError(attempt.detail)

    # Out of attempts or out of time. Say what the last problem was.
    if last_result == INVALID_OUTPUT:
        raise ModelOutputError(INVALID_OUTPUT)
    raise ModelUnavailableError(f"The last attempt ended with: {last_result}")


# ---------- Reranking (spec 06b, R2) ----------

# The result word of a rerank call that raised an error.
FAILED = "failed"
# Each passage is cut to this many characters before it is scored. The model also cuts
# each question and passage pair at its own 512 tokens.
MOST_RERANK_PASSAGE_CHARACTERS = 2000

# One pool of worker threads for every rerank call of this process. Never used as a
# `with` block: that would wait for a slow thread and undo the time limit.
RERANK_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="rerank"
)

# Calls that ran past their time limit and are still running in the pool. While one
# runs, new calls fail at once instead of waiting behind it (a hung model would
# otherwise make every later search wait the whole time limit).
OVERDUE_RERANK_CALLS = set()
OVERDUE_LOCK = threading.Lock()
EARLIER_CALL_RUNNING = "earlier_call_still_running"


def overdue_call_running() -> bool:
    with OVERDUE_LOCK:
        return len(OVERDUE_RERANK_CALLS) > 0


# Remembers a call that ran past its time limit until its thread ends.
def remember_overdue(future: concurrent.futures.Future) -> None:
    with OVERDUE_LOCK:
        OVERDUE_RERANK_CALLS.add(future)
    future.add_done_callback(forget_overdue)


def forget_overdue(future: concurrent.futures.Future) -> None:
    with OVERDUE_LOCK:
        OVERDUE_RERANK_CALLS.discard(future)


@dataclass
class RerankResult:
    scores: list[float]  # one score per passage, in the passages' order
    model: str
    latency_ms: int


# A usable score: an int or a float (not a bool, which is a kind of int), and finite.
def usable_score(score) -> bool:
    if isinstance(score, bool):
        return False
    if not isinstance(score, (int, float)):
        return False
    try:
        return math.isfinite(score)
    except OverflowError:
        # A whole number too big even for a Python float (like 10**400).
        return False


# The reason the scores cannot be used, or "" when they can: one usable score per passage.
def scores_problem(scores, passage_count: int) -> str:
    if not isinstance(scores, list):
        return "the scores are not a list"
    if len(scores) != passage_count:
        return f"{len(scores)} scores for {passage_count} passages"
    for score in scores:
        if not usable_score(score):
            return "a score is not a finite number"
    return ""


# The passages as the reranker gets them: each cut to MOST_RERANK_PASSAGE_CHARACTERS.
def cut_passages(passages: list[str]) -> list[str]:
    cut = []
    for passage in passages:
        cut.append(passage[:MOST_RERANK_PASSAGE_CHARACTERS])
    return cut


# One log line per rerank call. Never the question, a passage or an error's message.
def log_rerank_call(
    provider: Reranker,
    passage_count: int,
    latency_ms: int,
    case_id: str,
    trace_id: str,
    result: str,
    detail: str,
) -> None:
    logger.info(
        "rerank call: provider=%s model=%s inputs=%d tokens_in=0 latency_ms=%d cost=0 "
        "case_id=%s trace_id=%s result=%s detail=%s",
        provider.name,
        provider.model,
        passage_count,
        latency_ms,
        case_id,
        trace_id,
        result,
        detail,
    )


# The detail for the log when the provider raised: a ProviderUnavailable message is
# written by providers.py and names only an error type; anything else is named by its
# type alone, because its message could hold the texts.
def error_detail(error: Exception) -> str:
    if isinstance(error, ProviderUnavailable):
        return str(error)
    return type(error).__name__


# Scores how well each passage answers the question (spec 06b, R2).
#   passages  at most RERANK_CANDIDATES texts; each is cut to 2,000 characters
#   case_id   for the log line
#   trace_id  the request's trace id
#   provider  only given by tests; else the reranker the settings choose
# One attempt, no retry: the same input gives the same scores. Raises
# ModelUnavailableError (an error or no answer within RERANK_TIMEOUT_SECONDS) or
# ModelOutputError (the scores cannot be used).
def rerank_scores(
    question: str,
    passages: list[str],
    *,
    case_id: str,
    trace_id: str,
    provider: Reranker | None = None,
) -> RerankResult:
    settings = read_settings()
    if len(passages) > settings.rerank_candidates:
        raise ValueError(
            f"At most {settings.rerank_candidates} passages per call, not {len(passages)}."
        )
    if provider is None:
        provider = get_reranker()
    if provider is None:
        raise ValueError("No reranker is chosen (RERANKER is none).")
    # Nothing to score: no need to ask the reranker.
    if len(passages) == 0:
        return RerankResult(scores=[], model=provider.model, latency_ms=0)

    texts = cut_passages(passages)
    timeout = settings.rerank_timeout_seconds
    if overdue_call_running():
        log_rerank_call(provider, len(texts), 0, case_id, trace_id, FAILED, EARLIER_CALL_RUNNING)
        raise ModelUnavailableError("The reranker is still busy with an earlier call.")
    started = now()
    future = RERANK_POOL.submit(provider.scores, question, texts)
    try:
        scores = future.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        # The thread goes on, but its late result is thrown away. Until it ends, new
        # calls fail at once.
        if not future.cancel():
            remember_overdue(future)
        latency_ms = round((now() - started) * 1000)
        detail = f"no_answer_within_{timeout:.1f}s"
        log_rerank_call(provider, len(texts), latency_ms, case_id, trace_id, TIMEOUT, detail)
        raise ModelUnavailableError(f"The reranker gave no answer within {timeout:.1f} s.") from None
    except Exception as error:
        # The last catch: any error of the provider, a bug included.
        latency_ms = round((now() - started) * 1000)
        detail = error_detail(error)
        log_rerank_call(provider, len(texts), latency_ms, case_id, trace_id, FAILED, detail)
        raise ModelUnavailableError(f"The reranker failed: {detail}") from None
    latency_ms = round((now() - started) * 1000)

    problem = scores_problem(scores, len(texts))
    if problem != "":
        log_rerank_call(
            provider, len(texts), latency_ms, case_id, trace_id, INVALID_OUTPUT, problem
        )
        raise ModelOutputError(INVALID_OUTPUT, detail=problem)

    log_rerank_call(provider, len(texts), latency_ms, case_id, trace_id, OK, "")
    return RerankResult(scores=scores, model=provider.model, latency_ms=latency_ms)
