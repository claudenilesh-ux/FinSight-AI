# The endpoint that answers a question about one case, with citations (spec 06).
#
# The answer comes as a stream of server-sent events (text/event-stream): a few
# "status" events, then one "answer" event (see rag/ask.py for the work itself).
#
# This is a plain "def" route, not "async def": FastAPI runs it in a thread, and the
# Ollama clients need a thread with no running event loop (they use asyncio.run).

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.sse import EventSourceResponse
from sqlalchemy.orm import Session

from ai.providers import Embedder, Provider, get_embedder, get_provider
from database.connection import engine
from database.tables import CaseRow
from rag.ask import ask_events
from validations.ask import AskRequest

router = APIRouter()


# Stops the request with a JSON 404 before the stream starts, when the case does not
# exist. It opens its own short session and closes it at once: a request session
# (DbSession) would stay open until the last event, model call included.
# Returns the company name, which the question may use ("Can Dubai Star repay?").
def require_case(case_id: UUID) -> str:
    with Session(engine) as session:
        case = session.get(CaseRow, case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")
    return case.company_name


@router.post("/cases/{case_id}/ask", response_class=EventSourceResponse)
def ask(
    case_id: UUID,
    request: AskRequest,
    company_name: Annotated[str, Depends(require_case)],
    provider: Annotated[Provider, Depends(get_provider)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
):
    # A new trace id links every log line of this question.
    trace_id = uuid4().hex
    events = ask_events(
        case_id, request.question, trace_id, provider, embedder, company_name
    )
    for event in events:
        yield event
