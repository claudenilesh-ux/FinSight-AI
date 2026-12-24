# Tests for GET /cases/{case_id}/trends (spec 13a, R5).

from uuid import uuid4

from test_documents import SAMPLES, client, new_case, set_status, upload, upload_ready

THREE_YEAR_FILE = "dubai-star-profit-and-loss-3-years.pdf"
FILES_2025 = [
    f"dubai-star-{name}-2025.pdf" for name in ("balance-sheet", "profit-and-loss", "cash-flow")
]


def upload_sample(process_now, case_id: str, filename: str) -> dict:
    content = (SAMPLES / filename).read_bytes()
    return upload_ready(process_now, case_id, content, filename)


def trends_of(case_id: str) -> dict:
    response = client.get(f"/cases/{case_id}/trends")
    assert response.status_code == 200, response.text
    return response.json()


def assert_no_trends(trends: dict) -> None:
    assert trends["figures"] == []
    assert trends["skipped_figures"] == []


def test_the_three_year_sample_gives_the_shared_contract(process_now):
    case_id = new_case()
    document = upload_sample(process_now, case_id, THREE_YEAR_FILE)
    trends = trends_of(case_id)

    def point(year: int, amount: str) -> dict:
        return {
            "year": year,
            "amount": amount,
            "document_id": document["id"],
            "filename": THREE_YEAR_FILE,
            "page_number": 1,
        }

    assert trends == {
        "figures": [
            {
                "name": "revenue",
                "currency": "AED",
                "points": [
                    point(2023, "3200000"),
                    point(2024, "3800000"),
                    point(2025, "4200000"),
                ],
                "change": {"from_year": 2023, "to_year": 2025, "percent": "31.3", "direction": "up"},
                "skipped": [],
            },
            {
                "name": "net_profit",
                "currency": "AED",
                "points": [
                    point(2023, "250000"),
                    point(2024, "445000"),
                    point(2025, "560000"),
                ],
                "change": {"from_year": 2023, "to_year": 2025, "percent": "124.0", "direction": "up"},
                "skipped": [],
            },
        ],
        "skipped_figures": [],
        "documents_processing": 0,
        "documents_failed": 0,
    }
    # Query parameters are ignored, as on /analysis.
    assert client.get(f"/cases/{case_id}/trends?year=2023").json() == trends


def test_one_year_files_give_no_trends(process_now):
    case_id = new_case()
    for filename in FILES_2025:
        upload_sample(process_now, case_id, filename)
    assert_no_trends(trends_of(case_id))


def test_an_unknown_case_is_404():
    assert client.get(f"/cases/{uuid4()}/trends").status_code == 404


def test_a_request_body_is_422():
    case_id = new_case()
    response = client.request("GET", f"/cases/{case_id}/trends", json={"year": 2023})
    assert response.status_code == 422
    assert response.json()["detail"] == "This endpoint takes no body."


def test_trends_stay_in_their_own_case(process_now):
    case_a = new_case()
    upload_sample(process_now, case_a, THREE_YEAR_FILE)
    trends_a = trends_of(case_a)
    assert len(trends_a["figures"]) == 2

    case_b = new_case()
    assert_no_trends(trends_of(case_b))
    for filename in FILES_2025:
        upload_sample(process_now, case_b, filename)
    assert_no_trends(trends_of(case_b))
    # A's trends do not change after B's uploads.
    assert trends_of(case_a) == trends_a


def test_a_document_of_another_company_is_not_used(process_now):
    case_id = new_case("Al Noor Foods LLC")
    upload_sample(process_now, case_id, THREE_YEAR_FILE)
    assert_no_trends(trends_of(case_id))
    # The analysis leaves it out for the same reason.
    analysis = client.get(f"/cases/{case_id}/analysis").json()
    assert analysis["documents"][0]["ownership"] == "mismatch"


def test_documents_being_read_or_failed_are_counted(fake_queue):
    case_id = new_case()
    queued = upload(case_id, (SAMPLES / THREE_YEAR_FILE).read_bytes(), THREE_YEAR_FILE)
    assert queued.status_code == 202
    trends = trends_of(case_id)
    assert_no_trends(trends)
    assert (trends["documents_processing"], trends["documents_failed"]) == (1, 0)

    set_status(queued.json()["id"], "failed")
    trends = trends_of(case_id)
    assert (trends["documents_processing"], trends["documents_failed"]) == (0, 1)
