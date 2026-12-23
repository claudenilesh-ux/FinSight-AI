# The first AI feature: explain one ratio in two or three plain sentences.
#
# Python gives the model only the facts it needs, already written as the screen shows
# them ("1.10 times", "880,000.00"). The number check then makes sure every number in
# the model's text is one of the numbers in those facts. A safety guard (spec 10a, R8)
# then refuses a text that states a credit decision, repeats an instruction from a
# document (the company name is typed by a person, or could come from a document) or
# shows a personal identifier.

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from ai.gateway import GatewayResult, generate
from ai.number_check import disallowed_numbers, find_numbers
from ai.pii import personal_identifiers
from ai.prompts import data_as_json
from ai.providers import Provider
from ai.words import (
    answer_decision_names,
    has_instruction,
    numeric_number_words,
    text_for_checks,
)
from calculations.ratio_rules import RATIOS
from calculations.figure_checks import describe_period
from validations.results import Analysis, Figure, Ratio

PROMPT_NAME = "explain_ratio"

# The longest explanation we accept. The prompt tells the model the same limit.
MAX_EXPLANATION_LENGTH = 600

# The result of comparing the value with the limit, worked out by Python
# (ratio.needs_review). The model repeats it and never compares numbers itself.
# These words contain no digits, so they add no number the model may write.
NEEDS_REVIEW = "needs review"
WITHIN_LIMIT = "within the limit"
NO_LIMIT = "no limit set"


# The shape the model must answer in: {"explanation": "..."}.
class ExplanationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    explanation: str = Field(min_length=1, max_length=MAX_EXPLANATION_LENGTH)


# ---------- Writing values as the screen shows them ----------


# 1.10 becomes "1.10 times", and 7.50 becomes "7.50%" (see results/case-analysis.ts).
def with_unit(value: Decimal, unit: str) -> str:
    if unit == "percent":
        return f"{value}%"
    return f"{value} times"


# The limit as on the screen, such as "At least 1.20 times", or None if there is none.
def describe_limit(ratio: Ratio) -> str | None:
    if ratio.minimum is not None:
        return f"At least {with_unit(ratio.minimum, ratio.unit)}"
    if ratio.maximum is not None:
        return f"At most {with_unit(ratio.maximum, ratio.unit)}"
    return None


# An amount with commas and two decimals, such as "880,000.00", as on the screen.
def format_amount(amount: Decimal) -> str:
    return f"{amount:,.2f}"


# The words for ratio.needs_review: True, False or None (no limit).
def describe_result(ratio: Ratio) -> str:
    if ratio.needs_review is None:
        return NO_LIMIT
    if ratio.needs_review:
        return NEEDS_REVIEW
    return WITHIN_LIMIT


# ---------- Building the data ----------


# The figures that one ratio uses, in the order of its rule.
def figures_used(analysis: Analysis, ratio_name: str) -> list[Figure]:
    figures_by_name = {}
    for figure in analysis.figures:
        figures_by_name[figure.name] = figure

    used = []
    for rule in RATIOS:
        if rule.name == ratio_name:
            for figure_name in rule.needs:
                used.append(figures_by_name[figure_name])
    return used


def describe_figure(figure: Figure) -> dict:
    period = None
    if figure.period is not None:
        period = describe_period(figure.period)
    elif figure.name == "new_loan_payments":
        period = "first year of the new loan"
    return {
        "name": figure.name,
        "amount": format_amount(figure.amount),
        "currency": figure.currency,
        "period": period,
    }


# Everything the model may know about the ratio. No page text: only these facts.
def build_data(company_name: str, ratio: Ratio, figures: list[Figure]) -> dict:
    figure_list = []
    for figure in figures:
        figure_list.append(describe_figure(figure))
    return {
        "company_name": company_name,
        "ratio": ratio.name,
        "question": ratio.question,
        "formula": ratio.formula,
        "value": with_unit(ratio.value, ratio.unit),
        "unit": ratio.unit,
        "limit": describe_limit(ratio),
        "result_against_limit": describe_result(ratio),
        "figures": figure_list,
    }


# The numbers the model may write: every number in the exact data it is given.
def allowed_numbers(data: dict) -> list[Decimal]:
    return find_numbers(data_as_json(data))


# ---------- The safety guard (spec 10a, R8) ----------

# A number written in words ("two point five times", "twice", "one percent"). The number
# check reads only digits, so this rule refuses the words (PR 17 review, 2026-12-23).
NUMBER_WORD_PROBLEM = "writes a number in words; numbers come only from the data"


# The safety rules an explanation breaks, as fixed texts (never the explanation's words):
# a credit decision (one problem per decision word, named from the fixed lists), a
# repeated instruction, a number in words, and a personal identifier (one problem per
# kind). The text is read in its standard form (text_for_checks), so full-width letters
# and Arabic-Indic digits are seen (changed after the PR 17 review, 2026-12-23).
def explanation_guard_problems(text: str) -> list[str]:
    text = text_for_checks(text)
    problems = []
    for name in answer_decision_names(text):
        problems.append(f"states a credit decision ({name})")
    if has_instruction(text):
        problems.append("repeats an instruction from a document")
    if len(numeric_number_words(text)) > 0:
        problems.append(NUMBER_WORD_PROBLEM)
    for kind in personal_identifiers(text):
        problems.append(f"shows a personal identifier ({kind})")
    return problems


# ---------- Asking the model ----------


# Ask the gateway for an explanation. Raises the gateway's errors if none is usable.
def explain_ratio(
    company_name: str,
    ratio: Ratio,
    figures: list[Figure],
    case_id: str,
    trace_id: str,
    provider: Provider,
) -> GatewayResult:
    data = build_data(company_name, ratio, figures)
    allowed = allowed_numbers(data)

    # Runs inside the gateway, so a failed check uses one of the attempts.
    def check_numbers(output: ExplanationOutput) -> list[str]:
        return disallowed_numbers(output.explanation, allowed)

    # Runs after the number check passed; a failure also uses one of the attempts.
    def check_safety(output: ExplanationOutput) -> list[str]:
        return explanation_guard_problems(output.explanation)

    return generate(
        PROMPT_NAME,
        data,
        ExplanationOutput,
        case_id,
        trace_id,
        check=check_numbers,
        provider=provider,
        guard=check_safety,
        # The same ratio with the same data gets the same explanation (spec 11b).
        cache=True,
    )
