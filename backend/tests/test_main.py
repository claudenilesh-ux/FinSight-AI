# Tests for creating, listing and reading cases.
# Run all tests from the backend folder with: python -m pytest
# An "assert" line fails the test if what follows it is not true.

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db import CaseRow, engine
from main import app

# A pretend browser that calls our API without starting a real server.
client = TestClient(app)

# A correct case. Tests copy it and change one thing.
VALID_CASE = {
    "company_name": "Dubai Star Trading LLC",
    "requested_amount": "250000.50",
    "currency": "AED",
}


# Count the cases that are really saved in the database.
def count_cases() -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(CaseRow))


# The health check answers OK.
def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "finsight-ai"}


# 405 means the address exists but not for this kind of request. 404 means not found.
def test_wrong_method_is_405_and_unknown_path_is_404():
    assert client.post("/health").status_code == 405
    assert client.get("/unknown").status_code == 404


# Create a case, read it back, and check that nothing changed.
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
# This test runs once for each wrong value in the list above.
def test_invalid_case_is_rejected_and_not_stored(change):
    response = client.post("/cases", json=VALID_CASE | change)
    assert response.status_code == 422
    # The error must point at the field we broke, not at something else.
    assert response.json()["detail"][0]["loc"] == ["body", *change]
    assert count_cases() == 0


# Leaving out the amount and currency is an error.
def test_missing_field_is_rejected():
    response = client.post("/cases", json={"company_name": "Dubai Star Trading LLC"})
    assert response.status_code == 422


# The newest case comes first, and ?limit=2 returns only two.
def test_list_cases_newest_first_and_limited():
    assert client.get("/cases").json() == []
    for name in ("First LLC", "Second LLC", "Third LLC"):
        client.post("/cases", json=VALID_CASE | {"company_name": name})

    names = [case["company_name"] for case in client.get("/cases").json()]
    assert names == ["Third LLC", "Second LLC", "First LLC"]
    assert len(client.get("/cases?limit=2").json()) == 2


@pytest.mark.parametrize("limit", [0, 101])
# The limit must be from 1 to 100.
def test_list_limit_is_bounded(limit):
    assert client.get(f"/cases?limit={limit}").status_code == 422


# An unknown id gives 404. Text that is not an id gives 422.
def test_get_case_errors():
    assert client.get(f"/cases/{uuid4()}").status_code == 404
    assert client.get("/cases/not-a-uuid").status_code == 422


# Even if someone skips the API, the database itself refuses a negative amount.
def test_database_rejects_bad_amount_without_the_api():
    with Session(engine) as session:
        session.add(CaseRow(company_name="Direct write", requested_amount=-1, currency="AED"))
        with pytest.raises(IntegrityError, match="ck_credit_cases_amount_positive"):
            session.commit()
