# Repairs small spelling mistakes in a question, for the router only (spec 18).
#
# "when this load request came?" becomes "when this loan request came?". A word is
# changed only when it is one letter away from exactly one word the router knows. The
# company's name, numbers and every word the router knows stay as they are, and the
# answer shows how the question was read. The search always gets the original question.

import re

from ai.words import CREDIT_WORDS, NAMED_DECISION_FORMS, NUMBER_WORDS, same_word
from rag.case_questions import all_case_patterns
from rag.plain_questions import all_plain_patterns
from rag.repayment import REPAYMENT_PATTERNS
from rag.sentence_patterns import words_in

SHORTEST_WORD = 4
# A decision word ("approved") is a target only when it is longer, because short ones are
# too close to other real words ("grant" and "grand").
SHORTEST_DECISION_WORD = 7
# Two letters that are not neighbours may only be swapped in a word this long.
SHORTEST_FAR_SWAP = 8

# Real words that are one letter away from a target but mean something else, so they are
# never changed. Found with an English word list of 104,000 words. "load" is left out on
# purpose: nobody asks about a load here.
REAL_WORDS = [
    "agility", "borrowed", "bring", "care", "cold", "comfortable", "data", "debit", "debits",
    "debut", "farm", "film", "fire", "form", "landing",
    "larger", "leading", "later", "lean", "less", "logs", "lose", "loses", "lost", "lots", "lows", "maker", "makers", "marlin", "meat", "mode", "opener",
    "pain", "pair", "playing", "ration", "relief", "refuted", "relay", "repair", "replay", "reply",
    "requester", "reused", "reuses", "reusing", "sand", "saves", "scales", "scent", "seed", "shape", "side", "site",
    "skill", "sort", "spend", "spent", "stall", "summit", "tall", "till", "tree", "wall", "wild",
    "world",
]  # fmt: skip

WORD_PATTERN = re.compile(r"[^\W_]+")


# True when one change makes the words equal: a letter more, a letter less, another
# letter, or two letters the other way round: neighbours ("laon" and "loan"), or in a
# longer word also further apart ("costumers" and "customers").
def is_one_step_away(first: str, second: str) -> bool:
    if len(first) == len(second):
        different = []
        for position in range(len(first)):
            if first[position] != second[position]:
                different.append(position)
        if len(different) == 1:
            return True
        if len(different) != 2:
            return False
        left, right = different
        if right != left + 1 and len(first) < SHORTEST_FAR_SWAP:
            return False
        return first[left] == second[right] and first[right] == second[left]

    shorter, longer = sorted([first, second], key=len)
    if len(longer) != len(shorter) + 1:
        return False
    for position in range(len(longer)):
        if longer[:position] + longer[position + 1 :] == shorter:
            return True
    return False


# The words a mistyped word may become. `ratio_words` are the words of the ratio names.
def spelling_targets(ratio_words: list[str]) -> set[str]:
    patterns = REPAYMENT_PATTERNS + all_plain_patterns() + all_case_patterns()
    words = words_in(patterns) | set(ratio_words) | set(CREDIT_WORDS)

    targets = set()
    for word in words:
        # A number is never the repaired word.
        if len(word) >= SHORTEST_WORD and word not in NUMBER_WORDS:
            targets.add(word)
    for word in NAMED_DECISION_FORMS:
        if len(word) >= SHORTEST_DECISION_WORD:
            targets.add(word)
    return targets


# The one target the word was meant to be, or None.
def intended_word(word: str, targets: set[str]) -> str | None:
    if len(word) < SHORTEST_WORD or not word.isalpha() or word in REAL_WORDS:
        return None
    found = []
    for target in targets:
        # "clients" is not a mistyped "client": it means somebody else.
        if same_word(word, target):
            return None
        # The first letter is seldom wrong, and "late" is not "date".
        if word[0] == target[0] and is_one_step_away(word, target):
            found.append(target)
    if len(found) != 1:
        return None
    return found[0]


# The question with its small mistakes repaired. `kept_words` are never changed.
def repair_spelling(question: str, ratio_words: list[str], kept_words: list[str]) -> str:
    targets = spelling_targets(ratio_words)
    known = targets | set(kept_words) | set(NUMBER_WORDS)

    def repair(match: re.Match) -> str:
        word = match.group(0)
        if word.lower() in known:
            return word
        meant = intended_word(word.lower(), targets)
        if meant is None:
            return word
        return meant

    return WORD_PATTERN.sub(repair, question)
