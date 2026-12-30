"""The ready-made claims of the writer pass every check of the critic (Gemini rerun,
2026-12-25: three refused drafts because of the ratios section)."""

from copy import deepcopy
from itertools import combinations

import pytest

from agents.critic import check_memo
from agents.ready_claims import ready_claims
from test_claims import FACTS
from test_critic import findings


# Every group of ratios that can have a value together, from none to all six.
def ratio_groups() -> list:
    ratios = FACTS.analysis.ratios
    groups = []
    for size in range(1, len(ratios) + 1):
        for group in combinations(ratios, size):
            groups.append(list(group))
    return groups


def draft_of(ready: dict) -> list[dict]:
    return [
        {"section": "overview", "claims": ready["overview"]},
        {"section": "ratios", "claims": ready["ratios"]},
        {"section": "document_findings", "claims": findings()},
    ]


def without_coverage(problems: list[str]) -> list[str]:
    kept = []
    for problem in problems:
        if "needs review but is not in the memo" not in problem:
            kept.append(problem)
    return kept


@pytest.mark.parametrize("has_loan_months", [True, False])
def test_every_group_of_ready_claims_passes_the_critic(has_loan_months):
    groups = ratio_groups()
    assert len(groups) == 63
    for group in groups:
        ready = ready_claims(group, has_loan_months)
        assert 1 <= len(ready["ratios"]) <= 4
        assert 1 <= len(ready["overview"]) <= 3
        # The group leaves out ratios that the full analysis has, so only the coverage
        # rule may complain here; the next test checks that rule with all ratios.
        assert without_coverage(check_memo(draft_of(ready), FACTS)) == []


def test_the_ready_claims_of_a_whole_case_pass_the_critic():
    ready = ready_claims(FACTS.analysis.ratios, True)
    assert check_memo(draft_of(ready), FACTS) == []


# All six ratios outside their limits: the critic wants each one in the ratios section,
# which holds at most 4 claims.
def test_a_case_with_every_ratio_outside_its_limit_passes_the_critic():
    facts = deepcopy(FACTS)
    for ratio in facts.analysis.ratios:
        ratio.needs_review = True
    ready = ready_claims(facts.analysis.ratios, True)
    assert len(ready["ratios"]) == 4
    assert check_memo(draft_of(ready), facts) == []


# Whichever ratios need review, so whatever the order, no claim gets too long.
def test_every_order_of_need_passes_the_critic():
    for group in ratio_groups():
        names = [ratio.name for ratio in group]
        facts = deepcopy(FACTS)
        for ratio in facts.analysis.ratios:
            ratio.needs_review = ratio.name in names
        ready = ready_claims(facts.analysis.ratios, True)
        assert check_memo(draft_of(ready), facts) == []


# A ratio without a sample limit: its sentence names no limit and no result.
def test_a_ratio_without_a_limit_gets_only_its_value():
    ratios = []
    for ratio in FACTS.analysis.ratios:
        if ratio.name == "debt_to_equity":
            ratios.append(ratio.model_copy(update={"maximum": None, "needs_review": None}))
    ready = ready_claims(ratios, True)
    assert ready["ratios"] == [
        {
            "template": "Debt to equity is {ratio:debt_to_equity}.",
            "citations": [{"ratio": "debt_to_equity"}],
        }
    ]
    assert len(ready["overview"]) == 1


def test_a_ratio_without_a_value_gets_no_claim():
    ratio = FACTS.analysis.ratios[0].model_copy(update={"value": None})
    assert ready_claims([ratio], True)["ratios"] == []


def test_the_ratios_that_need_review_come_first():
    ratios = []
    for ratio in FACTS.analysis.ratios:
        needs_review = ratio.name == "overdue_share"
        ratios.append(ratio.model_copy(update={"needs_review": needs_review}))
    first = ready_claims(ratios, True)["ratios"][0]
    assert first["citations"] == [{"ratio": "overdue_share"}]
