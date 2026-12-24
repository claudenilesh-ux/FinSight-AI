# The endpoint that explains one ratio in plain words, with a language model.
#
# The model only writes words. The numbers come from analyse_case (Python), and the
# number check in the gateway holds back any text with a number that is not in them.
# A safety guard (spec 10a) holds back a text with a credit decision, a repeated
# instruction or a personal identifier.
#
# Note: the model call runs inside this request, for at most 60 seconds. It moves to a
# background job in Phase 5 (see specs/03-llm-gateway-ratio-explanations.md).

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status

from ai.explanations import PROMPT_NAME, explain_ratio, figures_used
from ai.gateway import (
    CaseBudgetExceededError,
    GUARD_CHECK_FAILED,
    MODEL_QUOTA_MESSAGE,
    ModelQuotaUsedUpError,
    NUMBER_CHECK_FAILED,
    ModelOutputError,
    ModelUnavailableError,
)
from ai.prompts import load_prompt
from ai.providers import Provider, get_provider
from audit import record_event
from database.connection import DbSession
from routes.cases import analyse_case, get_case
# reject_body lives in routes/common.py (spec 07); search.py still imports it from here.
from routes.common import reject_body
from validations.explanations import Explanation, Source
from validations.results import Figure, Ratio

router = APIRouter()

# The fixed reasons shown to the analyst (spec 03, R11).
NOT_REACHABLE = "The language model could not be reached."
# Spec 11b: the case has used its daily token budget.
CASE_BUDGET_REACHED = "This case has used its daily model budget. Try again tomorrow."
NOT_USABLE = "The language model did not give a usable answer."
NUMBER_NOT_IN_RESULTS = "The explanation contained a number that is not in the results."
# Spec 10a, R10: the safety guard refused every attempt.
GUARD_WITHHELD = (
    "The explanation was withheld because it broke a safety rule: no credit decision, "
    "no instruction from a document and no personal details."
)


# The ratio with this name, or a 404 error.
def find_ratio(ratios: list[Ratio], ratio_name: str) -> Ratio:
    for ratio in ratios:
        if ratio.name == ratio_name:
            return ratio
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ratio not found")


# The pages the figures came from, each page only once. The new loan has no page.
def find_sources(figures: list[Figure]) -> list[Source]:
    sources = []
    seen = []
    for figure in figures:
        if figure.document_id is None:
            continue
        place = (figure.document_id, figure.page_number)
        if place in seen:
            continue
        seen.append(place)
        sources.append(
            Source(
                document_id=figure.document_id,
                filename=figure.filename,
                page_number=figure.page_number,
            )
        )
    return sources


# Saves the audit event of this answer and returns the answer (spec 02b, R2). Every
# 200 answer is recorded, also "unavailable" and "withheld": the analyst asked.
def recorded(session: DbSession, case_id: UUID, answer: Explanation) -> Explanation:
    detail = f"{answer.ratio}: {answer.status}"
    record_event(session, case_id, "explanation_asked", detail=detail)
    session.commit()
    return answer


@router.post(
    "/cases/{case_id}/ratios/{ratio_name}/explanation",
    response_model=Explanation,
    dependencies=[Depends(reject_body)],
)
def explain(
    case_id: UUID,
    ratio_name: str,
    session: DbSession,
    provider: Annotated[Provider, Depends(get_provider)],
) -> Explanation:
    # Step 1: the case and its results. Both stop with 404 "Case not found" if needed.
    case = get_case(case_id, session)
    analysis = analyse_case(case_id, session)

    # Step 2: the ratio, which must have a value to explain.
    ratio = find_ratio(analysis.ratios, ratio_name)
    if ratio.value is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="This ratio has no value to explain."
        )
    figures = figures_used(analysis, ratio_name)

    # Step 3: the answer without its text yet. A new trace id links the log lines.
    answer = Explanation(
        ratio=ratio_name,
        status="unavailable",
        sources=find_sources(figures),
        model=provider.model,
        prompt_version=load_prompt(PROMPT_NAME).label,
    )
    trace_id = uuid4().hex

    # Step 4: ask the model. The reasons for a failure are in the server log.
    try:
        result = explain_ratio(
            case.company_name, ratio, figures, str(case_id), trace_id, provider
        )
    except CaseBudgetExceededError:
        # Before ModelUnavailableError, which it is a kind of (spec 11b).
        answer.reason = CASE_BUDGET_REACHED
        return recorded(session, case_id, answer)
    except ModelQuotaUsedUpError:
        # Before ModelUnavailableError, which it is a kind of.
        answer.reason = MODEL_QUOTA_MESSAGE
        return recorded(session, case_id, answer)
    except ModelUnavailableError:
        answer.reason = NOT_REACHABLE
        return recorded(session, case_id, answer)
    except ModelOutputError as error:
        if error.problem == NUMBER_CHECK_FAILED:
            answer.status = "withheld"
            answer.reason = NUMBER_NOT_IN_RESULTS
        elif error.problem == GUARD_CHECK_FAILED:
            answer.status = "withheld"
            answer.reason = GUARD_WITHHELD
        else:
            answer.reason = NOT_USABLE
        return recorded(session, case_id, answer)

    answer.status = "ok"
    answer.explanation = result.output.explanation
    answer.model = result.model
    answer.prompt_version = result.prompt_version
    return recorded(session, case_id, answer)
