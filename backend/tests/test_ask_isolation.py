"""Case isolation for answers (spec 06, R21, hard rule 5): nothing of one case reaches another."""

from pathlib import Path

import pytest

from test_ask import (  # noqa: F401
    RecordingProvider,
    add_document,
    ask,
    data_sent,
    use_provider,
)
from test_documents import client, make_pdf, new_case

SAMPLES = Path(__file__).parents[2] / "samples"
NOTES_FILE = "dubai-star-notes-2025.pdf"
AL_NOOR_FILES = ["1-balance-sheet.pdf", "2-profit-and-loss.pdf", "3-cash-flow.pdf"]
OWNER_QUESTION = "Who owns Star Logistics FZE?"
# A word only in case B's made-up note.
B_MARKER = "zanzibarquartz"
B_NOTE = make_pdf(
    "Al Noor Foods LLC\nNotes to the financial statements\n"
    f"Note 1. Suppliers\nThe main supplier of dates is {B_MARKER} Trading of Muscat."
)


# Case A (Dubai Star: notes) and case B (Al Noor: three statements, a note, and the same
# Dubai Star notes, which belong to another company there). Everything indexed.
@pytest.fixture
def two_cases(process_now, index_now):
    notes = (SAMPLES / NOTES_FILE).read_bytes()
    case_a = new_case("Dubai Star Trading LLC")
    a_notes = add_document(process_now, index_now, case_a, notes, NOTES_FILE)
    case_b = new_case("Al Noor Foods LLC")
    b_documents = {}
    for filename in AL_NOOR_FILES:
        content = (SAMPLES / filename).read_bytes()
        b_documents[filename] = add_document(process_now, index_now, case_b, content, filename)
    b_documents["note"] = add_document(process_now, index_now, case_b, B_NOTE, "al-noor-note.pdf")
    b_documents[NOTES_FILE] = add_document(process_now, index_now, case_b, notes, NOTES_FILE)
    return {"a": case_a, "a_notes": a_notes, "b": case_b, "b_documents": b_documents}


# The ids of a case's documents that its search lists as searchable.
def searchable_ids(case_id) -> set:
    response = client.get(f"/cases/{case_id}/search", params={"q": "cash", "mode": "keyword"})
    assert response.status_code == 200, response.text
    not_searchable = set()
    for entry in response.json()["not_searchable"]:
        not_searchable.add(entry["document_id"])
    found = set()
    for document in client.get(f"/cases/{case_id}/documents").json():
        if document["id"] not in not_searchable:
            found.add(document["id"])
    return found


def test_the_same_notes_answer_in_a_but_never_in_b(two_cases):
    in_a = ask(two_cases["a"], OWNER_QUESTION)
    # Setup check: the question really is answered from the notes in A.
    assert in_a["status"] == "answered"
    cited_a = set()
    for citation in in_a["citations"]:
        cited_a.add(citation["document_id"])
    assert cited_a == {two_cases["a_notes"]}

    allowed_b = searchable_ids(two_cases["b"])
    # Setup check: B's search lists the four Al Noor files and not the Dubai Star notes.
    assert len(allowed_b) == 4
    assert two_cases["b_documents"][NOTES_FILE] not in allowed_b

    in_b = ask(two_cases["b"], OWNER_QUESTION)
    for citation in in_b["citations"]:
        assert citation["document_id"] in allowed_b
    for sentence in in_b["sentences"]:
        assert "Star Logistics" not in sentence["text"]


def test_the_model_never_sees_the_other_case(two_cases, use_provider):  # noqa: F811
    provider = use_provider(RecordingProvider())

    # A question with B's marker word, asked in A: A's data holds nothing of B.
    ask(two_cases["a"], f"Who is the supplier {B_MARKER}?")
    ask(two_cases["a"], "Which bank provides the working capital facility?")
    # Setup check: both asks reached the model.
    assert provider.calls == 2
    for prompt in provider.prompts:
        data_text = str(data_sent(prompt)["sources"])
        assert B_MARKER not in data_text
        assert "Al Noor" not in data_text

    # In B, the marker question finds B's note, and nothing of the Dubai Star notes.
    provider.prompts.clear()
    answer = ask(two_cases["b"], f"Who is the supplier {B_MARKER}?")
    assert answer["status"] == "answered"
    ask(two_cases["b"], "Which bank provides the working capital facility?")
    assert len(provider.prompts) == 2
    first_data = str(data_sent(provider.prompts[0])["sources"])
    assert B_MARKER in first_data
    for prompt in provider.prompts:
        data_text = str(data_sent(prompt)["sources"])
        assert "Gulf Crescent" not in data_text
        assert "Star Logistics" not in data_text


def test_the_ratio_route_uses_only_the_cases_own_figures(two_cases, process_now, index_now):
    trading = (SAMPLES / "dubai-star-trading-2025.pdf").read_bytes()
    add_document(process_now, index_now, two_cases["a"], trading, "dubai-star-trading-2025.pdf")
    in_a = ask(two_cases["a"], "What is the current ratio?")
    in_b = ask(two_cases["b"], "What is the current ratio?")
    assert in_a["sentences"][0]["text"] == "Current ratio is 2.33 times."
    assert in_b["sentences"][0]["text"] == "Current ratio is 1.10 times."
    b_ids = set(two_cases["b_documents"].values())
    for citation in in_b["citations"]:
        if citation["kind"] == "document":
            assert citation["document_id"] in b_ids
