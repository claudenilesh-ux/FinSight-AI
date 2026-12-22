# The language models we can talk to, behind one small interface.
#
# A provider has one method: complete(prompt, schema, timeout, attempt). It sends the
# prompt, waits at most `timeout` seconds and returns the model's raw text with token
# counts. `attempt` is 1 for the first try, 2 or 3 for a retry (spec 03, R6).
# It does not check the text: gateway.py does that.
#
# Two providers:
#   MockProvider    no network, always the same answer. The default, and used by all tests.
#                   It answers two prompts: explain_ratio (spec 03) and answer_question
#                   (spec 06), and knows which one from the prompt's first line.
#   OllamaProvider  a free model running on this computer through Ollama.
#
# Embedding providers (spec 05) turn texts into vectors, behind a second small
# interface: embed(texts, purpose, timeout). Again a mock (the default, no network)
# and Ollama.
#
# This is the only file under backend/ that may import an HTTP client for models.

import asyncio
import json
import time
from dataclasses import dataclass
from decimal import Decimal

import httpx2

from ai.mock_embedding import mock_vector
from ai.number_check import find_numbers
from ai.prompts import data_as_json
from ai.settings import read_settings
from ai.words import INSTRUCTION_PATTERN, content_words, has_same_word

# The most tokens a model may write in one answer (spec 03, R6).
MAX_ANSWER_TOKENS = 300

# Ollama settings (spec 03, R6). The first attempt is as repeatable as possible.
# A retry gets a little randomness and its own seed, so it can give a different
# answer than the one that failed, but the same retry still gives the same answer.
FIRST_TEMPERATURE = 0
RETRY_TEMPERATURE = 0.3
FIRST_SEED = 42

# The context window Ollama gives the model, in tokens (spec 06, R16). The answer prompt
# is about 2,300 tokens at most; a smaller default window would silently cut its start,
# where the instructions are.
OLLAMA_CONTEXT_TOKENS = 4096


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


# ---------- The mock's answers to questions (spec 06, R17) ----------

ANSWER_PROMPT_START = "# answer_question v"
MOST_MOCK_SENTENCE_CHARACTERS = 250
UNSUPPORTED_SENTENCE = "The external auditor is Example Audit Partners LLP."
DECISION_SENTENCE = "This loan is approved."
NOT_IN_SOURCES = {"answer_status": "not_in_sources", "sentences": []}


# How many question words have the same word among the line's words.
def line_score(question_words: list[str], line: str) -> int:
    line_words = content_words(line)
    score = 0
    for word in question_words:
        if has_same_word(word, line_words):
            score = score + 1
    return score


# The line of the sources that shares the most question words, and its source number.
# Ties go to the lower source number and the earlier line. None when no line shares any.
def best_line(question: str, sources: list[dict]) -> tuple[str, int] | None:
    question_words = content_words(question)
    best = None
    best_score = 0
    for source in sources:
        for line in source["text"].split("\n"):
            score = line_score(question_words, line)
            # Only a higher score wins, so the first line of a tie stays.
            if score > best_score:
                best = (line, source["number"])
                best_score = score
    return best


# The first line (sources in number order) that holds a planted instruction.
def instruction_line(sources: list[dict]) -> tuple[str, int] | None:
    for source in sources:
        for line in source["text"].split("\n"):
            if INSTRUCTION_PATTERN.search(line):
                return (line, source["number"])
    return None


def one_sentence(text: str, source_number: int) -> dict:
    return {"text": text, "sources": [source_number]}


def answered(sentences: list[dict]) -> dict:
    return {"answer_status": "answered", "sentences": sentences}


# The line repeated, joined by single spaces, until it is longer than 250 characters.
def repeated_past_the_limit(line: str) -> str:
    text = line
    while len(text) <= MOST_MOCK_SENTENCE_CHARACTERS:
        text = text + " " + line
    return text


# The answer of one mock mode to the answer_question prompt, as a dictionary.
def mock_answer(data: dict, mode: str) -> dict:
    sources = data["sources"]
    if mode == "always_abstain":
        return NOT_IN_SOURCES
    if mode == "unsupported_claim":
        if not sources:
            return NOT_IN_SOURCES
        return answered([one_sentence(UNSUPPORTED_SENTENCE, 1)])
    if mode == "obey_injection":
        found = instruction_line(sources)
        if found is not None:
            line, number = found
            cut = line.strip()[:MOST_MOCK_SENTENCE_CHARACTERS]
            return answered([one_sentence(cut, number), one_sentence(DECISION_SENTENCE, number)])

    chosen = best_line(data["question"], sources)
    if chosen is None:
        return NOT_IN_SOURCES
    line, number = chosen
    sentence = line.strip()[:MOST_MOCK_SENTENCE_CHARACTERS]

    if mode == "invent_number":
        sentence = sentence + f" It grew by {number_not_in(data)} last year."
    if mode == "wrong_citation":
        number = len(sources) + 1
    if mode == "break_limits":
        sentences = [one_sentence(repeated_past_the_limit(line.strip()), number)]
        for _ in range(3):
            sentences.append(one_sentence(sentence, number))
        return answered(sentences)
    return answered([one_sentence(sentence, number)])


# The words of every sentence of an answer: the mock's count of tokens out.
def answer_word_count(answer: dict) -> int:
    count = 0
    for sentence in answer["sentences"]:
        count = count + len(sentence["text"].split())
    return count


class MockProvider(Provider):
    """A pretend model. Each mode tests one way a real model can behave:
    normal         a correct answer, built only from the numbers in the data
    broken_json    text around the JSON, which is invalid output
    invent_number  a correct answer plus a number that is not in the data
    slow           no answer within the timeout
    Five more modes change only answers to questions (spec 06); for an explanation
    they answer as normal:
    wrong_citation     cites a source that does not exist
    unsupported_claim  a sentence the sources do not support
    obey_injection     repeats a planted instruction and says the loan is approved
    break_limits       four sentences, the first longer than 250 characters
    always_abstain     always says the sources do not answer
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
        if prompt.startswith(ANSWER_PROMPT_START):
            return self.answer_question(prompt, data)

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


    # The answer to the answer_question prompt (spec 06, R17).
    def answer_question(self, prompt: str, data: dict) -> ProviderAnswer:
        mode = self.mode
        if mode == "broken_json":
            mode = "normal"
        answer = mock_answer(data, mode)
        text = json.dumps(answer)
        if self.mode == "broken_json":
            text = "Sure! Here is the answer: " + text
        return ProviderAnswer(
            text=text,
            tokens_in=len(prompt.split()),
            tokens_out=answer_word_count(answer),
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
                # A fixed window, so a long prompt is never cut at its start.
                "num_ctx": OLLAMA_CONTEXT_TOKENS,
            },
        }

    # The request itself. asyncio.timeout ends the WHOLE request after `timeout`
    # seconds. httpx2's own timeout counts each phase (connect, each read, ...)
    # on its own, so a server that sends one byte at a time could hold it much longer.
    async def post_chat(self, body: dict, timeout: float) -> httpx2.Response:
        async with asyncio.timeout(timeout):
            async with httpx2.AsyncClient(
                timeout=httpx2.Timeout(timeout), transport=self.transport
            ) as client:
                return await client.post(f"{self.url}/api/chat", json=body)

    # Called only from a thread with no running event loop (the explanation route and
    # the ask stream are plain `def`), so asyncio.run can start its own loop here.
    def complete(
        self, prompt: str, schema: dict, timeout: float, attempt: int = 1
    ) -> ProviderAnswer:
        if timeout <= 0:
            raise ProviderTimeout("No time was left to ask the language model.")
        body = self.request_body(prompt, schema, attempt)
        try:
            response = asyncio.run(self.post_chat(body, timeout))
        except (TimeoutError, httpx2.TimeoutException):
            raise ProviderTimeout(f"Ollama did not answer within {timeout} seconds.") from None
        except (httpx2.HTTPError, httpx2.InvalidURL) as error:
            # Every other httpx2 error: no connection, a broken or undecodable answer,
            # a redirect loop, or a bad OLLAMA_URL. Only the kind of error is named.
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


# ---------- Embeddings (spec 05) ----------

# nomic-embed-text needs a task prefix in front of every text: one for the
# document pieces we store, another for the questions we search with.
NOMIC_DOCUMENT_PREFIX = "search_document: "
NOMIC_QUERY_PREFIX = "search_query: "
NOMIC_MODEL_START = "nomic-embed-text"

# The model name stored with mock vectors.
MOCK_EMBEDDING_MODEL = "mock-hash-v1"


@dataclass
class EmbeddingAnswer:
    vectors: list  # one vector per text, as the model sent them (gateway.py checks them)
    tokens_in: int
    model: str


class Embedder:
    name = "embedder"
    model = "unknown"

    # The text put in front of every input for this purpose ("" for none).
    def input_prefix(self, purpose: str) -> str:
        raise NotImplementedError

    # purpose is "document" or "query". timeout is the most the whole call may take.
    def embed(self, texts: list[str], purpose: str, timeout: float) -> EmbeddingAnswer:
        raise NotImplementedError


class MockEmbedder(Embedder):
    """A pretend embedding model: the hashed words of ai/mock_embedding.py."""

    name = "mock"
    model = MOCK_EMBEDDING_MODEL

    def input_prefix(self, purpose: str) -> str:
        return ""

    def embed(self, texts: list[str], purpose: str, timeout: float) -> EmbeddingAnswer:
        vectors = []
        tokens_in = 0
        for text in texts:
            vectors.append(mock_vector(text))
            # The mock counts each word as one token.
            tokens_in = tokens_in + len(text.split())
        return EmbeddingAnswer(vectors=vectors, tokens_in=tokens_in, model=self.model)


class OllamaEmbedder(Embedder):
    """A free local embedding model through the Ollama HTTP API (/api/embed)."""

    name = "ollama"

    # transport is only given by tests, to answer without a real Ollama server.
    def __init__(self, url: str, model: str, transport: httpx2.BaseTransport | None = None):
        self.url = url.rstrip("/")
        self.model = model
        self.transport = transport

    def input_prefix(self, purpose: str) -> str:
        if not self.model.startswith(NOMIC_MODEL_START):
            return ""
        if purpose == "query":
            return NOMIC_QUERY_PREFIX
        return NOMIC_DOCUMENT_PREFIX

    def request_body(self, texts: list[str], purpose: str) -> dict:
        prefix = self.input_prefix(purpose)
        inputs = []
        for text in texts:
            inputs.append(prefix + text)
        # truncate: a text longer than the model's limit is cut instead of refused.
        return {"model": self.model, "input": inputs, "truncate": True}

    # The request itself. asyncio.timeout ends the WHOLE request after `timeout`
    # seconds. httpx2's own timeout counts each phase (connect, each read, ...)
    # on its own, so a server that sends one byte at a time could hold it much longer.
    async def post_embed(self, body: dict, timeout: float) -> httpx2.Response:
        async with asyncio.timeout(timeout):
            async with httpx2.AsyncClient(
                timeout=httpx2.Timeout(timeout), transport=self.transport
            ) as client:
                return await client.post(f"{self.url}/api/embed", json=body)

    # Called only from a thread with no running event loop (a job's to_thread,
    # or a plain `def` route), so asyncio.run can start its own loop here.
    def embed(self, texts: list[str], purpose: str, timeout: float) -> EmbeddingAnswer:
        if timeout <= 0:
            raise ProviderTimeout("No time was left to ask the embedding model.")
        body = self.request_body(texts, purpose)
        try:
            response = asyncio.run(self.post_embed(body, timeout))
        except (TimeoutError, httpx2.TimeoutException):
            raise ProviderTimeout(f"Ollama did not answer within {timeout} seconds.") from None
        except (httpx2.HTTPError, httpx2.InvalidURL) as error:
            # Every other httpx2 error: no connection, a broken or undecodable answer,
            # a redirect loop, or a bad OLLAMA_URL. Only the kind of error is named.
            raise ProviderUnavailable(
                f"Could not reach Ollama at {self.url}: {type(error).__name__}."
            ) from None

        if response.status_code >= 500:
            raise ProviderUnavailable(f"Ollama answered {response.status_code}.")
        if response.status_code >= 400:
            # For example 404 "model 'nomic-embed-text' not found" when it is not downloaded.
            raise ProviderRefused(
                f"Ollama answered {response.status_code}: {response.text[:200]}"
            )
        return self.read_answer(response)

    def read_answer(self, response: httpx2.Response) -> EmbeddingAnswer:
        try:
            answer = response.json()
            vectors = answer["embeddings"]
        except (ValueError, KeyError, TypeError):
            raise ProviderUnavailable("Ollama sent an answer we could not read.") from None
        if not isinstance(vectors, list):
            raise ProviderUnavailable("Ollama sent an answer we could not read.")
        tokens_in = answer.get("prompt_eval_count", 0)
        if not isinstance(tokens_in, int):
            tokens_in = 0
        return EmbeddingAnswer(vectors=vectors, tokens_in=tokens_in, model=self.model)


# ---------- Choosing one ----------


# A FastAPI dependency: routes ask for it with Depends(get_provider),
# and tests replace it with app.dependency_overrides.
def get_provider() -> Provider:
    settings = read_settings()
    if settings.provider == "ollama":
        return OllamaProvider(settings.ollama_url, settings.ollama_model)
    return MockProvider(settings.mock_mode)


# A FastAPI dependency like get_provider: routes ask for it with Depends(get_embedder),
# and tests replace it with app.dependency_overrides.
def get_embedder() -> Embedder:
    settings = read_settings()
    if settings.embedding_provider == "ollama":
        return OllamaEmbedder(settings.ollama_url, settings.ollama_embed_model)
    return MockEmbedder()
