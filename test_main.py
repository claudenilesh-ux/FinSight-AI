from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db import CaseRow, engine
from main import app

client = TestClient(app)

VALID_CASE = {
    "company_name": "Dubai Star Trading LLC",
    "requested_amount": "250000.50",
    "currency": "AED",
}


@pytest.fixture(autouse=True)
def empty_table():
    # Never wipe anything but the test database.
    assert engine.url.database == "finsight_test"
    with Session(engine) as session:
        session.execute(delete(CaseRow))
        session.commit()


def count_cases() -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(CaseRow))


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "finsight-ai"}


def test_wrong_method_is_405_and_unknown_path_is_404():
    assert client.post("/health").status_code == 405
    assert client.get("/unknown").status_code == 404


def test_create_then_get_case():
    created = client.post("/cases", json=VALID_CASE)
    assert created.status_code == 201
    body = created.json()
    assert body["company_name"] == "Dubai Star Trading LLC"
    assert body["requested_amount"] == "250000.50"
    assert body["status"] == "draft"

    fetched = client.get(f"/cases/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == body


@pytest.mark.parametrize(
    "change",
    [
        {"company_name": "   "},
        {"requested_amount": "0"},
        {"requested_amount": "-5"},
        {"requested_amount": "10.555"},
        {"currency": "XYZ"},
        {"status": "approved"},
    ],
)
def test_invalid_case_is_rejected_and_not_stored(change):
    response = client.post("/cases", json=VALID_CASE | change)
    assert response.status_code == 422
    # The error must point at the field we broke, not at something else.
    assert response.json()["detail"][0]["loc"] == ["body", *change]
    assert count_cases() == 0


def test_missing_field_is_rejected():
    response = client.post("/cases", json={"company_name": "Dubai Star Trading LLC"})
    assert response.status_code == 422


def test_list_cases_newest_first_and_limited():
    assert client.get("/cases").json() == []
    for name in ("First LLC", "Second LLC", "Third LLC"):
        client.post("/cases", json=VALID_CASE | {"company_name": name})

    names = [case["company_name"] for case in client.get("/cases").json()]
    assert names == ["Third LLC", "Second LLC", "First LLC"]
    assert len(client.get("/cases?limit=2").json()) == 2


@pytest.mark.parametrize("limit", [0, 101])
def test_list_limit_is_bounded(limit):
    assert client.get(f"/cases?limit={limit}").status_code == 422


def test_get_case_errors():
    assert client.get(f"/cases/{uuid4()}").status_code == 404
    assert client.get("/cases/not-a-uuid").status_code == 422


def test_database_rejects_bad_amount_without_the_api():
    with Session(engine) as session:
        session.add(CaseRow(company_name="Direct write", requested_amount=-1, currency="AED"))
        with pytest.raises(IntegrityError, match="ck_credit_cases_amount_positive"):
            session.commit()
