# The end-to-end suite: complete stories, told through the real API.
#
# Add a story by writing a function whose name starts with "story_".
# Its first line describes it. A failed assert means the story failed.

from pathlib import Path

SAMPLES = Path(__file__).parents[1] / "samples"

NEW_CASE = {
    "company_name": "Eval Trading LLC",
    "requested_amount": "250000",
    "currency": "AED",
    "loan_months": 36,
    "interest_rate": "8",
}


def create_case(api) -> str:
    response = api.post("/cases", json=NEW_CASE)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload_sample(api, case_id: str, filename: str):
    content = (SAMPLES / filename).read_bytes()
    return api.post(f"/cases/{case_id}/documents", files={"file": (filename, content)})


def get_analysis(api, case_id: str) -> dict:
    response = api.get(f"/cases/{case_id}/analysis")
    assert response.status_code == 200, response.text
    return response.json()


def story_analyst_reviews_a_case(api):
    """An analyst opens a case, uploads a PDF and follows a figure back to its page."""
    case_id = create_case(api)
    listed_ids = [case["id"] for case in api.get("/cases").json()]
    assert case_id in listed_ids

    uploaded = upload_sample(api, case_id, "dubai-star-trading-2025.pdf")
    assert uploaded.status_code == 201, uploaded.text

    revenue = None
    for figure in get_analysis(api, case_id)["figures"]:
        if figure["name"] == "revenue":
            revenue = figure
    assert revenue["amount"] == "4200000"

    # The page that the figure names must really contain the amount.
    pages = api.get(f"/cases/{case_id}/documents/{revenue['document_id']}/pages").json()
    page = pages[revenue["page_number"] - 1]
    assert "4,200,000" in page["text"]

    # The app never decides about the credit.
    assert api.get(f"/cases/{case_id}").json()["status"] == "draft"


def story_cases_stay_separate(api):
    """One case never sees the documents or figures of another case."""
    first_case = create_case(api)
    second_case = create_case(api)
    document_id = upload_sample(api, first_case, "dubai-star-trading-2025.pdf").json()["id"]

    assert api.get(f"/cases/{second_case}/documents").json() == []
    stolen = api.get(f"/cases/{second_case}/documents/{document_id}/pages")
    assert stolen.status_code == 404
    for ratio in get_analysis(api, second_case)["ratios"]:
        assert ratio["value"] is None


def story_bad_files_change_nothing(api):
    """A file that is not a PDF and a repeated file are refused, and the results stay the same."""
    case_id = create_case(api)
    assert upload_sample(api, case_id, "1-balance-sheet.pdf").status_code == 201
    before = get_analysis(api, case_id)

    fake = api.post(f"/cases/{case_id}/documents", files={"file": ("fake.pdf", b"not a pdf")})
    assert fake.status_code == 422
    assert upload_sample(api, case_id, "1-balance-sheet.pdf").status_code == 409

    assert len(api.get(f"/cases/{case_id}/documents").json()) == 1
    assert get_analysis(api, case_id) == before
