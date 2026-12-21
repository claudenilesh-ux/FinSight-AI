# The language models we can talk to, behind one small interface.
#
# A provider has one method: complete(prompt, schema, timeout, attempt). It sends the
# prompt, waits at most `timeout` seconds and returns the model's raw text with token
# counts. `attempt` is 1 for the first try, 2 or 3 for a retry (spec 03, R6).
# It does not check the text: gateway.py does that.
#
# Two providers:
#   MockProvider    no network, always the same answer. The default, and used by all tests.
#   OllamaProvider  a free model running on this computer through Ollama.
#
# This is the only file under backend/ that may import an HTTP client for models.

import json
import time
from dataclasses import dataclass
from decimal import Decimal

import httpx2

from ai.number_check import find_numbers
from ai.prompts import data_as_json
from ai.settings import read_settings

# The most tokens a model may write in one answer (spec 03, R6).
MAX_ANSWER_TOKENS = 300

# Ollama settings (spec 03, R6). The first attempt is as repeatable as possible.
# A retry gets a little randomness and its own seed, so it can give a different
# answer than the one that failed, but the same retry still gives the same answer.
FIRST_TEMPERATURE = 0
RETRY_TEMPERATURE = 0.3
FIRST_SEED = 42


@dataclass
class ProviderAnswer:
    text: str
    tokens_in: int
    tokens_out: int
    model: str


class ProviderTimeout(Exception):
    """The model did not answer in time. Worth another try."""


class ProviderUnavailable(Exception):
    """The model could not be reached, or its server failed (5xx). Worth another try."""


class ProviderRefused(Exception):
    """The model's server said the request is wrong (4xx), for example an unknown model.
    Trying again would give the same answer, so it is not retried."""


class Provider:
    name = "provider"
    model = "unknown"

    def complete(
        self, prompt: str, schema: dict, timeout: float, attempt: int = 1
    ) -> ProviderAnswer:
        raise NotImplementedError


# ---------- The mock ----------


# The data the gateway put between <data> and </data>, as a dictionary.
# json.loads turns \u003c back into "<", so the mock sees the real company name.
def read_data_from_prompt(prompt: str) -> dict:
    start = prompt.rfind("<data>\n") + len("<data>\n")
    end = prompt.rfind("\n</data>")
    return json.loads(prompt[start:end])


# The first number from 9999 upwards that is not in the data, so it is surely invented.
def number_not_in(data: dict) -> int:
    numbers_in_data = find_numbers(data_as_json(data))
    number = 9999
    while Decimal(number) in numbers_in_data:
        number = number + 1
    return number


# A short explanation that uses only the numbers in the data.
def mock_sentence(data: dict) -> str:
    ratio_words = data["ratio"].replace("_", " ")
    sentence = f"{data['company_name']} has a {ratio_words} of {data['value']}"
    limit = data.get("limit")
    if limit:
        # "At least 1.20 times" becomes "at least 1.20 times" in the middle of a sentence.
        sentence = sentence + f", against a sample limit of {limit[0].lower()}{limit[1:]}"
    # The result against the limit comes from Python; the mock only repeats it.
    result = data.get("result_against_limit")
    if result:
        sentence = sentence + f", so the result is: {result}"
    sentence = sentence + f". This answers the question: {data['question']}"
    return sentence


# Never more than MAX_ANSWER_TOKENS words, like a real model with num_predict.
def cut_to_word_limit(text: str) -> str:
    words = text.split()
    if len(words) <= MAX_ANSWER_TOKENS:
        return text
    return " ".join(words[:MAX_ANSWER_TOKENS])


class MockProvider(Provider):
    """A pretend model. Each mode tests one way a real model can behave:
    normal         a correct answer, built only from the numbers in the data
    broken_json    text around the JSON, which is invalid output
    invent_number  a correct answer plus a number that is not in the data
    slow           no answer within the timeout
    """

    name = "mock"
    model = "mock"

    def __init__(self, mode: str = "normal"):
        self.mode = mode
        # Every prompt the mock received, so tests can check what was sent.
        self.prompts_received = []

    # The mock ignores `attempt`: every attempt gets the same kind of answer.
    # So in invent_number mode it invents a number every time, and the answer is withheld.
    def complete(
        self, prompt: str, schema: dict, timeout: float, attempt: int = 1
    ) -> ProviderAnswer:
        self.prompts_received.append(prompt)

        if self.mode == "slow":
            # Wait the whole timeout, then give up, as a real HTTP client would.
            time.sleep(timeout)
            raise ProviderTimeout(f"The mock did not answer within {timeout} seconds.")

        data = read_data_from_prompt(prompt)
        explanation = mock_sentence(data)
        if self.mode == "invent_number":
            explanation = explanation + f" It grew by {number_not_in(data)} last year."
        explanation = cut_to_word_limit(explanation)

        text = json.dumps({"explanation": explanation})
        if self.mode == "broken_json":
            text = "Sure! Here is the answer: " + text

        return ProviderAnswer(
            text=text,
            tokens_in=len(prompt.split()),
            tokens_out=len(explanation.split()),
            model=self.model,
        )


# ---------- Ollama ----------


class OllamaProvider(Provider):
    """A free local model through the Ollama HTTP API (https://ollama.com)."""

    name = "ollama"

    # transport is only given by tests, to answer without a real Ollama server.
    def __init__(self, url: str, model: str, transport: httpx2.BaseTransport | None = None):
        self.url = url.rstrip("/")
        self.model = model
        self.transport = transport

    def request_body(self, prompt: str, schema: dict, attempt: int = 1) -> dict:
        if attempt == 1:
            temperature = FIRST_TEMPERATURE
            seed = FIRST_SEED
        else:
            # Attempt 2 uses seed 44, attempt 3 uses seed 45.
            temperature = RETRY_TEMPERATURE
            seed = FIRST_SEED + attempt
        return {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            # Ollama makes the model answer JSON that matches this schema.
            "format": schema,
            "options": {
                # A fixed seed: the same question and attempt give the same answer.
                "temperature": temperature,
                "seed": seed,
                "num_predict": MAX_ANSWER_TOKENS,
            },
        }

    def complete(
        self, prompt: str, schema: dict, timeout: float, attempt: int = 1
    ) -> ProviderAnswer:
        body = self.request_body(prompt, schema, attempt)
        try:
            with httpx2.Client(timeout=timeout, transport=self.transport) as client:
                response = client.post(f"{self.url}/api/chat", json=body)
        except httpx2.TimeoutException:
            raise ProviderTimeout(f"Ollama did not answer within {timeout} seconds.") from None
        except httpx2.TransportError as error:
            raise ProviderUnavailable(
                f"Could not reach Ollama at {self.url}: {type(error).__name__}."
            ) from None

        if response.status_code >= 500:
            raise ProviderUnavailable(f"Ollama answered {response.status_code}.")
        if response.status_code >= 400:
            # For example 404 "model 'llama3.2:3b' not found" when it is not downloaded.
            raise ProviderRefused(
                f"Ollama answered {response.status_code}: {response.text[:200]}"
            )
        return self.read_answer(response)

    def read_answer(self, response: httpx2.Response) -> ProviderAnswer:
        try:
            answer = response.json()
            text = answer["message"]["content"]
        except (ValueError, KeyError, TypeError):
            raise ProviderUnavailable("Ollama sent an answer we could not read.") from None
        return ProviderAnswer(
            text=text,
            tokens_in=answer.get("prompt_eval_count", 0),
            tokens_out=answer.get("eval_count", 0),
            model=self.model,
        )


# ---------- Choosing one ----------


# A FastAPI dependency: routes ask for it with Depends(get_provider),
# and tests replace it with app.dependency_overrides.
def get_provider() -> Provider:
    settings = read_settings()
    if settings.provider == "ollama":
        return OllamaProvider(settings.ollama_url, settings.ollama_model)
    return MockProvider(settings.mock_mode)
