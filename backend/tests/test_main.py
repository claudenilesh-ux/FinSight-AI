# Tests for creating, listing and reading cases.
# Run all tests from the backend folder with: python -m pytest
# An "assert" line fails the test if what follows it is not true.

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database.connection import engine
from database.tables import CaseRow
from main import app

# A pretend browser that calls our API without starting a real server.
client = TestClient(app)

# A correct case. Tests copy it and change one thing.
VALID_CASE = {
    "company_name": "Dubai Star Trading LLC",
    "requested_amount": "250000.50",
    "currency": "AED",
    "loan_months": 36,
    "interest_rate": "8.00",
}


# Count the cases that are really saved in the database.
def count_cases() -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(CaseRow))


# The health check answers OK. More health tests are in test_health.py.
def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "finsight-ai",
        "database": "ok",
        "queue": "ok",
    }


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
        {"loan_months": 0},
        {"loan_months": 361},
        {"loan_months": 12.5},
        {"interest_rate": "-1"},
        {"interest_rate": "100.01"},
        {"interest_rate": "8.125"},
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


# Cases saved before these fields existed must still open, and nothing is made up for them.
def test_older_case_without_loan_terms_still_opens():
    with Session(engine) as session:
        case = CaseRow(company_name="Older LLC", requested_amount=100, currency="AED")
        session.add(case)
        session.commit()
        case_id = case.id
    body = client.get(f"/cases/{case_id}").json()
    assert (body["loan_months"], body["interest_rate"]) == (None, None)
    new_loan = client.get(f"/cases/{case_id}/analysis").json()["figures"][-1]
    assert (new_loan["status"], new_loan["amount"]) == ("missing", None)
    assert "without a loan length" in new_loan["problem"]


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


# Create cases with these names, oldest first, and return them newest first.
def create_cases(*names: str) -> list[str]:
    for name in names:
        client.post("/cases", json=VALID_CASE | {"company_name": name})
    return list(reversed(names))


# Get the company names of one page of the case list.
def names_on_page(address: str) -> list[str]:
    names = []
    for case in client.get(address).json():
        names.append(case["company_name"])
    return names


# offset skips that many cases, in the same newest-first order.
def test_offset_skips_cases_in_the_same_order():
    newest_first = create_cases("A LLC", "B LLC", "C LLC", "D LLC", "E LLC")
    assert names_on_page("/cases?limit=2") == newest_first[0:2]
    assert names_on_page("/cases?limit=2&offset=2") == newest_first[2:4]
    assert names_on_page("/cases?limit=2&offset=4") == newest_first[4:5]


# Without offset the list starts at the newest case, as before.
def test_offset_defaults_to_zero():
    newest_first = create_cases("A LLC", "B LLC")
    assert names_on_page("/cases") == newest_first
    assert names_on_page("/cases?offset=0") == newest_first


# Cases created in the same moment are still in a fixed order (by id), so pages never
# overlap. Here all cases get the same created_at on purpose.
def test_offset_pages_do_not_overlap_when_times_are_equal():
    same_time = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as session:
        for number in range(6):
            case = CaseRow(
                company_name=f"Same time {number}",
                requested_amount=1,
                currency="AED",
                created_at=same_time,
            )
            session.add(case)
        session.commit()
    all_names = names_on_page("/cases")
    pages = []
    for offset in (0, 2, 4):
        pages.extend(names_on_page(f"/cases?limit=2&offset={offset}"))
    assert pages == all_names
    assert len(set(pages)) == 6


# An offset past the last case gives an empty list, not an error.
def test_offset_past_the_end_is_an_empty_list():
    create_cases("A LLC")
    response = client.get("/cases?offset=1")
    assert response.status_code == 200
    assert response.json() == []
    assert client.get("/cases?offset=100000").json() == []


@pytest.mark.parametrize("offset", ["-1", "100001", "abc", "1.5"])
# The offset must be a whole number from 0 to 100,000.
def test_list_offset_is_bounded(offset):
    response = client.get(f"/cases?offset={offset}")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "offset"]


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


# The database also checks the loan length and the interest rate.
@pytest.mark.parametrize("change", [{"loan_months": 0}, {"interest_rate": 101}])
def test_database_rejects_bad_loan_terms_without_the_api(change):
    with Session(engine) as session:
        session.add(CaseRow(company_name="X", requested_amount=1, currency="AED", **change))
        with pytest.raises(IntegrityError, match=f"ck_credit_cases_{next(iter(change))}"):
            session.commit()
