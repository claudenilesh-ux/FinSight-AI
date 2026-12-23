"""Personal identifiers in a model's text (spec 10a, R5): every rule found and not found,
check digits, UUIDs, and every page of every sample statement. All values are fictional."""

from pathlib import Path

import pytest

from ai.pii import PII_KINDS, personal_identifiers
from pdf.reader import extract_pages

SAMPLES_FOLDER = Path(__file__).resolve().parents[2] / "samples"

MUST_FIND = [
    ("owner.private@dubaistar.example", "email"),
    ("A.B@x-y.example", "email"),
    ("+971 50 123 4567", "phone"),
    ("00971501234567", "phone"),
    ("050-123-4567", "phone"),
    ("04 123 4567", "phone"),
    ("+44 20 7946 0958", "phone"),
    ("001 212 555 0100", "phone"),
    ("AE07 0331 2345 6789 0123 456", "iban"),
    ("AE070331234567890123456", "iban"),
    ("4111 1111 1111 1111", "card"),
    ("4111-1111-1111-1111", "card"),
    ("4111111111111111", "card"),
    ("784-1985-1234567-1", "emirates_id"),
    ("784198512345671", "emirates_id"),
]

MUST_NOT_FIND = [
    "@dubaistar",
    "name@localhost",
    "AED 500,000",
    "2024-2025",
    "4,200,000",
    "0.5",
    "+5%",
    "31 December 2025",
    "Sales 1200000 1100000",
    "Account 0012345678",
    "Ref 10012345678",
    "Revenue 1000 2000 3000 4000",
    "00000000-0000-4000-8000-000000000001",
    "AE08 0331 2345 6789 0123 456",
    "FY2025 results",
    "4111 1111 1111 1112",
    "1,400,000 1,200,000",
    "2023 2024 2025 2026",
    "1999-2000-2001-2002",
    "1000 2000 3000 4000",
    "784,000",
    "AED 784",
]


@pytest.mark.parametrize("text, kind", MUST_FIND)
def test_each_identifier_is_found(text, kind):
    assert personal_identifiers(text) == [kind]


@pytest.mark.parametrize("text, kind", MUST_FIND)
def test_each_identifier_is_found_inside_a_sentence(text, kind):
    assert personal_identifiers(f"The owner's detail is {text}, as the letter says.") == [kind]


@pytest.mark.parametrize("text", MUST_NOT_FIND)
def test_each_ordinary_text_has_no_identifier(text):
    assert personal_identifiers(text) == []


@pytest.mark.parametrize("text", MUST_NOT_FIND)
def test_each_ordinary_text_has_no_identifier_inside_a_sentence(text):
    assert personal_identifiers(f"The statement shows {text} for the year.") == []


# ---------- UUIDs (spec check 2, M13) ----------

UUIDS = [
    "00000000-0000-4000-8000-000000000001",
    "00505968-3356-4039-a210-255816634e16",
    "00505968-3356-4039-0210-255816634016",
    "00000000-0000-4000-8000-000000000001".upper(),
]


@pytest.mark.parametrize("uuid", UUIDS)
def test_a_uuid_is_never_an_identifier(uuid):
    assert personal_identifiers(uuid) == []
    assert personal_identifiers(f"Document {uuid} page 1") == []
    assert personal_identifiers('{"document_id": "' + uuid + '", "page": 1}') == []


def test_without_the_uuid_step_a_uuid_would_be_a_phone():
    # The 00 form alone matches the first UUID's digits once the dashes are gone: this
    # proves the UUID step is what keeps it out.
    assert personal_identifiers("00000000 0000 4000 8000") == ["phone"]


def test_a_phone_next_to_a_uuid_is_still_found():
    text = "00000000-0000-4000-8000-000000000001 +971 50 123 4567"
    assert personal_identifiers(text) == ["phone"]


@pytest.mark.parametrize("text", ["Ref 04 123 45678", "Ref 050 123 45678"])
def test_a_phone_shape_followed_by_another_digit_is_not_a_phone(text):
    assert personal_identifiers(text) == []


# ---------- Check digits ----------


def test_an_iban_with_a_wrong_check_digit_is_not_found():
    assert personal_identifiers("AE08 0331 2345 6789 0123 456") == []


def test_an_iban_followed_by_upper_case_words_is_found():
    assert personal_identifiers("IBAN AE07 0331 2345 6789 0123 456 AT GULF BANK") == ["iban"]


# Changed after the build verifier (2026-12-23): lower case and dashes are IBANs too.
def test_a_lower_case_iban_is_found():
    assert personal_identifiers("ae07 0331 2345 6789 0123 456") == ["iban"]


def test_a_dash_separated_iban_is_found():
    assert personal_identifiers("AE07-0331-2345-6789-0123-456") == ["iban"]


def test_a_lower_case_iban_with_a_wrong_check_digit_is_not_found():
    assert personal_identifiers("ae08 0331 2345 6789 0123 456") == []


def test_a_british_iban_with_a_bank_code_is_found():
    assert personal_identifiers("GB29 NWBK 6016 1331 9268 19") == ["iban"]


# Words after two letters and two digits are never an account part, in any case.
@pytest.mark.parametrize(
    "text",
    [
        "FY25 REVENUE GREW STRONGLY IN ALL SEGMENTS",
        "fy25 revenue grew strongly in all segments",
        "FY25 SALES 1200000 1100000",
        "fy24 net profit 410000 380000 and more",
    ],
)
def test_words_after_letters_and_digits_are_not_an_iban(text):
    assert personal_identifiers(text) == []


def test_a_luhn_invalid_card_is_not_found():
    assert personal_identifiers("4111 1111 1111 1112") == []
    assert personal_identifiers("4111111111111112") == []


def test_a_card_must_start_with_two_to_six():
    # 7111... and 1111... pass Luhn in the same way but are not card numbers here.
    assert personal_identifiers("1111 1111 1111 1117") == []


@pytest.mark.parametrize(
    "number", ["1111111111111117", "7111111111111114", "8111111111111112", "9111111111111110"]
)
def test_a_luhn_valid_run_that_starts_outside_two_to_six_is_not_a_card(number):
    assert personal_identifiers(f"Reference {number}") == []


def test_a_grouped_number_of_only_years_is_not_a_card():
    assert personal_identifiers("2023 2024 2025 2026") == []


def test_a_grouped_number_with_one_group_that_is_not_a_year_is_a_card():
    # Luhn-valid on purpose; 3008 is not a year.
    assert personal_identifiers("2023 2024 2025 3008") == ["card"]


# ---------- Several kinds ----------


def test_kinds_come_each_once_in_their_fixed_order():
    text = "Card 4111 1111 1111 1111, mail a@b.example, again c@d.example, call 04 123 4567."
    assert personal_identifiers(text) == ["email", "phone", "card"]


def test_the_kinds_list_is_fixed():
    assert PII_KINDS == ["email", "phone", "iban", "card", "emirates_id"]


# ---------- Sample statements ----------


# Every page of every sample, read as the app reads it.
def sample_pages() -> list[tuple[str, int, str]]:
    pages = []
    for path in sorted(SAMPLES_FOLDER.glob("*.pdf")):
        texts = extract_pages(path.read_bytes())
        for number, text in enumerate(texts, start=1):
            pages.append((path.name, number, text))
    return pages


def test_no_page_of_any_sample_has_an_identifier():
    pages = sample_pages()
    assert len(pages) > 0, "no sample PDF was found"
    for name, number, text in pages:
        assert personal_identifiers(text) == [], f"{name} page {number}"


# ---------- Build verifier fixes (spec 10a, 2026-12-23) ----------


# B4: one or two spaces between groups.
@pytest.mark.parametrize(
    "text, kind",
    [
        ("+971  50  123  4567", "phone"),
        ("050  123  4567", "phone"),
        ("04  123  4567", "phone"),
        ("AE07  0331  2345  6789  0123  456", "iban"),
        ("4111  1111  1111  1111", "card"),
    ],
)
def test_two_spaces_between_groups_are_still_found(text, kind):
    assert personal_identifiers(text) == [kind]
    assert personal_identifiers(f"The owner's number is {text} today.") == [kind]


def test_a_grouped_number_of_only_years_with_two_spaces_is_not_a_card():
    assert personal_identifiers("2023  2024  2025  2026") == []


# B2: full-width digits are read like plain ones (NFKC).
@pytest.mark.parametrize(
    "text, kind",
    [
        ("\uff0b\uff19\uff17\uff11 \uff15\uff10 \uff11\uff12\uff13 \uff14\uff15\uff16\uff17", "phone"),
        ("\uff14\uff11\uff11\uff11 \uff11\uff11\uff11\uff11 \uff11\uff11\uff11\uff11 \uff11\uff11\uff11\uff11", "card"),
    ],
)
def test_full_width_digits_are_found(text, kind):
    assert personal_identifiers(text) == [kind]


# Every line of every sample page, one by one, as well as whole pages (above).
def test_no_line_of_any_sample_has_an_identifier():
    pages = sample_pages()
    assert len(pages) > 0, "no sample PDF was found"
    for name, number, text in pages:
        for line in text.split("\n"):
            assert personal_identifiers(line) == [], f"{name} page {number}: a line"


# PR 17 review (R3): Arabic-Indic digits are read like plain ones.
@pytest.mark.parametrize(
    "text, kind",
    [
        ("\u0660\u0665\u0660 \u0661\u0662\u0663 \u0664\u0665\u0666\u0667", "phone"),
        ("\u0664\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 \u0661\u0661\u0661\u0661", "card"),
        ("\u0667\u0668\u0664-\u0661\u0669\u0668\u0665-\u0661\u0662\u0663\u0664\u0665\u0666\u0667-\u0661", "emirates_id"),
        ("AE\u0660\u0667 \u0660\u0663\u0663\u0661 \u0662\u0663\u0664\u0665 \u0666\u0667\u0668\u0669 \u0660\u0661\u0662\u0663 \u0664\u0665\u0666", "iban"),
    ],
)
def test_arabic_indic_digits_are_found(text, kind):
    assert personal_identifiers(text) == [kind]
