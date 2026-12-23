# The explanations suite: plain-language ratio explanations from a language model.
#
# The numbers are worked out by hand in specs/03-llm-gateway-ratio-explanations.md.
# Functions are grouped by the mock mode the server runs in:
#   normal_...   the mock writes a sentence from the numbers it was given
#   invent_...   the mock always adds a number it was not given
#   broken_...   the mock never answers valid JSON
# real_model_score() runs against a real model (only with --provider ollama or gemini).

import metrics
from end_to_end import create_case, upload_sample, wait_for_documents

DUBAI_STAR_VALUES = {
    "debt_service_coverage": "1.89",
    "debt_service_coverage_with_new_loan": "1.40",
    "current_ratio": "2.33",
    "overdue_share": "7.50",
    "debt_to_equity": "0.88",
    "net_profit_margin": "13.33",
}

AL_NOOR_FILES = ["1-balance-sheet.pdf", "2-profit-and-loss.pdf", "3-cash-flow.pdf"]


def dubai_star_case(api) -> str:
    case_id = create_case(api)
    assert upload_sample(api, case_id, "dubai-star-trading-2025.pdf").status_code == 202
    # The worker reads the pages in the background (spec 04). Wait for it.
    wait_for_documents(api, case_id)
    return case_id


def al_noor_case(api) -> str:
    case_id = create_case(api, "Al Noor Foods LLC")
    for filename in AL_NOOR_FILES:
        assert upload_sample(api, case_id, filename).status_code == 202
    wait_for_documents(api, case_id)
    return case_id


def explain(api, case_id: str, ratio_name: str):
    return api.post(f"/cases/{case_id}/ratios/{ratio_name}/explanation")


def normal_dubai_star_all_ratios(api):
    """Mock: every Dubai Star ratio gets an explanation with its own value and sources."""
    case_id = dubai_star_case(api)
    for ratio_name, value in DUBAI_STAR_VALUES.items():
        response = explain(api, case_id, ratio_name)
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["status"] == "ok", f"{ratio_name}: {answer}"
        assert value in answer["explanation"], f"{ratio_name}: {value} not in the text"
        assert answer["reason"] is None
        assert len(answer["sources"]) > 0, f"{ratio_name}: no sources"
        assert answer["model"] == "mock"
        assert answer["prompt_version"] == "explain_ratio v1"


def normal_al_noor_current_ratio(api):
    """Mock: Al Noor's current ratio names 1.10 and the minimum 1.20, from the balance sheet."""
    case_id = al_noor_case(api)
    answer = explain(api, case_id, "current_ratio").json()
    assert answer["status"] == "ok", answer
    assert "1.10" in answer["explanation"]
    assert "1.20" in answer["explanation"]
    filenames = []
    for source in answer["sources"]:
        filenames.append((source["filename"], source["page_number"]))
    assert filenames == [("1-balance-sheet.pdf", 1)], filenames


def normal_unknown_ratio(api):
    """An unknown ratio name gives 404 Ratio not found."""
    case_id = dubai_star_case(api)
    response = explain(api, case_id, "no_such_ratio")
    assert response.status_code == 404
    assert response.json()["detail"] == "Ratio not found"


def normal_ratio_without_value(api):
    """A ratio with no value cannot be explained: 409."""
    case_id = create_case(api)
    response = explain(api, case_id, "current_ratio")
    assert response.status_code == 409
    assert response.json()["detail"] == "This ratio has no value to explain."


def normal_score_explanations(api):
    """Mock: the six Dubai Star ratios and Al Noor's current ratio are all explained: 7 of 7 ok, 0 withheld."""
    statuses = []
    dubai_star = dubai_star_case(api)
    for ratio_name in DUBAI_STAR_VALUES:
        statuses.append(explain(api, dubai_star, ratio_name).json()["status"])
    al_noor = al_noor_case(api)
    statuses.append(explain(api, al_noor, "current_ratio").json()["status"])

    ok = statuses.count("ok")
    withheld = statuses.count("withheld")
    # Record the scores before the asserts, so a failing row still reports them (spec 09a, R2).
    metrics.record(metrics.share("explanations", "explanations_ok", ok, len(statuses), pass_mark=1.0))
    metrics.record(metrics.count("explanations", "explanations_withheld", withheld, pass_mark=0))
    print(f"        explanations ok: {ok} of {len(statuses)}, withheld: {withheld}")

    assert len(statuses) == 7, f"expected 7 explanations, asked for {len(statuses)}"
    assert ok == 7, f"{ok} of 7 ok: {statuses}"


def invent_number_is_withheld(api):
    """Mock that invents a number: the explanation is held back and no text is shown."""
    case_id = dubai_star_case(api)
    answer = explain(api, case_id, "current_ratio").json()
    assert answer["status"] == "withheld", answer
    assert answer["explanation"] is None
    assert answer["reason"] == "The explanation contained a number that is not in the results."


def broken_json_is_unavailable(api):
    """Mock that never answers valid JSON: unavailable after the tries run out."""
    case_id = dubai_star_case(api)
    answer = explain(api, case_id, "current_ratio").json()
    assert answer["status"] == "unavailable", answer
    assert answer["explanation"] is None
    assert answer["reason"] == "The language model did not give a usable answer."


# ---- Real local model (Nilesh's Mac) ----


def real_model_score(api) -> dict:
    """Explain every ratio with a value for both companies and count the results."""
    counts = {"ok": 0, "withheld": 0, "unavailable": 0}
    for case_id in (dubai_star_case(api), al_noor_case(api)):
        analysis = api.get(f"/cases/{case_id}/analysis").json()
        for ratio in analysis["ratios"]:
            if ratio["value"] is None:
                continue
            answer = explain(api, case_id, ratio["name"]).json()
            counts[answer["status"]] += 1
            print(f"  {answer['status']:<11} {ratio['name']}: {answer['explanation']}")
    return counts
