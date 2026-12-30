# Ready-made overview and ratio claims for the review's writer.
#
# Why: these sentences hold no judgement, but a model often words them in a way the
# critic refuses, up to three times, and then the review ends without a memo (Gemini
# rerun, 2026-12-25: "the limit of debt_to_equity", which has none). Python knows which
# ratios have a value and a limit, so it writes sentences that pass every check. Only
# names are in them; Python fills in the numbers later, as for every other claim.

from ai.explanations import describe_limit
from ai.ratio_sentences import ratio_section_claims, value_claim

# The overview starts with the loan request, then the ratios that matter most.
MOST_OVERVIEW_RATIOS = 2


def loan_claim(has_loan_months: bool) -> dict:
    template = "{case:company_name} asks for a loan of {case:requested_amount}."
    if has_loan_months:
        template = (
            "{case:company_name} asks for a loan of {case:requested_amount} "
            "over {case:loan_months}."
        )
    return {"template": template, "citations": [{"case": "loan_request"}]}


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
    names = []
    names_with_limit = []
    for ratio in ratios_in_order_of_need(ratios):
        names.append(ratio.name)
        if describe_limit(ratio) is not None:
            names_with_limit.append(ratio.name)

    overview = [loan_claim(has_loan_months)]
    for name in names_with_limit[:MOST_OVERVIEW_RATIOS]:
        overview.append(value_claim(name))
    return {"overview": overview, "ratios": ratio_section_claims(names, names_with_limit)}
