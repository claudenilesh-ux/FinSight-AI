"""The saved analysis of a case (spec 15a, R4 to R10), with the tests' real Redis."""

import json
import logging
import shutil
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text

import analysis_cache
import routes.cases
from ai.cache import cache_client
from ai.settings import SettingsError
from analysis_cache import cache_is_on, fingerprint_of, hash_of_rules, key_of
from database.connection import engine
from test_documents import SAMPLE, SAMPLES, client, new_case, set_status, upload, upload_ready

ALL_SAMPLES = sorted(SAMPLES.glob("*.pdf"))


@pytest.fixture(autouse=True)
def cache_on(monkeypatch):
    monkeypatch.setenv("ANALYSIS_CACHE", "on")
    # Taken now: one test points REDIS_URL at a Redis that is not there.
    redis_client = cache_client()
    yield
    for key in redis_client.scan_iter(match="analysis-cache:*"):
        redis_client.delete(key)


# Uploads a file and reads its pages at once, as the worker would. Gives the document's id.
@pytest.fixture
def add_document(process_now):
    def add(case_id, content: bytes = SAMPLE) -> str:
        return upload_ready(process_now, case_id, content)["id"]

    return add


# Counts how often the pages are really read and calculated.
@pytest.fixture
def worked_out(monkeypatch):
    calls = []
    real = routes.cases.work_out_analysis

    def counted(session, case, documents, corrections):
        calls.append(case.id)
        return real(session, case, documents, corrections)

    monkeypatch.setattr(routes.cases, "work_out_analysis", counted)
    return calls


def analysis_text(case_id) -> str:
    response = client.get(f"/cases/{case_id}/analysis")
    assert response.status_code == 200, response.text
    return response.text


def stored_entry(case_id) -> dict:
    return json.loads(cache_client().get(key_of(case_id)))


def test_the_second_request_uses_the_saved_analysis(worked_out, add_document):
    case_id = new_case()
    add_document(case_id)
    first = analysis_text(case_id)
    second = analysis_text(case_id)
    assert len(worked_out) == 1
    assert first == second
    # The sample really gave ratios, so equal does not only mean equally empty.
    values = [ratio["value"] for ratio in json.loads(first)["ratios"]]
    assert any(value is not None for value in values)


@pytest.mark.parametrize("sample", ALL_SAMPLES, ids=[file.stem for file in ALL_SAMPLES])
def test_saved_and_fresh_are_the_same_text(monkeypatch, worked_out, sample, add_document):
    case_id = new_case()
    add_document(case_id, sample.read_bytes())
    analysis_text(case_id)
    saved = analysis_text(case_id)
    assert len(worked_out) == 1
    monkeypatch.setenv("ANALYSIS_CACHE", "off")
    fresh = analysis_text(case_id)
    assert len(worked_out) == 2
    assert saved == fresh


# ---------- Every change gives a new analysis ----------


def test_an_upload_and_each_new_status_are_seen_at_once(worked_out):
    case_id = new_case()
    empty = json.loads(analysis_text(case_id))
    assert empty["documents_processing"] == 0

    document_id = upload(case_id, SAMPLE).json()["id"]
    set_status(document_id, "queued")
    assert json.loads(analysis_text(case_id))["documents_processing"] == 1
    set_status(document_id, "failed")
    failed = json.loads(analysis_text(case_id))
    assert failed["documents_processing"] == 0
    assert failed["documents_failed"] == 1


def test_a_deleted_document_is_gone_at_once(worked_out, add_document):
    case_id = new_case()
    document_id = add_document(case_id)
    assert document_id in analysis_text(case_id)
    assert client.delete(f"/cases/{case_id}/documents/{document_id}").status_code == 204
    # Its figures do not stay in Redis either.
    assert cache_client().get(key_of(case_id)) is None
    assert document_id not in analysis_text(case_id)


def change(sql: str, values: dict) -> None:
    with engine.begin() as connection:
        changed = connection.execute(text(sql), values)
        assert changed.rowcount == 1


def test_pages_saved_again_are_read_again(worked_out, add_document):
    case_id = new_case()
    document_id = add_document(case_id)
    analysis_text(case_id)
    change("UPDATE case_documents SET processed_at = now() + interval '1 second' WHERE id = :id",
           {"id": document_id})
    analysis_text(case_id)
    assert len(worked_out) == 2


@pytest.mark.parametrize(
    "column, value",
    [
        ("company_name", "Another Company LLC"),
        ("requested_amount", Decimal("999.00")),
        ("currency", "USD"),
        ("loan_months", 7),
        ("interest_rate", Decimal("3.25")),
    ],
)
def test_each_field_of_the_case_counts(worked_out, column, value):
    case_id = new_case()
    analysis_text(case_id)
    change(f"UPDATE credit_cases SET {column} = :value WHERE id = :id",
           {"value": value, "id": case_id})
    analysis_text(case_id)
    assert len(worked_out) == 2


# ---------- The rules' hash ----------


def test_other_rules_do_not_use_the_old_result(monkeypatch, worked_out):
    case_id = new_case()
    analysis_text(case_id)
    monkeypatch.setattr(analysis_cache, "RULES_HASH", "other rules")
    analysis_text(case_id)
    assert len(worked_out) == 2


@pytest.mark.parametrize(
    "changed_file",
    ["calculations/ratio_rules.py", "pdf/figures.py", "checks/ownership.py",
     "validations/results.py", "routes/cases.py"],
)
def test_a_changed_rule_file_changes_the_hash(tmp_path, changed_file):
    for folder in ["calculations", "pdf", "checks", "validations", "routes"]:
        shutil.copytree(analysis_cache.BACKEND / folder, tmp_path / folder)
    before = hash_of_rules(tmp_path)
    # The copy has the same files, so the hash does not depend on the folder's place.
    assert before == hash_of_rules(analysis_cache.BACKEND)
    with open(tmp_path / changed_file, "a") as file:
        file.write("\n# changed\n")
    assert hash_of_rules(tmp_path) != before


# ---------- Case isolation (hard rule 5) ----------


def test_two_equal_cases_never_share(worked_out, add_document):
    first = new_case()
    second = new_case()
    first_document = add_document(first)
    second_document = add_document(second)
    analysis_text(first)
    second_text = analysis_text(second)
    assert len(worked_out) == 2
    assert key_of(first) != key_of(second)
    assert first_document not in second_text
    assert second_document in second_text


def test_an_entry_under_another_cases_key_is_not_used(worked_out, add_document):
    first = new_case()
    second = new_case()
    document_id = add_document(first)
    analysis_text(first)
    cache_client().set(key_of(second), cache_client().get(key_of(first)))
    assert document_id not in analysis_text(second)
    assert len(worked_out) == 2


def test_the_case_id_is_in_the_fingerprint():
    class Case:
        id = uuid4()
        company_name = "A"
        requested_amount = Decimal("1.00")
        currency = "AED"
        loan_months = 1
        interest_rate = Decimal("1.00")

    before = fingerprint_of(Case, [], [])
    Case.id = uuid4()
    assert fingerprint_of(Case, [], []) != before


# ---------- Expiry, failures and the switch ----------


def test_an_entry_expires_after_a_day():
    case_id = new_case()
    analysis_text(case_id)
    assert 86_300 < cache_client().ttl(key_of(case_id)) <= 86_400


@pytest.mark.parametrize("damage", ["not json", "[]", "{}", "wrong analysis"])
def test_a_damaged_entry_is_worked_out_again(worked_out, damage):
    case_id = new_case()
    analysis_text(case_id)
    if damage == "wrong analysis":
        entry = stored_entry(case_id)
        entry["analysis"] = '{"figures": 5}'
        damage = json.dumps(entry)
    cache_client().set(key_of(case_id), damage)
    analysis_text(case_id)
    assert len(worked_out) == 2
    # And the good result replaced the damaged one.
    analysis_text(case_id)
    assert len(worked_out) == 2


def test_without_redis_the_request_still_works(monkeypatch, worked_out, caplog):
    case_id = new_case()
    monkeypatch.setenv("REDIS_URL", "redis://:secret@127.0.0.1:1/0")
    with caplog.at_level(logging.WARNING, logger="analysis_cache"):
        analysis_text(case_id)
        analysis_text(case_id)
    assert len(worked_out) == 2
    lines = [record.message for record in caplog.records if record.name == "analysis_cache"]
    # One line per request: after a failed read nothing is saved.
    assert lines == ["analysis cache: redis unavailable (ConnectionError)"] * 2


def test_switched_off_nothing_is_saved(monkeypatch, worked_out):
    monkeypatch.setenv("ANALYSIS_CACHE", "off")
    case_id = new_case()
    analysis_text(case_id)
    analysis_text(case_id)
    assert len(worked_out) == 2
    assert cache_client().get(key_of(case_id)) is None


@pytest.mark.parametrize("value", ["", "ON", "yes"])
def test_a_wrong_switch_stops_the_start(monkeypatch, value):
    monkeypatch.setenv("ANALYSIS_CACHE", value)
    with pytest.raises(SettingsError, match="ANALYSIS_CACHE must be on or off"):
        cache_is_on()
