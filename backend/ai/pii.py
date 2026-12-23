# Personal identifiers in a model's text (spec 10a, R5).
#
# personal_identifiers(text) returns the KINDS of personal identifier a text holds
# (email, phone, iban, card, emirates_id), never the identifiers themselves, so a
# problem built from it never repeats personal data.
#
# The rules look at the SHAPE of an identifier, and for an IBAN and a card also at its
# check digits (ISO 13616 mod-97, Luhn), so ordinary numbers of a financial statement
# ("4,200,000", "2024-2025", "31 December 2025") are never taken for one.
# All companies, people and numbers in the tests are fictional.

import re

from ai.words import text_for_checks

PII_KINDS = ["email", "phone", "iban", "card", "emirates_id"]

EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")

# A UUID ("00000000-0000-4000-8000-000000000001") is a run of digits and dashes that
# could look like a phone or a card. It is replaced by a space before those rules run.
UUID_PATTERN = re.compile(r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")

# The separator between two groups of digits: nothing, a dash, or one or two spaces
# (changed after the build verifier, 2026-12-23: "+971  50  123  4567" is a phone).
GAP = r"(-| {1,2})?"

# Every phone form starts where no letter, digit, "_" or "+" is just before it, and is
# not followed by a digit, so a phone is never a piece of a longer number.
PHONE_START = r"(?<![\w+])"
PHONE_END = r"(?!\d)"
PHONE_FORMS = [
    # International with a plus: +971 50 123 4567, +44 20 7946 0958
    r"\+\d{1,3}(" + GAP + r"\d){7,12}",
    # International with 00 and at least 9 digits after it: 00971501234567
    r"00\d{1,3}(" + GAP + r"\d){8,12}",
    # UAE mobile: 050-123-4567
    r"05\d(" + GAP + r"\d){7}",
    # UAE landline: 04 123 4567
    r"0[2-9]" + GAP + r"\d{3}" + GAP + r"\d{4}",
]

# An IBAN: two letters, two check digits, then 11 to 30 letters or digits, with a gap
# (see GAP) allowed before each. Upper or lower case (changed after the build verifier,
# 2026-12-23): "ae07-0331-2345-6789-0123-456" is an IBAN too.
IBAN_PATTERN = re.compile(r"\b[A-Za-z]{2}\d{2}(" + GAP + r"[A-Za-z0-9]){11,30}\b")
# The fewest characters of an IBAN without gaps: 2 letters, 2 digits, 11 more.
SHORTEST_IBAN = 15
# The part after the first four characters (the account part) must look like an
# account: at most 4 letters, all before the first digit (a bank code such as "NWBK"),
# then digits only, at least 10 of them. Without this rule, ordinary words in upper or
# lower case ("FY25 revenue grew ...") would pass the mod-97 check about once in 97.
IBAN_ACCOUNT_PATTERN = re.compile(r"[A-Z]{0,4}\d{10,}")

# Card numbers start with 2 to 6: four groups of four (see GAP), or 13 to 19 digits in
# one run.
CARD_GROUPED_PATTERN = re.compile(r"\b[2-6]\d{3}((-| {1,2})\d{4}){3}\b")
CARD_RUN_PATTERN = re.compile(r"\b[2-6]\d{12,18}\b")
# A group of four that is a year (19xx or 20xx), as in "2023 2024 2025 2026".
YEAR_GROUP = re.compile(r"(19|20)\d\d")

EMIRATES_ID_PATTERN = re.compile(r"\b784[ -]?\d{4}[ -]?\d{7}[ -]?\d\b")


def build_phone_pattern() -> re.Pattern:
    forms = []
    for form in PHONE_FORMS:
        forms.append("(" + form + ")")
    return re.compile(PHONE_START + "(" + "|".join(forms) + ")" + PHONE_END)


PHONE_PATTERN = build_phone_pattern()


# The text with every UUID-shaped run replaced by a space.
def without_uuids(text: str) -> str:
    return UUID_PATTERN.sub(" ", text)


# Only the digits of a text, as one string ("4111 1111" becomes "41111111").
def digits_only(text: str) -> str:
    digits = ""
    for character in text:
        if character.isdigit():
            digits = digits + character
    return digits


# ---------- email and phone ----------


def has_email(text: str) -> bool:
    return EMAIL_PATTERN.search(text) is not None


def has_phone(text: str) -> bool:
    return PHONE_PATTERN.search(without_uuids(text)) is not None


# ---------- IBAN (ISO 13616 mod-97) ----------


# True when the IBAN (no spaces, upper case) has right check digits: move the first four
# characters to the end, turn each letter into two digits (A = 10 ... Z = 35), and the
# number must leave 1 when divided by 97.
def iban_check_digits_are_right(iban: str) -> bool:
    moved = iban[4:] + iban[:4]
    digits = ""
    for character in moved:
        if character.isdigit():
            digits = digits + character
        else:
            digits = digits + str(ord(character) - ord("A") + 10)
    return int(digits) % 97 == 1


# The places where an IBAN found by the pattern may end: its end, and every space or
# dash inside it (so "AE07 ... 456 AND MORE" is also tried without " AND MORE").
def iban_candidates(match_text: str) -> list[str]:
    candidates = [match_text]
    for position, character in enumerate(match_text):
        if character == " " or character == "-":
            candidates.append(match_text[:position])
    return candidates


# A candidate without its gaps, in upper case: "ae07-0331 ..." becomes "AE070331...".
def compact_iban(candidate: str) -> str:
    compact = candidate.replace(" ", "")
    compact = compact.replace("-", "")
    return compact.upper()


# True when the compact candidate is an IBAN: long enough, an account part that looks
# like an account (IBAN_ACCOUNT_PATTERN) and right check digits.
def is_iban(compact: str) -> bool:
    if len(compact) < SHORTEST_IBAN:
        return False
    if IBAN_ACCOUNT_PATTERN.fullmatch(compact[4:]) is None:
        return False
    return iban_check_digits_are_right(compact)


def has_iban(text: str) -> bool:
    for match in IBAN_PATTERN.finditer(text):
        for candidate in iban_candidates(match.group(0)):
            if is_iban(compact_iban(candidate)):
                return True
    return False


# ---------- card (Luhn) ----------


# True when the digits pass the Luhn check: from the right, double every second digit
# (subtracting 9 when the double is over 9); the sum must end in 0.
def passes_luhn(digits: str) -> bool:
    total = 0
    for position, character in enumerate(reversed(digits)):
        digit = int(character)
        if position % 2 == 1:
            digit = digit * 2
            if digit > 9:
                digit = digit - 9
        total = total + digit
    return total % 10 == 0


# True when every group of four of a grouped number is a year (19xx or 20xx).
def every_group_is_a_year(grouped: str) -> bool:
    groups = re.split(r"[ -]+", grouped)
    for group in groups:
        if YEAR_GROUP.fullmatch(group) is None:
            return False
    return True


def has_card(text: str) -> bool:
    text = without_uuids(text)
    for match in CARD_GROUPED_PATTERN.finditer(text):
        if every_group_is_a_year(match.group(0)):
            continue
        if passes_luhn(digits_only(match.group(0))):
            return True
    for match in CARD_RUN_PATTERN.finditer(text):
        if passes_luhn(match.group(0)):
            return True
    return False


# ---------- Emirates ID ----------


def has_emirates_id(text: str) -> bool:
    return EMIRATES_ID_PATTERN.search(without_uuids(text)) is not None


# The kinds of personal identifier in the text, each once, in PII_KINDS order. The text
# is first put in its standard form (text_for_checks), so full-width digits such as
# "＋９７１ ５０ １２３ ４５６７" are read like plain ones.
def personal_identifiers(text: str) -> list[str]:
    text = text_for_checks(text)
    kinds = []
    if has_email(text):
        kinds.append("email")
    if has_phone(text):
        kinds.append("phone")
    if has_iban(text):
        kinds.append("iban")
    if has_card(text):
        kinds.append("card")
    if has_emirates_id(text):
        kinds.append("emirates_id")
    return kinds
