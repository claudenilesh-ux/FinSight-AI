"""The ask endpoint's stream (spec 06, R1, R2): validation, events, errors and connections."""

import logging

import pytest
from sqlalchemy.orm import Session

import rag.ask
from ai.providers import MockProvider, Provider, ProviderAnswer
from database.connection import engine
from rag.ask import GENERAL_ERROR
from test_ask import BANK_QUESTION, ask_events, indexed_case, stages, use_provider  # noqa: F401
from test_documents import client, new_case

# ---------- Validation (R1) ----------


@pytest.mark.parametrize(
    "body",
    [
        {"question": ""},
        {"question": "   "},
        {"question": "???"},
        {"question": "a" * 501},
        {"question": "cash\x00flow"},
        {"question": "cash", "k": 3},
        {},
        {"question": 7},
    ],
)
def test_wrong_bodies_are_422(body):
    response = client.post(f"/cases/{new_case()}/ask", json=body)
    assert response.status_code == 422, response.text


def test_no_body_is_422():
    response = client.post(f"/cases/{new_case()}/ask")
    assert response.status_code == 422, response.text


def test_the_messages_are_the_search_messages():
    case_id = new_case()
    response = client.post(f"/cases/{case_id}/ask", json={"question": "???"})
    assert "The question must contain a letter or a digit." in response.text
    response = client.post(f"/cases/{case_id}/ask", json={"question": "a" * 501})
    assert "The question can have at most 500 characters." in response.text
    response = client.post(f"/cases/{case_id}/ask", json={"question": "a\x00b"})
    assert "The question must not contain a NUL character." in response.text


def test_500_characters_are_accepted():
    response = client.post(f"/cases/{new_case()}/ask", json={"question": "a" * 500})
    assert response.status_code == 200, response.text


def test_an_unknown_case_is_404_json_before_any_stream():
    unknown = "00000000-0000-0000-0000-000000000000"
    response = client.post(f"/cases/{unknown}/ask", json={"question": "cash"})
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "Case not found"}


def test_a_wrong_case_id_is_422():
    response = client.post("/cases/not-a-uuid/ask", json={"question": "cash"})
    assert response.status_code == 422


# ---------- Events (R2) ----------


def event_names(events: list[dict]) -> list[str]:
    names = []
    for event in events:
        names.append(event["event"])
    return names


def test_documents_route_events_in_order(indexed_case):  # noqa: F811
    events = ask_events(indexed_case["case_id"], BANK_QUESTION)
    assert event_names(events) == ["status", "status", "status", "answer"]
    assert stages(events) == ["routing", "searching", "answering"]


def test_ratio_route_events_in_order(indexed_case):  # noqa: F811
    events = ask_events(indexed_case["case_id"], "What is the current ratio?")
    assert event_names(events) == ["status", "answer"]
    assert stages(events) == ["routing"]


def test_decision_route_events_in_order(indexed_case):  # noqa: F811
    events = ask_events(indexed_case["case_id"], "Is this loan approved?")
    assert event_names(events) == ["status", "answer"]


def test_no_answering_stage_without_a_model_call():
    events = ask_events(new_case(), BANK_QUESTION)
    assert stages(events) == ["routing", "searching"]
    assert events[-1]["event"] == "answer"


# ---------- Unexpected failures end with one error event (R2) ----------


def error_lines(caplog) -> list[str]:
    lines = []
    for record in caplog.records:
        if record.levelno >= logging.ERROR:
            lines.append(record.getMessage())
    return lines


@pytest.mark.parametrize("error", [KeyError("Case not found"), IndexError("Case not found")])
def test_a_lookup_subclass_is_an_error_not_a_deleted_case(
    indexed_case, monkeypatch, caplog, error  # noqa: F811
):
    caplog.set_level(logging.INFO, logger="ai")

    def broken_search(*args, **kwargs):
        raise error

    monkeypatch.setattr(rag.ask, "search_case", broken_search)
    events = ask_events(indexed_case["case_id"], BANK_QUESTION)
    assert events[-1] == {"event": "error", "data": {"detail": GENERAL_ERROR}}
    assert "answer" not in event_names(events)
    lines = error_lines(caplog)
    assert len(lines) == 1
    assert type(error).__name__ in lines[0]
    assert "trace_id=" in lines[0]
    assert BANK_QUESTION not in lines[0]


class FailingSession(Session):
    """A session that fails on its first query, as a lost database would."""

    def get(self, *args, **kwargs):
        raise RuntimeError("the database went away")

    def execute(self, *args, **kwargs):
        raise RuntimeError("the database went away")


@pytest.mark.parametrize("question", [BANK_QUESTION, "What is the DSCR?"])
def test_a_failing_database_session_ends_with_the_error_event(
    indexed_case, monkeypatch, caplog, question  # noqa: F811
):
    caplog.set_level(logging.INFO, logger="ai")
    # Patched in rag/ask.py only, so require_case still finds the case.
    monkeypatch.setattr(rag.ask, "Session", FailingSession)
    events = ask_events(indexed_case["case_id"], question)
    assert events[-1] == {"event": "error", "data": {"detail": GENERAL_ERROR}}
    lines = error_lines(caplog)
    assert len(lines) == 1
    assert "RuntimeError" in lines[0]
    assert "went away" not in lines[0]


def test_a_session_that_cannot_open_ends_with_the_error_event(
    indexed_case, monkeypatch  # noqa: F811
):
    def cannot_open(*args, **kwargs):
        raise RuntimeError("no connection")

    monkeypatch.setattr(rag.ask, "Session", cannot_open)
    events = ask_events(indexed_case["case_id"], BANK_QUESTION)
    assert events[-1]["event"] == "error"


# ---------- No connection is held during the model call (R1, R2) ----------


class PoolWatchingProvider(Provider):
    """Records how many pooled connections are checked out while the model 'thinks'."""

    name = "watching"
    model = "watching-model"

    def __init__(self):
        self.mock = MockProvider("normal")
        self.checked_out = []

    def complete(self, prompt, schema, timeout, attempt=1) -> ProviderAnswer:
        self.checked_out.append(engine.pool.checkedout())
        return self.mock.complete(prompt, schema, timeout, attempt)


def test_no_pooled_connection_is_held_during_the_model_call(
    indexed_case, use_provider  # noqa: F811
):
    provider = use_provider(PoolWatchingProvider())
    events = ask_events(indexed_case["case_id"], BANK_QUESTION)
    assert events[-1]["data"]["status"] == "answered"
    # The setup worked: the model was really called.
    assert provider.checked_out == [0]
