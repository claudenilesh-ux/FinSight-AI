# Ready-made overview and ratio claims for the review's writer.
#
# Why: these sentences hold no judgement, but a model often words them in a way the
# critic refuses, up to three times, and then the review ends without a memo (Gemini
# rerun, 2026-12-25: "the limit of debt_to_equity", which has none). Python knows which
# ratios have a value and a limit, so it writes sentences that pass every check. Only
# names are in them; Python fills in the numbers later, as for every other claim.

from agents.claims import label_words
from ai.explanations import describe_limit

# A memo section has at most 4 claims; the overview starts with the loan request.
MOST_RATIO_CLAIMS = 4
MOST_OVERVIEW_RATIOS = 2


# "debt_to_equity" -> "Debt to equity"
def ratio_label(name: str) -> str:
    label = " ".join(label_words(name))
    return label[0].upper() + label[1:]


def loan_claim(has_loan_months: bool) -> dict:
    template = "{case:company_name} asks for a loan of {case:requested_amount}."
    if has_loan_months:
        template = (
            "{case:company_name} asks for a loan of {case:requested_amount} "
            "over {case:loan_months}."
        )
    return {"template": template, "citations": [{"case": "loan_request"}]}


# The ratio's value only.
def value_claim(name: str) -> dict:
    template = f"{ratio_label(name)} is {{ratio:{name}}}."
    return {"template": template, "citations": [{"ratio": name}]}


# The ratio's value, its sample limit and the engine's result.
def limit_claim(name: str) -> dict:
    template = (
        f"{ratio_label(name)} is {{ratio:{name}}}; the sample limit is {{limit:{name}}}, "
        f"so the result is: {{result:{name}}}."
    )
    return {"template": template, "citations": [{"ratio": name}]}


# The ratios with a value: the ones that need review first, then the ones with a limit.
def ratios_in_order_of_need(ratios: list) -> list:
    needs_review = []
    with_limit = []
    without_limit = []
    for ratio in ratios:
        if ratio.value is None:
            continue
        if ratio.needs_review is True:
            needs_review.append(ratio)
        elif describe_limit(ratio) is not None:
            with_limit.append(ratio)
        else:
            without_limit.append(ratio)
    return needs_review + with_limit + without_limit


# {"overview": [claims], "ratios": [claims]}. No two claims are the same, because the
# critic refuses a repeated sentence: a ratio without a limit is only in "ratios".
def ready_claims(ratios: list, has_loan_months: bool) -> dict:
    overview = [loan_claim(has_loan_months)]
    ratio_claims = []
    for ratio in ratios_in_order_of_need(ratios)[:MOST_RATIO_CLAIMS]:
        if describe_limit(ratio) is None:
            ratio_claims.append(value_claim(ratio.name))
            continue
        ratio_claims.append(limit_claim(ratio.name))
        if len(overview) <= MOST_OVERVIEW_RATIOS:
            overview.append(value_claim(ratio.name))
    return {"overview": overview, "ratios": ratio_claims}
