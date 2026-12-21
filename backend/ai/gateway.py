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

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from ai.prompts import build_prompt, load_prompt
from ai.providers import (
    Provider,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
    get_provider,
)
from ai.settings import read_settings

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
# Seconds to wait before the 2nd and the 3rd attempt.
WAITS_BEFORE_RETRY = [1, 2]

# The results an attempt can have, as written in the log.
OK = "ok"
INVALID_OUTPUT = "invalid_output"
NUMBER_CHECK_FAILED = "number_check_failed"
TIMEOUT = "timeout"
ERROR = "error"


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


class ModelOutputError(Exception):
    """The model answered, but no answer was usable.
    problem is INVALID_OUTPUT (wrong shape) or NUMBER_CHECK_FAILED (the check failed)."""

    def __init__(self, problem: str):
        super().__init__(f"The model did not give a usable answer: {problem}")
        self.problem = problem


class ModelUnavailableError(Exception):
    """The model could not be reached, was too slow, or refused the request."""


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
    # The numbers that failed the check, as the model wrote them.
    bad_numbers: list[str] | None = None
    # The most characters allowed, when the answer was too long. None otherwise.
    too_long_limit: int | None = None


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


# One attempt: ask the provider, then check the answer.
def try_once(
    provider: Provider,
    prompt_text: str,
    output_model: type[BaseModel],
    check: Callable | None,
    timeout: float,
    number: int,
) -> Attempt:
    schema = output_model.model_json_schema()
    try:
        answer = provider.complete(prompt_text, schema, timeout, number)
    except ProviderTimeout:
        return Attempt(TIMEOUT, provider.model, detail=f"no answer within {timeout:.1f} s")
    except ProviderUnavailable as error:
        return Attempt(ERROR, provider.model, detail=str(error))
    except ProviderRefused as error:
        return Attempt(ERROR, provider.model, detail=str(error), refused=True)

    attempt = Attempt(OK, answer.model, tokens_in=answer.tokens_in, tokens_out=answer.tokens_out)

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
        if problems:
            # The problems name the numbers that are not allowed, never the text.
            attempt.result = NUMBER_CHECK_FAILED
            attempt.detail = "not in the data: " + ", ".join(problems)
            attempt.bad_numbers = problems
            return attempt

    attempt.output = output
    return attempt


# The note added to the prompt after a bad answer. It holds no document text:
# only a fixed sentence, the length limit after a too long answer, and, after a
# failed check, the numbers the model invented.
# After a timeout or an error there is no note: the answer was not wrong, it was missing.
def repair_note(attempt: Attempt) -> str:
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


def log_attempt(
    attempt: Attempt,
    number: int,
    prompt_label: str,
    provider: Provider,
    latency_ms: int,
    case_id: str,
    trace_id: str,
) -> None:
    logger.info(
        "model call: prompt=%s provider=%s model=%s tokens_in=%d tokens_out=%d "
        "latency_ms=%d cost=0 case_id=%s trace_id=%s attempt=%d result=%s detail=%s",
        prompt_label,
        provider.name,
        attempt.model,
        attempt.tokens_in,
        attempt.tokens_out,
        latency_ms,
        case_id,
        trace_id,
        number,
        attempt.result,
        attempt.detail,
    )


# The one function every model call uses.
#   prompt_name    the prompt file to use, such as "explain_ratio"
#   data           what the model may use; it goes into the prompt as JSON
#   output_model   the Pydantic model the answer must match
#   check          a function that gets the answer and returns a list of problems
#   version        a prompt version; without it the highest version is used
#   provider       only given by the routes (from get_provider) and by tests
def generate(
    prompt_name: str,
    data: dict,
    output_model: type[BaseModel],
    case_id: str,
    trace_id: str,
    check: Callable | None = None,
    version: int | None = None,
    provider: Provider | None = None,
) -> GatewayResult:
    if provider is None:
        provider = get_provider()
    settings = read_settings()
    prompt = load_prompt(prompt_name, version)
    prompt_text = build_prompt(prompt, data)
    # The prompt for the current attempt. The first attempt uses the plain prompt.
    attempt_prompt = prompt_text

    deadline = now() + settings.deadline_seconds
    tokens_in = 0
    tokens_out = 0
    last_result = None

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

        started = now()
        attempt = try_once(provider, attempt_prompt, output_model, check, timeout, number)
        latency_ms = round((now() - started) * 1000)
        log_attempt(attempt, number, prompt.label, provider, latency_ms, case_id, trace_id)

        tokens_in = tokens_in + attempt.tokens_in
        tokens_out = tokens_out + attempt.tokens_out
        last_result = attempt.result

        if attempt.result == OK:
            return GatewayResult(
                output=attempt.output,
                model=attempt.model,
                prompt_version=prompt.label,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
            )
        if attempt.refused:
            # A 4xx answer would be the same next time, so stop now.
            raise ModelUnavailableError(attempt.detail)

        # Always built from the original prompt, so notes never pile up.
        attempt_prompt = prompt_for_next_attempt(prompt_text, attempt)

    # Out of attempts or out of time. Say what the last problem was.
    if last_result in (INVALID_OUTPUT, NUMBER_CHECK_FAILED):
        raise ModelOutputError(last_result)
    raise ModelUnavailableError(f"The last attempt ended with: {last_result}")
