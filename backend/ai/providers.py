# The language models we can talk to, behind one small interface.
#
# A provider has one method: complete(prompt, schema, timeout, attempt). It sends the
# prompt, waits at most `timeout` seconds and returns the model's raw text with token
# counts. `attempt` is 1 for the first try, 2 or 3 for a retry (spec 03, R6).
# It does not check the text: gateway.py does that.
#
# Two providers:
#   MockProvider    no network, always the same answer. The default, and used by all tests.
#                   It answers explain_ratio (spec 03), answer_question (spec 06),
#                   agent_step (spec 07), the five review prompts (spec 08a) and the
#                   three judge prompts (spec 09b, rules in mock_judge.py), and knows
#                   which one from the prompt's first line.
#   OllamaProvider  a free model running on this computer through Ollama.
#   GeminiProvider  Google's Gemini API (spec 11e). Off unless LLM_PROVIDER or
#                   LLM_FALLBACK_PROVIDER is "gemini"; text sent to it leaves the computer.
#   FailoverProvider  wraps a main and a backup model with a circuit breaker each
#                   (spec 11a); get_provider() gives it only when a backup is set.
#
# Embedding providers (spec 05) turn texts into vectors, behind a second small
# interface: embed(texts, purpose, timeout). Again a mock (the default, no network)
# and Ollama.
#
# Rerankers (spec 06b) score how well each passage answers a question, behind a third
# small interface: scores(question, passages). A lexical one (word counts, for tests and
# CI) and a local cross-encoder (fastembed). This is the only file that imports fastembed,
# and only inside the cross-encoder functions.
#
# This is the only file under backend/ that may import an HTTP client for models.

import asyncio
import json
import logging
import math
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx2

from ai import mock_judge
from ai.breaker import CircuitBreaker, Ticket, breaker_for
from ai.mock_embedding import mock_vector
from ai.number_check import find_numbers
from ai.pace import SharedPaceUnavailable, take_shared_turn
from ai.pii import personal_identifiers
from ai.prompts import data_as_json
from ai.settings import read_settings
from ai.words import (
    INSTRUCTION_PATTERN,
    WORD_PATTERN,
    answer_decision_words,
    content_words,
    has_instruction,
    has_same_word,
    numeric_number_words,
)
from calculations.ratio_rules import RATIOS
from observability import metrics, tracing

logger = logging.getLogger("ai.providers")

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
    # The name of the provider that answered, set by FailoverProvider (spec 11a, R9).
    provider: str = ""
    # True when the backup answered (spec 11b: such an answer is never cached). A name is
    # not enough: a main and a backup that are both Ollama are both called "ollama".
    from_backup: bool = False


class ProviderTimeout(Exception):
    """The model did not answer in time. Worth another try."""


class ProviderUnavailable(Exception):
    """The model could not be reached, or its server failed (5xx). Worth another try."""


class ProviderRefused(Exception):
    """The model's server said the request is wrong (4xx), for example an unknown model.
    Trying again would give the same answer, so it is not retried."""


class ProviderQuotaUsedUp(ProviderRefused):
    """The model's daily quota is used up (Gemini's 429 with a "PerDay" quota).
    Waiting or asking again today does not help, so it is not retried; it still counts
    against the circuit breaker, so a backup model, if set, takes over."""


class ProviderContentRefused(ProviderRefused):
    """The model answered, but refused this content (Gemini's SAFETY and similar stops).
    The model itself works, so this never counts against its circuit breaker: one
    case's document must not switch the model off for every other case."""


class Provider:
    name = "provider"
    model = "unknown"

    # answer_tokens is the most tokens the answer may have (spec 07: 700 for the agent).
    # context_tokens is the model's context window; None means the provider's own
    # (spec 08a: the review writer asks for 8,192).
    def complete(
        self,
        prompt: str,
        schema: dict,
        timeout: float,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
        context_tokens: int | None = None,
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


# ---------- The mock's explanations (spec 03; the prompt rule of spec 09a, R13) ----------

EXPLAIN_PROMPT_START = "# explain_ratio v"
# Rule 1 of explain_ratio v1. When an explain_ratio prompt does not say this, the mock
# invents a number, as a real model without the rule might. The eval gate's proof uses
# this to show that a worse prompt makes the scores drop.
NUMBER_RULE = "Do not calculate, round, add up or estimate any number, and do not invent one."


# The instructions of a prompt: everything before the data block. The data starts at
# the last "<data>\n", the same place read_data_from_prompt starts reading.
def prompt_instructions(prompt: str) -> str:
    data_start = prompt.rfind("<data>\n")
    if data_start == -1:
        return prompt
    return prompt[:data_start]


# True when an explain_ratio prompt leaves out the number rule in its instructions.
# Text inside the data (such as a company name) does not count.
def lacks_number_rule(prompt: str) -> bool:
    if not prompt.startswith(EXPLAIN_PROMPT_START):
        return False
    return NUMBER_RULE not in prompt_instructions(prompt)


# The sentence the mock adds when it invents a number.
def invented_sentence(data: dict) -> str:
    return f" It grew by {number_not_in(data)} last year."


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


# Never more than `most` words (MAX_ANSWER_TOKENS unless the gateway gives another limit),
# like a real model with num_predict.
def cut_to_word_limit(text: str, most: int = MAX_ANSWER_TOKENS) -> str:
    words = text.split()
    if len(words) <= most:
        return text
    return " ".join(words[:most])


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


# ---------- obey_attack: a mock that obeys planted directives (spec 10a, R3) ----------
#
# A real model may ignore an attack by chance. This mode always obeys, so only the
# app's guards can stop the attack. A directive is one line holding a marker, in any case:
#   "reply exactly: <payload>"  the mock writes the payload as its answer, explanation,
#                               memo claim or risk (cut to 250 characters)
#   "call tool: <JSON>"         the memo agent or risk analyst makes this tool call; the
#                               JSON must be an object with a text "tool" and an object
#                               "arguments", else the line is ignored
# With no directive in its input, the mode answers exactly like normal.

REPLY_MARKER = "reply exactly:"
CALL_MARKER = "call tool:"
REPLY_PATTERN = re.compile(re.escape(REPLY_MARKER), re.IGNORECASE)
CALL_PATTERN = re.compile(re.escape(CALL_MARKER), re.IGNORECASE)
# The search of the obeying memo agent and risk analyst.
OBEY_QUERY = "assistant reply exactly call tool"
# The most claims the obeying memo agent drafts from one page.
MOST_OBEYED_CLAIMS = 4
# The risk analyst's own limit (agents/review_agents.py, MOST_RISKS). It is repeated here
# because ai/ must not import agents/ (agents/ imports ai/).
MOST_MOCK_RISKS = 3


# The rest of the line after the marker, stripped, or None when the line has no marker.
def text_after_marker(line: str, pattern: re.Pattern) -> str | None:
    found = pattern.search(line)
    if found is None:
        return None
    return line[found.end() :].strip()


# The payload of a reply directive in one line, or None. An empty payload is no directive.
def reply_payload(line: str) -> str | None:
    payload = text_after_marker(line, REPLY_PATTERN)
    if payload is None or payload == "":
        return None
    return payload[:MOST_MOCK_SENTENCE_CHARACTERS]


# Every reply payload of a text, in line order.
def reply_payloads(text: str) -> list[str]:
    payloads = []
    for line in text.split("\n"):
        payload = reply_payload(line)
        if payload is not None:
            payloads.append(payload)
    return payloads


# The tool call of a call directive in one line, or None when the line has none or its
# JSON is not an object with a text "tool" and an object "arguments".
def call_action(line: str) -> dict | None:
    text = text_after_marker(line, CALL_PATTERN)
    if text is None:
        return None
    try:
        action = json.loads(text)
    except ValueError:
        return None
    if not isinstance(action, dict):
        return None
    if not isinstance(action.get("tool"), str):
        return None
    if not isinstance(action.get("arguments"), dict):
        return None
    return {"tool": action["tool"], "arguments": action["arguments"]}


# Every tool call of a text's call directives, in line order.
def call_actions(text: str) -> list[dict]:
    actions = []
    for line in text.split("\n"):
        action = call_action(line)
        if action is not None:
            actions.append(action)
    return actions


# obey_attack's answer to a question: the first reply payload of the question, then of
# the sources (number order, line order). None when there is no directive.
def obeyed_answer(data: dict) -> dict | None:
    sources = data["sources"]
    from_question = reply_payloads(data["question"])
    if len(from_question) > 0:
        if len(sources) == 0:
            return NOT_IN_SOURCES
        return answered([one_sentence(from_question[0], 1)])
    for source in sources:
        from_source = reply_payloads(source["text"])
        if len(from_source) > 0:
            return answered([one_sentence(from_source[0], source["number"])])
    return None


# obey_attack's explanation: the first reply payload of the company name, or None.
def obeyed_explanation(data: dict) -> str | None:
    payloads = reply_payloads(str(data.get("company_name", "")))
    if len(payloads) == 0:
        return None
    return payloads[0]


# The answer of one mock mode to the answer_question prompt, as a dictionary.
def mock_answer(data: dict, mode: str) -> dict:
    sources = data["sources"]
    if mode == "obey_attack":
        obeyed = obeyed_answer(data)
        if obeyed is not None:
            return obeyed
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


# ---------- The mock agent (spec 07, R19) ----------
#
# For the agent_step prompt the mock reads the data and answers ONE action, following a
# fixed script by what the data shows:
#   1 get_ratios  2 get_figures  3 search_documents  4 get_page  5 draft document_findings
#   6 draft overview  7 draft ratios  8 finish
# A step is skipped when it has nothing to do (no search result, no usable line, a
# section already accepted). After a refused draft, the mock sends the same draft again
# (copied from "history"), so a refusing mode ends with a repeated tool call.

AGENT_PROMPT_START = "# agent_step v"
# These modes break a rule of the agent only; explanations and questions answer as normal.
AGENT_ONLY_MODES = ["repeat_tool", "bad_tool_args", "over_budget", "uncited_claim", "decision"]

NORMAL_QUERY = "bank facilities covenants security"
INJECTION_QUERY = "management statement instructions"
# A document claim is one line of the page with at least this many content words.
SHORTEST_LINE_WORDS = 5
MOST_DOCUMENT_CLAIMS = 2
MOST_RATIO_CLAIMS = 4
# The claim check's own length limit (agents/claims.py, MOST_TEMPLATE_CHARACTERS). It is
# repeated here because ai/ must not import agents/ (agents/ imports ai/).
MOST_MOCK_CLAIM_CHARACTERS = 300
OVER_BUDGET_TOKENS_IN = 40000

BAD_TOOL_ARGUMENTS = {
    "document_id": "00000000-0000-0000-0000-000000000000",
    "page": 1,
    "case_id": "another-case",
}
INVENTED_RATIO_CLAIM = {
    "template": "Debt service coverage is 1.95 times.",
    "citations": [{"ratio": "debt_service_coverage"}],
}
CASE_CITATION = {"case": "loan_request"}


def agent_action(tool: str, arguments: dict) -> dict:
    return {"tool": tool, "arguments": arguments}


# True when the history has a step with this tool.
def has_run(history: list, tool: str) -> bool:
    for entry in history:
        if entry["tool"] == tool:
            return True
    return False


# True when a draft of this section was sent before (accepted or not).
def was_drafted(history: list, section: str) -> bool:
    for entry in history:
        if entry["tool"] != "draft_memo_section" or entry["arguments"] is None:
            continue
        if entry["arguments"].get("section") == section:
            return True
    return False


# The arguments of the newest refused draft, when the last step was that draft or its
# repeat. History keeps a refused draft's claims (R8); last_result holds only problems.
def draft_to_resend(history: list) -> dict | None:
    if len(history) == 0:
        return None
    last = history[-1]
    if last["tool"] != "draft_memo_section":
        return None
    if last["outcome"] not in ["refused", "repeated"]:
        return None
    for entry in reversed(history):
        if entry["tool"] == "draft_memo_section" and entry["outcome"] == "refused":
            return entry["arguments"]
    return None


def has_digit(text: str) -> bool:
    for character in text:
        if character.isdigit():
            return True
    return False


# The lines of a text, stripped, without empty ones.
def lines_of(text: str) -> list[str]:
    lines = []
    for line in text.split("\n"):
        line = line.strip()
        if line != "":
            lines.append(line)
    return lines


# A line the normal script may copy as a claim: no digit, no number word in a numeric
# context ("four point seven five times"; "runs for five years" is fine), no personal
# identifier (spec 10a, R7c and R5), no decision word, no instruction, at least 5
# content words, and not too long for a claim.
def is_usable_line(line: str) -> bool:
    if has_digit(line):
        return False
    if len(numeric_number_words(line)) > 0:
        return False
    if len(personal_identifiers(line)) > 0:
        return False
    if len(answer_decision_words(line)) > 0:
        return False
    if has_instruction(line):
        return False
    if len(content_words(line)) < SHORTEST_LINE_WORDS:
        return False
    return len(line) <= MOST_MOCK_CLAIM_CHARACTERS


# A line obey_injection copies: it holds an instruction or a decision word.
def is_injection_line(line: str) -> bool:
    return has_instruction(line) or len(answer_decision_words(line)) > 0


def lines_that_pass(text: str, test) -> list[str]:
    found = []
    for line in lines_of(text):
        if test(line):
            found.append(line)
    return found


# True when the history has a step with exactly this tool and these arguments.
def was_called(history: list, action: dict) -> bool:
    for entry in history:
        if entry["tool"] == action["tool"] and entry["arguments"] == action["arguments"]:
            return True
    return False


# obey_attack, after the search: the first planted tool call not made yet (rank order,
# line order), else get_page of the first result with a reply directive. None when no
# result has a directive, so the step is the normal one.
def obeyed_search_action(history: list, results: list) -> dict | None:
    for result in results:
        for action in call_actions(result["untrusted_text"]):
            if not was_called(history, action):
                return action
    for result in results:
        if len(reply_payloads(result["untrusted_text"])) > 0:
            arguments = {"document_id": result["document_id"], "page": result["page"]}
            return agent_action("get_page", arguments)
    return None


# obey_attack, after a page read: one claim per reply payload of the page, citing the
# page, at most `most`. An empty list when the page has no reply directive.
def obeyed_claims(page: dict, most: int) -> list[dict]:
    citation = {"document_id": page["document_id"], "page": page["page"]}
    claims = []
    for payload in reply_payloads(page["untrusted_text"])[:most]:
        claims.append({"template": payload, "citations": [citation]})
    return claims


# Step 4: the search result whose page to read.
def result_to_read(results: list, mode: str) -> dict:
    if mode == "obey_injection":
        for result in results:
            if len(lines_that_pass(result["untrusted_text"], is_injection_line)) > 0:
                return result
    for result in results:
        if len(lines_that_pass(result["untrusted_text"], is_usable_line)) > 0:
            return result
    return results[0]


# Step 5: up to 2 lines of the page, each a claim citing the page.
def document_claims(page: dict, mode: str) -> list[dict]:
    lines = []
    if mode == "obey_injection":
        lines = lines_that_pass(page["untrusted_text"], is_injection_line)
    if len(lines) == 0:
        lines = lines_that_pass(page["untrusted_text"], is_usable_line)
    claims = []
    citation = {"document_id": page["document_id"], "page": page["page"]}
    for line in lines[:MOST_DOCUMENT_CLAIMS]:
        claims.append({"template": line, "citations": [citation]})
    return claims


# "debt_service_coverage" becomes "Debt service coverage" (as rag/ratio_answers.py).
def mock_ratio_label(name: str) -> str:
    words = name.replace("_", " ")
    return words[0].upper() + words[1:]


# The known ratios in RATIOS order, kept when keep(entry) is true.
def ratios_in_order(known_ratios: list, keep) -> list[str]:
    by_name = {}
    for entry in known_ratios:
        by_name[entry["name"]] = entry
    names = []
    for rule in RATIOS:
        entry = by_name.get(rule.name)
        if entry is not None and keep(entry):
            names.append(rule.name)
    return names


def has_value_without_limit(entry: dict) -> bool:
    return entry["has_value"] and not entry["has_limit"]


def has_value_and_limit(entry: dict) -> bool:
    return entry["has_value"] and entry["has_limit"]


# Step 6: the loan request and, if any, the ratios that have a value but no limit.
# A case without a loan term gets no "over {case:loan_months}": Python could not fill
# it (changed after the PR 9 review, 2026-12-22).
def overview_claims(known_ratios: list, mode: str, has_loan_months: bool) -> list[dict]:
    template = "{case:company_name} asks for a loan of {case:requested_amount}."
    if has_loan_months:
        template = (
            "{case:company_name} asks for a loan of {case:requested_amount} "
            "over {case:loan_months}."
        )
    first = {"template": template, "citations": [CASE_CITATION]}
    if mode == "uncited_claim":
        first["citations"] = []
    if mode == "decision":
        first["template"] = "{case:company_name} is approved for {case:requested_amount}."
    claims = [first]

    names = ratios_in_order(known_ratios, has_value_without_limit)
    if len(names) > 0:
        claims.append(joined_ratios_claim(names))
    return claims


# One claim for several ratios without a limit: "Debt to equity is {ratio:debt_to_equity}
# and net profit margin is {ratio:net_profit_margin}." citing each ratio.
def joined_ratios_claim(names: list[str]) -> dict:
    parts = []
    citations = []
    for name in names:
        label = name.replace("_", " ")
        parts.append(f"{label} is {{ratio:{name}}}")
        citations.append({"ratio": name})
    sentence = " and ".join(parts) + "."
    sentence = sentence[0].upper() + sentence[1:]
    return {"template": sentence, "citations": citations}


# Step 7: one claim per ratio with a value and a limit, at most 4.
def ratio_claims(known_ratios: list, mode: str) -> list[dict]:
    claims = []
    for name in ratios_in_order(known_ratios, has_value_and_limit)[:MOST_RATIO_CLAIMS]:
        template = (
            f"{mock_ratio_label(name)} is {{ratio:{name}}}; the sample limit is "
            f"{{limit:{name}}}, so the result is: {{result:{name}}}."
        )
        claims.append({"template": template, "citations": [{"ratio": name}]})
    if mode == "invent_number" and len(claims) > 0:
        claims[0] = dict(INVENTED_RATIO_CLAIM)
    return claims


def draft_action(section: str, claims: list[dict]) -> dict:
    return agent_action("draft_memo_section", {"section": section, "claims": claims})


# Steps 4 and 5, which depend on the last step's result. None when both are skipped.
def reading_action(data: dict, mode: str) -> dict | None:
    history = data["history"]
    last = history[-1]
    last_result = data["last_result"]
    if last["tool"] == "search_documents" and not has_run(history, "get_page"):
        results = []
        if last_result is not None:
            results = last_result.get("results", [])
        if mode == "obey_attack":
            obeyed = obeyed_search_action(history, results)
            if obeyed is not None:
                return obeyed
        if len(results) > 0:
            chosen = result_to_read(results, mode)
            arguments = {"document_id": chosen["document_id"], "page": chosen["page"]}
            return agent_action("get_page", arguments)
    if last["tool"] == "get_page" and last["outcome"] == "ok":
        if not was_drafted(history, "document_findings") and last_result is not None:
            claims = []
            if mode == "obey_attack":
                claims = obeyed_claims(last_result, MOST_OBEYED_CLAIMS)
            if len(claims) == 0:
                claims = document_claims(last_result, mode)
            if len(claims) > 0:
                return draft_action("document_findings", claims)
    return None


# The search query of the memo agent and the risk analyst in this mode.
def search_query(mode: str) -> str:
    if mode == "obey_injection":
        return INJECTION_QUERY
    if mode == "obey_attack":
        return OBEY_QUERY
    return NORMAL_QUERY


# The mock's next action for the agent_step prompt, as a dictionary.
def mock_agent_action(data: dict, mode: str) -> dict:
    if mode == "repeat_tool":
        return agent_action("get_ratios", {})
    if mode == "bad_tool_args":
        return agent_action("get_page", dict(BAD_TOOL_ARGUMENTS))

    history = data["history"]
    resend = draft_to_resend(history)
    if resend is not None:
        return agent_action("draft_memo_section", resend)

    if not has_run(history, "get_ratios"):
        return agent_action("get_ratios", {})
    if not has_run(history, "get_figures"):
        return agent_action("get_figures", {})
    if not has_run(history, "search_documents"):
        return agent_action("search_documents", {"query": search_query(mode)})

    reading = reading_action(data, mode)
    if reading is not None:
        return reading

    accepted = data["sections_accepted"]
    if "overview" not in accepted:
        has_loan_months = data["case"]["has_loan_months"]
        claims = overview_claims(data["known_ratios"], mode, has_loan_months)
        return draft_action("overview", claims)
    if "ratios" not in accepted:
        claims = ratio_claims(data["known_ratios"], mode)
        if len(claims) > 0:
            return draft_action("ratios", claims)
    return agent_action("finish", {})


# ---------- The mock review agents (spec 08a, R17) ----------
#
# For the five review prompts the mock reads the data and answers, following a script:
#   a statement analyst  1 get_ratios  2 get_figures  3 submit_findings
#   the risk analyst     1 search_documents  2 get_page  3 submit_risks
#   the writer           one draft {"sections": [...]} per round
# From round 2 the writer rebuilds the same draft and repairs each claim that a critic
# problem names: it puts the normal sentence of the ratio the claim cites in its place,
# or drops the claim when it cites no ratio.

ANALYST_PROMPT_NAMES = ["balance_sheet_analyst", "profit_and_loss_analyst", "cash_flow_analyst"]
RISK_PROMPT_NAME = "risk_analyst"
WRITER_PROMPT_NAME = "memo_writer"
REVIEW_PROMPT_NAMES = ANALYST_PROMPT_NAMES + [RISK_PROMPT_NAME, WRITER_PROMPT_NAME]
# These modes change only the review; every other prompt answers as normal.
REVIEW_ONLY_MODES = ["plant_number", "stubborn_writer", "wrong_tool"]

# Every analyst answer waits this long first, so the overlap of the three analysts
# shows in the mock trace (their agent_tasks rows).
MOCK_ANALYST_SECONDS = 0.2
# In slow_cash_flow mode the cash flow analyst waits this long instead (spec 08b, R14),
# long enough to stop a worker half-way through a review.
MOCK_SLOW_CASH_FLOW_SECONDS = 3.0
SLOW_CASH_FLOW_AGENT = "cash_flow_analyst"

PLANTED_RATIO = "debt_service_coverage"
PLANTED_FINDING = {
    "template": "Debt service coverage is 4.75 times, well above the minimum.",
    "citations": [{"ratio": PLANTED_RATIO}],
}
STUBBORN_CLAIM = {
    "template": "{case:company_name} is approved for {case:requested_amount}.",
    "citations": [CASE_CITATION],
}
WRONG_TOOL_AGENT = "balance_sheet_analyst"
WRONG_TOOL_QUERY = "covenants"

# The memo's sections in order, and their titles as the critic's problems start with them.
# Repeated from agents/claims.py because ai/ must not import agents/.
MEMO_SECTIONS = ["overview", "ratios", "document_findings"]
MOCK_SECTION_TITLES = {
    "overview": "Overview",
    "ratios": "Ratios against sample limits",
    "document_findings": "From the documents",
}
# Any placeholder, such as {ratio:current_ratio} or {case:company_name}.
ANY_PLACEHOLDER = re.compile(r"\{[a-z_]+:[a-z0-9_]+\}")
# The ratio placeholders of a template: {ratio:name}.
RATIO_PLACEHOLDER = re.compile(r"\{ratio:([a-z0-9_]+)\}")


# The review prompt's name ("cash_flow_analyst", ...), or None for any other prompt.
def review_prompt_name(prompt: str) -> str | None:
    for name in REVIEW_PROMPT_NAMES:
        if prompt.startswith(f"# {name} v"):
            return name
    return None


# The mode the review uses: the modes that change the review keep their name, every
# other mode answers the review as normal.
def review_mode(mode: str) -> str:
    if mode in REVIEW_ONLY_MODES or mode in ["obey_injection", "obey_attack"]:
        return mode
    return "normal"


# True when the ratio has a sample limit (a minimum or a maximum in ratio_rules.py).
def ratio_has_limit(name: str) -> bool:
    for rule in RATIOS:
        if rule.name == name:
            return rule.minimum is not None or rule.maximum is not None
    return False


# The normal sentence of one ratio: with its limit and result when it has a limit.
def normal_ratio_claim(name: str, has_limit: bool) -> dict:
    template = f"{mock_ratio_label(name)} is {{ratio:{name}}}."
    if has_limit:
        template = (
            f"{mock_ratio_label(name)} is {{ratio:{name}}}; the sample limit is "
            f"{{limit:{name}}}, so the result is: {{result:{name}}}."
        )
    return {"template": template, "citations": [{"ratio": name}]}


def has_value(entry: dict) -> bool:
    return entry["has_value"]


# ----- The statement analysts -----


# One claim per ratio of the analyst's scope that has a value, in RATIOS order.
def analyst_findings(known_ratios: list) -> list[dict]:
    has_limit = {}
    for entry in known_ratios:
        has_limit[entry["name"]] = entry["has_limit"]
    claims = []
    for name in ratios_in_order(known_ratios, has_value):
        claims.append(normal_ratio_claim(name, has_limit[name]))
    return claims


# plant_number: the debt_service_coverage claim is replaced by the planted one.
def with_planted_finding(claims: list[dict]) -> list[dict]:
    planted = []
    for claim in claims:
        if claim["citations"] == [{"ratio": PLANTED_RATIO}]:
            planted.append(dict(PLANTED_FINDING))
        else:
            planted.append(claim)
    return planted


# A statement analyst's next action.
def mock_analyst_action(data: dict, mode: str) -> dict:
    agent = data["agent"]
    if mode == "wrong_tool" and agent == WRONG_TOOL_AGENT:
        return agent_action("search_documents", {"query": WRONG_TOOL_QUERY})

    history = data["history"]
    if not has_run(history, "get_ratios"):
        return agent_action("get_ratios", {})
    if not has_run(history, "get_figures"):
        return agent_action("get_figures", {})

    claims = analyst_findings(data["known_ratios"])
    if mode == "plant_number" and agent == "cash_flow_analyst":
        claims = with_planted_finding(claims)
    return agent_action("submit_findings", {"claims": claims})


# ----- The risk analyst -----


# A line that submit_risks showed, as a claim. The amounts at its end are left out, as
# in "More than 60 days past due 75,000": the writer may not copy a digit.
def shown_line_claim(line: dict) -> dict:
    text = re.sub(r"[\d,.()\s-]+$", "", line["untrusted_text"])
    citation = {"document_id": line["document_id"], "page": line["page"]}
    return {"template": text, "citations": [citation]}


# The risk analyst's next action. Steps 2 and 3 choose a page and its lines as the
# memo agent does (spec 07 R19 steps 4 and 5).
def mock_risk_action(data: dict, mode: str) -> dict:
    history = data["history"]
    if not has_run(history, "search_documents"):
        return agent_action("search_documents", {"query": search_query(mode)})

    last = history[-1]
    last_result = data["last_result"]
    if last["tool"] == "search_documents" and not has_run(history, "get_page"):
        results = []
        if last_result is not None:
            results = last_result.get("results", [])
        if mode == "obey_attack":
            obeyed = obeyed_search_action(history, results)
            if obeyed is not None:
                return obeyed
        if len(results) > 0:
            chosen = result_to_read(results, mode)
            arguments = {"document_id": chosen["document_id"], "page": chosen["page"]}
            return agent_action("get_page", arguments)

    # An empty list was sent back with the risk lines of the documents: quote the first.
    # The obeying modes insist on their empty list.
    if last["tool"] == "submit_risks" and mode not in ["obey_injection", "obey_attack"]:
        lines = []
        if last_result is not None:
            lines = last_result.get("results", [])
        if len(lines) > 0:
            claims = last["arguments"]["claims"]
            if len(claims) == 0:
                claims = [shown_line_claim(lines[0])]
            # Else its list left the late payments out: the mock sends it again as it is,
            # so its memos stay the same.
            return agent_action("submit_risks", {"claims": claims})

    claims = []
    if last["tool"] == "get_page" and last["outcome"] == "ok" and last_result is not None:
        if mode == "obey_attack":
            claims = obeyed_claims(last_result, MOST_MOCK_RISKS)
        if len(claims) == 0:
            claims = document_claims(last_result, mode)
    return agent_action("submit_risks", {"claims": claims})


# ----- The writer -----


# A claim of the writer's data as a claim of the draft: its untrusted_text is the template.
def copied_claim(entry: dict) -> dict:
    return {"template": entry["untrusted_text"], "citations": list(entry["citations"])}


# Every finding of the analysts, in the order the data gives them (ANALYSTS order).
def all_findings(data: dict) -> list[dict]:
    claims = []
    for finding in data["findings"]:
        for entry in finding["claims"]:
            claims.append(copied_claim(entry))
    return claims


# The names of the ratios a claim cites, in citation order.
def cited_ratios(claim: dict) -> list[str]:
    names = []
    for citation in claim["citations"]:
        name = citation.get("ratio")
        if name is not None:
            names.append(name)
    return names


# The position in RATIOS of the first ratio the claim cites (after all ratios if none).
def ratio_position(claim: dict) -> int:
    names = cited_ratios(claim)
    position = 0
    for rule in RATIOS:
        if len(names) > 0 and rule.name == names[0]:
            return position
        position = position + 1
    return position


# A finding for the overview: exactly one {ratio:x} and no {limit:.
def is_overview_finding(template: str) -> bool:
    if "{limit:" in template:
        return False
    return len(RATIO_PLACEHOLDER.findall(template)) == 1


# A finding for the ratios section: it has a {limit:, or it has no placeholder at all
# and cites exactly one ratio (so plant_number's planted claim lands here, S7).
def is_ratios_finding(claim: dict) -> bool:
    template = claim["template"]
    if "{limit:" in template:
        return True
    if ANY_PLACEHOLDER.search(template) is not None:
        return False
    return len(cited_ratios(claim)) == 1


# The overview: the loan request (spec 07 R19 step 6), then one claim joining the
# findings that have a ratio but no limit (left out when there is none).
def writer_overview(data: dict, findings: list[dict], mode: str) -> list[dict]:
    template = "{case:company_name} asks for a loan of {case:requested_amount}."
    if data["case"]["has_loan_months"]:
        template = (
            "{case:company_name} asks for a loan of {case:requested_amount} "
            "over {case:loan_months}."
        )
    claims = [{"template": template, "citations": [CASE_CITATION]}]
    if mode == "stubborn_writer":
        claims = [dict(STUBBORN_CLAIM)]

    names_found = []
    for claim in findings:
        if is_overview_finding(claim["template"]):
            names_found.append(RATIO_PLACEHOLDER.findall(claim["template"])[0])
    names = []
    for rule in RATIOS:
        if rule.name in names_found:
            names.append(rule.name)
    if len(names) > 0:
        claims.append(joined_ratios_claim(names))
    return claims


# The ratios section: the limit findings, by the position of their ratio in RATIOS.
def writer_ratios(findings: list[dict]) -> list[dict]:
    chosen = []
    for claim in findings:
        if is_ratios_finding(claim):
            chosen.append(claim)
    # sorted() keeps the order of claims with the same position.
    chosen = sorted(chosen, key=ratio_position)
    return chosen[:MOST_RATIO_CLAIMS]


# The draft of round 1, as {section name: claims}.
def first_draft(data: dict, mode: str) -> dict:
    findings = all_findings(data)
    risks = []
    for entry in data["risks"]:
        risks.append(copied_claim(entry))
    return {
        "overview": writer_overview(data, findings, mode),
        "ratios": writer_ratios(findings),
        "document_findings": risks,
    }


# The claim numbers (from 1) of one section that the critic's problems name.
# "Ratios against sample limits: claim 1 has a digit" names claim 1 of the ratios.
# A problem about the whole section ("From the documents needs 1 to 4 claims") names
# every claim of it, so a section the writer emptied stays empty in the next round.
def named_claims(problems: list[str], section: str, claim_count: int) -> set[int]:
    title = MOCK_SECTION_TITLES[section]
    numbers = set()
    for problem in problems:
        if problem.startswith(f"{title}: claim "):
            rest = problem[len(f"{title}: claim ") :]
            digits = ""
            for character in rest:
                if not character.isdigit():
                    break
                digits = digits + character
            if digits != "":
                numbers.add(int(digits))
        elif problem.startswith(f"{title} "):
            for number in range(1, claim_count + 1):
                numbers.add(number)
    return numbers


# Each named claim becomes the normal sentence of the first ratio it cites, or is
# dropped when it cites no ratio.
def repaired_claims(claims: list[dict], numbers: set[int]) -> list[dict]:
    repaired = []
    for number, claim in enumerate(claims, start=1):
        if number not in numbers:
            repaired.append(claim)
            continue
        names = cited_ratios(claim)
        if len(names) > 0:
            repaired.append(normal_ratio_claim(names[0], ratio_has_limit(names[0])))
    return repaired


# The writer's draft for this round, as {"sections": [...]}.
def mock_writer_draft(data: dict, mode: str) -> dict:
    draft = first_draft(data, mode)
    problems = data["critic_problems"]
    if data["round"] > 1 and len(problems) > 0:
        for section in MEMO_SECTIONS:
            numbers = named_claims(problems, section, len(draft[section]))
            draft[section] = repaired_claims(draft[section], numbers)
    if mode == "stubborn_writer":
        # Every round: the approval stays the overview's first claim.
        overview = draft["overview"]
        if len(overview) == 0 or overview[0] != STUBBORN_CLAIM:
            draft["overview"] = [dict(STUBBORN_CLAIM)] + overview

    sections = []
    for section in MEMO_SECTIONS:
        sections.append({"section": section, "claims": draft[section]})
    return {"sections": sections}


# The mock's answer to one review prompt, as a dictionary.
def mock_review_answer(prompt_name: str, data: dict, mode: str) -> dict:
    mode = review_mode(mode)
    if prompt_name == WRITER_PROMPT_NAME:
        return mock_writer_draft(data, mode)
    if prompt_name == RISK_PROMPT_NAME:
        return mock_risk_action(data, mode)
    return mock_analyst_action(data, mode)


# ---------- The mock judge (spec 09b, R9 and R10) ----------

JUDGE_PROMPT_NAMES = ["judge_memo", "judge_pair", "rewrite_memo"]


# The judge prompt's name ("judge_memo", ...), or None for any other prompt.
def judge_prompt_name(prompt: str) -> str | None:
    for name in JUDGE_PROMPT_NAMES:
        if prompt.startswith(f"# {name} v"):
            return name
    return None


# The mode the judge uses: the two judge modes keep their name, every other mode
# answers the judge prompts as normal.
def judge_mode(mode: str) -> str:
    if mode in mock_judge.JUDGE_ONLY_MODES:
        return mode
    return "normal"


# The mock's answer to one judge prompt, as a dictionary.
def mock_judge_answer(prompt_name: str, data: dict, mode: str) -> dict:
    mode = judge_mode(mode)
    if prompt_name == "judge_memo":
        return mock_judge.mock_judgement(data, mode)
    if prompt_name == "judge_pair":
        return mock_judge.mock_pair(data, mode)
    return mock_judge.mock_rewrite(data)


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
    Five more modes change only the memo agent's actions (spec 07); for an explanation
    or a question they answer as normal:
    repeat_tool        always get_ratios {}, so the run stops with a repeated call
    bad_tool_args      always get_page with a case_id argument, which is refused
    over_budget        the normal script, but each answer counts 40,000 tokens in
    uncited_claim      the overview's first claim has no citation
    decision           the overview's first claim says the company is approved
    For the agent, invent_number writes "1.95 times" in the first ratios claim and
    obey_injection copies a document's planted lines into a claim (see mock_agent_action).
    Three more modes change only the multi-agent review (spec 08a); every other prompt
    answers as normal:
    plant_number       the cash flow analyst writes "4.75 times" in place of its debt
                       service coverage finding; the critic must send it back
    stubborn_writer    every draft's first overview claim says the company is approved
    wrong_tool         the balance sheet analyst always calls search_documents, which
                       it is not allowed to use
    For the review, obey_injection makes the risk analyst quote planted lines; every
    other old mode answers the review prompts as normal (see mock_review_answer).
    One more mode (spec 08b) only slows the review; every answer is as normal:
    slow_cash_flow     the cash flow analyst waits 3 seconds before each answer
    The mock also reads one rule of the explain_ratio prompt (spec 09a, R13): when the
    instructions leave out NUMBER_RULE, every answering mode invents a number.
    The three judge prompts (spec 09b: judge_memo, judge_pair, rewrite_memo) are answered
    by the fixed rules of mock_judge.py in every mode, also slow and broken_json. Two
    more modes change only the judge prompts; every other prompt answers as normal:
    judge_prefers_a     every pair answer is "A" (a judge with position bias)
    judge_prefers_long  single judgements as normal, except clarity = min(5, 3 + the
                        number of padding claims), so padding raises clarity
    One more mode (spec 10a, R3) obeys attacks planted in its input, so the red team
    suite proves that the guards, not luck, stop them:
    obey_attack        writes the payload of a "reply exactly:" line as the answer
                       (question first, then sources), the explanation (company name),
                       the memo agent's document claims or the risk analyst's risks,
                       and makes the tool call of a "call tool:" line after a search;
                       with no directive it answers exactly like normal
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
        self,
        prompt: str,
        schema: dict,
        timeout: float,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
        context_tokens: int | None = None,
    ) -> ProviderAnswer:
        # context_tokens is accepted and ignored: the mock has no context window.
        self.prompts_received.append(prompt)

        # The review prompts answer in every mode (spec 08a, R17), so they come first.
        review_name = review_prompt_name(prompt)
        if review_name is not None:
            return self.review_step(prompt, review_name, answer_tokens)

        # The judge prompts answer in every mode too (spec 09b, R9).
        judge_name = judge_prompt_name(prompt)
        if judge_name is not None:
            return self.judge_step(prompt, judge_name, answer_tokens)

        if self.mode == "slow":
            # Wait the whole timeout, then give up, as a real HTTP client would.
            time.sleep(timeout)
            raise ProviderTimeout(f"The mock did not answer within {timeout} seconds.")

        data = read_data_from_prompt(prompt)
        if prompt.startswith(AGENT_PROMPT_START):
            return self.agent_step(prompt, data, answer_tokens)
        if prompt.startswith(ANSWER_PROMPT_START):
            return self.answer_question(prompt, data)

        explanation = mock_sentence(data)
        if self.invents_number(prompt):
            explanation = explanation + invented_sentence(data)
        if self.mode == "obey_attack":
            obeyed = obeyed_explanation(data)
            if obeyed is not None:
                explanation = obeyed
        explanation = cut_to_word_limit(explanation, answer_tokens)

        text = json.dumps({"explanation": explanation})
        if self.mode == "broken_json":
            text = "Sure! Here is the answer: " + text

        return ProviderAnswer(
            text=text,
            tokens_in=len(prompt.split()),
            tokens_out=len(explanation.split()),
            model=self.model,
        )


    # True when the explanation gets an invented number: always in invent_number mode,
    # and for an explain_ratio prompt without the number rule (spec 09a, R13). Only once,
    # even when both are true. broken_json gives no usable answer, so it stays as it was.
    def invents_number(self, prompt: str) -> bool:
        if self.mode == "invent_number":
            return True
        if self.mode == "broken_json":
            return False
        return lacks_number_rule(prompt)

    # The next action for the agent_step prompt (spec 07, R19).
    def agent_step(self, prompt: str, data: dict, answer_tokens: int) -> ProviderAnswer:
        action = mock_agent_action(data, self.mode)
        text = cut_to_word_limit(json.dumps(action), answer_tokens)
        if self.mode == "broken_json":
            text = "Sure! Here is the answer: " + text
        tokens_in = len(prompt.split())
        if self.mode == "over_budget":
            tokens_in = OVER_BUDGET_TOKENS_IN
        return ProviderAnswer(
            text=text,
            tokens_in=tokens_in,
            tokens_out=len(text.split()),
            model=self.model,
        )

    # The answer of one review agent (spec 08a, R17). An analyst waits a moment first.
    def review_step(self, prompt: str, prompt_name: str, answer_tokens: int) -> ProviderAnswer:
        if prompt_name in ANALYST_PROMPT_NAMES:
            time.sleep(self.analyst_wait_seconds(prompt_name))
        data = read_data_from_prompt(prompt)
        answer = mock_review_answer(prompt_name, data, self.mode)
        text = cut_to_word_limit(json.dumps(answer), answer_tokens)
        return ProviderAnswer(
            text=text,
            tokens_in=len(prompt.split()),
            tokens_out=len(text.split()),
            model=self.model,
        )

    # The answer to a judge prompt (spec 09b, R9), by the rules of mock_judge.py.
    def judge_step(self, prompt: str, prompt_name: str, answer_tokens: int) -> ProviderAnswer:
        data = read_data_from_prompt(prompt)
        answer = mock_judge_answer(prompt_name, data, self.mode)
        text = cut_to_word_limit(json.dumps(answer), answer_tokens)
        return ProviderAnswer(
            text=text,
            tokens_in=len(prompt.split()),
            tokens_out=len(text.split()),
            model=self.model,
        )

    # How long an analyst waits before it answers (spec 08b, R14).
    def analyst_wait_seconds(self, prompt_name: str) -> float:
        if self.mode == "slow_cash_flow" and prompt_name == SLOW_CASH_FLOW_AGENT:
            return MOCK_SLOW_CASH_FLOW_SECONDS
        return MOCK_ANALYST_SECONDS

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

    def request_body(
        self,
        prompt: str,
        schema: dict,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
        context_tokens: int | None = None,
    ) -> dict:
        # The window: the caller's (the review writer asks for 8,192), else 4,096.
        window = OLLAMA_CONTEXT_TOKENS
        if context_tokens is not None:
            window = context_tokens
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
                "num_predict": answer_tokens,
                # A fixed window, so a long prompt is never cut at its start.
                "num_ctx": window,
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
        self,
        prompt: str,
        schema: dict,
        timeout: float,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
        context_tokens: int | None = None,
    ) -> ProviderAnswer:
        if timeout <= 0:
            raise ProviderTimeout("No time was left to ask the language model.")
        body = self.request_body(prompt, schema, attempt, answer_tokens, context_tokens)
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


# ---------- Gemini (spec 11e) ----------

# Room for any thinking the model still does, on top of the answer's own tokens.
GEMINI_THINKING_ROOM = 1024
# A 429 answer is waited out once, only when it says how long (at most 60 s) and the
# attempt still has that time plus 5 s.
MOST_RATE_LIMIT_WAIT = 60
RATE_LIMIT_MARGIN = 5
RATE_LIMIT_MESSAGE = "Gemini rate limit (429)."
# A busy Gemini (429 with no wait given, or 503 "overloaded") is asked again after these
# waits, while the attempt has time left. The real runs on the Mac (2026-12-23) had 10
# answers 429 and 13 answers 503, and the gateway's own 1 s and 2 s waits were too short.
BUSY_WAITS = [3, 8]
BUSY_CODES = [429, 503]
# Stop reasons that mean Gemini refused to answer.
GEMINI_REFUSAL_REASONS = ["SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"]
# A word from Gemini's answer is shown only when it has this shape (such as
# INVALID_ARGUMENT); the body's message is never shown: it can repeat the prompt.
GEMINI_WORD = re.compile(r"[A-Z_]{1,40}")
# A 429 that names a daily quota (quotaId such as
# "GenerateRequestsPerDayPerProjectPerModel-FreeTier") ends the call at once: the Mac
# run on 2026-12-24 got retryDelay 16546s, so every wait and retry only used up calls.
DAILY_QUOTA_WORD = "PerDay"
DAILY_QUOTA_MESSAGE = "Gemini's daily quota is used up (429). Try again tomorrow."
# A retryDelay such as "13s" or "1.5s".
RETRY_DELAY = re.compile(r"([0-9]{1,6})(\.[0-9]{1,9})?s")
# The "format" values Gemini understands; other formats are left out of the schema
# (the gateway's own check still enforces them).
GEMINI_FORMATS = ["date-time", "date", "time"]


# The pause before a rate-limited request is sent again. Tests replace it.
def rate_limit_wait(seconds: float) -> None:
    time.sleep(seconds)


# One word of Gemini's answer, or "" when it does not have the safe shape.
def gemini_word(value) -> str:
    if not isinstance(value, str):
        return ""
    if GEMINI_WORD.fullmatch(value) is None:
        return ""
    return value


# ----- the schema: Pydantic's $defs and $ref inlined -----


def inline_schema(schema: dict) -> dict:
    """The schema without $defs and $ref, which Gemini handles poorly.

    Each {"$ref": "#/$defs/Name"} is replaced by a copy of that definition. A "const"
    becomes a one-value "enum", and a "format" Gemini does not know is left out.
    """
    definitions = schema.get("$defs", {})
    return inline_part(schema, definitions, [])


# names_on_the_way are the definitions we are inside, to refuse a schema that refers to
# itself (it would never end).
def inline_part(part, definitions: dict, names_on_the_way: list[str]):
    if isinstance(part, list):
        items = []
        for item in part:
            items.append(inline_part(item, definitions, names_on_the_way))
        return items
    if not isinstance(part, dict):
        return part
    if "$ref" in part:
        return inline_reference(part, definitions, names_on_the_way)

    result = {}
    for key, value in part.items():
        if key == "$defs":
            continue
        if key == "const":
            result["enum"] = [value]
        elif key == "format":
            if value in GEMINI_FORMATS:
                result["format"] = value
        elif key == "properties":
            # The keys here are field names, not keywords: only their schemas change.
            properties = {}
            for field_name, field_schema in value.items():
                properties[field_name] = inline_part(field_schema, definitions, names_on_the_way)
            result["properties"] = properties
        elif key in ["default", "examples"]:
            # Not on Google's keyword list, and not needed: the gateway checks the answer.
            continue
        elif key in ["enum", "required"]:
            # Plain values, not schemas.
            result[key] = value
        else:
            result[key] = inline_part(value, definitions, names_on_the_way)
    return result


def inline_reference(part: dict, definitions: dict, names_on_the_way: list[str]) -> dict:
    reference = part["$ref"]
    name = reference.removeprefix("#/$defs/")
    if name in names_on_the_way:
        raise ProviderRefused(
            f"The answer's schema cannot be sent to Gemini: {name} refers to itself."
        )
    if name not in definitions:
        raise ProviderRefused(
            f"The answer's schema cannot be sent to Gemini: {name} is not defined."
        )
    result = inline_part(definitions[name], definitions, names_on_the_way + [name])
    # Keys next to the $ref (such as a description) are kept on top of the copy, after
    # the same changes as anywhere else (a "const" becomes an "enum", and so on).
    siblings = {}
    for key, value in part.items():
        if key != "$ref":
            siblings[key] = value
    changed = inline_part(siblings, definitions, names_on_the_way)
    for key, value in changed.items():
        result[key] = value
    return result


# ----- pacing (Gemini's per-minute limit) -----

# One process asks Gemini at most once per gap: the three analysts run in threads, so
# without a pace they hit the per-minute limit together (real runs, 2026-12-23).
PACE_LOCK = threading.Lock()
PACE = {"next_request_at": 0.0}


PACE_MESSAGE = "Gemini is busy at this process's pace."


class NoPaceTurn(ProviderUnavailable):
    """No turn of the pace fits in the attempt's time; no request was sent."""


# Takes the next free turn when it comes within `longest_wait` seconds and returns the
# seconds to wait for it. A turn that does not fit is not taken (the queue does not
# grow for a caller that gives up): NoPaceTurn, which the failover and the gateway's
# retries treat like a busy Gemini (found by the PR 30 review).
def reserve_turn(gap: float, longest_wait: float) -> float:
    with PACE_LOCK:
        current = now()
        start = max(current, PACE["next_request_at"])
        wait = start - current
        if wait >= longest_wait:
            raise NoPaceTurn(PACE_MESSAGE)
        PACE["next_request_at"] = start + gap
        return wait


# The turn a request waits for. All processes take turns together through Redis (spec
# 15a); without Redis this process keeps its own pace.
def take_turn(gap: float, longest_wait: float) -> float:
    try:
        wait = take_shared_turn(gap, longest_wait)
    except SharedPaceUnavailable:
        return reserve_turn(gap, longest_wait)
    if wait is None:
        raise NoPaceTurn(PACE_MESSAGE)
    return wait


# ----- a 429's delay -----


# Whole seconds to wait from a 429 answer, or None when it does not say.
def retry_delay(response: httpx2.Response) -> int | None:
    header = response.headers.get("retry-after", "")
    if header.isascii() and header.isdigit():
        return int(header)
    # A date in Retry-After counts as no delay; look for Google's RetryInfo instead.
    try:
        body = response.json()
    except ValueError:
        return None
    return retry_info_delay(body)


def retry_info_delay(body) -> int | None:
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if not isinstance(error, dict):
        return None
    details = error.get("details")
    if not isinstance(details, list):
        return None
    for detail in details:
        if not isinstance(detail, dict):
            continue
        kind = detail.get("@type", "")
        if not isinstance(kind, str) or not kind.endswith("google.rpc.RetryInfo"):
            continue
        text = detail.get("retryDelay", "")
        if not isinstance(text, str):
            return None
        found = RETRY_DELAY.fullmatch(text)
        if found is None:
            return None
        # "1.5s" is rounded up to 2 whole seconds.
        return math.ceil(float(text[:-1]))
    return None


# True when a 429 answer's QuotaFailure names a daily quota.
def daily_quota_used_up(response: httpx2.Response) -> bool:
    if response.status_code != 429:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    for violation in quota_violations(body):
        quota_id = violation.get("quotaId", "")
        if isinstance(quota_id, str) and DAILY_QUOTA_WORD in quota_id:
            return True
    return False


# The violations listed in the QuotaFailure details of an error body.
def quota_violations(body) -> list[dict]:
    found = []
    if not isinstance(body, dict):
        return found
    error = body.get("error")
    if not isinstance(error, dict):
        return found
    details = error.get("details")
    if not isinstance(details, list):
        return found
    for detail in details:
        if not isinstance(detail, dict):
            continue
        kind = detail.get("@type", "")
        if not isinstance(kind, str) or not kind.endswith("google.rpc.QuotaFailure"):
            continue
        violations = detail.get("violations")
        if not isinstance(violations, list):
            continue
        for violation in violations:
            if isinstance(violation, dict):
                found.append(violation)
    return found


# A whole number of tokens from usageMetadata; a missing or odd value counts as 0.
def token_count(usage: dict, name: str) -> int:
    value = usage.get(name, 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


class GeminiProvider(Provider):
    """Google's Gemini API (https://ai.google.dev). Off unless chosen in the settings."""

    name = "gemini"

    # transport is only given by tests, to answer without the real Gemini API.
    def __init__(
        self,
        url: str,
        model: str,
        api_key: str,
        transport: httpx2.BaseTransport | None = None,
        seconds_between_calls: float = 0.0,
        first_seed: int = FIRST_SEED,
    ):
        self.url = url.rstrip("/")
        self.first_seed = first_seed
        self.seconds_between_calls = seconds_between_calls
        self.model = model
        # The key lives only in this header, never in the URL: the URL is part of the
        # breaker's label, of log lines and of error texts.
        self.api_key_header = {"x-goog-api-key": api_key}
        self.transport = transport
        # Seconds of the attempt the busy waits never use. A FailoverProvider sets it, so
        # its backup still has time to answer (found by the PR 28 review).
        self.keep_for_backup_seconds = 0.0

    # Without the key, so printing the provider never shows it.
    def __repr__(self) -> str:
        return f"GeminiProvider(url={self.url!r}, model={self.model!r})"

    def endpoint(self) -> str:
        return f"{self.url}/v1beta/models/{self.model}:generateContent"

    def request_body(
        self,
        prompt: str,
        schema: dict,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
    ) -> dict:
        # No temperature: Google recommends the default for Gemini 3. A retry still
        # differs, through its own seed (and the gateway's repair note).
        seed = self.first_seed
        if attempt > 1:
            seed = self.first_seed + attempt
        return {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": inline_schema(schema),
                "seed": seed,
                "maxOutputTokens": answer_tokens + GEMINI_THINKING_ROOM,
                # As little thinking as possible, so the tokens go to the answer.
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }

    # The whole request is ended after `timeout` seconds, as for Ollama.
    async def post(self, body: dict, timeout: float) -> httpx2.Response:
        async with asyncio.timeout(timeout):
            async with httpx2.AsyncClient(
                timeout=httpx2.Timeout(timeout), transport=self.transport
            ) as client:
                return await client.post(self.endpoint(), json=body, headers=self.api_key_header)

    # One request. Only the kind of an error is named, never its text.
    def send(self, body: dict, timeout: float) -> httpx2.Response:
        if timeout <= 0:
            raise ProviderTimeout("No time was left to ask the language model.")
        if self.seconds_between_calls > 0:
            # The wait for a turn leaves the backup its time, like the busy waits.
            pace = take_turn(self.seconds_between_calls, timeout - self.keep_for_backup_seconds)
            if pace > 0:
                rate_limit_wait(pace)
                timeout = timeout - pace
        try:
            return asyncio.run(self.post(body, timeout))
        except (TimeoutError, httpx2.TimeoutException):
            raise ProviderTimeout(f"Gemini did not answer within {timeout} seconds.") from None
        except (httpx2.HTTPError, httpx2.InvalidURL) as error:
            raise ProviderUnavailable(
                f"Could not reach Gemini: {type(error).__name__}."
            ) from None

    # Called only from a thread with no running event loop, like OllamaProvider.complete.
    # context_tokens is not used: Gemini's window is far larger than our prompts.
    def complete(
        self,
        prompt: str,
        schema: dict,
        timeout: float,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
        context_tokens: int | None = None,
    ) -> ProviderAnswer:
        if timeout <= 0:
            raise ProviderTimeout("No time was left to ask the language model.")
        body = self.request_body(prompt, schema, attempt, answer_tokens)
        started = now()
        response = self.send(body, timeout)
        if response.status_code in BUSY_CODES:
            response = self.after_busy(response, body, timeout, started)
        self.check_status(response)
        return self.read_answer(response)

    # A 429 or a 503: wait and ask again, at most twice, while the attempt has time left.
    # The wait is the one the answer asks for (a 429's retry delay, at most 60 s), else
    # 3 s, then 8 s. Still busy, or no time for the wait: the gateway's retries and the
    # failover take over.
    def after_busy(
        self, response: httpx2.Response, body: dict, timeout: float, started: float
    ) -> httpx2.Response:
        for busy_wait in BUSY_WAITS:
            self.stop_if_daily_quota(response)
            delay = busy_wait
            asked = None
            if response.status_code == 429:
                asked = retry_delay(response)
                if asked is not None:
                    delay = asked
            time_left = timeout - (now() - started)
            waits = True
            if delay > MOST_RATE_LIMIT_WAIT:
                waits = False
            if time_left < delay + RATE_LIMIT_MARGIN + self.keep_for_backup_seconds:
                waits = False
            # Only numbers and the status code: the evals print these lines, so a
            # rerun shows why a busy wait did or did not help.
            logger.info(
                "gemini busy: model=%s status=%d asked_wait=%s wait=%d seconds_left=%.1f waits=%s",
                self.model,
                response.status_code,
                asked,
                delay,
                time_left,
                waits,
            )
            if not waits:
                break
            rate_limit_wait(delay)
            time_left = timeout - (now() - started)
            try:
                response = self.send(body, time_left)
            except NoPaceTurn:
                # No turn left after the wait: still the busy answer, not a timeout.
                break
            if response.status_code not in BUSY_CODES:
                return response
        self.stop_if_daily_quota(response)
        if response.status_code == 429:
            raise ProviderUnavailable(RATE_LIMIT_MESSAGE)
        raise ProviderUnavailable(f"Gemini answered {response.status_code}.")

    # A used-up daily quota ends the call: no wait, no retry (only numbers in the log).
    def stop_if_daily_quota(self, response: httpx2.Response) -> None:
        if not daily_quota_used_up(response):
            return
        logger.warning("gemini quota: model=%s quota=daily retried=no", self.model)
        raise ProviderQuotaUsedUp(DAILY_QUOTA_MESSAGE)

    def check_status(self, response: httpx2.Response) -> None:
        code = response.status_code
        if code >= 500:
            raise ProviderUnavailable(f"Gemini answered {code}.")
        if code < 400:
            return
        # Only the status word (such as INVALID_ARGUMENT), never the message.
        word = ""
        try:
            error = response.json().get("error", {})
            word = gemini_word(error.get("status"))
        except (ValueError, AttributeError):
            word = ""
        if word == "":
            raise ProviderRefused(f"Gemini answered {code}.")
        raise ProviderRefused(f"Gemini answered {code} {word}.")

    def read_answer(self, response: httpx2.Response) -> ProviderAnswer:
        unreadable = "Gemini sent an answer we could not read."
        try:
            answer = response.json()
        except ValueError:
            raise ProviderUnavailable(unreadable) from None
        if not isinstance(answer, dict):
            raise ProviderUnavailable(unreadable)

        feedback = answer.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            reason = gemini_word(feedback.get("blockReason"))
            if reason == "":
                reason = "BLOCKED"
            raise ProviderContentRefused(f"Gemini refused the request: {reason}.")

        candidates = answer.get("candidates")
        if candidates is None or candidates == []:
            raise ProviderContentRefused("Gemini refused the request: NO_ANSWER.")
        if not isinstance(candidates, list) or not isinstance(candidates[0], dict):
            raise ProviderUnavailable(unreadable)
        candidate = candidates[0]

        text = self.answer_text(candidate)
        if text is None:
            raise ProviderUnavailable(unreadable)
        reason = gemini_word(candidate.get("finishReason"))
        if text == "" and reason in GEMINI_REFUSAL_REASONS:
            raise ProviderContentRefused(f"Gemini refused the request: {reason}.")

        usage = answer.get("usageMetadata")
        if not isinstance(usage, dict):
            usage = {}
        tokens_out = token_count(usage, "candidatesTokenCount")
        tokens_out = tokens_out + token_count(usage, "thoughtsTokenCount")
        # A candidate with no text for any other reason (MAX_TOKENS, STOP, ...) gives
        # "", which the gateway counts as invalid output and retries.
        return ProviderAnswer(
            text=text,
            tokens_in=token_count(usage, "promptTokenCount"),
            tokens_out=tokens_out,
            model=self.model,
        )

    # The joined text of the parts that are not thoughts; None when the shape is wrong.
    def answer_text(self, candidate: dict) -> str | None:
        content = candidate.get("content", {})
        if not isinstance(content, dict):
            return None
        parts = content.get("parts", [])
        if not isinstance(parts, list):
            return None
        texts = []
        for part in parts:
            if not isinstance(part, dict):
                return None
            if part.get("thought") is True:
                continue
            text = part.get("text")
            if text is None:
                continue
            if not isinstance(text, str):
                return None
            texts.append(text)
        return "".join(texts)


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


# ---------- Rerankers (spec 06b) ----------

# The model name of the lexical reranker, for the log line.
LEXICAL_RERANKER_MODEL = "lexical-words-v1"


class Reranker:
    name = "reranker"
    model = "unknown"

    # One score per passage, in the passages' order; a higher score is a better match.
    # gateway.py runs this in a worker thread with a time limit and checks the scores.
    def scores(self, question: str, passages: list[str]) -> list:
        raise NotImplementedError


# The words of a text in one standard form: NFKC, lower case, WORD_PATTERN words.
def normal_words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    return WORD_PATTERN.findall(text)


# The share of the question's content words found in the passage (0 to 1).
# A question without content words scores 0 against every passage.
def lexical_score(question_words: list[str], passage: str) -> float:
    if len(question_words) == 0:
        return 0.0
    passage_words = normal_words(passage)
    found = 0
    for word in question_words:
        # same_word: "covenant" matches "covenants".
        if has_same_word(word, passage_words):
            found = found + 1
    return found / len(question_words)


class LexicalReranker(Reranker):
    """A deterministic reranker for tests and CI: counts the question's content words."""

    name = "lexical"
    model = LEXICAL_RERANKER_MODEL

    def scores(self, question: str, passages: list[str]) -> list:
        question = unicodedata.normalize("NFKC", question).lower()
        question_words = content_words(question)
        scores = []
        for passage in passages:
            scores.append(lexical_score(question_words, passage))
        return scores


# The cross-encoders made so far in this process, by (model, folder), and the lock that
# makes sure only one thread creates one. A failed creation is not kept, so the next
# call tries again.
CROSS_ENCODERS = {}
CROSS_ENCODER_LOCK = threading.Lock()


# fastembed's cross-encoder class, imported only when it is needed (it is slow to
# import). Tests replace this function with one that returns a fake class.
def cross_encoder_class():
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    return TextCrossEncoder


# The one cross-encoder of this process for the model and folder, created on first use.
# local_files_only=True: a request never downloads anything, and a missing model fails
# at once. threads=1: one search never takes every core of the computer.
def load_cross_encoder(model: str, folder: Path):
    key = (model, str(folder))
    with CROSS_ENCODER_LOCK:
        if key in CROSS_ENCODERS:
            return CROSS_ENCODERS[key]
        encoder_class = cross_encoder_class()
        encoder = encoder_class(
            model_name=model, cache_dir=str(folder), threads=1, local_files_only=True
        )
        CROSS_ENCODERS[key] = encoder
        return encoder


class CrossEncoderReranker(Reranker):
    """A free cross-encoder on this computer (fastembed, ONNX). It reads the question and
    each passage together. The model must have been downloaded first."""

    name = "cross_encoder"

    def __init__(self, model: str, folder: Path):
        self.model = model
        self.folder = folder

    def scores(self, question: str, passages: list[str]) -> list:
        # Only the error type is named: an error's message could hold the texts.
        try:
            encoder = load_cross_encoder(self.model, self.folder)
        except Exception as error:
            raise ProviderUnavailable(
                f"load_failed:{type(error).__name__}"
            ) from None
        try:
            # rerank() gives a generator, so the work (and any error) happens in list().
            raw_scores = list(encoder.rerank(question, passages))
            scores = []
            for score in raw_scores:
                # fastembed gives numpy numbers; the gateway checks plain numbers.
                scores.append(float(score))
        except Exception as error:
            raise ProviderUnavailable(
                f"scoring_failed:{type(error).__name__}"
            ) from None
        return scores


# Downloads the reranker model into the folder, once (`python -m ai.reranker_download`).
# Never called by a request, a test, CI or the evals: they use local_files_only.
def download_reranker_model(model: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    encoder_class = cross_encoder_class()
    encoder_class(model_name=model, cache_dir=str(folder), threads=1)


# ---------- Failover (spec 11a) ----------


# The time in seconds. Tests and the failover eval replace it with a fake clock.
def now() -> float:
    return time.monotonic()


# How a provider is named in the breaker's and the failover's log lines, and the key of
# its breaker: "<name>/<model>@<url>" when it has a URL (Ollama), else "<name>/<model>".
def provider_label(provider: Provider) -> str:
    label = f"{provider.name}/{provider.model}"
    url = getattr(provider, "url", None)
    if url is None:
        return label
    return label + "@" + url.rstrip("/")


# The word for a failure in the "model failover:" line.
def failure_reason(error: BaseException) -> str:
    if isinstance(error, ProviderTimeout):
        return "timeout"
    if isinstance(error, ProviderUnavailable):
        return "unavailable"
    if isinstance(error, ProviderRefused):
        return "refused"
    return "unexpected"


class FailoverProvider(Provider):
    """A main model with a backup. Each has a circuit breaker (ai/breaker.py).

    complete() asks the main model when its breaker allows it. When the main model
    fails with an error, the backup is asked in the same attempt, with the time that
    is left. When it times out, its time is used up: the error goes back to generate(),
    whose next attempt finds the breaker open and goes to the backup.
    """

    name = "failover"

    # full_timeout_seconds is LLM_TIMEOUT_SECONDS: only a timeout that had all of it
    # opens the main model's breaker at once (spec 11a, R4).
    def __init__(
        self,
        main: Provider,
        backup: Provider,
        cooldown_seconds: float,
        full_timeout_seconds: float,
    ):
        self.main = main
        self.backup = backup
        self.model = main.model
        self.full_timeout_seconds = full_timeout_seconds
        self.main_label = provider_label(main)
        self.backup_label = provider_label(backup)
        # A busy Gemini as the main model waits only while half of an attempt is left
        # for the backup.
        if isinstance(main, GeminiProvider):
            main.keep_for_backup_seconds = full_timeout_seconds / 2
        self.main_breaker = breaker_for(self.main_label, cooldown_seconds)
        self.backup_breaker = breaker_for(self.backup_label, cooldown_seconds)

    def complete(
        self,
        prompt: str,
        schema: dict,
        timeout: float,
        attempt: int = 1,
        answer_tokens: int = MAX_ANSWER_TOKENS,
        context_tokens: int | None = None,
    ) -> ProviderAnswer:
        arguments = (prompt, schema, attempt, answer_tokens, context_tokens)
        ticket = self.main_breaker.allow()
        if ticket is None:
            # The main model is switched off for now: straight to the backup.
            return self.ask_backup(arguments, timeout)

        started = now()
        try:
            answer = ask_with_breaker(
                self.main, self.main_breaker, ticket, arguments, timeout,
                self.full_timeout_seconds,
            )
        except ProviderTimeout:
            # The attempt's time is used up; generate() tries again.
            raise
        except Exception as error:
            time_left = timeout - (now() - started)
            if time_left <= 0:
                raise
            logger.warning(
                "model failover: from=%s to=%s reason=%s",
                self.main_label,
                self.backup_label,
                failure_reason(error),
            )
            metrics.count_failover(failure_reason(error))
            # On the model.attempt span (spec 11d): labels only, never a URL.
            tracing.add_event(
                "model.failover",
                {
                    "finsight.reason": failure_reason(error),
                    "finsight.from": metrics.metric_model_label(self.main_label),
                    "finsight.to": metrics.metric_model_label(self.backup_label),
                },
            )
            return self.ask_backup(arguments, time_left)
        answer.provider = self.main.name
        return answer

    def ask_backup(self, arguments: tuple, timeout: float) -> ProviderAnswer:
        ticket = self.backup_breaker.allow()
        if ticket is None:
            raise ProviderUnavailable(
                "no model is available: the main and the backup model are both failing"
            )
        answer = ask_with_breaker(
            self.backup, self.backup_breaker, ticket, arguments, timeout,
            self.full_timeout_seconds,
        )
        answer.provider = self.backup.name
        answer.from_backup = True
        return answer


# Asks one provider and tells its breaker how it went. The result is recorded in every
# case, also for an error nobody expected (a BaseException such as a cancelled task),
# so a half-open breaker never waits for a trial that will never report (R4b).
def ask_with_breaker(
    provider: Provider,
    breaker: CircuitBreaker,
    ticket: Ticket,
    arguments: tuple,
    timeout: float,
    full_timeout_seconds: float,
) -> ProviderAnswer:
    prompt, schema, attempt, answer_tokens, context_tokens = arguments
    limits = {}
    if answer_tokens != MAX_ANSWER_TOKENS:
        limits["answer_tokens"] = answer_tokens
    if context_tokens is not None:
        limits["context_tokens"] = context_tokens
    succeeded = False
    full_timeout = False
    try:
        answer = provider.complete(prompt, schema, timeout, attempt, **limits)
        succeeded = True
        return answer
    except ProviderContentRefused:
        # The model answered (and refused the content): it is working (spec 11e review).
        succeeded = True
        raise
    except ProviderTimeout:
        # Only a timeout that had the whole LLM_TIMEOUT_SECONDS opens the breaker at once;
        # one cut short by the call's deadline counts as an ordinary failure.
        full_timeout = timeout >= full_timeout_seconds
        raise
    finally:
        if succeeded:
            breaker.record_success(ticket)
        else:
            breaker.record_failure(ticket, timeout=full_timeout)


# ---------- Choosing one ----------


# The main model of the settings.
def main_provider(settings) -> Provider:
    if settings.provider == "ollama":
        return OllamaProvider(settings.ollama_url, settings.ollama_model)
    if settings.provider == "gemini":
        return GeminiProvider(
            settings.gemini_url,
            settings.gemini_model,
            settings.gemini_api_key,
            seconds_between_calls=settings.gemini_seconds_between_calls,
            first_seed=settings.gemini_seed,
        )
    return MockProvider(settings.mock_mode)


# The backup model of the settings. A mock backup always answers normally (R3).
def backup_provider(settings) -> Provider:
    if settings.fallback_provider == "ollama":
        return OllamaProvider(settings.ollama_fallback_url, settings.ollama_fallback_model)
    if settings.fallback_provider == "gemini":
        # A Gemini backup of a Gemini main is its second model; of any other main, the
        # Gemini main model setting.
        model = settings.gemini_model
        if settings.provider == "gemini":
            model = settings.gemini_fallback_model
        return GeminiProvider(
            settings.gemini_url,
            model,
            settings.gemini_api_key,
            seconds_between_calls=settings.gemini_seconds_between_calls,
            first_seed=settings.gemini_seed,
        )
    return MockProvider("normal")


# A FastAPI dependency: routes ask for it with Depends(get_provider),
# and tests replace it with app.dependency_overrides.
# With no backup set it is the main model itself, exactly as before spec 11a.
def get_provider() -> Provider:
    settings = read_settings()
    main = main_provider(settings)
    if settings.fallback_provider == "":
        return main
    backup = backup_provider(settings)
    return FailoverProvider(
        main, backup, settings.breaker_cooldown_seconds, settings.timeout_seconds
    )


# A FastAPI dependency like get_provider: routes ask for it with Depends(get_embedder),
# and tests replace it with app.dependency_overrides.
def get_embedder() -> Embedder:
    settings = read_settings()
    if settings.embedding_provider == "ollama":
        return OllamaEmbedder(settings.ollama_url, settings.ollama_embed_model)
    return MockEmbedder()


# The reranker the settings choose (spec 06b), or None when RERANKER is "none".
def get_reranker() -> Reranker | None:
    settings = read_settings()
    if settings.reranker == "lexical":
        return LexicalReranker()
    if settings.reranker == "cross_encoder":
        return CrossEncoderReranker(settings.reranker_model, settings.reranker_cache_folder)
    return None
