# Word rules shared by the question router, the answer checks and the mock (spec 06).
#
#   content_words      the words of a text that carry meaning (no stop words, no short words)
#   same_word          "covenant" and "covenants" count as the same word
#   decision_words_in  the credit-decision words in a text ("approved", "rejections", ...),
#                      only in a sentence with a credit word ("loan", "facility", ...)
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
# review, 2026-12-22). A question with one of them is never answered (a person decides),
# and no answer sentence may contain one. A decision word only counts when a credit word
# (CREDIT_WORDS below) is in the same sentence, so "Why did revenue decline?" is not a
# decision but "Why was the loan declined?" is.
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

# Where one sentence ends: ".", "!", "?", ";" or a line break.
SENTENCE_END_PATTERN = re.compile(r"[.!?;\n]+")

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


# The sentences of a text, split at ".", "!", "?", ";" and line breaks.
# A decimal point also splits ("1.25"), which is harmless: numbers are not words here.
def split_sentences(text: str) -> list[str]:
    sentences = []
    for part in SENTENCE_END_PATTERN.split(text):
        if part.strip() != "":
            sentences.append(part)
    return sentences


# True when one of the words is a credit word.
def has_credit_word(words: list[str]) -> bool:
    for word in words:
        if word in CREDIT_WORDS:
            return True
    return False


# The decision words of the text, lower case, each once, in the order they appear.
# Only sentences with a credit word count (CREDIT_WORDS).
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
