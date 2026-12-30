# Small helpers that several routes share.

import json
import logging

from fastapi import HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from database.connection import try_again_message

logger = logging.getLogger(__name__)

# Sent with the 503 answer: programs that call the API may try again after this time.
RETRY_AFTER_SECONDS = 60


# Stops the request with 422 when it has a body: the endpoint takes none.
# The web app calls http.post(url, null); Angular then sends no body at all.
async def reject_body(request: Request) -> None:
    body = await request.body()
    if body.strip() != b"":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="This endpoint takes no body."
        )


# FastAPI's answer to a request body that fails its checks (422), made safe for text that
# UTF-8 cannot hold (changed after the PR 9 review, 2026-12-22).
#
# FastAPI repeats each wrong value ("input") in its 422 answer. A lone surrogate (half
# of a character pair, such as "\ud800", which a JSON body may contain) cannot be
# written as UTF-8, so the default answer itself failed with a 500. Here the answer is
# the same, but when it cannot be written as UTF-8, every such character is written as
# a JSON escape (\ud800) instead: still valid JSON, and still a 422.
async def validation_error_answer(request: Request, error: RequestValidationError) -> Response:
    content = {"detail": jsonable_encoder(error.errors())}
    text = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    try:
        body = text.encode("utf-8")
    except UnicodeEncodeError:
        body = json.dumps(content, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return Response(
        content=body,
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        media_type="application/json",
    )


# The answer to every request that fails because the database does not work: 503 ("not
# available now") with a clear sentence, instead of a general 500 ("server error").
# main.py connects it to the errors in DATABASE_DOWN_ERRORS.
# The error's own text can hold the host, the user name or the values of the query, such
# as a company name, so only its type goes into the log.
def database_down_answer(request: Request, error: Exception) -> JSONResponse:
    logger.error(
        "Database error during %s %s: %s", request.method, request.url.path, type(error).__name__
    )
    return JSONResponse(
        {"detail": try_again_message(error)},
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )


# ---------- The case was deleted while another request worked on it (spec 19, R7) ----------

# PostgreSQL gives every link to a case this ending, such as "agent_runs_case_id_fkey".
CASE_LINK_ENDING = "_case_id_fkey"


def not_found_answer(detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status.HTTP_404_NOT_FOUND)


# The database refused a new row. When its case is gone, the answer is the same 404 as for
# an unknown case. Any other refusal is a bug, so it goes on as an error.
def refused_row_answer(request: Request, error: IntegrityError) -> JSONResponse:
    diagnostics = getattr(error.orig, "diag", None)
    constraint = getattr(diagnostics, "constraint_name", None)
    if constraint is not None and constraint.endswith(CASE_LINK_ENDING):
        return not_found_answer("Case not found")
    raise error


# A row that this request had already read or saved was deleted by another request.
def deleted_row_answer(request: Request, error: Exception) -> JSONResponse:
    return not_found_answer("This was deleted in the meantime.")
