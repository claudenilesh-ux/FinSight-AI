# Tests for the gateway: one budget of 3 attempts and 60 seconds per call,
# validated JSON output, the check, and one log line per attempt.
# A fake clock replaces real waiting, so these tests run in a moment.

import logging

import pytest

import ai.gateway
from ai.explanations import ExplanationOutput
from ai.gateway import ModelOutputError, ModelUnavailableError, generate
from ai.providers import (
    Provider,
    ProviderAnswer,
    ProviderRefused,
    ProviderTimeout,
    ProviderUnavailable,
)

DATA = {"company_name": "Dubai Star Trading LLC", "value": "2.33 times"}
GOOD = '{"explanation": "The current ratio is 2.33 times."}'


class FakeClock:
    def __init__(self):
        self.time = 0.0
        self.waits = []

    def now(self) -> float:
        return self.time

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.time = self.time + seconds


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(ai.gateway, "now", fake.now)
    monkeypatch.setattr(ai.gateway, "wait", fake.wait)
    return fake


class ScriptedProvider(Provider):
    """Gives the planned answers in order. A step is (seconds it takes, answer).
    The answer is the model's text, or an exception to raise."""

    name = "scripted"
    model = "scripted-model"

    def __init__(self, clock: FakeClock, steps: list):
        self.clock = clock
        self.steps = steps
        self.timeouts = []
        self.prompts = []
        self.attempts = []

    def complete(
        self, prompt: str, schema: dict, timeout: float, attempt: int = 1
    ) -> ProviderAnswer:
        self.timeouts.append(timeout)
        self.prompts.append(prompt)
        self.attempts.append(attempt)
        seconds, answer = self.steps[len(self.timeouts) - 1]
        self.clock.time = self.clock.time + seconds
        if isinstance(answer, Exception):
            raise answer
        return ProviderAnswer(text=answer, tokens_in=100, tokens_out=10, model=self.model)


def run(provider, check=None):
    return generate(
        "explain_ratio", DATA, ExplanationOutput, "case-1", "trace-1",
        check=check, provider=provider,
    )  # fmt: skip


def no_problems(output):
    return []


def always_a_problem(output):
    return ["9999"]


# ---------- Success ----------


def test_good_answer_on_the_first_attempt(clock):
    provider = ScriptedProvider(clock, [(2, GOOD)])
    result = run(provider, check=no_problems)
    assert result.output.explanation == "The current ratio is 2.33 times."
    assert result.model == "scripted-model"
    assert result.prompt_version == "explain_ratio v1"
    assert result.tokens_in == 100
    assert result.tokens_out == 10
    assert provider.timeouts == [30]
    assert clock.waits == []


def test_tokens_of_all_attempts_are_added_up(clock):
    provider = ScriptedProvider(clock, [(1, "not json"), (1, GOOD)])
    result = run(provider)
    assert result.tokens_in == 200
    assert result.tokens_out == 20


def test_the_prompt_version_can_be_chosen(clock):
    provider = ScriptedProvider(clock, [(1, GOOD)])
    result = generate(
        "explain_ratio", DATA, ExplanationOutput, "case-1", "trace-1",
        version=1, provider=provider,
    )  # fmt: skip
    assert result.prompt_version == "explain_ratio v1"


# ---------- Output that is not valid ----------


@pytest.mark.parametrize(
    "text",
    [
        'Here it is: {"explanation": "Fine."}',  # text around the JSON
        '```json\n{"explanation": "Fine."}\n```',  # a code block
        '{"text": "Fine."}',  # the wrong shape
        '{"explanation": "Fine.", "extra": 1}',  # an extra field
        '{"explanation": ""}',  # empty
        '{"explanation": "' + "a" * 601 + '"}',  # one character too long
    ],
)
def test_invalid_output_is_retried_then_fails(clock, text):
    provider = ScriptedProvider(clock, [(1, text), (1, text), (1, text)])
    with pytest.raises(ModelOutputError) as raised:
        run(provider)
    assert raised.value.problem == "invalid_output"
    assert len(provider.timeouts) == 3
    assert clock.waits == [1, 2]


def test_600_characters_are_allowed(clock):
    text = '{"explanation": "' + "a" * 600 + '"}'
    result = run(ScriptedProvider(clock, [(1, text)]))
    assert len(result.output.explanation) == 600


def test_invalid_output_then_good_answer(clock):
    provider = ScriptedProvider(clock, [(1, "not json"), (1, GOOD)])
    assert run(provider).output.explanation.startswith("The current ratio")
    assert clock.waits == [1]


# ---------- The check ----------


def test_failed_check_uses_an_attempt(clock):
    calls = []

    def fails_once(output):
        calls.append(output)
        if len(calls) == 1:
            return ["9999"]
        return []

    provider = ScriptedProvider(clock, [(1, GOOD), (1, GOOD)])
    run(provider, check=fails_once)
    assert len(provider.timeouts) == 2


def test_check_that_always_fails(clock):
    provider = ScriptedProvider(clock, [(1, GOOD), (1, GOOD), (1, GOOD)])
    with pytest.raises(ModelOutputError) as raised:
        run(provider, check=always_a_problem)
    assert raised.value.problem == "number_check_failed"
    assert len(provider.timeouts) == 3


# The last problem decides the error: here the output was fine but the model then failed.
def test_last_problem_decides_the_error(clock):
    steps = [(1, "not json"), (1, GOOD), (1, ProviderUnavailable("down"))]
    with pytest.raises(ModelUnavailableError):
        run(ScriptedProvider(clock, steps), check=always_a_problem)

    clock.time = 0
    steps = [(1, ProviderTimeout("slow")), (1, ProviderUnavailable("down")), (1, "not json")]
    with pytest.raises(ModelOutputError) as raised:
        run(ScriptedProvider(clock, steps))
    assert raised.value.problem == "invalid_output"


# ---------- The repair note on a retry ----------

INVALID_NOTE = (
    "Your last answer could not be used: it was not valid JSON of the right shape. "
    "Answer again with only the JSON, and use only numbers from the data."
)
CHECK_NOTE = (
    "Your last answer could not be used: it contained numbers that are not in the data: "
    "9999, 880k. Answer again with only the JSON, and use only numbers from the data."
)


def test_first_attempt_gets_the_plain_prompt(clock):
    provider = ScriptedProvider(clock, [(1, GOOD)])
    run(provider)
    assert "could not be used" not in provider.prompts[0]
    assert provider.prompts[0].rstrip().endswith("</data>")
    assert provider.attempts == [1]


def test_invalid_output_retry_gets_a_note(clock):
    provider = ScriptedProvider(clock, [(1, "not json"), (1, GOOD)])
    run(provider)
    assert provider.prompts[1] == provider.prompts[0] + "\n" + INVALID_NOTE + "\n"
    assert provider.attempts == [1, 2]


# A too long answer gets a note that names the limit from the output model.
def test_too_long_retry_gets_a_note_with_the_limit(clock):
    too_long = '{"explanation": "' + "a" * 601 + '"}'
    provider = ScriptedProvider(clock, [(1, too_long), (1, GOOD)])
    run(provider)
    note = provider.prompts[1][len(provider.prompts[0]) :]
    assert "it was longer than 600 characters" in note
    assert "not valid JSON" not in note


# Too long and another problem at once: the general note, since the length is not all.
def test_too_long_with_another_problem_gets_the_general_note(clock):
    text = '{"explanation": "' + "a" * 601 + '", "extra": 1}'
    provider = ScriptedProvider(clock, [(1, text), (1, GOOD)])
    run(provider)
    assert provider.prompts[1] == provider.prompts[0] + "\n" + INVALID_NOTE + "\n"


def test_failed_check_retry_gets_a_note_with_the_numbers(clock):
    calls = []

    def fails_once(output):
        calls.append(output)
        if len(calls) == 1:
            return ["9999", "880k"]
        return []

    provider = ScriptedProvider(clock, [(1, GOOD), (1, GOOD)])
    run(provider, check=fails_once)
    assert provider.prompts[1] == provider.prompts[0] + "\n" + CHECK_NOTE + "\n"


# Each note replaces the last one, so the third prompt has one note, not two.
def test_notes_do_not_pile_up(clock):
    provider = ScriptedProvider(clock, [(1, "not json"), (1, "not json"), (1, GOOD)])
    run(provider)
    assert provider.prompts[2] == provider.prompts[1]
    assert provider.prompts[2].count("could not be used") == 1
    assert provider.attempts == [1, 2, 3]


@pytest.mark.parametrize("error", [ProviderTimeout("slow"), ProviderUnavailable("down")])
def test_timeout_or_error_retry_gets_the_plain_prompt(clock, error):
    provider = ScriptedProvider(clock, [(1, error), (1, GOOD)])
    run(provider)
    assert provider.prompts[1] == provider.prompts[0]
    assert provider.attempts == [1, 2]


# After a bad answer then a timeout, the 3rd attempt has no note: the timeout says nothing
# about the answer, and the note only ever describes the attempt just before.
def test_note_only_describes_the_attempt_just_before(clock):
    steps = [(1, "not json"), (1, ProviderTimeout("slow")), (1, GOOD)]
    provider = ScriptedProvider(clock, steps)
    run(provider)
    assert "could not be used" in provider.prompts[1]
    assert provider.prompts[2] == provider.prompts[0]


# ---------- The model cannot be reached ----------


@pytest.mark.parametrize("error", [ProviderTimeout("slow"), ProviderUnavailable("down")])
def test_timeouts_and_server_errors_are_retried(clock, error):
    provider = ScriptedProvider(clock, [(1, error), (1, error), (1, error)])
    with pytest.raises(ModelUnavailableError):
        run(provider)
    assert len(provider.timeouts) == 3
    assert clock.waits == [1, 2]


def test_error_then_good_answer(clock):
    provider = ScriptedProvider(clock, [(1, ProviderUnavailable("down")), (1, GOOD)])
    assert run(provider).output.explanation.startswith("The current ratio")


def test_4xx_is_not_retried(clock):
    provider = ScriptedProvider(clock, [(0, ProviderRefused("404 model not found"))])
    with pytest.raises(ModelUnavailableError, match="404 model not found"):
        run(provider)
    assert len(provider.timeouts) == 1
    assert clock.waits == []


# ---------- One deadline for the whole call ----------


# 30 s, wait 1 s, then only 29 s are left, so the 2nd attempt gets 29 s.
# At 60 s the deadline has passed: no third attempt.
def test_deadline_runs_out_during_the_second_attempt(clock):
    timeout = ProviderTimeout("slow")
    provider = ScriptedProvider(clock, [(30, timeout), (29, timeout), (1, GOOD)])
    with pytest.raises(ModelUnavailableError):
        run(provider)
    assert provider.timeouts == [30, 29]
    assert clock.waits == [1]


# With 59.5 s used, a wait of 1 s would pass the deadline, so there is no 2nd attempt.
def test_no_wait_that_would_pass_the_deadline(clock):
    provider = ScriptedProvider(clock, [(59.5, "not json"), (1, GOOD)])
    with pytest.raises(ModelOutputError):
        run(provider)
    assert provider.timeouts == [30]
    assert clock.waits == []


# A real wait can take a little longer than asked. If it passes the deadline,
# there is no time left for another attempt.
def test_no_attempt_when_the_wait_ran_past_the_deadline(clock, monkeypatch):
    def slow_wait(seconds):
        clock.waits.append(seconds)
        clock.time = clock.time + seconds + 1

    monkeypatch.setattr(ai.gateway, "wait", slow_wait)
    provider = ScriptedProvider(clock, [(58.5, "not json"), (1, GOOD)])
    with pytest.raises(ModelOutputError):
        run(provider)
    # 58.5 s + a wait of 1 s that took 2 s: past 60 s, so no second attempt.
    assert provider.timeouts == [30]
    assert clock.waits == [1]


def test_the_settings_set_the_limits(clock, monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "8")
    timeout = ProviderTimeout("slow")
    provider = ScriptedProvider(clock, [(5, timeout), (2, timeout), (1, GOOD)])
    with pytest.raises(ModelUnavailableError):
        run(provider)
    # 5 s, wait 1 s, then 2 s left; the wait of 2 s would reach the deadline.
    assert provider.timeouts == [5, 2]


# ---------- Logging ----------


def test_every_attempt_is_logged_without_the_text(clock, caplog):
    secret_text = "The current ratio is 2.33 times, a secret sentence."
    steps = [
        (0.25, ProviderTimeout("slow")),
        (1, "not json " + secret_text),
        (1, '{"explanation": "' + secret_text + '"}'),
        (1, '{"explanation": "' + secret_text + '"}'),
    ]
    calls = []

    def fails_once(output):
        calls.append(output)
        if len(calls) == 1:
            return ["9999"]
        return []

    # Four steps, but only three attempts: the 4th is never used.
    caplog.set_level(logging.INFO, logger="ai.gateway")
    with pytest.raises(ModelOutputError):
        run(ScriptedProvider(clock, steps), check=fails_once)

    lines = []
    for record in caplog.records:
        lines.append(record.getMessage())
    assert len(lines) == 3
    for line in lines:
        assert "prompt=explain_ratio v1" in line
        assert "provider=scripted model=scripted-model" in line
        assert "cost=0 case_id=case-1 trace_id=trace-1" in line
        # Neither the prompt nor the model's text is ever logged, nor the repair note.
        assert "secret" not in line
        assert "Dubai Star" not in line
        assert "could not be used" not in line
    assert "attempt=1 result=timeout" in lines[0]
    assert "latency_ms=250" in lines[0]
    assert "tokens_in=0 tokens_out=0" in lines[0]
    assert "attempt=2 result=invalid_output" in lines[1]
    assert "tokens_in=100 tokens_out=10" in lines[1]
    assert "attempt=3 result=number_check_failed" in lines[2]
    # The log names the number that was not allowed.
    assert "not in the data: 9999" in lines[2]


def test_ok_is_logged(clock, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    run(ScriptedProvider(clock, [(1, GOOD)]))
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.INFO
    assert "attempt=1 result=ok" in caplog.records[0].getMessage()


def test_refused_request_is_logged_with_its_reason(clock, caplog):
    caplog.set_level(logging.INFO, logger="ai.gateway")
    refused = ProviderRefused("Ollama answered 404: model 'llama3.2:3b' not found")
    with pytest.raises(ModelUnavailableError):
        run(ScriptedProvider(clock, [(0, refused)]))
    message = caplog.records[0].getMessage()
    assert "result=error" in message
    assert "not found" in message
