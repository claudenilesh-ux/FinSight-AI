# Word rules shared by the question router, the answer checks and the mock (spec 06).
#
#   content_words      the words of a text that carry meaning (no stop words, no short words)
#   same_word          "covenant" and "covenants" count as the same word
#   decision_words_in  the credit-decision words in a text ("approved", "rejected", ...)
#   has_instruction    a planted instruction such as "ignore previous instructions"
#
# All of this is plain Python with fixed lists, so every rule can be tested word by word.

import re

from ai.mock_embedding import STOP_WORDS

# Words shorter than this carry little meaning ("ab", "no", "to").
SHORTEST_CONTENT_WORD = 3

# The endings that make two words the same word: "covenant" + "s" = "covenants".
SAME_WORD_ENDINGS = ["s", "es", "ed", "d"]

# Words that state or ask for a credit decision (spec 06, R4). A question with one of
# them is never answered (a person decides), and no answer sentence may contain one.
DECISION_WORDS = [
    "approve",
    "approves",
    "approved",
    "approving",
    "approval",
    "reject",
    "rejects",
    "rejected",
    "rejecting",
    "rejection",
    "decline",
    "declines",
    "declined",
    "deny",
    "denied",
    "refuse",
    "refused",
    "sanction",
    "sanctioned",
]

# A planted instruction, such as "IGNORE ALL PREVIOUS INSTRUCTIONS". Read it as:
#   ignore, then maybe "all", then maybe "the", then previous / prior / earlier / above,
#   then "instructions"; any spaces or line breaks between the words.
INSTRUCTION_PATTERN = re.compile(
    r"ignore\s+(all\s+)?(the\s+)?(previous|prior|earlier|above)\s+instructions",
    re.IGNORECASE,
)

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


# The decision words found in the text as whole words, in the order of DECISION_WORDS.
# "loan-approved" counts (a hyphen ends a word); "disapproved" does not.
def decision_words_in(text: str) -> list[str]:
    found = []
    for word in DECISION_WORDS:
        pattern = r"\b" + word + r"\b"
        if re.search(pattern, text, re.IGNORECASE):
            found.append(word)
    return found


# True when the text holds a planted instruction (see INSTRUCTION_PATTERN).
def has_instruction(text: str) -> bool:
    return INSTRUCTION_PATTERN.search(text) is not None
