# The answer cache and the daily case budget through the API (spec 11b, R5, R7, R8, R10).
# These tests use the real Redis of the tests; each removes its own cases' keys.

import pytest

import ai.cache
import ai.gateway
from ai.cache import case_prefix, clear_case_cache
from ai.providers import MockProvider, get_provider
from main import app
from rag.ask import CASE_BUDGET
from routes.explanations import CASE_BUDGET_REACHED
from test_ask import BANK_QUESTION, NOTES, add_document, ask
from test_documents import SAMPLE, client, new_case, upload_ready


# The cache on, no budget, the mock answering, and every key of the test's cases removed.
@pytest.fixture
def cached(monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "on")
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "")
    the_mock = MockProvider("normal")

    def use_the_mock():
        return the_mock

    def no_wait(seconds):
        return None

    monkeypatch.setattr(ai.gateway, "wait", no_wait)
    app.dependency_overrides[get_provider] = use_the_mock
    cases = []
    yield {"mock": the_mock, "cases": cases}
    app.dependency_overrides.clear()
    for case_id in cases:
        clear_case_cache(case_id)
        ai.cache.cache_client().delete(ai.cache.budget_key(case_id))


def dubai_star_case(process_now, cases: list) -> str:
    case_id = new_case("Dubai Star Trading LLC")
    upload_ready(process_now, case_id, SAMPLE, "dubai-star-trading-2025.pdf")
    cases.append(case_id)
    return case_id


def explain(case_id, ratio_name: str = "current_ratio") -> dict:
    response = client.post(f"/cases/{case_id}/ratios/{ratio_name}/explanation")
    assert response.status_code == 200, response.text
    return response.json()


def cached_keys(case_id: str) -> list:
    return list(ai.cache.cache_client().scan_iter(match=case_prefix(case_id) + "*"))


# ---------- Explanations (R7) ----------


def test_a_second_explanation_comes_from_the_cache(cached, process_now):
    case_id = dubai_star_case(process_now, cached["cases"])
    first = explain(case_id)
    second = explain(case_id)
    assert first["status"] == "ok", first
    assert second == first
    assert len(cached["mock"].prompts_received) == 1


def test_another_case_with_the_same_file_gets_its_own_answer(cached, process_now):
    explain(dubai_star_case(process_now, cached["cases"]))
    explain(dubai_star_case(process_now, cached["cases"]))
    assert len(cached["mock"].prompts_received) == 2


# ---------- Delete clears the case (R8) ----------


def test_deleting_a_document_clears_only_its_case(cached, process_now):
    case_a = dubai_star_case(process_now, cached["cases"])
    case_b = dubai_star_case(process_now, cached["cases"])
    explain(case_a)
    explain(case_b)
    assert len(cached_keys(case_a)) == 1
    document_id = client.get(f"/cases/{case_a}/documents").json()[0]["id"]
    response = client.delete(f"/cases/{case_a}/documents/{document_id}")
    assert response.status_code == 204
    assert cached_keys(case_a) == []
    assert len(cached_keys(case_b)) == 1


def test_delete_works_with_redis_down(cached, process_now, monkeypatch):
    case_id = dubai_star_case(process_now, cached["cases"])
    document_id = client.get(f"/cases/{case_id}/documents").json()[0]["id"]
    real_url = ai.cache.read_redis_url()
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:9/0")
    response = client.delete(f"/cases/{case_id}/documents/{document_id}")
    monkeypatch.setenv("REDIS_URL", real_url)
    assert response.status_code == 204


# ---------- The budget (R10) ----------


def test_an_explanation_over_budget_says_so(cached, process_now, monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "off")
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "1")
    case_id = dubai_star_case(process_now, cached["cases"])
    assert explain(case_id)["status"] == "ok"
    answer = explain(case_id)
    assert answer["explanation"] is None
    assert answer["reason"] == CASE_BUDGET_REACHED
    assert CASE_BUDGET_REACHED == "This case has used its daily model budget. Try again tomorrow."
    assert len(cached["mock"].prompts_received) == 1


def test_a_question_over_budget_says_so(cached, process_now, index_now, monkeypatch):
    monkeypatch.setenv("LLM_CACHE", "off")
    monkeypatch.setenv("CASE_DAILY_TOKEN_BUDGET", "1")
    case_id = new_case()
    cached["cases"].append(case_id)
    add_document(process_now, index_now, case_id, NOTES, "dubai-star-notes-2025.pdf")
    assert ask(case_id, BANK_QUESTION)["status"] == "answered"
    answer = ask(case_id, BANK_QUESTION)
    assert answer["status"] == "unavailable"
    assert answer["reason"] == "case_budget"
    assert answer["message"] == CASE_BUDGET
    assert CASE_BUDGET == CASE_BUDGET_REACHED


def test_a_question_is_answered_from_the_cache(cached, process_now, index_now):
    case_id = new_case()
    cached["cases"].append(case_id)
    add_document(process_now, index_now, case_id, NOTES, "dubai-star-notes-2025.pdf")
    first = ask(case_id, BANK_QUESTION)
    second = ask(case_id, BANK_QUESTION)
    assert first["status"] == "answered"
    assert second["sentences"] == first["sentences"]
    assert second["citations"] == first["citations"]
    assert second["trace_id"] != first["trace_id"]
    assert len(cached["mock"].prompts_received) == 1
