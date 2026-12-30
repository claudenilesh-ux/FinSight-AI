# The sentences of a credit memo's section "Ratios against sample limits".
#
# Used by agents/ready_claims.py (for real models) and by the mock model (providers.py).
# Only names are in the sentences; Python fills in the numbers later.
#
# A memo section has at most 4 claims, but all six ratios can have a limit. The first
# ratios get a full sentence each, and the last claim names all the others, so a ratio
# that needs review is never left out.

MOST_RATIO_CLAIMS = 4


# "debt_to_equity" -> "debt to equity"
def plain_name(name: str) -> str:
    return name.replace("_", " ")


def first_letter_big(text: str) -> str:
    return text[0].upper() + text[1:]


# The ratio's value only.
def value_claim(name: str) -> dict:
    template = f"{first_letter_big(plain_name(name))} is {{ratio:{name}}}."
    return {"template": template, "citations": [{"ratio": name}]}


# The ratio's value, its sample limit and the engine's result.
def limit_claim(name: str) -> dict:
    template = (
        f"{first_letter_big(plain_name(name))} is {{ratio:{name}}}; the sample limit is "
        f"{{limit:{name}}}, so the result is: {{result:{name}}}."
    )
    return {"template": template, "citations": [{"ratio": name}]}


# One claim for one to three ratios: "Overdue share is 7.50% (within the limit), debt to
# equity is 0.88 times (within the limit) and net profit margin is 13.33% (within the limit)."
# The limits themselves are left out: with them the claim would be too long.
def joined_claim(names: list[str], names_with_limit: list[str]) -> dict:
    parts = []
    citations = []
    for name in names:
        part = f"{plain_name(name)} is {{ratio:{name}}}"
        if name in names_with_limit:
            part = part + f" ({{result:{name}}})"
        parts.append(part)
        citations.append({"ratio": name})
    sentence = parts[-1] + "."
    if len(parts) > 1:
        sentence = ", ".join(parts[:-1]) + " and " + sentence
    return {"template": first_letter_big(sentence), "citations": citations}


# The sentence of one ratio: with its limit and result when it has a limit.
def one_ratio_claim(name: str, names_with_limit: list[str]) -> dict:
    if name in names_with_limit:
        return limit_claim(name)
    return value_claim(name)


# The claims of the section, in the order of `names`: at most 4, and no ratio left out.
def ratio_section_claims(names: list[str], names_with_limit: list[str]) -> list[dict]:
    alone = names
    together = []
    if len(names) > MOST_RATIO_CLAIMS:
        alone = names[: MOST_RATIO_CLAIMS - 1]
        together = names[MOST_RATIO_CLAIMS - 1 :]

    claims = []
    for name in alone:
        claims.append(one_ratio_claim(name, names_with_limit))
    if len(together) > 0:
        claims.append(joined_claim(together, names_with_limit))
    return claims
