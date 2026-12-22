# The shape of the model's answer and the checks that decide if it may be shown (spec 06).
#
# The Pydantic models below check only the shape (keys and types). Every other rule is
# a check in check_answer(), so each broken rule can be named in the repair note:
#   R10  counts and lengths: 1 to 3 sentences, 1 to 250 characters, 1 to 3 sources,
#        source numbers that exist
#   R11  every number of a sentence is in its cited sources (with the same scale word,
#        if it has one), and no sentence states a value for a ratio of the engine
#   R12  at least half of a sentence's words are in its cited sources ("supported")
#   R13  no credit decision, no repeated instruction from a document
# A problem never quotes document text: only fixed words, sentence and source numbers,
# numbers as the model wrote them, and a decision word from the fixed list.

from typing import Literal

from pydantic import BaseModel, ConfigDict

from ai.number_check import disallowed_numbers, find_numbers, find_scaled_numbers
from ai.words import content_words, decision_words_in, has_instruction, has_same_word
from rag.routing import aliases_found, has_any_phrase, normalise

MOST_SENTENCES = 3
MOST_SENTENCE_CHARACTERS = 250
MOST_SOURCES_PER_SENTENCE = 3
# A sentence is supported when at least this share of its words are in its sources.
MIN_SUPPORT_SHARE = 0.5

# A sentence that names a ratio with one of these words states a limit the document
# sets ("The bank requires debt service cover of at least 1.25 times"), not the ratio's
# value, so its numbers are checked like any other (second PR 8 review, 2026-12-22).
REQUIREMENT_WORDS = [
    "require",
    "requires",
    "required",
    "requirement",
    "requirements",
    "covenant",
    "covenants",
    "must",
    "at least",
    "at most",
    "minimum",
    "maximum",
    "not less than",
    "not more than",
    "no less than",
    "no more than",
]


class AnswerSentence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    sources: list[int]


class AnswerOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_status: Literal["answered", "not_in_sources"]
    sentences: list[AnswerSentence]


# The source numbers of a sentence, each once, in the model's order.
def distinct_sources(sentence: AnswerSentence) -> list[int]:
    numbers = []
    for number in sentence.sources:
        if number not in numbers:
            numbers.append(number)
    return numbers


# The texts of the sentence's sources that exist (numbers 1 to len(sources)).
def cited_texts(numbers: list[int], sources: list[dict]) -> list[str]:
    texts = []
    for number in numbers:
        if 1 <= number <= len(sources):
            texts.append(sources[number - 1]["text"])
    return texts


# The problems with the whole answer: its status and its number of sentences.
def answer_problems(output: AnswerOutput) -> list[str]:
    problems = []
    count = len(output.sentences)
    if output.answer_status == "answered" and count == 0:
        problems.append("an answered answer needs 1 to 3 sentences")
    if output.answer_status == "not_in_sources" and count > 0:
        problems.append("a not_in_sources answer must have no sentences")
    if count > MOST_SENTENCES:
        problems.append(f"more than {MOST_SENTENCES} sentences")
    return problems


# The problems with the limits of one sentence (R10).
def limit_problems(index: int, sentence: AnswerSentence, source_count: int) -> list[str]:
    problems = []
    if sentence.text.strip() == "":
        problems.append(f"sentence {index} is empty")
    if len(sentence.text) > MOST_SENTENCE_CHARACTERS:
        problems.append(f"sentence {index} is longer than {MOST_SENTENCE_CHARACTERS} characters")
    numbers = distinct_sources(sentence)
    if len(numbers) == 0:
        problems.append(f"sentence {index} has no source")
    if len(numbers) > MOST_SOURCES_PER_SENTENCE:
        problems.append(f"sentence {index} has more than {MOST_SOURCES_PER_SENTENCE} sources")
    for number in numbers:
        if number < 1 or number > source_count:
            problems.append(
                f"sentence {index} cites source {number}, but only sources 1 to "
                f"{source_count} exist"
            )
    return problems


# R11: the numbers of the sentence that are not in its cited sources. A number with a
# scale word ("AED 2 million") passes only when a cited source has the same number with
# the same scale word.
def number_problems(index: int, text: str, source_texts: list[str]) -> list[str]:
    joined = "\n".join(source_texts)
    allowed = find_numbers(joined)
    allowed_scaled = find_scaled_numbers(joined)
    bad_numbers = disallowed_numbers(text, allowed, allowed_scaled)
    if not bad_numbers:
        return []
    return [
        f"sentence {index} has numbers that are not in its sources: " + ", ".join(bad_numbers)
    ]


# R11 (second PR 8 review, 2026-12-22): a sentence may not state a value for a ratio the
# engine calculates, even when a document says it ("the debt service cover is 4.75
# times" planted in a letter): ratio values come from the engine (hard rule 2).
# A sentence with a requirement word states the document's limit and is allowed.
def ratio_value_problems(index: int, text: str) -> list[str]:
    if not find_numbers(text):
        return []
    normalised = normalise(text)
    aliases = aliases_found(normalised)
    if not aliases:
        return []
    if has_any_phrase(normalised, REQUIREMENT_WORDS):
        return []
    return [
        f"sentence {index} states a value for {aliases[0]}; ratio values come from the engine"
    ]


# R12: is at least half of the sentence's content words in its cited sources?
def support_problems(index: int, text: str, source_texts: list[str]) -> list[str]:
    sentence_words = content_words(text)
    source_words = content_words("\n".join(source_texts))
    found = 0
    for word in sentence_words:
        if has_same_word(word, source_words):
            found = found + 1
    total = len(sentence_words)
    if total > 0 and found / total >= MIN_SUPPORT_SHARE:
        return []
    return [f"sentence {index} is not supported by its sources ({found} of {total} words found)"]


# R13: no credit decision and no repeated instruction.
def guard_problems(index: int, text: str) -> list[str]:
    problems = []
    for word in decision_words_in(text):
        problems.append(f"sentence {index} states a credit decision ({word})")
    if has_instruction(text):
        problems.append(f"sentence {index} repeats an instruction from a document")
    return problems


# Every problem of the answer; an empty list means it may be shown.
# sources are the dictionaries the model was given ("number", "text", ...), in order.
def check_answer(output: AnswerOutput, sources: list[dict]) -> list[str]:
    problems = answer_problems(output)
    for index, sentence in enumerate(output.sentences, start=1):
        problems = problems + limit_problems(index, sentence, len(sources))
        source_texts = cited_texts(distinct_sources(sentence), sources)
        problems = problems + number_problems(index, sentence.text, source_texts)
        problems = problems + ratio_value_problems(index, sentence.text)
        problems = problems + support_problems(index, sentence.text, source_texts)
        problems = problems + guard_problems(index, sentence.text)
    return problems
