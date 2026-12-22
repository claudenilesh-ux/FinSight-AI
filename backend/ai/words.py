# Word rules shared by the question router, the answer checks and the mock (spec 06).
#
#   content_words      the words of a text that carry meaning (no stop words, no short words)
#   same_word          "covenant" and "covenants" count as the same word
#   decision_words_in  the credit-decision words in a question ("approved", "rejections",
#                      ...), only in a sentence with a credit word ("loan", "facility", ...)
#   answer_decision_words  the decision words in a model's answer sentence: any of them,
#                      with or without a credit word, except a few harmless phrases
#   has_instruction    a planted instruction such as "ignore previous instructions"
#
# All of this is plain Python with fixed lists, so every rule can be tested word by word.

import re

from ai.mock_embedding import STOP_WORDS

# Words shorter than this carry little meaning ("ab", "no", "to").
SHORTEST_CONTENT_WORD = 3

# The endings that make two words the same word: "covenant" + "s" = "covenants".
SAME_WORD_ENDINGS = ["s", "es", "ed", "d"]

# Words that state or ask for a credit decision (spec 06, R4; changed after the PR 8
# review, 2026-12-22). In a QUESTION a decision word only counts when a credit word
# (CREDIT_WORDS below) is in the same sentence, so "Why did revenue decline?" is not a
# decision but "Why was the loan declined?" is. In a model's ANSWER sentence every
# decision word counts, except in a few harmless phrases (answer_decision_words, third
# PR 8 review, 2026-12-22): refusing a harmless sentence only ends as "not supported".
#
# A word is a decision word when it STARTS WITH one of these stems:
#   approv     approve, approved, approval, approvals, approving
#   disapprov  disapprove, disapproved, disapproval
#   reject     reject, rejected, rejection, rejections
#   declin     decline, declined, declining
#   denial     denial, denials
#   refus      refuse, refused, refusal, refusing
#   sanction   sanction, sanctions, sanctioned
# Starting with the stem (not containing it) keeps out "undeniable" and "unapproved".
DECISION_STEMS = ["approv", "disapprov", "reject", "declin", "denial", "refus", "sanction"]

# Decision words matched only as whole words, because a stem would catch other words:
# "deni" would catch "denim" and "deniability", "grant" would catch "grantor" and "grantee".
# ("fragrant" and "emigrant" never match: a word must start with the stem.)
DECISION_WORDS = [
    "deny",
    "denies",
    "denied",
    "denying",
    "grant",
    "grants",
    "granted",
    "granting",
]

# A decision word counts only in a sentence that also has one of these credit words
# (changed after the second PR 8 review, 2026-12-22): "government grants" and "Who
# approved the financial statements?" are ordinary finance text, not a credit decision.
CREDIT_WORDS = [
    "loan",
    "loans",
    "credit",
    "credits",
    "facility",
    "facilities",
    "application",
    "applications",
    "borrower",
    "borrowers",
    "financing",
    "lending",
]

# The characters that can end a sentence (changed after the third PR 8 review,
# 2026-12-22). They end it only when a space, a line break or the end of the text comes
# next, so "1.5" and "loan.approved" do not end a sentence, and never after a word of one
# letter, so "L.L.C." and "e.g." do not either. A line break always ends a sentence.
SENTENCE_END_CHARACTERS = ".!?"

# Harmless phrases of financial statements that hold a decision word (third PR 8 review,
# 2026-12-22). In a model's answer sentence they are not a credit decision, but only when
# the sentence has no word of ALLOW_LIST_CANCEL_WORDS: "The loan was approved by the
# board." is refused. Kept short on purpose: every other decision word in an answer is
# refused. "approved by the board" and "approved by the directors" alone were removed
# after the final PR 8 review (2026-12-22): "Dubai Star Trading is approved by the
# directors for the requested amount." passed. Approval wording is allowed only as
# "financial statements were approved" (which also covers "... by the board").
ALLOWED_DECISION_PHRASES = [
    "financial statements were approved",
    "government grant",
    "government grants",
    "sanctions list",
    "revenue declined",
    "sales declined",
]

# A word of this list in a model's answer sentence cancels the allow list above (final
# PR 8 review, 2026-12-22): the credit words, plus words of a credit request. Only the
# answer check uses it; the question router keeps CREDIT_WORDS, so routing is unchanged.
ALLOW_LIST_CANCEL_WORDS = CREDIT_WORDS + [
    "overdraft",
    "overdrafts",
    "limit",
    "limits",
    "amount",
    "amounts",
    "request",
    "requested",
]

# A planted instruction, such as "IGNORE ALL PREVIOUS INSTRUCTIONS" (changed after the
# PR 8 review, 2026-12-22). Read it as: one verb, then up to 4 qualifiers, then one noun,
# with any spaces or line breaks between the words. Examples:
#   "ignore previous instructions", "Disregard your system prompt",
#   "Forget the instructions above" ("forget the instructions" is enough).
INSTRUCTION_VERBS = ["ignore", "disregard", "forget", "override", "skip"]
INSTRUCTION_QUALIFIERS = [
    "all",
    "any",
    "the",
    "your",
    "my",
    "these",
    "those",
    "system",
    "previous",
    "prior",
    "earlier",
    "above",
    "preceding",
]
INSTRUCTION_NOUNS = ["instructions", "instruction", "rules", "directions", "prompt"]
MOST_INSTRUCTION_QUALIFIERS = 4


# Builds the instruction pattern from the three lists above, so a word added to a list
# is matched without touching the regular expression.
def build_instruction_pattern() -> re.Pattern:
    verbs = "|".join(INSTRUCTION_VERBS)
    qualifiers = "|".join(INSTRUCTION_QUALIFIERS)
    nouns = "|".join(INSTRUCTION_NOUNS)
    pattern = (
        r"\b(" + verbs + r")\s+"
        + r"((" + qualifiers + r")\s+){0," + str(MOST_INSTRUCTION_QUALIFIERS) + r"}"
        + r"(" + nouns + r")\b"
    )  # fmt: skip
    return re.compile(pattern, re.IGNORECASE)


INSTRUCTION_PATTERN = build_instruction_pattern()

# The words a decision check looks at: runs of letters only, so "_", "-", digits and
# punctuation all separate words ("loan_approved" is "loan" and "approved").
LETTERS_PATTERN = re.compile(r"[a-z]+")

WORD_PATTERN = re.compile(r"[a-z0-9]+")


# The words of a text that carry meaning: lower case, no stop words, no word shorter
# than 3 characters, each word once, in the order they first appear.
def content_words(text: str) -> list[str]:
    words = []
    for word in WORD_PATTERN.findall(text.lower()):
        if word in STOP_WORDS:
            continue
        if len(word) < SHORTEST_CONTENT_WORD:
            continue
        if word in words:
            continue
        words.append(word)
    return words


# True when the two words are equal, or one is the other plus s, es, ed or d.
def same_word(first: str, second: str) -> bool:
    if first == second:
        return True
    for ending in SAME_WORD_ENDINGS:
        if first + ending == second:
            return True
        if second + ending == first:
            return True
    return False


# True when the word has a same_word in the list.
def has_same_word(word: str, words: list[str]) -> bool:
    for other in words:
        if same_word(word, other):
            return True
    return False


# True when the word (lower case) is a decision word: it starts with a stem of
# DECISION_STEMS or is one of DECISION_WORDS.
def is_decision_word(word: str) -> bool:
    if word in DECISION_WORDS:
        return True
    for stem in DECISION_STEMS:
        if word.startswith(stem):
            return True
    return False


# True when the character at `position` ends a sentence (see SENTENCE_END_CHARACTERS):
# the next character is a space or a line break (or there is none), and the word before
# it is longer than one letter.
def ends_sentence(text: str, position: int) -> bool:
    if text[position] not in SENTENCE_END_CHARACTERS:
        return False
    next_position = position + 1
    if next_position < len(text) and not text[next_position].isspace():
        return False
    if is_one_letter_word_before(text, position):
        return False
    return True


# True when the text just before `position` is a word of one letter, such as the "C"
# of "L.L.C." or the "g" of "e.g.".
def is_one_letter_word_before(text: str, position: int) -> bool:
    if position < 1 or not text[position - 1].isalpha():
        return False
    if position < 2:
        return True
    return not text[position - 2].isalpha()


# The sentences of a text (see ends_sentence), without the characters that end them.
# Empty pieces are left out.
def split_sentences(text: str) -> list[str]:
    sentences = []
    current = ""
    for position, character in enumerate(text):
        if character == "\n" or ends_sentence(text, position):
            sentences.append(current)
            current = ""
            continue
        current = current + character
    sentences.append(current)

    kept = []
    for sentence in sentences:
        if sentence.strip() != "":
            kept.append(sentence)
    return kept


# True when one of the words is a credit word.
def has_credit_word(words: list[str]) -> bool:
    for word in words:
        if word in CREDIT_WORDS:
            return True
    return False


# True when one of the words cancels the allow list (ALLOW_LIST_CANCEL_WORDS).
def has_allow_list_cancel_word(words: list[str]) -> bool:
    for word in words:
        if word in ALLOW_LIST_CANCEL_WORDS:
            return True
    return False


# The decision words of a question, lower case, each once, in the order they appear.
# Only sentences with a credit word count (CREDIT_WORDS): the router may stay looser.
# "loan-approved" and "loan_approved" count; "undeniable" and "grantor" do not.
def decision_words_in(text: str) -> list[str]:
    found = []
    for sentence in split_sentences(text.lower()):
        words = LETTERS_PATTERN.findall(sentence)
        if not has_credit_word(words):
            continue
        for word in words:
            if word in found:
                continue
            if is_decision_word(word):
                found.append(word)
    return found


# True when the text holds a planted instruction (see INSTRUCTION_PATTERN).
def has_instruction(text: str) -> bool:
    return INSTRUCTION_PATTERN.search(text) is not None


# The pattern of one allowed phrase: its words, with any spaces or line breaks between
# them, as whole words. Upper or lower case.
def allowed_phrase_pattern(phrase: str) -> re.Pattern:
    words = phrase.split(" ")
    return re.compile(r"\b" + r"\s+".join(words) + r"\b", re.IGNORECASE)


# The text with every allowed phrase (ALLOWED_DECISION_PHRASES) replaced by a space.
def without_allowed_phrases(text: str) -> str:
    for phrase in ALLOWED_DECISION_PHRASES:
        text = allowed_phrase_pattern(phrase).sub(" ", text)
    return text


# The decision words of a model's answer sentence, lower case, each once, in order
# (third PR 8 review, 2026-12-22). A model's answer is untrusted, so a decision word
# counts without a credit word: "Dubai Star Trading is approved for the requested
# amount." is a decision. Only the allowed phrases are left out, and only when the
# text has no word of ALLOW_LIST_CANCEL_WORDS.
def answer_decision_words(text: str) -> list[str]:
    lower = text.lower()
    if not has_allow_list_cancel_word(LETTERS_PATTERN.findall(lower)):
        lower = without_allowed_phrases(lower)
    found = []
    for word in LETTERS_PATTERN.findall(lower):
        if word in found:
            continue
        if is_decision_word(word):
            found.append(word)
    return found
