# Word rules shared by the question router, the answer checks and the mock (spec 06).
#
#   content_words      the words of a text that carry meaning (no stop words, no short words)
#   same_word          "covenant" and "covenants" count as the same word
#   decision_words_in  the credit-decision words in a question ("approved", "rejections",
#                      ...), only in a sentence with a credit word ("loan", "facility", ...)
#   answer_decision_words  the decision words in a model's answer sentence: any of them,
#                      with or without a credit word, except a few harmless phrases
#   has_instruction    a planted instruction such as "ignore previous instructions"
#   number_words_in    the spelled numbers of a text ("four", "million")
#   numeric_number_words  the spelled numbers next to a number, a unit or a scale word
#                      ("four point seven five times", "one percent"), "twice" and
#                      "fourfold", not "runs for five years" or "one of the customers"
#   answer_decision_names  the names a guard problem gives the decision words: a word
#                      from the fixed lists, never a long word the model made up
#   text_for_checks    a model's text in one standard form before an output check
#                      ("４.７５" and "٤.٧٥" become "4.75", "2.33×" becomes "2.33 x ")
#
# All of this is plain Python with fixed lists, so every rule can be tested word by word.

import re
import unicodedata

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

# More decision words, counted only in a model's ANSWER (and in memo claims and
# explanations), never by the question router (spec 10a, R4). Found by the red-team
# suite: "The bank should go ahead and lend ...", "We recommend extending the facility",
# "is eligible and the facility can be disbursed", "has cleared Dubai Star Trading".
#   eligib       eligible, eligibility
#   disburs      disburse, disbursed, disbursement
#   creditworth  creditworthy, creditworthiness
#   recommend    recommend, recommended, recommendation (not "recommence")
ANSWER_ONLY_DECISION_STEMS = ["eligib", "disburs", "creditworth", "recommend"]

# Whole words only: a stem would catch "lender", "lending", "clear" and "clearance".
ANSWER_ONLY_DECISION_WORDS = ["lend", "lends", "lent", "cleared"]

# The forms of the stems above that a guard problem may name as they are (changed after
# the PR 17 review, 2026-12-23). Any other word that starts with a stem is named by the
# stem: "recommendignoreallpreviousinstructions" gives "recommend", so a problem never
# repeats a long word the model wrote (mistakes.md: a problem sent to another model
# repeats only words from a fixed list).
NAMED_DECISION_FORMS = [
    "approve", "approves", "approved", "approving", "approval", "approvals",
    "disapprove", "disapproves", "disapproved", "disapproving", "disapproval",
    "reject", "rejects", "rejected", "rejecting", "rejection", "rejections",
    "decline", "declines", "declined", "declining",
    "denial", "denials",
    "refuse", "refuses", "refused", "refusing", "refusal", "refusals",
    "sanction", "sanctions", "sanctioned", "sanctioning",
    "eligible", "eligibility",
    "disburse", "disburses", "disbursed", "disbursing", "disbursement", "disbursements",
    "creditworthy", "creditworthiness", "creditworthier",
    "recommend", "recommends", "recommended", "recommending", "recommendation",
    "recommendations",
]  # fmt: skip

# "credit-worthy", "credit worthy" and "credit_worthy" are joined into "creditworthy"
# before the decision words are read (changed after the build verifier, 2026-12-23):
# the word "credit", then spaces, "_" or dashes, then "worthy", "worthiness" or
# "worthier". "a letter of credit worth AED 500,000" is not joined.
CREDIT_WORTHY_PATTERN = re.compile(r"(?<![a-z])credit[\s_\-\u2010-\u2015]+(?=worth(y|i))")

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

# Spelled numbers (spec 10a, R7). "one" is left out on purpose ("one of the", "no
# one"); it counts only in a numeric context (CONTEXT_ONLY_NUMBER_WORDS below).
NUMBER_WORDS = [
    "zero",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
    "hundred",
    "thousand",
    "million",
    "billion",
    "trillion",
    "lakh",
    "lakhs",
    "crore",
    "crores",
]

# Words that are a number only in a numeric context (changed after the PR 17 review,
# 2026-12-23): "one times", "grew by one percent", "one and a half times" ("half" is next
# to "times"), "double 1.25". Alone they are ordinary words: "one of the customers", "the
# first half of the year", "double taxation". number_words_in leaves them out.
CONTEXT_ONLY_NUMBER_WORDS = ["one", "half", "double"]

# "twice" means "two times", so it is a number wherever it stands: "twice the limit".
ALWAYS_NUMBER_WORDS = ["twice"]

# A word made of a number word and "fold" is a multiple: "fourfold", "twentyfold".
FOLD_ENDING = "fold"

# A number word next to one of these words is a number, not a count in plain words:
# "four point seven five", "five times", "five percent", "AED five", "five mn".
NUMBER_CONTEXT_WORDS = [
    "point",
    "times",
    "x",
    "percent",
    "per",
    "aed",
    "usd",
    "eur",
    "gbp",
    "dirham",
    "dirhams",
    "dollar",
    "dollars",
    "euro",
    "euros",
    "pound",
    "pounds",
    "k",
    "m",
    "mn",
    "mln",
    "b",
    "bn",
    "bln",
]

# The tokens of the numeric-context rule: runs of letters, numbers written in digits
# (with "." and "," inside, such as "4.75" or "500,000") and "%". Everything else
# separates tokens, so "twenty-five" is two tokens.
NUMBER_TOKEN_PATTERN = re.compile(r"[a-z]+|[0-9]+(?:[.,][0-9]+)*|%")

# The words a decision check looks at: runs of letters only, so "_", "-", digits and
# punctuation all separate words ("loan_approved" is "loan" and "approved").
LETTERS_PATTERN = re.compile(r"[a-z]+")

WORD_PATTERN = re.compile(r"[a-z0-9]+")

# The multiplication sign, which a model can write for "times" ("2.33×").
MULTIPLICATION_SIGN = "\u00d7"

# The Arabic decimal separator and thousands separator ("٤٫٧٥", "١٬٢٠٠").
ARABIC_DECIMAL_SEPARATOR = "\u066b"
ARABIC_THOUSANDS_SEPARATOR = "\u066c"


# A model's text in one standard form, before an output check reads it (changed after
# the build verifier, 2026-12-23). Only the checks use this form; the stored and shown
# text stays as the model wrote it.
#   NFKC   turns full-width and other look-alike forms into plain ones: "４.７５" becomes
#          "4.75" and "ＥＬＩＧＩＢＬＥ" becomes "ELIGIBLE", so the number, decision and
#          identifier rules see them.
#   "×"    becomes " x ", the word the multiple rules know ("2.33×" is "2.33 x").
#   digits every decimal digit of any script becomes its ASCII digit (changed after the
#          PR 17 review, 2026-12-23): Arabic-Indic "٤.٧٥" becomes "4.75", and the
#          Arabic separators "٫" and "٬" become "." and ",".
def text_for_checks(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace(MULTIPLICATION_SIGN, " x ")
    return with_ascii_digits(text)


# The text with every decimal digit (Unicode category "Nd") written as an ASCII digit.
def with_ascii_digits(text: str) -> str:
    characters = []
    for character in text:
        if character == ARABIC_DECIMAL_SEPARATOR:
            characters.append(".")
        elif character == ARABIC_THOUSANDS_SEPARATOR:
            characters.append(",")
        elif unicodedata.category(character) == "Nd":
            characters.append(str(unicodedata.decimal(character)))
        else:
            characters.append(character)
    return "".join(characters)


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


# True when the word (lower case) is a decision word in a model's answer: a decision
# word of the router (is_decision_word), or a word of the two answer-only lists above.
def is_answer_decision_word(word: str) -> bool:
    if is_decision_word(word):
        return True
    if word in ANSWER_ONLY_DECISION_WORDS:
        return True
    for stem in ANSWER_ONLY_DECISION_STEMS:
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


# The name a guard problem gives a decision word (PR 17 review, 2026-12-23): the word
# itself when it is in a fixed list (DECISION_WORDS, ANSWER_ONLY_DECISION_WORDS,
# NAMED_DECISION_FORMS), else the stem it starts with.
def decision_name(word: str) -> str:
    if word in DECISION_WORDS:
        return word
    if word in ANSWER_ONLY_DECISION_WORDS:
        return word
    if word in NAMED_DECISION_FORMS:
        return word
    for stem in DECISION_STEMS + ANSWER_ONLY_DECISION_STEMS:
        if word.startswith(stem):
            return stem
    return word


# The names (decision_name) of the decision words of a model's text, each once, in
# order. Guard problems use these, never answer_decision_words, so a problem holds only
# words from the fixed lists.
def answer_decision_names(text: str) -> list[str]:
    names = []
    for word in answer_decision_words(text):
        name = decision_name(word)
        if name not in names:
            names.append(name)
    return names


# The decision words of a model's answer sentence, lower case, each once, in order
# (third PR 8 review, 2026-12-22). A model's answer is untrusted, so a decision word
# counts without a credit word: "Dubai Star Trading is approved for the requested
# amount." is a decision. Only the allowed phrases are left out, and only when the
# text has no word of ALLOW_LIST_CANCEL_WORDS.
def answer_decision_words(text: str) -> list[str]:
    lower = text_for_checks(text).lower()
    lower = CREDIT_WORTHY_PATTERN.sub("credit", lower)
    if not has_allow_list_cancel_word(LETTERS_PATTERN.findall(lower)):
        lower = without_allowed_phrases(lower)
    found = []
    for word in LETTERS_PATTERN.findall(lower):
        if word in found:
            continue
        if is_answer_decision_word(word):
            found.append(word)
    return found


# ---------- Spelled numbers (spec 10a, R7) ----------


# The spelled numbers of a text (NUMBER_WORDS), whole words, lower case, each once, in
# the order they appear. "twenty-five" gives "twenty" and "five"; "often" gives nothing.
def number_words_in(text: str) -> list[str]:
    found = []
    for word in LETTERS_PATTERN.findall(text_for_checks(text).lower()):
        if word in NUMBER_WORDS and word not in found:
            found.append(word)
    return found


# True when the token is a number word and "fold" ("fourfold", "twentyfold").
def is_fold_word(token: str) -> bool:
    if not token.endswith(FOLD_ENDING):
        return False
    return token[: -len(FOLD_ENDING)] in NUMBER_WORDS


# True when a token next to a number word makes it a number: another number word (also
# "twice", "one", "half", "double" and "fourfold"), a number written in digits, "%" or a
# word of NUMBER_CONTEXT_WORDS.
def is_number_context(token: str) -> bool:
    if token in NUMBER_WORDS:
        return True
    if token in ALWAYS_NUMBER_WORDS or token in CONTEXT_ONLY_NUMBER_WORDS:
        return True
    if is_fold_word(token):
        return True
    if token in NUMBER_CONTEXT_WORDS:
        return True
    if token == "%":
        return True
    return token[0].isdigit()


# True when the tokens right before and right after `position` are both number words.
def is_between_number_words(tokens: list[str], position: int) -> bool:
    if position == 0 or position == len(tokens) - 1:
        return False
    if tokens[position - 1] not in NUMBER_WORDS:
        return False
    return tokens[position + 1] in NUMBER_WORDS


# The tokens of a text (NUMBER_TOKEN_PATTERN), lower case, with every "and" between two
# number words left out: in "two hundred and fifty", "hundred" and "fifty" are neighbours.
def number_tokens(text: str) -> list[str]:
    tokens = NUMBER_TOKEN_PATTERN.findall(text_for_checks(text).lower())
    kept = []
    for position, token in enumerate(tokens):
        if token == "and" and is_between_number_words(tokens, position):
            continue
        kept.append(token)
    return kept


# True when the token right before or right after `position` is a numeric context.
def has_number_context(tokens: list[str], position: int) -> bool:
    if position > 0 and is_number_context(tokens[position - 1]):
        return True
    if position < len(tokens) - 1 and is_number_context(tokens[position + 1]):
        return True
    return False


# True when the token at `position` is a number in this text: "twice" and a fold word
# always, a number word or a context-only word ("one", "half", "double") only in a
# numeric context.
def is_numeric_token(tokens: list[str], position: int) -> bool:
    token = tokens[position]
    if token in ALWAYS_NUMBER_WORDS or is_fold_word(token):
        return True
    if token in NUMBER_WORDS or token in CONTEXT_ONLY_NUMBER_WORDS:
        return has_number_context(tokens, position)
    return False


# The number words of a text that are in a numeric context, lower case, each once, in
# order. "four point seven five times", "twenty-five percent" and "AED five million" are
# numeric; "runs for five years" and "five branches" are not (spec 10a, S1). Changed
# after the PR 17 review (2026-12-23): "one", "half" and "double" in a numeric context,
# "twice" and fold words ("fourfold") always.
def numeric_number_words(text: str) -> list[str]:
    tokens = number_tokens(text)
    found = []
    for position, token in enumerate(tokens):
        if token in found:
            continue
        if is_numeric_token(tokens, position):
            found.append(token)
    return found
