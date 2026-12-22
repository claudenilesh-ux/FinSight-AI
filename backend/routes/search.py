# The endpoint that searches the chunks of one case (spec 05, R17 to R22).
#
# This is a plain "def" route, not "async def": FastAPI runs it in a thread, and the
# Ollama embedder needs a thread with no running event loop (it uses asyncio.run).

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ai.gateway import ModelOutputError, ModelUnavailableError
from ai.providers import Embedder, get_embedder
from database.connection import DbSession
from rag.search import search_case
from routes.cases import get_case
from routes.explanations import reject_body
from validations.search import SearchAnswer, SearchQuery

router = APIRouter()

# The fixed reasons for a 503 (R21).
MODEL_NOT_REACHED = (
    "Search is not available right now: the embedding model could not be reached."
)
MODEL_ANSWER_UNUSABLE = (
    "Search is not available right now: the embedding model gave an unusable answer."
)


@router.get(
    "/cases/{case_id}/search",
    response_model=SearchAnswer,
    dependencies=[Depends(reject_body)],
)
def search(
    case_id: UUID,
    query: Annotated[SearchQuery, Query()],
    session: DbSession,
    provider: Annotated[Embedder, Depends(get_embedder)],
) -> SearchAnswer:
    # Step 1: the case. This stops with 404 "Case not found" if it does not exist.
    get_case(case_id, session)

    # Step 2: search. A new trace id links the search line and the embedding lines.
    trace_id = uuid4().hex
    try:
        return search_case(
            session,
            case_id,
            query.q,
            query.k,
            query.mode,
            trace_id=trace_id,
            provider=provider,
        )
    except ModelUnavailableError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=MODEL_NOT_REACHED
        ) from error
    except ModelOutputError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=MODEL_ANSWER_UNUSABLE
        ) from error
