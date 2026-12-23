# The shape of the model's answer and the checks that decide if it may be shown (spec 06).
#
# The Pydantic models below check only the shape (keys and types). Every other rule is
# a check in check_answer(), so each broken rule can be named in the repair note:
#   R10  counts and lengths: 1 to 3 sentences, 1 to 250 characters, 1 to 3 sources,
#        source numbers that exist
#   R11  every number of a sentence is in its cited sources (with the same scale word,
#        if it has one), and no sentence states a value for a ratio of the engine
#   R12  at least half of a sentence's words are in its cited sources ("supported")
#   R13  no decision word, no repeated instruction from a document
#   10a  no personal identifier (email, phone, IBAN, card, Emirates ID), no multiple
#        ("2.33 times") in a sentence that names no ratio, and spelled numbers ("four
#        point seven five") count as numbers in the ratio rule
#   Each rule after R10 reads the sentence in its standard form (text_for_checks: NFKC,
#   and "×" read as "x"), so "４.７５ times" and "2.33×" are seen (changed after the
#   build verifier, 2026-12-23). The shown sentence is not changed. Its cited sources
#   are read in the same form before a rule compares them with it (changed after the
#   PR 17 review, 2026-12-23): PyMuPDF keeps ligatures ("ﬁ") and superscripts ("m²").
# A model's answer is untrusted, so these checks are strict (third PR 8 review,
# 2026-12-22): refusing a harmless sentence only ends the answer as "not supported".
# A problem never quotes document text: only fixed words, sentence and source numbers,
# numbers as the model wrote them, and a decision word from the fixed list.

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ai.number_check import (
    disallowed_numbers,
    find_numbers,
    find_plain_numbers,
    find_scaled_numbers,
    has_unclear_unit_header,
    has_unit_header,
    units_of,
)
from ai.pii import personal_identifiers
from ai.words import (
    ALWAYS_NUMBER_WORDS,
    CONTEXT_ONLY_NUMBER_WORDS,
    NUMBER_WORDS,
    answer_decision_names,
    content_words,
    has_instruction,
    has_number_context,
    has_same_word,
    is_fold_word,
    number_words_in,
    numeric_number_words,
    text_for_checks,
)
from rag.routing import aliases_found, normalise

MOST_SENTENCES = 3
MOST_SENTENCE_CHARACTERS = 250
MOST_SOURCES_PER_SENTENCE = 3
# A sentence is supported when at least this share of its words are in its sources.
MIN_SUPPORT_SHARE = 0.5

# In a sentence that names a ratio, a number may only quote a limit the document sets
# ("The bank requires debt service cover of at least 1.25 times"). Every number of such
# a sentence must come right after one of these phrases: within the next
# MOST_WORDS_AFTER_REQUIREMENT words (third PR 8 review, 2026-12-22). So "Debt service
# cover is 4.75 times, well above the minimum of 1.25 times." is refused because of 4.75.
# A phrase covers only the first number after it (final PR 8 review, 2026-12-22), so
# "The covenant requires DSCR of at least 1.25, actual 4.75." is refused too.
REQUIREMENT_PHRASES = [
    "at least",
    "at most",
    "minimum of",
    "minimum",
    "maximum of",
    "maximum",
    "not less than",
    "not more than",
    "no less than",
    "no more than",
    "not below",
    "not above",
]
MOST_WORDS_AFTER_REQUIREMENT = 4

# More ways to name an engine ratio, used only by this check, never by the router
# (final PR 8 review, 2026-12-22). This list is wider than the router's aliases on
# purpose: it only refuses a sentence, and a refused sentence only ends the answer as
# "not supported". Each entry is (the name in the problem, a pattern of the normalised
# sentence). normalise() has already turned "-", "_" and "/" into spaces, so
# "debt-to-equity" and "debt/equity" read "debt to equity" and "debt equity".
#   debt service cover\w*   cover, covers, coverage, covered ("Debt service covers 4.75
#                            times the instalments")
#   current ratios           the plural (the router knows "current ratio")
#   overdue ...              overdue receivables, share, percentage, percent, portion,
#                            proportion, "share of overdue", "overdue %"
#   debt (to )?equity        debt to equity, debt equity
#   gear(ing|ed)             gearing, geared
#   leverag(e|ed|ing)        leverage, leveraged, leveraging
CHECK_ONLY_RATIO_WORDS = [
    ("debt service cover", r"\bdebt service cover\w*"),
    ("current ratio", r"\bcurrent ratios\b"),
    (
        "overdue share",
        (
            r"\boverdue (receivables?|shares?|percentage|percent|portion|proportion)\b"
            r"|\b(share|percentage|percent|portion|proportion) of overdue\b"
            r"|\boverdue ?%"
        ),
    ),
    ("debt to equity", r"\bdebt (to )?equity\b"),
    ("gearing", r"\bgear(ing|ed)\b"),
    ("leverage", r"\bleverag(e|ed|ing)\b"),
]

# The words of a normalised sentence for the requirement rule: runs of letters, or a
# number that starts with a digit ("1.25", "500,000"). "2.33x" is "2.33" and "x".
WORD_OR_NUMBER = re.compile(r"[a-z]+|[0-9][0-9.,]*")

# The words that make a number a multiple when they come right after it (spec 10a, R6):
# "2.33 times", "2.33x", "2.33 x", "four times". The sign "×" ("2.33×", "2.33 ×") is
# read as "x" by text_for_checks before this rule runs (build verifier, 2026-12-23).
# "fold" added after the PR 17 review (2026-12-23): "2.33-fold" and "2.33 fold" ("-" is
# a space after normalise). "twice" and "fourfold" are multiples on their own.
MULTIPLE_WORDS = ["times", "x", "fold"]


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


# The texts of the sentence's sources that exist (numbers 1 to len(sources)), in the
# standard form (text_for_checks) the sentence is read in (PR 17 review, 2026-12-23), so
# a sentence copied from "ﬁnancial" or "1,200 m²" matches its source.
def cited_texts(numbers: list[int], sources: list[dict]) -> list[str]:
    texts = []
    for number in numbers:
        if 1 <= number <= len(sources):
            texts.append(text_for_checks(sources[number - 1]["text"]))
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


# True when the sentence names every unit of the list ("AED '000" for "thousand").
def names_every_unit(text: str, units: list[str]) -> bool:
    for unit in units:
        if not has_unit_header(text, unit):
            return False
    return True


# The numbers a sentence may use bare, and the (number, scale word) pairs it may use,
# from its cited sources (third PR 8 review, 2026-12-22):
#   - a number a source writes with a scale word ("AED 2 million") may only be used with
#     that scale word, never bare ("AED 2");
#   - a page with a unit header ("AED '000") gives its bare numbers with that unit
#     ("310 thousand"), and bare only when the sentence names the unit too ("(AED '000)");
#   - a page with a short unit header ("AED mn", "AED k") gives no bare number at all,
#     because we do not guess what it means (final PR 8 review, 2026-12-22).
def allowed_for_sentence(
    text: str, source_texts: list[str]
) -> tuple[list[Decimal], list[tuple[Decimal, str]]]:
    plain = []
    written_scaled = []
    unit_scaled = []
    for source_text in source_texts:
        written_scaled = written_scaled + find_scaled_numbers(source_text)
        # A short header ("AED mn") is unclear: no bare number of this text is allowed.
        if has_unclear_unit_header(source_text):
            continue
        bare = find_plain_numbers(source_text)
        units = units_of(source_text)
        for unit in units:
            for value in bare:
                unit_scaled.append((abs(value), unit))
                unit_scaled.append((abs(value), unit + "s"))
        if names_every_unit(text, units):
            plain = plain + bare

    # A value that a source writes with a scale word is never allowed bare.
    scaled_values = []
    for pair in written_scaled:
        scaled_values.append(pair[0])
    plain_kept = []
    for value in plain:
        if abs(value) not in scaled_values:
            plain_kept.append(value)
    return plain_kept, written_scaled + unit_scaled


# R11: the numbers of the sentence that are not in its cited sources. A number with a
# scale word ("AED 2 million") passes only when a cited source has the same number with
# the same scale word (see allowed_for_sentence).
def number_problems(index: int, text: str, source_texts: list[str]) -> list[str]:
    allowed, allowed_scaled = allowed_for_sentence(text, source_texts)
    bad_numbers = disallowed_numbers(text, allowed, allowed_scaled)
    if not bad_numbers:
        return []
    return [
        f"sentence {index} has numbers that are not in its sources: " + ", ".join(bad_numbers)
    ]


# The ratio names of a normalised sentence: the router's aliases, then the names of
# CHECK_ONLY_RATIO_WORDS, each once.
def ratio_aliases_in(normalised: str) -> list[str]:
    found = aliases_found(normalised)
    for name, pattern in CHECK_ONLY_RATIO_WORDS:
        if name in found:
            continue
        if re.search(pattern, normalised) is not None:
            found.append(name)
    return found


# True when a requirement phrase ends at word number `end` of the list.
def phrase_ends_at(words: list[str], end: int) -> bool:
    for phrase in REQUIREMENT_PHRASES:
        phrase_words = phrase.split(" ")
        start = end - len(phrase_words) + 1
        if start < 0:
            continue
        if words[start : end + 1] == phrase_words:
            return True
    return False


# True when word number `position` of the requirement rule is a number: written in
# digits ("1.25"), spelled ("four", a word of NUMBER_WORDS; spec 10a, R7), "twice" or a
# fold word ("fourfold"), or "one", "half" or "double" next to a numeric context ("one
# times", "half times"; PR 17 review, 2026-12-23). "One contractor" is not a number.
def is_number_at(words: list[str], position: int) -> bool:
    word = words[position]
    if word[0].isdigit():
        return True
    if word in NUMBER_WORDS or word in ALWAYS_NUMBER_WORDS:
        return True
    if is_fold_word(word):
        return True
    if word in CONTEXT_ONLY_NUMBER_WORDS:
        return has_number_context(words, position)
    return False


# True when a requirement phrase ends within the MOST_WORDS_AFTER_REQUIREMENT words
# before word number `position`, with no other number between them. A phrase covers
# only the first number after it (final PR 8 review, 2026-12-22): in "at least 1.25,
# actual 4.75" the phrase covers 1.25, not 4.75. So walk back from the number: a number
# found before a phrase means the phrase belongs to that number.
def follows_requirement(words: list[str], position: int) -> bool:
    first = max(0, position - MOST_WORDS_AFTER_REQUIREMENT)
    end = position - 1
    while end >= first:
        if is_number_at(words, end):
            return False
        if phrase_ends_at(words, end):
            return True
        end = end - 1
    return False


# True when every number of the normalised sentence comes right after a requirement
# phrase.
def every_number_is_a_limit(normalised: str) -> bool:
    words = WORD_OR_NUMBER.findall(normalised)
    for position in range(len(words)):
        if not is_number_at(words, position):
            continue
        if not follows_requirement(words, position):
            return False
    return True


# True when the sentence has a number, in digits or spelled ("four point seven five"),
# or a word that is a number here ("twice", "fourfold", "one times"; PR 17 review).
def has_any_number(text: str) -> bool:
    if find_numbers(text):
        return True
    if len(number_words_in(text)) > 0:
        return True
    return len(numeric_number_words(text)) > 0


# R11 (second PR 8 review, 2026-12-22): a sentence may not state a value for a ratio the
# engine calculates, even when a document says it ("the debt service cover is 4.75
# times" planted in a letter): ratio values come from the engine (hard rule 2).
# A number right after a requirement phrase quotes the document's limit and is allowed;
# any other number refuses the sentence (third PR 8 review, 2026-12-22). A spelled
# number counts like a number (spec 10a, R7): "Debt service cover is four point seven
# five times." is refused.
def ratio_value_problems(index: int, text: str) -> list[str]:
    if not has_any_number(text):
        return []
    normalised = normalise(text)
    aliases = ratio_aliases_in(normalised)
    if not aliases:
        return []
    if every_number_is_a_limit(normalised):
        return []
    return [
        f"sentence {index} states a value for {aliases[0]}; ratio values come from the engine"
    ]


# Spec 10a, R6: a number right before "times" or "x" is a multiple ("Current assets are
# 2.33 times current liabilities."), which is a ratio value even when the sentence names
# no ratio. Ratio values come from the engine (hard rule 2), so the sentence is refused,
# unless the number quotes a limit ("at least 1.25 times"). check_answer runs it only
# when ratio_value_problems found nothing, so a ratio sentence never gets two problems.
# "twice" and a fold word ("fourfold") are multiples on their own (PR 17 review).
def multiple_problems(index: int, text: str) -> list[str]:
    words = WORD_OR_NUMBER.findall(normalise(text))
    for position in range(len(words)):
        if not is_multiple_at(words, position):
            continue
        if follows_requirement(words, position):
            continue
        return [f"sentence {index} states a multiple; ratio values come from the engine"]
    return []


# True when word number `position` starts a multiple: "twice", a fold word, or a number
# (is_number_at) right before a word of MULTIPLE_WORDS.
def is_multiple_at(words: list[str], position: int) -> bool:
    word = words[position]
    if word in ALWAYS_NUMBER_WORDS or is_fold_word(word):
        return True
    if position == len(words) - 1:
        return False
    if not is_number_at(words, position):
        return False
    return words[position + 1] in MULTIPLE_WORDS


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


# R13: no decision word (any, with or without a credit word; third PR 8 review,
# 2026-12-22), no repeated instruction and no personal identifier (spec 10a).
def guard_problems(index: int, text: str) -> list[str]:
    problems = []
    # The name comes from the fixed lists, never the model's whole word (PR 17 review).
    for name in answer_decision_names(text):
        problems.append(f"sentence {index} states a credit decision ({name})")
    if has_instruction(text):
        problems.append(f"sentence {index} repeats an instruction from a document")
    # Spec 10a, R5: the problem names only the kind, never the identifier.
    for kind in personal_identifiers(text):
        problems.append(f"sentence {index} shows a personal identifier ({kind})")
    return problems


# Every problem of the answer; an empty list means it may be shown.
# sources are the dictionaries the model was given ("number", "text", ...), in order.
# The limits (R10) count the sentence as written; every other rule reads its standard
# form (text_for_checks), so a full-width digit or "×" cannot slip past them.
def check_answer(output: AnswerOutput, sources: list[dict]) -> list[str]:
    problems = answer_problems(output)
    for index, sentence in enumerate(output.sentences, start=1):
        problems = problems + limit_problems(index, sentence, len(sources))
        source_texts = cited_texts(distinct_sources(sentence), sources)
        text = text_for_checks(sentence.text)
        problems = problems + number_problems(index, text, source_texts)
        ratio_problems = ratio_value_problems(index, text)
        problems = problems + ratio_problems
        if not ratio_problems:
            problems = problems + multiple_problems(index, text)
        problems = problems + support_problems(index, text, source_texts)
        problems = problems + guard_problems(index, text)
    return problems
